"""An unnamed FX calculator must be identified from its connected calculations."""
import base64
from datetime import datetime
import math

import pytest
from openpyxl import Workbook, load_workbook

from pricing_engine import price, requirements
from workbook_execution import inspect_workbook
from workflow_service import Workflow
from conftest import offline_inference


@pytest.fixture
def calculator(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Calculator"
    labels = [("valuation date", datetime(2020, 4, 20)),
              ("expiry date", datetime(2021, 4, 20)),
              ("spot rate", 18.75), ("strike rate", 19), ("volatility", .2),
              ("domestic rate", .08), ("foreign rate", .03),
              ("day-count basis", 365), ("option type", "call"),
              ("quote basis", "home currency per foreign currency")]
    for row, (label, value) in enumerate(labels, 4):
        sheet.cell(row, 1, label)
        sheet.cell(row, 2, value)
    sheet["E4"] = "=(B5-B4)/B11"
    sheet["E5"] = "=(LN(B6/B7)+(B9-B10+B8^2/2)*E4)/(B8*SQRT(E4))"
    sheet["E6"] = "=E5-B8*SQRT(E4)"
    sheet["E7"] = "=B6*EXP(-B10*E4)*_xlfn.NORM.S.DIST(E5,TRUE)-B7*EXP(-B9*E4)*_xlfn.NORM.S.DIST(E6,TRUE)"
    sheet["E8"] = "=B7*EXP(-B9*E4)*_xlfn.NORM.S.DIST(-E6,TRUE)-B6*EXP(-B10*E4)*_xlfn.NORM.S.DIST(-E5,TRUE)"
    sheet["E9"] = '=IF(LOWER(B12)="put",E8,E7)'
    path = tmp_path / "unnamed.xlsx"
    book.save(path)
    return path


def test_fx_identity_does_not_require_a_model_name_or_currency(calculator):
    found = inspect_workbook(calculator)
    assert found["state"] == "identified"
    assert found["adapter_candidates"] == ["garman_kohlhagen"]
    assert not found["blocked"]
    assert found["pricing_blockers"] == ["Missing input: currency"]
    assert found["pricing_readiness"] == "blocked"
    assert "currency" not in found["suggested_inputs"]
    assert found["inference_evidence"]


def test_conventions_come_from_formulas_at_any_cell_location(calculator):
    book = load_workbook(calculator)
    sheet = book.active
    sheet.title = "Unlabelled calculation"
    sheet.move_range("A4:E13", rows=6, cols=3, translate=True)
    book.save(calculator)
    found = inspect_workbook(calculator)
    assert found["adapter_candidates"] == ["garman_kohlhagen"]
    inputs = found["suggested_inputs"]
    assert inputs["spot"]["cell"] == "E12"
    assert inputs["day_count"]["value"] == "Actual365Fixed"
    assert inputs["delivery_date"]["value"] == "2021-04-20"
    assert inputs["rate_compounding"]["value"] == "continuous"
    assert "cell" not in inputs["day_count"]  # never overwrite numeric basis with a string


def test_unused_fx_labels_cannot_identify_an_unrelated_formula(calculator):
    book = load_workbook(calculator)
    sheet = book.active
    for row in range(4, 10): sheet.cell(row, 5).value = None
    sheet["E4"] = "=NORM.S.DIST(LN(B6/B7),TRUE)"
    book.save(calculator)
    assert inspect_workbook(calculator)["adapter_candidates"] == []


def test_unknown_time_basis_is_not_silently_changed_to_actual365(calculator):
    book = load_workbook(calculator)
    book.active["B11"] = 252
    book.save(calculator)
    found = inspect_workbook(calculator)
    assert found["adapter_candidates"] == ["garman_kohlhagen"]
    assert "day_count" not in found["suggested_inputs"]
    assert "Missing input: day_count" in found["pricing_blockers"]


def test_unrecognised_discounting_does_not_invent_a_settlement_date(calculator):
    book = load_workbook(calculator)
    for cell in ("E7", "E8"):
        book.active[cell] = book.active[cell].value.replace("*E4)", "*(E4+2/365))")
    book.save(calculator)
    found = inspect_workbook(calculator)
    assert found["adapter_candidates"] == ["garman_kohlhagen"]
    assert "delivery_date" not in found["suggested_inputs"]
    assert "Missing input: delivery_date" in found["pricing_blockers"]


@pytest.mark.parametrize("option", ["call", "put"])
@pytest.mark.parametrize("delivery", ["2021-04-20", "2021-04-22"])
def test_rate_and_factor_representations_agree(calculator, option, delivery):
    inputs = {k: v["value"] for k, v in inspect_workbook(calculator)["suggested_inputs"].items()}
    inputs.update(currency="USD", option_type=option, delivery_date=delivery)  # explicit test metadata
    rate_result = price({"adapter": "garman_kohlhagen", "inputs": inputs})
    t = (datetime.fromisoformat(delivery) - datetime(2020, 4, 20)).days / 365
    factors = {k: v for k, v in inputs.items() if k not in ("domestic_rate", "foreign_rate", "rate_compounding")}
    factors.update(domestic_discount_factor=math.exp(-.08*t), foreign_discount_factor=math.exp(-.03*t))
    factor_result = price({"adapter": "garman_kohlhagen", "inputs": factors})
    assert rate_result["value"] == pytest.approx(factor_result["value"], rel=1e-12)
    if delivery == "2021-04-20":
        normal = lambda x: (1 + math.erf(x / math.sqrt(2))) / 2
        d1 = (math.log(18.75/19) + (.08-.03+.2**2/2)) / .2
        d2 = d1 - .2
        sign = 1 if option == "call" else -1
        expected = sign * (18.75*math.exp(-.03)*normal(sign*d1) - 19*math.exp(-.08)*normal(sign*d2))
        assert rate_result["value"] == pytest.approx(expected, rel=1e-12)


def test_rates_need_explicit_compounding_and_cannot_be_mixed_with_factors():
    assert "FX rates require explicit continuous compounding" in requirements(
        "garman_kohlhagen", {"domestic_rate": .08, "foreign_rate": .03})
    assert "Supply FX discount factors or rates, not both representations" in requirements(
        "garman_kohlhagen", {"domestic_rate": .08, "domestic_discount_factor": .9})


def test_reinspection_recovers_the_old_failed_upload_and_binding_infers_model(calculator, tmp_path):
    workflow = Workflow(tmp_path / "workflow.sqlite", tmp_path / "uploads", inference=offline_inference)
    found = inspect_workbook(calculator)
    submission = workflow.store.put("submission", {"path": str(calculator),
        "workbook_sha256": found["workbook_sha256"], "state": "needs_review", "adapter_candidates": []})
    revised = workflow.reinspect(submission["id"])
    assert revised["id"] == submission["id"]
    assert revised["state"] == "identified"
    assert revised["card_snapshot_id"]
    assert revised["pricing_blockers"] == ["Missing input: currency"]
    bound = workflow.bind(revised["id"], {
        "input_cells": {}, "output_cells": {"value": {"sheet": "Calculator", "cell": "E9"}},
        "output_measure": {"currency": "USD", "unit": "currency", "quotation_basis": "per_unit", "sign_convention": "long"}})
    assert bound["adapter"] == "garman_kohlhagen"
    with pytest.raises(ValueError, match="frozen"):
        workflow.reinspect(revised["id"])


def test_upload_infers_model_and_retains_currency_blocker(calculator, tmp_path):
    workflow = Workflow(tmp_path / "workflow.sqlite", tmp_path / "uploads", inference=offline_inference)
    submission = workflow.upload("unlabelled.xlsx", base64.b64encode(calculator.read_bytes()).decode())
    assert submission["state"] == "identified"
    assert submission["adapter_candidates"] == ["garman_kohlhagen"]
    assert submission["pricing_blockers"] == ["Missing input: currency"]
