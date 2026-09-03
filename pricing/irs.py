# pricing/irs.py
#
# Deterministic vanilla fixed-vs-SOFR Interest Rate Swap pricing tool. No
# LLM involved - the model/product agents decide WHAT to price, this
# module does the arithmetic via QuantLib's OvernightIndexedSwap over a
# curve bootstrapped by pricing/curves.py.

from datetime import date, datetime
from typing import Literal

import QuantLib as ql

from pricing.curves import build_dual_curve
from pricing.engine import CurvePoints, PricingEngine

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
    notional: float,
    trade_date: str,
    effective_date: str,
    termination_date: str,
    fixed_rate: float,
    fixed_payer: bool,
    payment_frequency: Literal["Annual", "Semiannual", "Quarterly", "Monthly"],
    fixed_day_count: Literal["30/360", "Actual/360", "Actual/365Fixed"],
    float_day_count: Literal["30/360", "Actual/360", "Actual/365Fixed"],
    business_day_convention: Literal["ModifiedFollowing", "Following", "Preceding", "Unadjusted"],
    calendar: Literal["UnitedStates"],
    curve_points: CurvePoints,
    currency: str = "USD",
    floating_index: str = "SOFR",
    calc_date=None,
):
    """Price a vanilla fixed-vs-SOFR IRS and return its NPV, fair rate, and leg detail.

    Uses QuantLib's OvernightIndexedSwap (the correct swap type for a
    fixed-vs-compounded-overnight-rate swap - not VanillaSwap, which is for
    term-rate Libor/Euribor-style floating legs) over a
    DiscountingSwapEngine driven by the dual curve built in
    pricing/curves.py.

    The Literal annotations above are kept in sync with (and must match)
    _PAYMENT_TENORS/_DAY_COUNTS/_BUSINESS_DAY_CONVENTIONS/_CALENDARS'
    keys - agents/input_agent.py reads them to render each field as a
    select with the right options in the web input form, rather than
    guessing from an LLM-proposed "type". curve_points is annotated
    CurvePoints for the same reason: it's a list of {tenor, rate} dicts
    with its own dedicated "curve" UI (repeatable tenor/rate rows), not a
    plain number/text field.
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


ENGINE = PricingEngine(
    name="Vanilla Fixed-vs-SOFR Interest Rate Swap model",
    description=(
        "Vanilla fixed-vs-SOFR Interest Rate Swap (Overnight Indexed Swap), "
        "priced by discounting both legs over a curve bootstrapped from "
        "market SOFR quotes. Needs notional, currency, trade/effective/"
        "termination dates, fixed rate, payer direction, floating index, "
        "payment frequency, day count conventions, business day convention, "
        "calendar, and a set of SOFR curve points."
    ),
    price_fn=price_irs,
    kwargs_fn=swap_kwargs,
)
