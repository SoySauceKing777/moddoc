"""The pricing layer, and the ways a comparison must refuse to say "passed".

The failure this layer exists to prevent is a green validation report produced
from inputs nobody established: a missing curve filled in with today's date, a
percentage compared against a currency amount, or a difference declared
acceptable when no tolerance was ever approved.
"""

from __future__ import annotations

import math

import pytest

from pricing_engine import ADAPTERS, compare, price, price_many, requirements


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


def test_a_lone_fixed_leg_is_its_own_adapter_not_a_half_built_swap():
    """The one-legged workbook must not be priced through a two-legged adapter.

    Forcing it into `fixed_float_irs` would mean inventing the floating leg,
    and then comparing against a number the workbook never computed.
    """
    fixed = {"type": "fixed", "payer": False, "notional": 1, "schedule": [], "day_count": "Actual365Fixed",
             "calendar": "SouthAfrica", "payment_convention": "ModifiedFollowing", "rate": 0.07}
    floating = {"type": "floating", "payer": True, "notional": 1, "schedule": [], "day_count": "Actual365Fixed",
                "calendar": "SouthAfrica", "payment_convention": "ModifiedFollowing", "index": "JIBAR",
                "tenor": "3M", "fixing_days": 0, "forward_curve": {}, "fixings": {}, "spread": 0, "gearing": 1}
    def issues(adapter, legs):
        return requirements(adapter, {"valuation_date": "2020-04-20", "currency": "ZAR",
                                      "discount_curve": {}, "legs": legs, "settlement_date": "2020-04-22",
                                      "include_settlement_date_flows": False})
    assert issues("fixed_leg_pv", [fixed]) == []
    assert "Exactly one leg required" in issues("fixed_leg_pv", [fixed, floating])
    assert "Leg types do not match adapter" in issues("fixed_leg_pv", [floating])
    # And the two-legged adapters still refuse a lone leg.
    assert "Exactly two legs required" in issues("fixed_float_irs", [fixed])


def test_a_lone_fixed_leg_prices_as_its_own_discounted_cashflows():
    """Four quarterly 7.5% coupons, flat 7% continuous discounting, Act/365."""
    import datetime as dt
    dates = ["2026-01-15", "2026-04-15", "2026-07-15", "2026-10-15", "2027-01-15"]
    start = dt.date.fromisoformat(dates[0])
    years = lambda d: (dt.date.fromisoformat(d) - start).days / 365
    result = price({"adapter": "fixed_leg_pv", "inputs": {
        "valuation_date": dates[0], "currency": "ZAR", "settlement_date": dates[0],
        "include_settlement_date_flows": False,
        "discount_curve": {"interpolation": "log_linear_discount", "day_count": "Actual365Fixed",
                           "dates": dates, "discount_factors": [math.exp(-0.07 * years(d)) for d in dates]},
        "legs": [{"type": "fixed", "payer": False, "notional": 10_000_000, "schedule": dates,
                  "day_count": "Actual365Fixed", "calendar": "NullCalendar",
                  "payment_convention": "Unadjusted", "rate": 0.075}]}})
    expected = sum(10_000_000 * 0.075 * ((dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days / 365)
                   * math.exp(-0.07 * years(b)) for a, b in zip(dates, dates[1:]))
    assert math.isclose(result["value"], expected, rel_tol=1e-12)
    assert result["quotation_basis"] == "npv" and result["sign_convention"] == "receive_minus_pay"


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


def test_a_batch_prices_every_valid_request_despite_an_invalid_one():
    """One bad case in twenty must not cost the other nineteen their result."""
    good = {"adapter": "black_scholes_merton", "inputs": BSM}
    bad = {"adapter": "black_scholes_merton",
           "inputs": {k: v for k, v in BSM.items() if k != "volatility"}}
    results = price_many([good, bad, {**good, "inputs": {**BSM, "spot": 110.0}}])
    assert len(results) == 3
    assert results[0]["value"] == pytest.approx(10.4506, abs=5e-4)
    assert "volatility" in results[1]["error"]
    assert results[2]["value"] > results[0]["value"]


def test_an_empty_batch_costs_nothing():
    assert price_many([]) == []


def test_a_batch_slot_never_carries_a_fabricated_result():
    """If the worker dies before reporting, every request fails honestly rather
    than one of them inheriting another's number."""
    results = price_many([{"adapter": "black_scholes_merton", "inputs": BSM}] * 2,
                         timeout=240)
    assert all("error" in r or "value" in r for r in results)


# ---------------------------------------------------------------------------
# The futures lattice. QuantLib prices the same contract, but with a different
# up-probability and no terminal smoothing, so the exact lattice is the value
# and QuantLib's engine rides alongside as a cross-check.
# ---------------------------------------------------------------------------

def test_the_futures_lattice_reproduces_the_validated_murex_deal():
    from conftest import TREE_EXPECTED_VALUE, TREE_MUREX_PREMIUM, make_tree_inputs
    result = price({"adapter": "crr_american_futures", "inputs": make_tree_inputs()})
    assert math.isclose(result["value"], TREE_EXPECTED_VALUE, abs_tol=1e-9)
    assert math.isclose(result["value"], TREE_MUREX_PREMIUM, abs_tol=3e-4)
    assert result["quotation_basis"] == "per_unit_futures_style"
    assert result["engine"] == "framework_crr_lattice+quantlib_black"
    assert result["tree"]["probability_rule"] == "crr_exact"
    assert result["tree"]["discount_per_step"] == 1.0
    # The cross-check is QuantLib's unsmoothed tree, and says so.
    cross = result["quantlib_cross_check"]
    assert cross["probability_rule"] == "log_drift"
    assert math.isclose(cross["value"], 0.83016, abs_tol=1e-5)


def test_the_unsmoothed_upfront_lattice_agrees_with_quantlibs_own_tree():
    """Without smoothing the only difference left is the up-probability rule,
    which is worth about 4e-6 at thirty steps - visible, and recorded."""
    from conftest import make_tree_inputs
    result = price({"adapter": "crr_american_futures",
                    "inputs": make_tree_inputs(premium_style="upfront", terminal_smoothing="none")})
    assert result["engine"] == "framework_crr_lattice"
    assert result["quotation_basis"] == "per_unit"
    assert math.isclose(result["value"], 0.8216035, abs_tol=1e-7)
    assert abs(result["value"] - result["quantlib_cross_check"]["value"]) < 1e-5


def test_the_lattice_converges_to_the_black_76_closed_form():
    from conftest import make_tree_inputs
    from independent_valuation import black76
    inputs = make_tree_inputs(exercise_style="european", terminal_smoothing="none", steps=1000)
    result = price({"adapter": "crr_american_futures", "inputs": inputs})
    limit = black76(1, 61.774, 69.0, 0.30 * math.sqrt(62 / 365), 1.0)
    assert math.isclose(limit, 0.8176568, abs_tol=1e-6)
    assert math.isclose(result["value"], limit, rel_tol=2e-3)


def test_put_call_parity_is_exact_on_the_lattice():
    """p u + (1-p) d = 1 exactly, so the European call minus put is F - K to
    rounding - the identity QuantLib's probability rule only approximates."""
    from conftest import make_tree_inputs
    call, put = price_many([{"adapter": "crr_american_futures", "inputs": make_tree_inputs(exercise_style="european", option_type=kind)}
                            for kind in ("call", "put")])
    assert math.isclose(call["value"] - put["value"], 61.774 - 69.0, abs_tol=1e-9)


@pytest.mark.parametrize("override,marker", [
    ({"volatility": 0.0}, "zero volatility"),
    ({"steps": 1}, "steps"),
    ({"expiry_date": "2018-10-18"}, "precedes valuation_date"),
    ({"steps": 30.5}, "steps"),
    ({"premium_style": "margined"}, "premium_style"),
])
def test_lattice_refusals_name_their_cause(override, marker):
    from conftest import make_tree_inputs
    with pytest.raises(ValueError) as caught:
        price({"adapter": "crr_american_futures", "inputs": make_tree_inputs(**override)})
    assert marker in str(caught.value).lower()


def test_an_option_at_expiry_is_its_intrinsic_value_not_a_lattice():
    from conftest import make_tree_inputs
    result = price({"adapter": "crr_american_futures",
                    "inputs": make_tree_inputs(expiry_date="2018-10-19", strike=60.0)})
    assert result["engine"] == "intrinsic_at_expiry"
    assert math.isclose(result["value"], 1.774, abs_tol=1e-12)


def test_a_failing_quantlib_cross_check_never_fails_the_slot(monkeypatch):
    """The cross-check is evidence about the lattice, not a prerequisite of it."""
    import QuantLib as ql

    from conftest import TREE_EXPECTED_VALUE, make_tree_inputs
    from pricing_engine import _price

    def refuses(*args):
        raise RuntimeError("unknown binomial engine type: murex")
    monkeypatch.setattr(ql, "BinomialVanillaEngine", refuses)
    result = _price({"adapter": "crr_american_futures", "inputs": make_tree_inputs()})
    assert math.isclose(result["value"], TREE_EXPECTED_VALUE, abs_tol=1e-9)
    assert "value" not in result["quantlib_cross_check"]
    assert "unknown binomial engine type" in result["quantlib_cross_check"]["error"]


@pytest.mark.parametrize("override", [
    {}, {"terminal_smoothing": "none"}, {"premium_style": "upfront"},
    {"premium_style": "upfront", "terminal_smoothing": "none", "exercise_style": "european"},
    {"option_type": "put", "strike": 55.0},
])
def test_the_independent_lattice_is_a_second_implementation_of_the_same_rules(override):
    from conftest import make_tree_inputs
    from independent_valuation import independent_value
    inputs = make_tree_inputs(**override)
    framework = price({"adapter": "crr_american_futures", "inputs": inputs})["value"]
    independent = independent_value("crr_american_futures", inputs)["value"]
    assert math.isclose(framework, independent, abs_tol=1e-12)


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


# ---------------------------------------------------------------------------
# Materiality. How big the difference is - which is not the same question as
# whether it passed, and must never be allowed to answer it.
# ---------------------------------------------------------------------------

def test_materiality_is_reported_even_though_nothing_was_assessed():
    """The point of the band: a difference nobody has a policy for is still
    describable, and 'unassessed' on its own tells a reviewer nothing."""
    result = compare(measure(10.0001, "framework"), measure(10.0, "murex"))
    assert result["status"] == "unassessed"
    assert result["materiality"]["band"] == "minor"


def test_materiality_never_decides_the_status():
    """The invariant the whole design rests on. A negligible difference that a
    reviewer's own tolerance rejects is still `failed`; the band does not
    rescue it, and a severe one inside an approved tolerance still passes."""
    tiny = compare(measure(10.000000001, "framework"), measure(10.0, "murex"),
                   {"approved_by": "A Reviewer", "absolute": 0.0, "relative": 0.0})
    assert tiny["materiality"]["band"] == "negligible"
    assert tiny["status"] == "failed"

    huge = compare(measure(20.0, "framework"), measure(10.0, "murex"),
                   {"approved_by": "A Reviewer", "absolute": 0.0, "relative": 10.0})
    assert huge["materiality"]["band"] == "severe"
    assert huge["status"] == "passed"


@pytest.mark.parametrize("relative,band", [
    (0.0, "negligible"), (1e-6, "negligible"),
    (1.1e-6, "minor"), (1e-4, "minor"),
    (1.1e-4, "material"), (1e-2, "material"),
    (1.1e-2, "severe"), (5.0, "severe"),
])
def test_every_band_boundary_is_where_it_says_it_is(relative, band):
    result = compare(measure(10.0 * (1 + relative), "framework"), measure(10.0, "murex"))
    assert result["materiality"]["band"] == band


def test_the_band_carries_the_threshold_it_came_from():
    """A band name with no threshold is an opinion. The report prints both."""
    material = compare(measure(10.0, "framework"), measure(10.0, "murex"))["materiality"]
    assert material["upper_bound"] == 1e-6
    assert material["scale"] == "moddoc.materiality.v1"
    top = compare(measure(100.0, "framework"), measure(10.0, "murex"))["materiality"]
    assert top["band"] == "severe" and top["upper_bound"] is None


def test_a_zero_reference_is_banded_on_the_absolute_difference():
    """Relative difference is undefined there, so the band says which ladder it
    used - an absolute ladder cannot know ZAR millions from a percentage point."""
    result = compare(measure(1e-7, "framework"), measure(0.0, "murex"))
    assert result["relative_difference"] is None
    assert result["materiality"]["basis"] == "absolute"
    assert result["materiality"]["band"] == "minor"
    assert result["materiality"]["measure"] == pytest.approx(1e-7)


def test_a_blocked_comparison_is_not_banded_at_all():
    """There are no comparable numbers. A band would be worse than silence."""
    unaligned = compare(measure(10.0, "framework", unit="percent"), measure(10.0, "murex"))
    assert unaligned["status"] == "blocked"
    assert "materiality" not in unaligned
    nonfinite = compare(measure(float("inf"), "framework"), measure(10.0, "murex"))
    assert "materiality" not in nonfinite


def test_the_bands_are_injectable_so_a_policy_can_state_its_own():
    result = compare(measure(10.5, "framework"), measure(10.0, "murex"),
                     bands=(("tight", 1e-3), ("loose", None)))
    assert result["materiality"]["band"] == "loose"


# ---------------------------------------------------------------------------
# Worker failures stay per-slot findings, never a caller's crash.
# ---------------------------------------------------------------------------

def test_a_timed_out_batch_fails_each_slot_not_the_caller(monkeypatch):
    import subprocess

    import pricing_engine as pe

    def hangs(*args, **kwargs):
        raise subprocess.TimeoutExpired("worker", 7)
    monkeypatch.setattr(pe.subprocess, "run", hangs)
    results = price_many([{"adapter": "black_scholes_merton", "inputs": BSM}] * 2, timeout=7)
    assert len(results) == 2
    assert all("timed out" in r["error"] for r in results)


def test_unreadable_worker_output_carries_the_diagnostic_tail(monkeypatch):
    from types import SimpleNamespace

    import pricing_engine as pe

    garbage = SimpleNamespace(stdout="Fatal: heap corruption\nnot json", stderr="", returncode=1)
    monkeypatch.setattr(pe.subprocess, "run", lambda *a, **k: garbage)
    results = price_many([{"adapter": "black_scholes_merton", "inputs": BSM}])
    assert "unreadable output" in results[0]["error"]
    assert "heap corruption" in results[0]["error"]


def test_a_nonfinite_cashflow_fails_its_own_request_only():
    """One curve that explodes to infinity must not sink the whole batch at
    serialisation time: its slot carries the finding, the good request prices."""
    from conftest import SWAP_EXPECTED_NPV, make_swap_inputs

    # A legal but extreme projection factor: the first forward rate overflows.
    # (A flat rate of -1e6 used to do this; it is now refused as a percentage.)
    exploding = make_swap_inputs()
    exploding["legs"][1]["forward_curve"]["discount_factors"][2] = 1e-308
    good = make_swap_inputs()
    results = price_many([{"adapter": "fixed_float_irs", "inputs": exploding},
                          {"adapter": "fixed_float_irs", "inputs": good}])
    assert "Nonfinite cashflow" in results[0]["error"]
    assert math.isclose(results[1]["value"], SWAP_EXPECTED_NPV, rel_tol=1e-9)


def test_a_floating_period_ending_on_a_weekend_projects_over_its_accrual_period():
    """QuantLib's default at-par coupon projects the index to the rolled
    payment date (two days more than the coupon accrues); the worker uses
    indexed coupons so that QuantLib, the independent arithmetic and a
    workbook projecting over the accrual period agree. Last accrual end
    20 Jan 2029 is a Saturday; the TARGET payment rolls to Monday."""
    import math
    from independent_valuation import independent_value
    curve = lambda rate: {"type": "flat_continuous", "rate": rate, "day_count": "Actual365Fixed"}
    common = {"notional": 10_000_000, "day_count": "Actual360", "calendar": "TARGET",
              "payment_convention": "ModifiedFollowing", "schedule": ["2028-01-20", "2028-07-20", "2029-01-20"]}
    inputs = {"valuation_date": "2026-01-15", "settlement_date": "2026-01-15", "include_settlement_date_flows": False,
              "currency": "EUR", "discount_curve": curve(0.024),
              "legs": [{"type": "fixed", "payer": True, "rate": 0.0265, **common},
                       {"type": "floating", "payer": False, "index": "EURIBOR_6M", "index_type": "term", "tenor": "6M",
                        "fixing_days": 0, "fixings": {}, "index_convention": "Unadjusted", "end_of_month": False,
                        "spread": 0.0, "gearing": 1, "forward_curve": curve(0.0272), **common}]}
    framework = price({"adapter": "fixed_float_irs", "inputs": inputs})
    independent = independent_value("fixed_float_irs", inputs)
    last = framework["legs"][1]["cashflows"][-1]
    assert last["payment_date"] == "2029-01-22"
    assert math.isclose(framework["value"], independent["value"], abs_tol=1e-6)
    assert math.isclose(last["amount"], independent["legs"][1]["cashflows"][-1]["amount"], abs_tol=1e-6)
