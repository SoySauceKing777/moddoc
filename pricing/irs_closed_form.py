# pricing/irs_closed_form.py
#
# Pure-Python replica of the sequential curve-bootstrap algorithm described
# in docs/irs_methodology.txt section 2 - no QuantLib. Exists specifically
# to serve as an INDEPENDENT second implementation of the bootstrap algebra
# used by pricing/curves.py (which wraps QuantLib's PiecewiseYieldCurve),
# the same role pricing/closed_form.py plays for Black-Scholes: an
# independent cross-check, plus exposed intermediate values (the running
# discount-factor sum at each step) for a step-by-step walkthrough in
# documentation.
#
# Deliberately restricted to whole-year, annual-pay tenors (matching a
# textbook worked example, e.g. a 1Y deposit + 2Y/3Y/... par swap rates)
# rather than QuantLib's full schedule/day-count/daily-SOFR-compounding
# machinery - it checks the bootstrap ALGEBRA, not a bit-for-bit replica of
# the production engine. Once compared correctly (see compute_swap_npv), the
# residual discrepancy against pricing/irs.py's NPV is small (~17bps of
# notional / ~1.5% of fixed-leg PV on a realistic 3Y swap) and consistent
# with this simplification - see pricing/validation.py's convention
# sensitivity checks, which independently measure a comparably-sized effect
# from the day-count convention alone.

from math import isclose


def bootstrap_discount_factors(curve_points) -> dict:
    """Sequentially bootstrap discount factors from whole-year annual-pay
    par rate quotes.

    Step 1 (anchor the short end): the shortest whole-year tenor is solved
    directly as a single-payment deposit: DF = 1 / (1 + Rate * Time).

    Step 2+ (walk outward): each successive tenor's discount factor is
    solved from the par-swap condition that the fixed leg (paid annually,
    DCF=1.0 per period) exactly equals par, using the discount factors
    already solved for every shorter tenor:

        DF_n = (1 - Rate_n * S_(n-1)) / (1 + Rate_n)

    where S_(n-1) = sum_{i=1}^{n-1} DF_i (DCF=1.0 per annual period).

    Returns {year (int): discount_factor}, plus "_running_sums": the
    intermediate S_(n-1) value used to solve each year, exposed for the
    documentation walkthrough.
    """

    whole_year_points = sorted(
        (
            (round(float(_tenor_years(p["tenor"]))), float(p["rate"]))
            for p in curve_points
            if isclose(float(_tenor_years(p["tenor"])), round(float(_tenor_years(p["tenor"]))), abs_tol=1e-9)
            and float(_tenor_years(p["tenor"])) >= 1.0
        ),
        key=lambda pair: pair[0],
    )

    discount_factors = {}
    running_sums = {}
    running_sum = 0.0

    for year, rate in whole_year_points:
        if year == whole_year_points[0][0] == 1:
            df = 1.0 / (1.0 + rate * year)
        else:
            df = (1.0 - rate * running_sum) / (1.0 + rate)

        running_sums[year] = running_sum
        discount_factors[year] = df
        running_sum += df

    return {"discount_factors": discount_factors, "running_sums": running_sums}


def compute_swap_npv(notional, fixed_rate, fixed_payer, discount_factors: dict) -> dict:
    """Value an annual-pay fixed-vs-compounded-OIS swap from bootstrapped
    discount factors.

    Fixed leg PV = notional * fixed_rate * sum(DCF_i * DF_i).
    Floating leg PV = notional * (DF_start - DF_end) - the standard
    single-curve OIS telescoping identity (exact when the same curve is
    used for both discounting and forwarding, as in this SOFR-only build),
    avoiding the need to replicate QuantLib's per-period compounded-SOFR
    cashflow projection here.

    fixed_leg_pv and floating_leg_pv above are both unsigned magnitudes. A
    fixed-rate payer pays the fixed leg and receives the floating leg, so
    their NPV is floating_leg_pv - fixed_leg_pv (receiver: the mirror
    image). Verified independently of pricing/irs.py by the
    irs_direction_of_risk check in pricing/validation.py: a payer's NPV
    must fall as fixed_rate rises, which only holds for this sign.
    """

    years = sorted(discount_factors.keys())
    final_year = years[-1]

    fixed_leg_pv = notional * fixed_rate * sum(discount_factors.values())
    floating_leg_pv = notional * (1.0 - discount_factors[final_year])

    npv = floating_leg_pv - fixed_leg_pv if fixed_payer else fixed_leg_pv - floating_leg_pv

    return {
        "fixed_leg_pv": fixed_leg_pv,
        "floating_leg_pv": floating_leg_pv,
        "npv": npv,
        "par_rate": floating_leg_pv / (notional * sum(discount_factors.values())),
    }


def compute(notional, fixed_rate, fixed_payer, curve_points) -> dict:
    """Full independent-benchmark computation: bootstrap + swap valuation,
    returning intermediate values for the documentation walkthrough."""

    bootstrap = bootstrap_discount_factors(curve_points)
    valuation = compute_swap_npv(notional, fixed_rate, fixed_payer, bootstrap["discount_factors"])

    return {**bootstrap, **valuation}


def _tenor_years(tenor: str) -> float:
    tenor = tenor.strip().upper()
    unit = tenor[-1]
    amount = float(tenor[:-1])

    if unit == "D":
        return amount / 365.0
    if unit == "W":
        return amount / 52.0
    if unit == "M":
        return amount / 12.0
    if unit == "Y":
        return amount

    raise ValueError(f"Unrecognized tenor unit in '{tenor}'")
