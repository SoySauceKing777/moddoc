# pricing/blackscholes.py
#
# Deterministic Black-Scholes pricing tool. No LLM involved here -
# the model/product agents decide WHAT to price, this module does the
# arithmetic via QuantLib's analytic European engine.

from typing import Literal

import QuantLib as ql

from pricing.engine import PricingEngine


def build_vanilla_option_and_process(
    option_type,
    S,
    K,
    r,
    q,
    sigma,
    T,
    calc_date=None,
):
    """Construct (but do not price) a VanillaOption and its
    BlackScholesMertonProcess, without setting a pricing engine.

    Shared by price_european_option (below, which sets
    AnalyticEuropeanEngine) and pricing/validation.py's cross-engine
    reconciliation checks (FD grid, binomial tree, Monte Carlo), so
    production pricing and cross-checking always price the exact same
    option/process construction - no drift between what's priced and what's
    validated.
    """

    calc_date = calc_date or ql.Date.todaysDate()
    ql.Settings.instance().evaluationDate = calc_date

    calendar = ql.NullCalendar()
    day_count = ql.Actual365Fixed()
    maturity_date = calc_date + int(round(T * 365))

    ql_option_type = ql.Option.Call if option_type.lower() == "call" else ql.Option.Put
    payoff = ql.PlainVanillaPayoff(ql_option_type, K)
    exercise = ql.EuropeanExercise(maturity_date)
    option = ql.VanillaOption(payoff, exercise)

    spot_handle = ql.QuoteHandle(ql.SimpleQuote(S))
    rate_curve = ql.YieldTermStructureHandle(
        ql.FlatForward(calc_date, r, day_count)
    )
    dividend_curve = ql.YieldTermStructureHandle(
        ql.FlatForward(calc_date, q, day_count)
    )
    vol_curve = ql.BlackVolTermStructureHandle(
        ql.BlackConstantVol(calc_date, calendar, sigma, day_count)
    )

    process = ql.BlackScholesMertonProcess(
        spot_handle, dividend_curve, rate_curve, vol_curve
    )

    return option, process, calc_date, maturity_date


def price_european_option(
    option_type: Literal["call", "put"],
    S: float,
    K: float,
    r: float,
    q: float,
    sigma: float,
    T: float,
    calc_date=None,
):
    """Price a vanilla European option and return its price and Greeks.

    Uses QuantLib's closed-form AnalyticEuropeanEngine over a
    BlackScholesMertonProcess - no numerical approximation involved.

    Parameters are named after the canonical Black-Scholes symbols
    (S, K, r, q, sigma, T - see docs/options_methodology.txt) rather than
    spelled-out names, matching price_irs's convention, so that a
    parameter's own name is a self-describing schema: agents/input_agent.py
    introspects this signature directly (inspect.signature) to determine
    which fields are required, instead of maintaining a separate hardcoded
    list that could drift out of sync with it. The type annotations are
    part of that same schema - agents/input_agent.py reads them to decide
    how each field renders in the web input form (option_type as a
    call/put select, not a numeric field).
    """

    option, process, calc_date, maturity_date = build_vanilla_option_and_process(
        option_type, S, K, r, q, sigma, T, calc_date
    )
    option.setPricingEngine(ql.AnalyticEuropeanEngine(process))

    return {
        "price": option.NPV(),
        "greeks": {
            "delta": option.delta(),
            "gamma": option.gamma(),
            "vega": option.vega(),
            "theta": option.theta(),
            "rho": option.rho(),
        },
        "engine": "AnalyticEuropeanEngine",
        "calculation_date": calc_date.ISO(),
        "maturity_date": maturity_date.ISO(),
        "inputs_used": {
            "option_type": option_type,
            "S": S,
            "K": K,
            "r": r,
            "q": q,
            "sigma": sigma,
            "T": T,
        },
    }


def compute_price_vs_spot_curve(base_inputs: dict, spot_range_pct=0.3, steps=21) -> dict:
    """Price the option across a range of spot prices around the base case."""

    base_spot = float(base_inputs["S"])
    low = base_spot * (1 - spot_range_pct)
    span = 2 * spot_range_pct * base_spot

    spots = [low + i * span / (steps - 1) for i in range(steps)]
    prices = [
        price_european_option(
            base_inputs.get("option_type", "call"),
            spot,
            float(base_inputs["K"]),
            float(base_inputs["r"]),
            float(base_inputs.get("q", 0.0)),
            float(base_inputs["sigma"]),
            float(base_inputs["T"]),
        )["price"]
        for spot in spots
    ]

    return {"spots": spots, "prices": prices}


def compute_greeks_table(base_inputs: dict, vol_bumps=(-0.05, 0.0, 0.05)) -> dict:
    """Greeks/price at the base case and under small volatility shocks.

    Used to ground the documentation's Limitations section in how
    sensitive the price actually is to a mis-estimated volatility input.
    """

    rows = []

    for bump in vol_bumps:
        bumped_vol = float(base_inputs["sigma"]) + bump

        result = price_european_option(
            base_inputs.get("option_type", "call"),
            float(base_inputs["S"]),
            float(base_inputs["K"]),
            float(base_inputs["r"]),
            float(base_inputs.get("q", 0.0)),
            bumped_vol,
            float(base_inputs["T"]),
        )

        rows.append({"vol_bump": bump, "volatility": bumped_vol, "price": result["price"], **result["greeks"]})

    return {"vol_scenarios": rows}


def bs_kwargs(values: dict) -> dict:
    """Cast context.input_values (untyped - it may arrive as raw JSON/form
    strings) into properly-typed keyword arguments for price_european_option.
    Mirrors swap_kwargs() in pricing/irs.py.
    """

    return {
        "option_type": values.get("option_type", "call"),
        "S": float(values["S"]),
        "K": float(values["K"]),
        "r": float(values["r"]),
        "q": float(values.get("q", 0.0)),
        "sigma": float(values["sigma"]),
        "T": float(values["T"]),
    }


ENGINE = PricingEngine(
    name="Black-Scholes",
    description=(
        "Vanilla European call/put option, priced via QuantLib's closed-form "
        "AnalyticEuropeanEngine over a BlackScholesMertonProcess. Needs spot, "
        "strike, time to maturity, volatility, risk-free rate, dividend yield, "
        "and option type."
    ),
    price_fn=price_european_option,
    kwargs_fn=bs_kwargs,
)
