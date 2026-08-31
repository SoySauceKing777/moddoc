# pricing/curves.py
#
# SOFR curve bootstrapping. Converts a set of market par SOFR OIS quotes
# into a continuous discount-factor curve via QuantLib's PiecewiseYieldCurve
# - the sequential, deposit-anchored/par-swap-equation bootstrap algorithm
# described in docs/irs_methodology.txt, walking outward from the shortest
# quoted tenor. Piecewise log-cubic interpolation on discount factors is
# used, falling back to log-linear where log-cubic isn't well-defined for
# the given quote set.

import QuantLib as ql

SOFR_SETTLEMENT_DAYS = 2


def bootstrap_sofr_curve(curve_points, calc_date=None) -> ql.YieldTermStructureHandle:
    """Bootstrap a SOFR discount curve from a list of {"tenor", "rate"} par quotes.

    `curve_points` example: [{"tenor": "1M", "rate": 0.0525}, {"tenor": "1Y", "rate": 0.045}, ...]
    """

    calc_date = calc_date or ql.Date.todaysDate()
    ql.Settings.instance().evaluationDate = calc_date

    index = ql.Sofr()

    helpers = [
        ql.OISRateHelper(
            SOFR_SETTLEMENT_DAYS,
            ql.Period(point["tenor"]),
            float(point["rate"]),
            index,
        )
        for point in curve_points
    ]

    try:
        curve = ql.PiecewiseLogCubicDiscount(calc_date, helpers, ql.Actual365Fixed())
    except RuntimeError:
        curve = ql.PiecewiseLogLinearDiscount(calc_date, helpers, ql.Actual365Fixed())

    curve.enableExtrapolation()

    return ql.YieldTermStructureHandle(curve)


def build_dual_curve(curve_points, calc_date=None):
    """Build the (discounting, forwarding) curve handle pair for a SOFR swap.

    Kept as two independently-bootstrapped handles - rather than one curve
    reused twice - so that indices requiring a genuinely separate
    discounting and forwarding curve (e.g. EURIBOR, SONIA, or
    cross-currency basis) can be added later without restructuring
    callers. For SOFR-only v1 both handles are bootstrapped from the same
    quote set and are numerically identical.
    """

    discounting_handle = bootstrap_sofr_curve(curve_points, calc_date)
    forwarding_handle = bootstrap_sofr_curve(curve_points, calc_date)

    return discounting_handle, forwarding_handle
