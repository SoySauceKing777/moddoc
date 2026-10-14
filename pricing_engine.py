"""Registered QuantLib adapters. No code, dates or conventions are guessed."""
from __future__ import annotations
import json
import math
import subprocess
import sys
from datetime import date

from pricing_recipes import (COMMON, QUANTLIB_VERSION, RECIPE_FAMILY, RECIPE_LOAD_ISSUES, adapter_entry,
                             execute_recipe, load_approved_recipes, validate_recipe)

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
    # A Cox-Ross-Rubinstein lattice on a listed futures price, as a Murex
    # implementation of it was independently validated: zero drift on the
    # futures, early exercise at every node, an optional Black-76 closed form
    # in place of the last induction step, and a premium that is either paid
    # up front or margined futures-style (undiscounted). QuantLib's own CRR
    # engine uses a different up-probability and has neither the smoothing nor
    # the margining style, so it is recorded as a cross-check, not the value.
    "crr_american_futures": {"label": "CRR binomial option on futures",
                             "card_label": "Cox-Ross-Rubinstein (CRR) Binomial Options Pricing Model",
                             "required": COMMON + ("expiry_date", "day_count", "forward", "strike", "volatility", "risk_free_rate",
                                                   "option_type", "exercise_style", "steps", "premium_style", "terminal_smoothing"),
                             "family": "binomial_tree"},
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
# Currencies the swap pricer can build a term index in: every one QuantLib
# 1.43 defines a Currency class for that a desk here is likely to meet. The
# currency names the index; the calendar and conventions come from the leg.
SWAP_CURRENCIES = ("ZAR", "EUR", "USD", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD", "SEK", "NOK", "DKK", "HKD", "SGD",
                   "INR", "CNY", "BRL", "MXN", "PLN", "CZK", "HUF", "TRY", "KRW", "ILS", "KES", "NGN", "BWP", "MUR")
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


def requirements(adapter, inputs, entry=None):
    """Presence checks. `entry` stands in for the registry for a candidate
    recipe that is being dry-run and is not (yet) registered."""
    entry = entry or ADAPTERS.get(adapter)
    if entry is None: return ["Unsupported pricing adapter"]
    if not isinstance(inputs, dict): return ["Inputs must be an object"]
    from workbook_specification import missing
    required = entry["required"]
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
    if ql.__version__ != QUANTLIB_VERSION: raise ValueError(f"Validated QuantLib version is {QUANTLIB_VERSION}")
    adapter, p = request.get("adapter"), request["inputs"]
    entry = ADAPTERS.get(adapter)
    if "recipe" in request:
        # A candidate recipe's dry run: checked exactly as an approved one is
        # at load, priced once in this slot, registered nowhere.
        recipe = validate_recipe(request["recipe"], reserved=HAND_WRITTEN)
        entry, adapter = adapter_entry({"recipe": recipe, "state": "candidate"}), recipe["adapter"]
    from workbook_specification import validate_inputs
    issues = validate_inputs(adapter, p, entry=entry)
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
    # A fixing dated on the valuation date is used when the workbook supplies
    # one and is projected from the curve when it does not, which is what a
    # workbook valuing a spot-starting swap from its curve alone computes. A
    # fixing before the valuation date cannot be projected and is still
    # refused when missing. (independent_valuation applies the same rule.)
    ql.Settings.instance().enforcesTodaysHistoricFixings = False
    ql.IndexManager.instance().clearHistories()
    # QuantLib's default "at par" floating coupon projects the index to the
    # next fixing's value date, which is the rolled PAYMENT date when an
    # accrual period ends on a weekend or holiday: two days more of forward
    # than the coupon accrues, and a value the workbook and the independent
    # arithmetic (both of which project over the accrual period) never
    # reproduce. An indexed coupon projects over the index's own period,
    # which for a regular schedule is the accrual period. Found on an EUR
    # swap whose last period ended on a Saturday: 10.31 on one coupon.
    ql.IborCoupon.createIndexedCoupons()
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
    family = entry["family"] if entry else None
    pricer = FAMILY_PRICERS.get(family)
    if pricer is None:
        # Fail closed: an unregistered family must never ride another family's
        # mathematics. Its slot carries the coverage gap instead of a number.
        raise ValueError(f"No pricing implementation is registered for model family '{family}'")
    helpers = {"qdate": qdate, "dc": dc, "calendar": calendar, "conventions": conventions,
               "asof": asof, "number": number, "curve": curve}
    # A pricer may return a fifth element: extra result fields such as the
    # engine it actually used and any cross-check it computed alongside.
    value, basis, sign, leg_details, *extra = (execute_recipe(ql, entry["recipe"], p, helpers) if entry.get("recipe")
                                              else pricer(ql, adapter, p, helpers))
    if not math.isfinite(value): raise ValueError("Nonfinite pricing result")
    result = {"origin": "framework", "value": value, "currency": p["currency"], "unit": "currency", "quotation_basis": basis,
              "sign_convention": sign, "engine_version": ql.__version__, "adapter": adapter, "engine": "quantlib"}
    if leg_details is not None: result["legs"] = leg_details
    if extra: result.update(extra[0])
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
    if p["currency"] not in SWAP_CURRENCIES: raise ValueError("Unsupported swap currency")
    currency_types = {code: getattr(ql, code + "Currency") for code in SWAP_CURRENCIES}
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


def crr_lattice(forward, strike, sigma, t, disc_rate, steps, is_call, american, smoothing, black):
    """Cox-Ross-Rubinstein lattice on a driftless futures price.

    u = e^{sigma sqrt(dt)}, d = 1/u and p = (1-d)/(u-d): the futures price is a
    martingale under the pricing measure, so the tree carries no drift. Each
    step discounts at e^{-r dt}, which is 1 for a futures-style (margined)
    premium. With `smoothing` the last induction step is replaced by the
    closed-form Black-76 value one step before expiry - the implementation the
    validated Murex model describes. `black(forward_node, stdev, discount)`
    supplies that closed form, so the pricing worker brings QuantLib's and the
    independent arithmetic brings its own.
    """
    dt = t / steps
    x = sigma * math.sqrt(dt)
    u, d = math.exp(x), math.exp(-x)
    p = (1 - d) / (u - d)
    df = math.exp(-disc_rate * dt)
    phi = 1 if is_call else -1
    def node(i, j): return forward * math.exp((i - 2 * j) * x)
    def intrinsic(f): return max(phi * (f - strike), 0.0)
    last = steps - 1 if smoothing else steps
    values = [black(node(last, j), x, df) if smoothing else intrinsic(node(last, j)) for j in range(last + 1)]
    if american: values = [max(v, intrinsic(node(last, j))) for j, v in enumerate(values)]
    for i in range(last - 1, -1, -1):
        values = [df * (p * values[j] + (1 - p) * values[j + 1]) for j in range(i + 1)]
        if american: values = [max(v, intrinsic(node(i, j))) for j, v in enumerate(values)]
    meta = {"steps": steps, "dt": dt, "u": u, "d": d, "p_up": p, "probability_rule": "crr_exact",
            "discount_per_step": df, "smoothing": "black76_step_n_minus_1" if smoothing else "none"}
    return values[0], meta


def _price_tree(ql, adapter, p, c):
    qdate, dc, number, asof = c["qdate"], c["dc"], c["number"], c["asof"]
    expiry = qdate(p["expiry_date"])
    if expiry < asof: raise ValueError("Invalid expiry/delivery ordering")
    daycount = dc(p["day_count"])
    t = daycount.yearFraction(asof, expiry)
    forward, strike = number(p["forward"], "forward", True), number(p["strike"], "strike", True)
    vol, rate = number(p["volatility"], "volatility"), number(p["risk_free_rate"], "risk-free rate")
    if vol < 0: raise ValueError("Volatility must be nonnegative and expressed as a decimal")
    if p["option_type"] not in ("call", "put"): raise ValueError("option_type must be call or put")
    is_call, american = p["option_type"] == "call", p["exercise_style"] == "american"
    futures_style, smoothing = p["premium_style"] == "futures_style", p["terminal_smoothing"] == "black76_step_n_minus_1"
    disc_rate = 0.0 if futures_style else rate
    basis = "per_unit_futures_style" if futures_style else "per_unit"
    payoff = ql.PlainVanillaPayoff(ql.Option.Call if is_call else ql.Option.Put, strike)
    if expiry == asof:
        return payoff(forward), basis, "long", None, {"engine": "intrinsic_at_expiry", "tree": None}
    if vol == 0:
        # u = d = 1 leaves (1-d)/(u-d) undefined; QuantLib's tree fails the
        # same case as "negative probability". Named here so the validation
        # boundary test can recognise the refusal on either path.
        raise ValueError("Zero volatility: u = d = 1 leaves the binomial up-probability undefined (QuantLib reports 'negative probability')")
    value, tree = crr_lattice(forward, strike, vol, t, disc_rate, p["steps"], is_call, american, smoothing,
                              black=lambda f, stdev, discount: ql.BlackCalculator(payoff, f, stdev, discount).value())
    # QuantLib's CRR engine on a Black (futures) process, in the same slot. Its
    # up-probability is 1/2 + drift/(2 sigma sqrt(dt)), not (1-d)/(u-d), and it
    # has no terminal smoothing, so it agrees with the lattice to about 1e-5 at
    # thirty steps: a cross-check of the implementation, never the reference.
    cross = {"engine": "BinomialVanillaEngine/crr", "probability_rule": "log_drift"}
    try:
        process = ql.BlackProcess(ql.QuoteHandle(ql.SimpleQuote(forward)),
                                  ql.YieldTermStructureHandle(ql.FlatForward(asof, disc_rate, daycount)),
                                  ql.BlackVolTermStructureHandle(ql.BlackConstantVol(asof, ql.NullCalendar(), vol, daycount)))
        option = ql.VanillaOption(payoff, ql.AmericanExercise(asof, expiry) if american else ql.EuropeanExercise(expiry))
        option.setPricingEngine(ql.BinomialVanillaEngine(process, "crr", p["steps"]))
        cross["value"] = option.NPV()
        if not math.isfinite(cross["value"]): raise RuntimeError("nonfinite cross-check value")
    except RuntimeError as exc:
        cross.pop("value", None)
        cross["error"] = str(exc)
    engine = "framework_crr_lattice+quantlib_black" if smoothing else "framework_crr_lattice"
    return value, basis, "long", None, {"engine": engine, "tree": tree, "quantlib_cross_check": cross}


def _price_recipe(ql, adapter, p, c):
    return execute_recipe(ql, ADAPTERS[adapter]["recipe"], p, c)


# Pricing dispatch by family. A family absent here is a coverage gap: each
# request fails in its own slot with the gap named, and validation records the
# affected tests as blocked rather than running another family's mathematics.
FAMILY_PRICERS = {"black_scholes": _price_option, "interest_rate_swap": _price_swap, "binomial_tree": _price_tree,
                  RECIPE_FAMILY: _price_recipe}
PRICED_FAMILIES = frozenset(FAMILY_PRICERS)

# The adapters written in this file. A recipe may never take one of their
# names, and they are what survives when every recipe file is removed.
HAND_WRITTEN = frozenset(ADAPTERS)


def refresh_recipes():
    """Drop every recipe adapter and reload the approved ones from disk.

    The registry is read once per process - a server keeps what it started
    with, and its stale-module guard says so - so this exists for tests and
    for the loader itself. Returns the load issues, if any.
    """
    for name in [k for k, v in ADAPTERS.items() if v.get("recipe")]: del ADAPTERS[name]
    ADAPTERS.update(load_approved_recipes(reserved=HAND_WRITTEN))
    return list(RECIPE_LOAD_ISSUES)


refresh_recipes()


def price_many(requests, timeout=240):
    """Price a batch in ONE worker, returning a result-or-error slot per request.

    A fresh interpreter costs a QuantLib import every time, so twenty cases
    through `price` is thirty seconds of process startup before a single trade
    is valued. One request failing never costs the others their result: the
    worker isolates each and the failure comes back in that request's own slot.
    """
    # The worker is stateless about recipes: this process's registry is the
    # authority, so a registered recipe travels with its request rather than
    # being re-read from whatever directory the worker would look in.
    requests = [{**r, "recipe": ADAPTERS[r["adapter"]]["recipe"]}
                if isinstance(r, dict) and "recipe" not in r and ADAPTERS.get(r.get("adapter"), {}).get("recipe") else r
                for r in requests]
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
