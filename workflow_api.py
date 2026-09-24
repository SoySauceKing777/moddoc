"""HTTP compatibility layer for the new workflow, leaving internal tools intact."""
from __future__ import annotations
import json
from urllib.parse import urlparse
from pathlib import Path
import model_cards
import model_schema as ms
from workbench_store import MissingRecord
from workflow_service import Workflow
from pricing_engine import ADAPTERS
from report_templates import render_report, export_pdf

_service = None


def service():
    global _service
    if _service is None:
        import sqlite3
        from workbench_store import DEFAULT_DATABASE
        try:
            _service = Workflow()
            _service.recover_interrupted()
        except sqlite3.DatabaseError as exc:
            raise RuntimeError(f"Store unavailable ({exc}); move {DEFAULT_DATABASE} aside and restart") from exc
    return _service


def need(payload, key):
    """A missing request field is the caller's 422, never a 404 or a 500."""
    if not isinstance(payload, dict) or key not in payload:
        raise ValueError(f"Missing field: {key}")
    return payload[key]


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
                    # Reports are immutable, so an existing artifact is the
                    # same bytes a re-render would produce - serve it instead
                    # of re-driving a browser on the HTTP thread every time.
                    target = workflow.artifacts / (snapshot["id"] + ".pdf")
                    if not target.exists(): export_pdf(snapshot,target)
                    content, mime = target.read_bytes(), "application/pdf"
                else: raise MissingRecord("Unknown export format")
                handler.send_response(200)
                handler.send_header("Content-Type",mime)
                handler.send_header("Content-Length",str(len(content)))
                handler.end_headers(); handler.wfile.write(content)
                return True
            elif resource == "submission" and len(parts)>2 and parts[2]=="cases":
                # A store read, not a re-inspection: `upload` already persisted
                # the whole inspection, and re-walking the workbook to answer a
                # GET would re-walk 50 MB.
                record = workflow.store.get("submission", identifier)
                result = {k: record.get(k) for k in ("state","case_table","case_tables","unmapped_columns",
                                                     "ambiguous_inputs","ambiguous_structure","unresolved",
                                                     "overrides","suggested_inputs","adapter_candidates",
                                                     "inference","inference_evidence","pricing_blockers","pricing_readiness",
                                                     "identity_basis","inferred_model_name")}
            elif resource in ("submission","binding","job","report","benchmark","card_snapshot","pricing_run"):
                result = workflow.store.get(resource,identifier) if identifier else workflow.store.list(resource)
            else: raise MissingRecord("Unknown resource")
        else:
            length = int(handler.headers.get("Content-Length","0"))
            if length<=0 or length>70*1024*1024: raise ValueError("Invalid request size")
            payload = json.loads(handler.rfile.read(length))
            if resource=="submission" and identifier is None:
                # The agent decision runs off this thread; the submission
                # returns immediately in state `inferring` and settles itself.
                result = workflow.upload(need(payload,"name"),need(payload,"content"),defer_inference=True)
            elif resource=="submission" and identifier and parts[-1]=="reinspect":
                result = workflow.reinspect(identifier,defer_inference=True)
            elif resource=="submission" and identifier and parts[-1]=="analyse":
                result = workflow.analyse(identifier,reviewed_by=payload.get('reviewed_by'))
            elif resource=="binding": result = workflow.bind(need(payload,"submission_id"),payload)
            elif resource=="benchmark": result = workflow.save_benchmark(payload)
            elif resource=="job" and identifier and parts[-1]=="cancel": result=workflow.cancel(identifier)
            elif resource=="job":
                # `cases: "workbook"` runs everything the submission itself
                # carries, so a client with twenty cases does not enumerate
                # twenty ids by hand.
                identifiers = payload.get("benchmark_ids")
                if payload.get("cases") == "workbook":
                    bound = workflow.store.get("submission", need(payload,"submission_id"))
                    if not bound.get("binding_id"): raise ValueError("Submission is not bound")
                    identifiers = workflow.store.get("binding", bound["binding_id"]).get("case_benchmark_ids")
                    if not identifiers: raise ValueError("This submission carries no case table")
                result=workflow.start(need(payload,"submission_id"), identifiers or need(payload,"benchmark_id"))
            elif resource=="cards" and identifier and parts[-1]=="approve":
                result=model_cards.approve_card(identifier,need(payload,"reviewer"),workflow.store)
            elif resource=="cards":
                result=model_cards.save_card(need(payload,"card"),reviewer=need(payload,"reviewer"),store=workflow.store,expected_revision=payload.get("expected_revision"))
            else: raise MissingRecord("Unknown action")
        handler._json(200,{"ok":True,"result":result})
    except MissingRecord as exc: handler._json(404,{"ok":False,"error":str(exc) or "Not found"})
    except (ValueError,TypeError) as exc: handler._json(422,{"ok":False,"error":str(exc) or type(exc).__name__})
    except Exception as exc:
        # A bare KeyError here is a code fault, not a missing record: say so
        # honestly, keep the traceback on the server's stderr.
        import sys, traceback
        traceback.print_exc(file=sys.stderr)
        handler._json(500,{"ok":False,"error":f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__})
    return True
