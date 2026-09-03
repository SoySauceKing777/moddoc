# pricing/validation.py
#
# Structured, falsifiable validation checks for the pricing pipeline -
# put-call parity, engine sanity at limiting cases, cross-engine
# reconciliation against genuinely independent QuantLib numerical methods
# (FD grid, binomial tree, Monte Carlo), bump-vs-analytic Greeks, curve
# bootstrap consistency, economics-derived invariants (par-rate NPV,
# direction-of-risk), and independent-benchmark cross-checks against the
# from-scratch closed-form replicas in pricing/closed_form.py and
# pricing/irs_closed_form.py.
#
# Every check returns a ValidationCheck - never raw pass/fail text - so
# agents/documentation_agent.py can render real numbers instead of static
# governance boilerplate. Pure functions over plain dicts, no dependency on
# context.py or any agent, mirroring how pricing/closed_form.py and
# pricing/irs_closed_form.py are already pure.

from dataclasses import dataclass
from math import exp, sqrt
from typing import Optional

import QuantLib as ql

from pricing.blackscholes import build_vanilla_option_and_process, price_european_option
from pricing.closed_form import compute as closed_form_compute
from pricing.curves import bootstrap_sofr_curve_with_helpers
from pricing.irs import _DAY_COUNTS, _to_ql_date, is_vanilla_irs, price_irs, swap_kwargs
from pricing.irs_closed_form import compute as irs_closed_form_compute


@dataclass
class ValidationCheck:
    name: str
    category: str  # "invariant" | "limiting_case" | "cross_engine" |
                    # "independent_benchmark" | "convention_sensitivity"
    status: str  # "pass" | "fail" | "error" | "info"
    detail: str
    actual: Optional[float] = None
    tolerance: Optional[float] = None
    tolerance_units: Optional[str] = None
    explanation: Optional[str] = None


def _pct_diff(a, b):
    if a == 0:
        return abs(b - a) * 100

    return abs((b - a) / a) * 100


def _format_pct(pct):
    if pct is None:
        return "N/A"

    return f"{pct:.8f}%"


def run_validation(context) -> list:
    """Every structured validation check applicable to this run."""

    if not context.pricing_supported:
        return []

    if is_vanilla_irs(context.model):
        return _irs_checks(context.pricing_result, context.input_values)

    # A third pricing/*.py engine (exporting ENGINE) needs its own branch
    # added here explicitly - it fails safe today via ValidationAgent's
    # outer try/except, but silently (a single "validation_internal_error"
    # check), so don't forget to extend this dispatcher.
    return _black_scholes_checks(context.pricing_result, context.input_values, context.sensitivity)


# ---------------------------------------------------------------------------
# Black-Scholes checks (16 total: 1 invariant + 4 limiting_case + 5 cross_engine
# + 6 independent_benchmark)
# ---------------------------------------------------------------------------

_PUT_CALL_PARITY_TOLERANCE = 1e-6


def _put_call_parity_check(values):
    try:
        S, K, r = float(values["S"]), float(values["K"]), float(values["r"])
        q = float(values.get("q", 0.0))
        sigma, T = float(values["sigma"]), float(values["T"])
    except (KeyError, ValueError, TypeError) as error:
        return ValidationCheck(name="put_call_parity", category="invariant", status="error", detail=str(error))

    call = price_european_option("call", S, K, r, q, sigma, T)
    put = price_european_option("put", S, K, r, q, sigma, T)

    # Use QuantLib's realized T (rounded to a whole number of days) so the
    # date-rounding effect - a benchmark-category concern, see
    # _independent_benchmark_checks below - doesn't leak into this
    # invariant and inflate its apparent noise floor.
    realized_T = round(T * 365) / 365
    lhs = call["price"] - put["price"]
    rhs = S * exp(-q * realized_T) - K * exp(-r * realized_T)
    diff = abs(lhs - rhs)
    status = "pass" if diff <= _PUT_CALL_PARITY_TOLERANCE else "fail"

    return ValidationCheck(
        name="put_call_parity",
        category="invariant",
        status=status,
        detail=(
            f"C - P = {lhs:.8f} vs S*e^(-qT) - K*e^(-rT) = {rhs:.8f} "
            f"(realized T={realized_T:.6f}), diff={diff:.2e}"
        ),
        actual=diff,
        tolerance=_PUT_CALL_PARITY_TOLERANCE,
        tolerance_units="absolute",
        explanation=(
            "A narrow plumbing check, not a full model validation: put-call parity is "
            "vol-independent, so it confirms discounting, forward construction, and payoff "
            "sign-handling are correct, but it cannot by itself catch a volatility or "
            "vol-convention error."
        ),
    )


_LIMITING_CASE_TOLERANCE = 1e-6
_LIMITING_CASE_BASE = {"K": 100.0, "r": 0.03, "q": 0.0, "sigma": 0.20, "T": 1.0}


def _limiting_case_checks():
    K, r, q, sigma, T = (_LIMITING_CASE_BASE[key] for key in ("K", "r", "q", "sigma", "T"))
    realized_T = round(T * 365) / 365
    discounted_spot_factor = exp(-q * realized_T)
    discounted_strike_factor = exp(-r * realized_T)

    def discounted_intrinsic(S):
        return S * discounted_spot_factor - K * discounted_strike_factor

    # Deep ITM/OTM and near-zero-vol scenarios are two independent limiting
    # mechanisms (extreme moneyness vs. vanishing volatility) that both
    # converge on the same discounted-intrinsic-value target, and both push
    # normal-CDF well past its ~+/-8 saturation point - the target is exact
    # at these synthetic inputs, not approximate.
    scenarios = [
        ("limiting_case_deep_itm_call", K * 100.0, sigma, discounted_intrinsic),
        ("limiting_case_deep_otm_call", K / 100.0, sigma, lambda S: 0.0),
        ("limiting_case_near_zero_vol_itm", K * 1.5, 1e-6, discounted_intrinsic),
        ("limiting_case_near_zero_vol_otm", K / 2.0, 1e-6, lambda S: 0.0),
    ]

    checks = []

    for name, S, this_sigma, target_fn in scenarios:
        result = price_european_option("call", S, K, r, q, this_sigma, T)
        target = target_fn(S)
        diff = abs(result["price"] - target)
        status = "pass" if diff <= _LIMITING_CASE_TOLERANCE else "fail"

        checks.append(
            ValidationCheck(
                name=name,
                category="limiting_case",
                status=status,
                detail=f"price={result['price']:.8f} vs discounted-intrinsic target={target:.8f}, diff={diff:.2e}",
                actual=diff,
                tolerance=_LIMITING_CASE_TOLERANCE,
                tolerance_units="absolute",
            )
        )

    return checks


_CROSS_ENGINE_BUILDERS = {
    "FdBlackScholesVanillaEngine": lambda process: ql.FdBlackScholesVanillaEngine(process, 100, 100),
    "BinomialCRRVanillaEngine": lambda process: ql.BinomialCRRVanillaEngine(process, 200),
}
_CROSS_ENGINE_PRICE_TOLERANCE_PCT = 0.25
_MC_SEEDS = (42, 43, 44)
_MC_SAMPLES = 32767
_MC_SIGMA_TOLERANCE = 3.0


def _cross_engine_price_checks(pricing_result, values):
    try:
        option_type = values.get("option_type", "call")
        S, K, r = float(values["S"]), float(values["K"]), float(values["r"])
        q = float(values.get("q", 0.0))
        sigma, T = float(values["sigma"]), float(values["T"])
        calc_date = _to_ql_date(pricing_result["calculation_date"])
    except (KeyError, ValueError, TypeError) as error:
        names = list(_CROSS_ENGINE_BUILDERS) + ["MCEuropeanEngine"]
        return [
            ValidationCheck(name=f"cross_engine_{name}", category="cross_engine", status="error", detail=str(error))
            for name in names
        ]

    analytic_price = pricing_result["price"]
    checks = []

    for name, build_engine in _CROSS_ENGINE_BUILDERS.items():
        try:
            option, process, _, _ = build_vanilla_option_and_process(option_type, S, K, r, q, sigma, T, calc_date)
            option.setPricingEngine(build_engine(process))
            npv = option.NPV()
            pct_diff = _pct_diff(analytic_price, npv)
            status = "pass" if pct_diff <= _CROSS_ENGINE_PRICE_TOLERANCE_PCT else "fail"

            checks.append(
                ValidationCheck(
                    name=f"cross_engine_{name}",
                    category="cross_engine",
                    status=status,
                    detail=(
                        f"AnalyticEuropeanEngine={analytic_price:.6f} vs {name}={npv:.6f} "
                        f"({_format_pct(pct_diff)} relative)"
                    ),
                    actual=pct_diff,
                    tolerance=_CROSS_ENGINE_PRICE_TOLERANCE_PCT,
                    tolerance_units="%",
                )
            )
        except (RuntimeError, ValueError, TypeError) as error:
            checks.append(
                ValidationCheck(name=f"cross_engine_{name}", category="cross_engine", status="error", detail=str(error))
            )

    try:
        npvs, errs = [], []

        for seed in _MC_SEEDS:
            option, process, _, _ = build_vanilla_option_and_process(option_type, S, K, r, q, sigma, T, calc_date)
            option.setPricingEngine(
                ql.MCEuropeanEngine(process, "pseudorandom", timeSteps=1, requiredSamples=_MC_SAMPLES, seed=seed)
            )
            npvs.append(option.NPV())
            errs.append(option.errorEstimate())

        mean_npv = sum(npvs) / len(npvs)
        combined_se = sqrt(sum(e ** 2 for e in errs)) / len(errs)
        n_sigma = abs(mean_npv - analytic_price) / combined_se if combined_se else float("inf")
        status = "pass" if n_sigma <= _MC_SIGMA_TOLERANCE else "fail"

        checks.append(
            ValidationCheck(
                name="cross_engine_MCEuropeanEngine",
                category="cross_engine",
                status=status,
                detail=(
                    f"AnalyticEuropeanEngine={analytic_price:.6f} vs MCEuropeanEngine "
                    f"(3-seed aggregate, seeds {_MC_SEEDS}, {_MC_SAMPLES} samples each)="
                    f"{mean_npv:.6f} +/- {combined_se:.6f} ({n_sigma:.2f} standard errors away)"
                ),
                actual=n_sigma,
                tolerance=_MC_SIGMA_TOLERANCE,
                tolerance_units="standard errors (3-seed aggregate)",
                explanation=(
                    "Uses a fixed, reproducible 3-seed aggregate (seeds 42/43/44) rather than a "
                    "single draw - a lone seed compared to a 3-sigma band is a regression test "
                    "against one sample path, not a statistical guarantee. Averaging 3 independent "
                    "seeds shrinks the combined standard error by roughly sqrt(3) versus any "
                    "individual seed."
                ),
            )
        )
    except (RuntimeError, ValueError, TypeError) as error:
        checks.append(
            ValidationCheck(name="cross_engine_MCEuropeanEngine", category="cross_engine", status="error", detail=str(error))
        )

    return checks


_BUMP_TOLERANCE_PCT = 0.5


def _bump_check(name, analytic_value, fd_value, label):
    pct_diff = _pct_diff(analytic_value, fd_value)
    status = "pass" if pct_diff <= _BUMP_TOLERANCE_PCT else "fail"

    return ValidationCheck(
        name=name,
        category="cross_engine",
        status=status,
        detail=f"Analytic {label}={analytic_value:.6f} vs finite-difference {label}={fd_value:.6f} ({_format_pct(pct_diff)} relative)",
        actual=pct_diff,
        tolerance=_BUMP_TOLERANCE_PCT,
        tolerance_units="%",
    )


def _bump_vs_analytic_checks(pricing_result, sensitivity):
    if not sensitivity or "spot_curve" not in sensitivity or "greeks_table" not in sensitivity:
        detail = "No sensitivity data available to cross-check Greeks against (context.sensitivity missing or malformed)."

        return [
            ValidationCheck(name="bump_vs_analytic_delta", category="cross_engine", status="error", detail=detail),
            ValidationCheck(name="bump_vs_analytic_vega", category="cross_engine", status="error", detail=detail),
        ]

    checks = []

    try:
        spots = sensitivity["spot_curve"]["spots"]
        prices = sensitivity["spot_curve"]["prices"]
        mid = len(spots) // 2
        fd_delta = (prices[mid + 1] - prices[mid - 1]) / (spots[mid + 1] - spots[mid - 1])
        checks.append(_bump_check("bump_vs_analytic_delta", pricing_result["greeks"]["delta"], fd_delta, "delta"))
    except (KeyError, IndexError, ZeroDivisionError, TypeError) as error:
        checks.append(ValidationCheck(name="bump_vs_analytic_delta", category="cross_engine", status="error", detail=str(error)))

    try:
        rows = sensitivity["greeks_table"]["vol_scenarios"]
        fd_vega = (rows[2]["price"] - rows[0]["price"]) / (rows[2]["volatility"] - rows[0]["volatility"])
        checks.append(_bump_check("bump_vs_analytic_vega", pricing_result["greeks"]["vega"], fd_vega, "vega"))
    except (KeyError, IndexError, ZeroDivisionError, TypeError) as error:
        checks.append(ValidationCheck(name="bump_vs_analytic_vega", category="cross_engine", status="error", detail=str(error)))

    return checks


_BENCHMARK_ABS_FLOOR = {"price": 1e-6, "delta": 1e-8, "gamma": 1e-8, "vega": 1e-6, "theta": 1e-6, "rho": 1e-6}
_BENCHMARK_TOLERANCE_MULTIPLIER = 5.0


def _independent_benchmark_checks(pricing_result, values):
    try:
        option_type = values.get("option_type", "call")
        S, K, r = float(values["S"]), float(values["K"]), float(values["r"])
        q = float(values.get("q", 0.0))
        sigma, T = float(values["sigma"]), float(values["T"])
    except (KeyError, ValueError, TypeError) as error:
        return [
            ValidationCheck(name=f"benchmark_bs_{metric}", category="independent_benchmark", status="error", detail=str(error))
            for metric in ("price", "delta", "gamma", "vega", "theta", "rho")
        ]

    # Self-calibrated tolerance: evaluating the closed-form challenger at
    # both the raw T and QuantLib's realized T (day-count rounding to a
    # whole number of days) isolates the exact, principled size of the
    # date-rounding effect for this run - no engine involved - rather than
    # using a fixed magic percentage that breaks down for short-dated trades.
    realized_T = round(T * 365) / 365
    cf_raw = closed_form_compute(option_type, S, K, r, q, sigma, T)
    cf_realized = closed_form_compute(option_type, S, K, r, q, sigma, realized_T)

    metrics = [("price", pricing_result["price"], cf_raw["price"], cf_realized["price"])] + [
        (greek, pricing_result["greeks"][greek], cf_raw[greek], cf_realized[greek])
        for greek in ("delta", "gamma", "vega", "theta", "rho")
    ]

    checks = []

    for metric, ql_value, cf_raw_value, cf_realized_value in metrics:
        date_rounding_effect = abs(cf_raw_value - cf_realized_value)
        tolerance = max(_BENCHMARK_ABS_FLOOR[metric], _BENCHMARK_TOLERANCE_MULTIPLIER * date_rounding_effect)
        diff = abs(ql_value - cf_realized_value)
        status = "pass" if diff <= tolerance else "fail"

        checks.append(
            ValidationCheck(
                name=f"benchmark_bs_{metric}",
                category="independent_benchmark",
                status=status,
                detail=(
                    f"QuantLib (AnalyticEuropeanEngine) {metric}={ql_value:.10f} vs closed-form "
                    f"replica={cf_realized_value:.10f}, diff={diff:.2e}"
                ),
                actual=diff,
                tolerance=tolerance,
                tolerance_units="absolute",
                explanation=(
                    f"Tolerance is self-calibrated per run: evaluating the closed-form challenger at "
                    f"both raw T={T} and QuantLib's realized T={realized_T:.6f} isolates the exact "
                    f"size of the date-rounding effect for this run ({date_rounding_effect:.2e} for "
                    f"price); tolerance = {_BENCHMARK_TOLERANCE_MULTIPLIER:.0f}x that, floored at a "
                    f"per-metric noise floor."
                )
                if metric == "price"
                else None,
            )
        )

    return checks


def _black_scholes_checks(pricing_result, values, sensitivity):
    checks = [_put_call_parity_check(values)]
    checks.extend(_limiting_case_checks())
    checks.extend(_cross_engine_price_checks(pricing_result, values))
    checks.extend(_bump_vs_analytic_checks(pricing_result, sensitivity))
    checks.extend(_independent_benchmark_checks(pricing_result, values))

    return checks


# ---------------------------------------------------------------------------
# IRS checks (9 total: 4 invariant + 3 independent_benchmark + 2 convention_sensitivity)
# ---------------------------------------------------------------------------

_PAR_RATE_INVARIANT_TOLERANCE_BPS = 0.01


def _par_rate_npv_invariant_check(pricing_result, values):
    try:
        par_values = {**values, "fixed_rate": pricing_result["fair_rate"]}
        par_result = price_irs(**swap_kwargs(par_values), calc_date=pricing_result["calculation_date"])
        notional = float(values["notional"])
        npv_bps = par_result["npv"] / notional * 10000
        status = "pass" if abs(npv_bps) <= _PAR_RATE_INVARIANT_TOLERANCE_BPS else "fail"

        return ValidationCheck(
            name="irs_par_rate_npv_invariant",
            category="invariant",
            status=status,
            detail=(
                f"Repricing at fair_rate={pricing_result['fair_rate']:.6f} gives NPV="
                f"{par_result['npv']:.6f} ({npv_bps:.6f} bps of notional)"
            ),
            actual=abs(npv_bps),
            tolerance=_PAR_RATE_INVARIANT_TOLERANCE_BPS,
            tolerance_units="bps of notional",
            explanation=(
                "Carries the primary NPV-correctness claim for this model - the independent-"
                "benchmark NPV comparison below is informational only, not a gate."
            ),
        )
    except (KeyError, ValueError, TypeError, IndexError) as error:
        return ValidationCheck(name="irs_par_rate_npv_invariant", category="invariant", status="error", detail=str(error))


_CURVE_CONSISTENCY_TOLERANCE = 1e-8


def _curve_bootstrap_consistency_check(pricing_result, values):
    try:
        curve_points = values["curve_points"]
        calc_date = _to_ql_date(pricing_result["calculation_date"])
        handle, helpers = bootstrap_sofr_curve_with_helpers(curve_points, calc_date)
        curve = handle.currentLink()
        curve.discount(calc_date + 1)  # force lazy bootstrap before impliedQuote() is valid

        max_diff = 0.0
        details = []

        for point, helper in zip(curve_points, helpers):
            implied = helper.impliedQuote()
            input_rate = float(point["rate"])
            diff = abs(implied - input_rate)
            max_diff = max(max_diff, diff)
            details.append(f"{point['tenor']}: input={input_rate:.8f} implied={implied:.8f} diff={diff:.2e}")

        status = "pass" if max_diff <= _CURVE_CONSISTENCY_TOLERANCE else "fail"

        return ValidationCheck(
            name="curve_reprices_input_instruments",
            category="invariant",
            status=status,
            detail="; ".join(details),
            actual=max_diff,
            tolerance=_CURVE_CONSISTENCY_TOLERANCE,
            tolerance_units="absolute (rate units)",
            explanation=(
                "Standard curve-bootstrap-validation test: every input quote must be exactly "
                "recovered by pricing its own instrument off the bootstrapped curve. Genuinely "
                "uncorrelated with the swap-pricing layer below - catches a broken curve even if "
                "the swap valuation logic downstream is fine."
            ),
        )
    except (KeyError, ValueError, TypeError, RuntimeError) as error:
        return ValidationCheck(name="curve_reprices_input_instruments", category="invariant", status="error", detail=str(error))


_SIGN_AGREEMENT_NEAR_PAR_FLOOR_BPS = 0.5


def _sign_agreement_check(pricing_result, values):
    try:
        cf = irs_closed_form_compute(
            float(values["notional"]), float(values["fixed_rate"]), bool(values["fixed_payer"]), values["curve_points"]
        )
        notional = float(values["notional"])
        prod_npv_bps = pricing_result["npv"] / notional * 10000 if notional else 0.0
        cf_npv_bps = cf["npv"] / notional * 10000 if notional else 0.0

        if abs(prod_npv_bps) < _SIGN_AGREEMENT_NEAR_PAR_FLOOR_BPS or abs(cf_npv_bps) < _SIGN_AGREEMENT_NEAR_PAR_FLOOR_BPS:
            return ValidationCheck(
                name="irs_benchmark_sign_agreement",
                category="invariant",
                status="info",
                detail=(
                    f"production NPV={pricing_result['npv']:.2f}, challenger NPV={cf['npv']:.2f} - "
                    f"too close to par for sign to be a meaningful signal"
                ),
            )

        same_sign = (pricing_result["npv"] > 0) == (cf["npv"] > 0)
        status = "pass" if same_sign else "fail"

        return ValidationCheck(
            name="irs_benchmark_sign_agreement",
            category="invariant",
            status=status,
            detail=(
                f"production NPV={pricing_result['npv']:.2f} vs challenger NPV={cf['npv']:.2f} - "
                f"{'same' if same_sign else 'OPPOSITE'} sign"
            ),
            explanation=(
                "Tolerance-free by construction: only the sign needs to agree, not the magnitude "
                "(see the informational benchmark checks below for that). This is the check that "
                "would catch a payer/receiver sign inversion in production, independent of the "
                "magnitude-only benchmark comparisons below."
            ),
        )
    except (KeyError, ValueError, TypeError, IndexError) as error:
        return ValidationCheck(name="irs_benchmark_sign_agreement", category="invariant", status="error", detail=str(error))


_DIRECTION_OF_RISK_BUMP = 0.001  # 10bp
_DIRECTION_OF_RISK_FLOOR = 1.0  # absolute NPV units - below this, sign can't be verified


def _direction_of_risk_check(pricing_result, values):
    try:
        base_result = price_irs(**swap_kwargs(values), calc_date=pricing_result["calculation_date"])
        bumped_values = {**values, "fixed_rate": float(values["fixed_rate"]) + _DIRECTION_OF_RISK_BUMP}
        bumped_result = price_irs(**swap_kwargs(bumped_values), calc_date=pricing_result["calculation_date"])
        delta = bumped_result["npv"] - base_result["npv"]

        if abs(delta) < _DIRECTION_OF_RISK_FLOOR:
            return ValidationCheck(
                name="irs_direction_of_risk",
                category="invariant",
                status="error",
                detail=f"NPV showed no measurable sensitivity to a 10bp fixed-rate bump (delta={delta:.6f}) - cannot verify sign",
            )

        fixed_payer = bool(values["fixed_payer"])
        expect_negative = fixed_payer
        is_negative = delta < 0
        status = "pass" if is_negative == expect_negative else "fail"

        return ValidationCheck(
            name="irs_direction_of_risk",
            category="invariant",
            status=status,
            detail=(
                f"{'Payer' if fixed_payer else 'Receiver'} NPV moved {delta:+.2f} under a 10bp "
                f"fixed-rate increase (base={base_result['npv']:.2f}, bumped={bumped_result['npv']:.2f}) "
                f"- expected {'a decrease' if fixed_payer else 'an increase'}"
            ),
            actual=delta,
            explanation=(
                "Derived purely from economics (paying more fixed leaves a payer worse off, a "
                "receiver better off), using only price_irs - no challenger involved. The only "
                "check in the suite that would catch a payer/receiver inversion in production itself."
            ),
        )
    except (KeyError, ValueError, TypeError, IndexError) as error:
        return ValidationCheck(name="irs_direction_of_risk", category="invariant", status="error", detail=str(error))


def _irs_benchmark_checks(pricing_result, values):
    try:
        cf = irs_closed_form_compute(
            float(values["notional"]), float(values["fixed_rate"]), bool(values["fixed_payer"]), values["curve_points"]
        )
        notional = float(values["notional"])
    except (KeyError, ValueError, TypeError, IndexError) as error:
        return [
            ValidationCheck(name=f"benchmark_irs_{metric}", category="independent_benchmark", status="error", detail=str(error))
            for metric in ("npv", "fair_rate", "fixed_leg_pv")
        ]

    npv_diff = pricing_result["npv"] - cf["npv"]
    npv_diff_bps = npv_diff / notional * 10000 if notional else None
    npv_pct_of_leg = (
        abs(npv_diff) / abs(pricing_result["fixed_leg_npv"]) * 100 if pricing_result.get("fixed_leg_npv") else None
    )
    rate_pct_diff = _pct_diff(pricing_result["fair_rate"], cf["par_rate"])
    leg_pct_diff = _pct_diff(abs(pricing_result["fixed_leg_npv"]), cf["fixed_leg_pv"])

    explanation = (
        "Reported as a materiality figure, not a pass/fail gate: pricing/irs_closed_form.py "
        "simplifies to whole-year, annual-pay periods with a single-curve OIS telescoping "
        "identity, versus pricing/irs.py's real schedule, day count, and business-day "
        "conventions. This residual is consistent with the day-count materiality measured "
        "directly by the convention-sensitivity checks below (a comparably-sized effect from "
        "the day-count convention alone) - the sign, not the magnitude, is what's gated (see "
        "irs_benchmark_sign_agreement above); a fixed pass/fail threshold on the magnitude here "
        "would either be vacuous or trip on this same expected structural difference every run."
    )

    return [
        ValidationCheck(
            name="benchmark_irs_npv",
            category="independent_benchmark",
            status="info",
            detail=(
                f"QuantLib NPV={pricing_result['npv']:.2f} vs closed-form replica NPV={cf['npv']:.2f} "
                f"(diff={npv_diff_bps:.2f} bps of notional"
                + (f", {npv_pct_of_leg:.2f}% of fixed-leg PV)" if npv_pct_of_leg is not None else ")")
            ),
            actual=npv_diff_bps,
            tolerance_units="bps of notional",
            explanation=explanation,
        ),
        ValidationCheck(
            name="benchmark_irs_fair_rate",
            category="independent_benchmark",
            status="info",
            detail=(
                f"QuantLib fair_rate={pricing_result['fair_rate']:.6f} vs closed-form "
                f"par_rate={cf['par_rate']:.6f} ({_format_pct(rate_pct_diff)} relative)"
            ),
            actual=rate_pct_diff,
            tolerance_units="%",
        ),
        ValidationCheck(
            name="benchmark_irs_fixed_leg_pv",
            category="independent_benchmark",
            status="info",
            detail=(
                f"QuantLib |fixed_leg_npv|={abs(pricing_result['fixed_leg_npv']):.2f} vs closed-form "
                f"fixed_leg_pv={cf['fixed_leg_pv']:.2f} ({_format_pct(leg_pct_diff)} relative)"
            ),
            actual=leg_pct_diff,
            tolerance_units="%",
        ),
    ]


def _convention_sensitivity_checks(pricing_result, values):
    checks = []
    current_dc = values.get("fixed_day_count", "30/360")

    try:
        notional = float(values["notional"])
    except (KeyError, ValueError, TypeError) as error:
        return [
            ValidationCheck(
                name=f"convention_sensitivity_fixed_day_count_{dc.replace('/', '_')}",
                category="convention_sensitivity",
                status="error",
                detail=str(error),
            )
            for dc in _DAY_COUNTS
            if dc != current_dc
        ]

    for dc in _DAY_COUNTS:
        if dc == current_dc:
            continue

        name = f"convention_sensitivity_fixed_day_count_{dc.replace('/', '_')}"

        try:
            alt_values = {**values, "fixed_day_count": dc}
            alt_result = price_irs(**swap_kwargs(alt_values), calc_date=pricing_result["calculation_date"])
            npv_delta_bps = (alt_result["npv"] - pricing_result["npv"]) / notional * 10000
            rate_delta_bps = (alt_result["fair_rate"] - pricing_result["fair_rate"]) * 10000

            checks.append(
                ValidationCheck(
                    name=name,
                    category="convention_sensitivity",
                    status="info",
                    detail=(
                        f"If fixed_day_count were '{dc}' instead of '{current_dc}': NPV would move "
                        f"{npv_delta_bps:+.2f} bps of notional, fair rate {rate_delta_bps:+.2f} bps"
                    ),
                    actual=npv_delta_bps,
                    tolerance_units="bps of notional",
                )
            )
        except (KeyError, ValueError, TypeError, IndexError) as error:
            checks.append(
                ValidationCheck(name=name, category="convention_sensitivity", status="error", detail=str(error))
            )

    return checks


def _irs_checks(pricing_result, values):
    return [
        _par_rate_npv_invariant_check(pricing_result, values),
        _curve_bootstrap_consistency_check(pricing_result, values),
        _sign_agreement_check(pricing_result, values),
        _direction_of_risk_check(pricing_result, values),
        *_irs_benchmark_checks(pricing_result, values),
        *_convention_sensitivity_checks(pricing_result, values),
    ]
