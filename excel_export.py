# excel_export.py
#
# Builds a self-recalculating Excel workbook from a completed run's context.
# Deterministic - no LLM, no QuantLib at runtime. Cells contain real Excel
# formula strings (not precomputed numbers) so a reviewer can edit an input
# and watch Excel recompute the price, Greeks and sensitivity table with its
# own calculation engine.

import io
from datetime import datetime

import openpyxl
from openpyxl.chart import LineChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import absolute_coordinate, quote_sheetname
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

from pricing.closed_form import compute as closed_form_compute
from pricing.irs import is_vanilla_irs
from pricing.irs_closed_form import compute as irs_closed_form_compute


class PricingNotAvailableError(Exception):
    """Raised when the run's model wasn't priceable, so there's nothing to export."""


TITLE_FONT = Font(bold=True, size=14)
SECTION_FONT = Font(bold=True, size=11)
LABEL_FONT = Font(bold=True)
HEADER_FILL = PatternFill("solid", fgColor="DCE6F1")
HIGHLIGHT_FILL = PatternFill("solid", fgColor="FFF2CC")
WRAP = Alignment(wrap_text=True, vertical="top")
THIN_BOTTOM = Border(bottom=Side(style="thin", color="AAAAAA"))

# Defined names for the Pricing Model sheet's input cells. "T" is avoided
# because it collides with Excel's built-in T() text-conversion function.
PRICING_SHEET = "Pricing Model"
NAME_CELLS = {
    "S": "B4",
    "K": "B5",
    "Texp": "B6",
    "Vol": "B7",
    "Rate": "B8",
    "DivYield": "B9",
    "OptType": "B10",
}


def build_workbook(context: dict) -> openpyxl.Workbook:
    if not context.get("pricing_supported"):
        raise PricingNotAvailableError(
            context.get("pricing_error")
            or "Pricing was not available for this run's model; nothing to export."
        )

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    if is_vanilla_irs(context.get("model")):
        _build_irs_pricing_sheet(wb, context)
        _build_irs_sensitivity_sheet(wb, context)
    else:
        _build_pricing_sheet(wb, context)
        _build_sensitivity_sheet(wb, context)

    _build_documentation_sheet(wb, context)
    _build_audit_sheet(wb, context)

    return wb


def workbook_to_bytes(context: dict) -> bytes:
    wb = build_workbook(context)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


def _define(wb, name, cell):
    wb.defined_names[name] = DefinedName(
        name, attr_text=f"{quote_sheetname(PRICING_SHEET)}!{absolute_coordinate(cell)}"
    )


def _build_pricing_sheet(wb, context):
    ws = wb.create_sheet(PRICING_SHEET)
    ws.column_dimensions["A"].width = 26
    ws.column_dimensions["B"].width = 18
    ws.column_dimensions["C"].width = 40

    ws["A1"] = f"{context.get('product', 'Option')} - Pricing Model"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = f"Model: {context.get('model', '')}"

    values = context.get("input_values", {}) or {}
    option_type = str(values.get("option_type", "call")).title()

    ws["A3"] = "Inputs"
    ws["A3"].font = SECTION_FONT
    ws["A3"].fill = HEADER_FILL

    inputs_rows = [
        ("Spot Price (S)", "S", float(values.get("S", 0))),
        ("Strike Price (K)", "K", float(values.get("K", 0))),
        ("Time to Maturity, yrs (T)", "Texp", float(values.get("T", 0))),
        ("Volatility (sigma)", "Vol", float(values.get("sigma", 0))),
        ("Risk-Free Rate (r)", "Rate", float(values.get("r", 0))),
        ("Dividend Yield (q)", "DivYield", float(values.get("q", 0.0))),
        ("Option Type", "OptType", option_type),
    ]

    for row_offset, (label, name, value) in enumerate(inputs_rows):
        row = 4 + row_offset
        ws.cell(row=row, column=1, value=label).font = LABEL_FONT
        cell = ws.cell(row=row, column=2, value=value)
        _define(wb, name, f"B{row}")
        if name == "OptType":
            dv = DataValidation(type="list", formula1='"Call,Put"', allow_blank=False)
            ws.add_data_validation(dv)
            dv.add(cell)

    ws["A12"] = "Intermediate Calculations"
    ws["A12"].font = SECTION_FONT
    ws["A12"].fill = HEADER_FILL

    ws["A13"] = "d1"
    ws["B13"] = "=(LN(S/K)+(Rate-DivYield+(Vol^2)/2)*Texp)/(Vol*SQRT(Texp))"
    ws["A14"] = "d2"
    ws["B14"] = "=B13-Vol*SQRT(Texp)"
    ws["A15"] = "N(d1)"
    ws["B15"] = "=_xlfn.NORM.S.DIST(B13,TRUE)"
    ws["A16"] = "N(d2)"
    ws["B16"] = "=_xlfn.NORM.S.DIST(B14,TRUE)"
    ws["A17"] = "N(-d1)"
    ws["B17"] = "=_xlfn.NORM.S.DIST(-B13,TRUE)"
    ws["A18"] = "N(-d2)"
    ws["B18"] = "=_xlfn.NORM.S.DIST(-B14,TRUE)"
    ws["A19"] = "n(d1) [standard normal pdf]"
    ws["B19"] = "=_xlfn.NORM.DIST(B13,0,1,FALSE)"

    ws["A21"] = "Results (live - edit the inputs above)"
    ws["A21"].font = SECTION_FONT
    ws["A21"].fill = HEADER_FILL

    ws["A22"] = "Price"
    ws["B22"] = (
        '=IF(OptType="Call", S*EXP(-DivYield*Texp)*B15 - K*EXP(-Rate*Texp)*B16,'
        " K*EXP(-Rate*Texp)*B18 - S*EXP(-DivYield*Texp)*B17)"
    )
    ws["B22"].fill = HIGHLIGHT_FILL
    ws["B22"].number_format = "0.0000"

    ws["A23"] = "Delta"
    ws["B23"] = '=IF(OptType="Call", EXP(-DivYield*Texp)*B15, -EXP(-DivYield*Texp)*B17)'
    ws["A24"] = "Gamma"
    ws["B24"] = "=EXP(-DivYield*Texp)*B19/(S*Vol*SQRT(Texp))"
    ws["A25"] = "Vega"
    ws["B25"] = "=S*EXP(-DivYield*Texp)*B19*SQRT(Texp)"
    ws["A26"] = "Theta"
    ws["B26"] = (
        '=IF(OptType="Call",'
        " -(S*EXP(-DivYield*Texp)*B19*Vol)/(2*SQRT(Texp)) - Rate*K*EXP(-Rate*Texp)*B16 + DivYield*S*EXP(-DivYield*Texp)*B15,"
        " -(S*EXP(-DivYield*Texp)*B19*Vol)/(2*SQRT(Texp)) + Rate*K*EXP(-Rate*Texp)*B18 - DivYield*S*EXP(-DivYield*Texp)*B17)"
    )
    ws["A27"] = "Rho"
    ws["B27"] = '=IF(OptType="Call", K*Texp*EXP(-Rate*Texp)*B16, -K*Texp*EXP(-Rate*Texp)*B18)'

    for row in range(23, 28):
        ws.cell(row=row, column=2).number_format = "0.0000"

    ws["A29"] = "Cross-check (independent benchmark: QuantLib, computed at run time)"
    ws["A29"].font = SECTION_FONT
    ws["A29"].fill = HEADER_FILL
    ws["C29"] = "% Diff vs live formula"

    pricing = context.get("pricing_result") or {}
    greeks = pricing.get("greeks", {})
    # (label, QuantLib value, live-formula result cell on this sheet)
    crosscheck_rows = [
        ("Price", pricing.get("price"), "B22"),
        ("Delta", greeks.get("delta"), "B23"),
        ("Gamma", greeks.get("gamma"), "B24"),
        ("Vega", greeks.get("vega"), "B25"),
        ("Theta", greeks.get("theta"), "B26"),
        ("Rho", greeks.get("rho"), "B27"),
    ]
    for row_offset, (label, value, live_cell) in enumerate(crosscheck_rows):
        row = 30 + row_offset
        ws.cell(row=row, column=1, value=label)
        cell = ws.cell(row=row, column=2, value=value)
        cell.number_format = "0.0000"

        # Live-vs-QuantLib agreement, computed by Excel itself - not pasted,
        # so it stays correct if a reviewer edits an input cell.
        diff_cell = ws.cell(row=row, column=3, value=f'=IF(B{row}=0,"N/A",({live_cell}-B{row})/B{row})')
        diff_cell.number_format = "0.000000%"

    note_row = 30 + len(crosscheck_rows) + 1
    ws.cell(
        row=note_row,
        column=1,
        value=(
            "Note: for maturities that are not a whole number of days, QuantLib resolves T via "
            "calendar-date arithmetic (rounded to whole days, Actual365Fixed), while the live formulas "
            "above use T as an exact fraction of a year - a small %Diff here is an expected day-count "
            "convention difference, not a calculation error. If you edit an input, this %Diff recalculates."
        ),
    )
    ws.cell(row=note_row, column=1).alignment = WRAP
    ws.merge_cells(start_row=note_row, start_column=1, end_row=note_row, end_column=3)


def _build_sensitivity_sheet(wb, context):
    ws = wb.create_sheet("Sensitivity")
    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 14

    ws["A1"] = "Sensitivity - Price vs Spot"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = "Spot"
    ws["B2"] = "Price"
    ws["A2"].font = LABEL_FONT
    ws["B2"].font = LABEL_FONT

    spots = ((context.get("sensitivity") or {}).get("spot_curve") or {}).get("spots", [])

    for row_offset, spot in enumerate(spots):
        row = 3 + row_offset
        ws.cell(row=row, column=1, value=spot)

        price_formula = (
            f"=IF(OptType=\"Call\","
            f" A{row}*EXP(-DivYield*Texp)*_xlfn.NORM.S.DIST((LN(A{row}/K)+(Rate-DivYield+(Vol^2)/2)*Texp)/(Vol*SQRT(Texp)),TRUE)"
            f" - K*EXP(-Rate*Texp)*_xlfn.NORM.S.DIST((LN(A{row}/K)+(Rate-DivYield+(Vol^2)/2)*Texp)/(Vol*SQRT(Texp))-Vol*SQRT(Texp),TRUE),"
            f" K*EXP(-Rate*Texp)*_xlfn.NORM.S.DIST(-((LN(A{row}/K)+(Rate-DivYield+(Vol^2)/2)*Texp)/(Vol*SQRT(Texp))-Vol*SQRT(Texp)),TRUE)"
            f" - A{row}*EXP(-DivYield*Texp)*_xlfn.NORM.S.DIST(-((LN(A{row}/K)+(Rate-DivYield+(Vol^2)/2)*Texp)/(Vol*SQRT(Texp))),TRUE))"
        )
        ws.cell(row=row, column=2, value=price_formula).number_format = "0.0000"

    if spots:
        last_row = 2 + len(spots)
        chart = LineChart()
        chart.title = "Price vs Spot"
        chart.y_axis.title = "Option Price"
        chart.x_axis.title = "Spot Price"
        # openpyxl defaults both axes to axPos="l" and never corrects it for
        # LineChart, which makes Excel render the category (spot) axis
        # vertically instead of along the bottom.
        chart.x_axis.axPos = "b"
        chart.y_axis.axPos = "l"
        data = Reference(ws, min_col=2, min_row=2, max_row=last_row)
        cats = Reference(ws, min_col=1, min_row=3, max_row=last_row)
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.legend.position = "b"
        ws.add_chart(chart, "D2")


def _build_irs_pricing_sheet(wb, context):
    # Unlike the Black-Scholes sheet, this presents the deterministically
    # computed values as static numbers rather than live Excel formulas:
    # replicating QuantLib's full swap schedule/daily-SOFR-compounding
    # valuation as native Excel formulas is a materially bigger undertaking
    # than the closed-form Black-Scholes case and is out of scope for this
    # build. The Independent Benchmark rows below still give a reviewer an
    # in-sheet cross-check, computed from pricing/irs_closed_form.py.
    ws = wb.create_sheet(PRICING_SHEET)
    ws.column_dimensions["A"].width = 26
    ws.column_dimensions["B"].width = 22
    ws.column_dimensions["C"].width = 40

    ws["A1"] = f"{context.get('product', 'Interest Rate Swap')} - Pricing Model"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = f"Model: {context.get('model', '')}"

    values = context.get("input_values", {}) or {}
    pricing = context.get("pricing_result") or {}

    ws["A3"] = "Trade Terms"
    ws["A3"].font = SECTION_FONT
    ws["A3"].fill = HEADER_FILL

    term_rows = [
        ("Notional", values.get("notional")),
        ("Currency", values.get("currency")),
        ("Trade Date", values.get("trade_date")),
        ("Effective Date", values.get("effective_date")),
        ("Termination Date", values.get("termination_date")),
        ("Fixed Rate", values.get("fixed_rate")),
        ("Fixed Payer", values.get("fixed_payer")),
        ("Floating Index", values.get("floating_index")),
        ("Payment Frequency", values.get("payment_frequency")),
        ("Fixed Leg Day Count", values.get("fixed_day_count")),
        ("Floating Leg Day Count", values.get("float_day_count")),
        ("Business Day Convention", values.get("business_day_convention")),
        ("Calendar", values.get("calendar")),
    ]

    row = 4
    for label, value in term_rows:
        ws.cell(row=row, column=1, value=label).font = LABEL_FONT
        ws.cell(row=row, column=2, value=value)
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="SOFR Curve Points").font = SECTION_FONT
    ws.cell(row=row, column=1).fill = HEADER_FILL
    ws.cell(row=row, column=2).fill = HEADER_FILL
    row += 1
    ws.cell(row=row, column=1, value="Tenor").font = LABEL_FONT
    ws.cell(row=row, column=2, value="Rate").font = LABEL_FONT
    row += 1
    for point in values.get("curve_points", []) or []:
        ws.cell(row=row, column=1, value=point.get("tenor"))
        ws.cell(row=row, column=2, value=point.get("rate")).number_format = "0.0000%"
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Results (computed by pricing/irs.py at run time)").font = SECTION_FONT
    ws.cell(row=row, column=1).fill = HEADER_FILL
    ws.cell(row=row, column=2).fill = HEADER_FILL
    row += 1

    result_rows = [
        ("NPV", pricing.get("npv")),
        ("Fair/Par Rate", pricing.get("fair_rate")),
        ("Fixed Leg NPV", pricing.get("fixed_leg_npv")),
        ("Floating Leg NPV", pricing.get("floating_leg_npv")),
        ("Fixed Leg BPS", pricing.get("fixed_leg_bps")),
    ]
    for label, value in result_rows:
        ws.cell(row=row, column=1, value=label)
        cell = ws.cell(row=row, column=2, value=value)
        cell.fill = HIGHLIGHT_FILL
        cell.number_format = "0.0000"
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Independent Benchmark (pricing/irs_closed_form.py)").font = SECTION_FONT
    ws.cell(row=row, column=1).fill = HEADER_FILL
    ws.cell(row=row, column=2).fill = HEADER_FILL
    row += 1

    try:
        cf = irs_closed_form_compute(
            float(values["notional"]),
            float(values["fixed_rate"]),
            bool(values["fixed_payer"]),
            values["curve_points"],
        )
        benchmark_rows = [("NPV", cf["npv"]), ("Fair/Par Rate", cf["par_rate"])]
    except (KeyError, ValueError, TypeError, IndexError):
        benchmark_rows = [("NPV", "N/A"), ("Fair/Par Rate", "N/A")]

    for label, value in benchmark_rows:
        ws.cell(row=row, column=1, value=label)
        cell = ws.cell(row=row, column=2, value=value)
        if isinstance(value, (int, float)):
            cell.number_format = "0.0000"
        row += 1

    note_row = row + 1
    ws.cell(
        row=note_row,
        column=1,
        value=(
            "Note: values on this sheet are computed once at run time by pricing/irs.py and "
            "pricing/irs_closed_form.py, not live Excel formulas - unlike the Black-Scholes "
            "sheet, replicating QuantLib's full swap schedule/daily-SOFR-compounding valuation "
            "as native Excel formulas is out of scope for this build."
        ),
    )
    ws.cell(row=note_row, column=1).alignment = WRAP
    ws.merge_cells(start_row=note_row, start_column=1, end_row=note_row, end_column=3)


def _build_irs_sensitivity_sheet(wb, context):
    ws = wb.create_sheet("Sensitivity")
    ws.column_dimensions["A"].width = 26
    ws.column_dimensions["B"].width = 18

    ws["A1"] = "Sensitivity - DV01 (Parallel Curve Shift)"
    ws["A1"].font = TITLE_FONT

    dv01 = ((context.get("sensitivity") or {}).get("dv01")) or {}

    rows = [
        ("Base NPV", dv01.get("base_npv")),
        (f"Bumped NPV (+{dv01.get('bump_bps', 1):.0f}bp parallel shift)", dv01.get("bumped_npv")),
        ("DV01 (NPV change)", dv01.get("dv01")),
    ]

    row = 3
    for label, value in rows:
        ws.cell(row=row, column=1, value=label).font = LABEL_FONT
        cell = ws.cell(row=row, column=2, value=value)
        cell.number_format = "0.0000"
        row += 1

    ws.cell(
        row=row + 1,
        column=1,
        value=(
            "Parallel shift only in this build - key-rate/bucketed durations (sensitivity to a "
            "single curve tenor in isolation) are not computed."
        ),
    ).alignment = WRAP
    ws.merge_cells(start_row=row + 1, start_column=1, end_row=row + 1, end_column=3)


def _build_documentation_sheet(wb, context):
    ws = wb.create_sheet("Documentation")
    for col, width in zip("ABCDE", (28, 28, 28, 28, 28)):
        ws.column_dimensions[col].width = width

    markdown = context.get("documentation") or ""
    row = 1

    for line in markdown.splitlines():
        stripped = line.strip()

        if not stripped:
            continue

        if set(stripped) <= {"*", "-"} and len(stripped) >= 3:
            for col in range(1, 6):
                ws.cell(row=row, column=col).border = THIN_BOTTOM
            row += 1
            continue

        if stripped.startswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if all(set(c) <= {"-", ":", " "} for c in cells):
                continue
            for col_offset, value in enumerate(cells[:5]):
                ws.cell(row=row, column=1 + col_offset, value=value)
            row += 1
            continue

        if stripped.startswith("###"):
            cell = ws.cell(row=row, column=1, value=stripped.lstrip("#").strip())
            cell.font = Font(bold=True, size=12)
            row += 1
            continue

        if stripped.startswith("##"):
            cell = ws.cell(row=row, column=1, value=stripped.lstrip("#").strip())
            cell.font = Font(bold=True, size=13)
            row += 1
            continue

        if stripped.startswith("#"):
            cell = ws.cell(row=row, column=1, value=stripped.lstrip("#").strip())
            cell.font = Font(bold=True, size=15)
            row += 1
            continue

        cell = ws.cell(row=row, column=1, value=stripped)
        cell.alignment = WRAP
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=5)
        ws.row_dimensions[row].height = max(15, 15 * (1 + len(stripped) // 100))
        row += 1


def _build_audit_sheet(wb, context):
    ws = wb.create_sheet("Audit Trail")
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 70

    ws["A1"] = "Audit Trail"
    ws["A1"].font = TITLE_FONT

    row = 3
    simple_fields = [
        ("Run ID", context.get("run_id")),
        ("Status", context.get("status")),
        ("Query", context.get("user_query")),
        ("Product", context.get("product")),
        ("Underlying", context.get("underlying")),
        ("Model", context.get("model")),
        ("Model Rationale", context.get("model_reason")),
        ("Workbook Generated At", datetime.now().isoformat()),
    ]

    for label, value in simple_fields:
        ws.cell(row=row, column=1, value=label).font = LABEL_FONT
        cell = ws.cell(row=row, column=2, value=value if value is not None else "")
        cell.alignment = WRAP
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Governance & Validation Status").font = SECTION_FONT
    ws.cell(row=row, column=1).fill = HEADER_FILL
    ws.cell(row=row, column=2).fill = HEADER_FILL
    row += 1

    max_pct_diff = _max_benchmark_pct_diff(context)
    irs = is_vanilla_irs(context.get("model"))
    governance_rows = [
        (
            "Model",
            "ModDoc Vanilla Fixed-vs-SOFR Interest Rate Swap Pricer"
            if irs
            else "ModDoc Vanilla Black-Scholes-Merton European Option Pricer",
        ),
        (
            "Independent benchmark",
            "QuantLib OvernightIndexedSwap vs. pricing/irs_closed_form.py (pure Python)"
            if irs
            else "QuantLib AnalyticEuropeanEngine vs. pricing/closed_form.py (pure Python)",
        ),
        ("Benchmark agreement", _format_pct(max_pct_diff)),
        ("Validation status", "Feasibility demonstration - NOT formally validated (e.g. SR 11-7 or equivalent), no independent MRM review, no market backtesting performed"),
        ("Recommended status", "Not suitable for production pricing decisions without further validation"),
    ]
    for label, value in governance_rows:
        ws.cell(row=row, column=1, value=label).font = LABEL_FONT
        cell = ws.cell(row=row, column=2, value=value)
        cell.alignment = WRAP
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Input Values").font = SECTION_FONT
    ws.cell(row=row, column=1).fill = HEADER_FILL
    ws.cell(row=row, column=2).fill = HEADER_FILL
    row += 1
    for symbol, value in (context.get("input_values") or {}).items():
        ws.cell(row=row, column=1, value=symbol)
        # openpyxl can't write list/dict cell values directly (e.g. IRS's
        # curve_points, a list of {tenor, rate} dicts) - stringify anything
        # that isn't a plain scalar.
        cell_value = value if isinstance(value, (int, float, str, bool)) or value is None else str(value)
        cell = ws.cell(row=row, column=2, value=cell_value)
        cell.alignment = WRAP
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Assumptions").font = SECTION_FONT
    ws.cell(row=row, column=1).fill = HEADER_FILL
    ws.cell(row=row, column=2).fill = HEADER_FILL
    row += 1
    for assumption in context.get("assumptions") or []:
        cell = ws.cell(row=row, column=1, value=assumption)
        cell.alignment = WRAP
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=2)
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Sources").font = SECTION_FONT
    ws.cell(row=row, column=1).fill = HEADER_FILL
    ws.cell(row=row, column=2).fill = HEADER_FILL
    row += 1
    for source in context.get("sources") or []:
        ws.cell(row=row, column=1, value=source.get("source"))
        if source.get("type") == "consensus":
            detail = f"Consensus, {source.get('citations', 0)} citations"
        else:
            detail = f"page {source.get('page')}"
        ws.cell(row=row, column=2, value=detail)
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Pipeline Audit Trail").font = SECTION_FONT
    ws.cell(row=row, column=1).fill = HEADER_FILL
    ws.cell(row=row, column=2).fill = HEADER_FILL
    row += 1
    for entry in context.get("audit_trail") or []:
        agent = entry.get("agent", "")
        details = ", ".join(f"{k}={v}" for k, v in entry.items() if k != "agent")
        ws.cell(row=row, column=1, value=agent)
        cell = ws.cell(row=row, column=2, value=details)
        cell.alignment = WRAP
        row += 1


def _max_benchmark_pct_diff(context):
    """Max % difference between QuantLib and the independent closed-form
    replica - used for the Governance section's benchmark-agreement
    summary. Branches on product type: Black-Scholes compares price and
    all Greeks against pricing/closed_form.py; IRS compares NPV and the
    fair/par rate against pricing/irs_closed_form.py.
    """

    if not context.get("pricing_supported"):
        return None

    pricing = context.get("pricing_result") or {}
    values = context.get("input_values") or {}

    def pct_diff(a, b):
        if a == 0:
            return abs(b - a) * 100
        return abs((b - a) / a) * 100

    if is_vanilla_irs(context.get("model")):
        try:
            cf = irs_closed_form_compute(
                float(values["notional"]),
                float(values["fixed_rate"]),
                bool(values["fixed_payer"]),
                values["curve_points"],
            )
        except (KeyError, ValueError, TypeError, IndexError):
            return None

        # Fair/par rate only, not NPV - a swap struck near par has an NPV
        # close to zero by design, which makes a %-of-NPV comparison
        # unstable (see agents/documentation_agent.py's IRS benchmark note).
        return pct_diff(pricing.get("fair_rate", 0), cf["par_rate"])

    greeks = pricing.get("greeks", {})

    try:
        cf = closed_form_compute(
            values.get("option_type", "call"),
            float(values["S"]),
            float(values["K"]),
            float(values["r"]),
            float(values.get("q", 0.0)),
            float(values["sigma"]),
            float(values["T"]),
        )
    except (KeyError, ValueError, TypeError):
        return None

    diffs = [pct_diff(pricing.get("price", 0), cf["price"])]
    diffs += [pct_diff(greeks.get(g, 0), cf[g]) for g in ("delta", "gamma", "vega", "theta", "rho")]

    return max(diffs)


def _format_pct(pct):
    if pct is None:
        return "N/A"

    return f"agree to within {pct:.8f}%"
