"""HTTP compatibility layer for the new workflow, leaving internal tools intact."""
from __future__ import annotations
import json
from urllib.parse import urlparse
from pathlib import Path
import model_cards
import model_schema as ms
from workflow_service import Workflow
from pricing_engine import ADAPTERS
from report_templates import render_report, export_pdf

_service = None


def service():
    global _service
    if _service is None:
        _service = Workflow()
        _service.recover_interrupted()
    return _service


def handle(handler, method):
    path = urlparse(handler.path).path
    if not path.startswith("/api/workflow/"): return False
    try:
        origin = handler.headers.get("Origin")
        if origin and urlparse(origin).netloc != handler.headers.get("Host"):
            raise ValueError("Cross-origin workflow actions are not allowed")
        workflow = service()
        parts = path[len("/api/workflow/"):].strip("/").split("/")
        resource, identifier = parts[0], parts[1] if len(parts)>1 else None
        if method == "GET":
            if resource == "cards": result = model_cards.get_card(identifier) if identifier else model_cards.list_cards()
            elif resource == "engines": result = ADAPTERS
            elif resource == "report" and len(parts)>2:
                snapshot = workflow.store.get("report",identifier)
                if parts[2]=="preview":
                    content, mime = render_report(snapshot).encode("utf-8"), "text/html; charset=utf-8"
                elif parts[2]=="pdf":
                    target = workflow.artifacts / (snapshot["id"] + ".pdf")
                    content, mime = export_pdf(snapshot,target).read_bytes(), "application/pdf"
                else: raise KeyError("Unknown export format")
                handler.send_response(200)
                handler.send_header("Content-Type",mime)
                handler.send_header("Content-Length",str(len(content)))
                handler.end_headers(); handler.wfile.write(content)
                return True
            elif resource in ("submission","binding","job","report","benchmark","card_snapshot","pricing_run"):
                result = workflow.store.get(resource,identifier) if identifier else workflow.store.list(resource)
            else: raise KeyError("Unknown resource")
        else:
            length = int(handler.headers.get("Content-Length","0"))
            if length<=0 or length>70*1024*1024: raise ValueError("Invalid request size")
            payload = json.loads(handler.rfile.read(length))
            if resource=="submission" and identifier is None:
                result = workflow.upload(payload["name"],payload["content"])
            elif resource=="binding": result = workflow.bind(payload["submission_id"],payload)
            elif resource=="benchmark": result = workflow.save_benchmark(payload)
            elif resource=="job" and identifier and parts[-1]=="cancel": result=workflow.cancel(identifier)
            elif resource=="job": result=workflow.start(payload["submission_id"],payload["benchmark_id"])
            elif resource=="cards" and identifier and parts[-1]=="approve":
                result=model_cards.approve_card(identifier,payload["reviewer"],workflow.store)
            elif resource=="cards":
                result=model_cards.save_card(payload["card"],reviewer=payload["reviewer"],store=workflow.store,expected_revision=payload.get("expected_revision"))
            else: raise KeyError("Unknown action")
        handler._json(200,{"ok":True,"result":result})
    except KeyError as exc: handler._json(404,{"ok":False,"error":str(exc)})
    except (ValueError,TypeError) as exc: handler._json(422,{"ok":False,"error":str(exc)})
    except Exception as exc: handler._json(500,{"ok":False,"error":str(exc)})
    return True
