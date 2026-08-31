# pricing/irs.py
#
# Deterministic vanilla fixed-vs-SOFR Interest Rate Swap pricing tool. No
# LLM involved - the model/product agents decide WHAT to price, this
# module does the arithmetic via QuantLib's OvernightIndexedSwap over a
# curve bootstrapped by pricing/curves.py.

from datetime import date, datetime

import QuantLib as ql

from pricing.curves import build_dual_curve

# Canonical input schema for vanilla fixed-vs-SOFR IRS. InputAgent
# normalizes/validates its LLM output against this list, the same way it
# already does for BLACK_SCHOLES_REQUIRED_INPUTS, so the web UI can always
# build a correct form and this module always receives the keys it
# expects. Split into trade-level contractual terms (never autofetched)
# and the market curve_points input (never a contract term) - see
# docs/irs_methodology.txt section 4.
IRS_REQUIRED_INPUTS = [
    {
        "name": "Notional",
        "symbol": "notional",
        "type": "number",
        "required": True,
        "description": "Reference principal amount used to size interest payments. Never physically exchanged.",
    },
    {
        "name": "Currency",
        "symbol": "currency",
        "type": "select",
        "required": True,
        "options": ["USD"],
        "description": "Currency of the notional and both legs' cash flows. SOFR is a USD rate, so v1 supports USD only.",
    },
    {
        "name": "Trade Date",
        "symbol": "trade_date",
        "type": "date",
        "required": True,
        "description": "Date the swap was agreed, e.g. 2026-08-26.",
    },
    {
        "name": "Effective Date",
        "symbol": "effective_date",
        "type": "date",
        "required": True,
        "description": "Date the swap begins accruing interest, e.g. 2026-08-28.",
    },
    {
        "name": "Termination Date",
        "symbol": "termination_date",
        "type": "date",
        "required": True,
        "description": "Maturity date on which the swap ends, e.g. 2031-08-28.",
    },
    {
        "name": "Fixed Rate",
        "symbol": "fixed_rate",
        "type": "number",
        "required": True,
        "description": "Constant contractual rate paid by the Fixed Rate Payer, as a decimal, e.g. 0.045 for 4.50%.",
    },
    {
        "name": "Fixed Payer",
        "symbol": "fixed_payer",
        "type": "boolean",
        "required": True,
        "description": "True if the framework's counterparty pays the fixed leg; False if it pays floating (SOFR).",
    },
    {
        "name": "Floating Index",
        "symbol": "floating_index",
        "type": "select",
        "required": True,
        "options": ["SOFR"],
        "description": "Benchmark index referenced by the floating leg. This build supports SOFR only.",
    },
    {
        "name": "Payment Frequency",
        "symbol": "payment_frequency",
        "type": "select",
        "required": True,
        "options": ["Annual", "Semiannual", "Quarterly", "Monthly"],
        "description": "Interval at which both legs settle interest payments.",
    },
    {
        "name": "Fixed Leg Day Count",
        "symbol": "fixed_day_count",
        "type": "select",
        "required": True,
        "options": ["30/360", "Actual/360", "Actual/365Fixed"],
        "description": "Year-fraction convention applied to the fixed leg.",
    },
    {
        "name": "Floating Leg Day Count",
        "symbol": "float_day_count",
        "type": "select",
        "required": True,
        "options": ["Actual/360", "Actual/365Fixed", "30/360"],
        "description": "Year-fraction convention applied to the SOFR leg.",
    },
    {
        "name": "Business Day Convention",
        "symbol": "business_day_convention",
        "type": "select",
        "required": True,
        "options": ["ModifiedFollowing", "Following", "Preceding", "Unadjusted"],
        "description": "Rule for adjusting a scheduled date that falls on a non-business day.",
    },
    {
        "name": "Calendar",
        "symbol": "calendar",
        "type": "select",
        "required": True,
        "options": ["UnitedStates"],
        "description": "Business centre/holiday calendar used to determine valid business days.",
    },
    {
        "name": "SOFR Curve Points",
        "symbol": "curve_points",
        "type": "curve",
        "required": True,
        "description": (
            "Market par SOFR rate quotes used to bootstrap the discount/forwarding curve - "
            "a list of {tenor, rate} pairs, e.g. "
            '[{"tenor": "1M", "rate": 0.0525}, {"tenor": "1Y", "rate": 0.045}, {"tenor": "2Y", "rate": 0.045}]. '
            "Market-observable, not a term of the specific trade being valued."
        ),
    },
]

IRS_SYMBOLS = {item["symbol"] for item in IRS_REQUIRED_INPUTS}

_DAY_COUNTS = {
    "30/360": ql.Thirty360(ql.Thirty360.BondBasis),
    "Actual/360": ql.Actual360(),
    "Actual/365Fixed": ql.Actual365Fixed(),
}

_BUSINESS_DAY_CONVENTIONS = {
    "ModifiedFollowing": ql.ModifiedFollowing,
    "Following": ql.Following,
    "Preceding": ql.Preceding,
    "Unadjusted": ql.Unadjusted,
}

_PAYMENT_TENORS = {
    "Annual": ql.Period(1, ql.Years),
    "Semiannual": ql.Period(6, ql.Months),
    "Quarterly": ql.Period(3, ql.Months),
    "Monthly": ql.Period(1, ql.Months),
}

_CALENDARS = {
    "UnitedStates": ql.UnitedStates(ql.UnitedStates.SOFR),
}


def is_vanilla_irs(model_name: str) -> bool:
    """Whether the identified model is one this pricing tool supports."""

    if not model_name or not isinstance(model_name, str):
        return False

    normalized = model_name.strip().lower()

    return any(
        keyword in normalized
        for keyword in ("interest rate swap", "irs", "sofr swap", "overnight indexed swap", "ois swap")
    )


def _to_ql_date(value) -> ql.Date:
    if isinstance(value, ql.Date):
        return value

    if isinstance(value, (date, datetime)):
        d = value
    else:
        d = datetime.strptime(str(value).strip(), "%Y-%m-%d").date()

    return ql.Date(d.day, d.month, d.year)


def price_irs(
    notional,
    trade_date,
    effective_date,
    termination_date,
    fixed_rate,
    fixed_payer,
    payment_frequency,
    fixed_day_count,
    float_day_count,
    business_day_convention,
    calendar,
    curve_points,
    currency="USD",
    floating_index="SOFR",
    calc_date=None,
):
    """Price a vanilla fixed-vs-SOFR IRS and return its NPV, fair rate, and leg detail.

    Uses QuantLib's OvernightIndexedSwap (the correct swap type for a
    fixed-vs-compounded-overnight-rate swap - not VanillaSwap, which is for
    term-rate Libor/Euribor-style floating legs) over a
    DiscountingSwapEngine driven by the dual curve built in
    pricing/curves.py.
    """

    if floating_index != "SOFR":
        raise ValueError(f"Unsupported floating index '{floating_index}'; this build supports SOFR only.")

    calc_date = _to_ql_date(calc_date) if calc_date else ql.Date.todaysDate()
    ql.Settings.instance().evaluationDate = calc_date

    ql_calendar = _CALENDARS[calendar]
    ql_convention = _BUSINESS_DAY_CONVENTIONS[business_day_convention]
    ql_fixed_dc = _DAY_COUNTS[fixed_day_count]
    ql_float_dc = _DAY_COUNTS[float_day_count]
    ql_payment_tenor = _PAYMENT_TENORS[payment_frequency]

    ql_effective_date = _to_ql_date(effective_date)
    ql_termination_date = _to_ql_date(termination_date)

    discounting_handle, forwarding_handle = build_dual_curve(curve_points, calc_date)

    sofr_index = ql.Sofr(forwarding_handle)

    schedule = ql.Schedule(
        ql_effective_date,
        ql_termination_date,
        ql_payment_tenor,
        ql_calendar,
        ql_convention,
        ql_convention,
        ql.DateGeneration.Backward,
        False,
    )

    swap_type = ql.OvernightIndexedSwap.Payer if fixed_payer else ql.OvernightIndexedSwap.Receiver

    swap = ql.OvernightIndexedSwap(
        swap_type,
        float(notional),
        schedule,
        float(fixed_rate),
        ql_fixed_dc,
        sofr_index,
    )

    swap.setPricingEngine(ql.DiscountingSwapEngine(discounting_handle))

    return {
        "npv": swap.NPV(),
        "fair_rate": swap.fairRate(),
        "fixed_leg_npv": swap.fixedLegNPV(),
        "floating_leg_npv": swap.overnightLegNPV(),
        "fixed_leg_bps": swap.fixedLegBPS(),
        "engine": "DiscountingSwapEngine (OvernightIndexedSwap, SOFR)",
        "calculation_date": calc_date.ISO(),
        "effective_date": ql_effective_date.ISO(),
        "termination_date": ql_termination_date.ISO(),
        "inputs_used": {
            "notional": notional,
            "currency": currency,
            "trade_date": str(trade_date),
            "effective_date": str(effective_date),
            "termination_date": str(termination_date),
            "fixed_rate": fixed_rate,
            "fixed_payer": fixed_payer,
            "floating_index": floating_index,
            "payment_frequency": payment_frequency,
            "fixed_day_count": fixed_day_count,
            "float_day_count": float_day_count,
            "business_day_convention": business_day_convention,
            "calendar": calendar,
            "curve_points": curve_points,
        },
    }


def compute_dv01(base_inputs: dict, bump=0.0001) -> dict:
    """Parallel DV01/PV01: NPV change under a uniform 1bp parallel shift of
    every quoted curve point, via bump-and-reprice - the same approach
    agents/sensitivity_agent.py already uses for option spot/vol shocks.
    Key-rate/bucketed durations are out of scope for this build.
    """

    base_result = price_irs(**swap_kwargs(base_inputs))
    base_npv = base_result["npv"]

    bumped_points = [
        {"tenor": point["tenor"], "rate": float(point["rate"]) + bump}
        for point in base_inputs["curve_points"]
    ]
    bumped_inputs = {**base_inputs, "curve_points": bumped_points}
    bumped_npv = price_irs(**swap_kwargs(bumped_inputs))["npv"]

    return {
        "base_npv": base_npv,
        "bumped_npv": bumped_npv,
        "bump_bps": bump * 10000,
        "dv01": bumped_npv - base_npv,
    }


def swap_kwargs(values: dict) -> dict:
    return {
        "notional": float(values["notional"]),
        "trade_date": values["trade_date"],
        "effective_date": values["effective_date"],
        "termination_date": values["termination_date"],
        "fixed_rate": float(values["fixed_rate"]),
        "fixed_payer": bool(values["fixed_payer"]),
        "payment_frequency": values["payment_frequency"],
        "fixed_day_count": values["fixed_day_count"],
        "float_day_count": values["float_day_count"],
        "business_day_convention": values["business_day_convention"],
        "calendar": values["calendar"],
        "curve_points": values["curve_points"],
        "currency": values.get("currency", "USD"),
        "floating_index": values.get("floating_index", "SOFR"),
    }
