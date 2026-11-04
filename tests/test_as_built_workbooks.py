"""A workbook is validated as it was built, not as the pricer would have laid it out.

The fixture is a swap workbook nobody wrote for this framework: its schedule
is two columns of EDATE formulas, its curve is zero rates against tenors
interpolated linearly, its direction is one cell reading "Pay fixed / Receive
floating", and it never mentions a calendar. Run through the framework as it
stood, it was reported as circular and then as missing forty inputs.
"""
import base64
import math
from datetime import date
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

import workbook_inference as wi
from conftest import make_swap_inputs
from workbook_conventions import coerce_convention, complete, convention_path, resolve_curve, schedule_tenor
from workbook_execution import inspect_workbook, structured_writes, value_dependencies
from workbook_specification import (canonical_choice, decode_value, extract_structured, make_specification,
                                    position_sides, validate_inputs)

FIXTURE = Path(__file__).parent / "fixtures" / "as_built_swap.xlsx"
# Swap!G7 as the workbook's own formulas leave it.
WORKBOOK_NPV = 39721.2210487351


def inspected():
    return inspect_workbook(FIXTURE)


def saved_cells(sheet, cells):
    book = load_workbook(FIXTURE, data_only=True)
    try:
        return [book[sheet][c].value for c in cells]
    finally:
        book.close()


def decision(**overrides):
    """What an agent reading this workbook maps: the representation it holds."""
    base = {
        "status": "identified", "adapter": "fixed_float_irs", "candidate_adapters": ["fixed_float_irs"],
        "model_name": "Single-curve fixed-for-floating interest rate swap",
        "explanation": "Two legs valued off one zero curve and netted.",
        "evidence": [{"sheet": "Swap", "cell": "G7", "observation": "Net NPV"},
                     {"sheet": "Swap", "cell": "G5", "observation": "Fixed leg PV"}],
        "missing_information": [],
        "input_mappings": [{"parameter": "valuation_date", "sheet": "Swap", "cell": "C8", "unit": "as_stored"},
                           {"parameter": "currency", "sheet": "Swap", "cell": "C6", "unit": "as_stored"}],
        "output_mappings": [{"measure": "value", "sheet": "Swap", "cell": "G7"}],
        "structured_mappings": [
            {"path": "discount_curve.times", "sheet": "Curve", "range": "A7:A16"},
            {"path": "discount_curve.zero_rates", "sheet": "Curve", "range": "C7:C16"},
            {"path": "legs[0].payer", "sheet": "Swap", "range": "C5"},
            {"path": "legs[1].payer", "sheet": "Swap", "range": "C5"},
            {"path": "legs[0].notional", "sheet": "Swap", "range": "C7"},
            {"path": "legs[1].notional", "sheet": "Swap", "range": "C7"},
            {"path": "legs[0].rate", "sheet": "Swap", "range": "C13"},
            {"path": "legs[0].day_count", "sheet": "Swap", "range": "C15"},
            {"path": "legs[1].day_count", "sheet": "Swap", "range": "C20"},
            {"path": "legs[0].accrual_starts", "sheet": "Fixed Leg", "range": "B6:B45"},
            {"path": "legs[0].accrual_ends", "sheet": "Fixed Leg", "range": "C6:C45"},
            {"path": "legs[1].accrual_starts", "sheet": "Floating Leg", "range": "B6:B45"},
            {"path": "legs[1].accrual_ends", "sheet": "Floating Leg", "range": "C6:C45"},
            {"path": "legs[1].spread_bp", "sheet": "Swap", "range": "C18"},
        ],
        "inferred_conventions": [
            {"path": "legs[0].type", "value": "fixed", "reason": "Notional x rate x accrual", "sheet": "Fixed Leg", "cell": "K6"},
            {"path": "discount_curve.interpolation", "value": "linear_zero",
             "reason": "The zero rate is interpolated linearly between nodes", "sheet": "Fixed Leg", "cell": "H6"},
            {"path": "discount_curve.compounding", "value": "continuous", "reason": "EXP(-z*t)", "sheet": "Fixed Leg", "cell": "I6"},
        ]}
    base.update(overrides)
    return base


def checked(dec=None, inspection=None):
    inspection = inspection or inspected()
    return inspection, wi.validate_decision(dec or decision(), wi.make_request(inspection), inspection["formulas"])


def submission(dec=None):
    inspection, valid = checked(dec)
    return wi.apply_inference(inspection, {"method": "test_double", "decision": valid})


# ---------------------------------------------------------------------------
# Inspection: positions are not values, and a formula has a value.
# ---------------------------------------------------------------------------

def test_a_period_counter_is_not_a_circular_reference(tmp_path):
    """=ROWS(A$1:A1) in A1 counts rows; it never reads A1. Every cell of the
    fixture's period column was reported as circular, which blocked the run."""
    book = Workbook()
    sheet = book.active
    sheet["A1"] = "=ROWS(A$1:A1)"
    sheet["A2"] = "=ROW(A2)-ROW(A$1)+COLUMNS($A2:A2)"
    sheet["B1"] = "=A1*2"
    path = tmp_path / "counter.xlsx"
    book.save(path)
    inspection = inspect_workbook(path)
    assert not [b for b in inspection["blocked"] if "Circular" in b]
    assert inspected()["blocked"] == []


def test_a_real_cycle_beside_a_counter_is_still_found(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet["A1"] = "=ROWS(A$1:A1)+B1"
    sheet["B1"] = "=A1+1"
    path = tmp_path / "cycle.xlsx"
    book.save(path)
    hits = [b for b in inspect_workbook(path)["blocked"] if b.startswith("Circular reference")]
    assert len(hits) == 1 and "A1" in hits[0] and "B1" in hits[0]


def test_each_cycle_is_reported_once_and_the_report_is_capped(tmp_path):
    """A cell naming itself twice was two findings, and the cap of five was
    only checked between starting cells: forty self-references made eighty."""
    book = Workbook()
    sheet = book.active
    for row in range(1, 41):
        sheet[f"A{row}"] = f"=A{row}+A{row}"
    path = tmp_path / "many.xlsx"
    book.save(path)
    hits = [b for b in inspect_workbook(path)["blocked"] if b.startswith("Circular reference")]
    assert len(hits) == 5 and len(set(hits)) == 5


def test_only_a_direct_argument_of_a_position_function_is_not_a_dependency():
    from openpyxl.formula.tokenizer import Tokenizer
    def deps(formula): return value_dependencies(Tokenizer(formula).items)
    assert deps("=IF(ROWS(A$6:A6)<=N,ROWS(A$6:A6),B1)") == ["N", "B1"]
    assert deps("=INDEX(C1:C9,ROW(A3))") == ["C1:C9"]
    # The inner function reads its range, whatever encloses it.
    assert deps("=ROWS(INDEX(D:D,E1):D9)") == ["D:D", "E1"]


def test_formula_cells_carry_the_value_the_file_saved():
    inspection = inspected()
    assert inspection["saved_values"] == "present"
    listed = {(c["sheet"], c["cell"]): c for c in inspection["workbook_evidence"]["cells"]}
    first_end = listed[("Fixed Leg", "C6")]
    assert first_end["type"] == "f" and first_end["value"].startswith("=IF(") and first_end["saved"] == "2027-04-12"
    assert listed[("Swap", "G7")]["saved"] == pytest.approx(WORKBOOK_NPV)
    # A summarised column says where its data stops.
    column = next(r for r in inspection["workbook_evidence"]["repeated_formulas"]
                  if r["sheet"] == "Fixed Leg" and r["range"] == "C6:C45")
    assert column["saved_values"] == {"non_blank": 10, "blank": 30, "first": {"cell": "C6", "value": "2027-04-12"},
                                      "last": {"cell": "C15", "value": "2031-10-12"}}


def test_a_workbook_nothing_ever_calculated_has_no_saved_values(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet["A1"] = 2
    sheet["A2"] = "=A1*2"
    path = tmp_path / "never.xlsx"
    book.save(path)
    inspection = inspect_workbook(path)
    assert inspection["saved_values"] == "absent"
    _, _, errors = extract_structured(inspection["workbook_evidence"],
                                      [{"path": "legs[0].rate", "sheet": "Sheet", "range": "A2"}],
                                      formulas=inspection["formulas"])
    assert len(errors) == 1 and "never been calculated" in errors[0]


# ---------------------------------------------------------------------------
# Reading ranges and spellings as the workbook holds them.
# ---------------------------------------------------------------------------

def test_a_formula_driven_column_is_read_whole_and_its_blank_tail_dropped():
    inspection = inspected()
    values, sources, errors = extract_structured(
        inspection["workbook_evidence"], [{"path": "legs[0].accrual_ends", "sheet": "Fixed Leg", "range": "C6:C45"}],
        "interest_rate_swap", inspection["formulas"])
    assert errors == []
    ends = values["legs"][0]["accrual_ends"]
    assert len(ends) == 10 and ends[0] == "2027-04-12" and ends[-1] == "2031-10-12"
    source = sources["legs[0].accrual_ends"]
    # The workbook computed it: recorded as derived, and never written over.
    assert source["status"] == "derived" and source["read_only"] is True and source["formula_cells"] == 40


def test_without_the_formula_list_a_summarised_column_is_still_refused():
    """The evidence lists three cells of forty; only the inspection's formula
    list knows the rest. Nothing is guessed from the three."""
    inspection = inspected()
    _, _, errors = extract_structured(inspection["workbook_evidence"],
                                      [{"path": "legs[0].accrual_ends", "sheet": "Fixed Leg", "range": "C6:C45"}])
    assert len(errors) == 1 and "Fixed Leg!C8 absent from inspected evidence" in errors[0]


def test_a_blank_between_two_values_is_a_hole_not_a_tail():
    with pytest.raises(ValueError, match="blank between"):
        decode_value("legs[0].schedule", [["2026-01-01"], [None], ["2026-07-01"]])
    assert decode_value("legs[0].schedule", [["2026-01-01"], ["2026-07-01"], [None], [None]]) == ["2026-01-01", "2026-07-01"]


@pytest.mark.parametrize("leaf,stored,registered", [
    ("day_count", "30/360", "Thirty360BondBasis"), ("day_count", "ACT/360", "Actual360"),
    ("day_count", "Act/365 (Fixed)", "Actual365Fixed"), ("payment_convention", "Modified Following", "ModifiedFollowing"),
    ("calendar", "None", "NullCalendar"), ("type", "Floating leg", "floating"), ("tenor", "3 months", "3M"),
    ("tenor", "Quarterly", "3M"), ("interpolation", "Linear on zero rates", "linear_zero"),
])
def test_a_usual_spelling_names_the_registered_convention(leaf, stored, registered):
    assert canonical_choice(leaf, stored) == registered
    assert decode_value(f"legs[0].{leaf}", [[stored]]) == registered


def test_a_spelling_that_names_a_different_convention_is_not_translated():
    # 30E/360 is not the bond basis; a bare denominator is not a day count.
    assert canonical_choice("day_count", "30E/360") == "30E/360"
    assert canonical_choice("day_count", 365) == 365


def test_one_position_cell_describes_both_legs():
    assert position_sides("Pay fixed / Receive floating") == {"fixed": True, "floating": False}
    assert position_sides("Receive fixed / Pay floating") == {"fixed": False, "floating": True}
    assert position_sides("Pays the fixed rate") == {"fixed": True, "floating": False}
    assert position_sides("pay") == {}
    # A leg-level cell still means what it always did.
    assert decode_value("legs[0].payer", [["receive"]]) is False
    assert decode_value("legs[0].payer", [["Pay fixed / Receive floating"]]) == "Pay fixed / Receive floating"
    with pytest.raises(ValueError, match="pay/receive"):
        decode_value("legs[0].payer", [["Long"]])


# ---------------------------------------------------------------------------
# From the workbook's representation to the pricer's.
# ---------------------------------------------------------------------------

def test_a_specification_already_in_the_pricers_vocabulary_is_left_alone():
    """Nothing is inferred, derived or assumed for a workbook that states everything."""
    done = complete("fixed_float_irs", make_swap_inputs(), {})
    assert done["assumptions"] == [] and done["issues"] == [] and done["resolved_curves"] == {}
    assert done["inputs"] == make_swap_inputs()


def test_stored_zero_rates_reproduce_the_workbooks_own_discount_factors():
    """The framework evaluates the stored curve itself, on the valuation's
    dates. It lands on the discount factors the workbook's formulas compute."""
    spec = submission()["specification"]
    curve = spec["inputs"]["discount_curve"]
    assert curve["interpolation"] == "log_linear_discount" and curve["dates"][0] == "2026-10-12" and curve["discount_factors"][0] == 1
    workbook = dict(zip(saved_cells("Floating Leg", [f"C{r}" for r in range(6, 26)]),
                        saved_cells("Floating Leg", [f"I{r}" for r in range(6, 26)])))
    framework = dict(zip(curve["dates"], curve["discount_factors"]))
    assert len(workbook) == 20
    for day, factor in workbook.items():
        assert framework[day.date().isoformat()] == pytest.approx(factor, rel=1e-13)
    described = spec["resolved_curves"]["discount_curve"]
    assert described["held_as"] == "zero rates against tenors in years" and described["evaluated_on"] == 21
    assert "Curve!A7:A16" in described["text"] and "linear in the zero rate" in described["text"]


def test_the_curve_cells_are_read_and_never_written_back():
    spec = submission()["specification"]
    for path in ("discount_curve.times", "discount_curve.zero_rates"):
        assert spec["provenance"][path]["read_only"] is True
    assert spec["provenance"]["discount_curve"]["covers_children"] is True


def notes():
    found, problems = [], []
    return found, problems, (lambda path, value, status, reason, **extra: found.append((path, value, status))), problems.append


def test_discount_factors_against_tenors_are_evaluated_log_linearly():
    found, problems, note, problem = notes()
    needed = ["2026-01-01", "2026-07-02", "2027-01-01"]
    curve, described = resolve_curve({"times": [0.5, 1.0], "discount_factors": [0.98, 0.95]}, "2026-01-01", needed,
                                     "discount_curve", note, problem, {})
    assert problems == [] and curve["dates"] == needed and curve["discount_factors"][0] == 1
    half = (date(2026, 7, 2) - date(2026, 1, 1)).days / 365
    assert curve["discount_factors"][1] == pytest.approx(math.exp(math.log(0.98) * half / 0.5))
    assert curve["discount_factors"][2] == pytest.approx(0.95)
    assert ("discount_curve.interpolation", "log_linear_discount", "assumed") in found
    assert described["held_as"] == "discount factors against tenors in years"


def test_a_flat_annually_compounded_rate_is_evaluated_not_refused():
    found, problems, note, problem = notes()
    curve, _ = resolve_curve({"rate": 0.05, "compounding": "annual", "day_count": "Actual365Fixed"}, "2026-01-01",
                             ["2026-01-01", "2027-01-01"], "discount_curve", note, problem, {})
    assert problems == [] and curve["discount_factors"][1] == pytest.approx(1 / 1.05)
    flat, _ = resolve_curve({"type": "flat_continuous", "rate": 0.05, "day_count": "Actual365Fixed"}, "2026-01-01",
                            ["2026-01-01", "2027-01-01"], "discount_curve", note, problem, {})
    assert flat == {"type": "flat_continuous", "rate": 0.05, "day_count": "Actual365Fixed"}


@pytest.mark.parametrize("curve,complaint", [
    ({"discount_factors": [1, 0.99]}, "without the dates or tenors"),
    ({"times": [0.5, 1.0]}, "without the discount factors or zero rates"),
    ({"times": [0.5, 1.0, 2.0], "zero_rates": [0.03, 0.04]}, "same length"),
    ({"times": [1.0, 0.5], "zero_rates": [0.03, 0.04]}, "must increase"),
    ({"times": [0.5], "discount_factors": [0.98]}, "ends before"),
])
def test_a_curve_that_cannot_be_evaluated_says_what_is_wrong_with_it(curve, complaint):
    found, problems, note, problem = notes()
    resolve_curve(curve, "2026-01-01", ["2026-01-01", "2027-06-01"], "discount_curve", note, problem, {})
    assert len(problems) == 1 and complaint in problems[0]


def test_a_dated_curve_starting_after_the_valuation_date_gains_its_first_node():
    found, problems, note, problem = notes()
    curve, described = resolve_curve({"dates": ["2026-04-01", "2026-07-01"], "discount_factors": [0.99, 0.98],
                                      "day_count": "Actual365Fixed", "interpolation": "log_linear_discount"},
                                     "2026-01-01", ["2026-01-01", "2026-04-01", "2026-07-01"], "discount_curve", note, problem, {})
    assert described is None and curve["dates"][0] == "2026-01-01" and curve["discount_factors"][0] == 1
    assert validate_curve(curve) == []


def validate_curve(curve):
    inputs = make_swap_inputs()
    inputs["valuation_date"] = inputs["settlement_date"] = curve["dates"][0]
    inputs["discount_curve"] = curve
    inputs["legs"][0]["schedule"] = inputs["legs"][1]["schedule"] = curve["dates"]
    inputs["legs"][1]["forward_curve"] = curve
    return validate_inputs("fixed_float_irs", inputs)


def test_a_schedule_is_built_from_however_the_workbook_lays_out_its_periods():
    assert schedule_tenor(["2026-01-31", "2026-04-30", "2026-07-31"]) == "3M"
    assert schedule_tenor(["2026-01-15", "2026-04-15", "2026-10-15"]) is None
    leg = {"type": "fixed", "rate": 0.05, "notional": 1e6, "payer": True, "day_count": "Actual360"}
    def built(**fields):
        return complete("fixed_leg_pv", {"valuation_date": "2026-01-15", "currency": "USD", "legs": [{**leg, **fields}]}, {})
    columns = built(accrual_starts=["2026-01-15", "2026-07-15"], accrual_ends=["2026-07-15", "2027-01-15"])
    assert columns["inputs"]["legs"][0]["schedule"] == ["2026-01-15", "2026-07-15", "2027-01-15"] and columns["issues"] == []
    start = built(start_date="2026-01-15", accrual_ends=["2026-07-15", "2027-01-15"])
    assert start["inputs"]["legs"][0]["schedule"] == ["2026-01-15", "2026-07-15", "2027-01-15"]
    prepended = built(start_date="2026-01-15", schedule=["2026-07-15", "2027-01-15"])
    assert prepended["inputs"]["legs"][0]["schedule"] == ["2026-01-15", "2026-07-15", "2027-01-15"]
    ends_only = built(accrual_ends=["2026-07-15", "2027-01-15"])
    assert "without the first accrual start" in ends_only["issues"][0]
    gap = built(accrual_starts=["2026-01-15", "2026-08-15"], accrual_ends=["2026-07-15", "2027-01-15"])
    assert "back-to-back" in gap["issues"][0]
    # The helper fields never reach the pricer.
    assert not set(columns["inputs"]["legs"][0]) & {"accrual_starts", "accrual_ends", "start_date"}


def test_a_silent_workbook_gets_the_neutral_conventions_each_one_recorded():
    spec = submission(decision(inferred_conventions=[]))["specification"]
    assert spec["input_issues"] == []
    fixed, floating = spec["inputs"]["legs"]
    assert (fixed["type"], floating["type"]) == ("fixed", "floating")
    assert (fixed["payer"], floating["payer"]) == (True, False)
    assert fixed["day_count"] == "Thirty360BondBasis" and floating["day_count"] == "Actual360"
    assert floating["tenor"] == "3M" and floating["fixing_days"] == 0 and floating["fixings"] == {} and floating["gearing"] == 1
    assert floating["spread"] == 0 and floating["forward_curve"] == spec["inputs"]["discount_curve"]
    assert spec["inputs"]["settlement_date"] == "2026-10-12" and spec["inputs"]["include_settlement_date_flows"] is False
    by_path = {a["path"]: a for a in spec["assumptions"]}
    assert by_path["legs[0].calendar"]["status"] == "assumed" and by_path["legs[1].fixings"]["status"] == "assumed"
    assert by_path["legs[1].type"]["status"] == "derived" and by_path["legs[1].tenor"]["status"] == "derived"
    assert by_path["legs[1].forward_curve"]["status"] == "assumed"
    assert by_path["output.sign_convention"]["status"] == "assumed"
    assert spec["output_measure"] == {"currency": "USD", "unit": "currency", "quotation_basis": "npv",
                                      "sign_convention": "receive_minus_pay"}
    # Every one of them has a reason a reviewer can read.
    assert all(a["reason"] and a["status"] in ("inferred", "derived", "assumed") for a in spec["assumptions"])


def test_a_stated_convention_is_never_overridden_by_a_default():
    inputs = make_swap_inputs()
    inputs["legs"][1]["calendar"] = "TARGET"
    done = complete("fixed_float_irs", inputs, {}, [{"path": "legs[1].calendar", "value": "NullCalendar",
                                                     "reason": "x", "sheet": "S", "cell": "A1"}])
    assert done["inputs"]["legs"][1]["calendar"] == "TARGET" and done["assumptions"] == []


# ---------------------------------------------------------------------------
# What an agent may and may not state without a cell.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path,value,expected", [
    ("legs[0].type", "Fixed", "fixed"), ("legs[1].day_count", "ACT/360", "Actual360"), ("legs[1].fixings", "{}", {}),
    ("legs[1].gearing", "1", 1), ("legs[1].payer", "receive", False), ("discount_curve.interpolation", "linear_zero", "linear_zero"),
    ("day_count", "Actual365Fixed", "Actual365Fixed"), ("dividend_yield", "0", 0.0), ("legs[1].tenor", "6 months", "6M"),
])
def test_conventions_the_formulas_establish_can_be_stated(path, value, expected):
    assert convention_path(path, "interest_rate_swap") and coerce_convention(path, value) == expected


@pytest.mark.parametrize("path,value", [
    ("legs[0].rate", "0.05"), ("legs[0].notional", "1000000"), ("legs[0].schedule", "2026-01-01"),
    ("discount_curve.discount_factors", "0.99"), ("valuation_date", "2026-01-01"), ("currency", "USD"), ("strike", "100"),
])
def test_a_number_the_trade_is_priced_from_cannot_be_stated(path, value):
    assert not convention_path(path, "interest_rate_swap")


@pytest.mark.parametrize("path,value,complaint", [
    ("legs[1].spread", "0.0025", "any other value must be stored"), ("legs[1].fixings", '{"2026-01-01": 0.05}', "only be stated as empty"),
    ("legs[0].day_count", "360", "expected"), ("legs[1].tenor", "soon", "tenor"), ("dividend_yield", "0.02", "must be stored"),
])
def test_a_convention_outside_its_vocabulary_is_refused_with_the_reason(path, value, complaint):
    with pytest.raises(ValueError, match=complaint):
        coerce_convention(path, value)


def test_an_unacceptable_convention_is_dropped_and_the_identification_stands():
    stated = [{"path": "legs[0].rate", "value": "0.05", "reason": "made up", "sheet": "Swap", "cell": "G7"},
              {"path": "legs[0].calendar", "value": "Mars", "reason": "no", "sheet": "Swap", "cell": "G7"},
              {"path": "legs[0].type", "value": "fixed", "reason": "coupon", "sheet": "Nowhere", "cell": "Z99"},
              {"path": "legs[1].type", "value": "floating", "reason": "forward from DF ratio", "sheet": "Floating Leg", "cell": "J6"}]
    _, valid = checked(decision(inferred_conventions=stated))
    assert valid["status"] == "identified"
    assert valid["inferred_conventions"] == [{"path": "legs[1].type", "value": "floating", "reason": "forward from DF ratio",
                                              "sheet": "Floating Leg", "cell": "J6"}]
    rejected = " | ".join(valid["rejected_mappings"])
    assert "must be mapped to a cell" in rejected and "expected NullCalendar" in rejected and "not in the evidence" in rejected


CURVE_NOTE = ("Zero rates below are illustrative placeholders, not market data. Replace them with your own curve. "
              "Continuously compounded, ACT/365. Tenors must stay in ascending order.")


def test_a_note_is_not_a_convention_cell_but_an_unknown_name_still_blocks_by_name():
    with pytest.raises(ValueError, match="holds a note"):
        decode_value("discount_curve.day_count", [[CURVE_NOTE]])
    # A short name the pricer does not know is kept as stated, and named where it blocks.
    assert decode_value("discount_curve.day_count", [["30E/360"]]) == "30E/360"
    problems = []
    resolve_curve({"times": [0.5, 1.0], "zero_rates": [0.03, 0.031], "day_count": "30E/360"}, "2026-01-15",
                  ["2026-01-15", "2026-07-15"], "discount_curve", lambda *a, **k: None, problems.append, {})
    assert problems == ["discount_curve.day_count: '30E/360' is not a day count the framework knows "
                        "(Actual365Fixed, Actual360, Thirty360BondBasis); the curve is left as the workbook holds it"]


def test_a_curve_day_count_mapped_to_the_sheet_note_no_longer_blocks_the_valuation():
    """Run 455d0133 (2026-10-12): the agent mapped both curves' day_count to
    Curve!A2, the sheet's note. The sentence was taken as the day count, the
    curve was never evaluated, and six symptoms blocked all fifteen numerical
    tests. The mapping is refused, the curve is measured on the neutral
    Actual/365 (Fixed) - which is what the note says - and the workbook
    reprices to its own figure."""
    mapped = decision()["structured_mappings"] + [
        {"path": "discount_curve.day_count", "sheet": "Curve", "range": "A2"},
        {"path": "legs[1].forward_curve.times", "sheet": "Curve", "range": "A7:A16"},
        {"path": "legs[1].forward_curve.zero_rates", "sheet": "Curve", "range": "C7:C16"},
        {"path": "legs[1].forward_curve.day_count", "sheet": "Curve", "range": "A2"}]
    sub = submission(decision(structured_mappings=mapped))
    refused = [r for r in sub["inference"]["decision"]["rejected_mappings"] if r.startswith("Curve!A2 as ")]
    assert len(refused) == 2 and all("holds a note" in r for r in refused)
    spec = sub["specification"]
    assert spec["input_issues"] == []
    assert spec["inputs"]["discount_curve"]["day_count"] == "Actual365Fixed"
    execute, _ = recalculation(sub)
    assert run(sub, execute)["outputs"]["base"]["value"] == pytest.approx(WORKBOOK_NPV, abs=1e-6)


def test_a_decision_from_before_conventions_existed_is_still_valid():
    old = decision()
    del old["inferred_conventions"]
    for mapping in old["input_mappings"]: del mapping["unit"]
    _, valid = checked(old)
    assert valid["inferred_conventions"] == [] and len(valid["input_mappings"]) == 2


def test_a_scalar_the_workbook_computes_is_read_as_derived():
    """Swap!C11 is =EDATE(EffDate,12*Tenor): the maturity date is the
    workbook's calculation, taken as saved and never written over."""
    dec = decision(input_mappings=[*decision()["input_mappings"],
                                   {"parameter": "settlement_date", "sheet": "Swap", "cell": "C9", "unit": "as_stored"},
                                   {"parameter": "expiry_date", "sheet": "Swap", "cell": "C11", "unit": "as_stored"}])
    sub = submission(dec)
    maturity = sub["suggested_inputs"]["expiry_date"]
    assert maturity["value"] == "2031-10-12" and maturity["derived"] is True and maturity["formula"].startswith("=EDATE")
    assert sub["suggested_inputs"]["settlement_date"]["value"] == "2026-10-12"
    assert sub["specification"]["provenance"]["settlement_date"]["status"] == "supplied"


def test_a_cell_held_in_percent_is_converted_and_knows_its_way_back(tmp_path):
    book = Workbook()
    sheet = book.active
    for row, (label, value) in enumerate([("Spot", 100), ("Strike", 100), ("Vol (%)", 20), ("Rate (%)", 5), ("Div", 0),
                                          ("Valuation", date(2026, 1, 1)), ("Expiry", date(2027, 1, 1)), ("Ccy", "USD")], 1):
        sheet.cell(row, 1, label); sheet.cell(row, 2, value)
    sheet["B10"] = "=B1*NORM.S.DIST((LN(B1/B2)+(B4/100+(B3/100)^2/2))/(B3/100),TRUE)-B2*EXP(-B4/100)*NORM.S.DIST(0,TRUE)"
    path = tmp_path / "percent.xlsx"
    book.save(path)
    inspection = inspect_workbook(path)
    mapped = [("spot", "B1", "as_stored"), ("strike", "B2", "as_stored"), ("volatility", "B3", "percent"),
              ("risk_free_rate", "B4", "percent"), ("dividend_yield", "B5", "as_stored"), ("valuation_date", "B6", "as_stored"),
              ("expiry_date", "B7", "as_stored"), ("currency", "B8", "as_stored")]
    dec = {"status": "identified", "adapter": "black_scholes_merton", "candidate_adapters": ["black_scholes_merton"],
           "model_name": "Black-Scholes-Merton", "explanation": "Closed form.", "missing_information": [],
           "evidence": [{"sheet": "Sheet", "cell": "B10", "observation": "price"}, {"sheet": "Sheet", "cell": "B1", "observation": "spot"}],
           "input_mappings": [{"parameter": p, "sheet": "Sheet", "cell": c, "unit": u} for p, c, u in mapped],
           "output_mappings": [{"measure": "value", "sheet": "Sheet", "cell": "B10"}], "structured_mappings": [],
           "inferred_conventions": [{"path": "day_count", "value": "Actual365Fixed", "reason": "T in years", "sheet": "Sheet", "cell": "B10"},
                                    {"path": "option_type", "value": "Call", "reason": "S N(d1) - K D N(d2)", "sheet": "Sheet", "cell": "B10"}]}
    valid = wi.validate_decision(dec, wi.make_request(inspection), inspection["formulas"])
    sub = wi.apply_inference(inspection, {"method": "test_double", "decision": valid})
    inputs = sub["specification"]["inputs"]
    assert inputs["volatility"] == 0.2 and inputs["risk_free_rate"] == 0.05 and inputs["day_count"] == "Actual365Fixed"
    assert inputs["option_type"] == "call"
    assert sub["specification"]["input_issues"] == []
    assert sub["suggested_inputs"]["volatility"]["scale"] == pytest.approx(0.01)
    # A percentage nobody declared is still refused, never rescaled.
    undeclared = dict(dec, input_mappings=[{**m, "unit": "as_stored"} for m in dec["input_mappings"]])
    valid = wi.validate_decision(undeclared, wi.make_request(inspection), inspection["formulas"])
    blocked = wi.apply_inference(inspection, {"method": "test_double", "decision": valid})
    assert any("looks like a percentage" in issue for issue in blocked["specification"]["input_issues"])


# ---------------------------------------------------------------------------
# The whole run.
# ---------------------------------------------------------------------------

def test_the_workbook_is_ready_to_price_as_it_stands():
    sub = submission()
    assert sub["state"] == "identified" and sub["pricing_readiness"] == "ready" and sub["pricing_blockers"] == []
    assert sub["inference"]["decision"]["rejected_mappings"] == []
    assert validate_inputs("fixed_float_irs", sub["specification"]["inputs"]) == []


def run(sub, execute_excel=None, writable=None):
    from model_validation import run_validation
    if writable is None:
        writable = {v["path"] for v in sub["specification"]["provenance"].values() if v.get("path") and not v.get("read_only")}
    return run_validation(sub, execute_excel=execute_excel, excel_writable=writable)


def by_id(validation):
    return {t["id"]: t for t in validation["tests"]}


def recalculation(sub, *, value=WORKBOOK_NPV, stale=None):
    """The Excel worker's answer: the output, and the formula-driven inputs read back."""
    from model_validation import saved_inputs
    calls = []
    def execute(inputs):
        calls.append(inputs)
        ranges = {}
        for path, source in saved_inputs(sub["specification"]).items():
            held = source["value"] if isinstance(source["value"], list) else [source["value"]]
            ranges[path] = [[v] for v in held] + [[None]] * 3
        if stale: ranges[stale][0][0] = 0.5 if isinstance(ranges[stale][0][0], float) else "1999-01-01"
        scale = inputs["legs"][0]["notional"] / 100_000_000
        return {"value": value * scale, "ranges": ranges}
    return execute, calls


def test_the_framework_reprices_the_workbook_to_its_own_figure():
    """QuantLib, the independent arithmetic and every coupon agree with the
    number the workbook computes, from inputs nobody re-keyed."""
    sub = submission()
    execute, calls = recalculation(sub)
    validation = run(sub, execute)
    tests = by_id(validation)
    assert validation["outputs"]["base"]["value"] == pytest.approx(WORKBOOK_NPV, abs=1e-6)
    assert validation["counts"].get("failed") is None and validation["counts"].get("blocked") is None
    for name in ("base_valuation", "independent_repricing", "workbook_recalculation", "workbook_notional_scaling",
                 "derived_inputs", "net_pv_reconciliation", "par_rate", "leg_1_coupon_19"):
        assert tests[name]["status"] == "passed", (name, tests[name])
    # The scenario doubled the one notional cell the workbook has.
    assert len(calls) == 2 and calls[1]["legs"][0]["notional"] == 200_000_000
    assert "ranges" not in validation["outputs"]["workbook"]


def test_what_no_cell_holds_is_listed_for_the_reviewer_and_blocks_nothing():
    sub = submission()
    validation = run(sub, recalculation(sub)[0])
    unstated = by_id(validation)["unstated_conventions"]
    assert unstated["status"] == "unassessed" and validation["state"] == "partial"
    listed = {c["path"]: c["status"] for c in unstated["evidence"]["conventions"]}
    assert listed["legs[0].type"] == "inferred" and listed["legs[1].calendar"] == "assumed"
    # Worked out from mapped cells is not a convention to confirm.
    assert "legs[0].schedule" not in listed
    assert "read from the workbook" in unstated["reason"] and "neutral convention" in unstated["reason"]


def test_a_rate_fixing_on_the_valuation_date_is_projected_and_said_so():
    sub = submission()
    fixing = by_id(run(sub, recalculation(sub)[0]))["valuation_date_fixing"]
    assert fixing["status"] == "unassessed" and fixing["actual"] == ["leg 2, period paid 2027-01-12"]


def test_saved_values_that_excel_does_not_reproduce_fail_by_name():
    sub = submission()
    derived = by_id(run(sub, recalculation(sub, stale="legs[0].accrual_ends")[0]))["derived_inputs"]
    assert derived["status"] == "failed" and "legs[0].accrual_ends" in derived["reason"] and "recalculate and save" in derived["reason"]


def test_without_excel_the_saved_values_stand_unconfirmed_not_failed():
    from workbook_execution import ExcelUnavailable
    sub = submission()
    def no_excel(inputs): raise ExcelUnavailable("Excel is not installed")
    tests = by_id(run(sub, no_excel))
    assert tests["workbook_recalculation"]["status"] == "blocked"
    assert tests["derived_inputs"]["status"] == "unassessed" and "Excel was unavailable" in tests["derived_inputs"]["reason"]
    assert tests["independent_repricing"]["status"] == "passed"


def test_a_convention_the_workbook_does_not_share_shows_in_the_comparison():
    """Discount factors against tenors with no interpolation stated are taken
    log-linearly; the workbook interpolates the zero rate. The run completes
    and the difference is a failed comparison, not a silent agreement."""
    mappings = [m for m in decision()["structured_mappings"] if not m["path"].startswith("discount_curve")] + [
        {"path": "discount_curve.times", "sheet": "Curve", "range": "A7:A16"},
        {"path": "discount_curve.discount_factors", "sheet": "Curve", "range": "D7:D16"}]
    sub = submission(decision(structured_mappings=mappings, inferred_conventions=[]))
    assert sub["pricing_readiness"] == "ready"
    validation = run(sub, recalculation(sub)[0])
    tests = by_id(validation)
    assert tests["independent_repricing"]["status"] == "passed"
    assert tests["workbook_recalculation"]["status"] == "failed"
    assert abs(validation["outputs"]["base"]["value"] - WORKBOOK_NPV) > 1000
    stated = {c["path"] for c in tests["unstated_conventions"]["evidence"]["conventions"]}
    assert "discount_curve.interpolation" in stated


def test_the_dated_discount_factors_beside_a_leg_price_it_with_nothing_inferred():
    mappings = [m for m in decision()["structured_mappings"]
                if not m["path"].startswith("discount_curve") and "accrual" not in m["path"]] + [
        {"path": "discount_curve.dates", "sheet": "Floating Leg", "range": "C5:C45"},
        {"path": "discount_curve.discount_factors", "sheet": "Floating Leg", "range": "I5:I45"},
        {"path": "legs[0].schedule", "sheet": "Fixed Leg", "range": "C5:C45"},
        {"path": "legs[1].schedule", "sheet": "Floating Leg", "range": "C5:C45"}]
    sub = submission(decision(structured_mappings=mappings, inferred_conventions=[]))
    validation = run(sub, recalculation(sub)[0])
    assert validation["outputs"]["base"]["value"] == pytest.approx(WORKBOOK_NPV, abs=1e-6)
    assert by_id(validation)["workbook_recalculation"]["status"] == "passed"
    # Every date the valuation uses is a node, so nothing was interpolated.
    reason = next(a["reason"] for a in sub["specification"]["assumptions"] if a["path"] == "discount_curve.interpolation")
    assert "every date the valuation uses is a curve node" in reason


def test_a_mapping_the_framework_cannot_price_from_blocks_with_a_plain_reason():
    """As the agent mapped the logged run: discount factors with no node axis.
    That cannot be priced, and the first thing said is what to map."""
    mappings = [m for m in decision()["structured_mappings"] if not m["path"].startswith("discount_curve")] + [
        {"path": "discount_curve.discount_factors", "sheet": "Curve", "range": "D7:D16"}]
    sub = submission(decision(structured_mappings=mappings, inferred_conventions=[]))
    assert sub["pricing_readiness"] == "blocked"
    assert "without the dates or tenors they belong to" in sub["pricing_blockers"][0]
    validation = run(sub)
    assert by_id(validation)["base_valuation"]["status"] == "blocked"
    assert by_id(validation)["derived_inputs"]["status"] == "unassessed"


def test_a_scenario_never_writes_over_a_formula_or_a_translated_cell():
    sub = submission()
    spec = sub["specification"]
    binding = {"structured_cells": [{k: v[k] for k in ("path", "sheet", "range", "read_only") if k in v}
                                    for v in spec["provenance"].values() if v.get("path")]}
    saved = load_workbook(FIXTURE, data_only=True)
    def original(mapping):
        from openpyxl.utils.cell import range_boundaries
        left, top, right, bottom = range_boundaries(mapping["range"])
        return [[saved[mapping["sheet"]].cell(r, c).value for c in range(left, right + 1)] for r in range(top, bottom + 1)]
    assert structured_writes(binding, spec["inputs"], original) == {}
    doubled = {**spec["inputs"], "legs": [{**leg, "notional": 2 * leg["notional"]} for leg in spec["inputs"]["legs"]]}
    assert structured_writes(binding, doubled, original) == {("Swap", 7, 3): 200_000_000}
    writable = {m["path"] for m in binding["structured_cells"] if not m.get("read_only")}
    assert writable == {"legs[0].notional", "legs[1].notional", "legs[0].rate"}
    saved.close()


def test_a_notional_the_framework_cannot_overwrite_skips_the_scaling_scenario():
    sub = submission()
    execute, calls = recalculation(sub)
    scaling = by_id(run(sub, execute, writable=set()))["workbook_notional_scaling"]
    assert scaling["status"] == "not_applicable" and len(calls) == 1


def test_the_analysis_job_carries_the_run_end_to_end(tmp_path, monkeypatch):
    """Upload to report: the binding marks what is read-only, the worker is
    asked to read the formula-driven inputs back, and the report says where
    every input came from."""
    import analysis_report
    import report_templates
    import workflow_service as ws
    from workbench_store import now

    def inference(inspection, store):
        return {"method": "test_double",
                "decision": wi.validate_decision(decision(), wi.make_request(inspection), inspection["formulas"])}
    flow = ws.Workflow(tmp_path / "workflow.sqlite", tmp_path / "artifacts", inference=inference)
    sub = flow.upload("interest_rate_swap.xlsx", base64.b64encode(FIXTURE.read_bytes()).decode())
    assert sub["state"] == "identified" and sub["blocked"] == []
    seen = []
    def fake_excel(path, binding, inputs, timeout=120, *, errors_as_values=False, read_ranges=None):
        seen.append((binding, read_ranges))
        book = load_workbook(path, data_only=True)
        from openpyxl.utils.cell import range_boundaries
        ranges = {}
        for key, wanted in (read_ranges or {}).items():
            left, top, right, bottom = range_boundaries(wanted["range"])
            ranges[key] = [[(v.date().isoformat() if hasattr(v, "date") else v) or None
                            for v in (book[wanted["sheet"]].cell(r, c).value for c in range(left, right + 1))]
                           for r in range(top, bottom + 1)]
        # A correct workbook: it gives what the inputs written into it price to,
        # so every scenario that can be written into it agrees with the framework.
        from independent_valuation import independent_value
        priced = independent_value("fixed_float_irs", {k: v for k, v in inputs.items() if "[" not in k})["value"]
        return {"value": priced, "ranges": ranges}
    monkeypatch.setattr(ws, "execute_workbook", fake_excel)
    monkeypatch.setattr(report_templates, "export_pdf", lambda snapshot, target, logo_uri=None: Path(target).write_bytes(b"%PDF"))
    job = flow.store.put("job", {"state": "queued", "mode": "analysis", "submission_id": sub["id"], "reviewed_by": None,
                                 "artifact_dir": str(tmp_path / "analysis"), "created_at": now(), "events": [],
                                 "deadline_seconds": 900})
    ws.execute_analysis_job(flow.store, job["id"])
    finished = flow.store.get("job", job["id"])
    assert finished["state"] == "completed" and finished["validation_state"] == "partial" and finished["audit_error"] is None
    validation = flow.store.get("pricing_run", finished["run_id"])["validation"]
    # The third unassessed test is the reading check, which had no Excel at upload;
    # the fourth says which scenarios could not be run in the workbook: its curve
    # is held as zero rates and its position is translated on the way in. The
    # spread, held in basis points, is written back in basis points and passes.
    # The workbook maps only its value, so it had no sensitivity of its own to
    # compare; not applicable, and no gap.
    assert validation["counts"] == {"passed": 63, "unassessed": 4, "not_applicable": 1}
    coverage = next(t for t in validation["tests"] if t["id"] == "workbook_scenario_coverage")
    assert coverage["status"] == "unassessed" and "zero rates" in coverage["reason"]
    assert next(t for t in validation["tests"] if t["id"] == "workbook_spread_sensitivity")["status"] == "passed"
    spread_call = next(b for b, _ in seen if "legs[1].spread_bp" in b["input_cells"])
    assert spread_call["input_cells"]["legs[1].spread_bp"]["scale"] == 1e-4
    assert next(t for t in validation["tests"] if t["id"] == "reading_rebuild")["status"] == "unassessed"
    binding, read = seen[0]
    marked = {m["path"]: bool(m.get("read_only")) for m in binding["structured_cells"]}
    assert marked["legs[0].accrual_ends"] and marked["discount_curve.zero_rates"] and not marked["legs[0].notional"]
    assert set(read) == {"discount_curve.zero_rates", "legs[0].accrual_starts", "legs[0].accrual_ends",
                         "legs[1].accrual_starts", "legs[1].accrual_ends"}
    report = flow.store.get("report", finished["report_id"])
    rows = {r["parameter"]: r for r in report["documentation"]["inputs"]}
    assert rows["legs[0].notional"]["status"] == "supplied" and rows["legs[0].notional"]["source"] == "Swap!C7"
    assert rows["legs[0].calendar"]["status"] == "assumed" and rows["discount_curve.discount_factors"]["status"] == "derived"
    assert "zero rates against tenors" in rows["discount_curve.dates"]["source"]
    html = analysis_report.render(report)
    assert "Inputs not held in a stored cell" in html and "Neutral default" in html
    item = next(i for i in flow.thread(sub["id"])["items"] if i.get("kind") == "identification")
    assert item["blockers"] == [] and any(a["path"] == "legs[1].fixings" for a in item["as_built"])


# ---------------------------------------------------------------------------
# A fixing dated on the valuation date.
# ---------------------------------------------------------------------------

def spot_start_swap(**leg):
    inputs = make_swap_inputs()
    inputs["settlement_date"] = inputs["valuation_date"]
    schedule = ["2026-09-23", "2026-12-23", "2027-03-23", "2027-06-23"]
    for item in inputs["legs"]:
        item["schedule"] = schedule
    inputs["legs"][1].update(fixing_days=0, **leg)
    return inputs


def test_a_valuation_date_fixing_is_projected_when_none_is_supplied():
    from independent_valuation import swap_value
    from pricing_engine import price
    inputs = spot_start_swap()
    framework, independent = price({"adapter": "fixed_float_irs", "inputs": inputs}), swap_value(inputs)
    assert framework["value"] == pytest.approx(independent["value"], abs=1e-6)
    first = independent["legs"][1]["cashflows"][0]
    assert first["fixing_date"] == "2026-09-23" and "valuation-date fixing not supplied" in first["index_source"]


def test_a_supplied_valuation_date_fixing_is_used():
    from independent_valuation import swap_value
    from pricing_engine import price
    projected = swap_value(spot_start_swap())
    inputs = spot_start_swap(fixings={"2026-09-23": 0.09})
    framework, independent = price({"adapter": "fixed_float_irs", "inputs": inputs}), swap_value(inputs)
    assert framework["value"] == pytest.approx(independent["value"], abs=1e-6)
    first = independent["legs"][1]["cashflows"][0]
    assert first["index_source"] == "historical fixing" and first["rate"] == pytest.approx(0.09 + 0.0005)
    assert independent["value"] != pytest.approx(projected["value"], abs=1)


def test_a_fixing_before_the_valuation_date_is_still_required():
    from independent_valuation import swap_value
    from pricing_engine import price
    inputs = spot_start_swap()
    inputs["legs"][1]["fixing_days"] = 2
    with pytest.raises(ValueError, match="[Ff]ixing"):
        swap_value(inputs)
    with pytest.raises(ValueError, match="[Ff]ixing"):
        price({"adapter": "fixed_float_irs", "inputs": inputs})


# ---------------------------------------------------------------------------
# A decision a model actually produced from the identification instructions.
# ---------------------------------------------------------------------------

def recorded_decision():
    """Written by a Claude model given the system prompt, the lessons and this
    fixture's evidence - not tidied afterwards. It maps the swap's position
    cell as the output's sign convention and one cell as both the valuation
    and the settlement date, which is how the two cases below were found."""
    import json
    return json.loads((FIXTURE.parent / "as_built_swap_decision.json").read_text(encoding="utf-8"))


def test_a_models_own_reading_of_the_workbook_prices_and_reconciles():
    inspection, valid = checked(recorded_decision())
    assert valid["rejected_mappings"] == [] and len(valid["inferred_conventions"]) == 15
    sub = wi.apply_inference(inspection, {"method": "test_double", "decision": valid})
    assert sub["state"] == "identified" and sub["pricing_blockers"] == []
    execute, _ = recalculation(sub)
    validation = run(sub, execute)
    assert validation["outputs"]["base"]["value"] == pytest.approx(WORKBOOK_NPV, abs=1e-6)
    assert validation["counts"] == {"passed": 62, "unassessed": 2, "not_applicable": 1}


def test_a_position_cell_mapped_as_the_sign_convention_is_read_as_one():
    """"Pay fixed / Receive floating" is not the word receive_minus_pay, and
    the comparison used to be withheld over it. The legs take their direction
    from that cell, so valued from that side the output is exactly that."""
    spec = submission(recorded_decision())["specification"]
    assert spec["output_measure"]["sign_convention"] == "receive_minus_pay"
    note = next(a for a in spec["assumptions"] if a["path"] == "output.sign_convention")
    assert note["status"] == "derived" and "Pay fixed / Receive floating" in note["reason"]


def test_one_cell_mapped_to_two_inputs_is_written_once():
    sub = submission(recorded_decision())
    settlement = sub["suggested_inputs"]["settlement_date"]
    assert settlement["value"] == "2026-10-12" and settlement["derived"] is True and "valuation_date" in settlement["reason"]
    assert not sub["suggested_inputs"]["valuation_date"].get("derived")
    assert sub["specification"]["inputs"]["settlement_date"] == "2026-10-12"


def test_outputs_quoted_differently_say_how_they_differ():
    sub = submission()
    sub["specification"]["output_measure"]["quotation_basis"] = "per_contract"
    blocked = by_id(run(sub, recalculation(sub)[0]))["workbook_recalculation"]
    assert blocked["status"] == "blocked"
    assert "quotation_basis: the workbook's output is per_contract, the framework's is npv" in blocked["reason"]


def test_an_output_quoted_from_the_other_side_is_compared_from_that_side():
    """Pay minus receive is the framework's value times -1: compared, not withheld.
    A workbook that says so and gives receive minus pay contradicts its own
    statement: one blocked finding, not a failure under every scenario."""
    sub = submission()
    sub["specification"]["output_measure"]["sign_convention"] = "pay_minus_receive"
    right = by_id(run(sub, recalculation(sub, value=-WORKBOOK_NPV)[0]))["workbook_recalculation"]
    assert right["status"] == "passed" and right["evidence"]["quotation_factor"] == -1
    assert "the framework's value times -1" in right["reason"]
    wrong = by_id(run(sub, recalculation(sub)[0]))["workbook_recalculation"]
    assert wrong["status"] == "blocked" and wrong["evidence"]["contradicted"].startswith("sign_convention")


@pytest.mark.parametrize("held,expected", [("NPV", "npv"), ("Receive minus pay", "receive_minus_pay"), ("per unit", "per_unit")])
def test_a_spelling_of_the_models_own_quotation_is_that_quotation(held, expected):
    from workbook_conventions import output_measure
    field = "sign_convention" if "pay" in held.lower() else "quotation_basis"
    measure, _ = output_measure("fixed_float_irs", {field: held}, "USD")
    assert measure[field] == expected


# ---------------------------------------------------------------------------
# The real thing, where Excel is installed.
# ---------------------------------------------------------------------------

@pytest.mark.excel
def test_excel_recalculates_the_workbook_and_confirms_what_was_read(tmp_path):
    """The COM path end to end: nothing is written to a formula cell, the
    output is the workbook's own, and the formula-driven inputs Excel reads
    back are the values the file saved."""
    pytest.importorskip("win32com.client")
    from model_validation import derived_inputs_test, saved_inputs
    from workbook_execution import execute_workbook
    sub = submission()
    spec = sub["specification"]
    binding = {"adapter": spec["adapter"], "workbook_sha256": sub["workbook_sha256"],
               "input_cells": {k: {"sheet": v["sheet"], "cell": v["cell"], "scale": v.get("scale", 1)}
                               for k, v in sub["suggested_inputs"].items()
                               if k in spec["inputs"] and v.get("sheet") and not v.get("derived")},
               "structured_cells": [{k: v[k] for k in ("path", "sheet", "range", "read_only") if k in v}
                                    for v in spec["provenance"].values() if v.get("path")],
               "output_cells": spec["outputs"], "conventions": spec["inputs"], "output_measure": spec["output_measure"]}
    read = {path: {"sheet": s["sheet"], "range": s.get("range") or s.get("cell")} for path, s in saved_inputs(spec).items()}
    result = execute_workbook(FIXTURE, binding, spec["inputs"], read_ranges=read)
    assert result["value"] == pytest.approx(WORKBOOK_NPV, abs=1e-6)
    assert derived_inputs_test(spec, result["ranges"])["status"] == "passed"
    doubled = {**spec["inputs"], "legs": [{**leg, "notional": 2 * leg["notional"]} for leg in spec["inputs"]["legs"]]}
    assert execute_workbook(FIXTURE, binding, doubled)["value"] == pytest.approx(2 * WORKBOOK_NPV, abs=1e-5)
