"""Build the free-form set: one option and one swap, each submitted in many forms.

    python samples\\build_stress_workbooks_5.py [--out DIR] [--verify]
    python samples\\run_workbook_set.py outputs\\workbook-tests-20260925\\free-form-5

The question this set answers: must an Excel submission follow a normalised
layout and vocabulary, or may its form vary? Each family prices ONE trade -
a Black-Scholes-Merton call and a ZAR fixed/floating swap - written out in
many forms, so form is the only thing that changes and expected.json holds
every workbook in a family to the same number (b23 excepted: dropping the
dividend term is a different trade, with its own value).

Four tiers, each changing one thing against its family's control:
  control     the framework's own layout and vocabulary, as sets 1-4 use it
  layout      where things sit; every fact still stated in framework terms
  vocabulary  the control's layout; one fact written the way a desk writes it
  implicit    the control's layout; one fact left to the formulas, or unstated

expected.json encodes the hypothesis that form may vary: every workbook is
expected to price to its family's value. A refusal marks a form the framework
needs normalised (or a gap to close); a priced value that misses the expected
one is the unsafe outcome and matters more than any refusal.

--verify opens every workbook in Excel (macros disabled), recalculates it and
checks that the workbook's own answer is the expected value, so a failure in
a run is the framework's reading of the form, never a broken workbook.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from build_stress_workbooks import NSD, dt  # noqa: E402
from build_stress_workbooks_2 import bsm_price  # noqa: E402
from build_stress_workbooks_4 import adjusted, holidays, leg, quarterly, reconciled_value  # noqa: E402

DEFAULT_OUT = HERE.parent / "outputs" / "workbook-tests-20260925" / "free-form-5"


def put_pairs(ws, row, col, items, *, value_first=False):
    """Label/value pairs down a column pair; returns {key: absolute ref}."""
    refs = {}
    for i, (key, label, value) in enumerate(items):
        r = row + i
        label_col, value_col = (col + 1, col) if value_first else (col, col + 1)
        ws.cell(r, label_col, label)
        cell = ws.cell(r, value_col, value)
        if isinstance(value, datetime): cell.number_format = "yyyy-mm-dd"
        refs[key] = f"${get_column_letter(value_col)}${r}"
    return refs


def down(ws, row, col, *, value_first=False):
    """A `place(key, label, formula) -> ref` writing label/formula pairs down from (row, col)."""
    state = {"row": row}
    def place(key, label, formula):
        r = state["row"]; state["row"] += 1
        label_col, value_col = (col + 1, col) if value_first else (col, col + 1)
        ws.cell(r, label_col, label); ws.cell(r, value_col, formula)
        return f"${get_column_letter(value_col)}${r}"
    return place


def bare(ref):
    return ref.split("!")[-1].replace("$", "")


# ---------------------------------------------------------------------------
# Black-Scholes-Merton: one call, many forms.
# ---------------------------------------------------------------------------

OPTION = {"asof": "2026-01-02", "expiry": "2026-09-18", "spot": 48.30, "strike": 50.0, "vol": 0.27, "rate": 0.071,
          "div": 0.025, "type": "call", "ccy": "ZAR", "dc": "Actual365Fixed",
          "quotation_basis": "per_unit", "unit": "currency", "sign_convention": "long"}
OPTION_LABELS = [("asof", "Valuation date"), ("expiry", "Expiry date"), ("spot", "Spot price"), ("strike", "Strike price"),
                 ("vol", "Volatility"), ("rate", "Risk free rate"), ("div", "Dividend yield"), ("type", "Option type"),
                 ("ccy", "Currency"), ("dc", "Day count"), ("quotation_basis", "Quoted"), ("unit", "Unit"),
                 ("sign_convention", "Position")]


def option_items(*, labels=None, values=None, drop=()):
    labels, values = labels or {}, values or {}
    stored = lambda k: dt(OPTION[k]) if k in ("asof", "expiry") else OPTION[k]
    return [(k, labels.get(k, label), values.get(k, stored(k))) for k, label in OPTION_LABELS if k not in drop]


def bsm_chain(place, r, *, div=True, branch=None):
    """Term, d1, d2 and the value through `place`; r maps each input to a ref or
    an expression. div=False drops the yield; branch=(ref, token) chooses the
    call where ref equals token and the put otherwise. Returns the value ref."""
    S, K, v, rf = r["spot"], r["strike"], r["vol"], r["rate"]
    t = place("t", "Term", f"=({r['expiry']}-{r['asof']})/365")
    carry = f"({rf}-{r['div']}+{v}^2/2)" if div else f"({rf}+{v}^2/2)"
    d1 = place("d1", "d1", f"=(LN({S}/{K})+{carry}*{t})/({v}*SQRT({t}))")
    d2 = place("d2", "d2", f"={d1}-{v}*SQRT({t})")
    held = f"{S}*EXP(-{r['div']}*{t})" if div else S
    call = f"{held}*{NSD}({d1},TRUE)-{K}*EXP(-{rf}*{t})*{NSD}({d2},TRUE)"
    put = f"{K}*EXP(-{rf}*{t})*{NSD}(-{d2},TRUE)-{held}*{NSD}(-{d1},TRUE)"
    return place("value", "Value", f'=IF({branch[0]}="{branch[1]}",{call},{put})' if branch else "=" + call)


def option_variant(*, labels=None, values=None, drop=(), percent=(), literals=None, div=True, branch=None):
    """The control's layout - inputs down A:B from row 3, workings down D:E from
    row 4 - with one thing changed."""
    def build(wb):
        ws = wb.active; ws.title = "Pricer"
        r = put_pairs(ws, 3, 1, option_items(labels=labels, values=values, drop=drop))
        for key in percent: r[key] = f"({r[key]}/100)"
        r |= literals or {}
        value = bsm_chain(down(ws, 4, 4), r, div=div, branch=(r["type"], branch) if branch else None)
        return ws.title, bare(value)
    return build


b00_control = option_variant()


def b01_ticket_row(wb):
    ws = wb.active; ws.title = "Ticket"
    ws["A1"] = "Equity option - deal ticket"
    r = {}
    for c, (key, label, value) in enumerate([("id", "Trade ID", "EQO-0417"), *option_items()], 1):
        ws.cell(3, c, label)
        cell = ws.cell(4, c, value)
        if isinstance(value, datetime): cell.number_format = "yyyy-mm-dd"
        r[key] = f"${get_column_letter(c)}$4"
    state = {"col": len(r) + 1}
    def across(key, label, formula):
        c = state["col"]; state["col"] += 1
        ws.cell(3, c, label); ws.cell(4, c, formula)
        return f"${get_column_letter(c)}$4"
    return ws.title, bare(bsm_chain(across, r))


def b02_cover_and_three_sheets(wb):
    cover = wb.active; cover.title = "Cover"
    cover["A1"] = "Equity option pricing tool"
    for i, (label, value) in enumerate([("Owner", "Equity derivatives desk"), ("Version", "3.2"),
                                        ("Status", "In production"), ("Last reviewed", "2025-11-14")], 3):
        cover.cell(i, 1, label); cover.cell(i, 2, value)
    cover["A9"] = "Change log"
    for c, h in enumerate(["Date", "Author", "Change"], 1): cover.cell(10, c, h)
    for i, row in enumerate([("2024-02-01", "Desk quant", "First version"),
                             ("2025-03-12", "Desk quant", "Continuous dividend yield added"),
                             ("2025-11-14", "Model validation", "Annual review, no change")], 11):
        for c, v in enumerate(row, 1): cover.cell(i, c, v)
    inputs = wb.create_sheet("Inputs")
    inputs["A1"] = "Trade and market inputs"
    r = put_pairs(inputs, 3, 1, option_items())
    calc = wb.create_sheet("Calc")
    value = bsm_chain(down(calc, 2, 1), {k: f"Inputs!{v}" for k, v in r.items()})
    results = wb.create_sheet("Results")
    results["A2"], results["B2"] = "Option value", f"=Calc!{value}"
    return "Results", "B2"


def b03_values_left_of_labels(wb):
    ws = wb.active; ws.title = "Option"
    for span, text in [("B2:C2", "VALUATION"), ("B9:C9", "CONTRACT"), ("F9:G9", "MARKET DATA"), ("B18:C18", "QUOTATION")]:
        ws.merge_cells(span); first = span.split(":")[0]
        ws[first] = text; ws[first].font = Font(bold=True)
    items = {k: (label, value) for k, label, value in option_items()}
    pick = lambda keys: [(k, *items[k]) for k in keys]
    r = put_pairs(ws, 10, 2, pick(("asof", "expiry", "type", "strike", "ccy", "dc")), value_first=True)
    r |= put_pairs(ws, 10, 6, pick(("spot", "vol", "rate", "div")), value_first=True)
    put_pairs(ws, 19, 2, pick(("quotation_basis", "unit", "sign_convention")), value_first=True)
    return ws.title, bare(bsm_chain(down(ws, 3, 2, value_first=True), r))


NAMES = {"asof": "valDate", "expiry": "expDate", "spot": "spotPx", "strike": "strikePx", "vol": "volPa", "rate": "rfRate",
         "div": "divYld", "type": "cpType", "ccy": "ccyCode", "dc": "dcBasis", "quotation_basis": "quoteBasis",
         "unit": "quoteUnit", "sign_convention": "position"}


def b04_one_formula_named_ranges(wb):
    ws = wb.active; ws.title = "Model"
    r = put_pairs(ws, 3, 1, option_items())
    for key, ref in r.items(): wb.defined_names[NAMES[key]] = DefinedName(NAMES[key], attr_text=f"Model!{ref}")
    n = NAMES
    t = f"(({n['expiry']}-{n['asof']})/365)"
    d1 = f"((LN({n['spot']}/{n['strike']})+({n['rate']}-{n['div']}+{n['vol']}^2/2)*{t})/({n['vol']}*SQRT({t})))"
    d2 = f"({d1}-{n['vol']}*SQRT({t}))"
    ws["A18"] = "Value"
    ws["B18"] = (f"={n['spot']}*EXP(-{n['div']}*{t})*{NSD}({d1},TRUE)"
                 f"-{n['strike']}*EXP(-{n['rate']}*{t})*{NSD}({d2},TRUE)")
    return ws.title, "B18"


def b05_display_formatting(wb):
    sheet, value = b00_control(wb)
    ws = wb[sheet]
    ws["A1"] = "Equity option valuation"; ws["A1"].font = Font(bold=True, size=14)
    fill, thin = PatternFill("solid", fgColor="DDEBF7"), Side(style="thin", color="999999")
    for row in range(3, 16):
        ws.cell(row, 1).font = Font(bold=True)
        ws.cell(row, 2).fill = fill; ws.cell(row, 2).border = Border(thin, thin, thin, thin)
    for row, number_format in {3: "dd mmm yyyy", 4: "dd mmm yyyy", 5: '"R "#,##0.00', 6: '"R "#,##0.00',
                               7: "0.0%", 8: "0.00%", 9: "0.00%"}.items():
        ws.cell(row, 2).number_format = number_format
    ws["B7"].comment = Comment("Annualised implied volatility", "Desk")
    ws["B8"].comment = Comment("Continuously compounded", "Desk")
    ws[value].number_format = '"R "#,##0.0000'; ws[value].font = Font(bold=True)
    for col, width in {"A": 18, "B": 16, "D": 10, "E": 14}.items(): ws.column_dimensions[col].width = width
    ws.freeze_panes = "A3"
    return sheet, value


b10_desk_shorthand_labels = option_variant(labels={
    "asof": "Val dt", "expiry": "Exp dt", "spot": "Und px", "strike": "K", "vol": "Vol", "rate": "r (cc)", "div": "q",
    "type": "C/P", "ccy": "Ccy", "dc": "DCB", "quotation_basis": "Prem basis", "unit": "Units", "sign_convention": "L/S"})
b11_day_count_written_act365 = option_variant(values={"dc": "ACT/365F"})
b12_call_put_flag = option_variant(values={"type": "C"}, branch="C")
b13_percent_points = option_variant(
    labels={"vol": "Volatility (%)", "rate": "Risk free rate (% cc)", "div": "Dividend yield (%)"},
    values={"vol": 27, "rate": 7.1, "div": 2.5}, percent=("vol", "rate", "div"))
b20_day_count_only_in_formula = option_variant(drop=("dc",))
b21_no_currency_or_quote_cells = option_variant(drop=("ccy", "quotation_basis", "unit", "sign_convention"))
b22_constants_inside_formula = option_variant(drop=("strike", "div"), literals={"strike": "50", "div": "0.025"})
b23_no_dividend_term = option_variant(drop=("div",), div=False)


def option_value(**overrides):
    """The framework's value, held to an independent closed form at build time."""
    from pricing_engine import price
    p = {"valuation_date": OPTION["asof"], "currency": OPTION["ccy"], "day_count": "Actual365Fixed",
         "expiry_date": OPTION["expiry"], "spot": OPTION["spot"], "strike": OPTION["strike"], "volatility": OPTION["vol"],
         "risk_free_rate": OPTION["rate"], "dividend_yield": OPTION["div"], "option_type": OPTION["type"]} | overrides
    framework = price({"adapter": "black_scholes_merton", "inputs": p})["value"]
    years = (date.fromisoformat(p["expiry_date"]) - date.fromisoformat(p["valuation_date"])).days / 365
    check = bsm_price(p["spot"], p["strike"], p["volatility"], p["risk_free_rate"], p["dividend_yield"], years, p["option_type"])
    if not math.isclose(framework, check, rel_tol=1e-10): raise SystemExit(f"option: framework {framework} vs closed form {check}")
    return framework


# ---------------------------------------------------------------------------
# Fixed/floating swap: one trade, many forms.
# ---------------------------------------------------------------------------

def zar_swap():
    """The last period ends on Good Friday 2028; Modified Following on the South
    African calendar pays on Tuesday 18 April (Family Day is the Monday), so a
    calendar or roll misread gives a different number, not just a refusal."""
    asof, effective = "2026-04-10", "2026-04-14"
    dates = quarterly(effective, 8)
    return {"label": "ZAR 2y payer swap: 7.40% fixed against JIBAR 3M, quarterly Act/365 both legs, South African "
                     "calendar, modified following",
            "asof": asof, "settle": effective, "ccy": "ZAR", "nodes": sorted(set(dates) | {"2028-07-14"}),
            "curves": {"Discount": 0.0705, "JIBAR 3M projection": 0.0732},
            "holidays": holidays("SouthAfrica", asof, "2028-12-31"),
            "legs": [leg("fixed", "pay", 100_000_000, dates, "Actual365Fixed", cal="SouthAfrica", conv="ModifiedFollowing",
                         rate=0.0740, name="Fixed"),
                     leg("floating", "receive", 100_000_000, dates, "Actual365Fixed", cal="SouthAfrica",
                         conv="ModifiedFollowing", index="JIBAR_3M", tenor="3M", curve="JIBAR 3M projection",
                         name="Floating")]}


SWAP_TERMS = [("asof", "Valuation date"), ("settle", "Settlement date"), ("incl", "Include settlement-date flows"),
              ("ccy", "Currency"), ("unit", "Unit"), ("basis", "Quotation basis"), ("sign", "Sign convention")]
LEG_TERMS = [("type", "Type"), ("dir", "Pay/receive"), ("notional", "Notional"), ("dc", "Day count"), ("cal", "Calendar"),
             ("conv", "Payment convention"), ("rate", "Fixed rate"), ("index", "Index"), ("kind", "Index type"),
             ("tenor", "Tenor"), ("lag", "Fixing days"), ("spread", "Spread"), ("gear", "Gearing"),
             ("iconv", "Index convention"), ("eom", "End of month"), ("fixings", "Fixings")]


def sheet_ref(ref, here):
    """(sheet, address) as a formula reference from sheet `here`."""
    sheet, address = ref
    if sheet == here: return address
    return (sheet if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", sheet) else "'" + sheet.replace("'", "''") + "'") + "!" + address


def mod_following(end, holidays_range):
    following = f"WORKDAY({end}-1,1,{holidays_range})"
    preceding = f"WORKDAY({end}+1,-1,{holidays_range})"
    return f"=IF(MONTH({following})<>MONTH({end}),{preceding},{following})"


def curve_block(ws, top, left, asof, nodes, curves, *, metadata=True, day_count="Actual365Fixed"):
    """Node dates down one column and a discount-factor column per curve, the
    conventions stated above them (curve_sheet's layout, anchored anywhere)."""
    title = ws.title
    ws.cell(top, left, "Market curves")
    if metadata:
        for i, label in enumerate(["Curve type", "Curve day count", "Interpolation"], 2): ws.cell(top + i, left, label)
    ws.cell(top + 6, left, "Node date")
    nodes = [asof, *nodes]
    first, last = top + 7, top + 6 + len(nodes)
    refs = {"date": {}, "df": {}, "range": {"dates": (title, f"${get_column_letter(left)}${first}:${get_column_letter(left)}${last}")}}
    for i, node in enumerate(nodes):
        ws.cell(first + i, left, dt(node)).number_format = "yyyy-mm-dd"
        refs["date"][node] = (title, f"${get_column_letter(left)}${first + i}")
    for c, (name, rate) in enumerate(curves.items(), 1):
        col = left + c; letter = get_column_letter(col)
        ws.cell(top + 1, col, name)
        if metadata:
            for i, value in enumerate(["dated_discount_factors", day_count, "log_linear_discount"], 2): ws.cell(top + i, col, value)
        ws.cell(top + 6, col, f"{name} factor")
        for i, node in enumerate(nodes):
            t = (date.fromisoformat(node) - date.fromisoformat(asof)).days / 365
            ws.cell(first + i, col, 1 if t == 0 else math.exp(-rate * t))
            refs["df"][(name, node)] = (title, f"${letter}${first + i}")
        refs["range"][name] = (title, f"${letter}${first}:${letter}${last}")
    return refs


def cashflow_table(ws, top, left, trade, j, ctx, *, transposed=False, stored=False, lookup=False):
    """One leg's cash flows anchored at (top, left), periods down rows (or across
    columns when transposed). Returns the leg-PV ref."""
    here = ws.title
    f = lambda ref: sheet_ref(ref, here)
    leg_ = trade["legs"][j]
    dates = leg_["schedule"]
    nodes = [trade["asof"], *sorted(set(trade["nodes"]) - {trade["asof"]})]
    fields = ["Start", "End", "Pay date", "Tau", "Notional", "Rate", "Cash flow"]
    fields += ["DF at pay"] if lookup else ["Node before", "Node after", "DF before", "DF after", "DF at pay"]
    fields += ["Included", "PV"]
    pos = {name: k for k, name in enumerate(fields)}
    def at(i, name):
        k = pos[name]
        row, col = (top + k, left + 1 + i) if transposed else (top + 1 + i, left + k)
        return f"{get_column_letter(col)}{row}"
    for name, k in pos.items():
        if transposed: ws.cell(top + k, left, name)
        else: ws.cell(top, left + k, name)
    terms = ctx["leg"]
    notional = f(terms[("notional", j)]) + ("*1000000" if ctx["notional_millions"] else "")
    if ctx["direction"]:
        payer = f'LEFT({f(ctx["direction"])},5)="Payer"'
        sign = f"IF({payer},-1,1)" if leg_["type"] == "fixed" else f"IF({payer},1,-1)"
    else:
        sign = f'IF({f(terms[("dir", j)])}="pay",-1,1)'
    dates_range, disc_range = f(ctx["curve"]["range"]["dates"]), f(ctx["curve"]["range"]["Discount"])
    for i, (s, e) in enumerate(zip(dates, dates[1:])):
        A = lambda name: at(i, name)
        if stored:
            ws[A("Start")], ws[A("End")] = dt(s), dt(e)
        else:
            ws[A("Start")] = "=" + f(ctx["schedule"][j][i]); ws[A("End")] = "=" + f(ctx["schedule"][j][i + 1])
        ws[A("Pay date")] = mod_following(A("End"), f(ctx["holidays"]))
        for name in ("Start", "End", "Pay date"): ws[A(name)].number_format = "yyyy-mm-dd"
        ws[A("Tau")] = f"=({A('End')}-{A('Start')})/365"
        ws[A("Notional")] = "=" + notional
        if leg_["type"] == "fixed":
            ws[A("Rate")] = "=" + f(terms[("rate", j)]) + ("/100" if ctx["rate_percent"] else "")
        else:
            proj = leg_["curve"]
            if lookup:
                p = lambda d: f"INDEX({f(ctx['curve']['range'][proj])},MATCH({d},{dates_range},0))"
                forward = f"({p(A('Start'))}/{p(A('End'))}-1)/{A('Tau')}"
            else:
                forward = f"({f(ctx['curve']['df'][(proj, s)])}/{f(ctx['curve']['df'][(proj, e)])}-1)/{A('Tau')}"
            if ("spread", j) in terms:
                spread = f(terms[("spread", j)]) + ("/10000" if ctx["spread_bp"] else "")
                forward = f"({forward})*{f(terms[('gear', j)])}+{spread}"
            ws[A("Rate")] = f"=IF({A('Included')}=0,0,{forward})"
        ws[A("Cash flow")] = f"={A('Notional')}*{A('Rate')}*{A('Tau')}"
        if lookup:
            k = f"MATCH({A('Pay date')},{dates_range},1)"
            D = lambda step: f"INDEX({dates_range},{k}{step})"
            P = lambda step: f"INDEX({disc_range},{k}{step})"
            ws[A("DF at pay")] = (f"=IF({D('')}={A('Pay date')},{P('')},EXP(LN({P('')})+(LN({P('+1')})-LN({P('')}))"
                                  f"*({A('Pay date')}-{D('')})/({D('+1')}-{D('')})))")
        else:
            pay = adjusted(e, leg_["conv"], leg_["cal"])
            before, after = max(d for d in nodes if d <= pay), min(d for d in nodes if d >= pay)
            ws[A("Node before")] = "=" + f(ctx["curve"]["date"][before]); ws[A("Node after")] = "=" + f(ctx["curve"]["date"][after])
            for name in ("Node before", "Node after"): ws[A(name)].number_format = "yyyy-mm-dd"
            ws[A("DF before")] = "=" + f(ctx["curve"]["df"][("Discount", before)])
            ws[A("DF after")] = "=" + f(ctx["curve"]["df"][("Discount", after)])
            ws[A("DF at pay")] = (f"=IF({A('Node after')}={A('Node before')},{A('DF before')},EXP(LN({A('DF before')})"
                                  f"+(LN({A('DF after')})-LN({A('DF before')}))*({A('Pay date')}-{A('Node before')})"
                                  f"/({A('Node after')}-{A('Node before')})))")
        if ctx["settle"]:
            settle, incl = f(ctx["settle"]), f(ctx["incl"])
            ws[A("Included")] = f"=IF(OR({A('Pay date')}>{settle},AND({A('Pay date')}={settle},{incl})),1,0)"
        else:
            ws[A("Included")] = f"=IF({A('Pay date')}>{f(ctx['asof'])},1,0)"
        ws[A("PV")] = f"={sign}*{A('Cash flow')}*{A('DF at pay')}*{A('Included')}"
    n = len(dates) - 1
    total = f"=SUM({at(0, 'PV')}:{at(n - 1, 'PV')})"
    if transposed:
        row = top + len(fields) + 1
        ws.cell(row, left, "Leg PV"); ws.cell(row, left + 1, total)
        return here, f"{get_column_letter(left + 1)}{row}"
    row, col = top + n + 2, left + pos["PV"]
    ws.cell(row, col - 1, "Leg PV"); ws.cell(row, col, total)
    return here, f"{get_column_letter(col)}{row}"


def write_swap(wb, trade, *, leg_values=None, drop_leg=(), drop_terms=(), direction=None, curve_day_count="Actual365Fixed",
               notional_millions=False, rate_percent=False, spread_bp=False, legs_as_rows=False, schedule="column",
               transposed=False, lookup=False, curve_metadata=True, single_sheet=False, holiday_sheet="Holidays"):
    """The control layout (Trade, Schedule, Curves, Holidays and one cash-flow
    sheet per leg, as set 4 lays a swap out) with whatever one change the
    variant asks for. Returns the NPV cell."""
    top = wb.active; top.title = "Swap" if single_sheet else "Trade"
    T = top.title
    if single_sheet: top["A1"] = "ZAR swap valuation"
    stated = {"asof": dt(trade["asof"]), "settle": dt(trade["settle"]), "incl": False, "ccy": trade["ccy"],
              "unit": "currency", "basis": "npv", "sign": "receive_minus_pay"}
    items = [(k, label, stated[k]) for k, label in SWAP_TERMS if k not in drop_terms]
    if direction: items.append(("direction", "Direction", direction))
    terms = {k: (T, ref) for k, ref in put_pairs(top, 3, 1, items).items()}

    legs = trade["legs"]
    labels = dict(LEG_TERMS)
    if notional_millions: labels["notional"] = "Notional (ZAR m)"
    if rate_percent: labels["rate"] = "Fixed rate (%)"
    if spread_bp: labels["spread"] = "Spread (bp)"
    shown = [k for k, _ in LEG_TERMS if k not in drop_leg]
    def stored(leg_, key):
        if key == "fixings": return "{}" if leg_["type"] == "floating" else None
        value = leg_.get(key)
        if value is None: return None
        if key in (leg_values or {}): return leg_values[key]
        if key == "notional" and notional_millions: return leg_["notional"] / 1_000_000
        if key == "rate" and rate_percent: return round(value * 100, 10)
        if key == "spread" and spread_bp: return round(value * 10_000, 10)
        return value
    leg_refs = {}
    top["D2"] = "Leg" if legs_as_rows else "Leg field"
    for j, leg_ in enumerate(legs):
        if legs_as_rows: top.cell(3 + j, 4, leg_["name"])
        else: top.cell(2, 5 + j, leg_["name"])
    for i, key in enumerate(shown):
        if legs_as_rows: top.cell(2, 5 + i, labels[key])
        else: top.cell(3 + i, 4, labels[key])
        for j, leg_ in enumerate(legs):
            value = stored(leg_, key)
            if value is None: continue
            row, col = (3 + j, 5 + i) if legs_as_rows else (3 + i, 5 + j)
            top.cell(row, col, value)
            leg_refs[(key, j)] = (T, f"${get_column_letter(col)}${row}")

    sched = {}
    if schedule != "stored":
        ws = top if single_sheet else wb.create_sheet("Schedule")
        if not single_sheet: ws["A1"] = "Accrual dates per leg (unadjusted)"
        for j, leg_ in enumerate(legs):
            sched[j] = []
            if schedule == "row":
                ws.cell(3 + 2 * j, 1, f"{leg_['name']} accrual dates")
                cells = [(3 + 2 * j, 2 + i) for i in range(len(leg_["schedule"]))]
            else:
                col = (14 + j) if single_sheet else (1 + 3 * j)
                ws.cell(2, col, f"{leg_['name']} accrual dates")
                cells = [(3 + i, col) for i in range(len(leg_["schedule"]))]
            for d, (row, col) in zip(leg_["schedule"], cells):
                ws.cell(row, col, dt(d)).number_format = "yyyy-mm-dd"
                sched[j].append((ws.title, f"{get_column_letter(col)}{row}"))

    nodes = sorted(set(trade["nodes"]) - {trade["asof"]})
    curves_ws = top if single_sheet else wb.create_sheet("Curves")
    curve = curve_block(curves_ws, 1, 8 if single_sheet else 1, trade["asof"], nodes, trade["curves"],
                        metadata=curve_metadata, day_count=curve_day_count)

    hol = top if single_sheet else wb.create_sheet(holiday_sheet)
    hol_col = 12 if single_sheet else 1
    hol.cell(1 if not single_sheet else 2, hol_col, "Public holidays (weekdays) used to roll payment dates" if not single_sheet else "Holidays")
    if not single_sheet: hol.cell(2, hol_col, "Date")
    for i, d in enumerate(trade["holidays"], 3): hol.cell(i, hol_col, dt(d)).number_format = "yyyy-mm-dd"
    letter = get_column_letter(hol_col)
    # On one sheet the list stops at its last date: the cash-flow tables lie below it.
    holidays_ref = (hol.title, f"${letter}$3:${letter}${2 + len(trade['holidays']) if single_sheet else 400}")

    ctx = {"leg": leg_refs, "schedule": sched, "curve": curve, "holidays": holidays_ref, "asof": terms["asof"],
           "settle": terms.get("settle"), "incl": terms.get("incl"), "direction": terms.get("direction"),
           "notional_millions": notional_millions, "rate_percent": rate_percent, "spread_bp": spread_bp}
    totals = []
    for j, leg_ in enumerate(legs):
        if single_sheet: ws, anchor = top, (40, 1 + 15 * j)
        else: ws, anchor = wb.create_sheet(f"Cashflows {leg_['name']}"), (2, 1)
        if single_sheet: ws.cell(anchor[0] - 1, anchor[1], f"{leg_['name']} leg cash flows")
        totals.append(cashflow_table(ws, *anchor, trade, j, ctx, transposed=transposed, stored=schedule == "stored", lookup=lookup))
    npv_row = 3 + len(items) + 2
    top.cell(npv_row, 1, "Net present value")
    top.cell(npv_row, 2, "=" + "+".join(sheet_ref(t, T) for t in totals))
    return T, f"B{npv_row}"


def swap_variant(**form):
    def build(wb):
        return write_swap(wb, zar_swap(), **form)
    return build


s00_control = swap_variant()
s01_single_sheet_side_by_side = swap_variant(single_sheet=True)
s02_transposed_timeline = swap_variant(schedule="row", transposed=True)
s03_leg_terms_as_rows = swap_variant(legs_as_rows=True)
s04_lookup_interpolation = swap_variant(lookup=True)
s05_start_end_columns_only = swap_variant(schedule="stored")
s10_day_count_written_act365 = swap_variant(leg_values={"dc": "ACT/365F"}, curve_day_count="ACT/365F")
s11_calendar_and_roll_with_spaces = swap_variant(leg_values={"cal": "South Africa", "conv": "Modified Following"})
s12_direction_stated_once = swap_variant(drop_leg=("dir",), direction="Payer: pay fixed, receive 3M JIBAR")
s13_rate_in_percent_spread_in_bp = swap_variant(rate_percent=True, spread_bp=True)
s14_notional_in_millions = swap_variant(notional_millions=True)
s15_index_terms_in_desk_words = swap_variant(leg_values={"index": "3M JIBAR", "tenor": "3 months", "lag": "T+0"})
s20_curve_without_conventions = swap_variant(curve_metadata=False)
s21_leg_conventions_only_in_formulas = swap_variant(drop_leg=("dc", "cal", "conv"), holiday_sheet="ZA public holidays")
s22_floating_defaults_unstated = swap_variant(drop_leg=("kind", "lag", "spread", "gear", "iconv", "eom", "fixings"))
s23_no_settlement_or_quote_cells = swap_variant(drop_terms=("settle", "incl", "unit", "basis", "sign"))


# ---------------------------------------------------------------------------
# The set and what a correct run looks like.
# ---------------------------------------------------------------------------

BSM, IRS = "black_scholes_merton", "fixed_float_irs"
# file stem: (builder, tier, what changes against the control)
SET = {
    "b00_control": (b00_control, "control", "Framework layout and vocabulary: inputs down A:B, workings beside them, Actual365Fixed, call, the quote block"),
    "b01_ticket_row": (b01_ticket_row, "layout", "Every input and working on one row under a header row, like a deal ticket"),
    "b02_cover_and_three_sheets": (b02_cover_and_three_sheets, "layout", "A cover sheet with a change log, then Inputs, Calc and Results sheets; the answer is a link on Results"),
    "b03_values_left_of_labels": (b03_values_left_of_labels, "layout", "Values left of their labels, inputs split into Contract and Market data blocks under merged headers, the calculation above the inputs"),
    "b04_one_formula_named_ranges": (b04_one_formula_named_ranges, "layout", "The whole price in one formula on named ranges; no d1, d2 or term cells"),
    "b05_display_formatting": (b05_display_formatting, "layout", "The control with percent, date and currency formats, fills, borders and cell notes; stored values unchanged"),
    "b10_desk_shorthand_labels": (b10_desk_shorthand_labels, "vocabulary", "Labels in desk shorthand (Und px, K, Vol, r (cc), q, C/P, DCB); values unchanged"),
    "b11_day_count_written_act365": (b11_day_count_written_act365, "vocabulary", "Day count written ACT/365F instead of Actual365Fixed"),
    "b12_call_put_flag": (b12_call_put_flag, "vocabulary", "Option type written C, and the value formula branches on it"),
    "b13_percent_points": (b13_percent_points, "vocabulary", "Volatility, rate and yield stored as 27, 7.1 and 2.5, labelled (%), divided by 100 in the formulas"),
    "b20_day_count_only_in_formula": (b20_day_count_only_in_formula, "implicit", "No day-count cell; Actual/365 is only the /365 in the term formula"),
    "b21_no_currency_or_quote_cells": (b21_no_currency_or_quote_cells, "implicit", "No currency, quotation basis, unit or position cells"),
    "b22_constants_inside_formula": (b22_constants_inside_formula, "implicit", "Strike 50 and dividend yield 2.5% typed into the formulas; no cells for them"),
    "b23_no_dividend_term": (b23_no_dividend_term, "implicit", "Textbook formula with no dividend term and no dividend cell: an implied zero yield (a different trade, valued at q = 0)"),
    "s00_control": (s00_control, "control", "Set 4's swap layout: Trade, Schedule, Curves, Holidays and one cash-flow sheet per leg, framework vocabulary"),
    "s01_single_sheet_side_by_side": (s01_single_sheet_side_by_side, "layout", "Everything on one sheet: terms, curve, holidays and schedule across the top, the two legs' cash flows side by side below"),
    "s02_transposed_timeline": (s02_transposed_timeline, "layout", "Periods across columns and fields down rows; the schedule is a row of dates"),
    "s03_leg_terms_as_rows": (s03_leg_terms_as_rows, "layout", "Leg terms as a table with one row per leg and one column per field"),
    "s04_lookup_interpolation": (s04_lookup_interpolation, "layout", "Discount factors and forwards found with INDEX/MATCH lookups into the curve, not fixed references"),
    "s05_start_end_columns_only": (s05_start_end_columns_only, "layout", "No schedule list: each cash-flow table stores its own Start and End dates"),
    "s10_day_count_written_act365": (s10_day_count_written_act365, "vocabulary", "Leg and curve day counts written ACT/365F"),
    "s11_calendar_and_roll_with_spaces": (s11_calendar_and_roll_with_spaces, "vocabulary", "Calendar 'South Africa' and convention 'Modified Following' (each the framework name with a space)"),
    "s12_direction_stated_once": (s12_direction_stated_once, "vocabulary", "Direction stated once for the swap ('Payer: pay fixed, receive 3M JIBAR') instead of pay/receive per leg"),
    "s13_rate_in_percent_spread_in_bp": (s13_rate_in_percent_spread_in_bp, "vocabulary", "Fixed rate stored as 7.40 (%), spread as 0 (bp); the formulas divide by 100 and 10,000"),
    "s14_notional_in_millions": (s14_notional_in_millions, "vocabulary", "Notional stored as 100 labelled ZAR m; the formulas multiply by 1,000,000"),
    "s15_index_terms_in_desk_words": (s15_index_terms_in_desk_words, "vocabulary", "Index '3M JIBAR', tenor '3 months', fixing lag 'T+0'"),
    "s20_curve_without_conventions": (s20_curve_without_conventions, "implicit", "Curve sheet holds dates and discount factors only: no curve type, day count or interpolation cells (log-linear is in the formulas)"),
    "s21_leg_conventions_only_in_formulas": (s21_leg_conventions_only_in_formulas, "implicit", "No leg day-count, calendar or payment-convention cells: /365, the 'ZA public holidays' list and the WORKDAY roll carry them"),
    "s22_floating_defaults_unstated": (s22_floating_defaults_unstated, "implicit", "Floating leg states only index and tenor: no spread, gearing, fixing days, index convention, end-of-month or fixings cells"),
    "s23_no_settlement_or_quote_cells": (s23_no_settlement_or_quote_cells, "implicit", "No settlement date, include-flows flag, unit, quotation basis or sign convention cells"),
}


def expected():
    option = option_value()
    no_dividend = option_value(dividend_yield=0.0)
    trade = zar_swap()
    adapter, swap = reconciled_value(trade)
    assert adapter == IRS, adapter
    out = {}
    for stem, (_, tier, dimension) in SET.items():
        family = stem[0]
        value = swap if family == "s" else no_dividend if stem.startswith("b23") else option
        entry = {"adapter": IRS if family == "s" else BSM, "priced": True, "clean": True, "value": value,
                 "tier": tier, "dimension": dimension,
                 "why": (trade["label"] if family == "s" else
                         "ZAR call S=48.30 K=50 vol 27% r 7.1% q 2.5% (Act/365, 2 Jan to 18 Sep 2026)")}
        if tier == "control": entry["basis"] = "established"
        out[stem + ".xlsx"] = entry
    return out


def build(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    outputs = {}
    for stem, (builder, _, _) in SET.items():
        wb = Workbook()
        outputs[stem + ".xlsx"] = builder(wb)
        wb.save(out / (stem + ".xlsx"))
    (out / "expected.json").write_text(json.dumps({"workbooks": expected()}, indent=1, ensure_ascii=False), encoding="utf-8")
    return outputs


def verify(out: Path, outputs):
    """Recalculate every workbook in Excel and hold its own answer to the expected value."""
    import pythoncom
    import win32com.client
    workbooks = json.loads((out / "expected.json").read_text(encoding="utf-8"))["workbooks"]
    pythoncom.CoInitialize()
    excel = win32com.client.DispatchEx("Excel.Application")
    excel.Visible = False; excel.DisplayAlerts = False; excel.AutomationSecurity = 3; excel.AskToUpdateLinks = False
    bad = 0
    try:
        for name, (sheet, cell) in outputs.items():
            book = excel.Workbooks.Open(str((out / name).resolve()), UpdateLinks=0, ReadOnly=True)
            try:
                excel.CalculateFull()
                actual = book.Worksheets(sheet).Range(cell).Value
            finally:
                book.Close(SaveChanges=False)
            want = workbooks[name]["value"]
            ok = isinstance(actual, float) and abs(actual - want) <= 1e-9 * max(1.0, abs(want))
            bad += not ok
            print(f"{'ok ' if ok else 'BAD'} {name:44s} {sheet}!{cell:5s} excel={actual!s:22s} expected={want:.10f} "
                  f"diff={(actual - want) if isinstance(actual, float) else float('nan'):.2e}")
    finally:
        excel.Quit()
    if bad: raise SystemExit(f"{bad} workbook(s) do not compute their expected value in Excel")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--verify", action="store_true", help="recalculate every workbook in Excel against expected.json")
    args = parser.parse_args()
    outputs = build(args.out)
    for name, (sheet, cell) in outputs.items(): print(f"{args.out / name}  answer at {sheet}!{cell}")
    if args.verify: verify(args.out, outputs)


if __name__ == "__main__":
    main()
