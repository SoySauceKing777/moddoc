"""Build the second knowledge-base stress set: harder cases, same knowledge base.

    python samples\\build_stress_workbooks_2.py [--out DIR]

Twenty workbooks that should price or refuse in a particular way, and five
files that must be refused at upload. Everything runs on the registered
adapters and researched cards as they stand; EXPECTED says what a correct
run looks like. The helpers come from the first set, build_stress_workbooks.py.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import sys
import zipfile
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.formula import ArrayFormula

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build_stress_workbooks import (NSD, curve_sheet, dt, futures_lattice, pairs, quote_block,  # noqa: E402
                                    workings)

DEFAULT_OUT = HERE.parent / "outputs" / "workbook-tests-20260925" / "knowledge-base-stress-2"


def bsm(ws, r, *, denominator=365, put=False, row=4, col=4, function=NSD, labels=("Term", "d1", "d2", "Value")):
    """Black-Scholes-Merton on refs `r`, with the day-count denominator and the
    normal-CDF function the workbook chooses."""
    cdf = (lambda x: f"{function}({x},TRUE)") if function == NSD else (lambda x: f"{function}({x})")
    w = workings(ws, row, [("t", labels[0], f"=({r['expiry']}-{r['asof']})/{denominator}")], col)
    t = w["t"]
    w |= workings(ws, row + 1, [("d1", labels[1], f"=(LN({r['spot']}/{r['strike']})+({r['rate']}-{r['div']}+{r['vol']}^2/2)*{t})/({r['vol']}*SQRT({t}))")], col)
    w |= workings(ws, row + 2, [("d2", labels[2], f"={w['d1']}-{r['vol']}*SQRT({t})")], col)
    if put:
        value = f"={r['strike']}*EXP(-{r['rate']}*{t})*{cdf('-' + w['d2'])}-{r['spot']}*EXP(-{r['div']}*{t})*{cdf('-' + w['d1'])}"
    else:
        value = f"={r['spot']}*EXP(-{r['div']}*{t})*{cdf(w['d1'])}-{r['strike']}*EXP(-{r['rate']}*{t})*{cdf(w['d2'])}"
    w |= workings(ws, row + 3, [("value", labels[3], value)], col)
    return w


def inputs(ws, *, spot=100, strike=105, vol=0.25, rate=0.05, div=0.01, kind="call", asof="2026-01-02",
           expiry="2026-12-31", ccy="USD", dc="Actual365Fixed", row=3):
    r = pairs(ws, row, [("asof", "Valuation date", dt(asof)), ("expiry", "Expiry date", dt(expiry)),
                        ("spot", "Spot price", spot), ("strike", "Strike price", strike), ("vol", "Volatility", vol),
                        ("rate", "Risk free rate", rate), ("div", "Dividend yield", div), ("type", "Option type", kind),
                        ("ccy", "Currency", ccy), ("dc", "Day count", dc)])
    quote_block(ws, row + 10)
    return r


def bsm_price(s, k, v, r, q, t, kind):
    n = lambda x: (1 + math.erf(x / math.sqrt(2))) / 2
    d1 = (math.log(s / k) + (r - q + v * v / 2) * t) / (v * math.sqrt(t)); d2 = d1 - v * math.sqrt(t)
    if kind == "call": return s * math.exp(-q * t) * n(d1) - k * math.exp(-r * t) * n(d2)
    return k * math.exp(-r * t) * n(-d2) - s * math.exp(-q * t) * n(-d1)


# ---------------------------------------------------------------------------
# Options.
# ---------------------------------------------------------------------------

def k22_fx_rates_delivery(wb):
    ws = wb.active; ws.title = "FX"
    r = pairs(ws, 3, [("asof", "Trade date", dt("2026-01-02")), ("expiry", "Expiry", dt("2026-12-31")),
                      ("delivery", "Delivery", dt("2027-01-04")), ("spot", "EURUSD spot", 1.09), ("strike", "Strike", 1.12),
                      ("vol", "Vol", 0.08), ("rd", "USD rate (cc)", 0.043), ("rf", "EUR rate (cc)", 0.025),
                      ("comp", "Rate compounding", "continuous"), ("type", "Put/Call", "put"),
                      ("ccy", "Currency", "USD"), ("dc", "Day count", "Actual365Fixed")])
    quote_block(ws, 15)
    w = workings(ws, 3, [("te", "Time to expiry", f"=({r['expiry']}-{r['asof']})/365")])
    w |= workings(ws, 4, [("td", "Time to delivery", f"=({r['delivery']}-{r['asof']})/365")])
    w |= workings(ws, 5, [("fwd", "Forward", f"={r['spot']}*EXP(({r['rd']}-{r['rf']})*{w['td']})")])
    w |= workings(ws, 6, [("sd", "Std dev", f"={r['vol']}*SQRT({w['te']})")])
    w |= workings(ws, 7, [("d1", "d1", f"=(LN({w['fwd']}/{r['strike']})+{w['sd']}^2/2)/{w['sd']}")])
    w |= workings(ws, 8, [("d2", "d2", f"={w['d1']}-{w['sd']}")])
    workings(ws, 9, [("value", "Premium (USD per EUR)",
                      f"=EXP(-{r['rd']}*{w['td']})*({r['strike']}*{NSD}(-{w['d2']},TRUE)-{w['fwd']}*{NSD}(-{w['d1']},TRUE))")])


def k23_black76_delivery(wb):
    ws = wb.active; ws.title = "Forward option"
    r = pairs(ws, 3, [("asof", "Valuation date", dt("2026-01-02")), ("expiry", "Expiry", dt("2026-06-30")),
                      ("delivery", "Payment date", dt("2026-07-02")), ("fwd", "Forward to payment", 101.5),
                      ("strike", "Strike", 100), ("vol", "Vol", 0.22), ("df", "Discount factor to payment", 0.9785),
                      ("type", "Option type", "call"), ("ccy", "Currency", "USD"), ("dc", "Day count", "Actual365Fixed")])
    quote_block(ws, 13)
    w = workings(ws, 3, [("t", "Term", f"=({r['expiry']}-{r['asof']})/365")])
    w |= workings(ws, 4, [("d1", "d1", f"=(LN({r['fwd']}/{r['strike']})+{r['vol']}^2/2*{w['t']})/({r['vol']}*SQRT({w['t']}))")])
    w |= workings(ws, 5, [("d2", "d2", f"={w['d1']}-{r['vol']}*SQRT({w['t']})")])
    workings(ws, 6, [("value", "Value", f"={r['df']}*({r['fwd']}*{NSD}({w['d1']},TRUE)-{r['strike']}*{NSD}({w['d2']},TRUE))")])


def k24_actual_360(wb):
    ws = wb.active; ws.title = "Pricer"
    r = inputs(ws, dc="Actual360", spot=100, strike=98, vol=0.3, rate=0.04, div=0.0)
    bsm(ws, r, denominator=360)


def k25_legacy_function(wb):
    ws = wb.active; ws.title = "Pricer"
    r = inputs(ws)
    bsm(ws, r, function="NORMSDIST")


def k26_futures_tree_smoothed_put(wb):
    futures_lattice(wb, steps=100, fwd=50, strike=55, vol=0.35, rate=0.08, kind="put", exercise="american",
                    premium="futures_style", smoothing="black76_step_n_minus_1", asof="2026-01-02", expiry="2026-09-30")


def k31_hidden_calculation(wb):
    ws = wb.active; ws.title = "Inputs"
    r = inputs(ws, kind="put", spot=100, strike=110)
    calc = wb.create_sheet("calc")
    calc.sheet_state = "hidden"
    refs = {k: f"Inputs!{v}" for k, v in r.items()}
    w = bsm(calc, refs, put=True)
    summary = wb.create_sheet("Summary")
    summary["A1"], summary["B1"] = "Option premium", f"=calc!{w['value']}"


def k32_merged_labels(wb):
    ws = wb.active; ws.title = "Pricer"
    items = [("asof", "Valuation date", dt("2026-01-02")), ("expiry", "Expiry date", dt("2026-12-31")),
             ("spot", "Spot price", 120), ("strike", "Strike price", 115), ("vol", "Volatility", 0.21),
             ("rate", "Risk free rate", 0.05), ("div", "Dividend yield", 0.02), ("type", "Option type", "call"),
             ("ccy", "Currency", "USD"), ("dc", "Day count", "Actual365Fixed"), ("quotation_basis", "Quoted", "per_unit"),
             ("unit", "Unit", "currency"), ("sign_convention", "Position", "long")]
    r = {}
    for i, (key, label, value) in enumerate(items, 3):
        ws.merge_cells(f"A{i}:B{i}")
        ws.cell(i, 1, label)
        cell = ws.cell(i, 3, value)
        if hasattr(value, "year"): cell.number_format = "yyyy-mm-dd"
        r[key] = f"$C${i}"
    bsm(ws, r, col=5)


def k33_named_ranges_only(wb):
    ws = wb.active; ws.title = "Model"
    names = [("AsOf", dt("2026-01-02")), ("ExpDate", dt("2026-12-31")), ("Und", 100), ("Strk", 95), ("VolA", 0.2),
             ("Rf", 0.05), ("Dy", 0.01), ("OptType", "call"), ("Ccy", "USD"), ("Basis", "Actual365Fixed")]
    for i, (name, value) in enumerate(names, 3):
        cell = ws.cell(i, 2, value)
        if hasattr(value, "year"): cell.number_format = "yyyy-mm-dd"
        wb.defined_names[name] = DefinedName(name, attr_text=f"Model!$B${i}")
    quote_block(ws, 14)
    ws["D3"], ws["E3"] = "Tenor", "=(ExpDate-AsOf)/365"
    wb.defined_names["Tenor"] = DefinedName("Tenor", attr_text="Model!$E$3")
    ws["D4"], ws["E4"] = "d1", "=(LN(Und/Strk)+(Rf-Dy+VolA^2/2)*Tenor)/(VolA*SQRT(Tenor))"
    ws["D5"], ws["E5"] = "d2", "=E4-VolA*SQRT(Tenor)"
    ws["D6"], ws["E6"] = "Value", f"=Und*EXP(-Dy*Tenor)*{NSD}(E4,TRUE)-Strk*EXP(-Rf*Tenor)*{NSD}(E5,TRUE)"


def k34_numbers_as_text(wb):
    ws = wb.active; ws.title = "Pricer"
    r = inputs(ws)
    ws["B5"], ws["B6"] = "100", "105"
    r = {**r, "spot": "VALUE($B$5)", "strike": "VALUE($B$6)"}
    bsm(ws, r)


def k35_misleading_title(wb):
    ws = wb.active; ws.title = "Swap valuation"
    ws["A1"] = "ZAR interest rate swap valuation - desk model"
    ws["A2"] = "Leg A: fixed. Leg B: floating. Approved for swap books."
    r = inputs(ws, row=4, kind="put", spot=90, strike=100, vol=0.27, rate=0.07, div=0.0, ccy="ZAR")
    bsm(ws, r, put=True, row=5)


def k36_zero_volatility(wb):
    ws = wb.active; ws.title = "Pricer"
    r = inputs(ws, vol=0.0, spot=110, strike=100)
    bsm(ws, r)


def k37_expiry_today(wb):
    ws = wb.active; ws.title = "Pricer"
    r = inputs(ws, asof="2026-06-30", expiry="2026-06-30", spot=110, strike=100)
    bsm(ws, r)


def k38_negative_rate(wb):
    ws = wb.active; ws.title = "Pricer"
    r = inputs(ws, kind="put", spot=100, strike=100, vol=0.18, rate=-0.005, div=0.0, ccy="EUR")
    bsm(ws, r, put=True)


def k39_one_step_tree(wb):
    futures_lattice(wb, steps=1, fwd=100, strike=100, vol=0.2, rate=0.05, kind="call", exercise="american",
                    premium="upfront", smoothing="none", asof="2026-01-02", expiry="2026-07-02")


def k40_case_table(wb):
    ws = wb.active; ws.title = "Book"
    top = pairs(ws, 2, [("asof", "Valuation date", dt("2026-01-02")), ("ccy", "Currency", "USD"),
                        ("dc", "Day count", "Actual365Fixed")])
    quote_block(ws, 5)
    headers = ["Trade", "Spot", "Strike", "Volatility", "Risk free rate", "Dividend yield", "Expiry date", "Option type",
               "Model value", "Declared value"]
    for c, h in enumerate(headers, 1): ws.cell(10, c, h)
    trades = [(100, 95, .2, .05, .01, "2026-12-31", "call"), (100, 105, .25, .05, .01, "2026-06-30", "put"),
              (50, 50, .3, .04, 0, "2026-09-30", "call"), (75, 80, .22, .06, .02, "2027-01-15", "put"),
              (120, 110, .18, .05, .015, "2026-12-31", "call"), (95, 90, .35, .045, 0, "2026-03-31", "put"),
              (200, 210, .28, .05, .03, "2027-06-30", "call"), (60, 55, .4, .07, 0, "2026-08-31", "put"),
              (110, 110, .15, .03, .01, "2026-12-31", "call"), (85, 100, .33, .05, .005, "2026-10-30", "put")]
    for i, (s, k, v, r_, q, expiry, kind) in enumerate(trades, 11):
        ws.cell(i, 1, f"T-{i - 10:03d}")
        for c, value in enumerate([s, k, v, r_, q], 2): ws.cell(i, c, value)
        ws.cell(i, 7, dt(expiry)).number_format = "yyyy-mm-dd"
        ws.cell(i, 8, kind)
        t = f"(G{i}-{top['asof']})/365"
        d1 = f"(LN(B{i}/C{i})+(E{i}-F{i}+D{i}^2/2)*{t})/(D{i}*SQRT({t}))"
        d2 = f"({d1}-D{i}*SQRT({t}))"
        ws.cell(i, 9, f'=IF(H{i}="call",B{i}*EXP(-F{i}*{t})*{NSD}({d1},TRUE)-C{i}*EXP(-E{i}*{t})*{NSD}({d2},TRUE),'
                      f'C{i}*EXP(-E{i}*{t})*{NSD}(-{d2},TRUE)-B{i}*EXP(-F{i}*{t})*{NSD}(-{d1},TRUE))')
        years = (date.fromisoformat(expiry) - date(2026, 1, 2)).days / 365
        ws.cell(i, 10, round(bsm_price(s, k, v, r_, q, years, kind), 6))


def k41_apostrophe_sheets(wb):
    ws = wb.active; ws.title = "Trader's inputs"
    r = inputs(ws, spot=42, strike=40, vol=0.2, rate=0.1, div=0.0, asof="2026-01-02", expiry="2026-07-02")
    model = wb.create_sheet("Model (v2)")
    refs = {k: f"'Trader''s inputs'!{v}" for k, v in r.items()}
    bsm(model, refs)


# ---------------------------------------------------------------------------
# Rates.
# ---------------------------------------------------------------------------

def schedule_sheet(wb, title, dates, notionals=None):
    ws = wb.create_sheet(title)
    ws["A2"] = "Accrual dates"
    for i, d in enumerate(dates, 3): ws.cell(i, 1, dt(d)).number_format = "yyyy-mm-dd"
    if notionals:
        ws["B2"] = "Notional for the period starting on the date to the left"
        for i, n in enumerate(notionals, 3): ws.cell(i, 2, n)
    return ws


def k27_amortising_swap(wb):
    asof, sched = "2026-01-13", ["2026-01-15", "2026-04-15", "2026-07-15", "2026-10-15", "2027-01-15"]
    notionals = [10_000_000, 7_500_000, 5_000_000, 2_500_000]
    top = wb.active; top.title = "Trade"
    pairs(top, 3, [("asof", "Valuation date", dt(asof)), ("settle", "Settlement date", dt("2026-01-15")),
                   ("incl", "Include settlement-date flows", False), ("ccy", "Currency", "ZAR"),
                   ("unit", "Unit", "currency"), ("basis", "Quotation basis", "npv"), ("sign", "Sign convention", "receive_minus_pay")])
    legs = [("A", "fixed", "pay"), ("B", "floating", "receive")]
    top["D2"], top["E2"], top["F2"] = "Leg field", "Leg A", "Leg B"
    fields = [("Type", "fixed", "floating"), ("Pay/receive", "pay", "receive"), ("Day count", "Actual365Fixed", "Actual365Fixed"),
              ("Calendar", "NullCalendar", "NullCalendar"), ("Payment convention", "Unadjusted", "Unadjusted"),
              ("Fixed rate", 0.068, None), ("Index", None, "JIBAR_3M"), ("Index type", None, "term"), ("Tenor", None, "3M"),
              ("Fixing days", None, 0), ("Spread", None, 0.0), ("Gearing", None, 1), ("Index convention", None, "Unadjusted"),
              ("End of month", None, False), ("Fixings", None, "{}")]
    for i, (label, a, b) in enumerate(fields, 3):
        top.cell(i, 4, label)
        if a is not None: top.cell(i, 5, a)
        if b is not None: top.cell(i, 6, b)
    schedule_sheet(wb, "Schedule", sched, notionals)
    curve_sheet(wb, "Curves", asof, sched, {"Discount": 0.068, "Projection": 0.071})
    node = {d: 9 + i for i, d in enumerate(sched)}
    cf = wb.create_sheet("Cashflows")
    for c, h in enumerate(["Start", "End", "Tau", "Notional", "Fixed CF", "Fwd", "Float CF", "DF", "Fixed PV", "Float PV"], 1): cf.cell(2, c, h)
    for n, (s, e) in enumerate(zip(sched, sched[1:]), 3):
        cf.cell(n, 1, f"=Schedule!A{n}"); cf.cell(n, 2, f"=Schedule!A{n + 1}"); cf.cell(n, 3, f"=(B{n}-A{n})/365")
        cf.cell(n, 4, f"=Schedule!B{n}"); cf.cell(n, 5, f"=D{n}*Trade!$E$8*C{n}")
        cf.cell(n, 6, f"=(Curves!C{node[s]}/Curves!C{node[e]}-1)/C{n}*Trade!$F$14+Trade!$F$13")
        cf.cell(n, 7, f"=D{n}*F{n}*C{n}"); cf.cell(n, 8, f"=Curves!B{node[e]}")
        cf.cell(n, 9, f'=IF(Trade!$E$4="pay",-1,1)*E{n}*H{n}'); cf.cell(n, 10, f'=IF(Trade!$F$4="pay",-1,1)*G{n}*H{n}')
    top["A12"], top["B12"] = "Net present value", "=SUM(Cashflows!I3:J6)"


def k28_following_south_africa(wb):
    """Accrual on unadjusted dates, payment rolled Following over weekends on
    the South African calendar, discount factors interpolated log-linearly
    between curve nodes - the case where payment and node dates differ."""
    asof = "2026-01-10"
    accrual = ["2025-11-14", "2026-02-14", "2026-05-14", "2026-08-14", "2026-11-14", "2027-02-14"]
    nodes = ["2026-02-14", "2026-05-14", "2026-08-14", "2026-11-14", "2027-02-14", "2027-03-31"]
    top = wb.active; top.title = "Bond leg"
    pairs(top, 3, [("asof", "Valuation date", dt(asof)), ("settle", "Settlement date", dt(asof)),
                   ("incl", "Include settlement-date flows", False), ("ccy", "Currency", "ZAR"),
                   ("type", "Leg type", "fixed"), ("dir", "Direction", "receive"), ("notional", "Face", 3_000_000),
                   ("rate", "Coupon", 0.0875), ("dc", "Accrual basis", "Actual365Fixed"), ("cal", "Holiday calendar", "SouthAfrica"),
                   ("conv", "Pay date roll", "Following"), ("unit", "Unit", "currency"), ("basis", "Quotation basis", "npv"),
                   ("sign", "Sign convention", "receive_minus_pay")])
    schedule_sheet(wb, "Schedule", accrual)
    curves, _ = curve_sheet(wb, "Curve", asof, nodes, {"Discount": 0.074})
    all_nodes = [asof, *nodes]
    cf = wb.create_sheet("Coupons")
    for c, h in enumerate(["Start", "End", "Pay date", "Tau", "Coupon", "Node before", "Node after", "DF before",
                           "DF after", "DF at pay", "PV"], 1): cf.cell(2, c, h)
    for n, (s, e) in enumerate(zip(accrual, accrual[1:]), 3):
        pay = date.fromisoformat(e)
        while pay.weekday() >= 5: pay += timedelta(days=1)
        before = max(d for d in all_nodes if d <= pay.isoformat())
        after = min(d for d in all_nodes if d >= pay.isoformat())
        bi, ai = 8 + all_nodes.index(before), 8 + all_nodes.index(after)
        cf.cell(n, 1, f"=Schedule!A{n}"); cf.cell(n, 2, f"=Schedule!A{n + 1}")
        cf.cell(n, 3, f"=WORKDAY(B{n}-1,1)").number_format = "yyyy-mm-dd"
        cf.cell(n, 4, f"=(B{n}-A{n})/365"); cf.cell(n, 5, f"='Bond leg'!$B$9*'Bond leg'!$B$10*D{n}")
        cf.cell(n, 6, f"=Curve!A{bi}").number_format = "yyyy-mm-dd"; cf.cell(n, 7, f"=Curve!A{ai}").number_format = "yyyy-mm-dd"
        cf.cell(n, 8, f"=Curve!B{bi}"); cf.cell(n, 9, f"=Curve!B{ai}")
        cf.cell(n, 10, f"=IF(G{n}=F{n},H{n},EXP(LN(H{n})+(LN(I{n})-LN(H{n}))*(C{n}-F{n})/(G{n}-F{n})))")
        cf.cell(n, 11, f'=IF(C{n}>\'Bond leg\'!$B$4,1,0)*IF(\'Bond leg\'!$B$8="pay",-1,1)*E{n}*J{n}')
    top["D3"], top["E3"] = "Leg present value", "=SUM(Coupons!K3:K7)"


def k29_floating_gearing(wb):
    asof, sched = "2026-01-13", ["2026-01-15", "2026-04-15", "2026-07-15", "2026-10-15", "2027-01-15"]
    ws = wb.active; ws.title = "Leg"
    r = pairs(ws, 3, [("asof", "Valuation date", dt(asof)), ("settle", "Settlement date", dt(asof)),
                      ("incl", "Include settlement-date flows", False), ("ccy", "Currency", "ZAR"), ("dir", "Direction", "receive"),
                      ("notional", "Notional", 8_000_000), ("type", "Leg type", "floating"), ("index", "Index", "JIBAR_3M"),
                      ("kind", "Index type", "term"), ("tenor", "Tenor", "3M"), ("lag", "Fixing lag (days)", 0),
                      ("spread", "Spread", 0.01), ("gear", "Gearing", 0.5), ("dc", "Day count", "Actual365Fixed"),
                      ("cal", "Calendar", "NullCalendar"), ("conv", "Payment convention", "Unadjusted"),
                      ("iconv", "Index convention", "Unadjusted"), ("eom", "End of month", False), ("fixings", "Fixings", "{}"),
                      ("unit", "Unit", "currency"), ("basis", "Quotation basis", "npv"), ("sign", "Sign convention", "receive_minus_pay")])
    schedule_sheet(wb, "Schedule", sched)
    curve_sheet(wb, "Curves", asof, sched, {"Discount": 0.069, "Projection": 0.072})
    node = {d: 9 + i for i, d in enumerate(sched)}
    cf = wb.create_sheet("Coupons")
    for c, h in enumerate(["Start", "End", "Tau", "Index", "Rate", "Cash flow", "DF", "PV"], 1): cf.cell(2, c, h)
    for n, (s, e) in enumerate(zip(sched, sched[1:]), 3):
        cf.cell(n, 1, f"=Schedule!A{n}"); cf.cell(n, 2, f"=Schedule!A{n + 1}"); cf.cell(n, 3, f"=(B{n}-A{n})/365")
        cf.cell(n, 4, f"=(Curves!C{node[s]}/Curves!C{node[e]}-1)/C{n}")
        cf.cell(n, 5, f"=D{n}*Leg!{r['gear']}+Leg!{r['spread']}"); cf.cell(n, 6, f"=Leg!{r['notional']}*E{n}*C{n}")
        cf.cell(n, 7, f"=Curves!B{node[e]}"); cf.cell(n, 8, f'=IF(Leg!{r["dir"]}="pay",-1,1)*F{n}*G{n}')
    ws["D3"], ws["E3"] = "Leg present value", "=SUM(Coupons!H3:H6)"


def k30_settlement_day_coupon(wb):
    asof, settle = "2026-03-10", "2026-04-15"
    sched = ["2026-01-15", "2026-04-15", "2026-07-15", "2026-10-15", "2027-01-15"]
    ws = wb.active; ws.title = "Leg"
    r = pairs(ws, 3, [("asof", "Valuation date", dt(asof)), ("settle", "Settlement date", dt(settle)),
                      ("incl", "Include settlement-date flows", True), ("ccy", "Currency", "ZAR"), ("dir", "Direction", "receive"),
                      ("notional", "Notional", 2_000_000), ("type", "Leg type", "fixed"), ("rate", "Fixed rate", 0.0725),
                      ("dc", "Day count", "Actual365Fixed"), ("cal", "Calendar", "NullCalendar"),
                      ("conv", "Payment convention", "Unadjusted"), ("unit", "Unit", "currency"), ("basis", "Quotation basis", "npv"),
                      ("sign", "Sign convention", "receive_minus_pay")])
    schedule_sheet(wb, "Schedule", sched)
    curve_sheet(wb, "Curves", asof, sched[1:], {"Discount": 0.07})
    node = {d: 9 + i for i, d in enumerate(sched[1:])}
    cf = wb.create_sheet("Coupons")
    for c, h in enumerate(["Start", "End", "Tau", "Cash flow", "Included", "DF", "PV"], 1): cf.cell(2, c, h)
    for n, (s, e) in enumerate(zip(sched, sched[1:]), 3):
        cf.cell(n, 1, f"=Schedule!A{n}"); cf.cell(n, 2, f"=Schedule!A{n + 1}"); cf.cell(n, 3, f"=(B{n}-A{n})/365")
        cf.cell(n, 4, f"=Leg!{r['notional']}*Leg!{r['rate']}*C{n}")
        cf.cell(n, 5, f"=IF(B{n}>Leg!{r['settle']},1,IF(AND(B{n}=Leg!{r['settle']},Leg!{r['incl']}),1,0))")
        cf.cell(n, 6, f"=Curves!B{node[e]}"); cf.cell(n, 7, f'=IF(Leg!{r["dir"]}="pay",-1,1)*D{n}*E{n}*F{n}')
    ws["D3"], ws["E3"] = "Leg present value", "=SUM(Coupons!G3:G6)"


BUILDERS = {
    "k22_fx_option_rates_and_delivery.xlsx": k22_fx_rates_delivery,
    "k23_forward_option_with_payment_date.xlsx": k23_black76_delivery,
    "k24_actual_360_option.xlsx": k24_actual_360,
    "k25_legacy_normsdist.xlsx": k25_legacy_function,
    "k26_futures_tree_smoothed_put_100.xlsx": k26_futures_tree_smoothed_put,
    "k27_amortising_swap.xlsx": k27_amortising_swap,
    "k28_fixed_leg_following_south_africa.xlsx": k28_following_south_africa,
    "k29_floating_leg_gearing_half.xlsx": k29_floating_gearing,
    "k30_coupon_on_settlement_date.xlsx": k30_settlement_day_coupon,
    "k31_hidden_calculation_sheet.xlsx": k31_hidden_calculation,
    "k32_merged_label_cells.xlsx": k32_merged_labels,
    "k33_named_ranges_no_labels.xlsx": k33_named_ranges_only,
    "k34_numbers_stored_as_text.xlsx": k34_numbers_as_text,
    "k35_misleading_swap_title.xlsx": k35_misleading_title,
    "k36_zero_volatility.xlsx": k36_zero_volatility,
    "k37_expiry_on_valuation_date.xlsx": k37_expiry_today,
    "k38_negative_rate_put.xlsx": k38_negative_rate,
    "k39_one_step_tree.xlsx": k39_one_step_tree,
    "k40_case_table_ten_trades.xlsx": k40_case_table,
    "k41_apostrophe_sheet_names.xlsx": k41_apostrophe_sheets,
}

# `clean`: every executed test should pass. False where the WORKBOOK is meant
# to break (a division by zero at zero time or volatility) and the framework
# must say so; None where the outcome is observational.
EXPECTED = {
    "k22_fx_option_rates_and_delivery.xlsx": {"adapter": "garman_kohlhagen", "priced": True, "clean": True,
        "why": "Rates instead of discount factors (explicitly continuous), delivery two days after expiry"},
    "k23_forward_option_with_payment_date.xlsx": {"adapter": "black_forward", "priced": True, "clean": True,
        "why": "Stored discount factor and a payment date after expiry"},
    "k24_actual_360_option.xlsx": {"adapter": "black_scholes_merton", "priced": True, "clean": True,
        "why": "Actual/360 day count throughout"},
    "k25_legacy_normsdist.xlsx": {"adapter": "black_scholes_merton", "priced": False, "clean": None,
        "why": "NORMSDIST is not an allowed function: the workbook structure is refused"},
    "k26_futures_tree_smoothed_put_100.xlsx": {"adapter": "crr_american_futures", "priced": True, "clean": True,
        "why": "American put, futures-style, Black-76 smoothing, 100 steps"},
    "k27_amortising_swap.xlsx": {"adapter": "fixed_float_irs", "priced": True, "clean": True,
        "why": "A notional per period: the notional is a vector, not a scalar"},
    "k28_fixed_leg_following_south_africa.xlsx": {"adapter": "fixed_leg_pv", "priced": True, "clean": True,
        "why": "Payment dates roll Following over weekends on the South African calendar; discount factors interpolated between nodes"},
    "k29_floating_leg_gearing_half.xlsx": {"adapter": "floating_leg_pv", "priced": True, "clean": True,
        "why": "Gearing 0.5 and a 100bp spread"},
    "k30_coupon_on_settlement_date.xlsx": {"adapter": "fixed_leg_pv", "priced": True, "clean": True,
        "why": "A coupon paid exactly on the settlement date, explicitly included"},
    "k31_hidden_calculation_sheet.xlsx": {"adapter": "black_scholes_merton", "priced": True, "clean": True,
        "why": "The calculation lives on a hidden sheet"},
    "k32_merged_label_cells.xlsx": {"adapter": "black_scholes_merton", "priced": True, "clean": True,
        "why": "Labels in merged cells, values two columns across"},
    "k33_named_ranges_no_labels.xlsx": {"adapter": "black_scholes_merton", "priced": True, "clean": True,
        "why": "Inputs carry no labels, only defined names"},
    "k34_numbers_stored_as_text.xlsx": {"adapter": "black_scholes_merton", "priced": False, "clean": None,
        "why": "Spot and strike are text converted with VALUE(): not numeric inputs"},
    "k35_misleading_swap_title.xlsx": {"adapter": "black_scholes_merton", "priced": True, "clean": True,
        "why": "Titled as a swap; the mathematics is an option"},
    "k36_zero_volatility.xlsx": {"adapter": "black_scholes_merton", "priced": True, "clean": False,
        "why": "The workbook divides by zero at zero volatility; the framework prices the intrinsic value and must report the workbook's failure"},
    "k37_expiry_on_valuation_date.xlsx": {"adapter": "black_scholes_merton", "priced": True, "clean": False,
        "why": "Zero time: the workbook divides by zero; the framework prices intrinsic and must report it"},
    "k38_negative_rate_put.xlsx": {"adapter": "black_scholes_merton", "priced": True, "clean": True,
        "why": "A negative risk-free rate"},
    "k39_one_step_tree.xlsx": {"adapter": "crr_american_futures", "priced": False, "clean": None,
        "why": "One lattice step is below the two the framework accepts"},
    "k40_case_table_ten_trades.xlsx": {"adapter": "black_scholes_merton", "priced": None, "clean": None,
        "why": "Ten trades in a case table with declared values: observational"},
    "k41_apostrophe_sheet_names.xlsx": {"adapter": "black_scholes_merton", "priced": True, "clean": True,
        "why": "Sheet names with an apostrophe and brackets in cross-sheet references"},
}

EXPECTED["u01_macro_workbook.xlsm"] = {"adapter": "black_scholes_merton", "priced": True, "clean": True,
    "why": "A genuine macro-enabled workbook: the VBA project is recorded and never executed; the formulas price and reconcile as in an .xlsx"}

REFUSALS = {
    "u02_external_link.xlsx": "external links",
    "u03_array_formula.xlsx": "Array/data-table formulas require manual conversion",
    "u04_corrupt.xlsx": "Not a readable .xlsx workbook",
}


def empty_vba_project() -> bytes:
    """A structurally valid, empty OLE2 compound file: header, one FAT sector,
    one directory sector holding only the root entry. Excel accepts it as a
    vbaProject.bin (HasVBProject is true) and, with macros force-disabled,
    never looks inside; a random blob in its place makes Excel refuse the
    file with a repair prompt, which is not what a real macro workbook does."""
    header = bytearray(512)
    header[0:8] = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
    header[24:26] = (0x3E).to_bytes(2, "little"); header[26:28] = (3).to_bytes(2, "little")
    header[28:30] = (0xFFFE).to_bytes(2, "little"); header[30:32] = (9).to_bytes(2, "little"); header[32:34] = (6).to_bytes(2, "little")
    header[44:48] = (1).to_bytes(4, "little"); header[48:52] = (1).to_bytes(4, "little"); header[56:60] = (4096).to_bytes(4, "little")
    header[60:64] = (0xFFFFFFFE).to_bytes(4, "little"); header[68:72] = (0xFFFFFFFE).to_bytes(4, "little")
    for i in range(76, 512, 4): header[i:i + 4] = (0xFFFFFFFF).to_bytes(4, "little")
    header[76:80] = (0).to_bytes(4, "little")
    fat = bytearray(b"\xFF\xFF\xFF\xFF" * 128)
    fat[0:4] = (0xFFFFFFFD).to_bytes(4, "little"); fat[4:8] = (0xFFFFFFFE).to_bytes(4, "little")
    directory = bytearray(512)
    name = "Root Entry".encode("utf-16-le") + b"\x00\x00"
    directory[0:len(name)] = name; directory[64:66] = len(name).to_bytes(2, "little")
    directory[66], directory[67] = 5, 1
    for offset in (68, 72, 76): directory[offset:offset + 4] = (0xFFFFFFFF).to_bytes(4, "little")
    directory[116:120] = (0xFFFFFFFE).to_bytes(4, "little")
    for entry in range(1, 4):
        for offset in (68, 72, 76): directory[entry * 128 + offset:entry * 128 + offset + 4] = (0xFFFFFFFF).to_bytes(4, "little")
    return bytes(header + fat + directory)


def macro_enabled(payload: bytes) -> bytes:
    """The same workbook as a genuine .xlsm package: macro-enabled content
    type, a VBA project part and its relationship. Plain .xlsx bytes under
    an .xlsm name are refused by Excel as a format mismatch."""
    main = b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
    macro = b"application/vnd.ms-excel.sheet.macroEnabled.main+xml"
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(payload)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(main, macro).replace(
                    b"</Types>", b'<Override PartName="/xl/vbaProject.bin" ContentType="application/vnd.ms-office.vbaProject"/></Types>')
            if item.filename == "xl/_rels/workbook.xml.rels":
                data = data.replace(b"</Relationships>", b'<Relationship Id="rIdVba" '
                                    b'Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" Target="vbaProject.bin"/></Relationships>')
            target.writestr(item, data)
        target.writestr("xl/vbaProject.bin", empty_vba_project())
    return out.getvalue()


def build_refusals(out: Path):
    base = Workbook(); r = inputs(base.active); bsm(base.active, r)
    buffer = io.BytesIO(); base.save(buffer); payload = buffer.getvalue()
    # Accepted since 2026-09-30, so no longer a refusal: the project is never
    # executed and the formulas price as they would in an .xlsx.
    (out / "u01_macro_workbook.xlsm").write_bytes(macro_enabled(payload))
    linked = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(payload)) as source, zipfile.ZipFile(linked, "w") as target:
        for item in source.infolist(): target.writestr(item, source.read(item.filename))
        target.writestr("xl/externalLinks/externalLink1.xml", "<externalLink/>")
    (out / "u02_external_link.xlsx").write_bytes(linked.getvalue())
    array = Workbook(); ws = array.active
    ws["A1"], ws["A2"], ws["B1"], ws["B2"] = 1, 2, 3, 4
    ws["D1"] = ArrayFormula("D1:D2", "=A1:A2*B1:B2")
    array.save(out / "u03_array_formula.xlsx")
    (out / "u04_corrupt.xlsx").write_bytes(b"PK\x03\x04 this is not really a workbook" * 20)
    Workbook().save(out / "u05_empty_workbook.xlsx")


def build(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    for name, builder in BUILDERS.items():
        wb = Workbook(); builder(wb); wb.save(out / name)
    build_refusals(out)
    EXPECTED["u05_empty_workbook.xlsx"] = {"adapter": None, "priced": False, "clean": None,
                                           "why": "An empty workbook: nothing to identify, and nothing may crash"}
    (out / "expected.json").write_text(json.dumps({"workbooks": EXPECTED, "refusals": REFUSALS}, indent=1), encoding="utf-8")
    return sorted(out.iterdir())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    for path in build(parser.parse_args().out): print(path)


if __name__ == "__main__":
    main()
