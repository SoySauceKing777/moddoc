"""Local-only action bridge for quant_model_view.html.

Serves the static workbench and exposes a deliberately small, allow-listed API.
It does not accept shell commands from the browser; each action maps to one
known project operation.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import discovery_leads
import quant_model_graph as qmg
import research_pipeline as rp


ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = int(os.environ.get("QM_WORKBENCH_PORT", "8765"))
ACTION_TIMEOUT_SECONDS = int(os.environ.get("QM_WORKBENCH_ACTION_TIMEOUT", "900"))
_ACTION_LOCK = threading.Lock()


def _last_json_object(text: str) -> dict | None:
    """Extract the final JSON object printed by a project CLI."""
    decoder = json.JSONDecoder()
    found = None
    for index, character in enumerate(text):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and any(
            key in value for key in ("status", "action", "resolved", "markers_added")
        ):
            found = value
    return found


def execute_project_action(action: str, query: str = "", approver: str = "Workbench user",
                           field: str = "") -> tuple[int, dict]:
    """Execute one allow-listed action and return an HTTP status/payload pair."""
    if action in {"validate", "approve", "refine"} and not query:
        raise ValueError("A model is required for this action.")
    # The refiner otherwise re-picks the highest-priority gap every call, so a
    # field that cannot be resolved starves the rest of its model forever.
    # Allow-listed like every other argument here: the browser never gets to
    # put an arbitrary token on a command line.
    if field and field not in rp.CANONICAL_FIELDS:
        raise ValueError("Field is not allowed.")
    commands = {
        "export": [sys.executable, "quant_model_graph.py", "export"],
        "validate": [sys.executable, "quant_model_graph.py", "validate", query],
        "approve": [sys.executable, "quant_model_agent.py", "approve", query,
                    "--approver", approver],
        "refine": [sys.executable, "quant_model_refiner.py", "refine", query,
                   "--max-fields", "1",
                   *(("--field", field) if field else ())],
    }
    if action not in commands:
        raise ValueError("Action is not allowed.")
    env = os.environ.copy()
    # Windows Store Python otherwise inherits a legacy CP-1252 console. A
    # perfectly valid scholarly claim containing symbols such as ≈ can then be
    # saved to RDF but fail while printing the JSON report, preventing export.
    env.setdefault("PYTHONUTF8", "1")
    if action == "refine":
        env["QM_REFINER_CONCURRENCY"] = "1"
        # Keep the browser-launched path self-contained. These are defaults,
        # not overrides: an operator can still set tighter or larger limits
        # before starting the workbench.
        env.setdefault("QM_REFINER_FIELD_BUDGET_USD", "1.00")
        env.setdefault("QM_REFINER_VERIFY_BUDGET_USD", "1.00")
        env.setdefault("QM_REFINER_FIELD_MAX_TURNS", "10")
        env.setdefault("QM_REFINER_VERIFY_MAX_TURNS", "12")
        env.setdefault("QM_REFINER_TIMEOUT", "300")
    completed = subprocess.run(
        commands[action], cwd=ROOT, env=env, text=True,
        encoding="utf-8", errors="replace",
        capture_output=True, timeout=ACTION_TIMEOUT_SECONDS,
    )
    output = (
        completed.stdout
        + ("\n" + completed.stderr if completed.stderr else "")
    ).strip()
    report = _last_json_object(output)
    exported = False
    if (
        action == "refine"
        and completed.returncode == 0
        and report
        and report.get("resolved")
    ):
        export = subprocess.run(
            commands["export"], cwd=ROOT, env=env, text=True,
            encoding="utf-8", errors="replace",
            capture_output=True, timeout=ACTION_TIMEOUT_SECONDS,
        )
        export_output = (
            export.stdout + ("\n" + export.stderr if export.stderr else "")
        ).strip()
        if export.returncode != 0:
            return 500, {
                "ok": False,
                "action": action,
                "error": "Research updated the graph, but the workbench export failed.",
                "output": (output + "\n" + export_output)[-12000:],
                "report": report,
            }
        output = (output + "\n" + export_output).strip()
        exported = True
    return (200 if completed.returncode == 0 else 422), {
        "ok": completed.returncode == 0,
        "action": action,
        "output": output[-12000:],
        "report": report,
        "exported": exported,
    }


class WorkbenchServer(ThreadingHTTPServer):
    """Refuses to start when a workbench is already bound to the port.

    ThreadingHTTPServer sets ``allow_reuse_address``, which on Windows means
    SO_REUSEADDR lets a SECOND process bind a port another process is already
    listening on. Both then accept connections and the OS picks between them
    per connection, so a browser can silently reach an older server running
    older code - which is how an already-fixed defect appeared to persist.
    Binding exclusively turns that into a startup error the operator can see.
    """

    allow_reuse_address = False


class WorkbenchHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        if self.path == "/api/discovery-lead":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length) or b"{}")
                lead = discovery_leads.add(
                    request.get("model"), request.get("field"),
                    request.get("statement"), request.get("url", ""),
                    request.get("origin", "AI Overview"), request.get("urls"),
                )
                self._json(201, {"ok": True, "lead": lead})
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"ok": False, "error": str(exc)})
            return
        if self.path != "/api/action":
            self._json(404, {"ok": False, "error": "unknown endpoint"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length) or b"{}")
            action = str(request.get("action", ""))
            query = str(request.get("query", "")).strip()
            approver = str(request.get("approver", "Workbench user")).strip()
            field = str(request.get("field", "")).strip()
            if not _ACTION_LOCK.acquire(blocking=False):
                self._json(409, {
                    "ok": False,
                    "error": "Another workbench action is still running. Wait for it to finish.",
                })
                return
            try:
                status, payload = execute_project_action(
                    action, query, approver, field,
                )
            finally:
                _ACTION_LOCK.release()
            self._json(status, payload)
        except subprocess.TimeoutExpired:
            self._json(504, {
                "ok": False,
                "error": f"Action timed out after {ACTION_TIMEOUT_SECONDS} seconds.",
            })
        except (ValueError, json.JSONDecodeError) as exc:
            self._json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - surface local action errors
            self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        if self.path == "/api/discovery-leads":
            self._json(200, {"ok": True, "leads": discovery_leads.read()})
            return
        super().do_GET()


if __name__ == "__main__":
    qmg.harden_stdio()
    try:
        server = WorkbenchServer((HOST, PORT), WorkbenchHandler)
    except OSError as exc:
        print(
            f"Port {PORT} is already in use: {exc}. Another workbench is still "
            f"running - stop it first, or set QM_WORKBENCH_PORT.",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc
    print(f"Quant Model Workbench running at http://{HOST}:{PORT}/quant_model_view.html")
    server.serve_forever()
