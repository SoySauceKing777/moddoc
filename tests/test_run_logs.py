"""A run's log leaves nothing out and invents nothing.

The conversation view caps and folds; the log is the record. These guard that
it carries the agent's own words (not typeset HTML), every cell behind a
grouped blocker, each job's timestamped events and worker errors, every test,
who said what - and that a suggested step is logged as a suggestion, never as
something done.
"""
from __future__ import annotations

import io
import json

import pytest

import run_logs
import thread_assistant
import workflow_api
from test_workflow_service import presumed_inference, workbook_bytes
from test_workflow_threads import flow_with
from workbench_store import MissingRecord, now


@pytest.fixture
def flow(tmp_path):
    return flow_with(tmp_path, presumed_inference(explanation="Price is S e^{-qT} N(d1) - K e^{-rT} N(d2) in D1."))


def answered(flow, monkeypatch, submission_id):
    monkeypatch.setattr(thread_assistant, "call_agent", lambda context, config: {"cost_usd": 0.02, "response": {
        "answer": "It is presumed because the second leg is never valued.",
        "suggested_action": {"kind": "confirm_identity", "guidance": "", "budget_usd": 0, "reason": "You agreed."}}})
    return flow.wait_for_answer(flow.ask(submission_id, author="A Reviewer", text="Why presumed?")["id"])


def test_the_log_quotes_the_record_in_order_with_who_said_what(flow, tmp_path, monkeypatch):
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    answered(flow, monkeypatch, submission["id"])
    flow.reinspect(submission["id"], guidance="D1 is the premium", requested_by="B Reviewer")
    log = run_logs.collect(flow.store, submission["id"], artifacts=flow.artifacts)
    kinds = [e["kind"] for e in log["timeline"]]
    assert kinds == ["upload", "inspection", "identification", "question", "answer", "correction", "identification"]
    assert not any(k.endswith("_html") for e in log["timeline"] for k in e)
    first = log["timeline"][2]
    assert first["explanation"] == "Price is S e^{-qT} N(d1) - K e^{-rT} N(d2) in D1."    # the words, not MathML
    assert first["missing_information"] == ["The second leg is never valued"]
    assert first["superseded"] is True
    assert log["timeline"][-1]["guidance"] == ["D1 is the premium"]
    text = run_logs.markdown(log)
    assert "### " in text and "Question — A Reviewer" in text and "Correction — B Reviewer" in text
    assert "> D1 is the premium" in text
    assert "Suggested step (not taken by the assistant): Confirm this identity and run validation" in text
    assert "Replaced by a later identification" in text
    assert json.loads(run_logs.to_json(log))["run"]["submission_id"] == submission["id"]


def test_jobs_carry_their_events_tests_and_worker_errors(flow, tmp_path):
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    job = flow.confirm(submission["id"], reviewer="A Reviewer")
    report = flow.store.put("report", {"template": "model_validation", "created_at": now(),
        "documentation": {"title": "Presumed test model", "completeness": {"technical": "partial", "gaps": ["No source"]}},
        "run": {"validation": {"state": "failed", "counts": {"failed": 1, "passed": 1},
            "tests": [{"id": "workbook_structure", "category": "static", "status": "failed", "expected": "clean",
                       "actual": [f"Greeks!J{r}: unsupported ['MTHNORMAL']" for r in range(1, 31)], "reason": ""},
                      {"id": "base_valuation", "category": "numerical", "status": "passed", "expected": 1.0,
                       "actual": 1.0, "reason": ""}]}, "framework": {"value": 10.45, "currency": "ZAR"}}})
    flow.store.transact("job", job["id"], lambda j: {**j, "state": "completed", "report_id": report["id"],
                                                     "events": [{"at": "2026-10-05T08:00:00", "message": "Pricing"}]})
    logs = flow.artifacts / "jobs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / f"{job['id']}.stderr.log").write_text("Traceback: boom\n" + "x" * 5000, encoding="utf-8")
    log = run_logs.collect(flow.store, submission["id"], artifacts=flow.artifacts)
    analysis = next(e for e in log["timeline"] if e["kind"] == "analysis")
    assert analysis["reviewed_by"] == "A Reviewer"
    assert analysis["events"] == [{"at": "2026-10-05T08:00:00", "message": "Pricing"}]
    assert [t["id"] for t in analysis["result"]["tests"]] == ["workbook_structure", "base_valuation"]
    assert analysis["result"]["tests"][0]["reason"] == "30 cells call MTHNORMAL"
    assert analysis["worker_stderr"]["truncated"] and len(analysis["worker_stderr"]["tail"]) == run_logs.STDERR_TAIL
    text = run_logs.markdown(log)
    assert "2026-10-05 08:00:00 UTC — Pricing" in text
    assert "| workbook_structure | static | failed |" in text
    assert "Worker stderr" in text and "```" in text


def test_every_blocked_cell_is_listed_not_the_first_eight(tmp_path):
    flow = flow_with(tmp_path)
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    cells = [f"Greeks!J{r}: unsupported ['MTHNORMAL']" for r in range(1, 28)]
    flow.store.transact("submission", submission["id"], lambda s: {**s, "blocked": cells})
    [group] = next(e for e in run_logs.collect(flow.store, submission["id"])["timeline"] if e["kind"] == "inspection")["blockers"]
    assert group["count"] == 27 and len(group["cells"]) == 27 and group["more"] == 0
    # The page still shows eight.
    assert len(flow.thread(submission["id"])["items"][1]["blockers"][0]["cells"]) == 8


def test_an_older_snapshot_with_only_rendered_text_is_read_back_as_text(tmp_path):
    flow = flow_with(tmp_path)
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    message = next(m for m in flow.store.list("thread_message") if m["kind"] == "identification")
    item = {k: v for k, v in message["item"].items() if k not in ("explanation", "missing_information")}
    item["explanation_html"] = "Uses <code class=\"cell-formula\">B5&amp;B6</code> only"
    flow.store.put("thread_message", {**message, "item": item}, message["id"])
    entry = next(e for e in run_logs.collect(flow.store, submission["id"])["timeline"] if e["kind"] == "identification")
    assert entry["explanation"] == "Uses B5&B6 only"


def test_a_run_is_found_by_a_unique_prefix_only(tmp_path):
    flow = flow_with(tmp_path)
    one = flow.upload("a.xlsx", workbook_bytes(tmp_path))
    assert run_logs.resolve(flow.store, one["id"][:10]) == one["id"]
    with pytest.raises(MissingRecord):
        run_logs.resolve(flow.store, "zzzz")
    flow.store.put("submission", {**one, "original_name": "twin"}, one["id"][:4] + "f" * 28)
    flow.store.put("submission", {**one, "original_name": "twin"}, one["id"][:4] + "e" * 28)
    with pytest.raises(MissingRecord, match="give more of the id"):
        run_logs.resolve(flow.store, one["id"][:4] + "")


def test_the_cli_writes_the_file_and_says_where(tmp_path, capsys):
    flow = flow_with(tmp_path)
    submission = flow.upload("Book One.xlsx", workbook_bytes(tmp_path))
    run_logs.main([submission["id"][:12], "--database", str(flow.store.path), "--out", str(tmp_path / "log.md")])
    assert (tmp_path / "log.md").read_text(encoding="utf-8").startswith("# Run log — Book One.xlsx")
    run_logs.main([submission["id"], "--database", str(flow.store.path), "--json", "--out", "-"])
    assert json.loads(capsys.readouterr().out.split("\n", 1)[1])["log_version"] == "run-log.v1"


class FileHandler:
    def __init__(self, path):
        self.path, self.headers, self.wfile = path, {}, io.BytesIO()
        self.status, self.sent, self.response = None, {}, None

    def send_response(self, status): self.status = status
    def send_header(self, key, value): self.sent[key] = value
    def end_headers(self): pass
    def _json(self, status, body): self.response = (status, body)


def test_the_log_downloads_from_the_api(tmp_path, monkeypatch):
    flow = flow_with(tmp_path)
    monkeypatch.setattr(workflow_api, "_service", flow)
    submission = flow.upload("Book One.xlsx", workbook_bytes(tmp_path))
    handler = FileHandler(f"/api/workflow/thread/{submission['id']}/log")
    assert workflow_api.handle(handler, "GET")
    assert handler.status == 200 and handler.sent["Content-Type"].startswith("text/markdown")
    assert handler.sent["Content-Disposition"] == f'attachment; filename="run-log_Book_One_{submission["id"][:8]}.md"'
    assert handler.wfile.getvalue().decode("utf-8").startswith("# Run log")
    handler = FileHandler(f"/api/workflow/thread/{submission['id']}/log?format=json")
    workflow_api.handle(handler, "GET")
    assert json.loads(handler.wfile.getvalue())["run"]["file"] == "Book One.xlsx"
    handler = FileHandler(f"/api/workflow/thread/{submission['id']}/log?format=pdf")
    workflow_api.handle(handler, "GET")
    assert handler.response[0] == 422
    handler = FileHandler("/api/workflow/thread/nope/log")
    workflow_api.handle(handler, "GET")
    assert handler.response[0] == 404


def test_naming_todays_market_is_logged_with_who_named_it(flow, tmp_path):
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    flow._note(submission["id"], "live_market", "A Reviewer", "Test every validation on the live market: spot NPN.JO",
               series={"spot": "NPN.JO"})
    text = run_logs.markdown(run_logs.collect(flow.store, submission["id"], artifacts=flow.artifacts))
    assert "The live market series — A Reviewer" in text and "> Test every validation on the live market: spot NPN.JO" in text
