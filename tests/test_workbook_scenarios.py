"""The workbook checked under the framework's scenarios, not only at its own inputs.

A workbook used to be recalculated once, at its own inputs: a put branch, an
expiry guard or a mis-scaled Greek beside a correct base value passed
unnoticed. These tests hold the general rules: every scenario the framework
prices is run through the workbook where its changed inputs can be written
faithfully, and said not to be where they cannot; two-way choices are priced
both ways; every mapped output is tested or reported as untested.

Nothing here names a model family in its rules; the option is the example
because a call/put switch is the plainest branch a base case never takes.
"""
from __future__ import annotations

import math
from datetime import date

import pytest
from openpyxl import Workbook
from openpyxl.worksheet.datavalidation import DataValidation

import model_validation as mv
import workbook_execution as we
from conftest import make_swap_submission
from independent_valuation import option_value
from model_documentation import build_documentation, input_unit, validation_method
from workbook_execution import NotWritable, choice_lists, scenario_binding, workbook_spelling

BSM = {"valuation_date": "2026-10-12", "expiry_date": "2027-04-16", "day_count": "Actual365Fixed", "currency": "ZAR",
       "spot": 312.45, "strike": 300.0, "volatility": 0.24, "risk_free_rate": 0.0785, "dividend_yield": 0.031,
       "option_type": "call"}
CELLS = {"value": {"sheet": "Pricing", "cell": "B25", "scale": 1}, "delta": {"sheet": "Pricing", "cell": "B33", "scale": 1},
         "gamma": {"sheet": "Pricing", "cell": "B34", "scale": 1}, "vega": {"sheet": "Pricing", "cell": "B35", "scale": 1}}


def option_submission(outputs=None, **inputs):
    return make_swap_submission(
        inputs={**BSM, **inputs},
        specification={"adapter": "black_scholes_merton", "outputs": outputs or CELLS,
                       "output_measure": {"currency": "ZAR", "unit": "currency", "quotation_basis": "per_unit", "sign_convention": "long"},
                       "provenance": {"option_type": {"sheet": "Inputs", "cell": "B8", "status": "supplied", "value": "Call"}}},
        original_name="black_scholes_option.xlsx", inferred_model_name="Black-Scholes-Merton European option")


def greeks(p):
    """What a correctly built workbook reports: value, delta, gamma, and vega per volatility point."""
    t = (date.fromisoformat(p["expiry_date"]) - date.fromisoformat(p["valuation_date"])).days / 365
    value = option_value("black_scholes_merton", p)["value"]
    if t <= 0 or p["volatility"] <= 0: return {"value": value, "delta": 0.0, "gamma": 0.0, "vega": 0.0}
    s, k, v, r, q = p["spot"], p["strike"], p["volatility"], p["risk_free_rate"], p["dividend_yield"]
    d1 = (math.log(s / k) + (r - q + v * v / 2) * t) / (v * math.sqrt(t))
    n = lambda x: (1 + math.erf(x / math.sqrt(2))) / 2
    pdf = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)
    dq = math.exp(-q * t)
    delta = dq * n(d1) if p["option_type"] == "call" else -dq * n(-d1)
    return {"value": value, "delta": delta, "gamma": dq * pdf / (s * v * math.sqrt(t)), "vega": s * dq * pdf * math.sqrt(t) / 100}


def workbook(fault=None, refuse=()):
    """A stand-in for Excel: a correct workbook, or one with a fault on one branch."""
    calls = []
    def execute(values):
        calls.append(values)
        for path in refuse:
            if values.get(path) != BSM.get(path): raise NotWritable(f"{path} is a convention no workbook cell states")
        out = greeks(values)
        if fault: out = fault(values, out)
        return out
    execute.calls = calls
    return execute


def by_id(validation):
    return {t["id"]: t for t in validation["tests"]}


# ---------------------------------------------------------------------------
# Writing a scenario into the workbook.
# ---------------------------------------------------------------------------

def test_the_base_run_writes_nothing_and_a_scenario_writes_only_what_it_changes():
    binding = {"input_cells": {"spot": {"sheet": "Inputs", "cell": "B14"}, "option_type": {"sheet": "Inputs", "cell": "B8"}},
               "structured_cells": []}
    provenance = {"option_type": {"value": "Call", "status": "supplied"}}
    call_binding, values = scenario_binding(binding, BSM, BSM, provenance)
    assert call_binding["input_cells"] == {} and values == BSM
    call_binding, values = scenario_binding(binding, BSM, {**BSM, "spot": 320.0}, provenance)
    assert set(call_binding["input_cells"]) == {"spot"} and values["spot"] == 320.0
    call_binding, values = scenario_binding(binding, BSM, {**BSM, "option_type": "put"}, provenance)
    assert set(call_binding["input_cells"]) == {"option_type"} and values["option_type"] == "Put"


def test_what_cannot_be_written_faithfully_is_refused_with_its_reason():
    binding = {"input_cells": {}, "structured_cells": [{"path": "discount_curve.zero_rates", "sheet": "Curve", "range": "C6:C16", "read_only": True}]}
    provenance = {"discount_curve": {"status": "derived", "reason": "The workbook holds this curve as zero rates against dates. More."},
                  "day_count": {"status": "inferred", "reason": "Years = days/365"}}
    base = {"discount_curve": {"discount_factors": [1.0, 0.9]}, "day_count": "Actual365Fixed"}
    with pytest.raises(NotWritable, match=r"held in a form the framework translated on the way in \(The workbook holds this curve as zero rates"):
        scenario_binding(binding, base, {**base, "discount_curve": {"discount_factors": [1.0, 0.8]}}, provenance)
    with pytest.raises(NotWritable, match="a convention no workbook cell states"):
        scenario_binding(binding, base, {**base, "day_count": "Actual360"}, provenance)


@pytest.mark.parametrize("held,current,new,options,spelled", [
    ("Call", "call", "put", (), "Put"), ("CALL", "call", "put", (), "PUT"), ("call", "call", "put", (), "put"),
    ("Futures style", "futures_style", "upfront", (), "Upfront"), ("C", "call", "put", ("Call", "Put"), "Put"),
])
def test_a_choice_is_written_in_the_workbooks_own_spelling(held, current, new, options, spelled):
    path = "premium_style" if "style" in current or "upfront" in new else "option_type"
    assert workbook_spelling(path, new, held, current, options) == spelled


@pytest.mark.parametrize("held,current,new", [("C", "call", "put"), ("Upfront", "upfront", "futures_style")])
def test_a_spelling_the_workbook_does_not_show_is_not_guessed(held, current, new):
    path = "option_type" if current == "call" else "premium_style"
    with pytest.raises(NotWritable):
        workbook_spelling(path, new, held, current)


def test_the_workbooks_own_drop_down_is_its_vocabulary(tmp_path):
    book = Workbook(); sheet = book.active; sheet.title = "Inputs"
    sheet["B8"] = "Call"; sheet["F1"] = "Long"; sheet["F2"] = "Short"
    literal = DataValidation(type="list", formula1='"Call,Put"'); ranged = DataValidation(type="list", formula1="$F$1:$F$2")
    sheet.add_data_validation(literal); sheet.add_data_validation(ranged); literal.add("B8"); ranged.add("B9")
    book.save(tmp_path / "v.xlsx")
    found = choice_lists(tmp_path / "v.xlsx", [{"sheet": "Inputs", "cell": "B8"}, {"sheet": "Inputs", "cell": "B9"}, {"sheet": "Inputs", "cell": "B10"}])
    assert found == {("Inputs", "B8"): ["Call", "Put"], ("Inputs", "B9"): ["Long", "Short"]}


# ---------------------------------------------------------------------------
# The workbook recalculated under the framework's scenarios.
# ---------------------------------------------------------------------------

def test_a_correct_workbook_is_checked_on_every_branch_it_holds():
    validation = mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True)
    tests = by_id(validation)
    assert validation["counts"].get("failed", 0) == 0
    for key in ("option_type_put", "at_expiry", "zero_volatility", "spot_up", "risk_free_rate_down", "dividend_yield_up"):
        assert tests["workbook_" + key]["status"] == "passed", key
    coverage = tests["workbook_scenario_coverage"]
    assert coverage["status"] == "passed" and coverage["evidence"]["ran"][0] == "option_type_put"
    for test in ("put_call_parity", "intrinsic_at_expiry", "zero_volatility_limit", "volatility_monotonic", "underlying_monotonic"):
        assert tests[test]["status"] == "passed", test


def test_a_fault_on_a_branch_the_base_case_never_takes_is_found():
    def wrong_put(values, out):
        return {**out, "value": out["value"] + 1.0} if values["option_type"] == "put" else out
    validation = mv.run_validation(option_submission(), execute_excel=workbook(wrong_put), workbook_scenarios=True)
    tests = by_id(validation)
    assert tests["workbook_recalculation"]["status"] == "passed"
    assert tests["workbook_option_type_put"]["status"] == "failed" and validation["state"] == "failed"


def traced(sub, *cells):
    """The submission with a complete trace of the cells its value reads."""
    sub["output_dependencies"] = [{"sheet": s, "cell": c} for s, c in (x.split("!") for x in ("Pricing!B25",) + cells)]
    sub["trace_truncations"] = []
    return sub


def test_a_choice_the_value_reads_is_tested_on_both_branches():
    def wrong_put(values, out):
        return {**out, "value": out["value"] + 1.0} if values["option_type"] == "put" else out
    validation = mv.run_validation(traced(option_submission(), "Inputs!B8"), execute_excel=workbook(wrong_put), workbook_scenarios=True)
    assert by_id(validation)["workbook_option_type_put"]["status"] == "failed"


def test_a_workbook_built_for_one_branch_is_not_asked_for_the_other():
    """A call-only formula beside an 'Option type' cell nothing reads: the put
    is never written into the workbook, and that is said, not failed."""
    excel = workbook()
    validation = mv.run_validation(traced(option_submission()), execute_excel=excel, workbook_scenarios=True)
    tests = by_id(validation)
    assert "workbook_option_type_put" not in tests
    assert all(call["option_type"] == "call" for call in excel.calls)
    coverage = tests["workbook_scenario_coverage"]
    assert coverage["status"] == "passed" and coverage["evidence"]["one_branch"] == ["option_type_put"]
    assert "one branch only, so it was not run under option_type_put" in coverage["reason"]
    assert "Pricing!B25 does not read Inputs!B8, which holds 'Call'" in coverage["reason"]
    # The framework still prices the other branch for its own checks.
    assert tests["option_type_put_repricing"]["status"] == "passed" and tests["put_call_parity"]["status"] == "passed"
    assert validation["state"] == "completed"


def test_a_choice_no_input_cell_holds_is_not_asked_of_the_workbook():
    sub = option_submission()
    sub["specification"]["provenance"]["option_type"] = {"status": "inferred", "value": "call", "sheet": "Pricing", "cell": "B25",
                                                         "reason": "The value formula prices a call"}
    tests = by_id(mv.run_validation(sub, execute_excel=workbook(), workbook_scenarios=True))
    coverage = tests["workbook_scenario_coverage"]
    assert "workbook_option_type_put" not in tests and coverage["status"] == "passed"
    assert "no input cell holds the option type, read from Pricing!B25" in coverage["reason"]
    assert coverage["evidence"]["inert_cells"] == []


def test_nothing_is_concluded_from_a_trace_cut_short():
    sub = traced(option_submission())
    sub["trace_truncations"] = ["The trace stopped after 5000 cells"]
    assert by_id(mv.run_validation(sub, execute_excel=workbook(), workbook_scenarios=True))["workbook_option_type_put"]["status"] == "passed"


def test_a_limit_the_workbook_could_not_calculate_is_reported_as_that_not_as_a_failure():
    """At expiry and at zero volatility a closed form's sigma*sqrt(T) is zero. A
    workbook with no guard there gives no value: it could not calculate the
    case, which the framework did. That is said as such, not as a wrong price."""
    def unguarded(values, out):
        if values["volatility"] == 0 or values["expiry_date"] == values["valuation_date"]:
            raise we.WorkbookNoValue("The workbook's value in Pricing!B25 is #DIV/0!")
        return out
    validation = mv.run_validation(option_submission(), execute_excel=workbook(unguarded), workbook_scenarios=True)
    tests = by_id(validation)
    assert validation["state"] == "uncalculated" and validation["counts"].get("failed", 0) == 0
    for key in ("at_expiry", "zero_volatility"):
        test, framework = tests["workbook_" + key], validation["outputs"][key]["value"]
        assert test["status"] == "not_calculated" and test["evidence"]["framework_value"] == framework
        assert f"#DIV/0!; the framework's value here is {framework:.10g}" in test["reason"]
    assert tests["intrinsic_at_expiry"]["status"] == "passed" and tests["zero_volatility_limit"]["status"] == "passed"


def test_no_value_is_still_a_failure_inside_the_model_and_a_wrong_value_at_a_limit_is_one():
    def no_value_off_the_base_spot(values, out):
        if values["spot"] != BSM["spot"]: raise we.WorkbookNoValue("The workbook's value in Pricing!B25 is #VALUE!")
        return out
    def wrong_at_expiry(values, out):
        return {**out, "value": out["value"] + 1.0} if values["expiry_date"] == values["valuation_date"] else out
    def crash_at_expiry(values, out):
        if values["expiry_date"] == values["valuation_date"]: raise RuntimeError("Excel could not open the workbook")
        return out
    for fault, key in ((no_value_off_the_base_spot, "spot_up"), (wrong_at_expiry, "at_expiry"), (crash_at_expiry, "at_expiry")):
        validation = mv.run_validation(option_submission(), execute_excel=workbook(fault), workbook_scenarios=True)
        assert by_id(validation)["workbook_" + key]["status"] == "failed" and validation["state"] == "failed", fault.__name__


def test_a_trade_at_the_limit_itself_is_still_a_failure():
    """Then the workbook cannot value the submitted trade at all: that is not a scenario."""
    def unguarded(values, out):
        if values["volatility"] == 0: raise we.WorkbookNoValue("The workbook's value in Pricing!B25 is #DIV/0!")
        return out
    validation = mv.run_validation(option_submission(volatility=0.0), execute_excel=workbook(unguarded), workbook_scenarios=True)
    assert by_id(validation)["workbook_recalculation"]["status"] == "failed" and validation["state"] == "failed"


def test_a_scenario_the_workbook_cannot_be_given_is_named_not_skipped():
    validation = mv.run_validation(option_submission(), execute_excel=workbook(refuse=("dividend_yield",)), workbook_scenarios=True)
    tests = by_id(validation)
    coverage = tests["workbook_scenario_coverage"]
    assert coverage["status"] == "unassessed"
    assert "dividend_yield is a convention no workbook cell states: dividend_yield_up, dividend_yield_down" in coverage["reason"]
    assert "workbook_dividend_yield_up" not in tests and tests["workbook_spot_up"]["status"] == "passed"


def test_the_number_of_workbook_recalculations_is_bounded(monkeypatch):
    monkeypatch.setenv("QM_WORKBOOK_SCENARIOS", "2")
    excel = workbook()
    validation = mv.run_validation(option_submission(), execute_excel=excel, workbook_scenarios=True)
    coverage = by_id(validation)["workbook_scenario_coverage"]
    assert len(coverage["evidence"]["ran"]) == 2 and "beyond the limit of 2" in coverage["reason"]
    assert len(excel.calls) == 3, "the base run and two scenarios"


def test_without_a_scenario_aware_excel_the_old_contract_stands():
    excel = workbook()
    tests = by_id(mv.run_validation(option_submission(), execute_excel=excel))
    assert "workbook_scenario_coverage" not in tests and not any(t.startswith("workbook_spot") for t in tests)
    assert len(excel.calls) == 1


def test_a_choice_branch_the_adapter_does_not_price_is_not_applicable(monkeypatch):
    real = mv.price_many
    def refuse_puts(requests, timeout=240):
        return [{"error": "puts are not supported"} if r["inputs"].get("option_type") == "put" else out
                for r, out in zip(requests, real(requests, timeout=timeout))]
    monkeypatch.setattr(mv, "price_many", refuse_puts)
    tests = by_id(mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True))
    assert tests["option_type_put"]["status"] == "not_applicable" and tests["put_call_parity"]["status"] == "blocked"


def test_only_two_way_choices_are_flipped():
    added = {}
    names = mv._choice_scenarios({**BSM, "day_count": "Actual365Fixed"}, lambda key, values: added.setdefault(key, values))
    assert names == ["option_type_put"] and added["option_type_put"]["option_type"] == "put"


# ---------------------------------------------------------------------------
# Every mapped output is tested, or said to be untested.
# ---------------------------------------------------------------------------

def test_mapped_greeks_are_checked_at_their_standard_quotation():
    tests = by_id(mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True))
    for measure in ("delta", "gamma"):
        assert tests["workbook_" + measure]["status"] == "passed", measure
    vega = tests["workbook_vega"]
    assert vega["status"] == "passed" and vega["evidence"]["quotation"] == "per volatility point (1%)"


def test_a_mis_scaled_greek_fails_and_says_what_it_should_be():
    def per_ten_points(values, out): return {**out, "vega": out["vega"] * 10}
    vega = by_id(mv.run_validation(option_submission(), execute_excel=workbook(per_ten_points), workbook_scenarios=True))["workbook_vega"]
    assert vega["status"] == "failed" and "per volatility point (1%)" in vega["reason"] and "per 1.00 of volatility" in vega["reason"]


def test_a_mapped_output_the_framework_cannot_define_is_reported_untested():
    outputs = {**CELLS, "charm": {"sheet": "Pricing", "cell": "B40", "scale": 1}}
    def with_charm(values, out): return {**out, "charm": 0.01}
    tests = by_id(mv.run_validation(option_submission(outputs), execute_excel=workbook(with_charm), workbook_scenarios=True))
    assert tests["workbook_charm"]["status"] == "unassessed" and "Pricing!B40" in tests["workbook_charm"]["reason"]


def test_a_greek_is_not_judged_when_the_workbook_was_not_recalculated():
    tests = by_id(mv.run_validation(option_submission()))
    assert tests["workbook_delta"]["status"] == "unassessed" and "not recalculated" in tests["workbook_delta"]["reason"]


def test_a_lattice_measure_is_recorded_not_judged():
    tests = mv.measure_tests("black_scholes_merton", BSM, {"delta": CELLS["delta"]}, {"delta": 0.5}, {"value": 31.43}, exact=False)
    assert tests[0]["status"] == "unassessed" and "recorded, not judged" in tests[0]["reason"]


# ---------------------------------------------------------------------------
# What the report says about it.
# ---------------------------------------------------------------------------

def test_the_validation_method_says_what_ran():
    validation = mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True)
    text = validation_method(validation)
    assert text.startswith(f"This run executed {len(validation['tests'])} tests:")
    assert "invariants" in text and "under 12 of the framework's 12 scenarios" in text
    assert "curve" not in text and "calendar" not in text


def test_inputs_are_labelled_by_what_they_are():
    assert input_unit("spot", 312.45, "ZAR") == "ZAR per unit" and input_unit("strike", 300, "ZAR") == "ZAR per unit"
    assert input_unit("volatility", 0.24) == "decimal annual volatility"
    assert input_unit("risk_free_rate", 0.0785) == input_unit("legs[0].rate", 0.05) == "decimal annual rate"
    assert input_unit("dividend_yield", 0.031) == "decimal annual rate"
    assert input_unit("option_type", "call") == "choice" and input_unit("expiry_date", "2027-04-16") == "date"


def test_a_convention_says_whether_it_came_from_a_formula_or_a_note():
    sub = option_submission()
    sub["specification"]["assumptions"] = [
        {"path": "day_count", "value": "Actual365Fixed", "status": "inferred", "reason": "Note says ACT/365", "sheet": "Inputs", "cell": "D18"},
        {"path": "rate_compounding", "value": "continuous", "status": "inferred", "reason": "EXP(-r T)", "sheet": "Pricing", "cell": "B7"}]
    sub["formulas"] = [{"sheet": "Pricing", "cell": "B7", "formula": "=EXP(-RateNACC*TimeToExpiry)"}]
    sub["workbook_evidence"] = {"cells": [{"sheet": "Inputs", "cell": "D18", "value": "Actual/365 (Fixed)"}]}
    validation = mv.run_validation(sub)
    listed = by_id(validation)["unstated_conventions"]["actual"]
    assert any("read from a label or note Inputs!D18" in line for line in listed)
    assert any("read from a formula Pricing!B7" in line for line in listed)
    documentation = build_documentation(sub, validation)
    kinds = {u["path"]: u.get("source_kind") for u in documentation["unstated_inputs"]}
    assert kinds == {"day_count": "text", "rate_compounding": "formula"}


def test_evidence_already_said_is_not_printed_again():
    from analysis_report import evidence_line
    test = {"actual": 31.43, "reason": "The copy gives 31.430625050243634; the workbook 31.430625050243634.",
            "evidence": {"copy_value": 31.430625050243634, "perturbation": {"label": "Spot up 5%"},
                         "conventions": [{"path": "day_count"}], "materiality_band": "negligible", "engine": "QuantLib 1.43"}}
    assert evidence_line(test) == "materiality band: negligible; engine: QuantLib 1.43"


def test_a_value_held_in_another_unit_is_written_back_in_that_unit_but_never_over_a_formula():
    structured = [{"path": "legs[1].spread_bp", "sheet": "Terms", "range": "C20", "read_only": True},
                  {"path": "legs[0].rate_percent", "sheet": "Terms", "range": "C15", "read_only": True}]
    base = {"legs": [{"rate": 0.0825}, {"spread": 0.0035}]}
    provenance = {"legs[1].spread_bp": {"status": "supplied"}, "legs[0].rate_percent": {"status": "supplied", "basis": "saved"}}
    binding = {"input_cells": {}, "structured_cells": structured}
    call_binding, values = scenario_binding(binding, base, {"legs": [{"rate": 0.0825}, {"spread": 0.0036}]}, provenance)
    assert call_binding["input_cells"] == {"legs[1].spread_bp": {"sheet": "Terms", "cell": "C20", "scale": 1e-4}}
    assert values["legs[1].spread_bp"] == 0.0036 and call_binding["conventions"]["legs"][1]["spread"] == 0.0036
    with pytest.raises(NotWritable):
        # The rate is held in percent too, but in a cell its formulas compute.
        scenario_binding(binding, base, {"legs": [{"rate": 0.09}, {"spread": 0.0035}]}, provenance)


# ---------------------------------------------------------------------------
# What an independent review found, each held.
# ---------------------------------------------------------------------------

def bsm_theta_per_year(p):
    t = year_fraction(p["valuation_date"], p["expiry_date"], p["day_count"])
    s, k, v, r, q = p["spot"], p["strike"], p["volatility"], p["risk_free_rate"], p["dividend_yield"]
    d1 = (math.log(s / k) + (r - q + v * v / 2) * t) / (v * math.sqrt(t)); d2 = d1 - v * math.sqrt(t)
    n = lambda x: (1 + math.erf(x / math.sqrt(2))) / 2
    pdf = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)
    return -s * math.exp(-q * t) * pdf * v / (2 * math.sqrt(t)) - r * k * math.exp(-r * t) * n(d2) + q * s * math.exp(-q * t) * n(d1)


def bsm_gamma(p):
    return greeks(p)["gamma"]


from independent_valuation import year_fraction  # noqa: E402


@pytest.mark.parametrize("day_count,scale", [("Actual365Fixed", 1.0), ("Actual360", 1.0), ("Actual360", 1 / 360), ("Actual365Fixed", 1 / 365)])
def test_theta_is_measured_in_the_models_own_day_count(day_count, scale):
    p = {**BSM, "day_count": day_count}
    tests = mv.measure_tests("black_scholes_merton", p, {"theta": {"sheet": "P", "cell": "B36"}},
                             {"theta": bsm_theta_per_year(p) * scale}, {"value": option_value("black_scholes_merton", p)["value"]}, True)
    assert tests[0]["status"] == "passed", tests[0]["reason"]


@pytest.mark.parametrize("days", [10, 20, 30])
def test_an_exact_theta_or_gamma_close_to_expiry_is_not_failed_by_the_step(days):
    p = {**BSM, "expiry_date": (date(2026, 10, 12) + __import__("datetime").timedelta(days=days)).isoformat()}
    base = {"value": option_value("black_scholes_merton", p)["value"]}
    tests = mv.measure_tests("black_scholes_merton", p, {"theta": {"sheet": "P", "cell": "B36"}, "gamma": {"sheet": "P", "cell": "B34"}},
                             {"theta": bsm_theta_per_year(p) / 365, "gamma": bsm_gamma(p)}, base, True)
    assert [t["status"] for t in tests] == ["passed", "passed"], [t["reason"] for t in tests]


def test_theta_is_not_formed_where_the_model_holds_a_discount_factor_fixed():
    p = {"valuation_date": "2026-10-12", "expiry_date": "2027-04-16", "delivery_date": "2027-04-16", "day_count": "Actual365Fixed",
         "currency": "ZAR", "forward": 105.0, "strike": 100.0, "volatility": 0.2, "discount_factor": 0.965, "option_type": "call"}
    tests = mv.measure_tests("black_forward", p, {"theta": {"sheet": "P", "cell": "B9"}}, {"theta": -5.0}, {"value": 9.0}, True)
    assert tests[0]["status"] == "unassessed" and "discount_factor" in tests[0]["reason"]


@pytest.mark.parametrize("asof", ["2026-02-27", "2026-03-30", "2026-03-31"])
def test_theta_is_not_formed_where_the_day_count_is_uneven_either_side_of_today(asof):
    """A day count that counts months rather than days is a step function of
    the calendar, so a day either side of the valuation date is not always the
    same fraction of a year on both sides. Under Thirty360BondBasis 2026-03-30
    has no width at all on its forward side, 2026-03-31 none on its back side,
    and 2026-02-27 spans twice as much two days forward as two days back. A
    difference over an uneven grid carries a first-order error whatever it is
    divided by, so theta is reported as not validated rather than averaged.
    """
    p = {**BSM, "day_count": "Thirty360BondBasis", "valuation_date": asof, "expiry_date": "2027-04-16"}
    tests = mv.measure_tests("black_scholes_merton", p, {"theta": {"sheet": "P", "cell": "B36"}},
                             {"theta": -0.1}, {"value": option_value("black_scholes_merton", p)["value"]}, True)
    assert tests[0]["status"] == "unassessed", tests[0]
    assert "does not span the same fraction of a year either side" in tests[0]["reason"]
    assert "Thirty360BondBasis" in tests[0]["reason"]


def test_theta_is_extrapolated_over_the_steps_actually_taken():
    """The two estimates are combined by their own half-widths, not by assuming
    the second step is twice the first. On an even day count it doubles and the
    weights are the familiar (4*one - two)/3; the generalised form has to agree
    with the closed form either way, which is what this holds.
    """
    p = {**BSM, "day_count": "Thirty360BondBasis", "valuation_date": "2026-06-15", "expiry_date": "2027-04-16"}
    tests = mv.measure_tests("black_scholes_merton", p, {"theta": {"sheet": "P", "cell": "B36"}},
                             {"theta": bsm_theta_per_year(p)}, {"value": option_value("black_scholes_merton", p)["value"]}, True)
    assert tests[0]["status"] == "passed", tests[0]["reason"]
    # The reported step is the half-width, as it is for every other measure.
    assert tests[0]["evidence"]["bump"] == pytest.approx(1 / 360, rel=1e-12)


def test_a_theta_two_days_from_expiry_is_not_judged():
    p = {**BSM, "expiry_date": "2026-10-14"}
    tests = mv.measure_tests("black_scholes_merton", p, {"theta": {"sheet": "P", "cell": "B36"}}, {"theta": -0.1}, {"value": 12.0}, True)
    assert tests[0]["status"] == "unassessed" and "two days of expiry" in tests[0]["reason"]


def test_a_case_tables_main_sheet_greeks_are_not_judged_against_another_row():
    tests = mv.measure_tests("black_scholes_merton", BSM, {"delta": CELLS["delta"]}, {"delta": 0.66}, {"value": 31.4}, True,
                             elsewhere="the catalogue runs on the case table's representative row")
    assert tests[0]["status"] == "unassessed" and "representative row" in tests[0]["reason"]


def test_a_delivery_on_expiry_moves_with_it():
    gk = {"valuation_date": "2026-10-12", "expiry_date": "2027-04-16", "delivery_date": "2027-04-16", "day_count": "Actual365Fixed",
          "currency": "ZAR", "spot": 18.25, "strike": 17.5, "volatility": 0.14, "domestic_rate": 0.075, "foreign_rate": 0.045,
          "option_type": "call"}
    made = {}
    mv._option_scenarios(gk, lambda key, values: made.setdefault(key, values))
    assert made["at_expiry"]["expiry_date"] == made["at_expiry"]["delivery_date"] == "2026-10-12"
    later = {**gk, "delivery_date": "2027-04-20"}
    made = {}
    mv._option_scenarios(later, lambda key, values: made.setdefault(key, values))
    assert made["at_expiry"]["delivery_date"] == "2027-04-20"


def test_a_scenario_after_which_the_workbook_recomputes_an_input_is_not_compared():
    saved = {"discount_factor": {"sheet": "Pricing", "cell": "B9", "basis": "saved", "value": 0.965}}
    scenarios = {"base": BSM, "spot_up": {**BSM, "spot": 320.0}, "at_expiry": {**BSM, "expiry_date": BSM["valuation_date"]}}
    outputs = {"spot_up": {"value": 35.0}, "at_expiry": {"value": 12.45}}
    def excel(values):
        moved = values["expiry_date"] == values["valuation_date"]
        return {"value": outputs["at_expiry" if moved else "spot_up"]["value"],
                "ranges": {"discount_factor": [[1.0 if moved else 0.965]]}}
    tests = {t["id"]: t for t in mv.workbook_scenario_tests(excel, scenarios, outputs, saved=saved)}
    assert tests["workbook_spot_up"]["status"] == "passed" and "workbook_at_expiry" not in tests
    assert "the workbook recomputes discount_factor from the changed inputs" in tests["workbook_scenario_coverage"]["reason"]


def test_no_excel_run_is_started_that_the_job_has_no_time_for():
    scenarios = {"base": BSM, "spot_up": {**BSM, "spot": 320.0}}
    tests = {t["id"]: t for t in mv.workbook_scenario_tests(lambda v: {"value": 1.0}, scenarios, {"spot_up": {"value": 1.0}},
                                                            time_left=lambda: 20.0)}
    assert "workbook_spot_up" not in tests and "time this job allows for Excel was used up" in tests["workbook_scenario_coverage"]["reason"]


def test_a_workbook_answer_without_a_value_is_a_finding_not_a_crash():
    scenarios = {"base": BSM, "spot_up": {**BSM, "spot": 320.0}}
    tests = {t["id"]: t for t in mv.workbook_scenario_tests(lambda v: {"delta": 0.5}, scenarios, {"spot_up": {"value": 1.0}})}
    assert tests["workbook_spot_up"]["status"] == "failed" and "no numeric value" in tests["workbook_spot_up"]["reason"]


@pytest.mark.parametrize("held,value,written", [("Payer", False, "Receiver"), ("RECEIVE", True, "PAY"), ("pay", False, "receive")])
def test_a_flag_held_as_a_word_is_written_as_the_workbooks_word(held, value, written):
    assert we.boolean_spelling("legs[0].payer", value, held) == written
    binding = {"structured_cells": [{"path": "legs[0].payer", "sheet": "Terms", "range": "C5"}]}
    assert we.structured_writes(binding, {"legs": [{"payer": value}]}, lambda mapping: [[held]]) == {("Terms", 5, 3): written}


def test_a_flag_word_the_framework_does_not_know_is_not_overwritten():
    assert we.boolean_spelling("include_settlement_date_flows", False, "Yes") == "No"
    with pytest.raises(NotWritable):
        we.boolean_spelling("legs[0].payer", False, "Long")


def test_a_binding_the_checks_refuse_is_not_run_rather_than_failed(tmp_path):
    book = Workbook(); sheet = book.active; sheet.title = "P"; sheet["A1"] = 1.0; sheet["B1"] = "=A1*2"
    book.save(tmp_path / "w.xlsx")
    sha = we.inspect_workbook(tmp_path / "w.xlsx")["workbook_sha256"]
    binding = {"adapter": "black_scholes_merton", "workbook_sha256": sha, "input_cells": {"spot": {"sheet": "P", "cell": "B1"}},
               "structured_cells": [], "output_cells": {"value": {"sheet": "P", "cell": "B1"}}, "conventions": {}}
    with pytest.raises(NotWritable, match="cannot overwrite a formula"):
        we.execute_workbook(tmp_path / "w.xlsx", binding, {"spot": 2.0})


def test_a_choice_flip_that_repeats_a_scenario_is_not_added_twice():
    tree = {"option_type": "call", "exercise_style": "american", "premium_style": "futures_style"}
    twin = {**tree, "exercise_style": "european"}
    names = mv._choice_scenarios(tree, lambda key, values: None, {mv.digest(twin)})
    assert "exercise_style_european" not in names and "option_type_put" in names


# ---------------------------------------------------------------------------
# The live market: the trade valued again on a live snapshot (live_market.py),
# in the workbook too - but only once it has reproduced the framework.
# ---------------------------------------------------------------------------

import assessment
from independent_valuation import option_value as _option_value

LIVE_INPUTS = {**BSM, "valuation_date": "2026-10-22", "spot": 318.2, "risk_free_rate": 0.0721}


def live_plan(state="ready", reason=None, inputs=LIVE_INPUTS):
    return {"state": state, "reason": reason, "inputs": dict(inputs) if state == "ready" else None,
            "record": {"version": "live-market.v1", "state": state, "reason": reason, "market_date": "2026-10-22",
                       "series": {"spot": "NPN.JO", "rate": "zar_jibar_3m", "volatility": "as_booked"},
                       "snapshot": {"sha256": "a" * 64, "taken_at": "2026-10-22T13:57:00+00:00"},
                       "inputs": [], "kept_as_booked": [], "refused": []}}


def test_todays_market_is_recalculated_in_the_workbook_once_it_reproduces():
    excel = workbook()
    validation = mv.run_validation(option_submission(), execute_excel=excel, workbook_scenarios=True, live_market=live_plan())
    tests = by_id(validation)
    live = tests["workbook_live_market"]
    assert live["status"] == "passed" and live["category"] == "live_market"
    assert tests["live_market_repricing"]["status"] == "passed"
    # The base first, writing nothing; then the live market, before any other scenario.
    assert excel.calls[0] == BSM and excel.calls[1] == LIVE_INPUTS
    record = validation["live_market"]
    assert record["framework"]["value"] == pytest.approx(_option_value("black_scholes_merton", LIVE_INPUTS)["value"])
    assert record["workbook"]["status"] == "passed" and record["snapshot"]["sha256"] == "a" * 64
    assert "live_market" in validation["scenarios"] and record["booked_value"] == pytest.approx(validation["outputs"]["base"]["value"])
    # The generic scenario loop does not run it again, so its coverage is what it was.
    plain = by_id(mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True))
    assert tests["workbook_scenario_coverage"]["reason"] == plain["workbook_scenario_coverage"]["reason"]


def test_a_workbook_with_a_hard_coded_term_passes_on_its_own_inputs_and_fails_on_todays():
    stuck = lambda values, out: {**out, "value": greeks({**values, "valuation_date": BSM["valuation_date"]})["value"]}
    tests = by_id(mv.run_validation(option_submission(), execute_excel=workbook(fault=stuck), workbook_scenarios=True,
                                    live_market=live_plan()))
    assert tests["workbook_recalculation"]["status"] == "passed"
    assert tests["workbook_live_market"]["status"] == "failed" and "beyond the policy" in tests["workbook_live_market"]["reason"]


def test_a_workbook_that_does_not_reproduce_is_not_recalculated_on_todays_market():
    excel = workbook(fault=lambda values, out: {**out, "value": out["value"] + 1.0})
    tests = by_id(mv.run_validation(option_submission(), execute_excel=excel, workbook_scenarios=True, live_market=live_plan()))
    assert tests["workbook_recalculation"]["status"] == "failed"
    live = tests["workbook_live_market"]
    assert live["status"] == "not_applicable" and "did not first reproduce" in live["reason"]
    assert LIVE_INPUTS not in excel.calls


def test_a_valuation_date_the_workbook_computes_is_not_overwritten():
    tests = by_id(mv.run_validation(option_submission(), execute_excel=workbook(refuse=("valuation_date",)), workbook_scenarios=True,
                                    live_market=live_plan()))
    live = tests["workbook_live_market"]
    assert live["status"] == "not_applicable" and "cannot be written into the workbook faithfully" in live["reason"]


def test_a_feed_that_could_not_say_todays_market_blocks_only_that_test():
    sub = option_submission()
    why = ("Live market: no spot for NPN.JO within 5 business days of 2026-10-22: "
           "values are for another date: yahoo 2026-10-08 (valuation date 2026-10-22)")
    validation = mv.run_validation(sub, execute_excel=workbook(), workbook_scenarios=True, live_market=live_plan("blocked", why))
    tests = by_id(validation)
    assert tests["live_market_inputs"]["status"] == "blocked" and tests["live_market_inputs"]["reason"] == why
    assert "live_market" not in validation["scenarios"] and "workbook_live_market" not in tests
    assert validation["live_market"]["state"] == "blocked"
    # Not the environment: the report is not withheld for it, and the gap says why in one line.
    assert assessment.withhold_reasons(sub, validation) == []
    gaps = [g for g in assessment.register(sub, validation, {}) if g["area"] == "Live market"]
    assert len(gaps) == 1 and gaps[0]["gap"].startswith("Not tested on the live market: no spot for NPN.JO")
    assert not any("live_market" in g["gap"] for g in assessment.register(sub, validation, {}) if g["area"] == "Tests not run")


def test_out_of_excel_time_blocks_todays_market_without_blaming_the_environment():
    tests = by_id(mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True,
                                    live_market=live_plan(), time_left=lambda: 10.0))
    live = tests["workbook_live_market"]
    assert live["status"] == "blocked" and "time this job allows for Excel" in live["reason"]
    assert not assessment.environment_fault(live)


def test_a_run_that_could_not_value_the_trade_says_so_for_todays_market_too():
    validation = mv.run_validation(option_submission(spot=None), execute_excel=workbook(), live_market=live_plan())
    tests = by_id(validation)
    assert tests["live_market_inputs"]["status"] == "not_applicable" and "no valuation ran" in tests["live_market_inputs"]["reason"]
    assert validation["live_market"]["series"]["spot"] == "NPN.JO"


def test_without_named_series_nothing_of_todays_market_is_added():
    plain = mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True)
    none = mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True, live_market=None)
    assert [t["id"] for t in plain["tests"]] == [t["id"] for t in none["tests"]]
    assert "live_market" not in none and "live_market" not in none["scenarios"]
