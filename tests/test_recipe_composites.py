"""Composite QuantLib recipes (interpreter v4): a forward from QuantLib instruments.

QuantLib 1.43 has no equity-forward instrument. A forward is a long call and a
short put at the trade price, so it is priced as that composite of two QuantLib
VanillaOptions. These guard that the composite equals the closed form exactly,
that its independence from the volatility it is built with is proven on every
pricing rather than assumed, and that nothing about single-instrument recipes
changed.
"""
from __future__ import annotations

import copy
import json
import math
from datetime import date
from pathlib import Path

import pytest

import pricing_recipes as pr
from pricing_engine import HAND_WRITTEN, price_many

PROPOSALS = Path(__file__).parent.parent / "quant_model_sources" / "recipe_proposals"
YIELD = json.loads((PROPOSALS / "equity_forward_yield.json").read_text(encoding="utf-8"))
CASH = json.loads((PROPOSALS / "equity_forward_cash_dividends.json").read_text(encoding="utf-8"))
BASE = {"valuation_date": "2025-11-07", "currency": "ZAR", "spot": 185.0, "strike": 177.11,
        "settlement_date": "2027-11-08", "discount_factor": 0.8677, "quantity": 1000}
T = (date(2027, 11, 8) - date(2025, 11, 7)).days / 365


def priced(recipe, inputs):
    return price_many([{"recipe": recipe, "adapter": recipe["adapter"], "inputs": inputs}])[0]


def test_the_shipped_proposals_validate_and_older_approvals_still_stand():
    for recipe in (YIELD, CASH):
        pr.validate_recipe(recipe, reserved=HAND_WRITTEN)
    assert pr.RECIPE_INTERPRETER_VERSION == "recipe-interpreter.v4"
    assert {"1.43+recipe-interpreter.v3", "1.43+recipe-interpreter.v2"} <= pr.approval_keys()


def test_a_forward_on_a_yield_is_the_closed_form():
    result = priced(YIELD, {**BASE, "dividend_yield": 0.03, "day_count": "Actual365Fixed"})
    expected = 1000 * (185.0 * math.exp(-0.03 * T) - 177.11 * 0.8677)
    assert result["value"] == pytest.approx(expected, rel=1e-13)
    assert result["legs"] == [{"instrument": "call", "weight": 1000.0}, {"instrument": "put", "weight": -1000.0}]
    assert result["volatility_independence"]["value_at_scale"] == pytest.approx(result["value"], rel=1e-13)
    assert result["cross_check"]["value"] == pytest.approx(expected, rel=1e-4)
    assert result["quotation_basis"] == "npv" and result["sign_convention"] == "long"


def test_a_forward_with_cash_dividends_is_the_closed_form_and_a_sale_is_negative():
    inputs = {**BASE, "quantity": -1000, "dividend_dates": ["2026-04-15", "2027-04-15"], "dividend_amounts": [5.0, 5.5]}
    result = priced(CASH, inputs)
    pv = sum(a * 0.8677 ** (((date.fromisoformat(d) - date(2025, 11, 7)).days / 365) / T)
             for d, a in zip(inputs["dividend_dates"], inputs["dividend_amounts"]))
    assert result["value"] == pytest.approx(-1000 * (185.0 - pv - 177.11 * 0.8677), rel=1e-13)
    assert result["cross_check"]["engine"] == "quantlib:FdBlackScholesVanillaEngineWithDividends"
    assert result["cross_check"]["value"] == pytest.approx(result["value"], rel=1e-4)


def test_a_composite_that_moves_with_its_nuisance_volatility_is_refused():
    straddle = copy.deepcopy(YIELD)          # call PLUS put: depends on volatility
    straddle["adapter"] = "not_a_forward"
    straddle["price"]["legs"][1]["weight"] = {"input": "quantity"}
    result = priced(straddle, {**BASE, "dividend_yield": 0.0, "day_count": "Actual365Fixed"})
    assert "moves with its nuisance volatility" in result["error"]


@pytest.mark.parametrize("mutate, message", [
    (lambda r: r["inputs"].update(vol={"kind": "nuisance_volatility"}), "written into the recipe as a literal"),
    (lambda r: r["price"].update(legs=r["price"]["legs"][:1]), "between 2 and"),
    (lambda r: r["price"]["legs"][0].update(weight={"input": "strike"}), "must be a declared input of kind number"),
    (lambda r: r["price"]["legs"][0].update(weight=0), "finite non-zero number"),
    (lambda r: r["price"]["legs"][1].update(instrument="call"), "different instrument"),
    (lambda r: r["price"]["legs"][0].update(weight={"input": "quantity", "scale": 2}), "scale"),
])
def test_composite_recipes_are_refused_when_malformed(mutate, message):
    recipe = copy.deepcopy(YIELD)
    mutate(recipe)
    with pytest.raises(pr.RecipeError, match=message):
        pr.validate_recipe(recipe)


def test_a_nuisance_volatility_belongs_only_to_a_composite():
    recipe = copy.deepcopy(YIELD)
    recipe["price"] = {"instrument": "call", "engine": "analytic", "result": "NPV"}
    recipe["inputs"].pop("quantity")
    with pytest.raises(pr.RecipeError, match="only for a composite"):
        pr.validate_recipe(recipe)


def test_dividend_dates_and_amounts_must_pair():
    result = priced(CASH, {**BASE, "dividend_dates": ["2026-04-15", "2027-04-15"], "dividend_amounts": [5.0]})
    assert "2 dividend date(s) but 1 amount(s)" in result["error"]
