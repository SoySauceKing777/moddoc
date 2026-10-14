"""The audit workbook: a validation run an auditor can trace in Excel.

Each model-validation report comes with a workbook that rebuilds the
framework's value in live formulas from the inputs it read, each named with
the cell it came from. The rebuild must be the same calculation - it is
checked against QuantLib when Excel is available - and it must be honest
where nothing can be rebuilt: a recipe with no closed form, a run that was
never priced, a lattice too large to lay out.
"""
from __future__ import annotations

import math

import pytest
from openpyxl import load_workbook

import audit_workbook as aw
from independent_valuation import independent_value
from model_validation import POLICY
from pricing_engine import price
from workbook_execution import inspect_workbook
from workbook_specification import flatten_inputs


def snapshot(adapter, inputs, *, cases=None, priced=True):
    """A model-validation report as the analysis job freezes it, priced for real."""
    base = price({"adapter": adapter, "inputs": inputs}) if priced else {}
    independent = independent_value(adapter, inputs)["value"] if priced else None
    tests = [{"id": "base_valuation", "category": "static", "status": "passed" if priced else "blocked",
              "expected": "Finite model valuation", "actual": base.get("value"), "reason": "" if priced else "Missing input: x",
              "evidence": {}},
             {"id": "independent_repricing", "category": "independent_pricing", "status": "passed" if priced else "blocked",
              "expected": independent, "actual": base.get("value"), "reason": "",
              "evidence": {"absolute_difference": 0.0}}]
    tests += cases or []
    return {"id": "r" * 32, "template": "model_validation", "created_at": "2026-10-11T00:00:00+00:00",
            "documentation": {"title": "Test model", "scope": adapter, "output_measure": {"quotation_basis": "npv"},
                              "inputs": [{"parameter": path, "value": value, "unit": "u", "source": f"Sheet!B{n}"}
                                         for n, (path, value) in enumerate(flatten_inputs(inputs).items(), 2)],
                              "implementation": [{"file": "pricing_engine.py", "sha256": "0" * 64}],
                              "workbook_sha256": "a" * 64, "governance": {}},
            "run": {"id": "run1", "adapter": adapter, "inputs": inputs,
                    "validation": {"state": "completed" if priced else "partial", "tests": tests,
                                   "counts": {"passed": len(tests)}, "numerical_policy": POLICY,
                                   "outputs": {"base": base} if priced else {}, "scenarios": {}}},
            "submission": {"original_name": "w.xlsx", "identity_basis": "established"}}


BSM = {"valuation_date": "2026-01-02", "currency": "ZAR", "day_count": "Actual365Fixed", "expiry_date": "2026-09-18",
       "spot": 48.3, "strike": 50.0, "volatility": 0.27, "risk_free_rate": 0.071, "dividend_yield": 0.025, "option_type": "call"}
GK = {"valuation_date": "2026-01-02", "currency": "ZAR", "day_count": "Actual360", "expiry_date": "2026-09-30",
      "delivery_date": "2026-10-02", "spot": 18.25, "strike": 18.8, "volatility": 0.14,
      "domestic_discount_factor": 0.9312, "foreign_discount_factor": 0.9581, "option_type": "put"}
FORWARD = {"valuation_date": "2026-09-28", "currency": "USD", "day_count": "Actual360", "expiry_date": "2027-09-28",
           "delivery_date": "2027-09-30", "forward": 102.5, "strike": 105.0, "volatility": 0.28, "discount_factor": 0.954,
           "option_type": "put"}


def _curve(asof, dates, rate):
    from datetime import date
    nodes = [asof, *dates]
    t = lambda d: (date.fromisoformat(d) - date.fromisoformat(asof)).days / 365
    return {"type": "dated_discount_factors", "day_count": "Actual365Fixed", "interpolation": "log_linear_discount",
            "dates": nodes, "discount_factors": [1.0 if d == asof else math.exp(-rate * t(d)) for d in nodes]}


def swap_inputs():
    """EUR seasoned swap: 30/360 fixed against Act/360 EURIBOR 6M, TARGET, modified following,
    the current coupon on a historical fixing and a payment rolled off a weekend."""
    asof, settle = "2026-02-10", "2026-02-12"
    fixed_dates = ["2025-01-20", "2026-01-20", "2027-01-20", "2028-01-20"]
    float_dates = ["2025-07-21", "2026-01-20", "2026-07-20", "2027-01-20", "2027-07-20", "2028-01-20"]
    nodes = sorted({d for d in fixed_dates + float_dates if d > asof} | {"2028-03-01"})
    return {"valuation_date": asof, "settlement_date": settle, "currency": "EUR", "include_settlement_date_flows": False,
            "discount_curve": _curve(asof, nodes, 0.024),
            "legs": [{"type": "fixed", "payer": True, "notional": 10_000_000, "schedule": fixed_dates,
                      "day_count": "Thirty360BondBasis", "calendar": "TARGET", "payment_convention": "ModifiedFollowing",
                      "rate": 0.0265},
                     {"type": "floating", "payer": False, "notional": 10_000_000, "schedule": float_dates,
                      "day_count": "Actual360", "calendar": "TARGET", "payment_convention": "ModifiedFollowing",
                      "index": "EURIBOR_6M", "index_type": "term", "tenor": "6M", "fixing_days": 2, "spread": 0.001,
                      "gearing": 1.0, "index_convention": "ModifiedFollowing", "end_of_month": False,
                      "fixings": {"2026-01-16": 0.0251}, "forward_curve": _curve(asof, nodes, 0.0272)}]}


def tree_inputs(smoothing):
    return {"valuation_date": "2018-10-19", "currency": "ZAR", "day_count": "Actual365Fixed", "expiry_date": "2018-12-20",
            "forward": 61.774, "strike": 69.0, "volatility": 0.3, "risk_free_rate": 0.06867, "option_type": "call",
            "exercise_style": "american", "steps": 30, "premium_style": "futures_style",
            "terminal_smoothing": "black76_step_n_minus_1" if smoothing else "none"}


FAMILIES = {"bsm": ("black_scholes_merton", BSM), "gk": ("garman_kohlhagen", GK), "forward": ("black_forward", FORWARD),
            "swap": ("fixed_float_irs", None), "tree_smoothed": ("crr_american_futures", True),
            "tree_plain": ("crr_american_futures", False)}


def case(name):
    adapter, inputs = FAMILIES[name]
    if name == "swap": inputs = swap_inputs()
    if adapter == "crr_american_futures": inputs = tree_inputs(inputs)
    return adapter, inputs


@pytest.mark.parametrize("name", sorted(FAMILIES))
def test_every_family_is_rebuilt_in_formulas_the_workbench_can_itself_evaluate(name, tmp_path):
    adapter, inputs = case(name)
    built = aw.build_audit_workbook(snapshot(adapter, inputs), tmp_path / "audit.xlsx")
    assert built["replica"] and built["family"]
    book = load_workbook(built["path"])
    assert {"Summary", "Inputs", "Calculation", "Tests", "Provenance"} <= set(book.sheetnames)
    if name == "swap": assert {"Curves", "Holidays", "Fixings", "Schedule", "Leg 1 fixed", "Leg 2 floating"} <= set(book.sheetnames)
    if name.startswith("tree"): assert {"Tree forwards", "Tree values"} <= set(book.sheetnames)
    working = [book[s] for s in book.sheetnames if s == "Calculation" or s.startswith(("Leg ", "Tree "))]
    formulas = [c.value for ws in working for row in ws.iter_rows() for c in row
                if isinstance(c.value, str) and c.value.startswith("=")]
    assert formulas and any("in_" in f for f in formulas), "the calculation reads the named inputs"
    inspection = inspect_workbook(built["path"])
    assert inspection["blocked"] == [] and not inspection.get("unsupported_cells"), \
        "every formula uses a function the workbench can evaluate"


def test_each_input_names_the_cell_it_came_from(tmp_path):
    built = aw.build_audit_workbook(snapshot("black_scholes_merton", BSM), tmp_path / "audit.xlsx")
    sheet = load_workbook(built["path"])["Inputs"]
    rows = {r[0]: r for r in sheet.iter_rows(min_row=5, values_only=True) if r[0]}
    assert rows["spot"][1] == 48.3 and rows["spot"][3].startswith("Sheet!B") and rows["spot"][4] == "in_spot"
    assert rows["option_type"][1] == "call"


def test_a_swap_coupon_on_a_historical_fixing_reads_it_from_the_fixings_sheet(tmp_path):
    built = aw.build_audit_workbook(snapshot("fixed_float_irs", swap_inputs()), tmp_path / "audit.xlsx")
    leg = load_workbook(built["path"])["Leg 2 floating"]
    heads = [c.value for c in leg[4]]
    index = [leg.cell(r, heads.index("Index rate") + 1).value for r in range(5, 10)]
    assert all("VLOOKUP(" in f and "leg1_fixings" in f for f in index)
    pay = leg.cell(5, heads.index("Pay date") + 1).value
    assert "WORKDAY(" in pay and "hol_TARGET" in pay, "payment dates are rolled over the calendar's holidays"


def test_what_cannot_be_rebuilt_says_why_rather_than_guessing(tmp_path, monkeypatch):
    import pricing_engine
    unpriced = aw.build_audit_workbook(snapshot("black_scholes_merton", BSM, priced=False), tmp_path / "a.xlsx")
    assert unpriced["replica"] is None and "did not price" in unpriced["note"]
    assert "Calculation" not in load_workbook(unpriced["path"]).sheetnames
    recipe = snapshot("black_scholes_merton", BSM)
    monkeypatch.setitem(pricing_engine.ADAPTERS, "digital_recipe", {"family": "black_scholes", "recipe": {"label": "x"}})
    recipe["run"]["adapter"] = "digital_recipe"
    built = aw.build_audit_workbook(recipe, tmp_path / "b.xlsx")
    assert built["replica"] is None and "recipe" in built["note"]
    summary = load_workbook(built["path"])["Summary"]
    assert any(c.value == built["note"] for row in summary.iter_rows() for c in row)
    big = snapshot("crr_american_futures", {**tree_inputs(False), "steps": 30})
    big["run"]["inputs"]["steps"] = aw.MAX_LATTICE_STEPS + 1
    assert aw.replica_plan(big)[0] is None and "too large" in aw.replica_plan(big)[1]
    with pytest.raises(ValueError, match="model-validation"):
        aw.build_audit_workbook({**recipe, "template": "system_test_evidence"}, tmp_path / "c.xlsx")


def test_a_case_table_lists_every_case_and_rebuilds_each_from_its_recorded_inputs(tmp_path):
    second = {**BSM, "spot": 52.0, "option_type": "put"}
    value = price({"adapter": "black_scholes_merton", "inputs": second})["value"]
    cases = [{"id": "case_row_11", "category": "case_table", "status": "passed", "actual": value, "reason": "",
              "evidence": {"case": "Book row 11", "declared": round(value, 6), "declared_tolerance": 1e-6, "inputs": second}}]
    built = aw.build_audit_workbook(snapshot("black_scholes_merton", BSM, cases=cases), tmp_path / "audit.xlsx")
    sheet = load_workbook(built["path"])["Cases"]
    heads = [c.value for c in sheet[3]]
    assert "Excel rebuild" in heads and sheet.cell(4, 1).value == "Book row 11"
    assert "_xlfn.NORM.S.DIST(" in sheet.cell(4, heads.index("Excel rebuild") + 1).value


@pytest.mark.excel
@pytest.mark.parametrize("name", sorted(FAMILIES))
def test_the_excel_rebuild_is_quantlibs_value(name, tmp_path):
    """Calculated by Excel itself: the formulas are the same calculation, not a lookalike."""
    adapter, inputs = case(name)
    built = aw.write_audit_workbook(snapshot(adapter, inputs), tmp_path / "audit.xlsx")
    check = built["check"]
    if check["state"] == "not_verified": pytest.skip(check["reason"])
    assert check["state"] == "verified", check
    assert math.isclose(check["replica"], check["framework"], abs_tol=POLICY["absolute"], rel_tol=POLICY["relative"])
    summary = load_workbook(built["path"], data_only=True)["Summary"]
    verdicts = [r[3] for r in summary.iter_rows(values_only=True) if r and r[3] in ("agrees", "DIFFERS")]
    assert verdicts and set(verdicts) == {"agrees"}, "the saved workbook shows its own agreement"
