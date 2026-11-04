"""Build ten clean workbooks (no gaps, no traps) for framework testing.

    python samples\\build_clean_set.py [--out DIR]

Each workbook is a straightforward, fully specified instance of a model the
framework already has an adapter for. EXPECTED lists the independently
computed value every one should price to.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName

HERE = Path(__file__).resolve().parent
NSD = "_xlfn.NORM.S.DIST"


def dt(v): return datetime.fromisoformat(v)


def pairs(ws, row, items, col=1):
    refs = {}
    for off, (key, label, value) in enumerate(items):
        r = row + off
        ws.cell(r, col, label)
        c = ws.cell(r, col + 1, value)
        if isinstance(value, datetime): c.number_format = "yyyy-mm-dd"
        refs[key] = f"${get_column_letter(col + 1)}${r}"
    return refs


def workings(ws, row, items, col=4):
    refs = {}
    for off, (key, label, formula) in enumerate(items):
        r = row + off
        ws.cell(r, col, label); ws.cell(r, col + 1, formula)
        refs[key] = f"${get_column_letter(col + 1)}${r}"
    return refs


def quote_block(ws, row, basis="per_unit"):
    return pairs(ws, row, [("quotation_basis", "Quoted", basis), ("unit", "Unit", "currency"),
                           ("sign_convention", "Position", "long")])


def title(ws, text):
    ws["A1"] = text; ws["A1"].font = Font(bold=True)
    ws.column_dimensions["A"].width = 22; ws.column_dimensions["D"].width = 16; ws.column_dimensions["E"].width = 14


# --- Black-Scholes-Merton on a spot -------------------------------------------------

def bsm(wb, *, sheet, heading, asof, expiry, spot, strike, vol, rate, div, kind, ccy,
        labels=("Valuation date", "Expiry date", "Spot price", "Strike price", "Volatility",
                "Risk free rate", "Dividend yield", "Option type", "Currency", "Day count")):
    ws = wb.active; ws.title = sheet; title(ws, heading)
    r = pairs(ws, 3, [("asof", labels[0], dt(asof)), ("expiry", labels[1], dt(expiry)),
                      ("spot", labels[2], spot), ("strike", labels[3], strike), ("vol", labels[4], vol),
                      ("rate", labels[5], rate), ("div", labels[6], div), ("type", labels[7], kind),
                      ("ccy", labels[8], ccy), ("dc", labels[9], "Actual365Fixed")])
    quote_block(ws, 14)
    ws["D3"] = "Workings"; ws["D3"].font = Font(bold=True)
    w = workings(ws, 4, [("t", "Term", f"=({r['expiry']}-{r['asof']})/365")]); t = w["t"]
    w |= workings(ws, 5, [("d1", "d1", f"=(LN({r['spot']}/{r['strike']})+({r['rate']}-{r['div']}+{r['vol']}^2/2)*{t})/({r['vol']}*SQRT({t}))")])
    w |= workings(ws, 6, [("d2", "d2", f"={w['d1']}-{r['vol']}*SQRT({t})")])
    if kind == "call":
        v = f"={r['spot']}*EXP(-{r['div']}*{t})*{NSD}({w['d1']},TRUE)-{r['strike']}*EXP(-{r['rate']}*{t})*{NSD}({w['d2']},TRUE)"
    else:
        v = f"={r['strike']}*EXP(-{r['rate']}*{t})*{NSD}(-{w['d2']},TRUE)-{r['spot']}*EXP(-{r['div']}*{t})*{NSD}(-{w['d1']},TRUE)"
    workings(ws, 7, [("value", "Value", v)])


def c01_bsm_put(wb):
    bsm(wb, sheet="Pricing", heading="European equity put – Black-Scholes-Merton",
        asof="2026-01-02", expiry="2026-12-31", spot=100, strike=105, vol=0.25, rate=0.05, div=0.02, kind="put", ccy="USD")


def c02_bsm_call_two_year(wb):
    bsm(wb, sheet="Valuation", heading="Two-year equity call", asof="2026-03-31", expiry="2028-03-31",
        spot=250, strike=240, vol=0.18, rate=0.04, div=0.015, kind="call", ccy="EUR",
        labels=("Pricing date", "Maturity date", "Underlying price", "Exercise price", "Implied volatility",
                "Continuous risk free rate", "Continuous dividend yield", "Call or put", "Currency", "Day count basis"))


def c03_bsm_put_no_dividend(wb):
    bsm(wb, sheet="Sheet1", heading="Equity put, no dividends", asof="2026-06-30", expiry="2027-06-30",
        spot=42, strike=40, vol=0.32, rate=0.045, div=0.0, kind="put", ccy="GBP")


def c04_bsm_call_short_high_vol(wb):
    bsm(wb, sheet="Option", heading="Three-month call, high volatility", asof="2026-01-02", expiry="2026-04-02",
        spot=1500, strike=1600, vol=0.45, rate=0.065, div=0.03, kind="call", ccy="ZAR")


# --- Black-76 on a forward, stored discount factor -------------------------------------------------

def black76(wb, *, fwd, strike, vol, df, kind, ccy, asof, expiry, delivery):
    ws = wb.active; ws.title = "Forward option"; title(ws, "Option on a forward – Black 76")
    r = pairs(ws, 3, [("asof", "Valuation date", dt(asof)), ("expiry", "Expiry date", dt(expiry)),
                      ("delivery", "Delivery date", dt(delivery)), ("fwd", "Forward price", fwd),
                      ("strike", "Strike", strike), ("vol", "Volatility", vol),
                      ("df", "Discount factor to delivery", df), ("type", "Option type", kind),
                      ("ccy", "Currency", ccy), ("dc", "Day count", "Actual365Fixed")])
    quote_block(ws, 14)
    ws["D3"] = "Workings"; ws["D3"].font = Font(bold=True)
    w = workings(ws, 4, [("t", "Term", f"=({r['expiry']}-{r['asof']})/365")]); t = w["t"]
    w |= workings(ws, 5, [("d1", "d1", f"=(LN({r['fwd']}/{r['strike']})+{r['vol']}^2/2*{t})/({r['vol']}*SQRT({t}))")])
    w |= workings(ws, 6, [("d2", "d2", f"={w['d1']}-{r['vol']}*SQRT({t})")])
    if kind == "call":
        v = f"={r['df']}*({r['fwd']}*{NSD}({w['d1']},TRUE)-{r['strike']}*{NSD}({w['d2']},TRUE))"
    else:
        v = f"={r['df']}*({r['strike']}*{NSD}(-{w['d2']},TRUE)-{r['fwd']}*{NSD}(-{w['d1']},TRUE))"
    workings(ws, 7, [("value", "Value", v)])


def c05_black76_call(wb):
    black76(wb, fwd=102, strike=100, vol=0.2, df=0.97, kind="call", ccy="USD",
            asof="2026-01-02", expiry="2026-12-31", delivery="2027-01-04")


def c06_black76_put(wb):
    black76(wb, fwd=65.5, strike=70, vol=0.35, df=0.985, kind="put", ccy="USD",
            asof="2026-02-02", expiry="2026-08-03", delivery="2026-08-05")


# --- Garman-Kohlhagen FX, both discount factors and a delivery date stored --------------------------

def fx(wb, *, pair, spot, strike, vol, dfd, dff, kind, dom, asof, expiry, delivery):
    ws = wb.active; ws.title = "FX option"; title(ws, f"{pair} vanilla – Garman-Kohlhagen")
    r = pairs(ws, 3, [("asof", "Valuation date", dt(asof)), ("expiry", "Expiry date", dt(expiry)),
                      ("delivery", "Delivery date", dt(delivery)), ("spot", f"{pair} spot", spot),
                      ("strike", "Strike", strike), ("vol", "Volatility", vol),
                      ("dfd", f"{dom} discount factor", dfd), ("dff", f"{pair[:3] if pair[3:] == dom else pair[3:]} discount factor", dff),
                      ("type", "Option type", kind), ("ccy", "Currency", dom), ("dc", "Day count", "Actual365Fixed")])
    quote_block(ws, 15)
    ws["D3"] = "Workings"; ws["D3"].font = Font(bold=True)
    w = workings(ws, 4, [("t", "Term", f"=({r['expiry']}-{r['asof']})/365")]); t = w["t"]
    w |= workings(ws, 5, [("fwd", "Outright forward", f"={r['spot']}*{r['dff']}/{r['dfd']}")])
    w |= workings(ws, 6, [("d1", "d1", f"=(LN({w['fwd']}/{r['strike']})+{r['vol']}^2/2*{t})/({r['vol']}*SQRT({t}))")])
    w |= workings(ws, 7, [("d2", "d2", f"={w['d1']}-{r['vol']}*SQRT({t})")])
    if kind == "call":
        v = f"={r['dfd']}*({w['fwd']}*{NSD}({w['d1']},TRUE)-{r['strike']}*{NSD}({w['d2']},TRUE))"
    else:
        v = f"={r['dfd']}*({r['strike']}*{NSD}(-{w['d2']},TRUE)-{w['fwd']}*{NSD}(-{w['d1']},TRUE))"
    workings(ws, 8, [("value", f"Premium ({dom} per unit)", v)])


def c07_fx_call_usdzar(wb):
    fx(wb, pair="USDZAR", spot=18.5, strike=19, vol=0.15, dfd=0.93, dff=0.96, kind="call", dom="ZAR",
       asof="2026-01-02", expiry="2026-12-31", delivery="2027-01-04")


def c08_fx_put_eurusd(wb):
    fx(wb, pair="EURUSD", spot=1.08, strike=1.10, vol=0.09, dfd=0.975, dff=0.985, kind="put", dom="USD",
       asof="2026-04-01", expiry="2026-10-01", delivery="2026-10-05")


# --- Cash-or-nothing digital call (the approved recipe) ----------------------------------------------

def c09_digital_call(wb):
    ws = wb.active; ws.title = "Binary"; title(ws, "Cash-or-nothing digital call")
    r = pairs(ws, 3, [("asof", "As of", dt("2026-03-31")), ("expiry", "Expiry", dt("2027-03-31")),
                      ("spot", "Spot", 100), ("strike", "Strike", 95), ("vol", "Vol", 0.22),
                      ("rate", "Rate", 0.05), ("div", "Yield", 0.01), ("cash", "Payout", 10),
                      ("type", "Option type", "call"), ("ccy", "Ccy", "USD"), ("dc", "Basis", "Actual365Fixed")])
    quote_block(ws, 15, basis="npv")
    ws["D3"] = "Workings"; ws["D3"].font = Font(bold=True)
    w = workings(ws, 4, [("t", "T", f"=({r['expiry']}-{r['asof']})/365")])
    w |= workings(ws, 5, [("d2", "d2", f"=(LN({r['spot']}/{r['strike']})+({r['rate']}-{r['div']}-{r['vol']}^2/2)*{w['t']})/({r['vol']}*SQRT({w['t']}))")])
    workings(ws, 6, [("value", "Value", f"={r['cash']}*EXP(-{r['rate']}*{w['t']})*{NSD}({w['d2']},TRUE)")])


# --- CRR lattice on a futures price (same layout as the stress set) ------------------------------

def lattice(wb, *, steps, items, probability, discount, sheet="Inputs"):
    ws = wb.active; ws.title = sheet
    ws["A1"] = "Option lattice"
    ws["A4"], ws["D4"] = "Inputs", "Workings"
    r = pairs(ws, 5, items)
    names = {"UND": r["und"], "STRK": r["strike"]}
    base = [("Term", f"=({r['expiry']}-{r['asof']})/365", None), ("Step", f"=E5/{r['steps']}", None),
            ("Vol step", f"={r['vol']}*SQRT(E6)", "VOLX"), ("Up", "=EXP(E7)", None), ("Down", "=1/E8", None),
            ("Up probability", probability, "PUP"), ("Step discount", discount, "DFS"),
            ("Sign", f'=IF({r["type"]}="call",1,-1)', "PHI"),
            ("Early exercise", f'=IF({r["exercise"]}="american",1,0)', "AMER")]
    for off, (label, formula, name) in enumerate(base):
        ws.cell(5 + off, 4, label); ws.cell(5 + off, 5, formula)
        if name: names[name] = f"Inputs!$E${5 + off}"
    for name, ref in names.items():
        wb.defined_names[name] = DefinedName(name, attr_text=ref if "!" in ref else f"Inputs!{ref}")
    ws.cell(30, 1, "Premium"); ws.cell(30, 2, "=Tree!B2")
    tree = wb.create_sheet("Tree")
    node = lambda i, j: "UND" if i == 2 * j else f"UND*EXP({i - 2 * j}*VOLX)"
    for i in range(steps, -1, -1):
        tree.cell(i + 2, 1, i)
        for j in range(i + 1):
            c = get_column_letter(j + 2)
            if i == steps:
                formula = f"=MAX(PHI*({node(i, j)}-STRK),0)"
            else:
                nxt = f"DFS*(PUP*{c}{i + 3}+(1-PUP)*{get_column_letter(j + 3)}{i + 3})"
                formula = f"=MAX({nxt},AMER*PHI*({node(i, j)}-STRK))"
            tree[f"{c}{i + 2}"] = formula


def c10_futures_tree_call_40(wb):
    items = [("asof", "Valuation date", dt("2026-01-02")), ("expiry", "Expiry date", dt("2026-07-03")),
             ("und", "Futures price", 100), ("strike", "Strike", 95), ("vol", "Volatility", 0.25),
             ("rate", "Risk free rate", 0.07), ("type", "Option type", "call"), ("exercise", "Exercise style", "european"),
             ("steps", "Steps", 40), ("premium", "Premium style", "upfront"),
             ("smoothing", "Terminal smoothing", "none"), ("dc", "Day count", "Actual365Fixed"),
             ("ccy", "Currency", "ZAR"), ("unit", "Unit", "currency"),
             ("quotation_basis", "Quotation basis", "per_unit"), ("sign_convention", "Sign convention", "long")]
    lattice(wb, steps=40, items=items, probability="=(1-E9)/(E8-E9)",
            discount='=IF($B$14="futures_style",1,EXP(-$B$10*E6))')


BUILDERS = {
    "c01_bsm_european_put.xlsx": c01_bsm_put,
    "c02_bsm_two_year_call.xlsx": c02_bsm_call_two_year,
    "c03_bsm_put_no_dividend.xlsx": c03_bsm_put_no_dividend,
    "c04_bsm_short_dated_high_vol_call.xlsx": c04_bsm_call_short_high_vol,
    "c05_black76_forward_call.xlsx": c05_black76_call,
    "c06_black76_forward_put.xlsx": c06_black76_put,
    "c07_fx_usdzar_call.xlsx": c07_fx_call_usdzar,
    "c08_fx_eurusd_put.xlsx": c08_fx_put_eurusd,
    "c09_digital_cash_call.xlsx": c09_digital_call,
    "c10_futures_tree_european_call_40.xlsx": c10_futures_tree_call_40,
}

# Independently computed values (Python, see verify_clean_set.py); all should price.
EXPECTED = {
    "c01_bsm_european_put.xlsx": {"adapter": "black_scholes_merton", "priced": True, "value": 10.784306},
    "c02_bsm_two_year_call.xlsx": {"adapter": "black_scholes_merton", "priced": True, "value": 35.530525},
    "c03_bsm_put_no_dividend.xlsx": {"adapter": "black_scholes_merton", "priced": True, "value": 3.435409},
    "c04_bsm_short_dated_high_vol_call.xlsx": {"adapter": "black_scholes_merton", "priced": True, "value": 97.680938},
    "c05_black76_forward_call.xlsx": {"adapter": "black_forward", "priced": True, "value": 8.790726},
    "c06_black76_forward_put.xlsx": {"adapter": "black_forward", "priced": True, "value": 9.013808},
    "c07_fx_usdzar_call.xlsx": {"adapter": "garman_kohlhagen", "priced": True, "value": 1.101804},
    "c08_fx_eurusd_put.xlsx": {"adapter": "garman_kohlhagen", "priced": True, "value": 0.031723},
    "c09_digital_cash_call.xlsx": {"adapter": "black_scholes_cash_digital", "priced": True, "value": 5.895771},
    "c10_futures_tree_european_call_40.xlsx": {"adapter": "crr_american_futures", "priced": True, "value": 9.296982},
}


def build(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, fn in BUILDERS.items():
        wb = Workbook(); fn(wb); p = out / name; wb.save(p); paths.append(p)
    (out / "expected.json").write_text(json.dumps(EXPECTED, indent=2))
    return paths


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=HERE.parent / "outputs" / "workbook-tests-clean")
    args = ap.parse_args()
    for p in build(args.out): print(p)


if __name__ == "__main__":
    main()
