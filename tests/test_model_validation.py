"""Executed tests stay honest: blocked stays visible, nothing passes unearned.

The end state these tests guard is the validation record the analysis report
prints. A complete swap must actually execute the whole catalogue - independent
repricing, invariants, sensitivities and boundary cases - while an incomplete
one must block each affected numerical test with the real gap as its reason
rather than fabricating inputs or quietly skipping. The review gate is part of
the contract: a presumed identity executes nothing until someone puts their
name to it.
"""

from __future__ import annotations

import pytest

from conftest import (SWAP_EXPECTED_NPV, UNPRICED_ADAPTER, UNPRICED_FAMILY,
                      make_swap_submission, make_unpriced_inputs)
from model_validation import run_validation

NUMERICAL_IDS = ("base_valuation", "independent_repricing", "workbook_recalculation",
                 "cashflow_reconciliation", "notional_scaling", "direction_reversal",
                 "par_rate", "discount_sensitivity", "projection_sensitivity",
                 "spread_sensitivity", "settlement_inclusion", "zero_rates",
                 "negative_rates", "matured_flows", "missing_fixing")


def by_id(validation):
    return {t["id"]: t for t in validation["tests"]}


def test_a_complete_swap_executes_the_whole_catalogue():
    validation = run_validation(make_swap_submission())
    tests = by_id(validation)
    assert not validation["counts"].get("failed")
    assert abs(tests["base_valuation"]["actual"] - SWAP_EXPECTED_NPV) < 1e-6
    for executed in ("base_valuation", "independent_repricing", "net_pv_reconciliation",
                     "notional_scaling", "direction_reversal", "par_rate",
                     "discount_sensitivity", "projection_sensitivity", "spread_sensitivity",
                     "settlement_exclude", "settlement_include", "matured_flows",
                     "zero_rates_repricing", "negative_rates_repricing", "missing_fixing"):
        assert tests[executed]["status"] == "passed", (executed, tests[executed])
    # Without an Excel executor the recalculation is a visible gap, never a pass.
    assert tests["workbook_recalculation"]["status"] == "blocked"
    assert validation["state"] == "partial"
    # Every scenario retains its exact frozen inputs for reproduction.
    assert set(validation["scenarios"]) >= {"base", "notional_scaling", "direction_reversal"}
    assert all(s["sha256"] for s in validation["scenarios"].values())


def test_native_recalculation_compares_against_the_supplied_executor():
    def recalculate(values):
        doubled = values["legs"][0]["notional"] == 20000000
        return {"value": 2 * SWAP_EXPECTED_NPV if doubled else SWAP_EXPECTED_NPV}
    validation = run_validation(make_swap_submission(), execute_excel=recalculate)
    tests = by_id(validation)
    assert tests["workbook_recalculation"]["status"] == "passed"
    assert tests["workbook_notional_scaling"]["status"] == "passed"
    assert validation["state"] == "completed"
    assert set(validation["counts"]) == {"passed"}


def test_a_failing_workbook_recalculation_is_reported_not_replaced():
    def broken(values):
        raise ValueError("Excel formula error in value: #DIV/0!")
    validation = run_validation(make_swap_submission(), execute_excel=broken)
    recalc = by_id(validation)["workbook_recalculation"]
    assert recalc["status"] == "failed"
    assert "#DIV/0!" in recalc["reason"]
    assert validation["state"] == "failed"


def test_an_unavailable_excel_environment_never_masquerades_as_a_model_failure():
    """"Excel is not installed" is the machinery failing, not the workbook: the
    check blocks as an environment fault a rerun can clear, and the validation
    verdict stays partial rather than failed."""
    from workbook_execution import ExcelUnavailable

    def unavailable(values):
        raise ExcelUnavailable("Excel is not installed on this machine")
    validation = run_validation(make_swap_submission(), execute_excel=unavailable)
    recalc = by_id(validation)["workbook_recalculation"]
    assert recalc["status"] == "blocked"
    assert recalc["evidence"]["fault"] == "environment"
    assert "Excel is not installed" in recalc["reason"]
    assert validation["state"] == "partial"
    assert not validation["counts"].get("failed")


def test_missing_inputs_block_each_numerical_test_with_the_real_gap():
    inputs = make_swap_submission()["specification"]["inputs"]
    for gone in ("legs", "settlement_date", "include_settlement_date_flows"):
        inputs.pop(gone)
    validation = run_validation(make_swap_submission(inputs=inputs))
    tests = by_id(validation)
    assert tests["input_completeness"]["status"] == "failed"
    assert "Missing input: legs" in tests["input_completeness"]["actual"]
    for test_id in NUMERICAL_IDS:
        assert tests[test_id]["status"] == "blocked", test_id
        assert "Missing input" in tests[test_id]["reason"]
    assert validation["state"] == "failed"
    assert validation["outputs"] == {} and validation["scenarios"] == {}


def test_an_unpriced_family_blocks_honestly_instead_of_borrowing_mathematics():
    """The dispatch contract: a registered model whose family has no pricer
    must never ride the swap or option path. Every numerical test blocks with
    the coverage gap named, and the job-facing state is partial, not failed."""
    submission = make_swap_submission(inputs=make_unpriced_inputs(),
                                      specification={"adapter": UNPRICED_ADAPTER},
                                      inferred_model_name="Hazard-rate CDS")
    validation = run_validation(submission)
    tests = by_id(validation)
    assert tests["input_completeness"]["status"] == "passed"
    assert tests["scenario_coverage"]["status"] == "blocked"
    assert UNPRICED_FAMILY in tests["scenario_coverage"]["reason"]
    for test_id in NUMERICAL_IDS:
        assert tests[test_id]["status"] == "blocked", test_id
        assert UNPRICED_FAMILY in tests[test_id]["reason"]
    assert validation["state"] == "partial"
    assert not validation["counts"].get("failed")
    assert validation["outputs"] == {} and validation["scenarios"] == {}


def test_an_unpriced_family_gets_no_independent_swap_arithmetic():
    """Leg-shaped inputs alone must not route an unknown product into the
    vanilla swap DCF: dispatch is by family, not by the shape of the inputs."""
    from independent_valuation import independent_value
    with pytest.raises(ValueError, match=UNPRICED_FAMILY):
        independent_value(UNPRICED_ADAPTER, {"legs": [{"type": "fixed"}]})


def test_pricing_an_unpriced_family_names_the_coverage_gap():
    from pricing_engine import _price
    with pytest.raises(ValueError, match=UNPRICED_FAMILY):
        _price({"adapter": UNPRICED_ADAPTER, "inputs": make_unpriced_inputs()})


def test_a_presumed_identity_executes_nothing_without_a_named_reviewer():
    submission = make_swap_submission(identity_basis="presumed")
    unreviewed = by_id(run_validation(submission))
    assert unreviewed["model_identity"]["status"] == "unassessed"
    assert unreviewed["base_valuation"]["status"] == "blocked"
    assert "review" in unreviewed["base_valuation"]["reason"].lower()
    reviewed = by_id(run_validation(submission, reviewed_by="A Reviewer"))
    assert reviewed["base_valuation"]["status"] == "passed"
