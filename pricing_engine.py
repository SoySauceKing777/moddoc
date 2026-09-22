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
}


def requirements(adapter, inputs):
    if adapter not in ADAPTERS: return ["Unsupported pricing adapter"]
    issues = [f"Missing input: {k}" for k in ADAPTERS[adapter]["required"] if k not in inputs or inputs[k] is None]
    for k in ("valuation_date", "expiry_date", "delivery_date", "settlement_date"):
        if k in inputs:
            try: date.fromisoformat(inputs[k])
            except (TypeError, ValueError): issues.append(f"{k}: expected ISO date")
    if "legs" in inputs:
        if len(inputs["legs"]) != 2: issues.append("Exactly two legs required")
        for n, leg in enumerate(inputs["legs"]):
            needed = ["type", "payer", "notional", "schedule", "day_count", "calendar", "payment_convention"]
            needed += ["rate"] if leg.get("type") == "fixed" else ["index", "tenor", "fixing_days", "forward_curve", "fixings", "spread", "gearing"]
            issues += [f"legs[{n}].{k}: required" for k in needed if k not in leg]
        kinds = sorted(x.get("type", "") for x in inputs["legs"])
        if kinds != (["fixed", "floating"] if adapter == "fixed_float_irs" else ["floating", "floating"]):
            issues.append("Leg types do not match adapter")
        if sum(bool(x.get("payer")) for x in inputs["legs"]) != 1: issues.append("Exactly one pay leg required")
    return issues


def _price(request):
    import QuantLib as ql
    if ql.__version__ != "1.43": raise ValueError("Validated QuantLib version is 1.43")
    adapter, p = request["adapter"], request["inputs"]
    issues = requirements(adapter, p)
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
        if data.get("interpolation") != "log_linear_discount": raise ValueError("Curve interpolation must explicitly be log_linear_discount")
        dates = [qdate(d) for d in data["dates"]]
        factors = [number(x, "discount factor", True) for x in data["discount_factors"]]
        if len(dates) < 2 or len(dates) != len(factors) or dates[0] != asof or factors[0] != 1 or any(a >= b for a,b in zip(dates, dates[1:])):
            raise ValueError("Curve requires increasing dated nodes starting at valuation date with discount factor 1")
        return ql.YieldTermStructureHandle(ql.DiscountCurve(dates, factors, dc(data["day_count"])))
    if adapter in ("black_scholes_merton", "garman_kohlhagen", "black_forward"):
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
            discount = number(p["domestic_discount_factor"] if adapter == "garman_kohlhagen" else p["discount_factor"], "delivery discount factor", True)
            forward = (number(p["spot"], "spot", True) * number(p["foreign_discount_factor"], "foreign discount factor", True) / discount
                       if adapter == "garman_kohlhagen" else number(p["forward"], "forward", True))
            value = ql.BlackCalculator(payoff, forward, vol * math.sqrt(t), discount).value()
        basis, sign = "per_unit", "long"
    else:
        discount = curve(p["discount_curve"])
        currency_types = {"ZAR": ql.ZARCurrency, "EUR": ql.EURCurrency, "USD": ql.USDCurrency, "GBP": ql.GBPCurrency}
        if p["currency"] not in currency_types: raise ValueError("Unsupported swap currency")
        legs, payers = [], []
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
        swap = ql.Swap(legs, payers)
        swap.setPricingEngine(ql.DiscountingSwapEngine(discount, bool(p["include_settlement_date_flows"]), qdate(p["settlement_date"]), asof))
        value, basis, sign = swap.NPV(), "npv", "receive_minus_pay"
    if not math.isfinite(value): raise ValueError("Nonfinite pricing result")
    return {"origin": "framework", "value": value, "currency": p["currency"], "unit": "currency", "quotation_basis": basis,
            "sign_convention": sign, "engine_version": ql.__version__, "adapter": adapter}


def price(request, timeout=120):
    completed = subprocess.run([sys.executable, __file__, "--worker"], input=json.dumps(request), capture_output=True,
                               text=True, encoding="utf-8", timeout=timeout)
    result = json.loads(completed.stdout or "{}")
    if completed.returncode: raise ValueError(result.get("error") or completed.stderr)
    return result


def compare(actual, reference, policy=None):
    result = {"actual_origin": actual.get("origin"), "reference_origin": reference.get("origin"), "status": "blocked"}
    for key in ("currency", "unit", "quotation_basis", "sign_convention"):
        if not actual.get(key) or actual.get(key) != reference.get(key):
            return {**result, "reason": f"Unaligned {key}"}
    a, b = float(actual["value"]), float(reference["value"])
    if not all(math.isfinite(v) for v in (a,b)): return {**result, "reason": "Nonfinite output"}
    delta = a-b
    result.update(signed_difference=delta, absolute_difference=abs(delta), relative_difference=abs(delta)/abs(b) if b else None, status="unassessed")
    if policy and policy.get("approved_by"):
        absolute, relative = float(policy.get("absolute", 0)), float(policy.get("relative", 0))
        if not all(math.isfinite(x) and x >= 0 for x in (absolute, relative)): raise ValueError("Invalid tolerance")
        threshold = max(absolute, relative * abs(b))
        result.update(status="passed" if abs(delta) <= threshold else "failed", threshold=threshold, policy=policy)
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(_price(json.load(sys.stdin)), allow_nan=False))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}))
        sys.exit(1)
