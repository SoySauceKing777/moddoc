"""Submission to report, and every place the workflow has to stop.

The end state this guards is a report that says "passed" when nothing was
established. Each stage refuses rather than substitutes: an ambiguous workbook
needs a named reviewer, a benchmark without a resolved quotation is blocked, a
blocked benchmark cannot start a run, and a run whose workbook recalculation
failed reports partial rather than quietly using the cached value.
"""

from __future__ import annotations

import base64

import pytest
from openpyxl import Workbook

import model_cards as mc
import model_graph as mg
from conftest import make_card
from workflow_service import Workflow


BSM_LABELS = [
    ("valuation date", "2020-04-20"), ("currency", "ZAR"), ("expiry date", "2021-04-20"),
    ("day count", "Actual365Fixed"), ("spot price", 100.0), ("strike price", 100.0),
    ("volatility", 0.2), ("risk free rate", 0.05), ("dividend yield", 0.0),
    ("option type", "call"),
]


@pytest.fixture
def workflow(tmp_path):
    return Workflow(tmp_path / "workflow.sqlite", tmp_path / "artifacts")


def workbook_bytes(tmp_path, *, labels=BSM_LABELS, formula="=NORM.S.DIST(LN(B5/B6),TRUE)"):
    book = Workbook()
    sheet = book.active
    sheet.title = "Pricing"
    for row, (label, value) in enumerate(labels, 1):
        sheet.cell(row, 1, label)
        sheet.cell(row, 2, value)
    sheet["D1"] = formula
    path = tmp_path / "built.xlsx"
    book.save(path)
    return base64.b64encode(path.read_bytes()).decode()


def measure(value=10.0, origin="murex", **overrides):
    return {"origin": origin, "value": value, "currency": "ZAR", "unit": "currency",
            "quotation_basis": "per_unit", "sign_convention": "long", **overrides}


def ready_benchmark(**overrides):
    return {"confirmed_by": "A Reviewer", "evidence": {"page": 16, "table": 10},
            "adapter": "black_scholes_merton", "model_key": "black_scholes",
            "inputs": {"valuation_date": "2020-04-20", "currency": "ZAR",
                       "expiry_date": "2021-04-20", "day_count": "Actual365Fixed",
                       "spot": 100.0, "strike": 100.0, "volatility": 0.2,
                       "risk_free_rate": 0.05, "dividend_yield": 0.0,
                       "option_type": "call"},
            "murex": measure(), **overrides}


# ---------------------------------------------------------------------------
# Upload and identification.
# ---------------------------------------------------------------------------

def test_only_xlsx_submissions_are_accepted(workflow):
    with pytest.raises(ValueError):
        workflow.upload("model.xlsm", base64.b64encode(b"x").decode())


def test_an_identified_submission_is_bound_to_a_card_without_being_asked(workflow, tmp_path):
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    assert submission["state"] == "identified"
    assert submission["card_snapshot_id"]


def test_an_ambiguous_submission_waits_for_a_reviewer(workflow, tmp_path):
    content = workbook_bytes(tmp_path, labels=[("notional", 1_000_000)], formula="=B1*2")
    submission = workflow.upload("submission.xlsx", content)
    assert submission["state"] == "needs_review"
    assert not submission.get("card_snapshot_id")


def test_an_ambiguous_submission_cannot_be_bound_anonymously(workflow, tmp_path):
    content = workbook_bytes(tmp_path, labels=[("notional", 1_000_000)], formula="=B1*2")
    submission = workflow.upload("submission.xlsx", content)
    with pytest.raises(ValueError) as caught:
        workflow.bind(submission["id"], {"adapter": "black_scholes_merton",
                                         "input_cells": {}, "output_cells": {}})
    assert "review" in str(caught.value)


def test_binding_to_an_unregistered_adapter_is_refused(workflow, tmp_path):
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    with pytest.raises(ValueError):
        workflow.bind(submission["id"], {"adapter": "swaption", "reviewed_by": "A Reviewer",
                                         "input_cells": {}, "output_cells": {}})


def test_a_card_for_a_different_variant_cannot_be_bound_to_this_adapter(workflow, tmp_path):
    """Garman-Kohlhagen is not Black-Scholes-Merton, however alike they read."""
    mg.write_record(make_card("Heston model"))
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    with pytest.raises(ValueError) as caught:
        workflow.bind(submission["id"], {
            "adapter": "black_scholes_merton", "reviewed_by": "A Reviewer",
            "card_id": mc.get_card("Heston model")["card_id"],
            "input_cells": {"spot": {"sheet": "Pricing", "cell": "B5"}},
            "output_cells": {"value": {"sheet": "Pricing", "cell": "D1"}}})
    assert "exact registered model variant" in str(caught.value)


def test_a_binding_freezes_the_card_revision_it_was_made_against(workflow, tmp_path):
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    binding = workflow.bind(submission["id"], {
        "adapter": "black_scholes_merton", "reviewed_by": "A Reviewer",
        "input_cells": {"spot": {"sheet": "Pricing", "cell": "B5"}},
        "output_cells": {"value": {"sheet": "Pricing", "cell": "D1"}}})
    assert binding["card_snapshot_id"] and binding["card_revision"]
    assert workflow.store.get("submission", submission["id"])["state"] == "bound"


def test_repeated_submissions_of_the_same_shape_reuse_one_card(workflow, tmp_path):
    first = workflow.upload("a.xlsx", workbook_bytes(tmp_path))
    second = workflow.upload("b.xlsx", workbook_bytes(tmp_path))
    cards = {workflow.store.get("card_snapshot", s["card_snapshot_id"])["card"]["card_id"]
             for s in (first, second)}
    assert len(cards) == 1


# ---------------------------------------------------------------------------
# Benchmarks. The historical evidence a run is measured against.
# ---------------------------------------------------------------------------

def test_a_benchmark_needs_a_named_confirmation_and_its_source(workflow):
    with pytest.raises(ValueError):
        workflow.save_benchmark({**ready_benchmark(), "confirmed_by": ""})
    with pytest.raises(ValueError):
        workflow.save_benchmark({**ready_benchmark(), "evidence": {}})


def test_a_fully_specified_benchmark_becomes_ready(workflow):
    assert workflow.save_benchmark(ready_benchmark())["status"] == "ready"


def test_a_benchmark_missing_an_input_is_blocked_and_says_which(workflow):
    payload = ready_benchmark()
    payload["inputs"].pop("volatility")
    saved = workflow.save_benchmark(payload)
    assert saved["status"] == "blocked"
    assert "Missing input: volatility" in saved["blockers"]


def test_a_murex_figure_with_an_unresolved_quotation_is_blocked(workflow):
    saved = workflow.save_benchmark(ready_benchmark(
        murex=measure(sign_convention="unresolved")))
    assert saved["status"] == "blocked"
    assert "Resolve Murex sign_convention" in saved["blockers"]


def test_a_non_numeric_murex_value_is_not_a_benchmark(workflow):
    saved = workflow.save_benchmark(ready_benchmark(murex=measure(value="12.5%")))
    assert saved["status"] == "blocked"
    assert "A numeric Murex base valuation is required" in saved["blockers"]


def test_this_workflow_benchmarks_base_valuation_only(workflow):
    """Greeks and economic P&L are separate validation categories; admitting
    them here would let a delta comparison stand in for a price comparison."""
    saved = workflow.save_benchmark(ready_benchmark(validation_type="risk_sensitivity"))
    assert saved["status"] == "blocked"
    assert "base valuation only" in " ".join(saved["blockers"])


def test_saving_the_same_benchmark_twice_stores_it_once(workflow):
    first = workflow.save_benchmark(ready_benchmark())
    assert workflow.save_benchmark(ready_benchmark())["id"] == first["id"]
    assert len(workflow.store.list("benchmark")) == 1


# ---------------------------------------------------------------------------
# Jobs.
# ---------------------------------------------------------------------------

def test_an_interrupted_job_is_reported_not_left_running(workflow):
    job = workflow.store.put("job", {"state": "running", "submission_id": "x"})
    workflow.recover_interrupted()
    recovered = workflow.store.get("job", job["id"])
    assert recovered["state"] == "interrupted"
    assert "rerun explicitly" in recovered["error"]


def test_cancelling_a_finished_job_leaves_its_result_alone(workflow):
    job = workflow.store.put("job", {"state": "completed", "run_id": "r1"})
    assert workflow.cancel(job["id"])["state"] == "completed"


def test_a_job_needs_a_bound_submission(workflow, tmp_path):
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    benchmark = workflow.save_benchmark(ready_benchmark())
    with pytest.raises(KeyError):
        workflow.start(submission["id"], benchmark["id"])


# ---------------------------------------------------------------------------
# Execution, driven directly so the assertions are about the result and not
# about whether a worker process happened to start.
# ---------------------------------------------------------------------------

def bound_submission(workflow, tmp_path):
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    workflow.bind(submission["id"], {
        "adapter": "black_scholes_merton", "reviewed_by": "A Reviewer",
        "input_cells": {"spot": {"sheet": "Pricing", "cell": "B5"}},
        "output_cells": {"value": {"sheet": "Pricing", "cell": "D1"}},
        "conventions": {k: v for k, v in ready_benchmark()["inputs"].items()
                        if k != "spot"},
        "output_measure": measure(origin="workbook")})
    return workflow.store.get("submission", submission["id"])


def run_job(workflow, submission, benchmark):
    from workflow_service import execute_job
    job = workflow.store.put("job", {"state": "queued", "submission_id": submission["id"],
                                     "binding_id": submission["binding_id"],
                                     "benchmark_id": benchmark["id"], "events": []})
    execute_job(workflow.store, job["id"])
    return workflow.store.get("job", job["id"])


def test_a_blocked_benchmark_cannot_produce_a_passing_run(workflow, tmp_path):
    """The single outcome this workflow exists to make impossible."""
    submission = bound_submission(workflow, tmp_path)
    payload = ready_benchmark()
    payload["inputs"].pop("volatility")
    benchmark = workflow.save_benchmark(payload)
    job = run_job(workflow, submission, benchmark)
    assert job["state"] == "blocked"
    run = workflow.store.get("pricing_run", job["run_id"])
    assert run["comparisons"] == []
    assert "Benchmark is not ready" in run["blockers"]


def test_a_benchmark_for_another_variant_cannot_be_run_against_this_binding(workflow, tmp_path):
    submission = bound_submission(workflow, tmp_path)
    benchmark = workflow.save_benchmark(ready_benchmark(adapter="garman_kohlhagen"))
    job = run_job(workflow, submission, benchmark)
    run = workflow.store.get("pricing_run", job["run_id"])
    assert "Benchmark and submission use different model variants" in run["blockers"]


def test_a_blocked_run_still_produces_a_report_that_states_the_blockers(workflow, tmp_path):
    """A refusal is a result. It belongs in the report, not in a log file."""
    submission = bound_submission(workflow, tmp_path)
    payload = ready_benchmark()
    payload["inputs"].pop("volatility")
    job = run_job(workflow, submission, workflow.save_benchmark(payload))
    report = workflow.store.get("report", job["report_id"])
    assert report["template"] == "black_scholes"
    assert report["review_status"] == "Draft"
    from report_templates import render_report
    html = render_report(report)
    assert "Base valuation comparison not performed" in html
    assert "Missing input: volatility" in html


def test_the_report_template_follows_the_bound_adapter_not_the_benchmark(workflow, tmp_path):
    """Which source report this reproduces is decided by what was priced, so a
    mismatched benchmark blocks the run rather than switching the template."""
    submission = bound_submission(workflow, tmp_path)
    benchmark = workflow.save_benchmark(ready_benchmark(adapter="fixed_float_irs"))
    job = run_job(workflow, submission, benchmark)
    assert workflow.store.get("report", job["report_id"])["template"] == "black_scholes"


def test_a_report_keeps_the_card_as_it_was_not_a_pointer_to_it(workflow, tmp_path):
    """Later knowledge changes must not rewrite a report already issued."""
    submission = bound_submission(workflow, tmp_path)
    payload = ready_benchmark()
    payload["inputs"].pop("volatility")
    job = run_job(workflow, submission, workflow.save_benchmark(payload))
    report = workflow.store.get("report", job["report_id"])
    assert report["card_snapshot"]["card_id"]
    assert report["card_snapshot"]["label"]


def test_a_run_record_cannot_be_edited_after_the_report_cites_it(workflow, tmp_path):
    submission = bound_submission(workflow, tmp_path)
    payload = ready_benchmark()
    payload["inputs"].pop("volatility")
    job = run_job(workflow, submission, workflow.save_benchmark(payload))
    run = workflow.store.get("pricing_run", job["run_id"])
    with pytest.raises(ValueError):
        workflow.store.put("pricing_run", {**run, "state": "completed"}, run["id"])
