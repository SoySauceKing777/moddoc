"""The pricing layer, and the ways a comparison must refuse to say "passed".

The failure this layer exists to prevent is a green validation report produced
from inputs nobody established: a missing curve filled in with today's date, a
percentage compared against a currency amount, or a difference declared
acceptable when no tolerance was ever approved.
"""

from __future__ import annotations

import math

import pytest

from pricing_engine import ADAPTERS, compare, price, requirements


BSM = {
    "valuation_date": "2020-04-20", "currency": "ZAR", "expiry_date": "2021-04-20",
    "day_count": "Actual365Fixed", "spot": 100.0, "strike": 100.0, "volatility": 0.2,
    "risk_free_rate": 0.05, "dividend_yield": 0.0, "option_type": "call",
}


def measure(value, origin, **overrides):
    return {"origin": origin, "value": value, "currency": "ZAR", "unit": "currency",
            "quotation_basis": "per_unit", "sign_convention": "long", **overrides}


# ---------------------------------------------------------------------------
# Requirements. A product we have not implemented is not a product we guess at.
# ---------------------------------------------------------------------------

def test_an_unregistered_adapter_is_refused_rather_than_approximated():
    assert requirements("swaption", BSM) == ["Unsupported pricing adapter"]


def test_every_required_input_is_named_when_it_is_missing():
    issues = requirements("black_scholes_merton", {})
    assert set(issues) == {f"Missing input: {k}"
                           for k in ADAPTERS["black_scholes_merton"]["required"]}


def test_a_date_that_is_not_an_iso_date_is_an_issue_not_a_default():
    """"20-Apr-20" must not silently become today, or last century."""
    issues = requirements("black_scholes_merton", {**BSM, "valuation_date": "20-Apr-20"})
    assert "valuation_date: expected ISO date" in issues


def test_an_irs_needs_one_pay_leg_and_matching_leg_types():
    legs = [{"type": "fixed", "payer": True, "notional": 1, "schedule": [], "day_count": "Actual365Fixed",
             "calendar": "SouthAfrica", "payment_convention": "ModifiedFollowing", "rate": 0.07},
            {"type": "fixed", "payer": True, "notional": 1, "schedule": [], "day_count": "Actual365Fixed",
             "calendar": "SouthAfrica", "payment_convention": "ModifiedFollowing", "rate": 0.07}]
    issues = requirements("fixed_float_irs", {
        "valuation_date": "2020-04-20", "currency": "ZAR", "discount_curve": {},
        "legs": legs, "settlement_date": "2020-04-22",
        "include_settlement_date_flows": False})
    assert "Leg types do not match adapter" in issues
    assert "Exactly one pay leg required" in issues


# ---------------------------------------------------------------------------
# Pricing. QuantLib is the executable authority, pinned to the tested version.
# ---------------------------------------------------------------------------

def test_the_registered_adapter_reproduces_the_textbook_value():
    """S=K=100, vol 20%, r 5%, one year. Any drift here is a real regression."""
    result = price({"adapter": "black_scholes_merton", "inputs": BSM})
    assert result["engine_version"] == "1.43"
    assert result["origin"] == "framework"
    assert math.isclose(result["value"], 10.4506, abs_tol=5e-4)


def test_a_priced_result_carries_the_quotation_it_must_be_compared_under():
    result = price({"adapter": "black_scholes_merton", "inputs": BSM})
    assert {"currency", "unit", "quotation_basis", "sign_convention"} <= set(result)


def test_pricing_without_the_inputs_fails_instead_of_substituting_them():
    with pytest.raises(ValueError) as caught:
        price({"adapter": "black_scholes_merton",
               "inputs": {k: v for k, v in BSM.items() if k != "volatility"}})
    assert "volatility" in str(caught.value)


# ---------------------------------------------------------------------------
# Comparison. Four origins, and the alignment that has to hold between them.
# ---------------------------------------------------------------------------

def test_a_percentage_is_not_comparable_with_a_currency_amount():
    result = compare(measure(10.0, "framework", unit="percent"),
                     measure(10.0, "murex"))
    assert result["status"] == "blocked" and result["reason"] == "Unaligned unit"


@pytest.mark.parametrize("key", ["currency", "quotation_basis", "sign_convention"])
def test_every_quotation_dimension_blocks_a_comparison_when_it_differs(key):
    result = compare(measure(1.0, "framework", **{key: "other"}), measure(1.0, "murex"))
    assert result["status"] == "blocked" and result["reason"] == f"Unaligned {key}"


def test_an_unresolved_dimension_blocks_even_when_both_sides_agree():
    """Two "unresolved" sign conventions are not an aligned sign convention."""
    result = compare(measure(1.0, "framework", sign_convention=""),
                     measure(1.0, "murex", sign_convention=""))
    assert result["status"] == "blocked"


def test_without_an_approved_tolerance_an_exact_match_is_still_unassessed():
    """The single most dangerous default: "the numbers agree, so it passed"."""
    result = compare(measure(10.0, "framework"), measure(10.0, "murex"))
    assert result["status"] == "unassessed"
    assert result["absolute_difference"] == 0.0


def test_a_tolerance_nobody_approved_does_not_count_as_a_policy():
    result = compare(measure(10.0, "framework"), measure(10.0, "murex"),
                     {"absolute": 1.0, "relative": 1.0})
    assert result["status"] == "unassessed"


def test_an_approved_tolerance_passes_a_difference_inside_it():
    result = compare(measure(10.001, "framework"), measure(10.0, "murex"),
                     {"approved_by": "A Reviewer", "absolute": 0.01, "relative": 0})
    assert result["status"] == "passed"


def test_a_deliberately_perturbed_price_fails_the_approved_tolerance():
    result = compare(measure(11.0, "framework"), measure(10.0, "murex"),
                     {"approved_by": "A Reviewer", "absolute": 0.0, "relative": 0.001})
    assert result["status"] == "failed"
    assert result["signed_difference"] == pytest.approx(1.0)
    assert result["relative_difference"] == pytest.approx(0.1)


def test_relative_difference_is_undefined_against_a_zero_reference():
    """Dividing by a zero present value produced infinities that then read as
    an enormous but finite error. It is undefined, and says so."""
    result = compare(measure(0.5, "framework"), measure(0.0, "murex"))
    assert result["relative_difference"] is None
    assert result["absolute_difference"] == pytest.approx(0.5)


def test_a_nonfinite_output_is_blocked_rather_than_compared():
    result = compare(measure(float("nan"), "framework"), measure(1.0, "murex"))
    assert result["status"] == "blocked" and result["reason"] == "Nonfinite output"


def test_a_negative_tolerance_is_rejected_rather_than_quietly_clamped():
    with pytest.raises(ValueError):
        compare(measure(1.0, "framework"), measure(1.0, "murex"),
                {"approved_by": "A Reviewer", "absolute": -1.0, "relative": 0})


def test_the_comparison_records_which_two_origins_it_is_between():
    """Workbook-versus-Murex and framework-versus-Murex are different claims
    and a report that cannot tell them apart is not evidence."""
    result = compare(measure(1.0, "workbook"), measure(1.0, "murex"))
    assert (result["actual_origin"], result["reference_origin"]) == ("workbook", "murex")
