"""HTTP compatibility layer for the new workflow, leaving internal tools intact."""
from __future__ import annotations
import json
import re
from urllib.parse import parse_qs, urlparse
from pathlib import Path
import model_cards
import model_schema as ms
from workbench_store import MissingRecord
from workflow_service import Workflow
from pricing_engine import ADAPTERS
from report_templates import render_report, export_pdf, pdf_is_current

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


def _send(handler, content, mime, *, attachment=None):
    handler.send_response(200)
    handler.send_header("Content-Type", mime)
    if attachment: handler.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
    handler.send_header("Content-Length", str(len(content)))
    handler.end_headers(); handler.wfile.write(content)
    return True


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
            elif resource == "documents": result = workflow.documents()
            elif resource == "report" and len(parts)>2:
                snapshot = workflow.store.get("report",identifier)
                from assessment import of_report
                verdict = of_report(snapshot)
                if parts[2]=="preview" and verdict and verdict["state"]!="issued":
                    # Not a report: the short note saying why, and what to do.
                    from analysis_report import render_note
                    content, mime = render_note(snapshot, verdict).encode("utf-8"), "text/html; charset=utf-8"
                elif parts[2]=="preview":
                    content, mime = render_report(snapshot).encode("utf-8"), "text/html; charset=utf-8"
                elif parts[2] in ("pdf","xlsx") and verdict and verdict["state"]!="issued":
                    workflow.issued(snapshot)   # raises with the reason: 422, never a file
                elif parts[2]=="pdf":
                    # Reports are immutable, so an existing artifact is the
                    # same bytes a re-render would produce - until the
                    # rendering code changes (equations were once printed as
                    # pseudo-code). A PDF older than that code is re-exported;
                    # otherwise it is served instead of re-driving a browser.
                    target = workflow.pdf_path(snapshot["id"])
                    if not pdf_is_current(target): export_pdf(snapshot,target)
                    content, mime = target.read_bytes(), "application/pdf"
                elif parts[2]=="xlsx":
                    # The run rebuilt in live Excel formulas. Written with the
                    # analysis; re-written here when missing or older than the
                    # code that lays it out, like the PDF.
                    _, target = workflow.audit_workbook(snapshot["id"])
                    content = target.read_bytes()
                    mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    stem = Path(str((snapshot.get("submission") or {}).get("original_name") or "workbook")).stem
                    disposition = f'attachment; filename="{re.sub(r"[^A-Za-z0-9 ._-]", "_", stem)} - audit - {snapshot["id"][:8]}.xlsx"'
                else: raise MissingRecord("Unknown export format")
                handler.send_response(200)
                handler.send_header("Content-Type",mime)
                if parts[2]=="xlsx": handler.send_header("Content-Disposition",disposition)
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
            elif resource == "catalogue":
                # What the pricer-search agent may compose. Built on first use
                # in a subprocess; a build that fails is reported, not raised.
                import quantlib_catalogue
                try: result = quantlib_catalogue.summary(quantlib_catalogue.load())
                except quantlib_catalogue.CatalogueUnavailable as exc:
                    result = {"available": [], "unavailable": 0, "error": str(exc)}
            elif resource == "lessons":
                import agent_lessons
                result = agent_lessons.overview(workflow.store)
            elif resource == "threads": result = workflow.threads()
            elif resource == "submission" and identifier and len(parts) == 4 and parts[2] == "image":
                content, mime = workflow.evidence_image(identifier, parts[3])
                return _send(handler, content, mime)
            elif resource == "thread" and identifier and len(parts) > 2 and parts[2] == "market-data-template":
                content, name = workflow.market_data_template(identifier)
                return _send(handler, content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             attachment=name)
            elif resource == "thread" and identifier and len(parts) > 2 and parts[2] == "market-feed-snapshots":
                result = workflow.market_feed_snapshots(identifier)
            elif resource == "thread" and identifier and len(parts) == 4 and parts[2] == "market-feed-snapshot":
                result = workflow.market_feed_snapshot(identifier, parts[3])
            elif resource == "submission" and identifier and len(parts) > 2 and parts[2] == "rebuild":
                # The framework's copy of the workbook from the latest reading check.
                target = workflow.rebuild_path(identifier)
                stem = Path(str(workflow.store.get("submission", identifier).get("original_name") or "workbook")).stem
                return _send(handler, target.read_bytes(),
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             attachment=f'{re.sub(r"[^A-Za-z0-9 ._-]", "_", stem)} - framework copy.xlsx')
            elif resource == "thread" and identifier and len(parts) > 2 and parts[2] == "log":
                fmt = (parse_qs(urlparse(handler.path).query).get("format") or ["md"])[0]
                text, name, mime = workflow.run_log(identifier, fmt)
                content = text.encode("utf-8")
                handler.send_response(200)
                handler.send_header("Content-Type", mime)
                handler.send_header("Content-Disposition", f'attachment; filename="{name}"')
                handler.send_header("Content-Length", str(len(content)))
                handler.end_headers(); handler.wfile.write(content)
                return True
            elif resource == "thread" and identifier: result = workflow.thread(identifier)
            elif resource in ("submission","binding","job","report","benchmark","card_snapshot","pricing_run","recipe_candidate",
                              "lesson_proposal","agent_run"):
                result = workflow.store.get(resource,identifier) if identifier else workflow.store.list(resource)
            else: raise MissingRecord("Unknown resource")
        else:
            length = int(handler.headers.get("Content-Length","0"))
            if length<=0 or length>70*1024*1024: raise ValueError("Invalid request size")
            payload = json.loads(handler.rfile.read(length))
            if resource=="submission" and identifier is None:
                # The agent decision runs off this thread; the submission
                # returns immediately in state `inferring` and settles itself.
                result = workflow.upload(need(payload,"name"),need(payload,"content"),defer_inference=True,
                                         auto_analyse=bool(payload.get("auto_analyse")),
                                         submission_type=payload.get("submission_type") or "model",
                                         note=payload.get("note"), submitted_by=payload.get("submitted_by"))
            elif resource=="submission" and identifier and parts[-1]=="reinspect":
                result = workflow.reinspect(identifier,defer_inference=True)
            elif resource=="thread" and identifier and parts[-1]=="as-evidence":
                result = workflow.convert_to_evidence(identifier, requested_by=need(payload,"requested_by"))
            elif resource=="thread" and identifier and parts[-1]=="read-screenshots":
                result = workflow.read_screenshots(identifier, requested_by=need(payload,"requested_by"),
                                                   case_ids=payload.get("case_ids"))
            elif resource=="thread" and identifier and len(parts)==5 and parts[2]=="case" and parts[4]=="confirm":
                result = workflow.confirm_case(identifier, parts[3], reviewer=need(payload,"reviewer"),
                                               corrections=payload.get("corrections"))
            elif resource=="thread" and identifier and len(parts)==4 and parts[2]=="market-data" and parts[3]=="from-feed":
                result = workflow.market_data_from_feed(identifier, requested_by=need(payload,"requested_by"),
                                                        mapping=need(payload,"mapping"),
                                                        valuation_date=payload.get("valuation_date"))
            elif resource=="thread" and identifier and parts[-1]=="market-data":
                result = workflow.attach_market_data(identifier, content=need(payload,"content"),
                                                     uploaded_by=need(payload,"uploaded_by"))
            elif resource=="thread" and identifier and parts[-1]=="live-market":
                result = workflow.set_live_market(identifier, need(payload,"series"), reviewer=need(payload,"reviewer"),
                                                  run=payload.get("run", True) is not False)
            elif resource=="thread" and identifier and parts[-1]=="propose-recipes":
                result = workflow.propose_forward_recipes(identifier, requested_by=need(payload,"requested_by"))
            elif resource=="thread" and identifier and parts[-1]=="run-evidence":
                result = workflow.run_evidence(identifier, reviewed_by=need(payload,"reviewed_by"))
            elif resource=="thread" and identifier and parts[-1]=="ask":
                result = workflow.ask(identifier, author=need(payload,"author"), text=need(payload,"text"))
            elif resource=="thread" and identifier and parts[-1]=="confirm":
                result = workflow.confirm(identifier, reviewer=need(payload,"reviewer"))
            elif resource=="thread" and identifier and len(parts)==5 and parts[2]=="reading" and parts[4]=="adopt":
                result = workflow.adopt_reading(identifier, parts[3], reviewer=need(payload,"reviewer"), background=True)
            elif resource=="thread" and identifier and len(parts)==4 and parts[2]=="reading" and parts[3]=="retry":
                result = workflow.retry_reading(identifier, requested_by=need(payload,"requested_by"))
            elif resource=="thread" and identifier and len(parts)==4 and parts[2]=="reading" and parts[3]=="recheck":
                result = workflow.recheck_reading(identifier, background=True)
            elif resource=="thread" and identifier and len(parts)==4 and parts[2]=="reading" and parts[3]=="validate":
                result = workflow.validate_anyway(identifier, reviewer=need(payload,"reviewer"))
            elif resource=="thread" and identifier and parts[-1]=="reidentify":
                budget = payload.get("budget_usd")
                if budget is not None and (isinstance(budget, bool) or not isinstance(budget, (int, float))):
                    raise ValueError("budget_usd must be a number")
                result = workflow.reinspect(identifier, defer_inference=True, guidance=payload.get("guidance"),
                                            requested_by=need(payload,"requested_by"), budget_usd=budget)
            elif resource=="submission" and identifier and parts[-1]=="analyse":
                result = workflow.analyse(identifier,reviewed_by=payload.get('reviewed_by'))
            elif resource=="submission" and identifier and parts[-1]=="search-pricer":
                result = workflow.search_pricer(identifier, requested_by=need(payload,"requested_by"),
                                                feedback=payload.get("feedback"))
            elif resource=="recipe_candidate" and identifier and parts[-1]=="approve":
                result = workflow.approve_recipe(identifier, reviewer=need(payload,"reviewer"))
            elif resource=="recipe_candidate" and identifier and parts[-1]=="reject":
                result = workflow.reject_recipe(identifier, reviewer=need(payload,"reviewer"), reason=payload.get("reason",""))
            elif resource=="lessons" and len(parts)==3 and parts[2]=="propose":
                result = workflow.propose_lessons(identifier, requested_by=need(payload,"requested_by"))
            elif resource=="lessons" and len(parts)==3 and parts[2]=="draft":
                result = workflow.draft_lesson(identifier, author=need(payload,"author"), title=need(payload,"title"),
                                               text=need(payload,"text"), evidence=need(payload,"evidence"),
                                               category=payload.get("category","agent_contract"), note=payload.get("note",""))
            elif resource=="lessons" and len(parts)==4 and parts[3]=="retire":
                result = workflow.retire_lesson(identifier, parts[2], reviewer=need(payload,"reviewer"),
                                                reason=payload.get("reason",""))
            elif resource=="lesson_proposal" and identifier and parts[-1]=="approve":
                result = workflow.approve_lesson(identifier, reviewer=need(payload,"reviewer"),
                                                 title=payload.get("title"), text=payload.get("text"))
            elif resource=="lesson_proposal" and identifier and parts[-1]=="reject":
                result = workflow.reject_lesson(identifier, reviewer=need(payload,"reviewer"), reason=payload.get("reason",""))
            elif resource=="binding": result = workflow.bind(need(payload,"submission_id"),payload)
            elif resource=="benchmark": result = workflow.save_benchmark(payload)
            elif resource=="job" and identifier and parts[-1]=="cancel": result=workflow.cancel(identifier)
            elif resource=="report" and identifier and parts[-1]=="reveal": result=workflow.reveal(identifier)
            elif resource=="report" and identifier and parts[-1]=="redocument":
                result=workflow.redocument(identifier, requested_by=need(payload,"requested_by"))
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
