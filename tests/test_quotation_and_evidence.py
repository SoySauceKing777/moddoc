"""How an output is quoted, what the workbook's own recalculation is evidence
of, and a report that says what was done with the workbook.

A label scan once read the column heading "Model" beside a heading "Unit" as
the output's unit. The quotations then differed, the workbook was never
recalculated, and its Greeks, its formula-driven inputs and every scenario
went unassessed with it. The rules held here are general: a quotation is read
for what it names; the workbook is recalculated whatever its quotation, and
only value-against-value comparisons wait for the quotations to agree; a
convention no cell states is confirmed where the workbook's own value rules
out every alternative; and the report says what was run on the workbook,
what was not, and why.
"""
from __future__ import annotations

import json
import math
import threading
from datetime import date

import pytest
from openpyxl import Workbook

import documentation_review as dr
import model_documentation as md
import model_validation as mv
import workbook_execution as we
from analysis_report import display, render, workbook_counterpart
from conftest import make_swap_submission
from math_render import prose
from model_documentation import (build_documentation, conclusion, downstream_outputs, quotation_words, validation_method,
                                 workbook_evidence)
from test_workbook_scenarios import BSM, CELLS, greeks, option_submission, workbook
from workbench_store import Store
from workbook_conventions import measure_spelling, output_measure


def by_id(validation):
    return {t["id"]: t for t in validation["tests"]}


# ---------------------------------------------------------------------------
# A quotation is read for what it names.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("field,text,currency,expected", [
    # Headings and notes name no quotation.
    ("unit", "Model", None, None), ("unit", "Value", None, None), ("unit", "Formula", "ZAR", None),
    ("unit", "Notes", None, None), ("unit", "Top", "ZAR", None), ("unit", "", None, None), ("unit", None, None, None),
    ("unit", 5, None, None), ("quotation_basis", "Model", None, None), ("sign_convention", "Notes", None, None),
    ("quotation_basis", "x" * 61, None, None),
    # Units.
    ("unit", "ZAR", "ZAR", "currency"), ("unit", "ZAR", None, "currency"), ("unit", "EUR", "ZAR", "EUR"),
    ("unit", "ZAR'000", "ZAR", "currency_thousands"), ("unit", "USD m", "ZAR", "USD_millions"),
    ("unit", "Ccy", None, "currency"), ("unit", "currency", None, "currency"), ("unit", "%", None, "percent"),
    ("unit", "bps", None, "basis_points"), ("unit", "Index points", None, "points"),
    ("unit", "ZAR per index point", "ZAR", "currency"), ("unit", "TOP", "ZAR", "TOP"),
    # Bases.
    ("quotation_basis", "Per unit", None, "per_unit"), ("quotation_basis", "per_unit", None, "per_unit"),
    ("quotation_basis", "NPV", None, "npv"), ("quotation_basis", "Mark-to-market", None, "npv"),
    ("quotation_basis", "Per contract", None, "per_contract"), ("quotation_basis", "Position", None, "position"),
    ("quotation_basis", "% of notional", None, "percent_of_notional"),
    # Signs.
    ("sign_convention", "Long", None, "long"), ("sign_convention", "Sold", None, "short"),
    ("sign_convention", "Receive - Pay", None, "receive_minus_pay"), ("sign_convention", "pay minus receive", None, "pay_minus_receive"),
])
def test_a_quotation_is_read_for_what_it_names(field, text, currency, expected):
    assert measure_spelling(field, text, currency) == expected


@pytest.mark.parametrize("parameter,value,label,plausible", [
    # Beside a bare "Unit" heading, only what names a quotation.
    ("unit", "Model", "unit", False), ("unit", "Value", "unit", False), ("unit", "Formula", "units", False),
    ("unit", "ZAR", "unit", True), ("unit", "Rm", "unit", True),
    # Under an explicit label, the workbook's own statement, read or not.
    ("unit", "R millions", "output unit", True), ("unit", "Units of account", "output unit", True),
    ("unit", "Model", "output unit", False), ("sign_convention", "Notional", "sign convention", False),
    ("quotation_basis", "Per 1 unit", "quotation basis", True), ("sign_convention", "Short put", "sign convention", True),
    ("sign_convention", "Pay fixed / Receive floating", "sign convention", True),
    # Never a number, never a paragraph.
    ("unit", 1000, "output unit", False), ("unit", "x" * 60, "output unit", False), ("unit", " ", "output unit", False),
])
def test_a_label_scan_takes_a_quotation_as_the_label_warrants(parameter, value, label, plausible):
    assert we.plausible_input(parameter, value, label) is plausible


def _header_workbook(path, beside_unit):
    wb = Workbook()
    ws = wb.active
    ws.title = "Option"
    ws.append(["Index option"])
    ws.append([])
    ws.append([])
    ws.append(["Trade and market data", "Value", "Unit", beside_unit, "Value", "Formula"])
    ws.append(["Strike", 100, "points", "Value per point", "=B5*2", "doubled"])
    ws.append(["Currency", "ZAR", None, None, None, None])
    wb.save(path)
    return path


@pytest.mark.parametrize("heading", ["Model", "Value", "Notes", "Formula", "Result"])
def test_the_heading_beside_a_unit_heading_is_not_the_outputs_unit(tmp_path, heading):
    inspection = we.inspect_workbook(_header_workbook(tmp_path / "w.xlsx", heading))
    assert "unit" not in inspection["suggested_inputs"]
    assert inspection["suggested_inputs"]["currency"]["value"] == "ZAR"


@pytest.mark.parametrize("unit", ["ZAR'000", "R millions", "Thousands of rand"])
def test_a_stated_output_unit_is_still_read(tmp_path, unit):
    wb = Workbook()
    ws = wb.active
    ws.append(["Output unit", unit])
    ws.append(["Sign convention", "Short put"])
    ws.append(["Value", "=1+1"])
    wb.save(tmp_path / "w.xlsx")
    suggested = we.inspect_workbook(tmp_path / "w.xlsx")["suggested_inputs"]
    assert suggested["unit"]["value"] == unit and suggested["sign_convention"]["value"] == "Short put"


def test_a_stated_quotation_the_framework_cannot_read_is_kept_as_written():
    measure, notes = output_measure("black_scholes_merton", {"unit": "Units  of account"}, "ZAR",
                                    {"unit": {"sheet": "Option", "cell": "G17"}})
    assert measure["unit"] == "Units of account", "kept as the workbook wrote it, so the value comparison waits"
    assert not any(n["path"] == "output.unit" for n in notes), "it is stated, not assumed"


@pytest.mark.parametrize("stated,field,kept", [
    ({"unit": "EUR"}, "unit", "EUR"), ({"unit": "ZAR'000"}, "unit", "currency_thousands"),
    ({"quotation_basis": "Per contract"}, "quotation_basis", "per_contract"),
    ({"sign_convention": "Short"}, "sign_convention", "short"),
])
def test_a_recognised_quotation_the_model_does_not_share_is_kept(stated, field, kept):
    measure, notes = output_measure("black_scholes_merton", stated, "ZAR")
    assert measure[field] == kept and not any(n["path"] == f"output.{field}" for n in notes)


def test_a_spelling_of_the_models_own_quotation_needs_no_note():
    measure, notes = output_measure("black_scholes_merton", {"unit": "ZAR", "quotation_basis": "Per option", "sign_convention": "Bought"}, "ZAR")
    assert (measure["unit"], measure["quotation_basis"], measure["sign_convention"]) == ("currency", "per_unit", "long")
    assert not [n for n in notes if n["path"] in ("output.unit", "output.quotation_basis", "output.sign_convention")]


def test_a_swap_position_is_still_its_sign():
    measure, notes = output_measure("fixed_float_irs", {"sign_convention": "Pay fixed / Receive floating"}, "ZAR")
    assert measure["sign_convention"] == "receive_minus_pay" and notes[0]["status"] == "derived"


@pytest.mark.parametrize("family,stated,field,canonical", [
    ("fixed_float_irs", {"quotation_basis": "Total"}, "quotation_basis", "npv"),
    ("fixed_float_irs", {"quotation_basis": "Position"}, "quotation_basis", "npv"),
    ("black_scholes_merton", {"unit": "Index points"}, "unit", "currency"),
    ("black_scholes_merton", {"quotation_basis": "Total"}, "quotation_basis", "position"),
])
def test_a_quotation_is_read_in_the_familys_own_terms(family, stated, field, canonical):
    """One swap's value "for the position" is its NPV; an index option's per-unit
    price is in index points. Neither is so for the other family."""
    assert output_measure(family, stated, "ZAR")[0][field] == canonical


def test_the_specification_keeps_a_stated_quotation_and_no_heading():
    from workbook_specification import make_specification
    inspection = {"suggested_inputs": {"unit": {"sheet": "Option", "cell": "G17", "value": "R m"},
                                       "currency": {"sheet": "Option", "cell": "B7", "value": "ZAR"}},
                  "workbook_evidence": {"cells": []}, "formulas": [], "workbook_sha256": "0" * 64, "suggested_outputs": {}}
    spec = make_specification(inspection, "black_scholes_merton")
    assert spec["output_measure"]["unit"] == "currency_millions"


# ---------------------------------------------------------------------------
# The workbook is recalculated whatever its quotation.
# ---------------------------------------------------------------------------

RATE_CELL = {"sheet": "Option", "cell": "E7", "basis": "saved", "status": "derived", "value": BSM["risk_free_rate"],
             "formula": "=LN(1+B17/100)"}


def per_contract_submission(**measure):
    sub = option_submission()
    sub["specification"]["output_measure"].update(measure or {"quotation_basis": "per_contract"})
    sub["specification"]["provenance"]["risk_free_rate"] = RATE_CELL
    return sub


def quoted_workbook(multiplier=10.0, greeks_scaled=False, ranges=True):
    calls = []
    def execute(values):
        calls.append(values)
        out = greeks(values)
        out["value"] *= multiplier
        if greeks_scaled:
            for k in ("delta", "gamma", "vega"): out[k] *= multiplier
        if ranges: out["ranges"] = {"risk_free_rate": [[BSM["risk_free_rate"]]]}
        return out
    execute.calls = calls
    return execute


def test_a_workbook_quoted_otherwise_is_still_recalculated_and_its_evidence_used():
    execute = quoted_workbook()
    v = mv.run_validation(per_contract_submission(), execute_excel=execute, workbook_scenarios=True)
    tests = by_id(v)
    recalculation = tests["workbook_recalculation"]
    base = v["outputs"]["base"]["value"]
    assert recalculation["status"] == "blocked"
    assert "recalculates in Excel to" in recalculation["reason"]
    assert "quotation_basis: the workbook's output is per_contract, the framework's is per_unit" in recalculation["reason"]
    assert recalculation["evidence"]["workbook_value"] == pytest.approx(10 * base)
    assert v["outputs"]["workbook"]["compared"] is False
    # Evidence that needs no common quotation is used.
    assert tests["derived_inputs"]["status"] == "passed"
    assert {tests[f"workbook_{m}"]["status"] for m in ("delta", "gamma", "vega")} == {"passed"}
    # Value against value waits: no scenario is run in the workbook, and the coverage test says why.
    coverage = tests["workbook_scenario_coverage"]
    assert coverage["status"] == "unassessed" and "quoted differently" in coverage["reason"]
    assert not [k for k in tests if k.startswith("workbook_") and k[9:] in v["scenarios"]]
    assert len(execute.calls) == 1


def test_greeks_quoted_otherwise_are_not_judged_when_the_output_is_quoted_otherwise():
    v = mv.run_validation(per_contract_submission(), execute_excel=quoted_workbook(greeks_scaled=True), workbook_scenarios=True)
    delta = by_id(v)["workbook_delta"]
    assert delta["status"] == "unassessed" and "Not judged" in delta["reason"] and "quoted differently" in delta["reason"]


def test_greeks_that_disagree_fail_when_the_quotations_agree():
    def fault(values, out): return {**out, "vega": out["vega"] * 3}
    v = mv.run_validation(option_submission(), execute_excel=workbook(fault), workbook_scenarios=True)
    assert by_id(v)["workbook_vega"]["status"] == "failed"


def test_a_greek_the_workbook_cannot_calculate_fails_with_its_error():
    def fault(values, out):
        out = dict(out)
        out.pop("vega")
        out["errors"] = {"vega": "Excel formula error: #DIV/0!"}
        return out
    v = mv.run_validation(option_submission(), execute_excel=workbook(fault), workbook_scenarios=True)
    vega = by_id(v)["workbook_vega"]
    assert vega["status"] == "failed" and "does not calculate: Excel formula error: #DIV/0!" in vega["reason"]
    assert "Pricing!B35" in vega["reason"]


def test_a_recalculation_that_fails_is_a_failure_whatever_the_quotation():
    def broken(values): raise ValueError("Excel formula error in value: #NAME?")
    v = mv.run_validation(per_contract_submission(), execute_excel=broken, workbook_scenarios=True)
    tests = by_id(v)
    assert tests["workbook_recalculation"]["status"] == "failed" and "#NAME?" in tests["workbook_recalculation"]["reason"]
    assert tests["derived_inputs"]["status"] == "unassessed"


def test_a_formula_computed_input_is_named_as_such_when_a_scenario_would_overwrite_it():
    binding = {"input_cells": {"risk_free_rate": {"sheet": "Option", "cell": "E7"}}, "structured_cells": []}
    with pytest.raises(we.NotWritable, match=r"risk_free_rate is computed by the workbook's own formula in Option!E7"):
        we.scenario_binding(binding, BSM, {**BSM, "risk_free_rate": 0.08}, {"risk_free_rate": RATE_CELL})


# ---------------------------------------------------------------------------
# A convention no cell states is confirmed by the workbook's own value.
# ---------------------------------------------------------------------------

def conventions_submission(**inputs):
    sub = option_submission(**inputs)
    sub["specification"]["inputs"]["rate_compounding"] = "continuous"
    sub["specification"]["assumptions"] = [
        {"path": "day_count", "value": "Actual365Fixed", "status": "inferred", "sheet": "Option", "cell": "E6",
         "reason": "YEARFRAC basis 3"},
        {"path": "rate_compounding", "value": "continuous", "status": "inferred", "sheet": "Option", "cell": "E7",
         "reason": "LN(1+r)"},
        {"path": "output.unit", "value": "currency", "status": "assumed", "reason": "The workbook does not state it"}]
    return sub


def test_conventions_the_workbooks_value_rules_out_every_alternative_for_are_confirmed():
    v = mv.run_validation(conventions_submission(), execute_excel=workbook(), workbook_scenarios=True)
    unstated = by_id(v)["unstated_conventions"]
    confirmation = unstated["evidence"]["confirmation"]
    assert unstated["status"] == "passed", unstated["reason"]
    assert confirmation["by"] == "workbook_recalculation" and not confirmation["open"]
    assert set(confirmation["confirmed"]) == {"day_count", "rate_compounding", "output.unit"}
    assert "Actual360 and Thirty360BondBasis would each have moved" in confirmation["why"]["day_count"]
    assert "compounded annually" in confirmation["why"]["rate_compounding"]
    assert "Each is confirmed by the workbook's own recalculation" in unstated["reason"]


def test_a_workbook_that_disagrees_confirms_nothing():
    def fault(values, out): return {**out, "value": out["value"] + 1}
    v = mv.run_validation(conventions_submission(), execute_excel=workbook(fault), workbook_scenarios=True)
    unstated = by_id(v)["unstated_conventions"]
    assert unstated["status"] == "unassessed" and "confirmation" not in unstated["evidence"]


def rebuilt(sub, copy_value=None):
    value = greeks(sub["specification"]["inputs"])["value"] if copy_value is None else copy_value
    sub.update(inspected_at="t", reading_check={"state": "confirmed", "inspected_at": "t", "copy_value": value,
                                                "workbook_value": value, "difference": 0.0})
    return sub


def test_the_rebuild_confirms_what_moves_the_price_but_not_the_quotation():
    sub = rebuilt(conventions_submission())
    v = mv.run_validation(sub)        # no Excel in this run
    unstated = by_id(v)["unstated_conventions"]
    confirmation = unstated["evidence"]["confirmation"]
    assert by_id(v)["reading_rebuild"]["status"] == "passed"
    assert confirmation["by"] == "reading_rebuild" and set(confirmation["confirmed"]) == {"day_count", "rate_compounding"}
    assert "output.unit" in confirmation["open"] and "not compared with the framework's on the same quotation" in confirmation["open"]["output.unit"]
    assert unstated["status"] == "unassessed" and "confirm the other 1" in unstated["reason"]


def test_the_rebuild_never_stands_in_for_a_recalculation_that_disagreed():
    def fault(values, out): return {**out, "value": out["value"] + 1}
    v = mv.run_validation(rebuilt(conventions_submission()), execute_excel=workbook(fault), workbook_scenarios=True)
    assert by_id(v)["workbook_recalculation"]["status"] == "failed"
    assert "confirmation" not in by_id(v)["unstated_conventions"]["evidence"]
    text = conclusion("T", "S", "established", v, [])
    assert "outside the numerical policy" in text and "a copy built by the framework" not in text


def test_the_rebuild_of_another_figure_confirms_nothing():
    v = mv.run_validation(rebuilt(conventions_submission(), copy_value=1.0))
    assert by_id(v)["reading_rebuild"]["status"] == "passed"
    assert "confirmation" not in by_id(v)["unstated_conventions"]["evidence"]


def test_an_alternative_that_does_not_price_is_not_ruled_out(monkeypatch):
    real = mv.price_many
    def some_fail(requests, timeout=240):
        out = real(requests, timeout=timeout)
        return [{"error": "no such day count here"} if r["inputs"].get("day_count") == "Thirty360BondBasis" else o
                for r, o in zip(requests, out)]
    monkeypatch.setattr(mv, "price_many", some_fail)
    v = mv.run_validation(conventions_submission(), execute_excel=workbook(), workbook_scenarios=True)
    unstated = by_id(v)["unstated_conventions"]
    assert unstated["status"] == "unassessed"
    assert "Thirty360BondBasis could not be priced here, so the agreement does not rule it out" in unstated["evidence"]["confirmation"]["open"]["day_count"]


def test_a_stated_quotation_the_comparison_did_not_use_is_not_confirmed():
    sub = conventions_submission()
    sub["specification"]["assumptions"].append({"path": "unit", "value": "Model", "status": "inferred", "sheet": "Option",
                                                "cell": "D4", "reason": "read beside a heading"})
    v = mv.run_validation(sub, execute_excel=workbook(), workbook_scenarios=True)
    open_ = by_id(v)["unstated_conventions"]["evidence"]["confirmation"]["open"]
    assert "the framework does not read 'Model' as the quotation the comparison used" in open_["unit"]


def test_a_worthless_option_confirms_no_convention():
    v = mv.run_validation(conventions_submission(strike=5000.0), execute_excel=workbook(), workbook_scenarios=True)
    assert v["outputs"]["base"]["value"] < 1e-9
    confirmation = by_id(v)["unstated_conventions"]["evidence"]["confirmation"]
    assert confirmation["confirmed"] == []
    assert "would give the same value here" in confirmation["open"]["day_count"]
    assert "the value is zero here" in confirmation["open"]["output.unit"]


def test_a_convention_with_no_effect_here_stays_for_the_reviewer():
    sub = make_swap_submission()
    sub["specification"]["inputs"]["include_settlement_date_flows"] = False
    sub["specification"]["assumptions"] = [
        {"path": "include_settlement_date_flows", "value": False, "status": "assumed", "reason": "No such flow"}]
    def execute(p): return {"value": mv.price_many([{"adapter": "fixed_float_irs", "inputs": p}])[0]["value"]}
    v = mv.run_validation(sub, execute_excel=execute)
    unstated = by_id(v)["unstated_conventions"]
    assert by_id(v)["workbook_recalculation"]["status"] == "passed"
    assert unstated["status"] == "unassessed" and "true would give the same value here" in unstated["reason"]


def test_the_alternatives_a_convention_is_tried_at():
    p = {**BSM, "rate_compounding": "continuous", "spread": 0.0, "gearing": 1.0, "include_settlement_date_flows": False}
    rate = mv.convention_alternatives("black_scholes_merton", p, "rate_compounding")
    assert [label for label, _ in rate] == ["risk_free_rate compounded annually", "risk_free_rate compounded semi-annually"]
    assert rate[0][1]["risk_free_rate"] == pytest.approx(math.log(1.0785), rel=1e-12) and rate[0][1]["dividend_yield"] == BSM["dividend_yield"]
    assert [label for label, _ in mv.convention_alternatives("black_scholes_merton", p, "day_count")] == ["Actual360", "Thirty360BondBasis"]
    assert mv.convention_alternatives("black_scholes_merton", p, "include_settlement_date_flows")[0][0] == "true"
    assert mv.convention_alternatives("black_scholes_merton", p, "spread")[0][1]["spread"] == 0.001
    assert mv.convention_alternatives("black_scholes_merton", p, "legs[0].calendar") == []
    assert mv.convention_alternatives("black_scholes_merton", {**p, "rate_compounding": "annual"}, "rate_compounding") == []


# ---------------------------------------------------------------------------
# The report says what the run did with the workbook.
# ---------------------------------------------------------------------------

def test_quotation_words():
    assert quotation_words({"quotation_basis": "per_unit", "sign_convention": "long"}) == "per unit of the underlying, held long"
    assert quotation_words({"quotation_basis": "npv", "sign_convention": "receive_minus_pay"}) == "net present value, received less paid"
    assert quotation_words({}) == ""


def test_the_conclusion_says_when_the_workbook_was_recalculated_but_quoted_otherwise():
    v = mv.run_validation(per_contract_submission(), execute_excel=quoted_workbook(), workbook_scenarios=True)
    text = conclusion("T", "S", "established", v, [])
    assert "but its output is quoted differently (quotation_basis: the workbook's output is per_contract" in text
    assert "so the two were not compared" in text and "difference" not in text


def test_the_conclusion_uses_the_rebuild_when_this_run_did_not_recalculate():
    sub = rebuilt(option_submission())
    held = sub["reading_check"]["workbook_value"]
    text = conclusion("T", "S", "established", mv.run_validation(sub), [])
    assert "this run did not recalculate the workbook" in text and f"recalculated in Excel to {md.figure(held)}" in text
    assert "which a copy built by the framework from the reading reproduced" in text


def test_the_conclusion_names_each_failure_once_with_what_it_was():
    def fault(values, out):
        if values["volatility"] == 0 or values["expiry_date"] == values["valuation_date"]:
            raise ValueError("The workbook's value in Pricing!B25 is #DIV/0!")
        return out
    v = mv.run_validation(option_submission(), execute_excel=workbook(fault), workbook_scenarios=True)
    text = conclusion("T", "S", "established", v, [])
    assert "Failed: workbook_at_expiry and workbook_zero_volatility (the workbook's value in Pricing!B25 is #DIV/0!)" in text
    assert "The workbook itself was recalculated under 12 of the framework's 12 scenarios." in text


def test_a_limit_the_workbook_could_not_calculate_is_said_as_that_not_as_a_failure():
    def no_value(values, out):
        if values["volatility"] == 0 or values["expiry_date"] == values["valuation_date"]:
            raise we.WorkbookNoValue("The workbook's value in Pricing!B25 is #DIV/0!")
        return out
    v = mv.run_validation(option_submission(), execute_excel=workbook(no_value), workbook_scenarios=True)
    text = conclusion("T", "S", "established", v, [])
    assert "Failed:" not in text and "2 not calculated by the workbook" in text
    assert ("The workbook could not calculate 2 scenarios at a limit of the model: workbook_at_expiry "
            "(the workbook's value in Pricing!B25 is #DIV/0!; the framework's value here is") in text
    assert "(2 at a limit of the model it could not calculate: at_expiry and zero_volatility)" in md.workbook_evidence(v)


@pytest.mark.parametrize("statuses,expected", [
    (("passed",), "it is confirmed by the workbook's own value"),
    (("partial",), "1 is confirmed by the workbook's own value; section 4 lists the other 1"),
    (("none",), "section 4 lists them for the reviewer to confirm"),
])
def test_the_conclusion_says_which_conventions_were_confirmed(statuses, expected):
    status = statuses[0]
    evidence = {"confirmation": {"confirmed": ["day_count"] if status != "none" else [], "open": {}}} if status != "none" else {}
    validation = {"tests": [{"id": "unstated_conventions", "status": "passed" if status == "passed" else "unassessed",
                             "evidence": evidence, "reason": ""}], "outputs": {}}
    unstated = [{"path": "day_count", "status": "inferred", "source_kind": "formula"},
                {"path": "x", "status": "assumed"}][: 1 if status == "passed" else 2]
    assert expected in conclusion("T", "S", "established", validation, unstated)


def test_the_method_says_what_could_not_run_and_what_was_done_with_the_workbook():
    v = mv.run_validation(per_contract_submission(), execute_excel=quoted_workbook(), workbook_scenarios=True)
    text = validation_method(v)
    assert "blocked or not applicable (workbook_recalculation: blocked)" in text
    said = workbook_evidence(v)
    assert said.startswith("The workbook was recalculated in Excel at its own inputs, but its output is quoted differently")
    assert "formula-driven inputs read back" in said and "delta, gamma and vega compared" in said


def option_formulas():
    """The formula cells of a one-sheet option: a per-unit value and delta
    mapped, and cells that scale, compare and summarise them."""
    f = lambda cell, formula, deps, saved, sheet="Option": {"sheet": sheet, "cell": cell, "formula": formula, "dependencies": deps, "saved": saved}
    return [f("E14", "=B15-B9", ["B15", "B9"], 6.0), f("E16", "=E14*2", ["E14"], 12.0),
            f("E18", "=E16*B11*B12", ["E16", "B11", "B12"], -3000.0), f("E19", "=E16-B20", ["E16", "B20"], 2.0),
            f("E21", "=0.5", [], 0.5), f("E25", "=E21*B11", ["E21", "B11"], -12.5),
            f("B2", "=Option!E18/1000", ["Option!E18"], -3.0, "Summary"), f("B3", "=SUM(Totals)", ["Totals"], 9.0, "Summary"),
            f("C1", "=B9*2", ["B9"], 1.0)]


def test_cells_computed_from_a_validated_output_are_listed_as_untested():
    submission = {"formulas": option_formulas(), "named_ranges": {"Totals": [{"sheet": "Option", "range": "E18:E19"}]},
                  "layout": [{"sheet": "Option"}, {"sheet": "Summary"}],
                  "workbook_evidence": {"cells": [{"sheet": "Option", "cell": "D18", "value": "Position value (ZAR)"},
                                                  {"sheet": "Option", "cell": "A19", "value": "far left"},
                                                  {"sheet": "Summary", "cell": "A2", "value": "Position in thousands"}]}}
    spec = {"outputs": {"value": {"sheet": "Option", "cell": "E16"}, "delta": {"sheet": "Option", "cell": "E21"}}}
    found = downstream_outputs(submission, spec)
    assert [(d["sheet"], d["cell"]) for d in found] == [("Option", "E18"), ("Option", "E19"), ("Option", "E25"),
                                                        ("Summary", "B2"), ("Summary", "B3")]
    assert found[0]["label"] == "Position value (ZAR)" and found[0]["saved"] == -3000.0
    assert found[1]["label"] == "far left" and found[3]["label"] == "Position in thousands"
    assert downstream_outputs(submission, {"outputs": {}}) == []
    assert len(downstream_outputs(submission, spec, limit=2)) == 2


def report_for(submission, validation, tailoring=None):
    documentation = build_documentation(submission, validation)
    if tailoring: documentation["tailoring"] = tailoring
    snapshot = {"template": "model_validation", "documentation": documentation, "run": {"id": "r", "validation": validation},
                "submission": {"specification": submission["specification"], "original_name": submission["original_name"],
                               "layout": submission.get("layout")}}
    return documentation, render(snapshot)


def test_the_report_says_what_was_done_with_the_workbook():
    sub = conventions_submission()
    sub["specification"]["provenance"]["volatility"] = {"sheet": "Inputs", "cell": "B15", "status": "supplied", "unit": "percent",
                                                        "stored_value": 24.0, "value": 0.24}
    sub["formulas"] = [{"sheet": "Pricing", "cell": "B25", "formula": "=1", "dependencies": [], "saved": 1.0},
                       {"sheet": "Pricing", "cell": "B40", "formula": "=B25*100", "dependencies": ["B25"], "saved": 100.0}]
    sub["workbook_evidence"] = {"cells": [{"sheet": "Pricing", "cell": "A40", "value": "Position value"}]}
    def fault(values, out):
        if values["volatility"] == 0: raise we.WorkbookNoValue("The workbook's value in Pricing!B25 is #DIV/0!")
        return out
    v = mv.run_validation(sub, execute_excel=workbook(fault), workbook_scenarios=True)
    documentation, html = report_for(sub, v)
    assert html.count(documentation["purpose"]) == 1, "the purpose is said once"
    assert "Implemented model: Black-Scholes-Merton." in html
    assert "(per unit of the underlying, held long)" in html
    assert "In this run, the workbook was recalculated in Excel at its own inputs, agreeing with the framework" in html
    assert "Inputs!B15 (holds 24 in percent)" in html
    assert "Confirmed by the run" in html and "Yes: Actual360 and Thirty360BondBasis would each have moved" in html
    assert "Computed from the outputs, not tested" in html and "Position value" in html
    assert "These tests run on the framework’s own pricer" in html
    assert "In the workbook: zero_volatility could not be calculated: The workbook&#x27;s value in" in html
    assert '<code class="cell-formula">#DIV/0!</code>' in html and "<mo>/</mo><mn>0</mn>" not in html
    assert documentation["untested_outputs"][0]["cell"] == "B40"


def test_a_framework_test_whose_scenario_the_workbook_could_not_take_says_why():
    by = {"workbook_scenario_coverage": {"evidence": {"not_run": {"risk_free_rate is computed by the workbook's own formula": ["negative_rates"]}}},
          "workbook_at_expiry": {"status": "passed", "reason": ""}}
    assert workbook_counterpart({"evidence": {"scenarios": ["negative_rates"]}}, by) == \
        "Not recalculated in the workbook: negative_rates (risk_free_rate is computed by the workbook's own formula)."
    assert workbook_counterpart({"evidence": {"scenarios": ["at_expiry"]}}, by) == "In the workbook: at_expiry passed."
    assert workbook_counterpart({"evidence": {}}, by) == ""


def test_a_template_printed_as_written_is_not_called_written_for_the_workbook():
    v = mv.run_validation(option_submission())
    _, html = report_for(option_submission(), v, {"state": "unavailable", "reason": "TimeoutError"})
    assert "sections 2, 3 and 6 are the family template, not written for this workbook" in html


def test_a_computed_rate_keeps_its_figures_and_float_noise_does_not():
    assert display(0.071389996086673) == "0.07138999609"
    assert display(21.5 * 0.01) == "0.21500000" and display(0.0335) == "0.03350000"
    assert display(3020.43041674416) == "3,020.43041674"


@pytest.mark.parametrize("error", ["#DIV/0!", "#N/A", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#NULL!"])
def test_an_excel_error_value_is_never_typeset_as_mathematics(error):
    html = prose(f"the value in Option!E16 is {error}; so is delta")
    assert f'<code class="cell-formula">{error.replace("?", "?")}</code>' in html.replace("&#x27;", "'") and "<math" not in html


def test_the_template_names_only_its_own_adapters_forward():
    bsm = md._option_content("black_scholes_merton")["methodology"][1]
    fx = md._option_content("garman_kohlhagen")["methodology"][1]
    assert "FX" not in bsm and "forward Black" not in bsm and r"e^{(r-q)T}" in bsm
    assert "foreign" in fx and "e^{(r-q)T}" not in fx
    assert "For FX" in md._option_content()["methodology"][1], "with no adapter, every form is named"
    zero = md._option_content("black_scholes_merton")["equations"][1]["interpretation"]
    assert "framework's pricer" in zero and "What the workbook does there is a separate question" in zero


# ---------------------------------------------------------------------------
# The documentation is written in parts, each retried once.
# ---------------------------------------------------------------------------

def statements(counts):
    out = [{"id": "title", "section": "title", "origin": "identification", "text": "T"}]
    for section, n in counts.items():
        out += [{"id": f"implemented:{section}:{i}", "section": section, "origin": "implemented", "text": "x"} for i in range(1, n + 1)]
    return out


def test_a_template_is_split_into_parts_by_section():
    parts = dr.partition(statements({"equations": 3, "methodology": 6, "assumptions": 5, "limitations": 4}), size=10)
    assert [len(p) for p in parts] == [10, 9] and parts[0][0]["id"] == "title"
    assert {s["section"] for s in parts[1]} == {"assumptions", "limitations"}
    big = dr.partition(statements({"methodology": 25}), size=10)
    assert [len(p) for p in big] == [11, 10, 5], "a section longer than a part is split; the title rides with the first"
    assert len(dr.partition(statements({"equations": 2}), size=10)) == 1
    assert dr.partition(statements({})) == [[{"id": "title", "section": "title", "origin": "identification", "text": "T"}]]


def test_parts_are_merged_each_deciding_only_its_own():
    parts = dr.partition(statements({"equations": 4, "methodology": 4}), size=4)
    assert len(parts) == 2
    def answer(ids, section, title):
        return {"title": {"text": title, "facts": ["model"]}, "summary": {"text": title, "facts": []}, "recommendations": [{"text": title, "facts": []}],
                "statements": [{"id": i, "disposition": "keep"} for i in ids + ["implemented:limitations:9"]],
                "added": [{"section": section, "text": "a"}, {"section": "limitations", "text": "b"}],
                "card_feedback": [{"id": ids[0]}, {"id": "card:x:1"}]}
    merged = dr.merge_parts(parts, [answer([s["id"] for s in parts[0] if s["id"] != "title"], "equations", "first"),
                                    answer([s["id"] for s in parts[1]], "methodology", "second")])
    assert merged["title"]["text"] == "first" and merged["recommendations"][0]["text"] == "first"
    assert [s["id"] for s in merged["statements"]] == [f"implemented:{section}:{i}" for section in ("equations", "methodology")
                                                       for i in range(1, 5)], "each part's own, and nothing it was not given"
    assert [a["section"] for a in merged["added"]] == ["equations", "methodology"]
    assert [c["id"] for c in merged["card_feedback"]] == ["implemented:equations:1", "implemented:methodology:1"]
    lost = dr.merge_parts(parts, [None, answer([s["id"] for s in parts[1]], "methodology", "second")])
    assert lost["title"]["text"] == "" and len(lost["statements"]) == 4


@pytest.fixture
def documentation_for_parts():
    sub = option_submission()
    v = mv.run_validation(sub, execute_excel=workbook(), workbook_scenarios=True)
    return sub, v, build_documentation(sub, v)


def keep_all(request):
    return {"title": {"text": "", "facts": []}, "summary": {"text": "", "facts": []}, "added": [], "recommendations": [],
            "card_feedback": [], "statements": [{"id": s["id"], "disposition": "keep", "text": "", "name": "", "latex": "",
                                                  "facts": [], "reason": ""} for s in request["statements"]]}


def test_a_part_that_fails_twice_leaves_only_its_own_statements_as_template(documentation_for_parts, tmp_path, monkeypatch):
    sub, v, documentation = documentation_for_parts
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "PART_SIZE", 4)
    parts = dr.partition(dr.build_statements(documentation))
    assert len(parts) >= 2
    seen, lock = [], threading.Lock()
    def call(role, request, config):
        with lock: seen.append((role, (request.get("part") or {}).get("index")))
        if role == "tailor" and request["part"]["index"] == 2: raise TimeoutError("timed out")
        return {"response": keep_all(request) if role == "tailor" else {"contradictions": []}, "cost_usd": 0.01}
    monkeypatch.setattr(dr, "call_agent", call)
    store = Store(tmp_path / "w.sqlite")
    tailored = dr.tailor(documentation, v, store, sub)
    t = tailored["tailoring"]
    assert t["state"] == "tailored"
    assert [f["part"] for f in t["parts"]["failed"]] == [2] and t["parts"]["count"] == len(parts)
    assert seen.count(("tailor", 2)) == 2, "the failed part was retried once"
    assert all(request_part in {i for _, i in seen} for request_part in range(1, len(parts) + 1))
    second_part = {s["id"] for s in parts[1]}
    assert set(t["unreviewed"]) == second_part
    html = render({"template": "model_validation", "documentation": tailored, "run": {"id": "r", "validation": v},
                   "submission": {"specification": sub["specification"], "original_name": sub["original_name"]}})
    assert "The documentation agent did not complete for the" in html and "except the statements marked as template text" in html
    assert "some statements are the family template" in html
    seen.clear()
    dr.tailor(documentation, v, store, sub)
    assert ("tailor", 1) in seen, "a document with a failed part is not cached: the next run asks again"


def test_a_part_that_fails_once_is_retried_and_nothing_is_lost(documentation_for_parts, tmp_path, monkeypatch):
    sub, v, documentation = documentation_for_parts
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "PART_SIZE", 4)
    failures = {"left": 1}
    lock = threading.Lock()
    def call(role, request, config):
        if role == "tailor" and request["part"]["index"] == 1:
            with lock:
                if failures["left"]:
                    failures["left"] -= 1
                    raise TimeoutError("timed out")
        return {"response": keep_all(request) if role == "tailor" else {"contradictions": []}, "cost_usd": None}
    monkeypatch.setattr(dr, "call_agent", call)
    t = dr.tailor(documentation, v, Store(tmp_path / "w.sqlite"), sub)["tailoring"]
    assert t["state"] == "tailored" and t["parts"]["failed"] == [] and t["unreviewed"] == []


def test_every_part_failing_alike_is_said_once(documentation_for_parts, tmp_path, monkeypatch):
    sub, v, documentation = documentation_for_parts
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "PART_SIZE", 4)
    def call(role, request, config): raise TimeoutError("timed out")
    monkeypatch.setattr(dr, "call_agent", call)
    t = dr.tailor(documentation, v, Store(tmp_path / "w.sqlite"), sub)["tailoring"]
    parts = len(dr.partition(dr.build_statements(documentation)))
    assert t["state"] == "unavailable" and t["reason"] == f"timed out (each of the {parts} parts)"


def test_each_part_is_told_what_it_decides(documentation_for_parts, tmp_path, monkeypatch):
    sub, v, documentation = documentation_for_parts
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "PART_SIZE", 4)
    requests, lock = [], threading.Lock()
    def call(role, request, config):
        if role == "tailor":
            with lock: requests.append(request)
        return {"response": keep_all(request) if role == "tailor" else {"contradictions": []}, "cost_usd": None}
    monkeypatch.setattr(dr, "call_agent", call)
    dr.tailor(documentation, v, Store(tmp_path / "w.sqlite"), sub)
    by_index = {r["part"]["index"]: r for r in requests}
    assert by_index[1]["part"]["summary"] is True and all(not r["part"]["summary"] for i, r in by_index.items() if i > 1)
    for r in requests:
        assert set(r["part"]["sections"]) == {s["section"] for s in r["statements"] if s["id"] != "title"}
        assert len(r["facts"]) == len(requests[0]["facts"]), "every part is given the whole record"
    assert "When the request has a `part`" in dr.TAILOR_PROMPT


def test_a_short_template_is_one_call_without_a_part(documentation_for_parts, tmp_path, monkeypatch):
    sub, v, documentation = documentation_for_parts
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "PART_SIZE", 1000)
    requests = []
    def call(role, request, config):
        requests.append((role, request))
        return {"response": keep_all(request) if role == "tailor" else {"contradictions": []}, "cost_usd": None}
    monkeypatch.setattr(dr, "call_agent", call)
    t = dr.tailor(documentation, v, Store(tmp_path / "w.sqlite"), sub)["tailoring"]
    assert [role for role, _ in requests] == ["tailor", "review"] and "part" not in requests[0][1]
    assert t["parts"] == {"count": 1, "failed": []}


def test_the_review_facts_say_what_the_workbook_was_and_was_not_compared_on():
    sub = per_contract_submission()
    v = mv.run_validation(sub, execute_excel=quoted_workbook(), workbook_scenarios=True)
    documentation = build_documentation(sub, v)
    documentation["untested_outputs"] = [{"sheet": "Option", "cell": "E18", "label": "Position value", "saved": -755107.6}]
    facts = {f["id"]: f for f in dr.build_facts(documentation, v, sub)}
    assert "quoted differently from the framework's, so the two values were not compared" in facts["output:workbook"]["text"]
    assert "per unit of the underlying, held long" in facts["output:framework"]["text"]
    assert facts["untested:Option!E18"]["cells"] == ["Option!E18"] and -755107.6 in facts["untested:Option!E18"]["values"]
    assert facts["workbook:evidence"]["text"].startswith("What this run did with the workbook itself: The workbook was recalculated")


# ---------------------------------------------------------------------------
# A sign or a scale converts; the rest waits.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,currency,expected", [
    ("R'000", "ZAR", "currency_thousands"), ("Rm", "ZAR", "currency_millions"), ("R m", "ZAR", "currency_millions"),
    ("R millions", "ZAR", "currency_millions"), ("ZARm", "ZAR", "currency_millions"), ("ZAR in thousands", "ZAR", "currency_thousands"),
    ("Thousands of ZAR", "ZAR", "currency_thousands"), ("ZAR '000s", "ZAR", "currency_thousands"), ("$m", "USD", "currency_millions"),
    ("$m", "ZAR", None), ("R", "USD", None), ("€bn", "EUR", "currency_billions"), ("EUR m", "ZAR", "EUR_millions"),
    ("ZAR per contract", "ZAR", None), ("ZAR per lot", "ZAR", None), ("ZAR per 100 nominal", "ZAR", None),
    ("ZAR per index point", "ZAR", "currency"), ("Rand", "ZAR", "currency"), ("Rate", "ZAR", None), ("ZAR EUR", "ZAR", None),
])
def test_a_unit_names_its_currency_by_code_or_symbol_and_its_scale(text, currency, expected):
    assert measure_spelling("unit", text, currency) == expected


@pytest.mark.parametrize("text,expected", [
    ("Long call", "long"), ("Sold put", "short"), ("Short put option", "short"), ("Bought calls", "long"),
    ("Receive - Pay", "receive_minus_pay"), ("Receive/Pay", None), ("Pay/Receive", None), ("Payer", None),
    ("Call", None), ("Position", None),
])
def test_a_sign_is_read_through_what_is_held(text, expected):
    assert measure_spelling("sign_convention", text) == expected


@pytest.mark.parametrize("measure,factor", [
    ({"unit": "currency", "quotation_basis": "per_unit", "sign_convention": "long"}, 1.0),
    ({"unit": "currency", "quotation_basis": "per_unit", "sign_convention": "short"}, -1.0),
    ({"unit": "currency_thousands", "quotation_basis": "per_unit", "sign_convention": "long"}, 1e-3),
    ({"unit": "currency_millions", "quotation_basis": "per_unit", "sign_convention": "short"}, -1e-6),
    ({"unit": "EUR", "quotation_basis": "per_unit", "sign_convention": "long"}, None),
    ({"unit": "currency", "quotation_basis": "per_contract", "sign_convention": "long"}, None),
    ({"unit": "R per thing", "quotation_basis": "per_unit", "sign_convention": "long"}, None),
    ({"unit": "currency", "quotation_basis": "per_unit", "sign_convention": "receive_minus_pay"}, None),
    ({"currency": "USD", "unit": "currency", "quotation_basis": "per_unit", "sign_convention": "long"}, None),
])
def test_the_number_that_converts_one_quotation_into_another(measure, factor):
    from workbook_conventions import quotation_factor
    native = {"currency": "ZAR", "unit": "currency", "quotation_basis": "per_unit", "sign_convention": "long"}
    assert quotation_factor({"currency": "ZAR", **measure}, native) == factor


def converted_submission(**measure):
    sub = option_submission()
    sub["specification"]["output_measure"].update(measure)
    return sub


@pytest.mark.parametrize("measure,factor", [({"sign_convention": "short"}, -1.0), ({"unit": "currency_thousands"}, 1e-3)])
def test_a_workbook_quoted_by_a_factor_is_compared_by_that_factor(measure, factor):
    def as_quoted(values, out): return {**out, "value": out["value"] * factor}
    v = mv.run_validation(converted_submission(**measure), execute_excel=workbook(as_quoted), workbook_scenarios=True)
    tests = by_id(v)
    recalculation = tests["workbook_recalculation"]
    assert recalculation["status"] == "passed" and recalculation["evidence"]["quotation_factor"] == factor
    assert f"the framework's value times {factor:g}" in recalculation["reason"]
    assert v["outputs"]["workbook"]["quotation_factor"] == factor and "compared" not in v["outputs"]["workbook"]
    ran = [k for k in tests if k.startswith("workbook_") and k[9:] in v["scenarios"]]
    assert len(ran) == 12 and all(tests[k]["status"] == "passed" for k in ran)
    assert all(tests[k]["evidence"]["quotation_factor"] == factor for k in ran)
    assert tests["workbook_delta"]["status"] == "passed", "Greeks quoted per unit still match"
    text = conclusion("T", "S", "established", v, [])
    assert f"which is the framework's value times {factor:g}" in text and "within the numerical policy" in text
    facts = {f["id"]: f for f in dr.build_facts(build_documentation(converted_submission(**measure), v), v, converted_submission(**measure))}
    assert f"times {factor:g}" in facts["output:workbook"]["text"]


def test_greeks_quoted_like_the_output_match_too():
    def short(values, out): return {**out, **{k: -out[k] for k in ("value", "delta", "gamma", "vega")}}
    v = mv.run_validation(converted_submission(sign_convention="short"), execute_excel=workbook(short), workbook_scenarios=True)
    delta = by_id(v)["workbook_delta"]
    assert delta["status"] == "passed" and "as the output is quoted (times -1)" in delta["reason"]


def test_a_workbook_quoted_by_a_factor_that_disagrees_either_way_fails():
    def off(values, out): return {**out, "value": -out["value"] + 1}
    v = mv.run_validation(converted_submission(sign_convention="short"), execute_excel=workbook(off), workbook_scenarios=True)
    assert by_id(v)["workbook_recalculation"]["status"] == "failed"


def test_the_audit_workbook_never_sets_a_differently_quoted_figure_beside_quantlibs():
    from audit_workbook import figures
    base = {"value": 31.43, "currency": "ZAR"}
    def snap(workbook): return {"run": {"validation": {"tests": [], "outputs": {"base": base, "workbook": workbook}}}}
    apart = figures(snap({"value": 314.3, "compared": False}))
    assert isinstance(apart["workbook"], str) and "not compared" in apart["workbook"]
    converted = figures(snap({"value": -31.43, "quotation_factor": -1.0}))
    assert converted["workbook"] == pytest.approx(31.43) and converted["workbook_as_quoted"] == -31.43
    assert figures(snap({"value": 31.43}))["workbook"] == 31.43


def test_the_reading_check_compares_on_the_workbooks_quotation():
    from reading_check import quotation
    spec = option_submission()["specification"]
    assert quotation(spec) == (1.0, None)
    spec["output_measure"]["sign_convention"] = "short"
    assert quotation(spec) == (-1.0, None)
    spec["output_measure"]["quotation_basis"] = "per_contract"
    factor, why = quotation(spec)
    assert factor is None and "no number converts one into the other" in why and "per_contract" in why


def test_an_excel_that_is_unavailable_still_records_the_quotation_difference():
    def unavailable(values): raise we.ExcelUnavailable("Excel is not installed")
    v = mv.run_validation(per_contract_submission(), execute_excel=unavailable, workbook_scenarios=True)
    recalculation = by_id(v)["workbook_recalculation"]
    assert recalculation["status"] == "blocked" and "Had it run, the output is quoted differently" in recalculation["reason"]
    assert recalculation["evidence"]["quoted_apart"]


def test_a_doubled_notional_the_workbook_cannot_take_is_its_own_finding():
    sub = make_swap_submission()
    calls = []
    def execute(p):
        calls.append(p)
        if len(calls) > 1: raise ValueError("Excel formula error in value: #VALUE!")
        return {"value": mv.price_many([{"adapter": "fixed_float_irs", "inputs": p}])[0]["value"]}
    v = mv.run_validation(sub, execute_excel=execute)
    ids = [t["id"] for t in v["tests"]]
    assert ids.count("workbook_recalculation") == 1
    scaling = by_id(v)["workbook_notional_scaling"]
    assert scaling["status"] == "failed" and "#VALUE!" in scaling["reason"]


def test_a_swaps_framework_tests_show_their_workbook_twin_by_name():
    by = {"workbook_notional_scaling": {"status": "passed", "reason": ""}}
    assert workbook_counterpart({"id": "notional_scaling", "evidence": {}}, by) == "In the workbook: notional_scaling passed."


def test_a_formula_input_mapped_as_a_scalar_names_its_formula_cell():
    binding = {"input_cells": {"risk_free_rate": {"sheet": "Option", "cell": "B17"}}, "structured_cells": []}
    with pytest.raises(we.NotWritable, match=r"in Option!E7"):
        we.scenario_binding(binding, BSM, {**BSM, "risk_free_rate": 0.08}, {"risk_free_rate": RATE_CELL})


def test_the_evidence_sentence_when_no_scenario_ran_and_a_greek_did_not_calculate():
    validation = {"tests": [
        {"id": "workbook_recalculation", "status": "passed", "category": "implementation", "evidence": {}},
        {"id": "workbook_scenario_coverage", "status": "unassessed", "category": "implementation", "actual": "0 of 12",
         "evidence": {"ran": [], "not_run": {"the time this job allows for Excel was used up": ["spot_up"]}}},
        {"id": "workbook_delta", "status": "passed", "category": "sensitivity", "actual": 0.5},
        {"id": "workbook_gamma", "status": "failed", "category": "sensitivity", "actual": 0.1},
        {"id": "workbook_vega", "status": "failed", "category": "sensitivity", "actual": None}]}
    said = workbook_evidence(validation)
    assert "not recalculated under any of the framework's scenarios (the time this job allows for Excel was used up)" in said
    assert "0 of" not in said
    assert "delta and gamma compared with the framework's (gamma disagreeing)" in said and "its vega found not to calculate" in said


def test_cells_downstream_of_an_output_are_found_without_expanding_every_range():
    import time
    formulas = [{"sheet": "S", "cell": f"C{i}", "formula": f"=AVERAGE(B$1:B{i})", "dependencies": [f"B$1:B{i}"], "saved": 1.0}
                for i in range(1, 5001)]
    formulas.append({"sheet": "S", "cell": "E1", "formula": "=D1*2", "dependencies": ["D1"], "saved": 2.0})
    started = time.monotonic()
    found = downstream_outputs({"formulas": formulas, "layout": [{"sheet": "S"}]}, {"outputs": {"value": {"sheet": "S", "cell": "D1"}}})
    assert [d["cell"] for d in found] == ["E1"] and time.monotonic() - started < 3


def test_the_job_log_says_when_part_of_the_documentation_is_template_text():
    line = dr.describe({"state": "tailored", "counts": {}, "parts": {"failed": [{"sections": ["assumptions", "limitations"],
                                                                                "statements": 9, "reason": "timed out"}]}})
    assert "9 statement(s) left as template text" in line and "the assumptions, limitations part (timed out)" in line


def test_additions_beyond_the_limit_are_refused_out_loud():
    facts = [{"id": "model", "kind": "model", "text": "x", "values": [], "cells": []}]
    response = {"statements": [], "added": [{"section": "methodology", "text": "The workbook is priced.", "facts": ["model"]}] * (dr.MAX_ADDED + 2)}
    _, log = dr.apply_tailoring([], facts, response)
    assert len(log["added"]) == dr.MAX_ADDED
    assert [r["id"] for r in log["refused"] if "beyond the limit" in r["why"]] == [f"added:{dr.MAX_ADDED + 1}", f"added:{dr.MAX_ADDED + 2}"]


@pytest.mark.parametrize("each_call,expected_calls", [(150, 2), (300, 1)])
def test_a_retry_keeps_the_first_reason_and_is_not_started_without_time(documentation_for_parts, tmp_path, monkeypatch,
                                                                      each_call, expected_calls):
    """A call that took long leaves too little for a retry and the review: no
    retry is started then, and the reason recorded is the call's own."""
    sub, v, documentation = documentation_for_parts
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "PART_SIZE", 1000)
    import time
    clock = {"now": 0.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])
    calls = []
    def call(role, request, config):
        calls.append(role)
        clock["now"] += each_call
        raise TimeoutError("timed out")
    monkeypatch.setattr(dr, "call_agent", call)
    t = dr.tailor(documentation, v, Store(tmp_path / "w.sqlite"), sub, time_left=400)["tailoring"]
    assert t["state"] == "unavailable" and t["reason"] == "timed out"
    assert calls == ["tailor"] * expected_calls


# ---------------------------------------------------------------------------
# Second pass: case tables, headings under explicit labels, contradicted quotations.
# ---------------------------------------------------------------------------

def test_case_rows_are_compared_on_the_workbooks_quotation():
    from test_model_validation import case_submission, exact
    from model_validation import case_table_plan
    submission = case_submission([(100.0, 100.0, -10.450584), (110.0, 100.0, -17.662954)])
    submission["specification"]["output_measure"]["sign_convention"] = "short"
    plan = case_table_plan(submission)
    read = {"value": -exact(100.0), "case_10": -exact(110.0)}
    v = mv.run_validation(submission, case_plan=plan, read_workbook_cases=lambda cells: dict(read),
                          execute_excel=lambda values: {"value": -exact(100.0)})
    tests = by_id(v)
    assert tests["workbook_recalculation"]["status"] == "passed"
    assert tests["case_row_9"]["status"] == "passed" and tests["case_row_10"]["status"] == "passed"
    assert tests["case_row_9"]["evidence"]["quotation_factor"] == -1 and tests["case_row_9"]["actual"] > 0, \
        "the framework's own figure is kept; the comparison is on the workbook's quotation"


def test_case_rows_quoted_in_a_way_nothing_converts_are_priced_not_compared():
    from test_model_validation import case_submission, exact
    from model_validation import case_table_plan
    submission = case_submission([(100.0, 100.0, 104.50584)])
    submission["specification"]["output_measure"]["quotation_basis"] = "per_contract"
    plan = case_table_plan(submission)
    v = mv.run_validation(submission, case_plan=plan, read_workbook_cases=lambda cells: {"value": 10 * exact(100.0)})
    row = by_id(v)["case_row_9"]
    assert row["status"] == "unassessed" and row["reason"].startswith("Priced, not compared: the output is quoted differently")


def _table_workbook(path, rows):
    wb = Workbook(); ws = wb.active; ws.title = "Outputs"
    for row in rows: ws.append(row)
    wb.save(path)
    return path


@pytest.mark.parametrize("rows,field", [
    ([["Measure", "Output unit", "Value", "Comment"], ["Option value", "ZAR", "=1+1", "per point"]], "unit"),
    ([["Leg", "Sign convention", "Notional", "Rate"], ["Fixed", "Pay", 1000000, 0.07]], "sign_convention"),
])
def test_a_quotation_label_in_a_header_row_reads_nothing_across(tmp_path, rows, field):
    suggested = we.inspect_workbook(_table_workbook(tmp_path / "w.xlsx", rows))["suggested_inputs"]
    assert field not in suggested


def test_a_heading_word_under_an_explicit_label_is_not_a_quotation(tmp_path):
    rows = [["Output unit", "Value"], ["Sign convention", "Notional"], ["Price", "=1+1"]]
    suggested = we.inspect_workbook(_table_workbook(tmp_path / "w.xlsx", rows))["suggested_inputs"]
    assert "unit" not in suggested and "sign_convention" not in suggested


def test_an_explicit_output_unit_outranks_a_unit_heading(tmp_path):
    rows = [["Output unit", "ZAR'000"], [], ["Item", "Unit", "ZAR", "Note"], ["Strike", "points", 100, "x"]]
    suggested = we.inspect_workbook(_table_workbook(tmp_path / "w.xlsx", rows))["suggested_inputs"]
    assert suggested["unit"]["value"] == "ZAR'000"


def test_a_rates_unit_is_not_the_outputs_unit(tmp_path):
    rows = [["Risk-free rate", 7.4, "Unit", "%"], ["Value", "=1+1"]]
    assert "unit" not in we.inspect_workbook(_table_workbook(tmp_path / "w.xlsx", rows))["suggested_inputs"]


@pytest.mark.parametrize("text,expected", [
    ("Currency (ZAR)", "currency"), ("ZAR amount", "currency"), ("Value in ZAR", "currency"), ("NPV (ZAR)", "currency"),
    ("Value (ZAR'000)", "currency_thousands"), ("Amount (R'000)", "currency_thousands"), ("Rand", "currency"),
    ("Thousands of rand", "currency_thousands"), ("Rand millions", "currency_millions"), ("ZAR - thousands", "currency_thousands"),
    ("Dollars", None), ("US$", None), ("Result (R)", "currency"), ("R&D", None), ("Rate", None), ("Return", None),
])
def test_a_unit_written_with_words_around_its_currency(text, expected):
    assert measure_spelling("unit", text, "ZAR") == expected


@pytest.mark.parametrize("text,expected", [("Receive-Pay", "receive_minus_pay"), ("Pay-Receive", "pay_minus_receive"),
                                           ("Receive/Pay", None)])
def test_a_difference_is_a_difference_however_the_hyphen_is_spaced(text, expected):
    assert measure_spelling("sign_convention", text) == expected


def test_points_are_an_index_options_own_unit_but_not_an_fx_options():
    assert output_measure("black_scholes_merton", {"unit": "Points"}, "ZAR")[0]["unit"] == "currency"
    assert output_measure("garman_kohlhagen", {"unit": "Points"}, "ZAR")[0]["unit"] == "points"


def test_a_stated_quotation_the_workbooks_figure_contradicts_is_one_finding():
    """A workbook said to be quoted short whose figure is the long value: the
    statement disagrees, not the model - one blocked test, not a failure per
    scenario."""
    v = mv.run_validation(converted_submission(sign_convention="short"), execute_excel=workbook(), workbook_scenarios=True)
    tests = by_id(v)
    recalculation = tests["workbook_recalculation"]
    assert recalculation["status"] == "blocked" and "not times -1 as the quotation stated for it would make it" in recalculation["reason"]
    assert not [t for t in v["tests"] if t["status"] == "failed"]
    assert tests["workbook_scenario_coverage"]["status"] == "unassessed" and "contradicts" in tests["workbook_scenario_coverage"]["reason"]
    text = conclusion("T", "S", "established", v, [])
    assert "although the workbook states its output is quoted otherwise" in text and "outside the numerical policy" not in text


def test_the_reading_check_uses_the_trades_currency_as_the_frameworks():
    from reading_check import quotation
    spec = option_submission()["specification"]
    spec["output_measure"]["currency"] = "USD"
    factor, why = quotation(spec)
    assert factor is None and "'USD'" in why


def test_the_conclusion_ignores_a_rebuild_of_another_figure():
    sub = rebuilt(option_submission(), copy_value=1.0)
    text = conclusion("T", "S", "established", mv.run_validation(sub), [])
    assert "a copy built by the framework" not in text and "were not recalculated" in text


def test_a_retried_part_leaves_the_review_its_time(documentation_for_parts, tmp_path, monkeypatch):
    import time
    sub, v, documentation = documentation_for_parts
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "PART_SIZE", 1000)
    clock = {"now": 0.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])
    seen = []
    def call(role, request, config):
        seen.append((role, config["timeout"]))
        if role == "tailor" and len(seen) == 1:
            clock["now"] += 100
            raise TimeoutError("timed out")
        return {"response": keep_all(request) if role == "tailor" else {"contradictions": []}, "cost_usd": None}
    monkeypatch.setattr(dr, "call_agent", call)
    t = dr.tailor(documentation, v, Store(tmp_path / "w.sqlite"), sub, time_left=400)["tailoring"]
    assert t["state"] == "tailored" and t["review_error"] is None
    retry = seen[1][1]
    assert retry <= 300 - dr.MINIMUM_SECONDS - dr.REVIEW_RESERVE_SECONDS, "the retry may not take the review's time"


def test_confirmation_not_attempted_for_want_of_time_says_so():
    v = mv.run_validation(conventions_submission(), execute_excel=workbook(), workbook_scenarios=True, time_left=lambda: 5)
    unstated = by_id(v)["unstated_conventions"]
    assert unstated["evidence"]["confirmation"]["not_attempted"] and "too little of the job's time" in unstated["reason"]


def test_a_swaps_position_text_confirms_its_sign():
    sub = make_swap_submission()
    sub["specification"]["assumptions"] = [{"path": "sign_convention", "value": "Pay fixed / Receive floating", "status": "inferred",
                                            "sheet": "Trade", "cell": "B9", "reason": "position"}]
    def execute(p): return {"value": mv.price_many([{"adapter": "fixed_float_irs", "inputs": p}])[0]["value"]}
    v = mv.run_validation(sub, execute_excel=execute)
    assert "sign_convention" in by_id(v)["unstated_conventions"]["evidence"]["confirmation"]["confirmed"]


# ---------------------------------------------------------------------------
# Third pass: what the workbook does not state, scaled tolerances, contradictions.
# ---------------------------------------------------------------------------

def test_a_quotation_the_workbook_does_not_state_is_the_frameworks_own_for_every_family():
    from conftest import make_tree_submission
    sub = make_tree_submission()
    sub["specification"]["output_measure"] = {"currency": "ZAR"}        # what a tree workbook's reading carries
    def execute(p): return {"value": mv.price_many([{"adapter": sub["specification"]["adapter"], "inputs": p}])[0]["value"]}
    v = mv.run_validation(sub, execute_excel=execute)
    assert by_id(v)["workbook_recalculation"]["status"] == "passed"


def test_a_tree_case_table_with_no_stated_quotation_is_still_compared():
    from test_model_validation import case_submission, exact
    from model_validation import case_table_plan
    submission = case_submission([(100.0, 100.0, 10.450584), (90.0, 100.0, 5.0)], computed=None)
    submission["specification"]["output_measure"] = {"currency": "ZAR"}
    v = mv.run_validation(submission, case_plan=case_table_plan(submission))
    assert by_id(v)["case_row_9"]["status"] == "passed" and by_id(v)["case_row_10"]["status"] == "failed"


@pytest.mark.parametrize("row,field,value", [
    (["Sign convention", "Short", "Source", "term sheet"], "sign_convention", "Short"),
    (["Output unit", "ZAR'000", "Note", "as reported"], "unit", "ZAR'000"),
    (["Quotation basis", "Per contract", "Comment", "multiplier ten"], "quotation_basis", "Per contract"),
])
def test_a_quotation_the_framework_reads_is_kept_in_a_row_of_text(tmp_path, row, field, value):
    suggested = we.inspect_workbook(_table_workbook(tmp_path / "w.xlsx", [row, ["Price", "=1+1"]]))["suggested_inputs"]
    assert suggested[field]["value"] == value


@pytest.mark.parametrize("text", ["Market value", "Units", "Basis", "Sign"])
def test_more_headings_are_not_quotations(text):
    assert we.quotation_text("unit", text, "output unit") is False


def test_a_scaled_quotation_is_held_to_the_same_policy():
    """In millions, half a rand is 5e-7: within an absolute tolerance of 1e-6
    on the workbook's scale, and a failure on the framework's."""
    def millions(values, out): return {**out, "value": (out["value"] + 0.5) * 1e-6}
    v = mv.run_validation(converted_submission(unit="currency_millions"), execute_excel=workbook(millions), workbook_scenarios=True)
    recalculation = by_id(v)["workbook_recalculation"]
    assert recalculation["status"] == "failed" and recalculation["evidence"]["absolute_difference"] == pytest.approx(0.5)
    assert recalculation["evidence"]["workbook_value"] == pytest.approx((v["outputs"]["base"]["value"] + 0.5) * 1e-6)


def test_a_converted_scenario_says_so():
    def short(values, out): return {**out, "value": -out["value"]}
    v = mv.run_validation(converted_submission(sign_convention="short"), execute_excel=workbook(short), workbook_scenarios=True)
    spot = by_id(v)["workbook_spot_up"]
    assert spot["status"] == "passed" and "quoted as the framework's value times -1" in spot["reason"]


def test_a_contradicted_quotation_is_named_as_such_everywhere():
    from audit_workbook import figures
    sub = converted_submission(sign_convention="short")
    v = mv.run_validation(sub, execute_excel=workbook(), workbook_scenarios=True)
    assert "contradicts the quotation stated for it" in workbook_evidence(v)
    documentation, html = report_for(sub, v)
    facts = {f["id"]: f for f in dr.build_facts(documentation, v, sub)}
    assert "although the workbook states its output is quoted otherwise" in facts["output:workbook"]["text"]
    assert "the framework’s own quotation, though sign_convention" in html
    shown = figures({"run": {"validation": v}})["workbook"]
    assert "though another is stated for it" in shown


def test_a_value_of_nothing_contradicts_nothing():
    sub = option_submission(strike=5000.0)
    sub["specification"]["output_measure"]["sign_convention"] = "short"
    v = mv.run_validation(sub, execute_excel=workbook(), workbook_scenarios=True)
    assert abs(v["outputs"]["base"]["value"]) < 1e-9
    assert "contradicted" not in by_id(v)["workbook_recalculation"]["evidence"]


def test_a_case_table_after_a_contradiction_is_compared_on_the_frameworks_quotation():
    from test_model_validation import case_submission, exact
    from model_validation import case_table_plan
    submission = case_submission([(100.0, 100.0, 10.450584), (110.0, 100.0, 17.662954)])
    submission["specification"]["output_measure"]["sign_convention"] = "short"
    plan = case_table_plan(submission)
    read = {"value": exact(100.0), "case_10": exact(110.0)}
    v = mv.run_validation(submission, case_plan=plan, read_workbook_cases=lambda cells: dict(read),
                          execute_excel=lambda values: {"value": exact(100.0)})
    tests = by_id(v)
    assert tests["workbook_recalculation"]["status"] == "blocked"
    assert tests["case_row_10"]["status"] == "passed" and "framework's own quotation" in tests["case_row_10"]["evidence"]["note"]


# ---------------------------------------------------------------------------
# Fourth pass.
# ---------------------------------------------------------------------------

def test_a_family_with_no_native_quotation_reads_a_stated_one_for_what_it_says():
    from conftest import make_tree_submission
    sub = make_tree_submission()
    sub["specification"]["output_measure"] = {"currency": "ZAR", "unit": "ZAR", "sign_convention": "Long"}
    def execute(p): return {"value": mv.price_many([{"adapter": sub["specification"]["adapter"], "inputs": p}])[0]["value"]}
    v = mv.run_validation(sub, execute_excel=execute)
    assert by_id(v)["workbook_recalculation"]["status"] == "passed"


def test_at_a_value_the_policy_cannot_tell_from_zero_the_side_means_nothing():
    assert mv._on_framework_scale(1e-6, 1.2e-6, -1.0) == (1e-6, 1.2e-6)
    assert mv._on_framework_scale(-30.0, 30.0, -1.0) == (30.0, 30.0)
    assert mv._on_framework_scale(0.03, 30.0, 1e-3) == (pytest.approx(30.0), 30.0)


def test_a_case_difference_on_the_frameworks_quotation_says_so():
    from test_model_validation import case_submission, exact
    from model_validation import case_table_plan
    submission = case_submission([(100.0, 100.0, None)])
    submission["specification"]["output_measure"]["unit"] = "currency_thousands"
    plan = case_table_plan(submission)
    v = mv.run_validation(submission, case_plan=plan, read_workbook_cases=lambda cells: {"value": (exact(100.0) + 0.5) / 1000})
    row = by_id(v)["case_row_9"]
    assert row["status"] == "failed" and "on the framework's own quotation (the workbook's figure divided by 0.001)" in row["reason"]


def test_the_reading_paragraph_says_when_the_stated_quotation_is_contradicted():
    from analysis_report import reading_check_paragraph
    html = reading_check_paragraph({"state": "confirmed", "copy_value": 31.43, "workbook_value": 31.43, "difference": 0.0,
                                    "quotation_contradicted": -1.0})
    assert "not times -1 as the quotation stated for it would make it" in html


def test_a_contradiction_the_rebuild_found_is_said_when_this_run_cannot_recalculate():
    from test_model_validation import case_submission, exact
    from model_validation import case_table_plan
    submission = case_submission([(100.0, 100.0, 10.450584)])
    submission["specification"]["output_measure"]["sign_convention"] = "short"
    submission.update(inspected_at="t", reading_check={"state": "confirmed", "inspected_at": "t", "copy_value": exact(100.0),
                                                       "workbook_value": exact(100.0), "difference": 0.0,
                                                       "quotation_contradicted": -1.0})
    def unavailable(values): raise we.ExcelUnavailable("Excel is not installed")
    v = mv.run_validation(submission, case_plan=case_table_plan(submission), execute_excel=unavailable)
    tests = by_id(v)
    assert "not times -1 as the quotation stated for it would make it" in tests["workbook_recalculation"]["reason"]
    assert tests["workbook_recalculation"]["evidence"]["contradicted"].startswith("sign_convention")
    assert tests["case_row_9"]["status"] == "passed", "the declared figure is compared on the framework's own quotation"


def test_the_additions_are_shared_between_the_parts():
    parts = dr.partition(statements({"equations": 4, "methodology": 4, "assumptions": 4, "limitations": 4}), size=4)
    assert len(parts) == 4 and dr.per_part_additions(4) == 1 and dr.per_part_additions(1) == dr.MAX_ADDED
    def answer(part):
        section = next(s["section"] for s in part if s["id"] != "title")
        return {"statements": [], "added": [{"section": section, "text": f"a{n}"} for n in range(3)]}
    merged = dr.merge_parts(parts, [answer(p) for p in parts])
    assert len(merged["added"]) == 4 and len(merged["added"]) <= dr.MAX_ADDED


# ---------------------------------------------------------------------------
# A book of trades in a case table.
# ---------------------------------------------------------------------------

def test_a_date_is_written_as_a_date_without_knowing_how_the_cell_spells_it():
    assert we.workbook_spelling("expiry_date", "2026-10-13", None, "2027-03-19") == "2026-10-13"
    with pytest.raises(we.NotWritable):
        we.workbook_spelling("option_type", "put", None, "call")


def test_the_representative_rows_cells_carry_what_they_hold():
    from test_model_validation import case_submission
    from model_validation import case_table_plan
    submission = case_submission([(100.0, 100.0, 10.450584)])
    submission["case_table"]["columns"]["option_type"] = "H"
    submission["case_table"]["rows"][0]["values"]["option_type"] = "Call"
    plan = case_table_plan(submission)
    provenance = plan["submission"]["specification"]["provenance"]
    assert provenance["option_type"]["value"] == "Call" and provenance["spot"]["value"] == 100.0


def test_a_greek_on_the_representative_row_is_the_same_trade():
    plan = {"representative": {"row": 5}, "sheet": "Book"}
    outputs = {"value": {"sheet": "Book", "cell": "O5"}, "delta": {"sheet": "Book", "cell": "Q5"},
               "vega": {"sheet": "Book", "cell": "R6"}, "gamma": {"sheet": "Pricing", "cell": "B5"}}
    away = mv._elsewhere(plan, outputs)
    assert "delta" not in away and set(away) == {"vega", "gamma"}
    assert mv._elsewhere(None, outputs) is None


def test_a_cell_in_a_table_is_named_by_its_column():
    formulas = [{"sheet": "Book", "cell": "O5", "formula": "=1", "dependencies": [], "saved": 1.0},
                {"sheet": "Book", "cell": "P5", "formula": "=O5-K5", "dependencies": ["O5", "K5"], "saved": 0.0},
                {"sheet": "Sum", "cell": "B4", "formula": "=Book!O5*2", "dependencies": ["Book!O5"], "saved": 2.0}]
    evidence = {"cells": [{"sheet": "Book", "cell": "P4", "value": "Difference"}, {"sheet": "Book", "cell": "C5", "value": "Call"},
                          {"sheet": "Book", "cell": "D5", "value": 245.6}, {"sheet": "Book", "cell": "I5", "value": "2027-03-19"},
                          {"sheet": "Sum", "cell": "A4", "value": "Book value (ZAR)"}]}
    found = downstream_outputs({"formulas": formulas, "workbook_evidence": evidence, "layout": [{"sheet": "Book"}, {"sheet": "Sum"}]},
                               {"outputs": {"value": {"sheet": "Book", "cell": "O5"}}})
    assert [(d["cell"], d["label"]) for d in found] == [("P5", "Difference"), ("B4", "Book value (ZAR)")]


# An FX option is priced in one currency per unit of another. "ZAR per USD"
# beside "Output unit" was kept as unread text, and the recalculation, every
# scenario and the vega comparison waited on it: a vega discounted with the
# wrong currency's factor went unjudged.
@pytest.mark.parametrize("text,currency,expected", [
    ("ZAR per USD", "ZAR", "currency"), ("ZAR per 1 USD", "ZAR", "currency"), ("ZAR per unit of USD", "ZAR", "currency"),
    ("ZAR per USD of notional", "ZAR", "currency"), ("Premium (ZAR per USD)", "ZAR", "currency"), ("JPY per USD 1", "JPY", "currency"),
    ("EUR per USD", "ZAR", "EUR"), ("USD per ZAR", "ZAR", "USD"),
    ("USD/ZAR", "ZAR", None), ("USDZAR", "ZAR", None), ("per USD", "ZAR", None), ("ZAR '000 per USD", "ZAR", None),
    ("ZAR per contract", "ZAR", None),
])
def test_an_fx_price_is_one_currency_per_unit_of_another(text, currency, expected):
    assert measure_spelling("unit", text, currency) == expected


def test_an_fx_options_stated_unit_is_its_own_quotation():
    measure, assumed = output_measure("garman_kohlhagen", {"unit": "ZAR per USD"}, "ZAR")
    assert measure["unit"] == "currency" and measure["currency"] == "ZAR"
    assert "output.unit" not in [a["path"] for a in assumed]


def test_true_and_false_written_as_functions_are_allowed(tmp_path):
    """LibreOffice saves every TRUE in a formula as TRUE(); Excel accepts both."""
    assert {"TRUE", "FALSE"} <= we.ALLOWED_FUNCTIONS
    wb = Workbook(); ws = wb.active
    ws["A1"], ws["B1"] = "Spot", 100
    ws["A2"], ws["B2"] = "d1", 0.25
    ws["A3"], ws["B3"] = "N(d1)", "=_xlfn.NORM.S.DIST(B2,TRUE())*IF(FALSE(),0,1)"
    path = tmp_path / "lo.xlsx"; wb.save(path)
    assert not we.inspect_workbook(path)["blocked"]
