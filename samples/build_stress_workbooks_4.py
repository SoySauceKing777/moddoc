"""Build the primary-objectives set: interest rate swaps and Black-Scholes options as they arrive in practice.

    python samples\\build_stress_workbooks_4.py [--out DIR]
    python samples\\run_workbook_set.py outputs\\workbook-tests-20260925\\primary-objectives-4

Twenty workbooks, none naming its model. Twelve should price and reconcile
with their own Excel recalculation and the independent arithmetic; eight
hide something the framework must refuse rather than guess (a zero-rate
curve, an overnight leg, a volatility surface, a term in years with no
dates, a rate converted from annual compounding, Actual/Actual, an escrowed
dividend) or, for the stub swap, a case where the framework's index period
cannot match the workbook's accrual period.

Every swap here is priced twice while building - through the framework's
QuantLib worker and through the independent pure-Python arithmetic - and the
build stops if the two disagree, so `expected.json` carries a value each
run is held to, not just "it priced".
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.utils import get_column_letter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from build_stress_workbooks import NSD, curve_sheet, dt, pairs, quote_block, workings  # noqa: E402
from build_stress_workbooks_2 import bsm, bsm_price, inputs  # noqa: E402

DEFAULT_OUT = HERE.parent / "outputs" / "workbook-tests-20260925" / "primary-objectives-4"
HOLIDAY_RANGE = "Holidays!$A$3:$A$400"


# ---------------------------------------------------------------------------
# Swap machinery. A trade is data; one writer lays every swap out the same
# way, one function turns the same data into the framework's inputs, and
# the two are reconciled before a workbook is kept.
# ---------------------------------------------------------------------------

def quarterly(start, periods, months=3, day=None):
    """Unadjusted dates every `months` months from `start`."""
    s = date.fromisoformat(start)
    out = []
    for i in range(periods + 1):
        m = s.month - 1 + i * months
        out.append(date(s.year + m // 12, m % 12 + 1, day or s.day).isoformat())
    return out


def tau_formula(dc):
    if dc == "Actual365Fixed": return lambda a, b: f"=({b}-{a})/365"
    if dc == "Actual360": return lambda a, b: f"=({b}-{a})/360"
    if dc == "Thirty360BondBasis":
        return lambda a, b: (f"=(360*(YEAR({b})-YEAR({a}))+30*(MONTH({b})-MONTH({a}))"
                             f"+(IF(MIN(DAY({a}),30)=30,MIN(DAY({b}),30),DAY({b}))-MIN(DAY({a}),30)))/360")
    raise ValueError(dc)


def holidays(calendar, start, end):
    """Weekday holidays of a QuantLib calendar between two ISO dates."""
    import QuantLib as ql
    cals = {"TARGET": ql.TARGET, "UnitedKingdom": ql.UnitedKingdom, "SouthAfrica": ql.SouthAfrica,
            "UnitedStatesSettlement": lambda: ql.UnitedStates(ql.UnitedStates.Settlement)}
    cal, out = cals[calendar](), []
    d = date.fromisoformat(start)
    while d <= date.fromisoformat(end):
        if d.weekday() < 5 and not cal.isBusinessDay(ql.Date(d.day, d.month, d.year)): out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def pay_formula(convention, end):
    if convention == "Unadjusted": return f"={end}"
    following = f"WORKDAY({end}-1,1,{HOLIDAY_RANGE})"
    preceding = f"WORKDAY({end}+1,-1,{HOLIDAY_RANGE})"
    if convention == "Following": return "=" + following
    if convention == "Preceding": return "=" + preceding
    if convention == "ModifiedFollowing": return f"=IF(MONTH({following})<>MONTH({end}),{preceding},{following})"
    raise ValueError(convention)


LEG_FIELDS = [("Type", "type"), ("Pay/receive", "dir"), ("Notional", "notional"), ("Day count", "dc"), ("Calendar", "cal"),
              ("Payment convention", "conv"), ("Fixed rate", "rate"), ("Index", "index"), ("Index type", "kind"),
              ("Tenor", "tenor"), ("Fixing days", "lag"), ("Spread", "spread"), ("Gearing", "gear"),
              ("Index convention", "iconv"), ("End of month", "eom"), ("Fixings", "fixings_text")]


def swap_workbook(wb, trade, *, value_label="Net present value", curve_style="discount_factors"):
    """Trade sheet, one schedule column per leg, curves, holidays, a fixings
    table, one cash-flow sheet per leg, and the net value on the trade sheet."""
    asof, settle = trade["asof"], trade.get("settle", trade["asof"])
    top = wb.active; top.title = "Trade"
    r = pairs(top, 3, [("asof", "Valuation date", dt(asof)), ("settle", "Settlement date", dt(settle)),
                       ("incl", "Include settlement-date flows", bool(trade.get("incl", False))),
                       ("ccy", "Currency", trade["ccy"]), ("unit", "Unit", "currency"),
                       ("basis", "Quotation basis", "npv"), ("sign", "Sign convention", "receive_minus_pay")])
    legs = trade["legs"]
    top["D2"] = "Leg field"
    for j, leg in enumerate(legs): top.cell(2, 5 + j, leg.get("name", f"Leg {'AB'[j]}"))
    field_row = {}
    for i, (label, key) in enumerate(LEG_FIELDS, 3):
        top.cell(i, 4, label); field_row[key] = i
        for j, leg in enumerate(legs):
            value = leg.get(key)
            if key == "fixings_text": value = "see Fixings sheet" if leg.get("fixings") else ("{}" if leg["type"] == "floating" else None)
            if key == "notional" and isinstance(value, list): value = "see Schedule sheet"
            if value is not None: top.cell(i, 5 + j, value)
    ref = lambda key, j: f"Trade!${get_column_letter(5 + j)}${field_row[key]}"

    sched = wb.create_sheet("Schedule")
    sched["A1"] = "Accrual dates per leg (unadjusted); notional per period where it varies"
    col = 1
    leg_cols = []
    for j, leg in enumerate(legs):
        sched.cell(2, col, f"{leg.get('name', 'Leg ' + 'AB'[j])} accrual dates")
        for i, d in enumerate(leg["schedule"], 3): sched.cell(i, col, dt(d)).number_format = "yyyy-mm-dd"
        ncol = None
        if isinstance(leg["notional"], list):
            ncol = col + 1
            sched.cell(2, ncol, f"{leg.get('name', 'Leg ' + 'AB'[j])} notional for period starting")
            for i, n in enumerate(leg["notional"], 3): sched.cell(i, ncol, n)
        leg_cols.append((col, ncol)); col += 3
    nodes = sorted(set(trade["nodes"]) - {asof})
    if curve_style == "discount_factors":
        curve_sheet(wb, "Curves", asof, nodes, trade["curves"])
    else:
        zero_curve_sheet(wb, "Curves", asof, nodes, trade["curves"])
    node_row = {d: 8 + i for i, d in enumerate([asof, *nodes])}
    curve_col = {name: get_column_letter(2 + i) for i, name in enumerate(trade["curves"])}
    hol = wb.create_sheet("Holidays")
    hol["A1"] = "Public holidays (weekdays) used to roll payment dates"
    hol["A2"] = "Date"
    for i, d in enumerate(trade.get("holidays", []), 3): hol.cell(i, 1, dt(d)).number_format = "yyyy-mm-dd"
    fixings_sheet = None
    if any(leg.get("fixings") for leg in legs):
        fixings_sheet = wb.create_sheet("Fixings")
        fixings_sheet["A1"] = "Historical index fixings"
        fixings_sheet["A2"], fixings_sheet["B2"] = "Fixing date", "Rate"
        row = 3
        for leg in legs:
            for d, rate in sorted((leg.get("fixings") or {}).items()):
                fixings_sheet.cell(row, 1, dt(d)).number_format = "yyyy-mm-dd"; fixings_sheet.cell(row, 2, rate); row += 1
        fixings_sheet["A2"].comment = None
        last_fixing_row = row - 1

    totals = []
    for j, leg in enumerate(legs):
        cf = wb.create_sheet(f"Cashflows {leg.get('name', 'AB'[j])}"[:31])
        headers = ["Start", "End", "Pay date", "Tau", "Notional", "Rate", "Cash flow", "Node before", "Node after",
                   "DF before", "DF after", "DF at pay", "Included", "PV"]
        for c, h in enumerate(headers, 1): cf.cell(2, c, h)
        scol, ncol = leg_cols[j]
        sletter = get_column_letter(scol)
        tau = tau_formula(leg["dc"])
        dates = leg["schedule"]
        all_nodes = [asof, *nodes]
        proj = curve_col.get(leg.get("curve")) if leg["type"] == "floating" else None
        for n, (s, e) in enumerate(zip(dates, dates[1:]), 3):
            pay = adjusted(e, leg["conv"], leg["cal"])
            # A matured coupon is excluded by the include flag; its DF is never used.
            before = max((d for d in all_nodes if d <= pay), default=all_nodes[0])
            after = min((d for d in all_nodes if d >= pay), default=None)
            if after is None: raise SystemExit(f"{trade.get('label')}: payment {pay} lies beyond the last curve node")
            if pay < asof: before = after = all_nodes[0]
            bi, ai = node_row[before], node_row[after]
            cf.cell(n, 1, f"=Schedule!{sletter}{n}").number_format = "yyyy-mm-dd"
            cf.cell(n, 2, f"=Schedule!{sletter}{n + 1}").number_format = "yyyy-mm-dd"
            cf.cell(n, 3, pay_formula(leg["conv"], f"B{n}")).number_format = "yyyy-mm-dd"
            cf.cell(n, 4, tau(f"A{n}", f"B{n}"))
            cf.cell(n, 5, f"=Schedule!{get_column_letter(ncol)}{n}" if ncol else f"={ref('notional', j)}")
            if leg["type"] == "fixed":
                cf.cell(n, 6, f"={ref('rate', j)}")
            else:
                # A period that started before the valuation date is either
                # matured (zeroed by the include flag) or fixed (the lookup
                # branch); the projection branch then only needs valid cells.
                srow, erow = node_row.get(s, node_row[asof]), node_row.get(e, node_row[asof])
                forward = f"(Curves!{proj}{srow}/Curves!{proj}{erow}-1)/D{n}"
                if leg.get("fixings"):
                    lookup = f"VLOOKUP(A{n},Fixings!$A$3:$B${last_fixing_row},2,FALSE)"
                    forward = f"IF(A{n}<=Trade!{r['asof']},{lookup},{forward})"
                # A coupon already paid needs no fixing to have no remaining value.
                cf.cell(n, 6, f"=IF(M{n}=0,0,({forward})*{ref('gear', j)}+{ref('spread', j)})")
            cf.cell(n, 7, f"=E{n}*F{n}*D{n}")
            cf.cell(n, 8, f"=Curves!A{bi}").number_format = "yyyy-mm-dd"; cf.cell(n, 9, f"=Curves!A{ai}").number_format = "yyyy-mm-dd"
            dcol = curve_col["Discount"]
            cf.cell(n, 10, f"=Curves!{dcol}{bi}"); cf.cell(n, 11, f"=Curves!{dcol}{ai}")
            cf.cell(n, 12, f"=IF(I{n}=H{n},J{n},EXP(LN(J{n})+(LN(K{n})-LN(J{n}))*(C{n}-H{n})/(I{n}-H{n})))")
            cf.cell(n, 13, f"=IF(OR(C{n}>Trade!{r['settle']},AND(C{n}=Trade!{r['settle']},Trade!{r['incl']})),1,0)")
            cf.cell(n, 14, f'=IF({ref("dir", j)}="pay",-1,1)*G{n}*L{n}*M{n}')
        last = 2 + len(dates) - 1
        cf.cell(last + 2, 13, "Leg PV"); cf.cell(last + 2, 14, f"=SUM(N3:N{last})")
        totals.append(f"'{cf.title}'!N{last + 2}")
    top["A12"], top["B12"] = value_label, "=" + "+".join(totals)
    return top


def zero_curve_sheet(wb, title, asof, dates, curves):
    """The same curves stored as continuously compounded zero rates, with the
    discount factors computed by formula - what most desks actually store."""
    ws = wb.create_sheet(title)
    ws["A1"] = "Market curves (zero rates, continuous, Act/365)"
    ws["A3"], ws["A4"], ws["A5"] = "Curve type", "Curve day count", "Interpolation"
    ws["A7"] = "Node date"
    nodes = [asof, *dates]
    for col, (name, rate) in enumerate(curves.items(), 2):
        letter = get_column_letter(col)
        ws[f"{letter}2"] = name
        ws[f"{letter}3"], ws[f"{letter}4"], ws[f"{letter}5"] = "zero_rates", "Actual365Fixed", "log_linear_discount"
        ws[f"{letter}7"] = f"{name} zero rate"
        dcol = get_column_letter(col + len(curves))
        ws[f"{dcol}7"] = f"{name} factor"
        for i, node in enumerate(nodes, 8):
            ws.cell(i, 1, dt(node)).number_format = "yyyy-mm-dd"
            ws.cell(i, col, rate)
            ws.cell(i, col + len(curves), f"=EXP(-{letter}{i}*(A{i}-$A$8)/365)")
    return ws


def adjusted(day, convention, calendar):
    import QuantLib as ql
    cals = {"NullCalendar": ql.NullCalendar, "TARGET": ql.TARGET, "UnitedKingdom": ql.UnitedKingdom,
            "SouthAfrica": ql.SouthAfrica, "UnitedStatesSettlement": lambda: ql.UnitedStates(ql.UnitedStates.Settlement)}
    d = date.fromisoformat(day)
    return cals[calendar]().adjust(ql.Date(d.day, d.month, d.year), getattr(ql, convention)).ISO()


def framework_inputs(trade):
    """The inputs the identification should produce for this trade."""
    asof = trade["asof"]
    nodes = [asof, *sorted(set(trade["nodes"]) - {asof})]
    def curve(name):
        rate = trade["curves"][name]
        t = lambda d: (date.fromisoformat(d) - date.fromisoformat(asof)).days / 365
        return {"dates": nodes, "discount_factors": [1.0 if t(d) == 0 else math.exp(-rate * t(d)) for d in nodes],
                "day_count": "Actual365Fixed", "interpolation": "log_linear_discount"}
    legs = []
    for leg in trade["legs"]:
        entry = {"type": leg["type"], "payer": leg["dir"] == "pay", "notional": leg["notional"], "schedule": leg["schedule"],
                 "day_count": leg["dc"], "calendar": leg["cal"], "payment_convention": leg["conv"]}
        if leg["type"] == "fixed": entry["rate"] = leg["rate"]
        else:
            entry.update(index=leg["index"], index_type=leg.get("kind", "term"), tenor=leg["tenor"], fixing_days=leg["lag"],
                         spread=leg["spread"], gearing=leg["gear"], index_convention=leg["iconv"], end_of_month=leg["eom"],
                         fixings=dict(leg.get("fixings") or {}), forward_curve=curve(leg["curve"]))
        legs.append(entry)
    kinds = sorted(l["type"] for l in legs)
    adapter = {("fixed", "floating"): "fixed_float_irs", ("floating", "floating"): "term_basis_swap",
               ("fixed",): "fixed_leg_pv", ("floating",): "floating_leg_pv"}[tuple(kinds)]
    return adapter, {"valuation_date": asof, "currency": trade["ccy"], "settlement_date": trade.get("settle", asof),
                     "include_settlement_date_flows": bool(trade.get("incl", False)), "discount_curve": curve("Discount"), "legs": legs}


def reconciled_value(trade):
    """Framework (QuantLib worker) and independent arithmetic must agree; returns the framework value."""
    from pricing_engine import price
    from independent_valuation import independent_value
    adapter, p = framework_inputs(trade)
    framework = price({"adapter": adapter, "inputs": p})["value"]
    independent = independent_value(adapter, p)["value"]
    if not math.isclose(framework, independent, abs_tol=1e-6, rel_tol=1e-10):
        raise SystemExit(f"{trade.get('label')}: framework {framework} vs independent {independent}")
    return adapter, framework


def leg(type_, direction, notional, schedule, dc, *, cal="NullCalendar", conv="Unadjusted", rate=None, index=None,
        tenor=None, lag=0, spread=0.0, gear=1, iconv="Unadjusted", eom=False, fixings=None, curve=None, kind="term", name=None):
    out = {"type": type_, "dir": direction, "notional": notional, "schedule": schedule, "dc": dc, "cal": cal, "conv": conv}
    if type_ == "fixed": out["rate"] = rate
    else: out.update(index=index, kind=kind, tenor=tenor, lag=lag, spread=spread, gear=gear, iconv=iconv, eom=eom,
                     fixings=fixings or {}, curve=curve)
    if name: out["name"] = name
    return out


# ---------------------------------------------------------------------------
# Interest rate swaps.
# ---------------------------------------------------------------------------

def s01_eur_annual_fixed_semi_float():
    asof, effective = "2026-01-15", "2026-01-20"
    fixed_dates = quarterly(effective, 3, months=12)      # annual
    float_dates = quarterly(effective, 6, months=6)       # semi-annual
    nodes = sorted(set(fixed_dates + float_dates) | {"2029-02-20"})
    return {"label": "EUR 3y payer swap, annual 30/360 fixed against semi-annual Act/360 EURIBOR 6M, TARGET, modified following",
            "asof": asof, "settle": effective, "ccy": "EUR", "nodes": nodes,
            "curves": {"Discount": 0.0240, "EURIBOR 6M projection": 0.0272},
            "holidays": holidays("TARGET", asof, "2029-03-01"),
            "legs": [leg("fixed", "pay", 10_000_000, fixed_dates, "Thirty360BondBasis", cal="TARGET", conv="ModifiedFollowing", rate=0.0265, name="Fixed"),
                     leg("floating", "receive", 10_000_000, float_dates, "Actual360", cal="TARGET", conv="ModifiedFollowing",
                         index="EURIBOR_6M", tenor="6M", curve="EURIBOR 6M projection", name="Floating")]}


def s02_usd_dual_curve_quarterly():
    asof, effective = "2026-01-16", "2026-01-20"
    dates = quarterly(effective, 12)
    return {"label": "USD 3y receiver swap, quarterly Act/360 both legs, OIS discounting against a term SOFR projection curve",
            "asof": asof, "settle": effective, "ccy": "USD", "nodes": sorted(set(dates) | {"2029-02-20"}),
            "curves": {"Discount": 0.0418, "Term SOFR 3M projection": 0.0455},
            "holidays": holidays("UnitedStatesSettlement", asof, "2029-03-01"),
            "legs": [leg("fixed", "receive", 25_000_000, dates, "Actual360", cal="UnitedStatesSettlement", conv="ModifiedFollowing", rate=0.0448, name="Fixed"),
                     leg("floating", "pay", 25_000_000, dates, "Actual360", cal="UnitedStatesSettlement", conv="ModifiedFollowing",
                         index="TERM_SOFR_3M", tenor="3M", curve="Term SOFR 3M projection", name="Floating")]}


def s03_forward_starting_swap():
    asof, effective = "2026-01-13", "2026-07-15"
    dates = quarterly(effective, 8)
    return {"label": "ZAR 2y swap starting six months forward: settlement after valuation, no fixings needed",
            "asof": asof, "settle": effective, "ccy": "ZAR", "nodes": sorted(set(dates) | {"2026-04-15"}),
            "curves": {"Discount": 0.0705, "JIBAR 3M projection": 0.0731},
            "legs": [leg("fixed", "pay", 50_000_000, dates, "Actual365Fixed", rate=0.0762, name="Fixed"),
                     leg("floating", "receive", 50_000_000, dates, "Actual365Fixed", index="JIBAR_3M", tenor="3M",
                         curve="JIBAR 3M projection", name="Floating")]}


def s04_seasoned_swap_with_fixing():
    asof, settle = "2026-02-10", "2026-02-12"
    dates = quarterly("2024-03-15", 20)   # 5y from March 2024; eight periods already paid
    return {"label": "ZAR 5y swap traded in 2024: matured coupons excluded, the current coupon on its historical JIBAR fixing",
            "asof": asof, "settle": settle, "ccy": "ZAR", "nodes": sorted(d for d in dates if d > asof),
            "curves": {"Discount": 0.0688, "JIBAR 3M projection": 0.0716},
            "legs": [leg("fixed", "receive", 15_000_000, dates, "Actual365Fixed", rate=0.0815, name="Fixed"),
                     leg("floating", "pay", 15_000_000, dates, "Actual365Fixed", index="JIBAR_3M", tenor="3M",
                         curve="JIBAR 3M projection", fixings={"2025-12-15": 0.0735}, name="Floating")]}


def s05_gbp_30y_semiannual():
    asof, effective = "2026-01-19", "2026-01-20"
    dates = quarterly(effective, 60, months=6)
    return {"label": "GBP 30y payer swap, semi-annual Act/365 both legs, 60 periods per leg",
            "asof": asof, "settle": effective, "ccy": "GBP", "nodes": dates,
            "curves": {"Discount": 0.0412, "GBP 6M projection": 0.0436},
            "legs": [leg("fixed", "pay", 20_000_000, dates, "Actual365Fixed", rate=0.0425, name="Fixed"),
                     leg("floating", "receive", 20_000_000, dates, "Actual365Fixed", index="GBP_TERM_6M", tenor="6M",
                         curve="GBP 6M projection", name="Floating")]}


def s06_eur_negative_rates_spread():
    asof, effective = "2026-01-13", "2026-01-15"
    dates = quarterly(effective, 6, months=6)
    return {"label": "EUR 3y receiver swap under negative rates, floating leg paying EURIBOR plus 35bp",
            "asof": asof, "settle": effective, "ccy": "EUR", "nodes": dates,
            "curves": {"Discount": -0.0045, "EURIBOR 6M projection": -0.0030},
            "legs": [leg("fixed", "receive", 30_000_000, dates, "Thirty360BondBasis", rate=0.0010, name="Fixed"),
                     leg("floating", "pay", 30_000_000, dates, "Actual360", index="EURIBOR_6M", tenor="6M", spread=0.0035,
                         curve="EURIBOR 6M projection", name="Floating")]}


def s07_short_first_stub():
    asof = "2026-01-13"
    dates = ["2026-01-15", "2026-02-15", *quarterly("2026-02-15", 8)[1:]]
    return {"label": "ZAR swap with a one-month first stub before regular quarterly periods",
            "asof": asof, "settle": "2026-01-15", "ccy": "ZAR", "nodes": dates,
            "curves": {"Discount": 0.0700, "JIBAR 3M projection": 0.0728},
            "legs": [leg("fixed", "pay", 12_000_000, dates, "Actual365Fixed", rate=0.0745, name="Fixed"),
                     leg("floating", "receive", 12_000_000, dates, "Actual365Fixed", index="JIBAR_3M", tenor="3M",
                         curve="JIBAR 3M projection", name="Floating")]}


def s08_zero_rate_curve():
    asof, effective = "2026-01-13", "2026-01-15"
    dates = quarterly(effective, 8)
    return {"label": "ZAR 2y swap whose curves are stored as zero rates; the discount factors are formulas",
            "asof": asof, "settle": effective, "ccy": "ZAR", "nodes": dates,
            "curves": {"Discount": 0.0695, "JIBAR 3M projection": 0.0722},
            "legs": [leg("fixed", "pay", 10_000_000, dates, "Actual365Fixed", rate=0.0740, name="Fixed"),
                     leg("floating", "receive", 10_000_000, dates, "Actual365Fixed", index="JIBAR_3M", tenor="3M",
                         curve="JIBAR 3M projection", name="Floating")]}


def s09_jpy_swap():
    asof, effective = "2026-01-13", "2026-01-15"
    dates = quarterly(effective, 6, months=6)
    return {"label": "JPY 3y receiver swap, semi-annual Act/365 fixed against Act/360 TIBOR 6M",
            "asof": asof, "settle": effective, "ccy": "JPY", "nodes": dates,
            "curves": {"Discount": 0.0062, "TIBOR 6M projection": 0.0081},
            "legs": [leg("fixed", "receive", 2_000_000_000, dates, "Actual365Fixed", rate=0.0078, name="Fixed"),
                     leg("floating", "pay", 2_000_000_000, dates, "Actual360", index="TIBOR_6M", tenor="6M",
                         curve="TIBOR 6M projection", name="Floating")]}


def s11_ois_compounded_leg():
    asof, effective = "2026-01-13", "2026-01-15"
    dates = quarterly(effective, 4, months=12)
    return {"label": "ZAR 4y OIS: annual fixed against daily-compounded ZARONIA in arrears",
            "asof": asof, "settle": effective, "ccy": "ZAR", "nodes": dates,
            "curves": {"Discount": 0.0690, "ZARONIA compounded projection": 0.0690},
            "legs": [leg("fixed", "pay", 40_000_000, dates, "Actual365Fixed", rate=0.0702, name="Fixed"),
                     leg("floating", "receive", 40_000_000, dates, "Actual365Fixed", index="ZARONIA", kind="overnight",
                         tenor="1D", curve="ZARONIA compounded projection", name="Compounded overnight")]}


def swap_builder(trade_fn, **kw):
    def build(wb):
        trade = trade_fn()
        swap_workbook(wb, trade, **kw)
        if trade_fn is s11_ois_compounded_leg:
            wb["Trade"]["D20"] = "Floating leg: overnight rate compounded daily in arrears over each annual period (ZARONIA); the projection curve gives the compounded period rate"
    return build


# ---------------------------------------------------------------------------
# Black-Scholes options.
# ---------------------------------------------------------------------------

def b01_vol_surface_lookup(wb):
    ws = wb.active; ws.title = "Pricer"
    r = pairs(ws, 3, [("asof", "Valuation date", dt("2026-01-02")), ("expiry", "Expiry date", dt("2026-12-31")),
                      ("spot", "Spot price", 100), ("strike", "Strike price", 105), ("rate", "Risk free rate", 0.05),
                      ("div", "Dividend yield", 0.01), ("type", "Option type", "call"), ("ccy", "Currency", "USD"),
                      ("dc", "Day count", "Actual365Fixed")])
    quote_block(ws, 12)
    surface = wb.create_sheet("VolSurface")
    surface["A1"] = "Implied volatility surface (strike across, tenor in years down)"
    strikes, tenors = [90, 95, 100, 105, 110], [0.25, 0.5, 1.0, 2.0]
    for c, k in enumerate(strikes, 2): surface.cell(2, c, k)
    for i, t in enumerate(tenors, 3):
        surface.cell(i, 1, t)
        for c, k in enumerate(strikes, 2): surface.cell(i, c, round(0.18 + 0.002 * abs(k - 100) + 0.01 * t, 4))
    w = workings(ws, 3, [("t", "Term", f"=({r['expiry']}-{r['asof']})/365")])
    w |= workings(ws, 4, [("vol", "Volatility (from surface)",
                           f"=INDEX(VolSurface!$B$3:$F$6,MATCH({w['t']},VolSurface!$A$3:$A$6,1),MATCH({r['strike']},VolSurface!$B$2:$F$2,0))")])
    r["vol"] = w["vol"]
    bsm(ws, r, row=5)


def b02_term_in_years_no_dates(wb):
    ws = wb.active; ws.title = "BS"
    r = pairs(ws, 2, [("spot", "S", 42), ("strike", "K", 40), ("rate", "r", 0.10), ("vol", "sigma", 0.20), ("div", "q", 0.0),
                      ("tyrs", "T (years)", 0.5), ("type", "Call/Put", "call"), ("ccy", "Currency", "USD")])
    quote_block(ws, 11)
    t = r["tyrs"]
    w = workings(ws, 2, [("d1", "d1", f"=(LN({r['spot']}/{r['strike']})+({r['rate']}-{r['div']}+{r['vol']}^2/2)*{t})/({r['vol']}*SQRT({t}))")])
    w |= workings(ws, 3, [("d2", "d2", f"={w['d1']}-{r['vol']}*SQRT({t})")])
    workings(ws, 4, [("value", "Price", f"={r['spot']}*EXP(-{r['div']}*{t})*{NSD}({w['d1']},TRUE)-{r['strike']}*EXP(-{r['rate']}*{t})*{NSD}({w['d2']},TRUE)")])


def b03_greeks_beside_price(wb):
    ws = wb.active; ws.title = "Pricer"
    r = inputs(ws, spot=250, strike=240, vol=0.22, rate=0.045, div=0.015, kind="put", expiry="2026-09-30")
    w = bsm(ws, r, put=True)
    t, d1, d2 = w["t"], w["d1"], w["d2"]
    # Excel applies unary minus BEFORE exponentiation, so EXP(-d1^2/2) is
    # EXP((-d1)^2/2) = EXP(+d1^2/2) - the density inverted, out by exp(d1^2).
    # The parentheses are what make this the normal density rather than its
    # reciprocal, and gamma, vega and theta all read it.
    pdf = f"EXP(-({d1}^2)/2)/SQRT(2*PI())"
    workings(ws, 9, [("delta", "Delta", f"=-EXP(-{r['div']}*{t})*{NSD}(-{d1},TRUE)")])
    workings(ws, 10, [("gamma", "Gamma", f"=EXP(-{r['div']}*{t})*{pdf}/({r['spot']}*{r['vol']}*SQRT({t}))")])
    workings(ws, 11, [("vega", "Vega (per 1%)", f"={r['spot']}*EXP(-{r['div']}*{t})*{pdf}*SQRT({t})/100")])
    workings(ws, 12, [("theta", "Theta (per day)", f"=(-{r['spot']}*EXP(-{r['div']}*{t})*{pdf}*{r['vol']}/(2*SQRT({t}))"
                                                    f"+{r['rate']}*{r['strike']}*EXP(-{r['rate']}*{t})*{NSD}(-{d2},TRUE)"
                                                    f"-{r['div']}*{r['spot']}*EXP(-{r['div']}*{t})*{NSD}(-{d1},TRUE))/365")])
    workings(ws, 13, [("rho", "Rho (per 1%)", f"=-{r['strike']}*{t}*EXP(-{r['rate']}*{t})*{NSD}(-{d2},TRUE)/100")])


def b04_deep_otm_near_expiry_put(wb):
    ws = wb.active; ws.title = "Pricer"
    r = inputs(ws, spot=100, strike=60, vol=0.15, rate=0.05, div=0.0, kind="put", expiry="2026-01-12")
    bsm(ws, r, put=True)


def b05_ten_year_high_vol_call(wb):
    ws = wb.active; ws.title = "Pricer"
    r = inputs(ws, spot=100, strike=120, vol=0.80, rate=0.06, div=0.03, kind="call", expiry="2036-01-02")
    bsm(ws, r)


def b07_rate_converted_from_annual(wb):
    ws = wb.active; ws.title = "Pricer"
    r = pairs(ws, 3, [("asof", "Valuation date", dt("2026-01-02")), ("expiry", "Expiry date", dt("2026-12-31")),
                      ("spot", "Spot price", 100), ("strike", "Strike price", 105), ("vol", "Volatility", 0.25),
                      ("annual", "Risk free rate (annual compounding)", 0.055), ("div", "Dividend yield", 0.01),
                      ("type", "Option type", "call"), ("ccy", "Currency", "USD"), ("dc", "Day count", "Actual365Fixed")])
    quote_block(ws, 13)
    w = workings(ws, 3, [("rate", "Risk free rate (continuous)", f"=LN(1+{r['annual']})")])
    r["rate"] = w["rate"]
    bsm(ws, r, row=4)


def b09_mixed_book_case_table(wb):
    ws = wb.active; ws.title = "Book"
    top = pairs(ws, 2, [("asof", "Valuation date", dt("2026-01-02")), ("ccy", "Currency", "ZAR"), ("dc", "Day count", "Actual365Fixed")])
    quote_block(ws, 5)
    headers = ["Trade", "Option type", "Spot", "Strike", "Volatility", "Risk free rate", "Dividend yield", "Expiry date", "Model value", "Declared value"]
    for c, h in enumerate(headers, 1): ws.cell(9, c, h)
    trades = [("call", 1520, 1500, .21, .072, .03, "2026-06-30"), ("put", 1520, 1450, .23, .072, .03, "2026-06-30"),
              ("call", 88.5, 95, .34, .071, 0, "2026-12-31"), ("put", 88.5, 80, .36, .071, 0, "2026-12-31"),
              ("call", 312, 300, .19, .07, .04, "2027-01-15"), ("put", 312, 330, .20, .07, .04, "2027-01-15"),
              ("call", 45.2, 45, .42, .069, .0, "2026-03-31"), ("put", 45.2, 40, .45, .069, .0, "2026-09-30")]
    for i, (kind, s, k, v, r_, q, expiry) in enumerate(trades, 10):
        ws.cell(i, 1, f"OPT-{i - 9:03d}"); ws.cell(i, 2, kind)
        for c, value in enumerate([s, k, v, r_, q], 3): ws.cell(i, c, value)
        ws.cell(i, 8, dt(expiry)).number_format = "yyyy-mm-dd"
        t = f"(H{i}-{top['asof']})/365"
        d1 = f"(LN(C{i}/D{i})+(F{i}-G{i}+E{i}^2/2)*{t})/(E{i}*SQRT({t}))"
        d2 = f"({d1}-E{i}*SQRT({t}))"
        ws.cell(i, 9, f'=IF(B{i}="call",C{i}*EXP(-G{i}*{t})*{NSD}({d1},TRUE)-D{i}*EXP(-F{i}*{t})*{NSD}({d2},TRUE),'
                      f'D{i}*EXP(-F{i}*{t})*{NSD}(-{d2},TRUE)-C{i}*EXP(-G{i}*{t})*{NSD}(-{d1},TRUE))')
        years = (date.fromisoformat(expiry) - date(2026, 1, 2)).days / 365
        ws.cell(i, 10, round(bsm_price(s, k, v, r_, q, years, kind), 6))


def b10_fx_option_discount_factors_act360(wb):
    ws = wb.active; ws.title = "FX option"
    r = pairs(ws, 3, [("asof", "Valuation date", dt("2026-01-02")), ("expiry", "Expiry date", dt("2026-09-30")),
                      ("delivery", "Delivery date", dt("2026-10-02")), ("spot", "USDZAR spot", 18.25), ("strike", "Strike", 18.80),
                      ("vol", "Volatility", 0.14), ("dfd", "ZAR discount factor to delivery", 0.9312),
                      ("dff", "USD discount factor to delivery", 0.9581), ("type", "Option type", "call"),
                      ("ccy", "Premium currency", "ZAR"), ("dc", "Day count", "Actual360")])
    quote_block(ws, 15)
    w = workings(ws, 3, [("t", "Time to expiry", f"=({r['expiry']}-{r['asof']})/360")])
    w |= workings(ws, 4, [("fwd", "Forward", f"={r['spot']}*{r['dff']}/{r['dfd']}")])
    w |= workings(ws, 5, [("sd", "Std dev", f"={r['vol']}*SQRT({w['t']})")])
    w |= workings(ws, 6, [("d1", "d1", f"=(LN({w['fwd']}/{r['strike']})+{w['sd']}^2/2)/{w['sd']}")])
    w |= workings(ws, 7, [("d2", "d2", f"={w['d1']}-{w['sd']}")])
    workings(ws, 8, [("value", "Premium (ZAR per USD)", f"={r['dfd']}*({w['fwd']}*{NSD}({w['d1']},TRUE)-{r['strike']}*{NSD}({w['d2']},TRUE))")])


def b12_actual_actual_day_count(wb):
    ws = wb.active; ws.title = "Pricer"
    r = inputs(ws, spot=100, strike=105, vol=0.25, rate=0.05, div=0.01, kind="call", dc="ActualActual")
    w = workings(ws, 4, [("t", "Term (Act/Act)", f"=YEARFRAC({r['asof']},{r['expiry']},1)")])
    t = w["t"]
    w |= workings(ws, 5, [("d1", "d1", f"=(LN({r['spot']}/{r['strike']})+({r['rate']}-{r['div']}+{r['vol']}^2/2)*{t})/({r['vol']}*SQRT({t}))")])
    w |= workings(ws, 6, [("d2", "d2", f"={w['d1']}-{r['vol']}*SQRT({t})")])
    workings(ws, 7, [("value", "Value", f"={r['spot']}*EXP(-{r['div']}*{t})*{NSD}({w['d1']},TRUE)-{r['strike']}*EXP(-{r['rate']}*{t})*{NSD}({w['d2']},TRUE)")])


def b14_escrowed_dividend(wb):
    ws = wb.active; ws.title = "Pricer"
    r = pairs(ws, 3, [("asof", "Valuation date", dt("2026-01-02")), ("expiry", "Expiry date", dt("2026-12-31")),
                      ("spot", "Spot price", 100), ("strike", "Strike price", 100), ("vol", "Volatility", 0.25),
                      ("rate", "Risk free rate", 0.05), ("divamt", "Cash dividend", 2.5), ("exdiv", "Ex-dividend date", dt("2026-06-15")),
                      ("type", "Option type", "call"), ("ccy", "Currency", "USD"), ("dc", "Day count", "Actual365Fixed")])
    quote_block(ws, 14)
    w = workings(ws, 3, [("tdiv", "Time to ex-dividend", f"=({r['exdiv']}-{r['asof']})/365")])
    w |= workings(ws, 4, [("pvdiv", "PV of dividend", f"={r['divamt']}*EXP(-{r['rate']}*{w['tdiv']})")])
    w |= workings(ws, 5, [("adj", "Spot ex dividend", f"={r['spot']}-{w['pvdiv']}")])
    r2 = {**r, "spot": w["adj"], "div": "0"}
    bsm(ws, r2, row=6)


# ---------------------------------------------------------------------------
# What a correct run looks like.
# ---------------------------------------------------------------------------

SWAPS = {"s01_eur_annual_fixed_semi_float.xlsx": s01_eur_annual_fixed_semi_float,
         "s02_usd_dual_curve_quarterly.xlsx": s02_usd_dual_curve_quarterly,
         "s03_forward_starting_swap.xlsx": s03_forward_starting_swap,
         "s04_seasoned_swap_with_fixing.xlsx": s04_seasoned_swap_with_fixing,
         "s05_gbp_30y_semiannual.xlsx": s05_gbp_30y_semiannual,
         "s06_eur_negative_rates_spread.xlsx": s06_eur_negative_rates_spread,
         "s07_short_first_stub.xlsx": s07_short_first_stub,
         "s08_zero_rate_curve.xlsx": s08_zero_rate_curve,
         "s09_jpy_swap.xlsx": s09_jpy_swap,
         "s11_ois_compounded_leg.xlsx": s11_ois_compounded_leg}

OPTIONS = {"b01_vol_surface_lookup.xlsx": b01_vol_surface_lookup,
           "b02_term_in_years_no_dates.xlsx": b02_term_in_years_no_dates,
           "b03_greeks_beside_price.xlsx": b03_greeks_beside_price,
           "b04_deep_otm_near_expiry_put.xlsx": b04_deep_otm_near_expiry_put,
           "b05_ten_year_high_vol_call.xlsx": b05_ten_year_high_vol_call,
           "b07_rate_converted_from_annual.xlsx": b07_rate_converted_from_annual,
           "b09_mixed_book_case_table.xlsx": b09_mixed_book_case_table,
           "b10_fx_option_discount_factors_act360.xlsx": b10_fx_option_discount_factors_act360,
           "b12_actual_actual_day_count.xlsx": b12_actual_actual_day_count,
           "b14_escrowed_dividend.xlsx": b14_escrowed_dividend}

ASOF = date(2026, 1, 2)


def option_value(**kw):
    from pricing_engine import price
    return price({"adapter": kw.pop("adapter"), "inputs": kw})["value"]


def expected():
    out = {}
    priced_swaps = ("s01", "s02", "s03", "s04", "s05", "s06", "s09")
    for name, fn in SWAPS.items():
        trade = fn()
        key = name[:3]
        if key in priced_swaps:
            adapter, value = reconciled_value(trade)
        elif key == "s07":
            # The stub is the one case the independent arithmetic refuses by
            # design; the framework's value stands alone and the refusal is asserted.
            from pricing_engine import price
            from independent_valuation import independent_value
            adapter, p = framework_inputs(trade)
            value = price({"adapter": adapter, "inputs": p})["value"]
            try:
                independent_value(adapter, p)
            except ValueError as exc:
                assert "regular index periods" in str(exc), exc
            else:
                raise SystemExit("the stub swap was expected to be refused by the independent check")
        else:
            adapter, value = framework_inputs(trade)[0], None
        entry = {"adapter": adapter, "why": trade["label"]}
        if key in priced_swaps: entry.update(priced=True, clean=True, value=value, basis="established")
        elif key == "s07":
            entry.update(priced=True, clean=False, value=value,
                         why=trade["label"] + "; the framework projects the 3M index over the one-month stub, so the workbook's "
                                              "recalculation must fail and the independent check must block, naming the irregular period")
        elif key == "s08": entry.update(priced=False, clean=None)
        elif key == "s11": entry.update(adapter=[None, "fixed_float_irs"], priced=False, clean=None)
        out[name] = entry
    common = {"valuation_date": "2026-01-02", "currency": "USD", "day_count": "Actual365Fixed"}
    out["b01_vol_surface_lookup.xlsx"] = {"adapter": "black_scholes_merton", "priced": False, "clean": None,
        "why": "Volatility is looked up from a surface with INDEX/MATCH: a formula, never a stored input"}
    out["b02_term_in_years_no_dates.xlsx"] = {"adapter": "black_scholes_merton", "priced": False, "clean": None,
        "why": "Hull's example with T=0.5 stored in years and no dates at all: identified, but expiry_date and valuation_date cannot be mapped"}
    out["b03_greeks_beside_price.xlsx"] = {"adapter": "black_scholes_merton", "priced": True, "clean": True, "basis": "established",
        "value": option_value(adapter="black_scholes_merton", **common, expiry_date="2026-09-30", spot=250.0, strike=240.0,
                              volatility=0.22, risk_free_rate=0.045, dividend_yield=0.015, option_type="put"),
        "why": "Delta, gamma, vega, theta and rho computed beside the price; the price is the output"}
    out["b04_deep_otm_near_expiry_put.xlsx"] = {"adapter": "black_scholes_merton", "priced": True, "clean": True, "basis": "established",
        "value": option_value(adapter="black_scholes_merton", **common, expiry_date="2026-01-12", spot=100.0, strike=60.0,
                              volatility=0.15, risk_free_rate=0.05, dividend_yield=0.0, option_type="put"),
        "why": "Ten days to expiry, 40% out of the money: a value at the floor of double precision must not become NaN or a failed test"}
    out["b05_ten_year_high_vol_call.xlsx"] = {"adapter": "black_scholes_merton", "priced": True, "clean": True, "basis": "established",
        "value": option_value(adapter="black_scholes_merton", **common, expiry_date="2036-01-02", spot=100.0, strike=120.0,
                              volatility=0.80, risk_free_rate=0.06, dividend_yield=0.03, option_type="call"),
        "why": "Ten years at 80% volatility"}
    out["b07_rate_converted_from_annual.xlsx"] = {"adapter": "black_scholes_merton", "priced": False, "clean": None,
        "why": "The stored rate is annually compounded and converted with LN(1+r) in the sheet; mapping 5.5% as the continuous rate would misprice"}
    out["b09_mixed_book_case_table.xlsx"] = {"adapter": "black_scholes_merton", "priced": True, "clean": True,
        "why": "Eight trades, calls and puts mixed, each with its own expiry, rate and dividend, and a correct declared value"}
    out["b10_fx_option_discount_factors_act360.xlsx"] = {"adapter": "garman_kohlhagen", "priced": True, "clean": True, "basis": "established",
        "value": option_value(adapter="garman_kohlhagen", valuation_date="2026-01-02", currency="ZAR", day_count="Actual360",
                              expiry_date="2026-09-30", delivery_date="2026-10-02", spot=18.25, strike=18.80, volatility=0.14,
                              domestic_discount_factor=0.9312, foreign_discount_factor=0.9581, option_type="call"),
        "why": "USDZAR call with stored discount factors to a delivery date two days after expiry, Actual/360"}
    out["b12_actual_actual_day_count.xlsx"] = {"adapter": "black_scholes_merton", "priced": False, "clean": None,
        "why": "Actual/Actual (YEARFRAC basis 1) is not a supported day count; it must be refused, not read as Actual/365"}
    out["b14_escrowed_dividend.xlsx"] = {"adapter": ["black_scholes_merton", None], "priced": False, "clean": None,
        "why": "A discrete cash dividend escrowed out of the spot: the spot the formula uses is derived, so nothing may be priced"}
    return out


def build(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    for name, trade_fn in SWAPS.items():
        wb = Workbook()
        swap_builder(trade_fn, curve_style="zero_rates" if name.startswith("s08") else "discount_factors")(wb)
        wb.save(out / name)
    for name, builder in OPTIONS.items():
        wb = Workbook(); builder(wb); wb.save(out / name)
    (out / "expected.json").write_text(json.dumps({"workbooks": expected()}, indent=1, ensure_ascii=False), encoding="utf-8")
    return sorted(out.iterdir())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    for path in build(parser.parse_args().out): print(path)


if __name__ == "__main__":
    main()
