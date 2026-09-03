# test_validation.py
#
# Tests for pricing/validation.py's structured, falsifiable checks. Two
# concerns, mirrored in the test groups below:
#
#   - each check actually measures something: falsifiability tests use a
#     plausible, realistic perturbation (a corrupted result field, a
#     mis-set rate) and assert the check actually flips to "fail" - a
#     check that always passes regardless of input isn't a check;
#   - the sign bug found in pricing/irs_closed_form.py during this work
#     (compute_swap_npv's fixed_payer branches were swapped) is guarded
#     against regressing, via two independent checks (irs_benchmark_sign_
#     agreement, irs_direction_of_risk) that would have caught it.

import pytest

QuantLib = pytest.importorskip("QuantLib")

from context import WorkflowContext
from pricing.blackscholes import compute_greeks_table, compute_price_vs_spot_curve, price_european_option
from pricing.irs import price_irs, swap_kwargs
from pricing.irs_closed_form import bootstrap_discount_factors, compute_swap_npv
from pricing.validation import (
    _BENCHMARK_ABS_FLOOR,
    _black_scholes_checks,
    _bump_vs_analytic_checks,
    _convention_sensitivity_checks,
    _cross_engine_price_checks,
    _curve_bootstrap_consistency_check,
    _direction_of_risk_check,
    _independent_benchmark_checks,
    _irs_benchmark_checks,
    _limiting_case_checks,
    _par_rate_npv_invariant_check,
    _put_call_parity_check,
    _sign_agreement_check,
    run_validation,
)

BS_VALUES = {"option_type": "call", "S": 100.0, "K": 100.0, "r": 0.05, "q": 0.0, "sigma": 0.2, "T": 1.0}

IRS_VALUES = {
    "notional": 10_000_000,
    "trade_date": "2026-09-01",
    "effective_date": "2026-09-03",
    "termination_date": "2029-09-03",
    "fixed_rate": 0.04,
    "fixed_payer": True,
    "payment_frequency": "Annual",
    "fixed_day_count": "30/360",
    "float_day_count": "Actual/360",
    "business_day_convention": "ModifiedFollowing",
    "calendar": "UnitedStates",
    "curve_points": [{"tenor": "1Y", "rate": 0.045}, {"tenor": "2Y", "rate": 0.043}, {"tenor": "3Y", "rate": 0.042}],
}


@pytest.fixture(scope="module")
def bs_pricing_result():
    return price_european_option(**BS_VALUES)


@pytest.fixture(scope="module")
def bs_sensitivity():
    return {
        "spot_curve": compute_price_vs_spot_curve(BS_VALUES),
        "greeks_table": compute_greeks_table(BS_VALUES),
    }


@pytest.fixture(scope="module")
def irs_pricing_result():
    return price_irs(**swap_kwargs(IRS_VALUES))


def _context(model, values, pricing_result, pricing_supported=True, sensitivity=None):
    context = WorkflowContext(user_query="test", model=model)
    context.input_values = values
    context.pricing_result = pricing_result
    context.pricing_supported = pricing_supported
    context.sensitivity = sensitivity

    return context


# ---------------------------------------------------------------------------
# put-call parity
# ---------------------------------------------------------------------------


def test_put_call_parity_passes_for_a_correctly_priced_trade():
    assert _put_call_parity_check(BS_VALUES).status == "pass"


def test_put_call_parity_is_insensitive_to_fractional_day_maturities():
    values = {**BS_VALUES, "T": 0.5001}
    assert _put_call_parity_check(values).status == "pass"


# ---------------------------------------------------------------------------
# limiting cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("index", range(4))
def test_limiting_case_checks_all_pass_for_the_default_synthetic_inputs(index):
    assert _limiting_case_checks()[index].status == "pass"


# ---------------------------------------------------------------------------
# cross-engine reconciliation
# ---------------------------------------------------------------------------


def test_cross_engine_checks_pass_for_a_well_behaved_trade(bs_pricing_result):
    checks = _cross_engine_price_checks(bs_pricing_result, BS_VALUES)
    assert len(checks) == 3
    for check in checks:
        assert check.status == "pass", check.detail


def test_cross_engine_checks_flip_to_fail_when_price_is_corrupted(bs_pricing_result):
    corrupted = {**bs_pricing_result, "price": bs_pricing_result["price"] * 1.05}
    checks = _cross_engine_price_checks(corrupted, BS_VALUES)
    assert all(check.status == "fail" for check in checks)


# ---------------------------------------------------------------------------
# bump-vs-analytic Greeks
# ---------------------------------------------------------------------------


def test_bump_vs_analytic_checks_pass_with_real_sensitivity_data(bs_pricing_result, bs_sensitivity):
    checks = _bump_vs_analytic_checks(bs_pricing_result, bs_sensitivity)
    assert len(checks) == 2
    for check in checks:
        assert check.status == "pass", check.detail


def test_bump_vs_analytic_checks_error_when_sensitivity_missing(bs_pricing_result):
    checks = _bump_vs_analytic_checks(bs_pricing_result, None)
    assert all(check.status == "error" for check in checks)


def test_bump_vs_analytic_checks_error_when_sensitivity_malformed(bs_pricing_result):
    checks = _bump_vs_analytic_checks(bs_pricing_result, {"spot_curve": {}, "greeks_table": {}})
    assert all(check.status == "error" for check in checks)


def test_bump_vs_analytic_delta_flips_to_fail_when_delta_is_corrupted(bs_pricing_result, bs_sensitivity):
    corrupted = {**bs_pricing_result, "greeks": {**bs_pricing_result["greeks"], "delta": bs_pricing_result["greeks"]["delta"] * 1.05}}
    checks = _bump_vs_analytic_checks(corrupted, bs_sensitivity)
    delta_check = next(c for c in checks if c.name == "bump_vs_analytic_delta")
    vega_check = next(c for c in checks if c.name == "bump_vs_analytic_vega")
    assert delta_check.status == "fail"
    assert vega_check.status == "pass"


# ---------------------------------------------------------------------------
# Black-Scholes independent benchmark
# ---------------------------------------------------------------------------


def test_bs_benchmark_checks_pass_for_a_well_behaved_trade(bs_pricing_result):
    checks = _independent_benchmark_checks(bs_pricing_result, BS_VALUES)
    assert len(checks) == 6
    for check in checks:
        assert check.status == "pass", check.detail


def test_bs_benchmark_tolerance_widens_for_short_dated_fractional_T():
    values = {**BS_VALUES, "T": 1.4 / 365}
    pricing_result = price_european_option(**values)
    checks = _independent_benchmark_checks(pricing_result, values)
    price_check = next(c for c in checks if c.name == "benchmark_bs_price")
    assert price_check.status == "pass"
    assert price_check.tolerance > _BENCHMARK_ABS_FLOOR["price"]


# ---------------------------------------------------------------------------
# end-to-end dispatch: Black-Scholes
# ---------------------------------------------------------------------------


def test_run_validation_dispatches_black_scholes_checks(bs_pricing_result, bs_sensitivity):
    context = _context("Black-Scholes", BS_VALUES, bs_pricing_result, sensitivity=bs_sensitivity)
    checks = run_validation(context)
    assert len(checks) == 16
    names = {check.name for check in checks}
    assert {"put_call_parity", "benchmark_bs_price", "cross_engine_MCEuropeanEngine"} <= names


def test_run_validation_returns_empty_list_when_pricing_not_supported():
    context = _context("Black-Scholes", BS_VALUES, None, pricing_supported=False)
    assert run_validation(context) == []


# ---------------------------------------------------------------------------
# IRS par-rate NPV invariant
# ---------------------------------------------------------------------------


def test_irs_par_rate_invariant_passes_when_repriced_at_fair_rate(irs_pricing_result):
    assert _par_rate_npv_invariant_check(irs_pricing_result, IRS_VALUES).status == "pass"


def test_irs_par_rate_invariant_fails_on_a_corrupted_fair_rate(irs_pricing_result):
    corrupted = {**irs_pricing_result, "fair_rate": irs_pricing_result["fair_rate"] + 0.0001}
    check = _par_rate_npv_invariant_check(corrupted, IRS_VALUES)
    assert check.status == "fail"


# ---------------------------------------------------------------------------
# IRS curve-bootstrap consistency
# ---------------------------------------------------------------------------


def test_curve_reprices_input_instruments_passes_for_a_normal_curve(irs_pricing_result):
    check = _curve_bootstrap_consistency_check(irs_pricing_result, IRS_VALUES)
    assert check.status == "pass"
    assert check.actual < 1e-8


# ---------------------------------------------------------------------------
# IRS sign agreement + direction of risk - and the sign-bug regression tests
# ---------------------------------------------------------------------------


def test_irs_benchmark_sign_agreement_passes_against_the_fixed_challenger(irs_pricing_result):
    assert _sign_agreement_check(irs_pricing_result, IRS_VALUES).status == "pass"


def test_pre_fix_irs_closed_form_formula_would_have_failed_sign_agreement(irs_pricing_result):
    """Regression test for the sign bug fixed in pricing/irs_closed_form.py
    (compute_swap_npv's fixed_payer branches were swapped). Reconstructs
    the pre-fix formula inline and confirms it disagrees in sign with
    production - this is exactly what irs_benchmark_sign_agreement is
    designed to catch."""

    discount_factors = bootstrap_discount_factors(IRS_VALUES["curve_points"])["discount_factors"]
    valuation = compute_swap_npv(IRS_VALUES["notional"], IRS_VALUES["fixed_rate"], IRS_VALUES["fixed_payer"], discount_factors)
    pre_fix_npv = valuation["fixed_leg_pv"] - valuation["floating_leg_pv"]  # the old, swapped payer formula

    same_sign = (irs_pricing_result["npv"] > 0) == (pre_fix_npv > 0)
    assert not same_sign


def test_irs_direction_of_risk_passes_for_payer_and_receiver(irs_pricing_result):
    assert _direction_of_risk_check(irs_pricing_result, IRS_VALUES).status == "pass"

    receiver_values = {**IRS_VALUES, "fixed_payer": False}
    receiver_result = price_irs(**swap_kwargs(receiver_values))
    assert _direction_of_risk_check(receiver_result, receiver_values).status == "pass"


def test_pre_fix_irs_closed_form_formula_fails_its_own_direction_of_risk():
    """Second, independent regression test for the same sign bug - this one
    needs no reference to production at all, which is exactly why the
    review that found this bug asked for it: it's the check that would
    catch a payer/receiver inversion wherever it occurred."""

    discount_factors = bootstrap_discount_factors(IRS_VALUES["curve_points"])["discount_factors"]
    base = compute_swap_npv(IRS_VALUES["notional"], IRS_VALUES["fixed_rate"], True, discount_factors)
    bumped = compute_swap_npv(IRS_VALUES["notional"], IRS_VALUES["fixed_rate"] + 0.001, True, discount_factors)

    pre_fix_base_npv = base["fixed_leg_pv"] - base["floating_leg_pv"]
    pre_fix_bumped_npv = bumped["fixed_leg_pv"] - bumped["floating_leg_pv"]
    delta = pre_fix_bumped_npv - pre_fix_base_npv

    # A payer's NPV must FALL as fixed_rate rises; the pre-fix formula rises
    # instead (backwards), which is exactly the bug that was fixed.
    assert delta > 0


# ---------------------------------------------------------------------------
# IRS independent benchmark (informational only, never gating)
# ---------------------------------------------------------------------------


def test_irs_benchmark_checks_are_always_informational(irs_pricing_result):
    checks = _irs_benchmark_checks(irs_pricing_result, IRS_VALUES)
    assert len(checks) == 3
    assert all(check.status == "info" for check in checks)


def test_irs_benchmark_checks_error_when_curve_lacks_two_whole_year_points(irs_pricing_result):
    checks = _irs_benchmark_checks(irs_pricing_result, {**IRS_VALUES, "curve_points": [{"tenor": "1M", "rate": 0.05}]})
    assert len(checks) == 3
    assert all(check.status == "error" for check in checks)


def test_irs_benchmark_npv_reports_the_expected_post_fix_magnitude(irs_pricing_result):
    checks = _irs_benchmark_checks(irs_pricing_result, IRS_VALUES)
    npv_check = next(check for check in checks if check.name == "benchmark_irs_npv")
    # Probed post sign-fix: ~17 bps of notional (was 127 bps, opposite sign,
    # before the fix) - generous tolerance to absorb evaluation-date drift.
    assert abs(npv_check.actual) == pytest.approx(17.0, abs=5.0)


# ---------------------------------------------------------------------------
# IRS convention sensitivity
# ---------------------------------------------------------------------------


def test_convention_sensitivity_returns_checks_for_the_unused_day_counts(irs_pricing_result):
    checks = _convention_sensitivity_checks(irs_pricing_result, IRS_VALUES)
    assert len(checks) == 2
    assert all(check.status == "info" for check in checks)
    assert {check.name for check in checks} == {
        "convention_sensitivity_fixed_day_count_Actual_360",
        "convention_sensitivity_fixed_day_count_Actual_365Fixed",
    }


def test_convention_sensitivity_actual_360_matches_probed_magnitude(irs_pricing_result):
    checks = _convention_sensitivity_checks(irs_pricing_result, IRS_VALUES)
    check = next(c for c in checks if c.name == "convention_sensitivity_fixed_day_count_Actual_360")
    # Probed: ~16.3 bps of notional.
    assert abs(check.actual) == pytest.approx(16.3, abs=3.0)


# ---------------------------------------------------------------------------
# end-to-end dispatch: IRS
# ---------------------------------------------------------------------------


def test_run_validation_dispatches_irs_checks(irs_pricing_result):
    context = _context("Vanilla Fixed-vs-SOFR Interest Rate Swap model", IRS_VALUES, irs_pricing_result)
    checks = run_validation(context)
    assert len(checks) == 9
    names = {check.name for check in checks}
    assert {
        "irs_par_rate_npv_invariant",
        "curve_reprices_input_instruments",
        "irs_benchmark_sign_agreement",
        "irs_direction_of_risk",
    } <= names
