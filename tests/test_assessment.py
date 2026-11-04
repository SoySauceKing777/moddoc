"""The framework knows when not to produce a report, and says what it did not establish.

The reviewer's rule (2026-10-20) is strict: a run that cannot say anything
about THIS workbook's numbers, or whose write-up is not about it, produces a
note, never a report. These tests hold each withholding reason, the held state
a finished validation waits in for its documentation, the "Write documentation
again" path that reuses that validation, and the register of gaps every issued
report carries at the top.
"""
from __future__ import annotations

import copy
import math
from pathlib import Path

import pytest

import assessment as a
from conftest import SWAP_EXPECTED_NPV, make_swap_submission
from model_validation import close_test, run_validation, summary


def by_id(validation):
    return {t["id"]: t for t in validation["tests"]}


def recalculated(scale=1.0):
    """An Excel stand-in that gives the swap's value, times `scale`."""
    def recalculate(values):
        doubled = values["legs"][0]["notional"] == 20000000
        return {"value": scale * (2 if doubled else 1) * SWAP_EXPECTED_NPV}
    return recalculate


TAILORED = {"state": "tailored", "model": "test", "counts": {}, "parts": {"count": 1, "failed": []}}


def documentation(**tailoring):
    return {"tailoring": tailoring or dict(TAILORED), "governance": {"owner": "Not supplied"}, "completeness": {"gaps": []}}


# ---------------------------------------------------------------------------
# What the record says, read without an agent.
# ---------------------------------------------------------------------------

def test_an_exact_power_of_ten_is_a_scale_and_nothing_else_is():
    assert a.power_of_ten(-23150.546377779916, -0.023150546377811665) == 1e6
    assert a.power_of_ten(-10.0, 1000.0) == -0.01
    assert a.power_of_ten(10.0, 10.0) is None            # equal is agreement, not a scale
    assert a.power_of_ten(1.05e6, 1.0) is None           # near is not exact
    assert a.power_of_ten(0.0, 1.0) is None and a.power_of_ten(5.0, 0.0) is None
    assert a.power_of_ten(float("nan"), 1.0) is None and a.power_of_ten("x", 1.0) is None


def test_an_expired_login_is_the_environment_wherever_it_surfaces():
    error = ("Claude Code returned an error result: Failed to authenticate: OAuth session expired and could not be "
             "refreshed (exit code: 1) (each of the 4 parts)")
    assert a.login_problem(error)
    assert not a.login_problem("Reached maximum budget ($0.5)")
    import agent_lessons
    # Raised inside a contract check, it is still not the agent's lesson to learn.
    assert agent_lessons.fault_kind(error, contract=True) == "environment"
    from workflow_threads import inference_problem
    problem = inference_problem("Inference agent unavailable (ResultError: " + error + ")")
    assert problem["kind"] == "login" and "/login" in problem["hint"]


def test_a_failed_comparison_always_says_by_how_much():
    failed = close_test("x", "numerical", 1.5, 1.0)
    assert failed["status"] == "failed" and "1.5" in failed["reason"] and "beyond the policy" in failed["reason"]
    assert close_test("x", "numerical", 1.0, 1.0)["reason"] == ""
    assert "not a finite number" in close_test("x", "numerical", float("nan"), 1.0)["reason"]


def test_an_open_test_is_never_recorded_without_a_reason():
    tests = [{"id": "t", "status": "blocked", "expected": "a mapped cell", "actual": None, "reason": "", "evidence": {}},
             {"id": "u", "status": "failed", "expected": "x", "actual": ["one", "two"], "reason": " ", "evidence": {}},
             {"id": "p", "status": "passed", "expected": "x", "actual": None, "reason": "", "evidence": {}}]
    done = {t["id"]: t for t in summary(tests, {}, {})["tests"]}
    assert done["t"]["reason"] == "Expected a mapped cell; nothing was observed"
    assert "one; two" in done["u"]["reason"]
    assert done["p"]["reason"] == ""


def test_a_workbook_value_an_exact_power_of_ten_away_is_a_reading_not_a_finding():
    """The free-form s14 case: a notional held in millions priced at -0.0232
    against the workbook's -23,150.55. The recalculation fails with the scale
    named, and the run is withheld: neither value can be put to the trade."""
    validation = run_validation(make_swap_submission(), execute_excel=recalculated(scale=1e6))
    recalc = by_id(validation)["workbook_recalculation"]
    assert recalc["status"] == "failed"
    assert recalc["evidence"]["scale_factor"] == 1e6
    assert "exact power of ten" in recalc["reason"] and "not a model difference" in recalc["reason"]
    codes = [r["code"] for r in a.withhold_reasons(make_swap_submission(), validation)]
    assert codes == ["scale"]


def test_an_agreeing_workbook_carries_no_scale():
    validation = run_validation(make_swap_submission(), execute_excel=recalculated())
    assert "scale_factor" not in by_id(validation)["workbook_recalculation"]["evidence"]
    assert a.withhold_reasons(make_swap_submission(), validation) == []


# ---------------------------------------------------------------------------
# Withheld: nothing can be said about the numbers.
# ---------------------------------------------------------------------------

def test_an_identification_that_never_ran_is_withheld_with_what_to_do():
    submission = {"inference": {"error": "Inference agent unavailable (ResultError: Failed to authenticate: OAuth session expired)"},
                  "identity_basis": "none", "specification": {}}
    reasons = a.withhold_reasons(submission, {})
    assert [r["code"] for r in reasons] == ["identification_failed"]
    assert reasons[0]["action"] == a.LOGIN_ACTION
    budget = a.withhold_reasons({"inference": {"error": "Reached maximum budget ($0.5)"}}, {})
    assert "larger budget" in budget[0]["action"]


def test_a_workbook_no_registered_model_implements_is_withheld():
    submission = {**make_swap_submission(), "identity_basis": "none", "inferred_model_name": "CDS hazard-rate model"}
    submission["specification"] = {**submission["specification"], "adapter": None}
    reasons = a.withhold_reasons(submission, {"tests": []})
    assert [r["code"] for r in reasons] == ["no_model"]
    assert "CDS hazard-rate model" in reasons[0]["text"] and "pricer" in reasons[0]["action"]


def test_an_unavailable_excel_withholds_the_run():
    from workbook_execution import ExcelUnavailable
    def unavailable(values): raise ExcelUnavailable("Excel is not installed on this machine")
    validation = run_validation(make_swap_submission(), execute_excel=unavailable)
    reasons = a.withhold_reasons(make_swap_submission(), validation)
    assert [r["code"] for r in reasons] == ["environment"]
    assert "workbook_recalculation" in reasons[0]["text"] and "Excel is not installed" in reasons[0]["text"]


def test_a_run_with_no_valuation_is_withheld_with_the_real_gap():
    submission = make_swap_submission()
    del submission["specification"]["inputs"]["discount_curve"]
    submission["specification"]["input_issues"] = ["discount_curve: required"]
    validation = run_validation(submission)
    reasons = a.withhold_reasons(submission, validation)
    assert "no_valuation" in [r["code"] for r in reasons]
    presumed = {**make_swap_submission(), "identity_basis": "presumed"}
    reasons = a.withhold_reasons(presumed, run_validation(presumed))
    assert reasons[-1]["code"] == "no_valuation" and reasons[-1]["action"] == "Confirm the identity under your name"


# ---------------------------------------------------------------------------
# Held: validated, but the write-up is not about this workbook.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tailoring, code", [
    ({"state": "unavailable", "reason": "TimeoutError"}, "documentation"),
    ({"state": "disabled", "reason": "QM_DOCUMENTATION_AGENT is off"}, "documentation"),
    ({}, "documentation"),
    ({**TAILORED, "parts": {"count": 2, "failed": [{"part": 2, "sections": ["methodology"], "statements": 4,
                                                    "reason": "TimeoutError", "ids": ["m1", "m2"]}]},
      "unreviewed": ["m1"]}, "documentation_partial"),
])
def test_a_write_up_not_about_this_workbook_holds_the_report(tailoring, code):
    reasons = a.documentation_reasons({"tailoring": tailoring})
    assert [r["code"] for r in reasons] == [code]
    validation = run_validation(make_swap_submission(), execute_excel=recalculated())
    verdict = a.assess(make_swap_submission(), validation, {"tailoring": tailoring, "governance": {}})
    assert verdict["state"] == "held" and verdict["reasons"][0]["code"] == code


def test_a_login_failure_in_the_write_up_says_to_log_in():
    reasons = a.documentation_reasons({"tailoring": {"state": "unavailable", "reason": "Failed to authenticate: OAuth session expired"}})
    assert reasons[0]["action"] == a.LOGIN_ACTION


def test_a_written_and_validated_run_is_issued():
    validation = run_validation(make_swap_submission(), execute_excel=recalculated())
    verdict = a.assess(make_swap_submission(), validation, documentation())
    assert verdict["state"] == "issued" and verdict["reasons"] == []
    # Governance is always open on a draft, but it is not counted as a gap of the run.
    assert [g["area"] for g in verdict["gaps"]] == ["Governance"]
    assert verdict["complete"] and verdict["summary"] == "Nothing open within the executed scope"


# ---------------------------------------------------------------------------
# The register: what an issued report did not establish.
# ---------------------------------------------------------------------------

def test_the_register_names_every_gap_and_what_would_close_it():
    submission = make_swap_submission()
    submission.update(identity_basis="presumed", reading_check={"state": "not_checked", "reason": "Excel was not available"},
                      macro_project={"bytes": 2048})
    submission["specification"]["assumptions"] = [
        {"path": "legs[1].calendar", "status": "assumed", "value": "NullCalendar", "reason": "the workbook is silent"},
        {"path": "discount_curve.day_count", "status": "inferred", "value": "Actual365Fixed", "reason": "read from a formula"}]
    submission["specification"]["output_measure"] = {"currency": "ZAR"}
    validation = run_validation(submission, reviewed_by="A Reviewer")
    doc = {**documentation(), "untested_outputs": [{"sheet": "Swap", "cell": "F9", "label": "PV in millions"}],
           "governance": {"owner": "Not supplied", "reviewed_by": "A Reviewer"}}
    gaps = a.register(submission, validation, doc)
    areas = [g["area"] for g in gaps]
    for area in ("Identity", "Reading", "Conventions", "Output quotation", "Workbook comparison", "Outputs",
                 "Workbook content", "Governance"):
        assert area in areas, (area, areas)
    assert all(g["gap"] and g["action"] for g in gaps)
    conventions = next(g for g in gaps if g["area"] == "Conventions")["gap"]
    assert "legs[1].calendar" in conventions and "discount_curve.day_count" in conventions
    assert "A Reviewer took responsibility" in next(g for g in gaps if g["area"] == "Identity")["gap"]
    # A failure is a finding, never a gap.
    assert all(g["area"] != "Findings" for g in gaps)


def test_a_failure_is_a_finding_listed_apart():
    def broken(values): raise ValueError("Excel formula error in value: #DIV/0!")
    validation = run_validation(make_swap_submission(), execute_excel=broken)
    verdict = a.assess(make_swap_submission(), validation, documentation())
    assert verdict["state"] == "issued"
    assert [f["test"] for f in verdict["findings"]] == ["workbook_recalculation"]
    assert "#DIV/0!" in verdict["findings"][0]["reason"]
    assert not verdict["complete"] and verdict["summary"].startswith("1 finding(s)")


def test_a_case_the_workbook_could_not_calculate_is_a_gap_not_a_finding():
    validation = run_validation(make_swap_submission(), execute_excel=recalculated())
    validation["tests"].append({"id": "workbook_at_expiry", "category": "implementation", "status": "not_calculated",
                                "expected": "The workbook recalculates under the scenario", "actual": None, "evidence": {},
                                "reason": "The workbook's value in Pricing!E7 is #DIV/0!; the framework's value here is 0"})
    verdict = a.assess(make_swap_submission(), validation, documentation())
    assert verdict["state"] == "issued" and verdict["findings"] == []
    gap = next(g for g in verdict["gaps"] if g["area"] == "Scenarios not calculated")
    assert gap["gap"].startswith("The workbook could not calculate at expiry: The workbook's value in Pricing!E7 is #DIV/0!")
    assert gap["action"].startswith("Guard the formula")
    assert not verdict["complete"] and verdict["summary"] == "0 finding(s) and 1 open gap(s)"


def test_a_cell_that_reads_as_an_input_but_that_nothing_reads_is_named():
    from test_workbook_scenarios import option_submission, traced, workbook
    sub = traced(option_submission())
    validation = run_validation(sub, execute_excel=workbook(), workbook_scenarios=True)
    gap = next(g for g in a.register(sub, validation, documentation()) if g["area"] == "Workbook content")
    assert gap["gap"].startswith("Inputs!B8 holds the option type ('Call'), but Pricing!B25 does not read it")
    assert gap["action"] == "Make the value read it, or mark it as a label"


def test_a_report_written_before_the_gate_is_judged_by_the_same_rule():
    validation = run_validation(make_swap_submission(), execute_excel=recalculated())
    legacy = {"template": "model_validation", "submission": make_swap_submission(), "run": {"validation": validation},
              "documentation": {"governance": {}}}
    verdict = a.of_report(legacy)
    assert verdict["legacy"] and verdict["state"] == "held"     # its write-up was the template
    stored = {**legacy, "assessment": {"state": "issued", "reasons": [], "gaps": []}}
    assert a.of_report(stored)["state"] == "issued" and not a.of_report(stored).get("legacy")
    assert a.of_report({"template": "system_test_evidence"}) is None


def test_the_issued_report_prints_its_findings_and_gaps_at_the_top():
    from analysis_report import render
    from model_documentation import build_documentation
    def broken(values): raise ValueError("Excel formula error in value: #DIV/0!")
    submission = make_swap_submission()
    validation = run_validation(submission, execute_excel=broken)
    doc = {**build_documentation(submission, validation), "tailoring": dict(TAILORED)}
    snapshot = {"id": "r", "template": "model_validation", "documentation": doc, "submission": submission,
                "run": {"id": "run", "validation": validation}, "assessment": a.assess(submission, validation, doc)}
    html = render(snapshot)
    summary_section = html.split('id="section-1"')[0]
    assert "Draft for review: 1 finding(s)" in summary_section
    assert "<h2>Findings</h2>" in summary_section and "#DIV/0!" in summary_section
    assert "What this assessment did not establish" in summary_section
    assert ">None<" not in html


def test_the_note_says_why_and_what_to_do_and_nothing_else():
    from analysis_report import render_note
    verdict = a.assess({"inference": {"error": "Failed to authenticate"}}, {})
    note = render_note({"id": "r", "submission": {"original_name": "swap.xlsx"}, "run": {}}, verdict)
    assert "Not assessed - no report was produced" in note and a.LOGIN_ACTION.split(" (")[0] in note
    assert "section-1" not in note


# ---------------------------------------------------------------------------
# The workflow: no PDF for a held run, and the documentation written again.
# ---------------------------------------------------------------------------

@pytest.fixture
def held_run(tmp_path, monkeypatch):
    """A finished analysis whose documentation agent is off (as offline): held."""
    import report_templates
    import workflow_service as ws
    from test_workflow_service import BSM_PRICE, workbook_bytes
    from workbench_store import now
    from workflow_service import Workflow, execute_analysis_job
    workflow = Workflow(tmp_path / "store.sqlite", tmp_path / "artifacts", inference=__import__("conftest").offline_inference)
    exported = []
    def stub_pdf(snapshot, target, logo_uri=None):
        Path(target).parent.mkdir(parents=True, exist_ok=True); Path(target).write_bytes(b"%PDF-1.7 stub")
        exported.append(snapshot["id"]); return target
    monkeypatch.setattr(report_templates, "export_pdf", stub_pdf)
    monkeypatch.setattr(ws, "execute_workbook", lambda path, binding, inputs, timeout=120, **kw: {"value": BSM_PRICE})
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    job = workflow.store.put("job", {"state": "queued", "mode": "analysis", "submission_id": submission["id"],
                                     "reviewed_by": None, "artifact_dir": str(tmp_path / "analysis"),
                                     "created_at": now(), "events": [], "deadline_seconds": 900})
    execute_analysis_job(workflow.store, job["id"])
    return workflow, workflow.store.get("job", job["id"]), exported, tmp_path


def test_a_held_run_keeps_its_validation_and_writes_no_file(held_run):
    workflow, job, exported, _ = held_run
    assert job["state"] == "completed" and job["assessment_state"] == "held"
    assert job["pdf_path"] is None and job["audit_path"] is None and not exported
    report = workflow.store.get("report", job["report_id"])
    assert report["assessment"]["state"] == "held" and report["run"]["validation"]["counts"]
    assert "held" in job["events"][-1]["message"]
    with pytest.raises(ValueError, match="report is held"):
        workflow.issued(report)
    with pytest.raises(ValueError, match="report is held"):
        workflow.audit_workbook(report["id"])
    row = next(d for d in workflow.documents() if d["id"] == report["id"])
    assert row["assessment"]["state"] == "held" and row["pdf"]["exists"] is False and "audit" not in row
    sub = workflow.store.get("submission", job["submission_id"])
    assert sub["stages"]["pdf"].startswith("held: ")


def test_the_thread_offers_to_write_the_documentation_again(held_run):
    workflow, job, _, _ = held_run
    import workflow_threads
    thread = workflow_threads.thread(workflow.store, job["submission_id"])
    first = thread["actions"][0]
    assert first["action"] == "redocument" and first["report_id"] == job["report_id"] and first["needs_name"]
    assert thread["status"] == {"label": "Report held", "tone": "warn"}
    item = next(i for i in thread["items"] if i.get("kind") == "analysis")
    assert item["result"]["assessment"]["state"] == "held" and item["audit"]["available"] is False


def test_writing_the_documentation_again_reuses_the_validation_and_issues(held_run, documentation_written):
    workflow, job, exported, tmp_path = held_run
    from workbench_store import now
    from workflow_service import execute_documentation_job
    with pytest.raises(ValueError, match="name"):
        workflow.redocument(job["report_id"], requested_by=" ")
    redo = workflow.store.put("job", {"state": "queued", "mode": "documentation", "source_report_id": job["report_id"],
                                      "submission_id": job["submission_id"], "requested_by": "A Reviewer",
                                      "artifact_dir": str(tmp_path / "analysis"), "created_at": now(), "events": [],
                                      "deadline_seconds": 900})
    execute_documentation_job(workflow.store, redo["id"])
    done = workflow.store.get("job", redo["id"])
    assert done["state"] == "completed", done.get("error")
    assert done["assessment_state"] == "issued" and Path(done["pdf_path"]).exists() and exported == [done["report_id"]]
    held = workflow.store.get("report", job["report_id"])
    issued = workflow.store.get("report", done["report_id"])
    assert issued["supersedes"] == held["id"] and issued["run"] == held["run"]
    assert issued["assessment"]["state"] == "issued"
    # The held report is history: the newer one stands for the run, and it is done once.
    ids = [d["id"] for d in workflow.documents()]
    assert issued["id"] in ids and held["id"] not in ids
    with pytest.raises(ValueError, match="already been written again"):
        workflow.redocument(held["id"], requested_by="A Reviewer")
    assert workflow.store.get("submission", job["submission_id"])["latest_report_id"] == issued["id"]


def test_a_withheld_run_spends_nothing_on_a_write_up(tmp_path, monkeypatch):
    import documentation_review
    from test_workflow_service import workbook_bytes
    from workbench_store import now
    from workflow_service import Workflow, execute_analysis_job
    def nothing_found(inspection, store):
        return {"method": "test_double", "decision": {
            "status": "unknown", "adapter": None, "candidate_adapters": [], "model_name": "An unregistered model",
            "explanation": "No registered model matches", "evidence": [], "missing_information": [],
            "input_mappings": [], "output_mappings": []}}
    workflow = Workflow(tmp_path / "store.sqlite", tmp_path / "artifacts", inference=nothing_found)
    def never(*args, **kwargs): raise AssertionError("a withheld run must not call the documentation agent")
    monkeypatch.setattr(documentation_review, "tailor", never)
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    job = workflow.store.put("job", {"state": "queued", "mode": "analysis", "submission_id": submission["id"],
                                     "reviewed_by": None, "artifact_dir": str(tmp_path / "analysis"),
                                     "created_at": now(), "events": [], "deadline_seconds": 900})
    execute_analysis_job(workflow.store, job["id"])
    done = workflow.store.get("job", job["id"])
    assert done["state"] == "completed", done.get("error")
    assert done["assessment_state"] == "withheld" and done["pdf_path"] is None
    report = workflow.store.get("report", done["report_id"])
    assert report["assessment"]["reasons"][0]["code"] == "no_model"
    assert report["documentation"]["tailoring"]["state"] == "not_needed"
    with pytest.raises(ValueError, match="not assessed"):
        workflow.issued(report)


def test_an_identification_that_never_ran_cannot_be_validated(tmp_path):
    from test_workflow_service import workbook_bytes
    from workflow_service import Workflow
    def failing(inspection, store): return {"error": "Inference agent unavailable (Failed to authenticate: OAuth session expired)"}
    workflow = Workflow(tmp_path / "store.sqlite", tmp_path / "artifacts", inference=failing)
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    with pytest.raises(ValueError, match="Identification did not run.*Log in to Claude Code again"):
        workflow.analyse(submission["id"])


def test_a_run_from_before_the_gate_shows_the_verdict_its_report_now_stands_under(tmp_path):
    """Old jobs carry no assessment: the thread and the run list apply the
    gate's rule to their report, so a template write-up reads 'Report held',
    not 'Validated in part', and offers the button."""
    import workflow_threads
    from workflow_service import Workflow
    flow = Workflow(tmp_path / "store.sqlite", tmp_path / "artifacts")
    validation = run_validation(make_swap_submission(), execute_excel=recalculated())
    sub = flow.store.put("submission", {**make_swap_submission(), "original_name": "swap.xlsx", "created_at": "2026-10-01"})
    report = flow.store.put("report", {"template": "model_validation", "submission": {**sub}, "run": {"validation": validation},
                                       "documentation": {"governance": {}}, "created_at": "2026-10-01T10:00:00"})
    flow.store.put("job", {"state": "completed", "mode": "analysis", "submission_id": sub["id"], "report_id": report["id"],
                           "validation_state": validation["state"], "created_at": "2026-10-01T10:00:00", "events": []})
    listed = next(t for t in workflow_threads.threads(flow.store) if t["id"] == sub["id"])
    assert listed["status"] == {"label": "Report held", "tone": "warn"}
    thread = workflow_threads.thread(flow.store, sub["id"])
    assert "redocument" in [x["action"] for x in thread["actions"]]


def test_an_expired_login_offers_a_retry_only_after_logging_in(tmp_path):
    import workflow_threads
    from test_workflow_service import workbook_bytes
    from workflow_service import Workflow
    def expired(inspection, store): return {"error": "Inference agent unavailable (Failed to authenticate: OAuth session expired)"}
    flow = Workflow(tmp_path / "store.sqlite", tmp_path / "artifacts", inference=expired)
    sub = flow.upload("submission.xlsx", workbook_bytes(tmp_path))
    actions = workflow_threads.thread(flow.store, sub["id"])["actions"]
    assert [x["label"] for x in actions] == ["Retry identification after logging in again"]
    assert "/login" in actions[0]["detail"]
