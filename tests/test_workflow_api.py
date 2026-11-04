"""HTTP status truthfulness. 404 means the record is missing, 422 means the
caller can fix the request, 500 means the server broke - and no branch is
allowed to lie: a missing payload field is not a 404, an unbound submission is
not a server fault, and an error body is never empty.
"""

from __future__ import annotations

import base64
import io
import json

import pytest
from openpyxl import Workbook

import workflow_api
from conftest import offline_inference
from workflow_service import Workflow


class FakeHandler:
    def __init__(self, path, payload=None):
        self.path = path
        body = json.dumps(payload).encode() if payload is not None else b""
        self.rfile = io.BytesIO(body)
        self.headers = {"Content-Length": str(len(body))}
        self.response = None

    def _json(self, status, body):
        self.response = (status, body)


@pytest.fixture
def api(tmp_path, monkeypatch):
    service = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=offline_inference)
    monkeypatch.setattr(workflow_api, "_service", service)
    return service


def call(path, payload=None):
    handler = FakeHandler(path, payload)
    assert workflow_api.handle(handler, "POST" if payload is not None else "GET")
    return handler.response


def upload_content(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet["A1"] = "notional"
    sheet["B1"] = 1_000_000
    sheet["D1"] = "=B1*2"
    path = tmp_path / "u.xlsx"
    book.save(path)
    return base64.b64encode(path.read_bytes()).decode()


def test_recipe_candidates_and_the_catalogue_are_readable(api):
    from conftest import build_catalogue
    build_catalogue()
    status, body = call("/api/workflow/recipe_candidate")
    assert status == 200 and body["result"] == []
    status, body = call("/api/workflow/catalogue")
    assert status == 200 and "BinomialVanillaEngine" in body["result"]["available"]


def test_a_pricer_search_needs_a_requester_and_a_known_submission(api):
    status, body = call("/api/workflow/submission/nope/search-pricer", {})
    assert status == 422 and "requested_by" in body["error"]
    status, body = call("/api/workflow/submission/nope/search-pricer", {"requested_by": "A Reviewer"})
    assert status == 404 and "Unknown submission" in body["error"]


def test_recipe_review_actions_name_their_missing_pieces(api):
    status, body = call("/api/workflow/recipe_candidate/nope/approve", {})
    assert status == 422 and "reviewer" in body["error"]
    status, body = call("/api/workflow/recipe_candidate/nope/approve", {"reviewer": "A Reviewer"})
    assert status == 404 and "Unknown recipe_candidate" in body["error"]
    status, body = call("/api/workflow/recipe_candidate/nope/reject", {"reviewer": "A Reviewer", "reason": "x"})
    assert status == 404


def test_a_genuinely_missing_record_is_404(api):
    status, body = call("/api/workflow/submission/does-not-exist")
    assert status == 404
    assert "Unknown submission" in body["error"]


def test_an_unknown_resource_is_404(api):
    status, body = call("/api/workflow/telemetry")
    assert status == 404
    assert body["error"]


def test_a_missing_payload_field_is_the_callers_422_not_a_404(api):
    status, body = call("/api/workflow/submission", {})
    assert status == 422
    assert body["error"] == "Missing field: name"


def test_an_unbound_submission_is_a_422_with_the_missing_step_named(api, tmp_path):
    submission = api.upload("u.xlsx", upload_content(tmp_path))
    status, body = call("/api/workflow/job", {"submission_id": submission["id"], "benchmark_id": "b-1"})
    assert status == 422
    assert "not bound" in body["error"]


def test_an_api_upload_defers_inference_off_the_http_thread(api, tmp_path):
    status, body = call("/api/workflow/submission", {"name": "u.xlsx", "content": upload_content(tmp_path)})
    assert status == 200
    assert body["result"]["state"] == "inferring"
    settled = api.wait_for_inference(body["result"]["id"], timeout=30)
    assert settled["state"] != "inferring"


def test_an_upload_carries_its_note_and_refuses_an_unsigned_one(api, tmp_path):
    status, body = call("/api/workflow/submission", {"name": "u.xlsx", "content": upload_content(tmp_path),
                                                     "note": "D1 is the value", "submitted_by": "A Reviewer"})
    assert status == 200
    assert body["result"]["submission_note"]["text"] == "D1 is the value"
    assert body["result"]["reviewer_guidance"][0] == {**body["result"]["reviewer_guidance"][0],
                                                      "by": "A Reviewer", "text": "D1 is the value", "source": "submission"}
    api.wait_for_inference(body["result"]["id"], timeout=30)
    status, body = call("/api/workflow/submission", {"name": "u.xlsx", "content": upload_content(tmp_path),
                                                     "note": "D1 is the value"})
    assert status == 422 and "name" in body["error"]
    status, body = call("/api/workflow/submission", {"name": "u.xlsx", "content": upload_content(tmp_path),
                                                     "note": "x" * 2001, "submitted_by": "A"})
    assert status == 422 and "2000" in body["error"]


def test_a_code_fault_is_an_honest_500_with_a_nonempty_message(api, monkeypatch):
    def broken(kind):
        raise KeyError("wrong key in a dict, not a missing record")
    monkeypatch.setattr(api.store, "list", broken)
    status, body = call("/api/workflow/submission")
    assert status == 500
    assert "KeyError" in body["error"]

    def silent(kind):
        raise TimeoutError()
    monkeypatch.setattr(api.store, "list", silent)
    status, body = call("/api/workflow/submission")
    assert status == 500
    assert body["error"] == "TimeoutError"


# ---------------------------------------------------------------------------
# The Documentation tab: one summary row per report, and the folder its PDF
# is in. The path always comes from the store, never from the request.
# ---------------------------------------------------------------------------

ISSUED = {"state": "issued", "reasons": [], "gaps": [], "findings": [], "complete": True,
          "summary": "Nothing open within the executed scope"}
HELD = {"state": "held", "gaps": [], "findings": [], "summary": "Validated; report held: the write-up is the template",
        "reasons": [{"code": "documentation", "text": "The documentation was not written for this workbook: TimeoutError",
                     "action": "Write the documentation again (the validation is kept)"}]}


def _analysis_report(api, tmp_path, *, pdf=True, assessment=ISSUED):
    report = api.store.put("report", {
        "template": "model_validation", "review_status": "Draft", "created_at": "2026-09-25T10:00:00+00:00",
        "submission": {"id": "sub-1", "original_name": "02_vanilla_contract.xlsx", "identity_basis": "established"},
        "documentation": {"title": "Fixed/floating interest-rate swap", "scope": "Fixed/floating IRS",
                          "completeness": {"technical": "complete", "gaps": []}},
        "run": {"validation": {"state": "completed", "counts": {"passed": 45}}}, "assessment": assessment})
    target = api.artifacts / f"{report['id']}.pdf"
    if pdf:
        target.write_bytes(b"%PDF-1.7 stub")
    api.store.put("job", {"state": "completed", "mode": "analysis", "report_id": report["id"],
                          "pdf_path": str(target) if pdf else None, "pdf_error": None if pdf else "no browser",
                          "created_at": "2026-09-25T10:00:00+00:00", "events": []})
    return report, target


def test_the_documents_index_summarises_each_report_and_where_its_pdf_is(api, tmp_path):
    report, target = _analysis_report(api, tmp_path)
    valuation = api.store.put("report", {"template": "cash_flow_discount", "review_status": "Draft",
                                         "created_at": "2026-09-25T11:00:00+00:00",
                                         "card_snapshot": {"label": "Vanilla Interest Rate Swap"},
                                         "submission": {"original_name": "swap.xlsx"},
                                         "run": {"state": "completed", "adapter": "fixed_float_irs",
                                                 "case_summary": {"total": 1, "completed": 1}}})
    status, body = call("/api/workflow/documents")
    assert status == 200
    rows = {row["id"]: row for row in body["result"]}
    doc = rows[report["id"]]
    assert doc["kind"] == "documentation" and doc["title"] == "Fixed/floating interest-rate swap"
    assert doc["workbook"] == "02_vanilla_contract.xlsx" and doc["state"] == "completed"
    assert doc["counts"] == {"passed": 45} and doc["completeness"] == "complete"
    assert doc["pdf"]["exists"] and doc["pdf"]["path"] == str(target.resolve())
    val = rows[valuation["id"]]
    assert val["kind"] == "valuation" and val["model"] == "Fixed/floating IRS"
    assert val["pdf"]["exists"] is False and val["counts"] == {"completed": 1}
    # No snapshot bodies ride along: the list is a summary, not the reports.
    assert "documentation" not in doc and "card_snapshot" not in val


def test_a_pdf_that_was_never_exported_says_why(api, tmp_path):
    report, _ = _analysis_report(api, tmp_path, pdf=False)
    doc = next(r for r in api.documents() if r["id"] == report["id"])
    assert doc["pdf"]["exists"] is False and doc["pdf"]["error"] == "no browser"


def test_show_in_folder_opens_the_stored_pdf_and_nothing_else(api, tmp_path, monkeypatch):
    import workflow_service
    report, target = _analysis_report(api, tmp_path)
    opened = []
    monkeypatch.setattr(workflow_service.subprocess, "Popen", lambda args, **kw: opened.append(args))
    status, body = call(f"/api/workflow/report/{report['id']}/reveal", {})
    assert status == 200 and body["result"]["path"] == str(target.resolve())
    assert len(opened) == 1 and str(target.resolve()) in " ".join(opened[0])
    # An id that is not a report is a 404, and nothing is opened.
    status, _ = call("/api/workflow/report/..%2F..%2Fwindows/reveal", {})
    assert status == 404 and len(opened) == 1


def test_show_in_folder_exports_a_missing_pdf_first(api, tmp_path, monkeypatch):
    import report_templates
    import workflow_service
    report, target = _analysis_report(api, tmp_path, pdf=False)
    monkeypatch.setattr(workflow_service.subprocess, "Popen", lambda args, **kw: None)
    exported = []

    def stub(snapshot, path, logo_uri=None):
        path.write_bytes(b"%PDF-1.7 stub"); exported.append(snapshot["id"])

    monkeypatch.setattr(report_templates, "export_pdf", stub)
    api.reveal(report["id"])
    assert exported == [report["id"]] and target.exists()


def test_a_pdf_exported_before_the_renderer_changed_is_exported_again(api, tmp_path, monkeypatch):
    """Report snapshots are immutable but their rendering is not: PDFs from
    before equations were typeset still printed pseudo-code, and were served
    from disk forever. One older than the rendering code is re-exported."""
    import os
    import report_templates
    import workflow_service
    report, target = _analysis_report(api, tmp_path)
    monkeypatch.setattr(workflow_service.subprocess, "Popen", lambda args, **kw: None)
    exported = []

    def stub(snapshot, path, logo_uri=None):
        path.write_bytes(b"%PDF-1.7 fresh"); exported.append(snapshot["id"])

    monkeypatch.setattr(report_templates, "export_pdf", stub)
    newest = max(s.stat().st_mtime for s in report_templates.RENDER_SOURCES)
    os.utime(target, (newest + 60, newest + 60))
    assert report_templates.pdf_is_current(target)
    api.reveal(report["id"])
    assert exported == [], "a current PDF is served as it is"
    os.utime(target, (newest - 60, newest - 60))
    assert not report_templates.pdf_is_current(target)
    api.reveal(report["id"])
    assert exported == [report["id"]] and target.read_bytes() == b"%PDF-1.7 fresh"


class DownloadHandler(FakeHandler):
    """Records a file response, which handle() writes directly."""

    def __init__(self, path):
        super().__init__(path)
        self.status, self.sent, self.wfile = None, {}, io.BytesIO()

    def send_response(self, status): self.status = status
    def send_header(self, key, value): self.sent[key] = value
    def end_headers(self): pass


def test_the_audit_workbook_downloads_for_a_model_validation_report_only(api, tmp_path, monkeypatch):
    """Written on demand when the analysis did not leave one, named after the
    submitted workbook; an evidence report has none, and says so."""
    import audit_workbook
    report, pdf = _analysis_report(api, tmp_path)
    written = []

    def stub(snapshot, target, calculate=True):
        target.write_bytes(b"PK audit"); written.append(snapshot["id"])
        return {"check": {"state": "verified"}}

    monkeypatch.setattr(audit_workbook, "write_audit_workbook", stub)
    handler = DownloadHandler(f"/api/workflow/report/{report['id']}/xlsx")
    assert workflow_api.handle(handler, "GET")
    assert handler.status == 200 and handler.wfile.getvalue() == b"PK audit"
    assert handler.sent["Content-Type"].endswith("spreadsheetml.sheet")
    assert handler.sent["Content-Disposition"] == f'attachment; filename="02_vanilla_contract - audit - {report["id"][:8]}.xlsx"'
    assert written == [report["id"]] and pdf.with_suffix(".xlsx").exists()
    doc = next(r for r in api.documents() if r["id"] == report["id"])
    assert doc["audit"]["exists"] and doc["audit"]["check"] == {"state": "verified"}
    handle = DownloadHandler(f"/api/workflow/report/{report['id']}/xlsx")
    workflow_api.handle(handle, "GET")
    assert written == [report["id"]], "a current audit workbook is served as it is"
    evidence = api.store.put("report", {"template": "system_test_evidence", "submission": {}, "results": {}})
    status, body = call(f"/api/workflow/report/{evidence['id']}/xlsx")
    assert status == 404 and "model-validation" in body["error"]


def test_a_report_the_framework_does_not_issue_serves_no_file(api, tmp_path, monkeypatch):
    """A held report is a record and a note: the PDF and the audit workbook are
    refused with the reason, even where a file was left on disk, and the
    preview is the note saying what to do."""
    import report_templates
    report, target = _analysis_report(api, tmp_path, assessment=HELD)
    monkeypatch.setattr(report_templates, "export_pdf", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no export")))
    for fmt in ("pdf", "xlsx"):
        status, body = call(f"/api/workflow/report/{report['id']}/{fmt}")
        assert status == 422 and "report is held" in body["error"] and "Write the documentation again" in body["error"]
    status, _ = call(f"/api/workflow/report/{report['id']}/reveal", {})
    assert status == 422
    handler = DownloadHandler(f"/api/workflow/report/{report['id']}/preview")
    assert workflow_api.handle(handler, "GET") and handler.status == 200
    note = handler.wfile.getvalue().decode()
    assert "Validated - the report is held" in note and "TimeoutError" in note and "section-1" not in note
    doc = next(r for r in api.documents() if r["id"] == report["id"])
    assert doc["assessment"]["state"] == "held" and doc["pdf"]["exists"] is False and "audit" not in doc
    status, body = call(f"/api/workflow/report/{report['id']}/redocument", {})
    assert status == 422 and "requested_by" in body["error"]


def test_threads_are_listed_and_read_as_one_conversation(api, tmp_path):
    submission = api.upload("u.xlsx", upload_content(tmp_path))
    status, body = call("/api/workflow/threads")
    assert status == 200 and body["result"][0]["id"] == submission["id"]
    status, body = call(f"/api/workflow/thread/{submission['id']}")
    assert status == 200
    assert [i["kind"] for i in body["result"]["items"]][:2] == ["upload", "inspection"]
    status, body = call("/api/workflow/thread/nope")
    assert status == 404


def test_thread_actions_name_their_missing_pieces(api, tmp_path):
    submission = api.upload("u.xlsx", upload_content(tmp_path))
    base = f"/api/workflow/thread/{submission['id']}"
    status, body = call(base + "/ask", {"text": "Why?"})
    assert status == 422 and "author" in body["error"]
    status, body = call(base + "/confirm", {})
    assert status == 422 and "reviewer" in body["error"]
    # Not identified, so there is nothing to confirm - the caller's 422, never a 500.
    status, body = call(base + "/confirm", {"reviewer": "A Reviewer"})
    assert status == 422
    status, body = call(base + "/reidentify", {"requested_by": "A Reviewer", "budget_usd": "lots"})
    assert status == 422 and "budget_usd" in body["error"]
    status, body = call(base + "/reidentify", {"requested_by": "A Reviewer", "guidance": ["not", "text"]})
    assert status == 422
    status, body = call(base + "/reidentify", {"requested_by": "A Reviewer", "guidance": "D1 is the value"})
    assert status == 200 and body["result"]["state"] == "inferring"
    api.wait_for_inference(submission["id"])
    record = api.store.get("submission", submission["id"])
    assert record["reviewer_guidance"][0] == {**record["reviewer_guidance"][0], "by": "A Reviewer", "text": "D1 is the value"}


def test_naming_todays_market_says_what_is_missing_or_wrong(api, tmp_path, monkeypatch):
    status, body = call("/api/workflow/thread/nope/live-market", {"reviewer": "A Reviewer"})
    assert status == 422 and "series" in body["error"]
    status, body = call("/api/workflow/thread/nope/live-market", {"series": None})
    assert status == 422 and "reviewer" in body["error"]
    status, body = call("/api/workflow/thread/nope/live-market", {"series": None, "reviewer": "A Reviewer"})
    assert status == 404
    submission = api.upload("u.xlsx", upload_content(tmp_path))
    status, body = call(f"/api/workflow/thread/{submission['id']}/live-market",
                        {"series": {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, "reviewer": "A Reviewer"})
    assert status == 422 and "cannot be tested on the live market" in body["error"]
