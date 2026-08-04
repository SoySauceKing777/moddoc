# pricing/blackscholes.py
#
# Deterministic Black-Scholes pricing tool. No LLM involved here -
# the model/product agents decide WHAT to price, this module does the
# arithmetic via QuantLib's analytic European engine.

import QuantLib as ql


# Canonical input schema for vanilla Black-Scholes European options.
# InputAgent normalizes/validates its LLM output against this list so
# the web UI can always build a correct form and this module always
# receives the keys it expects.
BLACK_SCHOLES_REQUIRED_INPUTS = [
    {
        "name": "Spot Price",
        "symbol": "S",
        "type": "number",
        "required": True,
        "description": "Current market price of the underlying asset.",
    },
    {
        "name": "Strike Price",
        "symbol": "K",
        "type": "number",
        "required": True,
        "description": "Exercise price of the option.",
    },
    {
        "name": "Time to Maturity",
        "symbol": "T",
        "type": "number",
        "required": True,
        "description": "Years until expiration, e.g. 0.5 for six months.",
    },
    {
        "name": "Volatility",
        "symbol": "sigma",
        "type": "number",
        "required": True,
        "description": "Annualized volatility of the underlying's returns, e.g. 0.2 for 20%.",
    },
    {
        "name": "Risk-Free Rate",
        "symbol": "r",
        "type": "number",
        "required": True,
        "description": "Continuously compounded annualized risk-free interest rate.",
    },
    {
        "name": "Dividend Yield",
        "symbol": "q",
        "type": "number",
        "required": False,
        "description": "Continuous annualized dividend yield of the underlying, 0 if none.",
    },
    {
        "name": "Option Type",
        "symbol": "option_type",
        "type": "select",
        "required": True,
        "options": ["call", "put"],
        "description": "Whether the option is a call or a put.",
    },
]

BLACK_SCHOLES_SYMBOLS = {item["symbol"] for item in BLACK_SCHOLES_REQUIRED_INPUTS}


def is_vanilla_black_scholes(model_name: str) -> bool:
    """Whether the identified model is one this pricing tool supports."""

    if not model_name or not isinstance(model_name, str):
        return False

    normalized = model_name.strip().lower()

    return any(
        keyword in normalized
        for keyword in ("black-scholes", "black scholes", "bsm", "european")
    )


def price_european_option(
    option_type,
    spot,
    strike,
    risk_free_rate,
    dividend_yield,
    volatility,
    maturity_years,
    calc_date=None,
):
    """Price a vanilla European option and return its price and Greeks.

    Uses QuantLib's closed-form AnalyticEuropeanEngine over a
    BlackScholesMertonProcess - no numerical approximation involved.
    """

    calc_date = calc_date or ql.Date.todaysDate()
    ql.Settings.instance().evaluationDate = calc_date

    calendar = ql.NullCalendar()
    day_count = ql.Actual365Fixed()
    maturity_date = calc_date + int(round(maturity_years * 365))

    ql_option_type = ql.Option.Call if option_type.lower() == "call" else ql.Option.Put
    payoff = ql.PlainVanillaPayoff(ql_option_type, strike)
    exercise = ql.EuropeanExercise(maturity_date)
    option = ql.VanillaOption(payoff, exercise)

    spot_handle = ql.QuoteHandle(ql.SimpleQuote(spot))
    rate_curve = ql.YieldTermStructureHandle(
        ql.FlatForward(calc_date, risk_free_rate, day_count)
    )
    dividend_curve = ql.YieldTermStructureHandle(
        ql.FlatForward(calc_date, dividend_yield, day_count)
    )
    vol_curve = ql.BlackVolTermStructureHandle(
        ql.BlackConstantVol(calc_date, calendar, volatility, day_count)
    )

    process = ql.BlackScholesMertonProcess(
        spot_handle, dividend_curve, rate_curve, vol_curve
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
            "S": spot,
            "K": strike,
            "r": risk_free_rate,
            "q": dividend_yield,
            "sigma": volatility,
            "T": maturity_years,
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
