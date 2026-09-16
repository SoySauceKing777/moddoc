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

import json
import itertools
import os
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import discovery_leads
import model_graph as mg
import model_schema as ms

ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = int(os.environ.get("QM_WORKBENCH_PORT", "8765"))
ACTION_TIMEOUT_SECONDS = int(os.environ.get("QM_WORKBENCH_ACTION_TIMEOUT", "1800"))

_ACTION_LOCK = threading.Lock()
_RUNS: dict[str, dict] = {}
_RUNS_LOCK = threading.Lock()
_RUN_IDS = itertools.count(1)

PROGRESS_MARKER = "@@PROGRESS@@ "

# Actions that take minutes and stream progress, versus ones that return at once.
LONG_ACTIONS = frozenset({"research", "refine"})
MUTATING_ACTIONS = frozenset({
    "approve", "research", "refine", "flag-gap", "clear-gap", "set-field",
})


def build_command(action: str, *, query: str = "", approver: str = "",
                  field: str = "", value: str = "",
                  applicable: bool = False) -> list[str]:
    """Map one allow-listed action onto one command line.

    Every argument is validated here rather than at the call site: the browser
    must never be able to put an arbitrary token on a command line, and a new
    action must be added to this table to exist at all.
    """
    if action in {"approve", "research", "refine", "flag-gap",
                  "clear-gap", "set-field"} and not query:
        raise ValueError("A model is required for this action.")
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
        "research": [sys.executable, "model_research.py", "research", query,
                     "--progress-json", *(("--field", field) if field else ())],
        "refine": [sys.executable, "model_research.py", "refine", query,
                   "--progress-json", *(("--field", field) if field else ())],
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

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        try:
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
        if self.path == "/api/discovery-leads":
            self._json(200, {"ok": True, "leads": discovery_leads.read()})
            return
        if self.path == "/api/schema":
            self._json(200, {"ok": True, "fields": list(ms.CORE_FIELDS),
                             "research_fields": list(ms.RESEARCH_FIELDS),
                             "gloss": dict(ms.FIELD_GLOSS),
                             "shapes": dict(ms.FIELD_VALUE_SHAPES),
                             "review_statuses": list(ms.REVIEW_STATUSES)})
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


def main() -> None:
    mg.harden_stdio()
    try:
        server = WorkbenchServer((HOST, PORT), WorkbenchHandler)
    except OSError as exc:
        print(f"Port {PORT} is already in use: {exc}. Another workbench is still "
              f"running - stop it first, or set QM_WORKBENCH_PORT.", file=sys.stderr)
        raise SystemExit(1) from exc
    if not mg.VIEW_JSON_PATH.exists():
        subprocess.run(build_command("export"), cwd=ROOT, env=_env(),
                       capture_output=True)
    print(f"Quant Model Workbench running at "
          f"http://{HOST}:{PORT}/quant_model_view.html")
    server.serve_forever()


if __name__ == "__main__":
    main()
