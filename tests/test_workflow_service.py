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
from conftest import make_card, offline_inference
from workflow_service import Workflow


BSM_LABELS = [
    ("valuation date", "2020-04-20"), ("currency", "ZAR"), ("expiry date", "2021-04-20"),
    ("day count", "Actual365Fixed"), ("spot price", 100.0), ("strike price", 100.0),
    ("volatility", 0.2), ("risk free rate", 0.05), ("dividend yield", 0.0),
    ("option type", "call"),
]


@pytest.fixture
def workflow(tmp_path):
    return Workflow(tmp_path / "workflow.sqlite", tmp_path / "artifacts", inference=offline_inference)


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

def test_only_open_xml_submissions_are_accepted_and_keep_their_extension(workflow, tmp_path):
    with pytest.raises(ValueError):
        workflow.upload("model.xls", base64.b64encode(b"x").decode())
    submission = workflow.upload("model.xlsm", workbook_bytes(tmp_path))
    # Excel refuses a macro-enabled package under an .xlsx name, so the
    # artifact must carry the extension the submission came with.
    assert submission["path"].lower().endswith(".xlsm")
    assert submission["state"] == "identified"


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


def presumed_inference(adapter="black_scholes_merton", **overrides):
    """A double standing in for an agent that commits without being certain."""
    def infer(inspection, store):
        return {"method": "test_double", "decision": {
            "status": "presumed", "adapter": adapter, "candidate_adapters": [adapter],
            "model_name": "Presumed test model", "explanation": "Structure does not settle it.",
            "evidence": [], "missing_information": ["The second leg is never valued"],
            "input_mappings": [], "output_mappings": [], **overrides}}
    return infer


def test_a_presumed_identity_proceeds_but_never_binds_unattended(tmp_path):
    """The agent commits, the pipeline carries on, and a person signs for it."""
    flow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=presumed_inference())
    submission = flow.upload("submission.xlsx", workbook_bytes(tmp_path))
    assert submission["identity_basis"] == "presumed"
    assert submission["inferred_model_name"] == "Presumed test model"
    assert submission["adapter_candidates"] == ["black_scholes_merton"]
    # It IS enriched: the card the report is written from exists already.
    assert submission["card_snapshot_id"]
    # The identity question is recorded as a question, not as a pricing blocker.
    assert "The second leg is never valued" in submission["unresolved"]
    assert "The second leg is never valued" not in submission["pricing_blockers"]
    # But it cannot bind anonymously the way an established identity can.
    assert submission["state"] == "needs_review"
    with pytest.raises(ValueError) as caught:
        flow.bind(submission["id"], {"input_cells": {}, "output_cells": {}})
    assert "review" in str(caught.value)


def test_a_presumed_identity_carries_its_basis_into_the_binding(tmp_path):
    flow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=presumed_inference())
    submission = flow.upload("submission.xlsx", workbook_bytes(tmp_path))
    card = mc.ensure_adapter_card("black_scholes_merton")
    binding = flow.bind(submission["id"], {
        "reviewed_by": "A Reviewer", "card_id": card["card_id"],
        "input_cells": {"spot": {"sheet": "Pricing", "cell": "B5"}},
        "output_cells": {"value": {"sheet": "Pricing", "cell": "D1"}},
        "output_measure": measure(origin="workbook")})
    # The adapter is filled in from the single presumption, under that name.
    assert binding["adapter"] == "black_scholes_merton"
    assert binding["reviewed_by"] == "A Reviewer"
    # And the weaker basis travels with it, so the report cannot lose it.
    assert binding["identity_basis"] == "presumed"
    assert binding["inferred_model_name"] == "Presumed test model"


def test_an_unsupported_model_is_named_but_gets_no_card(tmp_path):
    flow = Workflow(tmp_path / "w.sqlite", tmp_path / "a",
                    inference=presumed_inference(status="unsupported", adapter=None,
                                                 candidate_adapters=[], model_name="Bermudan swaption"))
    submission = flow.upload("submission.xlsx", workbook_bytes(tmp_path))
    assert submission["identity_basis"] == "none"
    assert submission["inferred_model_name"] == "Bermudan swaption"
    assert not submission.get("card_snapshot_id")
    assert "Bermudan swaption" in submission["pricing_blockers"][0]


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
        "output_cells": {"value": {"sheet": "Pricing", "cell": "D1"}},
        "output_measure": measure(origin="workbook")})
    assert binding["card_snapshot_id"] and binding["card_revision"]
    assert workflow.store.get("submission", submission["id"])["state"] == "bound"


def test_a_mapped_output_with_no_quotation_is_refused_at_bind_time(workflow, tmp_path):
    """An unquoted output is not a comparable output: every comparison against
    it blocks on "Unaligned currency" and the run produces nothing while
    looking like it ran. Better to refuse the binding than the run."""
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    with pytest.raises(ValueError) as caught:
        workflow.bind(submission["id"], {
            "adapter": "black_scholes_merton", "reviewed_by": "A Reviewer",
            "input_cells": {"spot": {"sheet": "Pricing", "cell": "B5"}},
            "output_cells": {"value": {"sheet": "Pricing", "cell": "D1"}}})
    assert "output_measure: resolve currency" in str(caught.value)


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
    """An unbound submission is the caller's fixable mistake (422), not a
    missing record: the refusal names the missing step."""
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    benchmark = workflow.save_benchmark(ready_benchmark())
    with pytest.raises(ValueError, match="not bound"):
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


# The `if not blockers:` branch of execute_job - the QuantLib price, the Excel
# recalculation, every compare() call and the completed/partial split - had no
# coverage at all, because every test above reaches it with a blocked benchmark
# and stops. These three close it.

BSM_PRICE = 10.450583572185577   # S=K=100, vol 20%, r 5%, q 0, one year


def test_a_completed_run_prices_every_case_and_reports_it(workflow, tmp_path, monkeypatch):
    """Real QuantLib; Excel stubbed, because the COM layer is covered separately
    and this is the only way to reach the completed path without it."""
    import workflow_service as ws
    monkeypatch.setattr(ws, "execute_workbook",
                        lambda path, binding, inputs, timeout=120: {"value": BSM_PRICE})
    submission = bound_submission(workflow, tmp_path)
    benchmark = workflow.save_benchmark(ready_benchmark(murex=measure(BSM_PRICE)))
    job = run_job(workflow, submission, benchmark)

    assert job["state"] == "completed"
    run = workflow.store.get("pricing_run", job["run_id"])
    assert run["blockers"] == []
    assert run["framework"]["value"] == pytest.approx(BSM_PRICE)
    assert run["framework"]["engine_version"] == "1.43"
    assert run["workbook"]["value"] == pytest.approx(BSM_PRICE)
    assert {(c["actual_origin"], c["reference_origin"]) for c in run["comparisons"]} == \
        {("framework", "murex"), ("workbook", "framework"), ("workbook", "murex")}
    assert all(c["status"] != "blocked" for c in run["comparisons"])

    from report_templates import render_report
    html = render_report(workflow.store.get("report", job["report_id"]))
    assert "framework versus murex" in html
    assert "Base valuation comparison not performed" not in html


def test_a_completed_run_without_excel_is_partial_not_completed(workflow, tmp_path, monkeypatch):
    """A failed recalculation never falls back to the value Excel last saved,
    and never downgrades the QuantLib comparison that did succeed."""
    import workflow_service as ws

    def explode(*args, **kwargs):
        raise ValueError("Excel formula error in value: #NAME?")
    monkeypatch.setattr(ws, "execute_workbook", explode)
    submission = bound_submission(workflow, tmp_path)
    benchmark = workflow.save_benchmark(ready_benchmark(murex=measure(BSM_PRICE)))
    job = run_job(workflow, submission, benchmark)

    assert job["state"] == "partial"
    run = workflow.store.get("pricing_run", job["run_id"])
    assert run.get("workbook") is None
    assert any("no cached fallback" in b and "#NAME?" in b for b in run["blockers"])
    # The framework comparison survived the workbook failure.
    assert [(c["actual_origin"], c["reference_origin"]) for c in run["comparisons"]] == \
        [("framework", "murex")]


@pytest.mark.excel
def test_a_live_excel_recalculation_matches_the_framework(workflow, tmp_path):
    """The real COM path, against a workbook that actually computes a price.
    Skipped where Excel is not installed rather than failed."""
    pytest.importorskip("win32com.client")
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    sheet.title = "Pricing"
    for row, (label, value) in enumerate(BSM_LABELS, 1):
        sheet.cell(row, 1, label)
        sheet.cell(row, 2, value)
    sheet["D1"] = "=(LN(B5/B6)+(B8-B9+B7^2/2))/B7"
    sheet["D2"] = "=D1-B7"
    sheet["D3"] = ("=B5*EXP(-B9)*_xlfn.NORM.S.DIST(D1,TRUE)"
                   "-B6*EXP(-B8)*_xlfn.NORM.S.DIST(D2,TRUE)")
    path = tmp_path / "priced.xlsx"
    book.save(path)

    submission = workflow.upload("priced.xlsx", base64.b64encode(path.read_bytes()).decode())
    workflow.bind(submission["id"], {
        "adapter": "black_scholes_merton", "reviewed_by": "A Reviewer",
        "input_cells": {"spot": {"sheet": "Pricing", "cell": "B5"}},
        "output_cells": {"value": {"sheet": "Pricing", "cell": "D3"}},
        "conventions": {k: v for k, v in ready_benchmark()["inputs"].items() if k != "spot"},
        "output_measure": measure(origin="workbook")})
    submission = workflow.store.get("submission", submission["id"])
    benchmark = workflow.save_benchmark(ready_benchmark(murex=measure(BSM_PRICE)))
    job = run_job(workflow, submission, benchmark)

    assert job["state"] == "completed", workflow.store.get("pricing_run", job["run_id"])["blockers"]
    run = workflow.store.get("pricing_run", job["run_id"])
    assert run["workbook"]["value"] == pytest.approx(run["framework"]["value"], rel=1e-12)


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


# ---------------------------------------------------------------------------
# References. Murex is one possible reference, not the only one.
# ---------------------------------------------------------------------------

def declared(value=10.0, **overrides):
    return measure(value, "declared", **overrides)


def test_a_case_measured_only_against_a_declared_output_is_ready(workflow):
    """A developer supplies their own claimed result. There is no Murex figure
    anywhere, and that must not be what stops the case running."""
    payload = ready_benchmark(references={"declared": declared()})
    payload.pop("murex")
    saved = workflow.save_benchmark(payload)
    assert saved["status"] == "ready", saved["blockers"]


def test_a_benchmark_with_no_reference_at_all_is_blocked(workflow):
    payload = ready_benchmark()
    payload.pop("murex")
    saved = workflow.save_benchmark(payload)
    assert saved["status"] == "blocked"
    assert "At least one reference measure is required" in saved["blockers"]


def test_a_declared_output_needs_its_quotation_resolved_like_any_other(workflow):
    payload = ready_benchmark(references={"declared": declared(unit="unresolved")})
    payload.pop("murex")
    saved = workflow.save_benchmark(payload)
    assert saved["status"] == "blocked"
    assert "Resolve declared unit" in saved["blockers"]


def test_the_legacy_murex_wording_is_unchanged_to_the_byte(workflow):
    """Existing reports and tests quote these strings verbatim."""
    unresolved = workflow.save_benchmark(ready_benchmark(
        murex=measure(sign_convention="unresolved")))
    assert "Resolve Murex sign_convention" in unresolved["blockers"]
    non_numeric = workflow.save_benchmark(ready_benchmark(murex=measure(value="12.5%")))
    assert "A numeric Murex base valuation is required" in non_numeric["blockers"]


def test_a_benchmark_without_murex_no_longer_crashes_the_run(workflow, tmp_path, monkeypatch):
    """`benchmark["murex"]` was bracket-accessed, so a ready benchmark with no
    Murex figure raised KeyError, was swallowed by the blanket handler and
    surfaced as a job that had "failed" with the bare message 'murex'."""
    import workflow_service as ws
    monkeypatch.setattr(ws, "execute_workbook",
                        lambda path, binding, inputs, timeout=120: {"value": BSM_PRICE})
    submission = bound_submission(workflow, tmp_path)
    payload = ready_benchmark(references={"declared": declared(BSM_PRICE)})
    payload.pop("murex")
    benchmark = workflow.save_benchmark(payload)
    job = run_job(workflow, submission, benchmark)
    assert job["state"] != "failed", job.get("error")
    assert job["state"] == "completed"


def test_both_reference_shapes_are_read_through_one_path():
    from workflow_service import reference_measures
    assert reference_measures({"murex": {"origin": "murex"}}) == {"murex": {"origin": "murex"}}
    # An explicitly null independent figure is an absent reference, not an empty one.
    assert reference_measures({"murex": {"origin": "murex"},
                               "historical_independent": None}) == {"murex": {"origin": "murex"}}
    both = reference_measures({"murex": {"origin": "murex"},
                               "references": {"declared": {"origin": "declared"}}})
    assert set(both) == {"murex", "declared"}


# ---------------------------------------------------------------------------
# Cases the submission carries itself: a developer's own inputs and the
# outputs they claim for them.
# ---------------------------------------------------------------------------

CASE_CONSTANTS = [("valuation date", "2020-04-20"), ("currency", "ZAR"),
                  ("expiry date", "2021-04-20"), ("day count", "Actual365Fixed"),
                  ("option type", "call")]
CASE_HEADER = ["spot price", "strike price", "volatility",
               "risk free rate", "dividend yield", "model value"]
# Black-Scholes at S=90/100/110, K=100, vol 20%, r 5%, q 0, one year.
CASE_ROWS = [(100.0, 100.0, 0.2, 0.05, 0.0, 10.450584),
             (110.0, 100.0, 0.2, 0.05, 0.0, 17.662954),
             (90.0, 100.0, 0.2, 0.05, 0.0, 5.091222)]


def case_workbook_bytes(tmp_path, *, rows=CASE_ROWS, name="cases.xlsx"):
    book = Workbook()
    sheet = book.active
    sheet.title = "Cases"
    for row, (label, value) in enumerate(CASE_CONSTANTS, 1):
        sheet.cell(row, 1, label)
        sheet.cell(row, 2, value)
    for column, title in enumerate(CASE_HEADER, 1):
        sheet.cell(8, column, title)
    for offset, values in enumerate(rows, 9):
        for column, value in enumerate(values, 1):
            if value is not None:
                sheet.cell(offset, column, value)
    sheet["Z1"] = "=(LN(1)+0.5)/0.2"
    sheet["Z2"] = "=NORM.S.DIST(Z1,TRUE)"
    path = tmp_path / name
    book.save(path)
    return base64.b64encode(path.read_bytes()).decode()


def bind_cases(workflow, submission, **overrides):
    table = submission["case_table"]
    payload = {"adapter": "black_scholes_merton", "reviewed_by": "A Reviewer",
               "case_axis": {"sheet": table["sheet"], "header_row": table["header_row"],
                             "first_row": table["first_row"], "last_row": table["last_row"],
                             "columns": table["columns"], "declared": table["declared_column"]},
               "declared_measure": {"currency": "ZAR", "unit": "currency",
                                    "quotation_basis": "per_unit", "sign_convention": "long"},
               "conventions": {k: v["value"] for k, v in submission["suggested_inputs"].items()},
               "input_cells": {}, "output_cells": {}}
    return workflow.bind(submission["id"], {**payload, **overrides})


def test_a_case_table_becomes_one_ready_benchmark_per_row(workflow, tmp_path):
    submission = workflow.upload("cases.xlsx", case_workbook_bytes(tmp_path))
    assert submission["state"] == "identified"
    binding = bind_cases(workflow, submission)
    cases = [workflow.store.get("benchmark", i) for i in binding["case_benchmark_ids"]]
    assert len(cases) == 3
    assert all(c["status"] == "ready" for c in cases), [c["blockers"] for c in cases]
    assert [c["references"]["declared"]["value"] for c in cases] == \
        [row[-1] for row in CASE_ROWS]


def test_a_clean_case_table_is_not_listed_as_missing_its_per_case_inputs(workflow, tmp_path):
    """Judged on the constants alone, a clean book read as needing spot,
    strike and volatility - inputs every row supplies."""
    submission = workflow.upload("cases.xlsx", case_workbook_bytes(tmp_path))
    assert not any(b.startswith("Missing input") for b in submission["pricing_blockers"]), submission["pricing_blockers"]
    assert submission["specification"]["input_issues"] == []


def test_the_analysis_validates_a_case_table_instead_of_blocking_on_it(workflow, tmp_path, monkeypatch):
    from pathlib import Path

    import report_templates
    import workflow_service as ws
    from workbench_store import now
    from workflow_service import execute_analysis_job
    monkeypatch.setattr(report_templates, "export_pdf",
                        lambda snapshot, target, logo_uri=None: Path(target).write_bytes(b"%PDF-1.7 stub") and target)
    monkeypatch.setattr(ws, "execute_workbook", lambda *a, **k: {"value": BSM_PRICE})
    submission = workflow.upload("cases.xlsx", case_workbook_bytes(tmp_path))
    job = workflow.store.put("job", {"state": "queued", "mode": "analysis", "submission_id": submission["id"],
                                     "reviewed_by": None, "artifact_dir": str(tmp_path / "analysis"),
                                     "created_at": now(), "events": [], "deadline_seconds": 900})
    execute_analysis_job(workflow.store, job["id"])
    finished = workflow.store.get("job", job["id"])
    assert finished["state"] == "completed", finished.get("error")
    assert any("carries 3 cases" in e["message"] for e in finished["events"])
    report = workflow.store.get("report", finished["report_id"])
    tests = {t["id"]: t for t in report["run"]["validation"]["tests"]}
    assert tests["input_completeness"]["status"] == "passed"
    assert tests["base_valuation"]["status"] == "passed"
    assert [tests[f"case_row_{r}"]["status"] for r in (9, 10, 11)] == ["passed", "passed", "passed"]
    case_table = report["documentation"]["case_table"]
    assert case_table["cases"] == 3 and case_table["representative"] == "Cases row 9"
    assert case_table["outcomes"] == {"passed": 3}
    inputs = {row["parameter"]: row for row in report["documentation"]["inputs"]}
    assert inputs["spot"]["value"] == 100.0 and inputs["spot"]["source"] == "Cases!A9"
    from report_templates import render_report
    assert "This workbook carries 3 cases" in render_report(report)


def test_a_case_inherits_the_workbook_constants_it_does_not_carry(workflow, tmp_path):
    """The developer states the valuation date once, not on all twenty rows."""
    submission = workflow.upload("cases.xlsx", case_workbook_bytes(tmp_path))
    binding = bind_cases(workflow, submission)
    first = workflow.store.get("benchmark", binding["case_benchmark_ids"][0])
    assert first["inputs"]["valuation_date"] == "2020-04-20"
    assert first["inputs"]["spot"] == 100.0


def test_a_row_the_extractor_could_not_read_stays_blocked_with_both_reasons(workflow, tmp_path):
    rows = CASE_ROWS + [(None, 100.0, 0.2, 0.05, 0.0, 5.0)]
    submission = workflow.upload("cases.xlsx", case_workbook_bytes(tmp_path, rows=rows))
    binding = bind_cases(workflow, submission)
    last = workflow.store.get("benchmark", binding["case_benchmark_ids"][-1])
    assert last["status"] == "blocked"
    assert "Cases row 12: no value for spot" in last["blockers"]
    assert "Missing input: spot" in last["blockers"]


def test_re_uploading_the_same_workbook_re_derives_the_same_case_ids(workflow, tmp_path):
    """Content-addressed, so a second upload updates nothing and duplicates
    nothing - the evidence is keyed on the workbook hash, not its artifact path."""
    content = case_workbook_bytes(tmp_path)
    first = bind_cases(workflow, workflow.upload("cases.xlsx", content))
    second = bind_cases(workflow, workflow.upload("cases.xlsx", content))
    assert first["case_benchmark_ids"] == second["case_benchmark_ids"]
    assert len(workflow.store.list("benchmark")) == 3


def test_a_case_table_cannot_be_bound_without_a_named_reviewer(workflow, tmp_path):
    """The declared outputs are the developer's claim. Someone signs for
    running against them, as they do for a figure taken off a PDF."""
    submission = workflow.upload("cases.xlsx", case_workbook_bytes(tmp_path))
    with pytest.raises(ValueError) as caught:
        bind_cases(workflow, submission, reviewed_by="")
    assert "named mapping review" in str(caught.value)


def test_a_declared_output_with_no_quotation_is_refused_at_bind_time(workflow, tmp_path):
    submission = workflow.upload("cases.xlsx", case_workbook_bytes(tmp_path))
    with pytest.raises(ValueError) as caught:
        bind_cases(workflow, submission, declared_measure={"currency": "ZAR"})
    assert "declared_measure: resolve" in str(caught.value)


# ---------------------------------------------------------------------------
# Running N cases. One job, one run, one report - never N reports.
# ---------------------------------------------------------------------------

def run_cases(workflow, submission, binding):
    from workflow_service import execute_job
    job = workflow.store.put("job", {
        "state": "queued", "submission_id": submission["id"],
        "binding_id": submission["binding_id"], "benchmark_id": binding["case_benchmark_ids"][0],
        "benchmark_ids": binding["case_benchmark_ids"], "events": [], "deadline_seconds": 600})
    execute_job(workflow.store, job["id"])
    return workflow.store.get("job", job["id"])


def bound_cases(workflow, tmp_path, *, rows=CASE_ROWS):
    submission = workflow.upload("cases.xlsx", case_workbook_bytes(tmp_path, rows=rows))
    binding = bind_cases(workflow, submission)
    return workflow.store.get("submission", submission["id"]), binding


def test_a_developer_supplied_case_set_is_priced_and_benchmarked(workflow, tmp_path):
    """The requirement end to end: read their inputs, run our own model on
    them, and compare against the outputs they claim."""
    submission, binding = bound_cases(workflow, tmp_path)
    job = run_cases(workflow, submission, binding)
    assert job["state"] == "completed"
    run = workflow.store.get("pricing_run", job["run_id"])
    assert run["case_summary"] == {"total": 3, "completed": 3, "partial": 0, "blocked": 0}
    for case in run["cases"]:
        pairs = {(c["actual_origin"], c["reference_origin"]) for c in case["comparisons"]}
        assert ("framework", "declared") in pairs
        assert case["measures"]["framework"]["value"] == pytest.approx(
            case["measures"]["declared"]["value"], rel=1e-5)


def test_every_comparison_carries_a_materiality_band(workflow, tmp_path):
    submission, binding = bound_cases(workflow, tmp_path)
    run = workflow.store.get("pricing_run", run_cases(workflow, submission, binding)["run_id"])
    bands = {c["materiality"]["band"] for c in run["comparisons"]}
    assert bands and bands <= {"negligible", "minor", "material", "severe"}


def test_three_cases_make_one_run_and_one_report(workflow, tmp_path):
    submission, binding = bound_cases(workflow, tmp_path)
    run_cases(workflow, submission, binding)
    assert len(workflow.store.list("pricing_run")) == 1
    assert len(workflow.store.list("report")) == 1


def test_a_case_that_cannot_be_priced_leaves_the_others_intact(workflow, tmp_path):
    rows = CASE_ROWS + [(None, 100.0, 0.2, 0.05, 0.0, 5.0)]
    submission, binding = bound_cases(workflow, tmp_path, rows=rows)
    run = workflow.store.get("pricing_run", run_cases(workflow, submission, binding)["run_id"])
    assert run["state"] == "partial"
    assert run["case_summary"] == {"total": 4, "completed": 3, "partial": 0, "blocked": 1}
    blocked = [c for c in run["cases"] if c["state"] == "blocked"]
    assert len(blocked) == 1 and "no value for spot" in blocked[0]["blockers"][0]
    assert all(c["comparisons"] for c in run["cases"] if c["state"] == "completed")


def test_a_wrong_declared_output_is_reported_as_a_material_disparity(workflow, tmp_path):
    """The developer claims a number their model does not produce. Nothing
    fails - no tolerance was approved - but the size is stated plainly."""
    rows = [CASE_ROWS[0], (110.0, 100.0, 0.2, 0.05, 0.0, 25.0)]
    submission, binding = bound_cases(workflow, tmp_path, rows=rows)
    run = workflow.store.get("pricing_run", run_cases(workflow, submission, binding)["run_id"])
    wrong = next(c for c in run["cases"] if c["label"].endswith("row 10"))
    declared = next(c for c in wrong["comparisons"] if c["reference_origin"] == "declared")
    assert declared["status"] == "unassessed"
    assert declared["materiality"]["band"] == "severe"


def test_a_case_set_run_does_not_pretend_to_have_one_flat_input_set(workflow, tmp_path):
    """A flat `inputs` showing case 1 of 3 without saying so would be rendered
    by the report as THE input table."""
    submission, binding = bound_cases(workflow, tmp_path)
    run = workflow.store.get("pricing_run", run_cases(workflow, submission, binding)["run_id"])
    assert "inputs" not in run
    assert "framework" not in run
    assert len(run["cases"]) == 3


def test_a_single_case_run_keeps_the_flat_shape_every_reader_expects(workflow, tmp_path, monkeypatch):
    import workflow_service as ws
    monkeypatch.setattr(ws, "execute_workbook",
                        lambda path, binding, inputs, timeout=120: {"value": BSM_PRICE})
    submission = bound_submission(workflow, tmp_path)
    benchmark = workflow.save_benchmark(ready_benchmark(murex=measure(BSM_PRICE)))
    run = workflow.store.get("pricing_run", run_job(workflow, submission, benchmark)["run_id"])
    assert run["inputs"]["spot"] == 100.0
    assert run["framework"]["value"] == pytest.approx(BSM_PRICE)
    assert run["workbook"]["value"] == pytest.approx(BSM_PRICE)
    assert len(run["cases"]) == 1


def test_a_historical_independent_figure_is_finally_compared(workflow, tmp_path, monkeypatch):
    """It has been written onto every benchmark since day one and never once
    passed to compare()."""
    import workflow_service as ws
    monkeypatch.setattr(ws, "execute_workbook",
                        lambda path, binding, inputs, timeout=120: {"value": BSM_PRICE})
    submission = bound_submission(workflow, tmp_path)
    benchmark = workflow.save_benchmark(ready_benchmark(
        murex=measure(BSM_PRICE),
        historical_independent=measure(BSM_PRICE, "historical_independent")))
    run = workflow.store.get("pricing_run", run_job(workflow, submission, benchmark)["run_id"])
    assert ("framework", "historical_independent") in \
        {(c["actual_origin"], c["reference_origin"]) for c in run["comparisons"]}


def test_start_still_accepts_one_benchmark_id(workflow, tmp_path):
    submission = bound_submission(workflow, tmp_path)
    benchmark = workflow.save_benchmark(ready_benchmark())
    job = workflow.start(submission["id"], benchmark["id"])
    workflow.cancel(job["id"])
    assert job["benchmark_ids"] == [benchmark["id"]]
    assert job["benchmark_id"] == benchmark["id"]


def test_the_job_budget_scales_with_the_number_of_cases(workflow, tmp_path):
    submission, binding = bound_cases(workflow, tmp_path)
    job = workflow.start(submission["id"], binding["case_benchmark_ids"])
    workflow.cancel(job["id"])
    assert job["deadline_seconds"] == 300 + 30 * 3


def test_a_case_does_not_repeat_the_same_blocker(workflow, tmp_path):
    """The benchmark states it and the run re-checks it. A reviewer reading
    "Missing input: volatility" twice learns nothing the second time."""
    rows = CASE_ROWS + [(None, 100.0, 0.2, 0.05, 0.0, 5.0)]
    submission, binding = bound_cases(workflow, tmp_path, rows=rows)
    run = workflow.store.get("pricing_run", run_cases(workflow, submission, binding)["run_id"])
    blocked = next(c for c in run["cases"] if c["state"] == "blocked")
    assert len(blocked["blockers"]) == len(set(blocked["blockers"]))


# ---------------------------------------------------------------------------
# The analysis workflow: documentation and executed tests without a benchmark.
# ---------------------------------------------------------------------------

def test_the_analysis_job_documents_validates_and_exports_in_order(workflow, tmp_path, monkeypatch, documentation_written):
    """An issued run's product is a report and a PDF, and the submission records
    how far each stage actually got. (A run whose write-up is the template is
    held instead, with no file: test_assessment.)"""
    from pathlib import Path

    import report_templates
    import workflow_service as ws
    from workbench_store import now
    from workflow_service import execute_analysis_job

    exported = {}

    def stub_pdf(snapshot, target, logo_uri=None):
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_bytes(b"%PDF-1.7 stub")
        exported["template"] = snapshot["template"]
        return target

    monkeypatch.setattr(report_templates, "export_pdf", stub_pdf)
    monkeypatch.setattr(ws, "execute_workbook",
                        lambda path, binding, inputs, timeout=120: {"value": BSM_PRICE})
    # The audit workbook is built for real; conftest keeps Excel out of it.
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    job = workflow.store.put("job", {
        "state": "queued", "mode": "analysis", "submission_id": submission["id"],
        "reviewed_by": None, "artifact_dir": str(tmp_path / "analysis"),
        "created_at": now(), "events": [], "deadline_seconds": 900})
    execute_analysis_job(workflow.store, job["id"])

    finished = workflow.store.get("job", job["id"])
    assert finished["state"] == "completed", finished.get("error")
    stages = [e["message"].split(" ")[0] for e in finished["events"]]
    # ... methodology written, then the documentation agent's step and its
    # outcome (a stand-in write-up here), then the exports.
    assert stages == ["Checking", "Executing", "Writing", "Writing", "Documentation", "Rendering", "Writing"]
    assert finished["assessment_state"] == "issued"
    assert finished["events"][-1]["message"].startswith("Writing the audit workbook")
    assert Path(finished["audit_path"]).exists() and finished["audit_error"] is None
    assert finished["audit_check"]["state"] == "not_verified" and "Excel" in finished["audit_check"]["reason"]
    assert Path(finished["pdf_path"]).read_bytes().startswith(b"%PDF")
    assert exported["template"] == "model_validation"

    report = workflow.store.get("report", finished["report_id"])
    assert report["template"] == "model_validation"
    assert report["review_status"] == "Draft"
    assert report["documentation"]["completeness"]["technical"] in ("partial", "complete")

    run = workflow.store.get("pricing_run", finished["run_id"])
    assert run["mode"] == "analysis"
    assert run["validation"]["counts"]

    refreshed = workflow.store.get("submission", submission["id"])
    assert refreshed["latest_report_id"] == finished["report_id"]
    assert refreshed["stages"]["pdf"] == "generated"
    assert refreshed["stages"]["validation"] == finished["validation_state"]


def test_an_orphaned_worker_cannot_resurrect_an_interrupted_job(workflow, tmp_path):
    """After a restart marks a job interrupted, a still-running detached worker's
    next write must be refused - previously it overwrote `interrupted` with
    `running` and then `completed`."""
    from workflow_service import execute_analysis_job
    job = workflow.store.put("job", {"state": "interrupted", "mode": "analysis",
                                     "submission_id": "vanished", "events": [],
                                     "artifact_dir": str(tmp_path), "deadline_seconds": 900})
    execute_analysis_job(workflow.store, job["id"])
    record = workflow.store.get("job", job["id"])
    assert record["state"] == "interrupted"
    assert record["events"] == []
    assert "run_id" not in record


def test_cancelling_a_finished_job_keeps_its_verdict(workflow):
    job = workflow.store.put("job", {"state": "completed", "events": [], "run_id": "r-1"})
    record = workflow.cancel(job["id"])
    assert record["state"] == "completed"


def test_a_refused_upload_leaves_no_artifact_behind(workflow, tmp_path):
    import base64 as b64
    before = set(workflow.artifacts.glob("*.xlsx"))
    with pytest.raises(ValueError):
        workflow.upload("bad.xlsx", b64.b64encode(b"\xd0\xcf\x11\xe0 not a zip").decode())
    assert set(workflow.artifacts.glob("*.xlsx")) == before


def test_a_deferred_upload_settles_from_inferring_off_the_callers_thread(workflow, tmp_path):
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path), defer_inference=True)
    assert submission["state"] == "inferring"
    assert "Model inference has not completed" in submission["pricing_blockers"]
    settled = workflow.wait_for_inference(submission["id"], timeout=30)
    assert settled["state"] == "identified"
    assert settled["card_snapshot_id"]
    assert settled["adapter_candidates"] == ["black_scholes_merton"]


def test_analyse_refuses_while_inference_is_still_running(workflow, tmp_path):
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path), defer_inference=True)
    record = workflow.store.get("submission", submission["id"])
    if record["state"] == "inferring":
        with pytest.raises(ValueError, match="still running"):
            workflow.analyse(submission["id"])
    workflow.wait_for_inference(submission["id"], timeout=30)


def test_a_second_concurrent_analysis_of_one_submission_is_refused(workflow, tmp_path, monkeypatch):
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    launched = []
    monkeypatch.setattr(workflow, "_launch_job", lambda job: launched.append(job) or job)
    first = workflow.analyse(submission["id"])
    with pytest.raises(ValueError, match=first["id"]):
        workflow.analyse(submission["id"])
    workflow.store.put("job", {**workflow.store.get("job", first["id"]), "state": "failed"}, first["id"])
    assert workflow.analyse(submission["id"])["id"] != first["id"]


def test_a_broken_pdf_exporter_never_fails_a_finished_analysis(workflow, tmp_path, monkeypatch, documentation_written):
    """The report and run records ARE the deliverable; a missing browser is an
    environment gap recorded on the job, not a failed analysis."""
    from pathlib import Path

    import report_templates
    import workflow_service as ws
    from workbench_store import now
    from workflow_service import execute_analysis_job

    def broken(snapshot, target, logo_uri=None):
        raise RuntimeError("Edge browser is not installed")
    monkeypatch.setattr(report_templates, "export_pdf", broken)
    monkeypatch.setattr(ws, "execute_workbook",
                        lambda path, binding, inputs, timeout=120: {"value": BSM_PRICE})
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    job = workflow.store.put("job", {
        "state": "queued", "mode": "analysis", "submission_id": submission["id"],
        "reviewed_by": None, "artifact_dir": str(tmp_path / "analysis"),
        "created_at": now(), "events": [], "deadline_seconds": 900})
    execute_analysis_job(workflow.store, job["id"])

    finished = workflow.store.get("job", job["id"])
    assert finished["state"] == "completed", finished.get("error")
    assert finished["pdf_path"] is None
    assert "Edge browser is not installed" in finished["pdf_error"]
    assert workflow.store.get("report", finished["report_id"])["template"] == "model_validation"
    refreshed = workflow.store.get("submission", submission["id"])
    assert refreshed["stages"]["pdf"].startswith("failed:")
    assert refreshed["latest_report_id"] == finished["report_id"]


def test_an_unpriced_family_is_recorded_but_never_issued(workflow, tmp_path, monkeypatch):
    """A registered documentation-only family flows through analysis to a
    record - blocked numericals naming the family, researched documentation -
    but no PDF: nothing about this workbook's numbers can be said, so the
    reviewer's rule (2026-10-20) withholds it, and no write-up is paid for."""
    import report_templates
    from workbench_store import now
    from workbook_execution import inspect_workbook
    from workflow_service import execute_analysis_job
    from conftest import (UNPRICED_ADAPTER, UNPRICED_FAMILY, make_card,
                          make_swap_submission, make_unpriced_inputs)

    book = Workbook()
    sheet = book.active
    sheet.title = "CDS"
    sheet["A1"] = "reference entity"
    sheet["B1"] = "SYNTHETIC-CORP"
    sheet["A2"] = "hazard rate"
    sheet["B2"] = 0.02
    sheet["D1"] = "=EXP(-B2*1)"
    path = tmp_path / "cds.xlsx"
    book.save(path)
    sha = inspect_workbook(path)["workbook_sha256"]

    snapshot_card = workflow.store.snapshot(make_card("Hazard-rate CDS"))
    submission = make_swap_submission(inputs=make_unpriced_inputs(),
                                      specification={"adapter": UNPRICED_ADAPTER,
                                                     "workbook_sha256": sha},
                                      inferred_model_name="Hazard-rate CDS",
                                      workbook_sha256=sha)
    record = workflow.store.put("submission", {**submission, "card_snapshot_id": snapshot_card["id"],
                                               "path": str(path), "original_name": "cds.xlsx",
                                               "created_at": now()})

    exported = {}
    def stub_pdf(report, target, logo_uri=None):
        from pathlib import Path as P
        P(target).parent.mkdir(parents=True, exist_ok=True)
        P(target).write_bytes(b"%PDF-1.7 stub")
        exported["template"] = report["template"]
        return target
    monkeypatch.setattr(report_templates, "export_pdf", stub_pdf)
    job = workflow.store.put("job", {"state": "queued", "mode": "analysis",
                                     "submission_id": record["id"], "reviewed_by": None,
                                     "artifact_dir": str(tmp_path / "analysis"),
                                     "created_at": now(), "events": [], "deadline_seconds": 900})
    execute_analysis_job(workflow.store, job["id"])

    finished = workflow.store.get("job", job["id"])
    assert finished["state"] == "completed", finished.get("error")
    assert finished["validation_state"] == "partial"
    report = workflow.store.get("report", finished["report_id"])
    documentation = report["documentation"]
    assert documentation["content_basis"] == "researched"
    assert documentation["scope"] == "Hazard-rate CDS"
    run = workflow.store.get("pricing_run", finished["run_id"])
    coverage = next(t for t in run["validation"]["tests"] if t["id"] == "scenario_coverage")
    assert coverage["status"] == "blocked" and UNPRICED_FAMILY in coverage["reason"]
    assert finished["assessment_state"] == "withheld" and finished["pdf_path"] is None and not exported
    assert report["assessment"]["reasons"][0]["code"] == "no_valuation"
    assert documentation["tailoring"]["state"] == "not_needed"


# ---------------------------------------------------------------------------
# The live market: series named once, then every validation takes a fresh snapshot.
# ---------------------------------------------------------------------------

from datetime import date as _date, datetime as _datetime, timezone as _timezone

MARKET_DAY = _date(2020, 4, 22)
SERIES = {"spot": "NPN.JO", "rate": "zar_jibar_3m", "volatility": "as_booked"}


def live_feed(monkeypatch):
    """The feed as it answers on the market day: the JSE in cents, JIBAR a day late."""
    import live_market
    import market_feed as mf
    from market_fixtures import FakeHttp
    ts = int(_datetime(2020, 4, 22, tzinfo=_timezone.utc).timestamp())
    http = FakeHttp({"chart/NPN.JO": {"chart": {"result": [{"meta": {"currency": "ZAc", "regularMarketPrice": 10050.0,
                                                                      "regularMarketTime": ts + 40000}}]}},
                     "CurrentMarketRates": [{"Name": "Jibar - 3 months", "Value": 5.0, "Date": "2020-04-21"}]})
    monkeypatch.setattr(live_market, "market_date", lambda today=None: MARKET_DAY)
    monkeypatch.setattr(live_market, "providers", lambda _: {"yahoo": mf.Yahoo(http), "sarb": mf.Sarb(http)})
    return http


def test_a_run_with_named_series_is_also_tested_on_todays_market(workflow, tmp_path, monkeypatch, documentation_written):
    import hashlib
    from pathlib import Path

    from openpyxl import load_workbook

    import report_templates
    import workflow_service as ws
    from workbench_store import now
    from workflow_service import execute_analysis_job

    def stub_pdf(snapshot, target, logo_uri=None):
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_bytes(b"%PDF-1.7 stub")
        return target

    live_feed(monkeypatch)
    monkeypatch.setattr(report_templates, "export_pdf", stub_pdf)
    monkeypatch.setattr(ws, "execute_workbook", lambda path, binding, inputs, timeout=120, **kw: {"value": BSM_PRICE})
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    workflow.store.transact("submission", submission["id"], lambda s: {**s, "live_market": {
        "version": "live-market.v1", "series": SERIES, "by": "A Reviewer", "at": now()}})
    job = workflow.store.put("job", {"state": "queued", "mode": "analysis", "submission_id": submission["id"],
                                     "reviewed_by": None, "artifact_dir": str(tmp_path / "analysis"),
                                     "created_at": now(), "events": [], "deadline_seconds": 900})
    execute_analysis_job(workflow.store, job["id"])

    finished = workflow.store.get("job", job["id"])
    assert finished["state"] == "completed", finished.get("error")
    # The snapshot is taken before any Excel time is spent.
    assert [e["message"].split(" ")[0] for e in finished["events"]][:3] == ["Checking", "Taking", "Executing"]
    report = workflow.store.get("report", finished["report_id"])
    live = report["run"]["validation"]["live_market"]
    assert live["state"] == "ready" and live["chosen_by"] == "A Reviewer" and live["market_date"] == "2020-04-22"
    snapshot = Path(live["snapshot"]["file"])
    assert snapshot.parent == tmp_path / "analysis" / "market"
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == live["snapshot"]["sha256"]
    assert finished["live_market"] == {"state": "ready", "snapshot_sha256": live["snapshot"]["sha256"]}
    # This workbook maps no value cell, so it was never recalculated on its own
    # inputs: QuantLib is valued on the live market, the workbook is not, and the
    # report says why in one gap.
    tests = {t["id"]: t for t in report["run"]["validation"]["tests"]}
    assert finished["workbook_reproduced"] is False and tests["workbook_recalculation"]["status"] == "blocked"
    assert tests["live_market_repricing"]["status"] == "passed"
    assert tests["workbook_live_market"]["status"] == "not_applicable"
    assert "not recalculated on its own inputs" in tests["workbook_live_market"]["reason"]
    assert [g for g in report["assessment"]["gaps"] if g["area"] == "Live market"]
    documentation = report["documentation"]
    assert {s["id"]: s for s in documentation["sources"]}["market_snapshot"]["sha256"] == live["snapshot"]["sha256"]
    assert any(f["file"] == "live_market.py" for f in documentation["implementation"])
    assert any("The live market (series named by A Reviewer)" in str(x) for x in documentation["limitations"])
    assert finished["assessment_state"] == "issued" and "Live market" in load_workbook(finished["audit_path"]).sheetnames
    # The PDF says which inputs moved and where from, and names the snapshot among its records.
    html = report_templates.render_report(report)
    assert "At the most recent market" in html and "feed:yahoo:NPN.JO@2020-04-22" in html and "Market snapshot" in html
    assert html.count(live["snapshot"]["sha256"]) >= 2 and "<h2>Live market</h2>" in html


def test_naming_todays_market_needs_a_name_and_starts_a_validation(workflow, tmp_path, monkeypatch):
    live_feed(monkeypatch)
    launched = []
    monkeypatch.setattr(workflow, "_launch_job", lambda job: launched.append(job) or job)
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    with pytest.raises(ValueError, match="Put your name to it"):
        workflow.set_live_market(submission["id"], SERIES, reviewer=" ")
    with pytest.raises(ValueError, match="not a symbol"):
        workflow.set_live_market(submission["id"], {**SERIES, "spot": "NPN JO!"}, reviewer="A Reviewer")
    assert not launched and "live_market" not in workflow.store.get("submission", submission["id"])
    job = workflow.set_live_market(submission["id"], {**SERIES, "spot": " npn.jo "}, reviewer="A Reviewer")
    assert [j["id"] for j in launched] == [job["id"]] and job["mode"] == "analysis"
    chosen = workflow.store.get("submission", submission["id"])["live_market"]
    assert chosen["series"] == SERIES and chosen["by"] == "A Reviewer" and chosen["adapter"] == "black_scholes_merton"
    said = [i for i in workflow.thread(submission["id"])["items"] if i["kind"] == "live_market"]
    assert said[-1]["text"] == "Test every validation on the live market: spot NPN.JO; rate from ZAR 3-month JIBAR (SARB); volatility as booked"
    with pytest.raises(ValueError, match="running"):
        workflow.set_live_market(submission["id"], None, reviewer="A Reviewer")
    workflow.cancel(job["id"])
    assert workflow.set_live_market(submission["id"], None, reviewer="A Reviewer")["cleared"]
    assert "live_market" not in workflow.store.get("submission", submission["id"]) and len(launched) == 1
    with pytest.raises(ValueError, match="not being tested"):
        workflow.set_live_market(submission["id"], None, reviewer="A Reviewer")
