"""Registered QuantLib adapters. No code, dates or conventions are guessed."""
from __future__ import annotations
import json
import math
import subprocess
import sys
from datetime import date

COMMON = ("valuation_date", "currency")
ADAPTERS = {
    "black_scholes_merton": {"label": "Black-Scholes-Merton", "required": COMMON + ("expiry_date", "day_count", "spot", "strike", "volatility", "risk_free_rate", "dividend_yield", "option_type"), "family": "black_scholes"},
    "garman_kohlhagen": {"label": "Garman-Kohlhagen FX", "required": COMMON + ("expiry_date", "delivery_date", "day_count", "spot", "strike", "volatility", "domestic_discount_factor", "foreign_discount_factor", "option_type"), "family": "black_scholes"},
    "black_forward": {"label": "Forward Black", "required": COMMON + ("expiry_date", "delivery_date", "day_count", "forward", "strike", "volatility", "discount_factor", "option_type"), "family": "black_scholes"},
    "fixed_float_irs": {"label": "Fixed/floating IRS", "required": COMMON + ("discount_curve", "legs", "settlement_date", "include_settlement_date_flows"), "family": "interest_rate_swap"},
    "term_basis_swap": {"label": "Term-index basis swap", "required": COMMON + ("discount_curve", "legs", "settlement_date", "include_settlement_date_flows"), "family": "interest_rate_swap"},
    # A lone fixed leg is its own model, not a swap missing a half. Registering
    # it stops a one-legged workbook being priced through a two-legged adapter
    # with an invented counter-leg, which would compare against a number the
    # workbook never computed.
    "fixed_leg_pv": {"label": "Fixed-rate cashflow stream", "required": COMMON + ("discount_curve", "legs", "settlement_date", "include_settlement_date_flows"), "family": "interest_rate_swap"},
    "floating_leg_pv": {"label": "Term-index floating cashflow stream", "required": COMMON + ("discount_curve", "legs", "settlement_date", "include_settlement_date_flows"), "family": "interest_rate_swap"},
    # A documentation-only family: no pricer, scenarios or independent method
    # are registered, so every consumer takes its fail-closed branch - blocked
    # numericals naming the family, documentation from the researched card.
    # `card_label` is the researched canonical model name where it differs
    # from the short adapter label; card matching accepts either, exactly.
    "cds_hazard_rate": {"label": "Hazard-rate CDS", "card_label": "Hazard-Rate (Reduced-Form Intensity) Model for CDS Pricing",
                        "required": COMMON + ("settlement_date", "reference_entity", "notional", "premium_spread", "recovery_rate", "credit_curve", "discount_curve"), "family": "credit_default_swap"},
}
# Leg shape per adapter: how many, of which types. The pricing path builds an
# `ql.Swap` from whatever legs it is given, so one leg needs no new engine.
LEG_SHAPES = {"fixed_float_irs": ["fixed", "floating"], "term_basis_swap": ["floating", "floating"],
              "fixed_leg_pv": ["fixed"], "floating_leg_pv": ["floating"]}
# Which source-report template a pricing-run report is written from, by family.
# A family with no entry gets the generic layout, never another family's.
FAMILY_TEMPLATES = {"interest_rate_swap": "cash_flow_discount", "black_scholes": "black_scholes"}


def family_of(adapter):
    """The dispatch key for every per-family branch; None for unknown adapters."""
    return ADAPTERS.get(adapter, {}).get("family")
FX_FACTORS = ("domestic_discount_factor", "foreign_discount_factor")
FX_RATES = ("domestic_rate", "foreign_rate", "rate_compounding")
ADAPTERS["garman_kohlhagen"]["alternative_inputs"] = {
    "replaces": FX_FACTORS, "with": FX_RATES,
    "condition": "Both rates must be explicitly continuously compounded to the delivery date",
}

# How big a difference is, said plainly. This is a description of SIZE and never
# a verdict: `status` stays gated on a reviewer-approved tolerance policy,
# because the framework must not claim a pass nobody signed off. The bands are
# calibrated against figures this repository actually produces - a workbook and
# QuantLib agreeing to 1.2e-15 is arithmetic noise, while a Murex figure
# transcribed from a PDF at four decimal places lands around 5.6e-5.
MATERIALITY_SCALE = "moddoc.materiality.v1"
MATERIALITY_BANDS = (("negligible", 1e-6), ("minor", 1e-4), ("material", 1e-2), ("severe", None))
# Used only when the reference is zero and a relative difference is undefined.
# This ladder has no unit awareness, so a result banded this way carries
# `basis: "absolute"` and the report prints the unit beside it.
MATERIALITY_ABSOLUTE_BANDS = (("negligible", 1e-9), ("minor", 1e-6), ("material", 1e-2), ("severe", None))


def band_for(measure, bands):
    for name, upper in bands:
        if upper is None or abs(measure) <= upper: return name, upper
    return bands[-1][0], bands[-1][1]


def requirements(adapter, inputs):
    if adapter not in ADAPTERS: return ["Unsupported pricing adapter"]
    if not isinstance(inputs, dict): return ["Inputs must be an object"]
    from workbook_specification import missing
    required = ADAPTERS[adapter]["required"]
    if adapter == "garman_kohlhagen":
        has_factors = any(inputs.get(k) is not None for k in FX_FACTORS)
        has_rates = any(inputs.get(k) is not None for k in FX_RATES[:2])
        if has_rates and not has_factors:
            required = tuple(k for k in required if k not in FX_FACTORS) + FX_RATES
    issues = [f"Missing input: {k}" for k in required if missing(inputs.get(k))]
    if adapter == "garman_kohlhagen":
        if has_rates and has_factors:
            issues.append("Supply FX discount factors or rates, not both representations")
        if has_rates and inputs.get("rate_compounding") != "continuous":
            issues.append("FX rates require explicit continuous compounding")
    for k in ("valuation_date", "expiry_date", "delivery_date", "settlement_date"):
        if k in inputs:
            try: date.fromisoformat(inputs[k])
            except (TypeError, ValueError): issues.append(f"{k}: expected ISO date")
    if "legs" in inputs:
        if not isinstance(inputs["legs"], list) or any(not isinstance(x, dict) for x in inputs["legs"]):
            return issues + ["legs: expected array of leg objects"]
        shape = LEG_SHAPES.get(adapter, ["fixed", "floating"])
        if len(inputs["legs"]) != len(shape):
            issues.append(f"Exactly {'one leg' if len(shape)==1 else 'two legs'} required")
        for n, leg in enumerate(inputs["legs"]):
            needed = ["type", "payer", "notional", "schedule", "day_count", "calendar", "payment_convention"]
            needed += ["rate"] if leg.get("type") == "fixed" else ["index", "tenor", "fixing_days", "forward_curve", "fixings", "spread", "gearing"]
            issues += [f"legs[{n}].{k}: required" for k in needed if missing(leg.get(k))]
        kinds = sorted(str(x.get("type", "")) for x in inputs["legs"])
        if kinds != sorted(shape): issues.append("Leg types do not match adapter")
        # A two-legged swap nets one payer against one receiver. A lone stream
        # has nothing to net, so its direction is whatever the workbook states.
        if len(shape) == 2 and sum(bool(x.get("payer")) for x in inputs["legs"]) != 1:
            issues.append("Exactly one pay leg required")
    return issues


def _price(request):
    import QuantLib as ql
    if ql.__version__ != "1.43": raise ValueError("Validated QuantLib version is 1.43")
    adapter, p = request["adapter"], request["inputs"]
    from workbook_specification import validate_inputs
    issues = validate_inputs(adapter, p)
    if issues: raise ValueError("; ".join(issues))
    def qdate(value):
        d = date.fromisoformat(value)
        return ql.Date(d.day, d.month, d.year)
    def dc(value):
        types = {"Actual365Fixed": ql.Actual365Fixed, "Actual360": ql.Actual360,
                 "Thirty360BondBasis": lambda: ql.Thirty360(ql.Thirty360.BondBasis)}
        if value not in types: raise ValueError(f"Unsupported day count: {value}")
        return types[value]()
    def calendar(value):
        types = {"NullCalendar": ql.NullCalendar, "SouthAfrica": ql.SouthAfrica,
                 "TARGET": ql.TARGET, "UnitedKingdom": ql.UnitedKingdom,
                 "UnitedStatesSettlement": lambda: ql.UnitedStates(ql.UnitedStates.Settlement)}
        if value not in types: raise ValueError(f"Unsupported calendar: {value}")
        return types[value]()
    conventions = {"Following": ql.Following, "ModifiedFollowing": ql.ModifiedFollowing, "Preceding": ql.Preceding, "Unadjusted": ql.Unadjusted}
    asof = qdate(p["valuation_date"])
    ql.Settings.instance().evaluationDate = asof
    ql.Settings.instance().enforcesTodaysHistoricFixings = True
    ql.IndexManager.instance().clearHistories()
    def number(value, name, positive=False):
        if isinstance(value, bool): raise ValueError(f"{name}: numeric value required")
        result = float(value)
        if not math.isfinite(result) or (positive and result <= 0): raise ValueError(f"{name}: invalid number")
        return result
    def curve(data):
        if data.get("type") == "flat_continuous":
            return ql.YieldTermStructureHandle(ql.FlatForward(asof, number(data["rate"], "flat rate"), dc(data["day_count"]), ql.Continuous))
        if data.get("interpolation") != "log_linear_discount": raise ValueError("Curve interpolation must explicitly be log_linear_discount")
        dates = [qdate(d) for d in data["dates"]]
        factors = [number(x, "discount factor", True) for x in data["discount_factors"]]
        if len(dates) < 2 or len(dates) != len(factors) or dates[0] != asof or factors[0] != 1 or any(a >= b for a,b in zip(dates, dates[1:])):
            raise ValueError("Curve requires increasing dated nodes starting at valuation date with discount factor 1")
        return ql.YieldTermStructureHandle(ql.DiscountCurve(dates, factors, dc(data["day_count"])))
    pricer = FAMILY_PRICERS.get(family_of(adapter))
    if pricer is None:
        # Fail closed: an unregistered family must never ride another family's
        # mathematics. Its slot carries the coverage gap instead of a number.
        raise ValueError(f"No pricing implementation is registered for model family '{family_of(adapter)}'")
    helpers = {"qdate": qdate, "dc": dc, "calendar": calendar, "conventions": conventions,
               "asof": asof, "number": number, "curve": curve}
    value, basis, sign, leg_details = pricer(ql, adapter, p, helpers)
    if not math.isfinite(value): raise ValueError("Nonfinite pricing result")
    result = {"origin": "framework", "value": value, "currency": p["currency"], "unit": "currency", "quotation_basis": basis,
              "sign_convention": sign, "engine_version": ql.__version__, "adapter": adapter}
    if leg_details is not None: result["legs"] = leg_details
    return result


def _price_option(ql, adapter, p, c):
    qdate, dc, number, asof = c["qdate"], c["dc"], c["number"], c["asof"]
    expiry = qdate(p["expiry_date"])
    delivery = qdate(p.get("delivery_date", p["expiry_date"]))
    if expiry < asof or delivery < expiry: raise ValueError("Invalid expiry/delivery ordering")
    daycount = dc(p["day_count"])
    t = daycount.yearFraction(asof, expiry)
    vol = number(p["volatility"], "volatility")
    if vol < 0: raise ValueError("Volatility must be nonnegative and expressed as a decimal")
    if p["option_type"] not in ("call", "put"): raise ValueError("option_type must be call or put")
    payoff = ql.PlainVanillaPayoff(ql.Option.Call if p["option_type"] == "call" else ql.Option.Put, number(p["strike"], "strike", True))
    if adapter == "black_scholes_merton":
        if delivery != expiry: raise ValueError("BSM adapter requires expiry settlement; use FX adapter for separate delivery")
        spot = number(p["spot"], "spot", True)
        r, q = number(p["risk_free_rate"], "risk-free rate"), number(p["dividend_yield"], "dividend yield")
        process = ql.BlackScholesMertonProcess(ql.QuoteHandle(ql.SimpleQuote(spot)),
            ql.YieldTermStructureHandle(ql.FlatForward(asof, q, daycount)),
            ql.YieldTermStructureHandle(ql.FlatForward(asof, r, daycount)),
            ql.BlackVolTermStructureHandle(ql.BlackConstantVol(asof, ql.NullCalendar(), vol, daycount)))
        option = ql.VanillaOption(payoff, ql.EuropeanExercise(expiry))
        option.setPricingEngine(ql.AnalyticEuropeanEngine(process))
        value = option.NPV() if expiry > asof else payoff(spot)
    else:
        if adapter == "garman_kohlhagen" and "domestic_rate" in p:
            delivery_time = daycount.yearFraction(asof, delivery)
            discount = number(math.exp(-number(p["domestic_rate"], "domestic rate") * delivery_time), "domestic discount factor", True)
            foreign_discount = number(math.exp(-number(p["foreign_rate"], "foreign rate") * delivery_time), "foreign discount factor", True)
        else:
            discount = number(p["domestic_discount_factor"] if adapter == "garman_kohlhagen" else p["discount_factor"], "delivery discount factor", True)
            foreign_discount = number(p["foreign_discount_factor"], "foreign discount factor", True) if adapter == "garman_kohlhagen" else None
        forward = (number(p["spot"], "spot", True) * foreign_discount / discount
                   if adapter == "garman_kohlhagen" else number(p["forward"], "forward", True))
        value = ql.BlackCalculator(payoff, forward, vol * math.sqrt(t), discount).value()
    return value, "per_unit", "long", None


def _price_swap(ql, adapter, p, c):
    qdate, dc, calendar, conventions = c["qdate"], c["dc"], c["calendar"], c["conventions"]
    number, curve, asof = c["number"], c["curve"], c["asof"]
    discount = curve(p["discount_curve"])
    currency_types = {"ZAR": ql.ZARCurrency, "EUR": ql.EURCurrency, "USD": ql.USDCurrency, "GBP": ql.GBPCurrency}
    if p["currency"] not in currency_types: raise ValueError("Unsupported swap currency")
    legs, payers, leg_details = [], [], []
    for n, leg in enumerate(p["legs"]):
        cal = calendar(leg["calendar"])
        conv = conventions[leg["payment_convention"]]
        dates = [qdate(d) for d in leg["schedule"]]
        if len(dates) < 2 or any(a >= b for a,b in zip(dates, dates[1:])): raise ValueError("Exact increasing accrual schedule required")
        schedule = ql.Schedule(dates, cal, ql.Unadjusted)
        daycount = dc(leg["day_count"])
        notionals = [number(x, "notional", True) for x in (leg["notional"] if isinstance(leg["notional"], list) else [leg["notional"]])]
        if len(notionals) not in (1, len(dates)-1): raise ValueError("Notional schedule length mismatch")
        if leg["type"] == "fixed":
            cashflows = ql.FixedRateLeg(schedule, daycount, notionals, [number(leg["rate"], "fixed rate")], conv)
        else:
            if leg.get("index_type", "term") != "term": raise ValueError("Only term-index floating legs are supported")
            index = ql.IborIndex(str(leg["index"]) + f"-leg{n}", ql.Period(leg["tenor"]), int(leg["fixing_days"]),
                currency_types[p["currency"]](), cal, conventions[leg.get("index_convention", leg["payment_convention"])],
                bool(leg.get("end_of_month", False)), daycount, curve(leg["forward_curve"]))
            for d, fixing in leg["fixings"].items(): index.addFixing(qdate(d), number(fixing, "fixing"))
            cashflows = ql.IborLeg(notionals, schedule, index, daycount, conv, [int(leg["fixing_days"])],
                                    [number(leg["gearing"], "gearing")], [number(leg["spread"], "spread")])
        legs.append(cashflows)
        payers.append(bool(leg["payer"]))
        detail = []
        for flow in cashflows:
            payment_date = flow.date()
            included = payment_date > qdate(p["settlement_date"]) or (payment_date == qdate(p["settlement_date"]) and p["include_settlement_date_flows"])
            # Expired coupons need no historical fixing to establish zero remaining PV.
            amount = flow.amount() if included else None
            factor = discount.discount(payment_date) if included else None
            if included and not all(math.isfinite(v) for v in (amount, factor)):
                raise ValueError(f"Nonfinite cashflow on {payment_date.ISO()}")
            detail.append({"payment_date": payment_date.ISO(), "included": included,
                           "amount": amount, "discount_factor": factor,
                           "signed_pv": (-1 if leg["payer"] else 1)*amount*factor if included else 0.0})
        leg_details.append({"type": leg["type"], "payer": leg["payer"], "cashflows": detail,
                            "signed_pv": sum(x["signed_pv"] for x in detail)})
    swap = ql.Swap(legs, payers)
    swap.setPricingEngine(ql.DiscountingSwapEngine(discount, bool(p["include_settlement_date_flows"]), qdate(p["settlement_date"]), asof))
    return swap.NPV(), "npv", "receive_minus_pay", leg_details


# Pricing dispatch by family. A family absent here is a coverage gap: each
# request fails in its own slot with the gap named, and validation records the
# affected tests as blocked rather than running another family's mathematics.
FAMILY_PRICERS = {"black_scholes": _price_option, "interest_rate_swap": _price_swap}
PRICED_FAMILIES = frozenset(FAMILY_PRICERS)


def price_many(requests, timeout=240):
    """Price a batch in ONE worker, returning a result-or-error slot per request.

    A fresh interpreter costs a QuantLib import every time, so twenty cases
    through `price` is thirty seconds of process startup before a single trade
    is valued. One request failing never costs the others their result: the
    worker isolates each and the failure comes back in that request's own slot.
    """
    requests = list(requests)
    if not requests: return []
    try:
        completed = subprocess.run([sys.executable, __file__, "--worker"], input=json.dumps({"requests": requests}),
                                   capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    except subprocess.TimeoutExpired:
        # A slow batch is every slot's own finding, never a caller's crash.
        return [{"error": f"Pricing worker timed out after {timeout:.0f} seconds"} for _ in requests]
    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError:
        tail = (completed.stderr or completed.stdout or "").strip()[-2000:]
        return [{"error": "Pricing worker produced unreadable output: " + (tail or "no output")} for _ in requests]
    results = payload.get("results")
    if results is None or len(results) != len(requests):
        # The worker died before it could report per-request outcomes, so every
        # request shares one honest failure rather than a fabricated result.
        reason = payload.get("error") or completed.stderr or "Pricing worker produced no result"
        return [{"error": reason} for _ in requests]
    return results


def price(request, timeout=120):
    result = price_many([request], timeout=timeout)[0]
    if "error" in result: raise ValueError(result["error"])
    return result


def compare(actual, reference, policy=None, *, bands=MATERIALITY_BANDS,
            absolute_bands=MATERIALITY_ABSOLUTE_BANDS):
    result = {"actual_origin": actual.get("origin"), "reference_origin": reference.get("origin"), "status": "blocked"}
    for key in ("currency", "unit", "quotation_basis", "sign_convention"):
        if not actual.get(key) or actual.get(key) != reference.get(key):
            return {**result, "reason": f"Unaligned {key}"}
    a, b = float(actual["value"]), float(reference["value"])
    if not all(math.isfinite(v) for v in (a,b)): return {**result, "reason": "Nonfinite output"}
    delta = a-b
    result.update(signed_difference=delta, absolute_difference=abs(delta), relative_difference=abs(delta)/abs(b) if b else None, status="unassessed")
    # Banded here, BEFORE the policy branch, so materiality can never influence
    # `status`. Absent on a blocked comparison: the early returns above mean
    # there are no comparable numbers, and inventing a band beats nothing only
    # if the band means something.
    scale = bands if b else absolute_bands
    size = result["relative_difference"] if b else result["absolute_difference"]
    name, upper = band_for(size, scale)
    result["materiality"] = {"band": name, "basis": "relative" if b else "absolute",
                             "measure": size, "upper_bound": upper, "scale": MATERIALITY_SCALE}
    if policy and policy.get("approved_by"):
        absolute, relative = float(policy.get("absolute", 0)), float(policy.get("relative", 0))
        if not all(math.isfinite(x) and x >= 0 for x in (absolute, relative)): raise ValueError("Invalid tolerance")
        threshold = max(absolute, relative * abs(b))
        result.update(status="passed" if abs(delta) <= threshold else "failed", threshold=threshold, policy=policy)
    return result


if __name__ == "__main__":
    try:
        payload = json.load(sys.stdin)
        results = []
        for request in payload["requests"]:
            # Each request is isolated. `_price` resets the evaluation date and
            # clears fixing histories on entry, so a batch is not a shared
            # QuantLib state anyone has to reason about. Serialisability is
            # part of that isolation: one nonfinite detail value must fail its
            # own slot, not the whole batch's dump below.
            try:
                result = _price(request)
                json.dumps(result, allow_nan=False)
            except Exception as exc:
                result = {"error": str(exc) or type(exc).__name__}
            results.append(result)
        print(json.dumps({"results": results}, allow_nan=False))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}))
        sys.exit(1)
