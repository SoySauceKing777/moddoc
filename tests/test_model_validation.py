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
                 "discount_convexity", "projection_convexity",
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
                     "discount_convexity", "projection_convexity",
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
    # Not applicable is the swap's sensitivity coverage: it maps only a value.
    assert set(validation["counts"]) == {"passed", "not_applicable"}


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


def test_a_futures_lattice_executes_its_own_catalogue():
    """Every id the tree catalogue promises is produced, and each invariant a
    driftless CRR lattice must satisfy exactly is held to the 1e-6 policy."""
    from conftest import TREE_EXPECTED_VALUE, make_tree_submission
    from model_validation import TREE_TESTS
    validation = run_validation(make_tree_submission())
    tests = by_id(validation)
    assert not validation["counts"].get("failed")
    assert abs(tests["base_valuation"]["actual"] - TREE_EXPECTED_VALUE) < 1e-9
    for test_id in TREE_TESTS:
        assert test_id in tests, test_id
        assert tests[test_id]["status"] == ("blocked" if test_id == "workbook_recalculation" else "passed"), (test_id, tests[test_id])
    ladder = tests["step_convergence"]["evidence"]
    assert list(ladder["steps"].values()) == [30, 60, 120]
    assert abs(ladder["signed_differences"]["european_steps_4n"]) < abs(ladder["signed_differences"]["european_twin"])
    assert tests["put_call_parity"]["evidence"]["absolute_difference"] < 1e-9
    assert tests["quantlib_crr_cross_check"]["evidence"]["probability_rule"] == "log_drift"
    assert tests["delta_central"]["evidence"]["materiality_band"] in ("negligible", "minor", "material", "severe")
    assert validation["state"] == "partial"


def test_lattice_refusals_are_boundary_passes_not_failures():
    """Zero volatility, an expired option and a one-step tree are cases the
    lattice must refuse; refusing them is the pass, and the reason is kept."""
    from conftest import make_tree_submission
    tests = by_id(run_validation(make_tree_submission()))
    assert "zero volatility" in tests["zero_volatility_rejected"]["actual"].lower()
    assert "precedes valuation_date" in tests["expired_option"]["actual"]
    assert "steps" in tests["steps_below_minimum"]["actual"]


def test_a_blocked_lattice_lists_its_own_catalogue_not_the_swaps():
    from conftest import make_tree_inputs, make_tree_submission
    from model_validation import TREE_TESTS
    inputs = make_tree_inputs()
    inputs.pop("forward")
    tests = by_id(run_validation(make_tree_submission(inputs=inputs)))
    for test_id in TREE_TESTS:
        assert tests[test_id]["status"] == "blocked", test_id
        assert "Missing input: forward" in tests[test_id]["reason"]
    assert "par_rate" not in tests


def test_a_catalogue_id_is_the_same_kind_of_test_blocked_as_it_is_run():
    """A blocked catalogue reports each id as the kind of test it is.

    The catalogue tuples are emitted wholesale when prerequisites are missing,
    and a run emits each id with its own category. The two must agree: a test
    that is a sensitivity when it runs and a valuation check when it does not
    is grouped under the wrong heading in the report and counted as the wrong
    kind in the validation method. This pins CATALOGUE_CATEGORY to what the
    runs actually emit, so the map cannot drift away from them.
    """
    from conftest import make_tree_inputs, make_tree_submission
    from model_validation import TREE_TESTS, catalogue_category
    inputs = make_tree_inputs()
    inputs.pop("forward")
    blocked = by_id(run_validation(make_tree_submission(inputs=inputs)))
    ran = by_id(run_validation(make_tree_submission()))
    for test_id in TREE_TESTS:
        kind = catalogue_category("binomial_tree", test_id)
        assert blocked[test_id]["category"] == kind, (test_id, blocked[test_id]["category"], kind)
        assert ran[test_id]["category"] == kind, (test_id, ran[test_id]["category"], kind)
    assert ran["delta_central"]["category"] == "sensitivity"
    assert blocked["delta_central"]["category"] == "sensitivity"


def test_every_family_catalogue_names_the_kind_each_of_its_tests_is():
    """The same agreement for the swap and closed-form families, over the ids
    each one actually emits. A catalogue id the run spells differently - a
    per-leg reconciliation, a scenario repricing - is not asserted here; the
    run is the authority on the ids it produces, and the catalogue only has to
    be right about the kind of the ones it shares."""
    from test_workbook_scenarios import option_submission
    from model_validation import NUMERICAL_TESTS, OPTION_TESTS, catalogue_category
    for family, catalogue, validation in (
            ("interest_rate_swap", NUMERICAL_TESTS, run_validation(make_swap_submission())),
            ("black_scholes", OPTION_TESTS, run_validation(option_submission()))):
        tests = by_id(validation)
        shared = [t for t in catalogue if t in tests]
        assert shared, family
        for test_id in shared:
            kind = catalogue_category(family, test_id)
            assert tests[test_id]["category"] == kind, (family, test_id, tests[test_id]["category"], kind)


# ---------------------------------------------------------------------------
# Case tables: a developer's book of trades, validated as one model.
# ---------------------------------------------------------------------------

CASE_CONSTANTS = {"valuation_date": "2020-04-20", "currency": "ZAR", "expiry_date": "2021-04-20",
                  "day_count": "Actual365Fixed", "option_type": "call"}


def case_submission(rows, computed="G"):
    """rows: (spot or None, strike, declared). Vol 20%, r 5%, q 0, one year."""
    table = {"sheet": "Cases", "header_row": 8, "declared_column": "F", "computed_columns": [computed] if computed else [],
             "columns": {"spot": "A", "strike": "B", "volatility": "C", "risk_free_rate": "D", "dividend_yield": "E"},
             "rows": []}
    for i, (spot, strike, declared) in enumerate(rows, 9):
        values = {"strike": strike, "volatility": 0.2, "risk_free_rate": 0.05, "dividend_yield": 0.0}
        blockers = []
        if spot is None: blockers.append(f"Cases row {i}: no value for spot")
        else: values["spot"] = spot
        table["rows"].append({"row": i, "label": f"Cases row {i}", "values": values, "declared": declared, "blockers": blockers})
    return make_swap_submission(inputs=dict(CASE_CONSTANTS), case_table=table,
                                specification={"adapter": "black_scholes_merton", "outputs": {},
                                               "output_measure": {"currency": "ZAR", "unit": "currency",
                                                                  "quotation_basis": "per_unit", "sign_convention": "long"}},
                                inferred_model_name="Black-Scholes-Merton book")


def exact(spot, strike=100.0):
    from independent_valuation import option_value
    return option_value("black_scholes_merton", {**CASE_CONSTANTS, "spot": spot, "strike": strike, "volatility": 0.2,
                                                 "risk_free_rate": 0.05, "dividend_yield": 0.0})["value"]


def test_the_representative_case_is_the_first_one_that_can_run():
    from model_validation import case_table_plan
    plan = case_table_plan(case_submission([(None, 100.0, 10.450584), (110.0, 100.0, 17.662954)]))
    assert plan["representative"]["label"] == "Cases row 10"
    spec = plan["submission"]["specification"]
    assert spec["inputs"]["spot"] == 110.0 and spec["input_issues"] == []
    assert spec["provenance"]["spot"]["cell"] == "A10" and spec["provenance"]["spot"]["case"] == "Cases row 10"
    assert spec["outputs"]["value"] == {"sheet": "Cases", "cell": "G10", "scale": 1}
    assert plan["cases"][0]["issues"] == ["Cases row 9: no value for spot", "Missing input: spot"]


def test_every_case_is_held_against_its_declared_and_computed_values():
    from model_validation import run_validation
    from workbook_execution import ExcelUnavailable
    submission = case_submission([(100.0, 100.0, 10.450584),   # right, to six places
                                  (110.0, 100.0, 17.662954),   # right, but Excel errors on this row
                                  (90.0, 100.0, 5.0),          # declared wrongly
                                  (None, 100.0, 1.0),          # cannot run
                                  (105.0, 100.0, None)])       # nothing declared
    from model_validation import case_table_plan
    plan = case_table_plan(submission)
    read = {"value": exact(100.0), "case_11": exact(90.0), "case_13": exact(105.0) + 0.5,
            "errors": {"case_10": "Excel formula error: #DIV/0!"}}
    validation = run_validation(submission, case_plan=plan, read_workbook_cases=lambda cells: dict(read),
                                execute_excel=lambda values: {"value": exact(100.0)})
    tests = by_id(validation)
    assert tests["base_valuation"]["status"] == "passed" and tests["independent_repricing"]["status"] == "passed"
    assert tests["workbook_recalculation"]["status"] == "passed", "the representative row recalculates in Excel"
    assert tests["case_row_9"]["status"] == "passed"
    assert tests["case_row_9"]["evidence"]["declared_tolerance"] == pytest.approx(1e-6, abs=2e-12)
    assert abs(tests["case_row_9"]["evidence"]["workbook_difference"]) < 1e-12
    assert tests["case_row_10"]["status"] == "failed" and "#DIV/0!" in tests["case_row_10"]["reason"]
    assert tests["case_row_11"]["status"] == "failed" and "beyond" in tests["case_row_11"]["reason"]
    assert tests["case_row_12"]["status"] == "blocked" and "no value for spot" in tests["case_row_12"]["reason"]
    assert tests["case_row_13"]["status"] == "failed" and "workbook's own computed value" in tests["case_row_13"]["reason"]
    assert validation["state"] == "failed"
    # Excel unavailable: the declared comparison still stands on its own.
    def unavailable(cells): raise ExcelUnavailable("Excel is not installed")
    validation = run_validation(submission, case_plan=plan, read_workbook_cases=unavailable)
    row9 = by_id(validation)["case_row_9"]
    assert row9["status"] == "passed" and row9["evidence"]["workbook"].startswith("not compared: Environment")


def test_a_case_with_nothing_to_compare_is_unassessed_not_passed():
    from model_validation import case_table_plan, run_validation
    submission = case_submission([(100.0, 100.0, None)], computed=None)
    tests = by_id(run_validation(submission, case_plan=case_table_plan(submission)))
    assert tests["case_row_9"]["status"] == "unassessed"


@pytest.mark.parametrize("declared,tolerance", [
    (12.599982, 1e-6),   # six places: half a unit is 5e-7, but never tighter than the policy
    (4.76, 5e-3), (10.0, 5e-2), (1e-7, 1e-6), (1.25e-3, 5e-6), (3e20, 0.5)])
def test_a_declared_value_is_held_to_the_precision_it_is_stated_to(declared, tolerance):
    from model_validation import declared_tolerance
    assert declared_tolerance(declared) == pytest.approx(tolerance, rel=1e-6, abs=2e-12)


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


def test_the_missing_fixing_scenario_is_live_on_a_forward_starting_swap():
    """A forward-starting swap settles months after valuation. The scenario's
    constructed coupon (30 days before to 60 days after valuation) paid before
    that settlement, was excluded as matured, needed no fixing, and priced:
    a passed-for-the-wrong-reason turned into a failed boundary test."""
    from conftest import make_swap_inputs
    from model_validation import _swap_scenarios
    from pricing_engine import price_many
    inputs = make_swap_inputs()
    inputs['settlement_date'] = '2027-03-25'   # six months after valuation
    scenarios = {}
    _swap_scenarios(inputs, lambda key, values: scenarios.__setitem__(key, values))
    trial = scenarios['missing_fixing']
    assert trial['settlement_date'] == inputs['valuation_date']
    slot = price_many([{'adapter': 'fixed_float_irs', 'inputs': trial}])[0]
    assert 'fixing' in slot.get('error', '').lower(), slot


def test_a_vba_project_is_reported_as_unassessed_not_failed():
    """Nothing executed it and nothing assessed it: the reviewer reads it in
    the findings table, and the workbook's numbers are judged as usual."""
    from conftest import make_swap_submission
    submission = make_swap_submission(macro_project={"part": "xl/vbaProject.bin", "bytes": 2048})
    validation = run_validation(submission)
    tests = {t["id"]: t for t in validation["tests"]}
    assert tests["vba_project"]["status"] == "unassessed" and tests["vba_project"]["category"] == "static"
    assert "never executed" in tests["vba_project"]["actual"]
    assert tests["base_valuation"]["status"] == "passed"
    assert not validation["counts"].get("failed")
