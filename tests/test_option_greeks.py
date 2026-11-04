"""The closed-form derivatives of the lognormal option value, held against
finite differences of the value function itself.

These tests touch no pricer, no subprocess and no workbook: they exist so that
a formula error in the analytic reference is caught here, by arithmetic, rather
than later as a mysterious disagreement in a validation run. Everything the
framework's sensitivity tests judge against comes out of `black_partials`, so
it is checked against the only other statement of the same model in this
module - `black76` - and against the identities the collapsed forms rely on.
"""

from __future__ import annotations

import math
from datetime import date, timedelta

import pytest

from independent_valuation import (black76, black_partials, norm_cdf, norm_pdf, option_greeks, option_terms,
                                   option_value, year_fraction)

DATES = {"valuation_date": "2026-10-12", "expiry_date": "2027-04-16", "day_count": "Actual365Fixed", "currency": "ZAR"}
BSM = {**DATES, "spot": 312.45, "strike": 300.0, "volatility": 0.24, "risk_free_rate": 0.0785,
       "dividend_yield": 0.031, "option_type": "call"}
GK_FACTORS = {**DATES, "delivery_date": "2027-04-20", "spot": 18.42, "strike": 18.0, "volatility": 0.17,
              "domestic_discount_factor": 0.9612, "foreign_discount_factor": 0.9978, "option_type": "call"}
GK_RATES = {**DATES, "delivery_date": "2027-04-20", "spot": 18.42, "strike": 18.0, "volatility": 0.17,
            "domestic_rate": 0.0742, "foreign_rate": 0.0043, "rate_compounding": "continuous", "option_type": "call"}
FORWARD = {**DATES, "delivery_date": "2027-04-16", "forward": 105.0, "strike": 100.0, "volatility": 0.2,
           "discount_factor": 0.965, "option_type": "call"}
TREE = {**DATES, "forward": 94.5, "strike": 90.0, "volatility": 0.28, "risk_free_rate": 0.0675, "steps": 30,
        "option_type": "call", "exercise_style": "american", "premium_style": "upfront", "terminal_smoothing": "none"}

# The raw inputs each measure can be the derivative in, most specific first.
# Which one applies depends on the adapter - rho moves a risk-free rate on an
# equity option and a domestic rate on an FX one, and delta moves a spot or a
# forward - so the input is found on the model, the way _measure_input does it,
# rather than assumed per measure.
INPUT_OF = {"delta": ("spot", "forward"), "gamma": ("spot", "forward"), "vega": ("volatility",),
            "rho": ("risk_free_rate", "domestic_rate"), "dividend_rho": ("dividend_yield",),
            "rho_foreign": ("foreign_rate",), "theta": ("valuation_date",),
            "domestic_discount_sensitivity": ("domestic_discount_factor",),
            "foreign_discount_sensitivity": ("foreign_discount_factor",),
            "discount_factor_sensitivity": ("discount_factor",)}


def input_of(p, measure):
    return next(name for name in INPUT_OF[measure] if name in p)


def limit_value(p):
    """The lattice's continuous limit: European Black-76 at the same inputs.
    The lattice's own value is American and discretised, which is why the
    framework records the limit for scale and never judges against it."""
    t = year_fraction(p["valuation_date"], p["expiry_date"], p["day_count"])
    phi = 1 if p["option_type"] == "call" else -1
    d = 1.0 if p["premium_style"] == "futures_style" else math.exp(-p["risk_free_rate"] * t)
    return black76(phi, p["forward"], p["strike"], p["volatility"] * math.sqrt(t), d)


def valued(adapter, p):
    return limit_value(p) if adapter == "crr_american_futures" else option_value(adapter, p)["value"]


def shifted(p, name, step):
    q = dict(p)
    if name == "valuation_date":
        q[name] = (date.fromisoformat(p[name]) + timedelta(days=step)).isoformat()
    else:
        q[name] = p[name] + step
    return q


def step_for(p, name, measure):
    if name == "valuation_date": return 1                       # dates move in whole days
    if name in ("spot", "forward"):
        # A second difference needs a step scaled to the spread of the
        # distribution, not to the price; see the note in the partials test.
        return (1e-3 * p[name] * p["volatility"]) if measure == "gamma" else 1e-5 * p[name]
    if name.endswith("discount_factor"): return 1e-6
    # A rate or a volatility. Not smaller: deep in the money the value is large
    # and its vega tiny, so the signal (vega * 2h) has to stay well clear of the
    # rounding floor (eps * value) or the difference measures noise.
    return 1e-6


def difference(adapter, p, name, measure):
    """The central difference of the value in `name`, in the units the measure
    is quoted in: per year for theta, per unit of the input otherwise."""
    h = step_for(p, name, measure)
    up, down = valued(adapter, shifted(p, name, h)), valued(adapter, shifted(p, name, -h))
    if name == "valuation_date":
        # Advancing the valuation date shortens the life, and theta is per
        # year of the model's own day count, so the span is measured not
        # assumed.
        span = year_fraction(shifted(p, name, -h)["valuation_date"], shifted(p, name, h)["valuation_date"], p["day_count"])
        return (up - down) / span
    if measure == "gamma": return (up - 2 * valued(adapter, p) + down) / (h * h)
    return (up - down) / (2 * h)


ADAPTERS = [("black_scholes_merton", BSM), ("garman_kohlhagen", GK_FACTORS), ("garman_kohlhagen", GK_RATES),
            ("black_forward", FORWARD), ("crr_american_futures", TREE)]


def tolerance_for(measure):
    """A whole-day step for theta and a second difference for gamma are coarser
    than a first difference in a continuous input, so each measure is held to
    what its own step can actually resolve."""
    return 1e-4 if measure == "theta" else 1e-5 if measure == "gamma" else 1e-6


# ---------------------------------------------------------------------------
# Every closed-form Greek against a finite difference of the value itself.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("adapter,inputs", ADAPTERS)
@pytest.mark.parametrize("option_type", ["call", "put"])
def test_every_greek_is_the_derivative_of_the_value_in_its_own_input(adapter, inputs, option_type):
    """The whole formula risk of this change, retired by arithmetic: each entry
    option_greeks returns is held against a central difference of the same
    adapter's own value function in the raw input it claims to be the
    derivative in. Nothing here touches a pricer, a workbook or a subprocess.
    """
    p = {**inputs, "option_type": option_type}
    greeks = option_greeks(adapter, p)
    assert greeks, (adapter, option_type)
    for measure, value in greeks.items():
        name = input_of(p, measure)
        assert value == pytest.approx(difference(adapter, p, name, measure), rel=tolerance_for(measure)), (adapter, measure)


@pytest.mark.parametrize("moneyness", [0.6, 0.9, 1.0, 1.1, 1.8])
@pytest.mark.parametrize("volatility", [0.05, 0.24, 0.85])
def test_the_bsm_greeks_hold_across_moneyness_and_volatility(moneyness, volatility):
    """The grid the plan asks for: in and out of the money, barely and heavily
    diffused. A formula that is right only at the money is not right."""
    p = {**BSM, "strike": BSM["spot"] / moneyness, "volatility": volatility}
    for measure, value in option_greeks("black_scholes_merton", p).items():
        measured = difference("black_scholes_merton", p, input_of(p, measure), measure)
        assert value == pytest.approx(measured, rel=tolerance_for(measure)), measure


# ---------------------------------------------------------------------------
# The two forms written out already collapsed.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("option_type", ["call", "put"])
def test_the_bsm_rho_equals_the_composed_form_it_was_collapsed_from(option_type):
    """rho is written as phi K t D Phi(phi d2) rather than composed, because the
    rate is in both the forward and the discount factor and the composition
    subtracts two nearly equal terms. This holds the collapsed form against the
    composition it came from, so a typo in it cannot pass unnoticed."""
    p = {**BSM, "option_type": option_type}
    t, forward, d = option_terms("black_scholes_merton", p)
    g = black_partials(1 if option_type == "call" else -1, forward, p["strike"], p["volatility"] * math.sqrt(t), d)
    composed = t * forward * g["dF"] - t * g["value"]
    assert option_greeks("black_scholes_merton", p)["rho"] == pytest.approx(composed, rel=1e-12)


@pytest.mark.parametrize("option_type", ["call", "put"])
def test_the_fx_discount_factor_sensitivities_equal_the_forms_they_were_collapsed_from(option_type):
    """The domestic factor is in both the discount factor and the forward, so
    its composition cancels the same way; the foreign factor is in the forward
    alone and is held here for symmetry."""
    p = {**GK_FACTORS, "option_type": option_type}
    t, forward, d = option_terms("garman_kohlhagen", p)
    g = black_partials(1 if option_type == "call" else -1, forward, p["strike"], p["volatility"] * math.sqrt(t), d)
    greeks = option_greeks("garman_kohlhagen", p)
    assert greeks["domestic_discount_sensitivity"] == pytest.approx(
        g["dD"] - forward * g["dF"] / p["domestic_discount_factor"], rel=1e-12)
    assert greeks["foreign_discount_sensitivity"] == pytest.approx(
        g["dF"] * p["spot"] / p["domestic_discount_factor"], rel=1e-12)


# ---------------------------------------------------------------------------
# The two times. The only test that catches using one for the other.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("option_type", ["call", "put"])
def test_an_fx_rate_greek_carries_the_delivery_time_not_the_expiry_time(option_type):
    """Garman-Kohlhagen has two distinct times: t runs to expiry and lives only
    inside sigma*sqrt(t), while td runs to delivery and lives in both discount
    factors and so in the forward. A rate reaches the value only through its own
    factor, so its Greek carries td. Substituting t is wrong on any option whose
    delivery is not its expiry - which is every deliverable FX option - and this
    holds that the time actually used is the right one.
    """
    p = {**GK_RATES, "option_type": option_type}
    t = year_fraction(p["valuation_date"], p["expiry_date"], p["day_count"])
    td = year_fraction(p["valuation_date"], p["delivery_date"], p["day_count"])
    assert td != t, "the fixture must deliver after it expires or this proves nothing"
    greeks = option_greeks("garman_kohlhagen", p)
    for measure in ("rho", "rho_foreign"):
        measured = difference("garman_kohlhagen", p, input_of(p, measure), measure)
        assert greeks[measure] == pytest.approx(measured, rel=tolerance_for(measure)), measure
        # The same figure formed with the expiry time instead is wrong by the
        # ratio of the two, so it could not have passed the assertion above.
        assert greeks[measure] * t / td != pytest.approx(measured, rel=tolerance_for(measure)), measure
    assert greeks["theta"] == pytest.approx(difference("garman_kohlhagen", p, "valuation_date", "theta"), rel=1e-4)


# ---------------------------------------------------------------------------
# What each adapter does not have.
# ---------------------------------------------------------------------------

def test_a_measure_with_no_closed_form_for_an_adapter_is_absent_not_zero():
    """A zero would read as a measured sensitivity of nothing. Absence says the
    model has no such derivative, which is what the framework then reports."""
    assert set(option_greeks("black_scholes_merton", BSM)) == {
        "delta", "gamma", "vega", "rho", "dividend_rho", "theta"}
    assert set(option_greeks("garman_kohlhagen", GK_FACTORS)) == {
        "delta", "gamma", "vega", "domestic_discount_sensitivity", "foreign_discount_sensitivity"}
    assert set(option_greeks("garman_kohlhagen", GK_RATES)) == {
        "delta", "gamma", "vega", "rho", "rho_foreign", "theta"}
    assert set(option_greeks("black_forward", FORWARD)) == {"delta", "gamma", "vega", "discount_factor_sensitivity"}
    assert set(option_greeks("crr_american_futures", TREE)) == {"delta", "gamma", "vega", "rho", "theta"}


def test_a_margined_lattice_has_no_rate_sensitivity_at_all():
    """A futures-style premium is settled by daily margining, so it is never
    discounted and the value does not depend on the rate. Here the zero is the
    answer, not a missing formula."""
    margined = {**TREE, "premium_style": "futures_style"}
    greeks = option_greeks("crr_american_futures", margined)
    assert greeks["rho"] == 0.0
    assert greeks["theta"] == pytest.approx(
        difference("crr_american_futures", margined, "valuation_date", "theta"), rel=1e-4)


def test_no_greeks_outside_the_closed_form_family_or_at_a_degenerate_limit():
    assert option_greeks("fixed_float_irs", {}) == {}
    assert option_greeks("black_scholes_cash_digital", BSM) == {}
    assert option_greeks("black_scholes_merton", {**BSM, "volatility": 0.0}) == {}
    assert option_greeks("black_scholes_merton", {**BSM, "expiry_date": BSM["valuation_date"]}) == {}

# (phi, forward, strike, stdev, discount): in and out of the money, barely and
# heavily diffused, discounted and undiscounted.
CASES = [(1, 100.0, 100.0, 0.20, 0.96), (-1, 100.0, 100.0, 0.20, 0.96),
         (1, 120.0, 100.0, 0.35, 1.00), (-1, 120.0, 100.0, 0.35, 1.00),
         (1, 80.0, 100.0, 0.08, 0.91), (-1, 80.0, 100.0, 0.08, 0.91),
         (1, 312.45, 300.0, 0.0173, 0.994), (-1, 2.5, 1.0, 0.9, 0.5)]


def central(f, x, h):
    return (f(x + h) - f(x - h)) / (2 * h)


@pytest.mark.parametrize("phi,forward,strike,stdev,discount", CASES)
def test_the_normal_helpers_reproduce_the_expressions_they_replaced(phi, forward, strike, stdev, discount):
    """The three duplicated lambdas and the one density are now one pair of
    functions; the arithmetic must be bit-for-bit what it was."""
    d1 = (math.log(forward / strike) + stdev * stdev / 2) / stdev
    assert norm_cdf(phi * d1) == (1 + math.erf(phi * d1 / math.sqrt(2))) / 2
    assert norm_pdf(d1) == math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)


@pytest.mark.parametrize("phi,forward,strike,stdev,discount", CASES)
def test_the_value_agrees_with_black76(phi, forward, strike, stdev, discount):
    g = black_partials(phi, forward, strike, stdev, discount)
    assert g["value"] == pytest.approx(black76(phi, forward, strike, stdev, discount), rel=1e-15)


@pytest.mark.parametrize("phi,forward,strike,stdev,discount", CASES)
def test_each_partial_is_the_derivative_of_the_value_in_its_own_variable(phi, forward, strike, stdev, discount):
    g = black_partials(phi, forward, strike, stdev, discount)
    value = lambda f=forward, v=stdev, d=discount: black76(phi, f, strike, v, d)
    assert g["dF"] == pytest.approx(central(lambda f: value(f=f), forward, 1e-5 * forward), rel=1e-6)
    # A second difference divides by h squared, so the step that suits a first
    # difference leaves it dominated by cancellation (its floor is eps/h^2)
    # while a step chosen to avoid that over-truncates. The scale that balances
    # them is the spread of the distribution, F*stdev, not the forward: the
    # same step of 1e-3 F is far too small on a wide lognormal and far too
    # large on a nearly deterministic one. This is the tradeoff the framework's
    # own extrapolation exists to manage, met here in the test rather than in
    # the formula.
    second = 1e-3 * forward * stdev
    assert g["dFF"] == pytest.approx((value(f=forward + second) - 2 * g["value"] + value(f=forward - second)) / (second * second),
                                     rel=1e-5)
    assert g["dstdev"] == pytest.approx(central(lambda v: value(v=v), stdev, 1e-7), rel=1e-6)
    # V is homogeneous of degree one in the discount factor, so this one is exact.
    assert g["dD"] == pytest.approx(central(lambda d: value(d=d), discount, 1e-4), rel=1e-12)


@pytest.mark.parametrize("phi,forward,strike,stdev,discount", CASES)
def test_the_density_identity_the_collapsed_vega_rests_on(phi, forward, strike, stdev, discount):
    """`dstdev` is D F n(d1), which is only the derivative because
    F n(d1) = K n(d2) makes the two density terms collapse into one. If that
    identity ever fails to hold the collapsed form is silently wrong."""
    g = black_partials(phi, forward, strike, stdev, discount)
    assert forward * norm_pdf(g["d1"]) == pytest.approx(strike * norm_pdf(g["d2"]), rel=1e-12)


@pytest.mark.parametrize("stdev,forward,strike", [(0.0, 100.0, 100.0), (-0.1, 100.0, 100.0),
                                                  (0.2, 0.0, 100.0), (0.2, 100.0, 0.0), (0.2, -1.0, 100.0)])
def test_no_partials_exist_at_a_degenerate_limit(stdev, forward, strike):
    """With no volatility, no time left, or no positive forward or strike the
    value is a discounted intrinsic payoff and has no derivative. None says so;
    a zero would read as a measured sensitivity of nothing."""
    assert black_partials(1, forward, strike, stdev, 0.96) is None


def test_a_put_delta_is_the_call_delta_less_the_discount_factor():
    """Parity differentiated once, as an independent statement of dF."""
    call = black_partials(1, 105.0, 100.0, 0.25, 0.97)
    put = black_partials(-1, 105.0, 100.0, 0.25, 0.97)
    assert put["dF"] == pytest.approx(call["dF"] - 0.97, rel=1e-13)
    assert put["dFF"] == pytest.approx(call["dFF"], rel=1e-13)
    assert put["dstdev"] == pytest.approx(call["dstdev"], rel=1e-13)
