"""The audit workbook: a validation run laid out again in Excel, cell by cell.

A reviewer who wants to check the framework's number should not have to take
a PDF's word for it. This workbook starts from the frozen report snapshot -
the inputs the framework read, each with the cell it came from in the
submitted workbook - and rebuilds the valuation in live Excel formulas. The
rebuilt value sits beside QuantLib's, the independent arithmetic's and the
submitted workbook's own recalculation, with every test and the hashes that
tie the record together. Nothing is read back into the framework, and the
submitted workbook is never touched.

The formulas follow `independent_valuation.py` step for step, and use only
functions the workbench itself can evaluate (`ALLOWED_FUNCTIONS`), so the
audit workbook could be submitted and inspected like any other. Yellow cells
are values copied from the run record; every other number is a formula.

Where nothing can honestly be rebuilt - an approved QuantLib recipe with no
closed form registered, a lattice too large to lay out, a run that was never
priced - the workbook says so and carries the record without a replica.
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName

VERSION = "audit-workbook.v1"
# A lattice is laid out node by node; 250 steps is ~63,000 formulas, which
# Excel calculates in a second. Beyond that the value is carried, not rebuilt.
MAX_LATTICE_STEPS = 250

STORED = PatternFill("solid", fgColor="FFF4CC")
HEAD = PatternFill("solid", fgColor="173D60")
HEAD_FONT = Font(bold=True, color="FFFFFF")
TITLE_FONT = Font(bold=True, size=14, color="173D60")
BOLD = Font(bold=True)
MUTED = Font(italic=True, color="5A6B7B")
STATUS_FILL = {"passed": PatternFill("solid", fgColor="E2EFDA"), "failed": PatternFill("solid", fgColor="F8CBAD"),
               "blocked": PatternFill("solid", fgColor="FFE699"), "unassessed": PatternFill("solid", fgColor="FFE699"),
               "not_calculated": PatternFill("solid", fgColor="FFE699"),
               # Neither an outcome nor a gap: plain, never the amber of a blocked test.
               "not_applicable": PatternFill("solid", fgColor="EDEFF1")}
DATE_FORMAT = "yyyy-mm-dd"
# Excel 2010+ functions must be written with their future-function prefix
# by openpyxl, or Excel reads them as unknown user functions (#NAME?).
NUMBER_FORMAT = "#,##0.000000"


# ---------------------------------------------------------------------------
# Small writing helpers.
# ---------------------------------------------------------------------------

def _sheet_ref(title):
    return f"'{title}'" if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", title) else title


def _abs(ws, row, col):
    return f"{_sheet_ref(ws.title)}!${get_column_letter(col)}${row}"


def _iso(value):
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return datetime.fromisoformat(value)
    return value


def _put(ws, row, col, value, *, stored=False, fmt=None, bold=False):
    cell = ws.cell(row, col, _iso(value) if not isinstance(value, (list, dict)) else json.dumps(value, ensure_ascii=False))
    if isinstance(cell.value, datetime): cell.number_format = DATE_FORMAT
    elif fmt: cell.number_format = fmt
    if stored: cell.fill = STORED
    if bold: cell.font = BOLD
    return cell


def _header(ws, row, headers, col=1):
    for k, text in enumerate(headers):
        cell = ws.cell(row, col + k, text)
        cell.fill, cell.font = HEAD, HEAD_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="top")


def _widths(ws, widths):
    for k, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(k)].width = width


def _name_for(path, prefix="in_"):
    """legs[0].rate -> in_legs0_rate: a defined name Excel accepts."""
    return prefix + re.sub(r"[^A-Za-z0-9_]", "", path.replace("[", "").replace("]", "").replace(".", "_"))


class _Names:
    def __init__(self, wb):
        self.wb, self.taken = wb, {}

    def __call__(self, name, ws, row, col, last_row=None, last_col=None):
        ref = f"{_sheet_ref(ws.title)}!${get_column_letter(col)}${row}"
        if last_row is not None:
            ref += f":${get_column_letter(last_col or col)}${last_row}"
        self.wb.defined_names[name] = DefinedName(name, attr_text=ref)
        self.taken[name] = ref
        return name


# ---------------------------------------------------------------------------
# Conventions as Excel expressions (the same rules as independent_valuation).
# ---------------------------------------------------------------------------

def year_fraction(a, b, convention):
    """Excel for independent_valuation.year_fraction between date expressions a and b."""
    if convention == "Actual365Fixed": return f"({b}-{a})/365"
    if convention == "Actual360": return f"({b}-{a})/360"
    if convention == "Thirty360BondBasis":
        return (f"(360*(YEAR({b})-YEAR({a}))+30*(MONTH({b})-MONTH({a}))"
                f"+IF(MIN(DAY({a}),30)=30,MIN(DAY({b}),30),DAY({b}))-MIN(DAY({a}),30))/360")
    raise ValueError(f"No Excel year fraction for {convention}")


def rolled(end, convention, holidays, null_calendar):
    """A payment date adjusted by the leg's convention over its calendar's holidays."""
    if null_calendar or convention == "Unadjusted": return end
    h = f",{holidays}" if holidays else ""
    following, preceding = f"WORKDAY({end}-1,1{h})", f"WORKDAY({end}+1,-1{h})"
    if convention == "Following": return following
    if convention == "Preceding": return preceding
    if convention == "ModifiedFollowing": return f"IF(MONTH({following})<>MONTH({end}),{preceding},{following})"
    raise ValueError(f"No Excel roll for {convention}")


def fixing_date(start, fixing_days, holidays, null_calendar):
    """QuantLib's calendar.advance(start, -n, Days, Preceding)."""
    if null_calendar: return f"{start}-{int(fixing_days)}"
    h = f",{holidays}" if holidays else ""
    if int(fixing_days) == 0: return f"WORKDAY({start}+1,-1{h})"
    return f"WORKDAY({start},-{int(fixing_days)}{h})"


def calendar_holidays(name, start, end):
    """Weekday holidays of a QuantLib calendar; WORKDAY already skips weekends."""
    import QuantLib as ql
    calendars = {"SouthAfrica": ql.SouthAfrica, "TARGET": ql.TARGET, "UnitedKingdom": ql.UnitedKingdom,
                 "UnitedStatesSettlement": lambda: ql.UnitedStates(ql.UnitedStates.Settlement)}
    calendar, out, day = calendars[name](), [], start
    while day <= end:
        if day.weekday() < 5 and not calendar.isBusinessDay(ql.Date(day.day, day.month, day.year)): out.append(day)
        day += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# What the snapshot says.
# ---------------------------------------------------------------------------

def _tests(snapshot):
    return {t["id"]: t for t in snapshot["run"]["validation"].get("tests") or []}


def figures(snapshot):
    """QuantLib's value, the independent arithmetic's, and the submitted workbook's recalculation."""
    validation = snapshot["run"]["validation"]
    outputs, tests = validation.get("outputs") or {}, _tests(snapshot)
    def number(value): return value if isinstance(value, (int, float)) and math.isfinite(value) else None
    independent = tests.get("independent_repricing") or {}
    workbook = outputs.get("workbook") or {}
    held = number(workbook.get("value"))
    factor = number(workbook.get("quotation_factor"))
    # Beside QuantLib's value only on QuantLib's quotation: a workbook quoted
    # from the other side or in thousands is converted back; one quoted in a
    # way no number converts is shown as a note, never as a difference.
    if held is not None and workbook.get("compared") is False and workbook.get("contradicted"):
        shown = f"{held:,.8f} - on QuantLib's quotation, though another is stated for it; not compared"
    elif held is not None and workbook.get("compared") is False:
        shown = f"{held:,.8f} - quoted differently, not compared"
    elif held is not None and factor not in (None, 0, 1):
        shown = held / factor
    else:
        shown = held
    return {"framework": number((outputs.get("base") or {}).get("value")),
            "independent": number(independent.get("expected")) if independent.get("status") in ("passed", "failed") else None,
            "workbook": shown, "workbook_as_quoted": held, "quotation_factor": factor}


def replica_plan(snapshot):
    """(family to rebuild, or None, and why not)."""
    from pricing_engine import ADAPTERS, family_of
    run = snapshot["run"]
    adapter = run.get("adapter")
    if figures(snapshot)["framework"] is None:
        reason = (_tests(snapshot).get("base_valuation") or {}).get("reason") or "the run was not priced"
        return None, f"Not rebuilt: the framework did not price this run ({reason})."
    entry = ADAPTERS.get(adapter) or {}
    if entry.get("recipe"):
        return None, ("Not rebuilt: this adapter is a reviewer-approved QuantLib recipe with no closed form "
                      "registered to lay out in Excel. Its value is cross-checked inside QuantLib.")
    family = family_of(adapter)
    if family == "binomial_tree" and int(run["inputs"].get("steps") or 0) > MAX_LATTICE_STEPS:
        return None, (f"Not rebuilt: a {run['inputs']['steps']}-step lattice is too large to lay out node by node "
                      f"(the limit is {MAX_LATTICE_STEPS}). The independent lattice arithmetic is the cross-check.")
    if family in ("black_scholes", "interest_rate_swap", "binomial_tree"):
        return family, None
    return None, f"Not rebuilt: no Excel replica is registered for the model family '{family}'."


# ---------------------------------------------------------------------------
# Sheets.
# ---------------------------------------------------------------------------

def _inputs_sheet(wb, names, snapshot):
    """Every input the framework read, with the submitted cell it came from."""
    from workbook_specification import flatten_inputs
    ws = wb.create_sheet("Inputs")
    ws["A1"] = "Inputs the framework read"; ws["A1"].font = TITLE_FONT
    ws["A2"] = ("Each value as it was frozen in the validation record, with the cell it came from in the "
                "submitted workbook. Yellow: copied from the record. Vectors are on their own sheets.")
    ws["A2"].font = MUTED
    _header(ws, 4, ["Parameter", "Value", "Unit / convention", "Source in the submitted workbook", "Name"])
    documented = {row["parameter"]: row for row in snapshot["documentation"].get("inputs") or []}
    row = 5
    for path, value in flatten_inputs(snapshot["run"]["inputs"]).items():
        source = documented.get(path, {})
        ws.cell(row, 1, path)
        if isinstance(value, (list, dict)):
            ws.cell(row, 2, f"{len(value)} entries - see {'Fixings' if path.endswith('fixings') else 'Curves' if 'curve' in path else 'Schedule'}")
        else:
            _put(ws, row, 2, value, stored=True)
            ws.cell(row, 5, names(_name_for(path), ws, row, 2))
        ws.cell(row, 3, source.get("unit") or "")
        ws.cell(row, 4, source.get("source") or "")
        row += 1
    _widths(ws, [38, 22, 22, 34, 30])
    ws.freeze_panes = "A5"
    return ws


def _calc_sheet(wb, title="Calculation",
                note="Every value below is a live formula on the Inputs sheet; change an input there and it recalculates."):
    ws = wb.create_sheet(title)
    ws["A1"] = "The valuation rebuilt in Excel"; ws["A1"].font = TITLE_FONT
    ws["A2"] = note
    ws["A2"].font = MUTED
    _header(ws, 4, ["Step", "Value", "What it is", "Name"])
    _widths(ws, [30, 22, 70, 18])
    return ws


class _Steps:
    """Rows of a calculation: label, formula, explanation, defined name."""

    def __init__(self, ws, names, row=5):
        self.ws, self.names, self.row = ws, names, row

    def add(self, label, formula, meaning, name=None, fmt=NUMBER_FORMAT):
        self.ws.cell(self.row, 1, label)
        cell = self.ws.cell(self.row, 2, "=" + formula)
        cell.number_format = fmt
        self.ws.cell(self.row, 3, meaning)
        ref = None
        if name:
            ref = self.names(name, self.ws, self.row, 2)
            self.ws.cell(self.row, 4, name)
        address = (self.ws.title, f"B{self.row}")
        self.row += 1
        return ref or f"{_sheet_ref(self.ws.title)}!$B${self.row - 1}", address


def _options(wb, names, snapshot, *, inputs=None, inp="in_", calc="calc_", title="Calculation", note=None):
    """Black-Scholes family: BSM, Garman-Kohlhagen, forward Black - option_value's own steps.

    `inputs`, `inp` and `calc` lay the same steps out again on other inputs
    under other names: the valuation at the live market, on the Live market sheet."""
    adapter, p = snapshot["run"]["adapter"], inputs or snapshot["run"]["inputs"]
    i, c = (lambda k: inp + k), (lambda k: calc + k)
    ws = _calc_sheet(wb, title, *([note] if note else []))
    s = _Steps(ws, names)
    T, _ = s.add("Time to expiry", year_fraction(i("valuation_date"), i("expiry_date"), p["day_count"]),
                 f"Year fraction from valuation to expiry under {p['day_count']}.", c("T"), "0.000000000")
    delivery = i("delivery_date") if "delivery_date" in p else i("expiry_date")
    if adapter == "black_scholes_merton":
        D, _ = s.add("Discount factor", f"EXP(-{i('risk_free_rate')}*{c('T')})", "D = exp(-r T): the continuously compounded risk-free rate.", c("D"), "0.000000000")
        F, _ = s.add("Forward", f"{i('spot')}*EXP(({i('risk_free_rate')}-{i('dividend_yield')})*{c('T')})",
                     "F = S exp((r - q) T): the spot carried at the rate less the dividend yield.", c("F"))
    elif adapter == "garman_kohlhagen":
        Td, _ = s.add("Time to delivery", year_fraction(i("valuation_date"), delivery, p["day_count"]),
                      "Year fraction to the delivery date, where rates rather than discount factors are given.", c("Td"), "0.000000000")
        dom = i("domestic_discount_factor") if "domestic_discount_factor" in p else f"EXP(-{i('domestic_rate')}*{c('Td')})"
        fgn = i("foreign_discount_factor") if "foreign_discount_factor" in p else f"EXP(-{i('foreign_rate')}*{c('Td')})"
        D, _ = s.add("Domestic discount factor", dom, "D: the domestic (premium-currency) discount factor to delivery.", c("D"), "0.000000000")
        Pf, _ = s.add("Foreign discount factor", fgn, "The foreign-currency discount factor to delivery.", c("Pf"), "0.000000000")
        F, _ = s.add("Forward", f"{i('spot')}*{c('Pf')}/{c('D')}", "F = S Pf / Pd: covered interest parity.", c("F"))
    else:
        D, _ = s.add("Discount factor", i("discount_factor"), "D: the stored discount factor to payment.", c("D"), "0.000000000")
        F, _ = s.add("Forward", i("forward"), "F: the stored forward price.", c("F"))
    s.add("Call or put", f'IF({i("option_type")}="call",1,-1)', "phi = +1 for a call, -1 for a put.", c("phi"), "0")
    s.add("Total volatility", f"{i('volatility')}*SQRT({c('T')})", "sigma sqrt(T).", c("sd"), "0.000000000")
    s.add("d1", f"IF({c('sd')}=0,0,(LN({c('F')}/{i('strike')})+{c('sd')}^2/2)/{c('sd')})",
          "d1 = [ln(F/K) + sigma^2 T / 2] / (sigma sqrt T).", c("d1"), "0.000000000")
    s.add("d2", f"{c('d1')}-{c('sd')}", "d2 = d1 - sigma sqrt T.", c("d2"), "0.000000000")
    _, address = s.add("Option value",
                       f"IF({c('sd')}=0,{c('D')}*MAX({c('phi')}*({c('F')}-{i('strike')}),0),"
                       f"{c('D')}*{c('phi')}*({c('F')}*_xlfn.NORM.S.DIST({c('phi')}*{c('d1')},TRUE)-{i('strike')}*_xlfn.NORM.S.DIST({c('phi')}*{c('d2')},TRUE)))",
                       "V = D phi [F N(phi d1) - K N(phi d2)]; the discounted intrinsic value at zero volatility.", c("value"))
    ws.cell(int(address[1][1:]), 1).font = BOLD
    return address


def _curve_block(ws, names, k, curve, title, col, asof_name):
    """One curve: nodes, curve time, discount factors, their logs. Returns a function DF(date expr)."""
    ws.cell(1, col, title).font = BOLD
    if curve.get("type") == "flat_continuous":
        ws.cell(2, col, f"Flat continuous rate, {curve['day_count']}")
        ws.cell(3, col, "Rate"); _put(ws, 3, col + 1, curve["rate"], stored=True)
        rate = names(f"crv{k}_rate", ws, 3, col + 1)
        return lambda x: f"EXP(-{rate}*{year_fraction(asof_name, x, curve['day_count'])})"
    ws.cell(2, col, f"Dated discount factors, {curve['day_count']}, log-linear in discount factor")
    _header(ws, 4, ["Node date", "Curve time", "Discount factor", "ln DF"], col)
    first = 5
    for i, (node, factor) in enumerate(zip(curve["dates"], curve["discount_factors"])):
        r = first + i
        _put(ws, r, col, node, stored=True)
        ws.cell(r, col + 1, "=" + year_fraction(asof_name, _abs(ws, r, col), curve["day_count"])).number_format = "0.000000000"
        _put(ws, r, col + 2, factor, stored=True, fmt="0.000000000000")
        ws.cell(r, col + 3, f"=LN({_abs(ws, r, col + 2)})").number_format = "0.000000000000"
    last = first + len(curve["dates"]) - 1
    dates = names(f"crv{k}_dates", ws, first, col, last)
    times = names(f"crv{k}_t", ws, first, col + 1, last)
    logs = names(f"crv{k}_lndf", ws, first, col + 3, last)
    def df(x, node):
        t = year_fraction(asof_name, x, curve["day_count"])
        return (f"IF(INDEX({dates},{node})={x},EXP(INDEX({logs},{node})),EXP(INDEX({logs},{node})"
                f"+(INDEX({logs},{node}+1)-INDEX({logs},{node}))*({t}-INDEX({times},{node}))"
                f"/(INDEX({times},{node}+1)-INDEX({times},{node}))))")
    df.dates = dates
    return df


def _irregular_periods(p, leg):
    """Period indices whose index period differs from the accrual period (independent_valuation's refusal)."""
    if leg["type"] != "floating": return set()
    from independent_valuation import date_tools
    ql, cal, qdate = date_tools(leg)
    out = set()
    for i, (start, end) in enumerate(zip(leg["schedule"], leg["schedule"][1:])):
        fixing = cal.advance(qdate(start), -leg["fixing_days"], ql.Days, ql.Preceding)
        # A period whose rate is a supplied fixing is not projected. A fixing
        # dated on the valuation date and not supplied is.
        if fixing.ISO() < p["valuation_date"] or fixing.ISO() in (leg.get("fixings") or {}): continue
        value_date = cal.advance(fixing, leg["fixing_days"], ql.Days)
        convention = getattr(ql, leg.get("index_convention", leg["payment_convention"]))
        maturity = cal.advance(value_date, ql.Period(leg["tenor"]), convention, leg.get("end_of_month", False))
        if value_date.ISO() != start or maturity.ISO() != end: out.add(i)
    return out


def _swap(wb, names, snapshot):
    """Swaps and legs: every coupon rebuilt - roll, accrual, fixing or forward, discount, sign."""
    p = snapshot["run"]["inputs"]
    base = snapshot["run"]["validation"]["outputs"]["base"]
    asof = "in_valuation_date"

    # Curves, shared where two legs use the same one.
    curves_ws = wb.create_sheet("Curves")
    curves_ws.freeze_panes = "A5"
    curve_keys, curve_df = {}, {}
    def curve(c, title):
        key = json.dumps(c, sort_keys=True)
        if key not in curve_keys:
            k = len(curve_keys)
            curve_keys[key] = k
            curve_df[k] = _curve_block(curves_ws, names, k, c, title, 1 + 5 * k, asof)
        return curve_df[curve_keys[key]]
    discount = curve(p["discount_curve"], "Discount curve")
    for c in range(1, 5 * len(curve_keys) + 6): curves_ws.column_dimensions[get_column_letter(c)].width = 15

    # Holidays per calendar used, for the WORKDAY rolls.
    calendars = sorted({leg["calendar"] for leg in p["legs"]} - {"NullCalendar"})
    holiday_ref = {}
    if calendars:
        hol = wb.create_sheet("Holidays")
        hol["A1"] = "Weekday holidays of each calendar, from QuantLib; WORKDAY skips weekends itself."; hol["A1"].font = MUTED
        all_dates = [date.fromisoformat(d) for leg in p["legs"] for d in leg["schedule"]] + [date.fromisoformat(p["valuation_date"])]
        span = (min(all_dates) - timedelta(days=15), max(all_dates) + timedelta(days=45))
        for k, name in enumerate(calendars, 1):
            _header(hol, 3, [name], k)
            days = calendar_holidays(name, *span)
            for i, d in enumerate(days, 4): _put(hol, i, k, d.isoformat(), stored=True)
            holiday_ref[name] = names(f"hol_{name}", hol, 4, k, 4 + max(len(days), 1) - 1) if days else None
            hol.column_dimensions[get_column_letter(k)].width = 24

    schedule_ws = wb.create_sheet("Schedule")
    schedule_ws["A1"] = "Accrual dates and notionals per leg, as the framework read them."; schedule_ws["A1"].font = MUTED
    fixings_ws = None

    calc = _calc_sheet(wb)
    s = _Steps(calc, names)
    leg_totals = []
    for n, leg in enumerate(p["legs"]):
        prefix = f"in_legs{n}_"
        # Schedule column (and notional column where it varies).
        col = 1 + 3 * n
        _header(schedule_ws, 3, [f"Leg {n + 1} accrual dates"], col)
        for i, d in enumerate(leg["schedule"], 4): _put(schedule_ws, i, col, d, stored=True)
        notional_cells = None
        if isinstance(leg["notional"], list):
            _header(schedule_ws, 3, [f"Leg {n + 1} notional"], col + 1)
            for i, v in enumerate(leg["notional"], 4): _put(schedule_ws, i, col + 1, v, stored=True, fmt="#,##0.00")
            notional_cells = [_abs(schedule_ws, i, col + 1) for i in range(4, 4 + len(leg["notional"]))]
        schedule_ws.column_dimensions[get_column_letter(col)].width = 18
        schedule_ws.column_dimensions[get_column_letter(col + 1)].width = 18

        floating = leg["type"] == "floating"
        projection = curve(leg["forward_curve"], f"Leg {n + 1} projection curve") if floating else None
        fixings_ref = None
        if floating:
            if fixings_ws is None:
                fixings_ws = wb.create_sheet("Fixings")
                fixings_ws["A1"] = "Historical index fixings per floating leg, as supplied."; fixings_ws["A1"].font = MUTED
            fc = 1 + 3 * n
            _header(fixings_ws, 3, [f"Leg {n + 1} fixing date", "Rate"], fc)
            rows = sorted((leg.get("fixings") or {}).items()) or [("", "")]
            for i, (d, rate) in enumerate(rows, 4):
                if d: _put(fixings_ws, i, fc, d, stored=True); _put(fixings_ws, i, fc + 1, rate, stored=True, fmt="0.000000%")
            fixings_ref = names(f"leg{n}_fixings", fixings_ws, 4, fc, 4 + len(rows) - 1, fc + 1)
            for c in (fc, fc + 1): fixings_ws.column_dimensions[get_column_letter(c)].width = 16
        irregular = _irregular_periods(p, leg)
        null = leg["calendar"] == "NullCalendar"
        holidays = holiday_ref.get(leg["calendar"])
        flows = (base.get("legs") or [{}] * len(p["legs"]))[n].get("cashflows") or []

        ws = wb.create_sheet(f"Leg {n + 1} {leg['type']}")
        ws["A1"] = (f"Leg {n + 1}: {'pay' if leg['payer'] else 'receive'} {leg['type']}"
                    + (f" {leg.get('rate')}" if not floating else f" {leg.get('index')} {leg.get('tenor')}")
                    + f", {leg['day_count']}, {leg['calendar']}, {leg['payment_convention']}")
        ws["A1"].font = BOLD
        ws["A2"] = ("Each coupon rebuilt from the Inputs, Schedule, Curves, Fixings and Holidays sheets. "
                    "QuantLib's own figures are in the yellow columns on the right.")
        ws["A2"].font = MUTED
        heads = ["Period", "Accrual start", "Accrual end", "Pay date", "Included", "Year fraction"]
        if floating: heads += ["Fixing date", "Index rate", "Index source"]
        heads += ["Coupon rate", "Notional", "Amount", "Discount node", "Discount factor", "Signed PV",
                  "QuantLib pay date", "Same pay date", "QuantLib amount", "QuantLib DF", "QuantLib signed PV", "PV difference"]
        _header(ws, 4, heads)
        at = {h: k + 1 for k, h in enumerate(heads)}
        def c(h, r): return f"{get_column_letter(at[h])}{r}"
        first = 5
        schedule_cell = lambda i: _abs(schedule_ws, 4 + i, col)
        for i, (start, end) in enumerate(zip(leg["schedule"], leg["schedule"][1:])):
            r = first + i
            flow = flows[i] if i < len(flows) else {}
            ws.cell(r, at["Period"], i + 1)
            ws.cell(r, at["Accrual start"], f"={schedule_cell(i)}").number_format = DATE_FORMAT
            ws.cell(r, at["Accrual end"], f"={schedule_cell(i + 1)}").number_format = DATE_FORMAT
            ws.cell(r, at["Pay date"], "=" + rolled(c("Accrual end", r), leg["payment_convention"], holidays, null)).number_format = DATE_FORMAT
            pay = c("Pay date", r)
            ws.cell(r, at["Included"], f"=IF(OR({pay}>in_settlement_date,AND({pay}=in_settlement_date,"
                                       f"in_include_settlement_date_flows)),1,0)")
            ws.cell(r, at["Year fraction"], "=" + year_fraction(c("Accrual start", r), c("Accrual end", r), leg["day_count"])).number_format = "0.000000000"
            alpha, included = c("Year fraction", r), c("Included", r)
            if floating:
                ws.cell(r, at["Fixing date"], "=" + fixing_date(c("Accrual start", r), leg["fixing_days"], holidays, null)).number_format = DATE_FORMAT
                fixing = c("Fixing date", r)
                amount = flow.get("amount")
                if i in irregular and isinstance(amount, (int, float)):
                    # The independent check refuses an index period that is not the
                    # accrual period; QuantLib's own coupon is carried, labelled.
                    notional_expr = notional_cells[i] if notional_cells else prefix + "notional"
                    cell = ws.cell(r, at["Index rate"], f"=IF({included}=0,0,({amount!r}/({notional_expr}*{alpha})"
                                                        f"-{prefix}spread)/{prefix}gearing)")
                    cell.fill = STORED
                    ws.cell(r, at["Index source"], "QuantLib coupon (irregular index period; not rebuilt)")
                else:
                    def projected(x):
                        return (projection(x, f"MATCH({x},{projection.dates},1)") if hasattr(projection, "dates")
                                else projection(x))
                    forward = f"({projected(c('Accrual start', r))}/{projected(c('Accrual end', r))}-1)/{alpha}"
                    # Past fixings are looked up; one dated on the valuation
                    # date is looked up and, where none was supplied, projected.
                    known = f"COUNTIF(INDEX({fixings_ref},0,1),{fixing})>0"
                    ws.cell(r, at["Index rate"], f"=IF({included}=0,0,IF(OR({fixing}<in_valuation_date,"
                                                  f"AND({fixing}=in_valuation_date,{known})),"
                                                  f"VLOOKUP({fixing},{fixings_ref},2,FALSE),{forward}))")
                    ws.cell(r, at["Index source"], f'=IF({included}=0,"not included",IF(OR({fixing}<in_valuation_date,'
                                                   f'AND({fixing}=in_valuation_date,{known})),'
                                                   f'"historical fixing","projected forward"))')
                ws.cell(r, at["Index rate"]).number_format = "0.000000%"
                ws.cell(r, at["Coupon rate"], f"=IF({included}=0,0,{prefix}gearing*{c('Index rate', r)}+{prefix}spread)")
            else:
                ws.cell(r, at["Coupon rate"], f"={prefix}rate")
            ws.cell(r, at["Coupon rate"]).number_format = "0.000000%"
            ws.cell(r, at["Notional"], f"={notional_cells[i] if notional_cells else prefix + 'notional'}").number_format = "#,##0.00"
            ws.cell(r, at["Amount"], f"={c('Notional', r)}*{c('Coupon rate', r)}*{alpha}").number_format = "#,##0.00"
            if hasattr(discount, "dates"):
                ws.cell(r, at["Discount node"], f"=IF({included}=0,0,MATCH({pay},{discount.dates},1))")
                ws.cell(r, at["Discount factor"], f"=IF({included}=0,0,{discount(pay, c('Discount node', r))})")
            else:
                ws.cell(r, at["Discount node"], "flat")
                ws.cell(r, at["Discount factor"], f"=IF({included}=0,0,{discount(pay)})")
            ws.cell(r, at["Discount factor"]).number_format = "0.000000000000"
            ws.cell(r, at["Signed PV"], f"=IF({prefix}payer,-1,1)*{c('Amount', r)}*{c('Discount factor', r)}*{included}").number_format = "#,##0.00"
            _put(ws, r, at["QuantLib pay date"], flow.get("payment_date"), stored=True)
            ws.cell(r, at["Same pay date"], f'=IF({pay}={c("QuantLib pay date", r)},"yes","NO")')
            for h, key, fmt in (("QuantLib amount", "amount", "#,##0.00"), ("QuantLib DF", "discount_factor", "0.000000000000"),
                                ("QuantLib signed PV", "signed_pv", "#,##0.00")):
                if flow.get(key) is not None: _put(ws, r, at[h], flow[key], stored=True, fmt=fmt)
            ws.cell(r, at["PV difference"], f"={c('Signed PV', r)}-{c('QuantLib signed PV', r)}").number_format = "0.00E+00"
        last = first + len(leg["schedule"]) - 2
        total = last + 2
        ws.cell(total, at["Signed PV"] - 1, "Leg PV").font = BOLD
        ws.cell(total, at["Signed PV"], f"=SUM({c('Signed PV', first)}:{c('Signed PV', last)})").number_format = "#,##0.00"
        ws.cell(total, at["QuantLib signed PV"], f"=SUM({c('QuantLib signed PV', first)}:{c('QuantLib signed PV', last)})").number_format = "#,##0.00"
        ws.freeze_panes = "B5"
        _widths(ws, [8] + [14] * (len(heads) - 1))
        ref, _ = s.add(f"Leg {n + 1} PV", f"{_abs(ws, total, at['Signed PV'])}",
                       f"Sum of leg {n + 1}'s signed coupon PVs ({'pay' if leg['payer'] else 'receive'} {leg['type']}).", f"calc_leg{n}")
        leg_totals.append(ref)
    _, address = s.add("Net present value", "+".join(leg_totals), "Receive legs positive, pay legs negative.", "calc_value")
    calc.cell(int(address[1][1:]), 1).font = BOLD
    return address


def _tree(wb, names, snapshot):
    """The CRR futures lattice, node by node, as tree_value builds it."""
    p = snapshot["run"]["inputs"]
    steps = int(p["steps"])
    ws = _calc_sheet(wb)
    s = _Steps(ws, names)
    s.add("Time to expiry", year_fraction("in_valuation_date", "in_expiry_date", p["day_count"]),
          f"Year fraction under {p['day_count']}.", "calc_T", "0.000000000")
    s.add("Step length", "calc_T/in_steps", "dt = T / N.", "calc_dt", "0.000000000")
    s.add("Move size", "in_volatility*SQRT(calc_dt)", "x = sigma sqrt(dt); u = e^x, d = e^-x.", "calc_x", "0.000000000")
    s.add("Up factor", "EXP(calc_x)", "u.", "calc_u", "0.000000000")
    s.add("Down factor", "EXP(-calc_x)", "d.", "calc_d", "0.000000000")
    s.add("Up probability", "(1-calc_d)/(calc_u-calc_d)", "p = (1 - d) / (u - d): the futures price is a martingale.", "calc_p", "0.000000000")
    s.add("Step discount factor", 'IF(in_premium_style="futures_style",1,EXP(-in_risk_free_rate*calc_dt))',
          "1 for a futures-style (margined) premium; exp(-r dt) for one paid up front.", "calc_df", "0.000000000")
    s.add("Call or put", 'IF(in_option_type="call",1,-1)', "phi.", "calc_phi", "0")
    american = p["exercise_style"] == "american"
    smoothing = p["terminal_smoothing"] == "black76_step_n_minus_1"
    last = steps - 1 if smoothing else steps
    fw, vw = wb.create_sheet("Tree forwards"), wb.create_sheet("Tree values")
    for sheet, what in ((fw, "Futures price at node (step across, down-moves down)"),
                        (vw, "Option value at node (step across, down-moves down)")):
        sheet["A1"] = what; sheet["A1"].font = MUTED
        sheet["A2"] = "down \\ step"
        for i in range(last + 1): sheet.cell(2, 2 + i, i).font = BOLD
        for j in range(last + 1): sheet.cell(3 + j, 1, j).font = BOLD
        sheet.freeze_panes = "B3"
    intrinsic = lambda f: f"MAX(calc_phi*({f}-in_strike),0)"
    for i in range(last + 1):
        col = get_column_letter(2 + i)
        for j in range(i + 1):
            fw.cell(3 + j, 2 + i, f"=in_forward*EXP(({col}$2-2*$A{3 + j})*calc_x)")
    for i in range(last, -1, -1):
        col = get_column_letter(2 + i)
        for j in range(i + 1):
            f = f"{_sheet_ref(fw.title)}!{col}{3 + j}"
            if i == last:
                if smoothing:
                    d1 = f"((LN({f}/in_strike)+calc_x^2/2)/calc_x)"
                    value = (f"calc_df*calc_phi*({f}*_xlfn.NORM.S.DIST(calc_phi*{d1},TRUE)"
                             f"-in_strike*_xlfn.NORM.S.DIST(calc_phi*({d1}-calc_x),TRUE))")
                else:
                    value = intrinsic(f)
            else:
                nxt = get_column_letter(3 + i)
                value = f"calc_df*(calc_p*{nxt}{3 + j}+(1-calc_p)*{nxt}{4 + j})"
            if american and not (i == last and not smoothing):
                value = f"MAX({value},{intrinsic(f)})"
            vw.cell(3 + j, 2 + i, "=" + value)
    _, address = s.add("Option value", f"{_sheet_ref(vw.title)}!$B$3",
                       ("Root of the lattice: backward induction" + (" with early exercise at every node" if american else "")
                        + ("; Black-76 one step before expiry" if smoothing else "") + "."), "calc_value")
    ws.cell(int(address[1][1:]), 1).font = BOLD
    return address


def _summary(wb, names, snapshot, replica, note, built_at, heading="Audit workbook"):
    from model_validation import POLICY
    from pricing_engine import ADAPTERS
    ws = wb.active
    ws.title = "Summary"
    d, run, sub = snapshot["documentation"], snapshot["run"], snapshot.get("submission") or {}
    v = run["validation"]
    ws["A1"] = heading; ws["A1"].font = TITLE_FONT
    ws["A2"] = d.get("title") or "Model validation"; ws["A2"].font = BOLD
    adapter = run.get("adapter")
    rows = [("Model", d.get("scope")), ("Pricing adapter", f"{ADAPTERS.get(adapter, {}).get('label', adapter)} ({adapter})"),
            ("Identity basis", sub.get("identity_basis")), ("Submitted workbook", sub.get("original_name")),
            ("Workbook SHA-256", d.get("workbook_sha256")), ("Valuation date", run["inputs"].get("valuation_date"))]
    if snapshot.get("reading_copy"):
        # No report exists yet: the copy is what decides whether the reading is used.
        rows += [("Built from", "The identification's reading of the workbook, before any validation"),
                 ("Copy written", built_at)]
    else:
        rows += [("Report", snapshot.get("id")), ("Report written", snapshot.get("created_at")),
                 ("Reviewed by", (d.get("governance") or {}).get("reviewed_by") or "Not recorded"),
                 ("Validation", f"{v.get('state')}: " + ", ".join(f"{n} {k}" for k, n in sorted((v.get("counts") or {}).items()))),
                 ("Audit workbook written", built_at)]
    for i, (label, value) in enumerate(rows, 4):
        ws.cell(i, 1, label).font = BOLD
        _put(ws, i, 2, value if value is not None else "Not recorded")
    r = 4 + len(rows) + 1
    ws.cell(r, 1, "Numerical policy").font = BOLD
    ws.cell(r, 2, POLICY["id"]); r += 1
    ws.cell(r, 1, "Absolute tolerance"); _put(ws, r, 2, POLICY["absolute"], stored=True, fmt="0.0E+00")
    tol_abs = names("tol_abs", ws, r, 2); r += 1
    ws.cell(r, 1, "Relative tolerance"); _put(ws, r, 2, POLICY["relative"], stored=True, fmt="0.0E+00")
    tol_rel = names("tol_rel", ws, r, 2); r += 2

    f = figures(snapshot)
    measure = (d.get("output_measure") or {}) if isinstance(d.get("output_measure"), dict) else {}
    ws.cell(r, 1, "The value, four ways").font = BOLD
    # Every row is on QuantLib's own quotation (a workbook quoted otherwise is converted, or noted).
    own = (snapshot["run"]["validation"].get("outputs") or {}).get("base") or measure
    ws.cell(r, 2, " ".join(str(x) for x in (run["inputs"].get("currency"), own.get("quotation_basis"),
                                            own.get("sign_convention")) if x)).font = MUTED
    r += 1
    _header(ws, r, ["Source", "Value", "Difference from QuantLib", "Within policy"])
    head = r
    r += 1
    quantlib = r
    entries = [("QuantLib (the framework's value)", f["framework"], True),
               ("Excel rebuild (Calculation sheet)", f"={_sheet_ref(replica[0])}!{replica[1]}" if replica else note, False),
               ("Independent arithmetic (Python)", f["independent"], True),
               (("Submitted workbook, recalculated in Excel"
                 if f.get("quotation_factor") in (None, 1) or not isinstance(f.get("workbook_as_quoted"), (int, float)) else
                 f"Submitted workbook, recalculated in Excel ({f['workbook_as_quoted']:,.8f} as it quotes it, divided by {f['quotation_factor']:g})"),
                f["workbook"], True)]
    replica_row = None
    for label, value, stored in entries:
        ws.cell(r, 1, label)
        if value is None:
            ws.cell(r, 2, "not available")
        elif isinstance(value, str) and value.startswith("="):
            ws.cell(r, 2, value).number_format = NUMBER_FORMAT
            replica_row = r
        elif isinstance(value, str):
            ws.cell(r, 2, value).alignment = Alignment(wrap_text=True)
        else:
            _put(ws, r, 2, value, stored=stored, fmt=NUMBER_FORMAT)
        if r != quantlib:
            ws.cell(r, 3, f'=IF(AND(ISNUMBER(B{r}),ISNUMBER(B{quantlib})),B{r}-B{quantlib},"")').number_format = "0.00E+00"
            ws.cell(r, 4, f'=IF(AND(ISNUMBER(B{r}),ISNUMBER(B{quantlib})),IF(ABS(B{r}-B{quantlib})<=MAX({tol_abs},'
                          f'{tol_rel}*ABS(B{quantlib})),"agrees","DIFFERS"),"")')
        r += 1
    del head
    r += 1
    ws.cell(r, 1, "Reading this workbook").font = BOLD; r += 1
    live = (["Live market repeats the valuation at the live market's inputs, from the snapshot named there, beside the submitted "
             "workbook recalculated at the same inputs; Live calculation rebuilds it."] if v.get("live_market") else [])
    for line in ("Yellow cells are values copied from the validation record; every other number is a live formula.",
                 "Inputs lists each value with the cell it came from in the submitted workbook.",
                 "Calculation rebuilds the valuation step by step; for a swap, each leg has its own sheet of coupons.",
                 *live,
                 "Tests lists every check the validation ran, with its outcome and reason.",
                 "Provenance ties this workbook to the report, the submitted workbook and the code that produced them.",
                 "This is a draft for review. Numerical agreement is not model approval."):
        ws.cell(r, 1, line).font = MUTED; r += 1
    _widths(ws, [40, 30, 24, 16])
    return replica_row


def _tests_sheet(wb, snapshot):
    ws = wb.create_sheet("Tests")
    ws["A1"] = "Every check the validation ran"; ws["A1"].font = TITLE_FONT
    _header(ws, 3, ["Test", "Category", "Status", "Expected", "Observed", "Absolute difference", "Reason"])
    r = 4
    for t in snapshot["run"]["validation"].get("tests") or []:
        ws.cell(r, 1, t["id"]); ws.cell(r, 2, t.get("category"))
        status = ws.cell(r, 3, t["status"])
        if t["status"] in STATUS_FILL: status.fill = STATUS_FILL[t["status"]]
        for k, key in ((4, "expected"), (5, "actual")):
            value = t.get(key)
            _put(ws, r, k, value if isinstance(value, (int, float, str)) or value is None
                 else json.dumps(value, ensure_ascii=False, default=str)[:30000], fmt=NUMBER_FORMAT if isinstance(value, float) else None)
        diff = (t.get("evidence") or {}).get("absolute_difference")
        if isinstance(diff, (int, float)): _put(ws, r, 6, diff, fmt="0.00E+00")
        ws.cell(r, 7, t.get("reason") or "").alignment = Alignment(wrap_text=True, vertical="top")
        r += 1
    ws.auto_filter.ref = f"A3:G{max(r - 1, 3)}"
    ws.freeze_panes = "A4"
    _widths(ws, [30, 18, 12, 36, 24, 16, 70])


def _cases_sheet(wb, snapshot):
    """A case table: every case beside its declared value, rebuilt where its inputs were recorded."""
    case_tests = [t for t in snapshot["run"]["validation"].get("tests") or [] if t.get("category") == "case_table"]
    if not case_tests: return
    from pricing_engine import family_of
    ws = wb.create_sheet("Cases")
    table = snapshot["documentation"].get("case_table") or {}
    ws["A1"] = f"Case table: {table.get('cases', len(case_tests))} cases on {table.get('sheet', '?')}"; ws["A1"].font = TITLE_FONT
    keys = sorted({k for t in case_tests for k in ((t.get("evidence") or {}).get("inputs") or {})})
    rebuild = family_of(snapshot["run"].get("adapter")) == "black_scholes" and snapshot["run"].get("adapter") == "black_scholes_merton" \
        and {"spot", "strike", "volatility", "risk_free_rate", "dividend_yield", "option_type", "expiry_date", "valuation_date"} <= set(keys)
    heads = ["Case", "Status", "QuantLib", "Declared", "QuantLib - declared", "Declared tolerance", "Workbook computed",
             "QuantLib - workbook"] + keys + (["Excel rebuild", "Rebuild - QuantLib"] if rebuild else []) + ["Reason"]
    _header(ws, 3, heads)
    at = {h: k + 1 for k, h in enumerate(heads)}
    for r, t in enumerate(case_tests, 4):
        e = t.get("evidence") or {}
        L = lambda h: f"{get_column_letter(at[h])}{r}"
        ws.cell(r, at["Case"], e.get("case") or t["id"])
        status = ws.cell(r, at["Status"], t["status"])
        if t["status"] in STATUS_FILL: status.fill = STATUS_FILL[t["status"]]
        if isinstance(t.get("actual"), (int, float)): _put(ws, r, at["QuantLib"], t["actual"], stored=True, fmt=NUMBER_FORMAT)
        # On the workbook's quotation (times -1 from the other side, 0.001 in
        # thousands); nothing is differenced where no number converts the two.
        factor = e.get("quotation_factor") if isinstance(e.get("quotation_factor"), (int, float)) else 1
        comparable = not str(t.get("reason") or "").startswith("Priced, not compared")
        ql = f"{L('QuantLib')}*{factor:g}" if factor != 1 else L("QuantLib")
        if isinstance(e.get("declared"), (int, float)):
            _put(ws, r, at["Declared"], e["declared"], stored=True, fmt=NUMBER_FORMAT)
            if comparable:
                ws.cell(r, at["QuantLib - declared"], f'=IF(ISNUMBER({L("QuantLib")}),{ql}-{L("Declared")},"")').number_format = "0.00E+00"
        if isinstance(e.get("declared_tolerance"), (int, float)): _put(ws, r, at["Declared tolerance"], e["declared_tolerance"], fmt="0.0E+00")
        if isinstance(e.get("workbook"), (int, float)):
            _put(ws, r, at["Workbook computed"], e["workbook"], stored=True, fmt=NUMBER_FORMAT)
            if comparable:
                ws.cell(r, at["QuantLib - workbook"], f'=IF(ISNUMBER({L("QuantLib")}),{ql}-{L("Workbook computed")},"")').number_format = "0.00E+00"
        inputs = e.get("inputs") or {}
        for k in keys:
            if k in inputs: _put(ws, r, at[k], inputs[k], stored=True)
        if rebuild and inputs:
            I = lambda k: L(k)
            T = year_fraction(I("valuation_date"), I("expiry_date"), inputs.get("day_count", "Actual365Fixed"))
            F = f"{I('spot')}*EXP(({I('risk_free_rate')}-{I('dividend_yield')})*{T})"
            D = f"EXP(-{I('risk_free_rate')}*{T})"
            sd = f"({I('volatility')}*SQRT({T}))"
            phi = f'IF({I("option_type")}="call",1,-1)'
            d1 = f"((LN({F}/{I('strike')})+{sd}^2/2)/{sd})"
            ws.cell(r, at["Excel rebuild"], f"={D}*{phi}*({F}*_xlfn.NORM.S.DIST({phi}*{d1},TRUE)-{I('strike')}*_xlfn.NORM.S.DIST({phi}*({d1}-{sd}),TRUE))").number_format = NUMBER_FORMAT
            ws.cell(r, at["Rebuild - QuantLib"], f'=IF(ISNUMBER({L("QuantLib")}),{L("Excel rebuild")}-{L("QuantLib")},"")').number_format = "0.00E+00"
        ws.cell(r, at["Reason"], t.get("reason") or "")
    ws.freeze_panes = "B4"
    _widths(ws, [16, 11] + [16] * (len(heads) - 3) + [60])


def _live_sheet(wb, names, snapshot):
    """The live market (live_market.py): the inputs as booked and as the
    snapshot moved them, the valuation rebuilt on them, what QuantLib and the
    submitted workbook gave there, and every value the feed returned."""
    from workbook_specification import flatten_inputs
    v = snapshot["run"]["validation"]
    live = v.get("live_market")
    if not live: return
    ws = wb.create_sheet("Live market")
    ws["A1"] = "The valuation at the most recent market"; ws["A1"].font = TITLE_FONT
    ws["A2"] = ("The trade valued again on a snapshot of free, delayed and unofficial sources: only the inputs the reviewer's live "
                "series quote are moved, the rest are as booked. The submitted workbook is recalculated at the same inputs only once "
                "it has reproduced the framework on its own. This tests reproduction at the market's inputs, not agreement with prices "
                "quoted in the market. Yellow: copied from the run record.")
    ws["A2"].font = MUTED
    ws["A2"].alignment = Alignment(wrap_text=True, vertical="top")
    snap, series = live.get("snapshot") or {}, live.get("series") or {}
    rows = [("Series named by", live.get("chosen_by")), ("Named at", live.get("chosen_at")),
            ("Series", "; ".join(f"{k}: {x}" for k, x in series.items()) if isinstance(series, dict) else series),
            ("Market date", live.get("market_date")), ("Snapshot taken for", live.get("asked_for_date")),
            ("Market date lag (business days)", live.get("market_date_lag_business_days")),
            ("Snapshot SHA-256", snap.get("sha256")), ("Snapshot taken", snap.get("taken_at")),
            ("Feed version", snap.get("version")), ("State", live.get("state")), ("Reason", live.get("reason"))]
    r = 4
    for label, value in rows:
        ws.cell(r, 1, label).font = BOLD
        _put(ws, r, 2, value if value is not None else "")
        r += 1

    r += 1
    ws.cell(r, 1, "Inputs").font = BOLD; r += 1
    _header(ws, r, ["Input", "As booked", "Today", "Source", "How derived", "Name"]); r += 1
    live_inputs = ((v.get("scenarios") or {}).get("live_market") or {}).get("inputs")
    moved = {i["input"]: i for i in live.get("inputs") or []}
    kept = {k["input"]: k for k in live.get("kept_as_booked") or []}
    for path, value in flatten_inputs(live_inputs or {}).items():
        if isinstance(value, (list, dict)): continue
        booked, today = _name_for(path), _name_for(path, "lv_")
        fmt = DATE_FORMAT if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else None
        ws.cell(r, 1, path)
        if booked in names.taken: ws.cell(r, 2, f"={booked}").number_format = fmt or "General"
        if path in moved or booked not in names.taken: _put(ws, r, 3, value, stored=True)
        else: ws.cell(r, 3, f"={booked}").number_format = fmt or "General"
        names(today, ws, r, 3)
        entry = moved.get(path) or {}
        ws.cell(r, 4, entry.get("source") or (f"As booked: {kept[path]['why']}" if path in kept else "Contract term, as booked"))
        ws.cell(r, 5, entry.get("derived") or "").alignment = Alignment(wrap_text=True, vertical="top")
        ws.cell(r, 6, today)
        r += 1

    replica = None
    if live_inputs and live.get("state") == "ready" and replica_plan(snapshot)[0] == "black_scholes":
        replica = _options(wb, names, snapshot, inputs=live_inputs, inp="lv_", calc="lcalc_", title="Live calculation",
                           note="Every value below is a live formula on the Today column of the Live market sheet.")
    r += 1
    ws.cell(r, 1, "The value at that market").font = BOLD; r += 1
    _header(ws, r, ["Source", "Value", "Difference from QuantLib", "Within policy"]); r += 1
    quantlib = r
    number = lambda x: x if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None
    workbook = live.get("workbook") or {}
    held, factor = number(workbook.get("value")), number(workbook.get("quotation_factor"))
    shown = held / factor if held is not None and factor not in (None, 0, 1) else held
    entries = [("QuantLib at that market", number((live.get("framework") or {}).get("value"))),
               ("Excel rebuild (Live calculation sheet)", f"={_sheet_ref(replica[0])}!{replica[1]}" if replica else None),
               ("Independent arithmetic (Python)", number((live.get("independent") or {}).get("value"))),
               ("Submitted workbook, recalculated at that market"
                + (f" ({held:,.8f} as it quotes it, divided by {factor:g})" if shown is not held else ""), shown)]
    for label, value in entries:
        ws.cell(r, 1, label)
        if value is None: ws.cell(r, 2, "not available")
        elif isinstance(value, str): ws.cell(r, 2, value).number_format = NUMBER_FORMAT
        else: _put(ws, r, 2, value, stored=True, fmt=NUMBER_FORMAT)
        if r != quantlib:
            ws.cell(r, 3, f'=IF(AND(ISNUMBER(B{r}),ISNUMBER(B{quantlib})),B{r}-B{quantlib},"")').number_format = "0.00E+00"
            ws.cell(r, 4, f'=IF(AND(ISNUMBER(B{r}),ISNUMBER(B{quantlib})),IF(ABS(B{r}-B{quantlib})<=MAX(tol_abs,'
                          f'tol_rel*ABS(B{quantlib})),"agrees","DIFFERS"),"")')
        r += 1
    booked_value = number(live.get("booked_value"))
    if booked_value is not None:
        ws.cell(r, 1, "For comparison: QuantLib at the booked inputs (not compared)").font = MUTED
        _put(ws, r, 2, booked_value, stored=True, fmt=NUMBER_FORMAT); r += 1

    r += 1
    ws.cell(r, 1, "Tests on that market").font = BOLD; r += 1
    _header(ws, r, ["Test", "Status", "Reason"]); r += 1
    for t in v.get("tests") or []:
        if t.get("category") != "live_market" and t["id"] != "live_market_repricing": continue
        ws.cell(r, 1, t["id"])
        status = ws.cell(r, 2, t["status"])
        if t["status"] in STATUS_FILL: status.fill = STATUS_FILL[t["status"]]
        ws.cell(r, 3, t.get("reason") or "").alignment = Alignment(wrap_text=True, vertical="top")
        r += 1

    r += 1
    ws.cell(r, 1, "Every value the feed returned").font = BOLD; r += 1
    fields = ("field", "subject", "provider", "identifier", "value", "currency", "as_of_date", "observed_at", "delayed", "derived", "error")
    _header(ws, r, [f.replace("_", " ").capitalize() for f in fields]); r += 1
    for o in snap.get("observations") or []:
        for k, f in enumerate(fields, 1):
            value = o.get(f)
            ws.cell(r, k, value if value is None or isinstance(value, (int, float, str)) else str(value))
        r += 1
    for note in snap.get("notes") or []:
        ws.cell(r, 1, note).font = MUTED; r += 1
    _widths(ws, [40, 24, 24, 44, 60, 22, 12, 26, 9, 40, 40])


def _provenance_sheet(wb, snapshot, built_at):
    ws = wb.create_sheet("Provenance")
    d, run, v = snapshot["documentation"], snapshot["run"], snapshot["run"]["validation"]
    base = (v.get("outputs") or {}).get("base") or {}
    ws["A1"] = "Provenance"; ws["A1"].font = TITLE_FONT
    rows = [("Report", snapshot.get("id")), ("Validation record", run.get("id")), ("Documentation version", d.get("version")),
            ("Validation version", v.get("version")), ("Audit workbook version", VERSION), ("Audit workbook written", built_at),
            ("Submitted workbook SHA-256", d.get("workbook_sha256")), ("Model specification SHA-256", d.get("specification_sha256")),
            ("Validation SHA-256", d.get("validation_sha256")),
            ("Pricing engine", f"{base.get('engine', 'quantlib')} {base.get('engine_version', '')}".strip()),
            ("Numerical policy", json.dumps(v.get("numerical_policy") or {}, ensure_ascii=False)),
            ("Approval", v.get("approval_status"))]
    snap = (v.get("live_market") or {}).get("snapshot") or {}
    if snap.get("sha256"):
        rows += [("Market snapshot SHA-256", snap["sha256"]), ("Market snapshot taken", snap.get("taken_at")),
                 ("Market date", v["live_market"].get("market_date")), ("Market feed version", snap.get("version"))]
    for i, (label, value) in enumerate(rows, 3):
        ws.cell(i, 1, label).font = BOLD; ws.cell(i, 2, value if value is not None else "Not recorded")
    r = 3 + len(rows) + 1
    ws.cell(r, 1, "Implementation files").font = BOLD; r += 1
    _header(ws, r, ["File", "SHA-256"]); r += 1
    for f in d.get("implementation") or []:
        ws.cell(r, 1, f.get("file")); ws.cell(r, 2, f.get("sha256")); r += 1
    r += 1
    ws.cell(r, 1, "Scenario inventory").font = BOLD; r += 1
    _header(ws, r, ["Scenario", "Input SHA-256"]); r += 1
    for k, s in sorted((v.get("scenarios") or {}).items()):
        ws.cell(r, 1, k); ws.cell(r, 2, s.get("sha256")); r += 1
    _widths(ws, [32, 90])


# ---------------------------------------------------------------------------
# Entry points.
# ---------------------------------------------------------------------------

def build_audit_workbook(snapshot, target, *, heading="Audit workbook", tests=True):
    """Write the audit workbook for a model-validation report. Returns what verification needs.

    The reading check builds the same workbook from a reading that has not been
    validated yet (`build_from_reading`): a different heading, and no tests."""
    if snapshot.get("template") != "model_validation":
        raise ValueError("An audit workbook is written for model-validation reports only")
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    wb = Workbook()
    names = _Names(wb)
    family, note = replica_plan(snapshot)
    _inputs_sheet(wb, names, snapshot)
    replica = None
    if family == "black_scholes": replica = _options(wb, names, snapshot)
    elif family == "interest_rate_swap": replica = _swap(wb, names, snapshot)
    elif family == "binomial_tree": replica = _tree(wb, names, snapshot)
    row = _summary(wb, names, snapshot, replica, note, built_at, heading)
    if tests:
        _live_sheet(wb, names, snapshot)
        _cases_sheet(wb, snapshot)
        _tests_sheet(wb, snapshot)
        _provenance_sheet(wb, snapshot, built_at)
    wb.calculation.fullCalcOnLoad = True
    staging = target.with_name(f"{target.stem}.writing{target.suffix}")
    wb.save(staging)
    import os
    os.replace(staging, target)
    return {"path": str(target), "family": family, "note": note,
            "replica": {"sheet": "Summary", "cell": f"B{row}"} if row else None,
            "framework": figures(snapshot)["framework"]}


def build_from_reading(submission, spec, priced, target, *, workbook_value=None, quotation_factor=None):
    """The framework's own copy of a submitted workbook, built from its reading.

    The same builders as the audit workbook, before any validation exists: the
    inputs the reading took, each with the cell it came from, laid out in live
    formulas, beside QuantLib's price of the same reading and - when it is
    known - the submitted workbook's own recalculated value.
    """
    from model_validation import POLICY
    provenance = spec.get("provenance") or {}
    def source(path):
        s = provenance.get(path) or {}
        if s.get("sheet"): return f"{s['sheet']}!{s.get('range') or s.get('cell')}"
        return {"assumed": "assumed (the workbook is silent)", "inferred": "read from the workbook",
                "derived": "worked out from mapped cells"}.get(s.get("status"), s.get("status") or "")
    from workbook_specification import flatten_inputs
    rows = [{"parameter": path, "value": value, "unit": "", "source": source(path)}
            for path, value in flatten_inputs(spec["inputs"]).items()]
    outputs = {"base": priced}
    if workbook_value is not None:
        outputs["workbook"] = {"value": workbook_value,
                               **({"quotation_factor": quotation_factor} if quotation_factor not in (None, 1) else {})}
    base_test = {"id": "base_valuation", "category": "numerical", "status": "passed", "expected": "Finite model valuation",
                 "actual": priced.get("value"), "reason": "", "evidence": {}}
    snapshot = {"id": "reading-" + str(submission.get("id") or "")[:8], "template": "model_validation", "reading_copy": True,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "documentation": {"title": f"The framework's copy of {submission.get('original_name') or 'the workbook'}",
                                  "scope": submission.get("inferred_model_name"), "inputs": rows,
                                  "output_measure": spec.get("output_measure") or {},
                                  "workbook_sha256": submission.get("workbook_sha256"), "governance": {},
                                  "implementation": [], "version": "reading-check"},
                "run": {"id": None, "adapter": spec["adapter"], "inputs": spec["inputs"],
                        "validation": {"state": "reading check", "tests": [base_test], "counts": {},
                                       "numerical_policy": POLICY, "outputs": outputs, "scenarios": {}}},
                "submission": {"original_name": submission.get("original_name"),
                               "identity_basis": submission.get("identity_basis")}}
    return build_audit_workbook(snapshot, target, heading="The framework's copy of your workbook", tests=False)


def verify(built):
    """Calculate the audit workbook in Excel, save the values into it, and compare its rebuild with QuantLib."""
    from model_validation import POLICY
    from workbook_execution import ExcelUnavailable, recalculate_and_save
    if not built.get("replica"):
        try: recalculate_and_save(built["path"], built["path"], {})
        except Exception: pass
        return {"state": "not_rebuilt", "reason": built.get("note")}
    try:
        result = recalculate_and_save(built["path"], built["path"], {"replica": built["replica"]})
    except ExcelUnavailable as exc:
        return {"state": "not_verified", "reason": f"Excel was not available to calculate it: {exc}"}
    except Exception as exc:
        return {"state": "not_verified", "reason": str(exc)[:500]}
    if "replica" not in result:
        return {"state": "differs", "reason": ((result.get("errors") or {}).get("replica") or "no value")}
    replica, framework = result["replica"], built["framework"]
    difference = replica - framework
    agrees = math.isclose(replica, framework, abs_tol=POLICY["absolute"], rel_tol=POLICY["relative"])
    return {"state": "verified" if agrees else "differs", "replica": replica, "framework": framework,
            "difference": difference}


def write_audit_workbook(snapshot, target, *, calculate=True):
    """Build the audit workbook and, where Excel is available, calculate and check it."""
    built = build_audit_workbook(snapshot, target)
    built["check"] = verify(built) if calculate else {"state": "not_verified", "reason": "not calculated"}
    return built


SOURCES = (Path(__file__),)


def is_current(target):
    """True if `target` exists and was written after this module last changed."""
    target = Path(target)
    if not target.exists(): return False
    return all(not s.exists() or s.stat().st_mtime <= target.stat().st_mtime for s in SOURCES)
