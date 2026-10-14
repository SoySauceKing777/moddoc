"""Local-only action bridge for quant_model_view.html.

Serves the static workbench and exposes a deliberately small, allow-listed API.
It does not accept shell commands from the browser; each action maps to one
known project operation, and every argument that reaches a command line is
checked against the schema first.

WHY RESEARCH RUNS IN THE BACKGROUND
------------------------------------
A research run is a coordinator plus eight field agents and takes minutes. A
request that blocks for that long is a workbench that freezes and then dumps a
result, which is unreviewable. Long actions get a run id immediately; the
browser polls ``GET /api/run/<id>`` and renders the fan-out as it happens.
Progress arrives as JSON lines from the CLI rather than being scraped out of
its human-readable output, so the UI is not coupled to a print format.
"""

from __future__ import annotations

import getpass
import json
import itertools
import os
import html
import re
import subprocess
import sys
import threading
import uuid
from email import policy
from email.parser import BytesParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import discovery_leads
import model_graph as mg
import model_schema as ms

ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = int(os.environ.get("QM_WORKBENCH_PORT", "8765"))
ACTION_TIMEOUT_SECONDS = int(os.environ.get("QM_WORKBENCH_ACTION_TIMEOUT", "1800"))
INGEST_DIR = ROOT / "output" / "document_ingest" / "inbox"
MAX_INGEST_DOCUMENTS = 6
MAX_INGEST_FILE_BYTES = 50 * 1024 * 1024
MAX_INGEST_REQUEST_BYTES = MAX_INGEST_DOCUMENTS * MAX_INGEST_FILE_BYTES

_ACTION_LOCK = threading.Lock()
_RUNS: dict[str, dict] = {}
_RUNS_LOCK = threading.Lock()
_RUN_IDS = itertools.count(1)

PROGRESS_MARKER = "@@PROGRESS@@ "

# Actions that take minutes and stream progress, versus ones that return at once.
LONG_ACTIONS = frozenset({"research", "refine", "ingest-pdfs"})
MUTATING_ACTIONS = frozenset({
    "approve", "research", "refine", "ingest-pdfs", "flag-gap", "clear-gap", "set-field",
    "delete", "link-adapter", "unlink-adapter",
})


def local_reviewer() -> str:
    """Who is at this workbench, when the browser did not say.

    The server binds to 127.0.0.1 only, so the account running it is the
    person clicking. A one-click delete is still attributed to someone.
    """
    try:
        return getpass.getuser() or "workbench user"
    except Exception:  # noqa: BLE001 - no login name is not a reason to fail
        return "workbench user"


# ---------------------------------------------------------------------------
# Stale-code detection. The page is read from disk on every load, but this
# process keeps the code it started with. A server started before an edit
# serves the NEW page against the OLD allow-list: the delete button appeared
# and every click was refused with an error scrolled out of sight. Any POST
# made while the server's own modules have changed on disk is refused with
# the one instruction that fixes it.
# ---------------------------------------------------------------------------

_LOADED_CODE: dict[str, float] = {}


def _project_modules() -> dict[str, float]:
    found: dict[str, float] = {}
    for module in list(sys.modules.values()):
        path = getattr(module, "__file__", None)
        if not path or not path.endswith(".py"):
            continue
        try:
            resolved = Path(path).resolve()
            if resolved.parent != ROOT:
                continue
            found[str(resolved)] = resolved.stat().st_mtime
        except OSError:
            continue
    return found


_LOADED_RECIPES: dict[str, float] | None = None


def _recipe_files() -> dict[str, float]:
    """Approved recipe files, which the registry reads once per process
    exactly as it reads its own modules."""
    from pricing_recipes import RECIPES_DIR
    try:
        return {path.name: path.stat().st_mtime for path in RECIPES_DIR.glob("*.json")}
    except OSError:
        return {}


def stale_modules() -> list[str]:
    """Project modules this process loaded, and approved recipes it registered,
    that have since changed on disk."""
    global _LOADED_RECIPES
    current = _project_modules()
    for path, mtime in current.items():
        # A module first seen now (a lazy import) is recorded as it is now.
        _LOADED_CODE.setdefault(path, mtime)
    stale = [Path(path).name for path, mtime in current.items() if mtime != _LOADED_CODE[path]]
    files = _recipe_files()
    if _LOADED_RECIPES is None:
        _LOADED_RECIPES = files
    stale += [f"pricing_recipes/{name}" for name in set(files) | set(_LOADED_RECIPES)
              if files.get(name) != _LOADED_RECIPES.get(name)]
    return sorted(stale)


def build_command(action: str, *, query: str = "", approver: str = "",
                  field: str = "", value: str = "",
                  applicable: bool = False) -> list[str]:
    """Map one allow-listed action onto one command line.

    Every argument is validated here rather than at the call site: the browser
    must never be able to put an arbitrary token on a command line, and a new
    action must be added to this table to exist at all.
    """
    if action in {"approve", "research", "refine", "ingest-pdfs", "flag-gap",
                  "clear-gap", "set-field", "delete", "link-adapter", "unlink-adapter"} and not query:
        raise ValueError("A model is required for this action.")
    if action in ("link-adapter", "unlink-adapter"):
        from pricing_engine import ADAPTERS
        if value not in ADAPTERS:
            raise ValueError(f"Not a registered pricing adapter: {value!r}")
        approver = approver or local_reviewer()
    if action == "delete":
        # The one action the graph cannot undo on its own. It is archived
        # before anything is removed, and attributed: to the name given, or
        # to the account running this local-only server.
        approver = approver or local_reviewer()
        if len(value) > 500 or "\n" in value or "\r" in value:
            raise ValueError("The reason must be one line of at most 500 characters.")
    if action == "ingest-pdfs" and (len(query) > 160 or "\n" in query or "\r" in query):
        raise ValueError("The model label is too long or contains a line break.")
    if field and field not in ms.CORE_FIELDS:
        raise ValueError(f"Field is not allowed: {field!r}")
    if action in {"approve"} and not approver:
        raise ValueError("An approver must be named.")
    if action == "set-field":
        if not field:
            raise ValueError("A field is required.")
        if not approver:
            raise ValueError("A reviewer must be named.")
        # The same shape check the pipeline applies. A reviewer cannot
        # hand-write a value the pipeline itself would reject.
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = value
        if ms.coerce_value(field, parsed) is None:
            raise ValueError(
                f"That value does not fit {field}. Expected: "
                f"{ms.FIELD_VALUE_SHAPES.get(field, '')}")

    commands = {
        "export": [sys.executable, "model_graph.py", "export"],
        "validate": [sys.executable, "model_graph.py", "validate"],
        "approve": [sys.executable, "model_graph.py", "approve", query,
                    "--approver", approver],
        # --applicable is the difference between "research could not establish
        # this" (a task) and "this is meaningless for this model" (a finding).
        "flag-gap": [sys.executable, "model_graph.py", "flag-gap", query, field,
                     *(("--applicable",) if applicable else ())],
        "clear-gap": [sys.executable, "model_graph.py", "flag-gap", query, field,
                      "--clear"],
        "set-field": [sys.executable, "model_graph.py", "set-field", query, field,
                      "--value", value, "--entered-by", approver],
        "delete": [sys.executable, "model_graph.py", "delete", query,
                   "--deleted-by", approver, "--reason", value],
        "link-adapter": [sys.executable, "model_graph.py", "link-adapter", query, value,
                         "--linked-by", approver],
        "unlink-adapter": [sys.executable, "model_graph.py", "link-adapter", query, value,
                           "--linked-by", approver, "--unlink"],
        "research": [sys.executable, "model_research.py", "research", query,
                     "--progress-json", *(("--field", field) if field else ())],
        "refine": [sys.executable, "model_research.py", "refine", query,
                   "--progress-json", *(("--field", field) if field else ())],
        "ingest-pdfs": [sys.executable, "document_to_graph_claude.py",
                        "--pdf-dir", str(INGEST_DIR), "--max-documents",
                        str(MAX_INGEST_DOCUMENTS), "--model-label", query,
                        "--record-json", str(ROOT / "output" / "document_ingest" /
                                             "record.json")],
    }
    if action not in commands:
        raise ValueError(f"Action is not allowed: {action!r}")
    return commands[action]


def _env() -> dict:
    env = os.environ.copy()
    # Windows Store Python otherwise inherits a legacy CP-1252 console. A valid
    # claim containing a symbol such as U+2248 can then be saved to RDF but
    # fail while printing the report, so the caller concludes it all failed.
    env.setdefault("PYTHONUTF8", "1")
    # A browser-triggered run must not saturate the machine.
    env.setdefault("QM_FIELD_CONCURRENCY", "2")
    env.setdefault("QM_ROUND_CONCURRENCY", "3")
    return env


def _last_json_object(text: str) -> dict | None:
    """Extract the final JSON object a project CLI printed."""
    decoder = json.JSONDecoder()
    found = None
    for index, character in enumerate(text):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            found = value
    return found


def run_action(action: str, **kwargs) -> tuple[int, dict]:
    """Run a short action to completion and report it."""
    command = build_command(action, **kwargs)
    completed = subprocess.run(
        command, cwd=ROOT, env=_env(), text=True, encoding="utf-8",
        errors="replace", capture_output=True, timeout=ACTION_TIMEOUT_SECONDS,
    )
    output = (completed.stdout
              + ("\n" + completed.stderr if completed.stderr else "")).strip()
    exported = False
    if action in MUTATING_ACTIONS and completed.returncode == 0:
        # Anything that mutates the graph has to refresh what the browser
        # renders, or the reviewer is looking at the state before their edit.
        export = subprocess.run(
            build_command("export"), cwd=ROOT, env=_env(), text=True,
            encoding="utf-8", errors="replace", capture_output=True,
            timeout=ACTION_TIMEOUT_SECONDS)
        exported = export.returncode == 0
    return (200 if completed.returncode == 0 else 422), {
        "ok": completed.returncode == 0, "action": action,
        "output": output[-12000:], "report": _last_json_object(output),
        "exported": exported,
    }


def start_run(action: str, **kwargs) -> str:
    """Start a long action in the background and return its id."""
    command = build_command(action, **kwargs)
    run_id = f"run-{next(_RUN_IDS)}"
    record = {"id": run_id, "action": action, "query": kwargs.get("query", ""),
              "state": "running", "events": [], "output": [], "report": None,
              "cost_usd": 0.0}
    with _RUNS_LOCK:
        _RUNS[run_id] = record

    def pump() -> None:
        try:
            process = subprocess.Popen(
                command, cwd=ROOT, env=_env(), text=True, encoding="utf-8",
                errors="replace", stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, bufsize=1)
            for line in process.stdout:
                line = line.rstrip("\n")
                if line.startswith(PROGRESS_MARKER):
                    try:
                        event = json.loads(line[len(PROGRESS_MARKER):])
                    except json.JSONDecodeError:
                        continue
                    with _RUNS_LOCK:
                        record["events"].append(event)
                        if isinstance(event.get("cost"), (int, float)):
                            record["cost_usd"] = round(
                                record["cost_usd"] + event["cost"], 4)
                else:
                    with _RUNS_LOCK:
                        record["output"].append(line)
            process.wait(timeout=ACTION_TIMEOUT_SECONDS)
            report = _last_json_object("\n".join(record["output"]))
            with _RUNS_LOCK:
                record["report"] = report
                record["state"] = "done" if process.returncode == 0 else "failed"
            if process.returncode == 0:
                subprocess.run(build_command("export"), cwd=ROOT, env=_env(),
                               capture_output=True, timeout=ACTION_TIMEOUT_SECONDS)
                with _RUNS_LOCK:
                    record["exported"] = True
        except Exception as exc:  # noqa: BLE001 - surface it in the run record
            with _RUNS_LOCK:
                record["state"] = "failed"
                record["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            _ACTION_LOCK.release()

    threading.Thread(target=pump, daemon=True).start()
    return run_id


class WorkbenchServer(ThreadingHTTPServer):
    """Refuses to start when a workbench is already bound to the port.

    ThreadingHTTPServer sets ``allow_reuse_address``, which on Windows means
    SO_REUSEADDR lets a SECOND process bind a port another process is already
    listening on. Both then accept connections and the OS picks between them
    per connection, so a browser can silently reach an older server running
    older code - which is how an already-fixed defect appeared to persist.
    """

    allow_reuse_address = False


# The page renders the graph from quant_model_view.json. Graph actions and
# research runs re-export it, but a workbook upload also writes the graph (a
# provisional card for the pricer it identified), and the research CLI and
# hand edits never go through this server at all. Exporting was therefore
# missed whenever the graph changed by another route, and the Model cards and
# Placeholders tabs showed five cards while the graph held thirteen. The
# export is now refreshed whenever the files it is built from are newer.
_EXPORT_LOCK = threading.Lock()
# The export typesets every card's formulas, so a newer renderer makes it as
# stale as a newer graph does: otherwise the page keeps drawing an export
# typeset by code that has since changed.
_EXPORT_SOURCES = (mg.DRAFT_PATH, mg.APPROVED_PATH, mg.RESEARCH_LOG_PATH,
                   ROOT / "math_render.py", ROOT / "model_graph.py")


def view_export_stale() -> bool:
    if not mg.VIEW_JSON_PATH.exists():
        return True
    exported = mg.VIEW_JSON_PATH.stat().st_mtime
    return any(path.exists() and path.stat().st_mtime > exported for path in _EXPORT_SOURCES)


def ensure_view_export() -> bool:
    """Re-export the view JSON if the graph is newer than it; True if it ran."""
    with _EXPORT_LOCK:
        if not view_export_stale():
            return False
        subprocess.run(build_command("export"), cwd=ROOT, env=_env(),
                       capture_output=True, timeout=ACTION_TIMEOUT_SECONDS)
        return True


class WorkbenchHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_request(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length) or b"{}")

    def _ingest_files(self) -> list[dict]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_INGEST_REQUEST_BYTES:
            raise ValueError("The upload is empty or exceeds the six-file size limit.")
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("multipart/form-data"):
            raise ValueError("PDF uploads must use multipart/form-data.")
        body = self.rfile.read(length)
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type.encode("ascii", "ignore")
            + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
        )
        files = []
        for part in message.iter_attachments():
            filename = part.get_filename()
            if not filename:
                continue
            if Path(filename).suffix.lower() != ".pdf":
                raise ValueError(f"Only PDF files are accepted: {filename}")
            payload = part.get_payload(decode=True) or b""
            if len(payload) > MAX_INGEST_FILE_BYTES:
                raise ValueError(f"File exceeds the 50 MB limit: {filename}")
            if len(files) >= MAX_INGEST_DOCUMENTS:
                raise ValueError("A maximum of six PDFs can be staged at once.")
            safe = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(filename).name).strip(".-")
            if not safe:
                raise ValueError("One uploaded file has no usable filename.")
            target = INGEST_DIR / f"{uuid.uuid4().hex[:10]}-{safe}"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            files.append({"name": target.name, "original_name": filename,
                          "bytes": len(payload)})
        if not files:
            raise ValueError("No PDF files were found in the upload.")
        return files

    def _discard_body(self, limit: int = 80 * 1024 * 1024) -> None:
        """Read and drop a request body this handler is refusing.

        Answering before the client has finished sending closes the socket
        under it: a workbook upload refused by the stale-server guard reached
        the browser as a bare "Failed to fetch" (connection reset), and the
        message saying to restart never arrived. A body beyond `limit` is not
        read; the connection is closed after the answer instead.
        """
        try:
            remaining = max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            remaining = 0
        if remaining > limit:
            self.close_connection = True
            return
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 1 << 20))
            if not chunk:
                break
            remaining -= len(chunk)

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        from workflow_api import handle
        changed = stale_modules()
        if changed:
            self._discard_body()
            self._json(409, {"ok": False, "stale_server": changed, "error":
                             "This workbench server is running older code than is on "
                             f"disk ({', '.join(changed)} changed since it started). "
                             "Restart it: stop the server and run "
                             "`python workbench_server.py`, then reload this page."})
            return
        if handle(self, "POST"):
            return
        try:
            if self.path == "/api/document-ingest/upload":
                files = self._ingest_files()
                self._json(201, {"ok": True, "files": files,
                                 "max_documents": MAX_INGEST_DOCUMENTS})
                return
            if self.path == "/api/discovery-lead":
                request = self._read_request()
                lead = discovery_leads.add(
                    request.get("model"), request.get("field"),
                    request.get("statement"), request.get("url", ""),
                    request.get("origin", "AI Overview"), request.get("urls"))
                self._json(201, {"ok": True, "lead": lead})
                return
            if self.path != "/api/action":
                self._json(404, {"ok": False, "error": "unknown endpoint"})
                return

            request = self._read_request()
            action = str(request.get("action", ""))
            kwargs = {
                "query": str(request.get("query", "")).strip(),
                "approver": str(request.get("approver", "")).strip(),
                "field": str(request.get("field", "")).strip(),
                "value": request.get("value", ""),
                "applicable": bool(request.get("applicable")),
            }
            if not isinstance(kwargs["value"], str):
                kwargs["value"] = json.dumps(kwargs["value"])

            # Single flight. More important now than it was: a run holds the
            # server for minutes, and two concurrent writers would interleave
            # whole-file rewrites of the graph.
            if not _ACTION_LOCK.acquire(blocking=False):
                self._json(409, {"ok": False, "error":
                                 "Another workbench action is still running. "
                                 "Wait for it to finish."})
                return
            if action in LONG_ACTIONS:
                try:
                    run_id = start_run(action, **kwargs)   # releases the lock itself
                except Exception:
                    _ACTION_LOCK.release()
                    raise
                self._json(202, {"ok": True, "action": action, "run_id": run_id})
                return
            try:
                status, payload = run_action(action, **kwargs)
            finally:
                _ACTION_LOCK.release()
            self._json(status, payload)

        except subprocess.TimeoutExpired:
            self._json(504, {"ok": False, "error":
                             f"Action timed out after {ACTION_TIMEOUT_SECONDS}s."})
        except (ValueError, json.JSONDecodeError) as exc:
            self._json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - surface local action errors
            self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        from workflow_api import handle
        # A preview or PDF is drawn by the code this process loaded. After the
        # rendering code changed on disk, a long-running server kept serving
        # the old rendering (equations as pseudo-code) with no sign of it,
        # while the POST guard below already refused everything. Say so here
        # too, rather than show a report as it no longer renders.
        if re.fullmatch(r"/api/workflow/report/[^/?#]+/(preview|pdf)", self.path.split("?", 1)[0]):
            changed = stale_modules()
            if changed:
                body = ("<!doctype html><meta charset='utf-8'><body style='font:14px system-ui;padding:24px;max-width:640px'>"
                        "<h2>Restart the workbench to see this report</h2><p>This server is running older code than is on "
                        f"disk ({html.escape(', '.join(changed))} changed since it started), so it would draw the report "
                        "as it no longer renders. Stop the server, run <code>python workbench_server.py</code>, "
                        "and reload this page.</p>").encode("utf-8")
                self.send_response(409)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
                return
        if handle(self, "GET"):
            return
        if self.path.split("?", 1)[0] == "/quant_model_view.json":
            ensure_view_export()
        if self.path == "/api/document-ingest":
            INGEST_DIR.mkdir(parents=True, exist_ok=True)
            files = [{"name": path.name, "bytes": path.stat().st_size}
                     for path in sorted(INGEST_DIR.glob("*.pdf"))]
            self._json(200, {"ok": True, "files": files,
                             "max_documents": MAX_INGEST_DOCUMENTS})
            return
        if self.path == "/api/discovery-leads":
            self._json(200, {"ok": True, "leads": discovery_leads.read()})
            return
        if self.path == "/api/schema":
            self._json(200, {"ok": True, **ms.schema_contract()})
            return
        if self.path.startswith("/api/run/"):
            run_id = self.path.rsplit("/", 1)[-1]
            with _RUNS_LOCK:
                record = _RUNS.get(run_id)
                payload = dict(record) if record else None
            if payload is None:
                self._json(404, {"ok": False, "error": "unknown run"})
            else:
                self._json(200, {"ok": True, **payload})
            return
        super().do_GET()


# ---------------------------------------------------------------------------
# Automatic lesson drafting. On a timer, every agent that has built up enough
# new faults gets lessons drafted for it. Drafts only: each one waits on the
# Agent lessons tab for a named reviewer, exactly like a requested draft.
# ---------------------------------------------------------------------------

AUTO_FIRST_CHECK_SECONDS = 60


def auto_drafting_tick() -> dict:
    """One check. Never raises: the timer outlives any one bad tick."""
    import workflow_api
    try:
        decisions = workflow_api.service().auto_draft_lessons()
    except Exception as exc:  # noqa: BLE001 - logged, and the next tick tries again
        print(f"automatic lesson drafting skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
        return {}
    for agent, decision in decisions.items():
        if decision.startswith("drafting"):
            print(f"automatic lesson drafting: {agent} agent - {decision}", file=sys.stderr)
    return decisions


def start_auto_drafting(sleep=None) -> threading.Thread | None:
    """Start the drafting timer, unless QM_LESSONS_AUTO turns it off."""
    import time

    import agent_lessons
    settings = agent_lessons.auto_settings()
    if not settings["enabled"]:
        return None
    sleep = sleep or time.sleep

    def loop() -> None:
        sleep(AUTO_FIRST_CHECK_SECONDS)
        while True:
            auto_drafting_tick()
            sleep(agent_lessons.auto_settings()["interval_seconds"])

    thread = threading.Thread(target=loop, name="auto-lesson-drafting", daemon=True)
    thread.start()
    return thread


def main() -> None:
    mg.harden_stdio()
    try:
        server = WorkbenchServer((HOST, PORT), WorkbenchHandler)
    except OSError as exc:
        print(f"Port {PORT} is already in use: {exc}. Another workbench is still "
              f"running - stop it first, or set QM_WORKBENCH_PORT.", file=sys.stderr)
        raise SystemExit(1) from exc
    ensure_view_export()
    # The baseline every later request is compared against. workflow_api is
    # imported here rather than on the first request, so an edit made before
    # anyone clicks anything is still caught.
    import workflow_api  # noqa: F401
    stale_modules()
    drafting = start_auto_drafting()
    print(f"Quant Model Workbench running at "
          f"http://{HOST}:{PORT}/quant_model_view.html"
          + ("" if drafting else " (automatic lesson drafting is off)"))
    server.serve_forever()


if __name__ == "__main__":
    main()
