"""Conservative .xlsx inspection and isolated Excel recalculation."""
from __future__ import annotations
import gc
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from openpyxl import load_workbook
from openpyxl.formula.tokenizer import Tokenizer
from openpyxl.utils import get_column_letter
from pricing_engine import ADAPTERS, requirements
from workbook_specification import missing, numeric, DAY_COUNTS, EXERCISE_STYLES, PREMIUM_STYLES, SMOOTHINGS

ALLOWED_FUNCTIONS = frozenset('ABS ACOS AND ASIN ATAN AVERAGE CEILING COS COUNT COUNTA DATE DATEDIF DAY DAYS EXP FACT FLOOR IF IFERROR INDEX INT ISBLANK ISERROR ISNUMBER LEFT LEN LN LOG LOG10 LOOKUP MATCH MAX MID MIN MOD MONTH NORM.DIST NORM.S.DIST NORM.INV NORM.S.INV NOT OR PI POWER PRODUCT RIGHT ROUND ROUNDDOWN ROUNDUP ROW ROWS SIGN SIN SQRT SUM SUMIF SUMIFS SUMPRODUCT TAN TEXT TODAY TRUNC VALUE VLOOKUP XLOOKUP YEAR YEARFRAC'.split()) - {"TODAY"}
ALIASES = {
    "spot": ["spot", "spot price", "underlying price", "spot rate", "fx spot"], "strike": ["strike", "strike price", "strike rate"],
    "volatility": ["volatility", "sigma"], "risk_free_rate": ["risk free rate", "risk_free_rate", "r"],
    "dividend_yield": ["dividend yield", "dividend_yield", "q"], "option_type": ["option type", "put/call"],
    "valuation_date": ["valuation date", "as of date", "valuation_date"], "expiry_date": ["expiry date", "maturity date"],
    "delivery_date": ["delivery date"], "day_count": ["day count"], "currency": ["currency"],
    "forward": ["forward", "forward price", "futures price", "future price", "futures"], "discount_factor": ["discount factor"],
    "steps": ["steps", "number of steps", "time steps", "tree steps"],
    "exercise_style": ["exercise style", "exercise type", "exercise"],
    "premium_style": ["premium style", "margining", "settlement style"],
    "terminal_smoothing": ["terminal smoothing", "smoothing"],
    "domestic_discount_factor": ["domestic discount factor"], "foreign_discount_factor": ["foreign discount factor"],
    "domestic_rate": ["domestic rate", "domestic interest rate", "home interest rate"],
    "foreign_rate": ["foreign rate", "foreign interest rate"],
    "day_count_basis": ["day-count basis", "day count basis"],
    "quote_basis": ["quote basis", "quotation basis"],
}
ALLOWED_FUNCTIONS = ALLOWED_FUNCTIONS | {"LOWER", "UPPER", "TRIM", "COUNTIF", "COUNTIFS", "COUNTBLANK", "EDATE", "EOMONTH", "WORKDAY", "WORKDAY.INTL", "NETWORKDAYS", "NETWORKDAYS.INTL", "WEEKDAY"}
ALLOWED_FUNCTIONS = ALLOWED_FUNCTIONS | {"COLUMN", "COLUMNS"}
# TRUE() and FALSE() are Excel functions as well as literals, and a workbook
# last saved by LibreOffice writes every TRUE as TRUE(): NORM.S.DIST(d1,TRUE())
# was refused as an unsupported function and blocked a correct workbook.
ALLOWED_FUNCTIONS = ALLOWED_FUNCTIONS | {"TRUE", "FALSE"}
# These read where a reference IS, never what it holds: `=ROWS(A$6:A6)` in A6
# counts rows and Excel does not treat it as circular. A period counter built
# that way (the commonest one there is) had every one of its cells reported as
# a circular reference, which blocked a correct swap workbook outright.
REFERENCE_ONLY_FUNCTIONS = frozenset({"ROW", "ROWS", "COLUMN", "COLUMNS"})


def value_dependencies(tokens):
    """The references a formula reads the VALUE of.

    A range written directly as an argument of ROW, ROWS, COLUMN or COLUMNS is
    a position, not a value, so it is neither a dependency to trace nor an edge
    a cycle can run along. A range nested inside another function there
    (`ROWS(INDEX(A:A,B1):A5)`) is read by that inner function and is kept.
    """
    stack, found = [], []
    for token in tokens:
        if token.type == "FUNC" and token.subtype == "OPEN":
            stack.append(token.value[:-1].upper().removeprefix("_XLFN."))
        elif token.type == "PAREN" and token.subtype == "OPEN":
            stack.append(stack[-1] if stack else None)   # plain brackets change nothing
        elif token.type in ("FUNC", "PAREN") and token.subtype == "CLOSE":
            if stack: stack.pop()
        elif token.type == "OPERAND" and token.subtype == "RANGE":
            if not (stack and stack[-1] in REFERENCE_ONLY_FUNCTIONS): found.append(token.value)
    return found
# Open XML packages only. A macro-enabled workbook is accepted because its VBA
# can never run here (see inspect_workbook); the binary and legacy formats
# cannot be inspected without executing Excel on untrusted content.
WORKBOOK_SUFFIXES = (".xlsx", ".xlsm")
ALIASES.update({
    "settlement_date": ["settlement date"],
    "include_settlement_date_flows": ["include settlement date flows"],
    "unit": ["output unit", "unit"], "quotation_basis": ["quotation basis"],
    "sign_convention": ["sign convention"],
})
# A developer's own claimed result. Kept OUT of ALIASES: those keys drive the
# input label scan, and "value" offered as an input candidate would be wrong.
OUTPUT_ALIASES = {"declared_value": ["value", "price", "model value", "model price",
                                     "computed value", "calculated value", "declared value",
                                     "npv", "present value", "fair value", "premium", "result"]}
MAX_CASES = 500
# Bumped when inspection changes what it blocks or records, so a run inspected
# under older rules can offer to be checked again.
#   2: custom XML is a classified finding, not a blocker; cells calling a
#      function the framework cannot evaluate block only where a mapped output
#      reads them (see scope_unsupported).
#   3: a reference inside ROW/ROWS/COLUMN/COLUMNS is not a dependency, so a
#      period counter is no longer a circular reference; each formula cell
#      carries the value the file saved for it (`saved`), which is what lets a
#      formula-driven schedule or curve be read as the workbook built it.
#   4: a quotation read beside a bare "Unit" label must name one (a heading
#      such as "Model" beside a "Unit" heading is not the output's unit).
#   5: no column heading is read as a quotation under any label, across a
#      header row only a quotation the framework reads is, and an explicit
#      "Output unit" outranks a bare "Unit" heading elsewhere.
INSPECTION_VERSION = 5

# Custom XML parts are data stores Office and SharePoint keep beside the
# sheets. Nothing in them can compute, and no formula can read them; these
# namespaces say what a part is. Most specific first.
CUSTOM_XML_KINDS = (
    ("http://schemas.microsoft.com/office/2006/metadata/contenttype", "SharePoint content-type schema"),
    ("http://schemas.microsoft.com/office/2006/metadata/longproperties", "SharePoint long properties"),
    ("http://schemas.microsoft.com/office/2006/metadata/properties", "SharePoint document properties"),
    ("http://schemas.microsoft.com/sharepoint/v3/contenttype/forms", "SharePoint form templates"),
    ("http://schemas.microsoft.com/sharepoint/events", "SharePoint event-receiver list"),
    ("http://schemas.microsoft.com/office/2006/coverpageprops", "cover-page properties"),
    ("http://schemas.openxmlformats.org/officedocument/2006/bibliography", "bibliography sources"),
    ("http://schemas.microsoft.com/office/", "Office document metadata"),
    ("http://schemas.microsoft.com/sharepoint/", "SharePoint document metadata"),
)
_XML_ROOT = re.compile(r"<(?![?!/])([A-Za-z_][\w.-]*)(?::([A-Za-z_][\w.-]*))?(\s[^>]*)?/?>", re.S)


def _custom_xml_root(raw):
    """(local name, namespace) of an XML part's root element, read from its
    first start tag without parsing the document (no entity expansion)."""
    head = raw[:16384]
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = head.decode("utf-16", errors="ignore")
    else:
        text = head.decode("utf-8", errors="ignore")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    if "<!DOCTYPE" in text.upper(): return None, None
    match = _XML_ROOT.search(text)
    if not match: return None, None
    prefix, local = (match.group(1), match.group(2)) if match.group(2) else (None, match.group(1))
    attrs = match.group(3) or ""
    declared = re.search(r'xmlns%s\s*=\s*["\']([^"\']*)["\']' % (":" + re.escape(prefix) if prefix else ""), attrs)
    return local, declared.group(1) if declared else None


def describe_custom_xml(archive):
    """What each custom XML part in the package is. None when there are none."""
    parts = []
    for info in archive.infolist():
        name = info.filename
        if not re.fullmatch(r"customxml/item\d+\.xml", name.lower()): continue
        with archive.open(info) as handle:
            local, namespace = _custom_xml_root(handle.read(16384))
        kind = next((label for prefix, label in CUSTOM_XML_KINDS if (namespace or "").lower().startswith(prefix)), None)
        parts.append({"part": name, "root": local, "namespace": namespace,
                      "kind": kind or "unrecognised", "recognised": bool(kind)})
    names = [n.lower() for n in archive.namelist()]
    if not parts and not any("customxml/" in n for n in names): return None
    return {"parts": parts, "recognised": all(p["recognised"] for p in parts),
            # An XML map binds cells to elements of a schema. The mapped cells
            # hold the values saved in the file; nothing here re-imports them.
            "xml_maps": any(n == "xl/xmlmaps.xml" for n in names)}


_WHOLE_LINE = re.compile(r"^(?:'?[^!]+'?!)?\$?(?:[A-Z]{1,3}:\$?[A-Z]{1,3}|\d+:\$?\d+)$", re.I)


def _untraceable(inspection, closure):
    """References inside a traced closure the trace could not follow: whole
    columns or rows, names that are not plain ranges (local or formula names)."""
    formulas = {(f["sheet"], f["cell"]): f for f in inspection.get("formulas") or []}
    names = inspection.get("named_ranges") or {}
    found = []
    for key in closure:
        formula = formulas.get(key)
        if not formula: continue
        for reference in formula["dependencies"]:
            if _WHOLE_LINE.match(reference.replace("$", "")):
                found.append(f"{key[0]}!{key[1]} reads {reference}")
            elif not dependency_cells(reference, key[0], names) and reference not in names:
                found.append(f"{key[0]}!{key[1]} reads {reference}")
    return found


def scope_unsupported(inspection, outputs):
    """Which cells the framework cannot evaluate actually matter to `outputs`.

    A formula calling a VBA or add-in function evaluates to #NAME? with macros
    disabled. That stops a validation only if a mapped output reads the cell:
    27 Greek cells calling a macro do not touch a premium computed with
    NORM.DIST. So each mapped output's dependency closure is traced, and

    - an unsupported cell the value reads keeps blocking, as before;
    - another output (a Greek) that reads one is dropped from the mapping and
      reported as not validated, instead of failing the Excel recalculation;
    - every other unsupported cell is set aside as a finding.

    It fails closed: with no mapped value output, or a value trace that was cut
    short or met a reference it cannot follow, every such cell keeps blocking.
    """
    cells = inspection.get("unsupported_cells") or []
    result = {"blocking": [c["text"] for c in cells], "set_aside": [], "unvalidated": [], "scoped": False,
              "reason": None}
    if not cells: return result
    if not (outputs or {}).get("value"):
        result["reason"] = "No valuation output is mapped, so what it depends on is not established"
        return result
    unsupported = {(c["sheet"], c["cell"]): c for c in cells}
    closures = {}
    for measure, output in outputs.items():
        notes = []
        closure = trace_output(inspection, output, notes)
        lost = notes + _untraceable(inspection, closure)
        closures[measure] = (closure, lost)
    value_closure, value_lost = closures["value"]
    if value_lost:
        result["reason"] = "The valuation's dependencies could not be traced in full: " + "; ".join(value_lost[:3])
        return result
    reads = value_closure & unsupported.keys()
    if reads:
        result["blocking"] = [unsupported[k]["text"] for k in sorted(reads)]
        result["set_aside"] = [c for k, c in unsupported.items() if k not in reads]
        result["reason"] = "The valuation reads cells the framework cannot evaluate"
        return result
    for measure, (closure, lost) in closures.items():
        if measure == "value": continue
        hits = closure & unsupported.keys()
        if hits or lost:
            out = outputs[measure]
            why = (f"reads {len(hits)} cell(s) calling "
                   + ", ".join(sorted({f for k in hits for f in unsupported[k]["functions"]}) or ["an unsupported reference"])
                   if hits else "its dependencies could not be traced in full")
            result["unvalidated"].append({"measure": measure, "cell": f"{out['sheet']}!{out['cell']}", "reason": why})
    result.update(blocking=[], set_aside=list(unsupported.values()), scoped=True)
    return result


class ExcelUnavailable(RuntimeError):
    """The Excel environment failed, not the workbook: a rerunnable blocked
    check, never a verdict on the model's implementation."""


class NotWritable(ValueError):
    """A scenario changes something the workbook cannot be given faithfully:
    an input its own formulas compute, one it holds in another form, a
    convention no cell states, or a choice whose spelling it does not show.
    The scenario is then not run in the workbook, and the reason is said."""


class WorkbookNoValue(ValueError):
    """The workbook recalculated but its value cell holds an Excel error or
    no number: the workbook could not calculate the case. At a limit of the
    model (no time left, no volatility) that is reported as such, not as a
    wrong price; anywhere else it is a failure."""
MAX_HEADER_SCAN_ROWS = 200
MAX_EVIDENCE_CELLS = 1200
MAX_EVIDENCE_CHARS = 140000
# A formula shape repeated this often is sent once, with a few example cells,
# rather than cell by cell. A fifty-step lattice is one shape copied 1,300
# times, and sending every copy spent an agent's whole budget on reading.
REPEAT_THRESHOLD = 8
REPEAT_EXAMPLES = 3
_CELL_PART = re.compile(r"(\$?)([A-Za-z]{1,3})(\$?)(\d+)")


def _relative(reference, row, col):
    """A1 references as R1C1 relative to the formula's own cell; absolute
    parts stay absolute, sheet prefixes and names are kept as written."""
    from openpyxl.utils.cell import column_index_from_string
    sheet, bang, body = reference.rpartition("!")
    def one(part):
        match = _CELL_PART.fullmatch(part)
        if not match: return part
        r, c = int(match[4]), column_index_from_string(match[2].upper())
        return (f"R{r}" if match[3] else f"R[{r - row}]") + (f"C{c}" if match[1] else f"C[{c - col}]")
    return sheet + bang + ":".join(one(p) for p in body.split(":"))


def formula_pattern(formula, row, col):
    """The shape of a formula: references relative to its cell, numbers as #.
    Two cells with one pattern compute the same thing in the same place."""
    try:
        tokens = Tokenizer(formula).items
    except Exception:
        return formula
    parts = []
    for token in tokens:
        if token.type == "OPERAND" and token.subtype == "RANGE": parts.append(_relative(token.value, row, col))
        elif token.type == "OPERAND" and token.subtype == "NUMBER": parts.append("#")
        else: parts.append(token.value)
    return "=" + "".join(parts)


# A sheet no formula reads is listed only by its first rows once it is this
# large: 9,000 cells of market data ahead of the pricer spent a whole agent
# budget on reading, and the model sheet never reached the agent.
UNREFERENCED_MIN_CELLS = 200
UNREFERENCED_SAMPLE_CELLS = 60
# Rows of a detected case table listed cell by cell; the `case_tables` entry
# carries every row. Two hundred trades read in full cost 90% of the budget.
CASE_ROWS_LISTED_FIRST, CASE_ROWS_LISTED_LAST = 5, 1


def sheets_read_by_formulas(formulas, named_ranges):
    """Every sheet a formula sits on or reads, directly or through a name."""
    sheets = {f["sheet"] for f in formulas}
    names = {n.lower(): d for n, d in named_ranges.items()}  # Excel names ignore case
    for formula in formulas:
        for reference in formula["dependencies"]:
            if "!" in reference:
                sheets.add(reference.rsplit("!", 1)[0].strip("'").replace("''", "'"))
            elif reference.lower() in names:
                sheets.update(d["sheet"] for d in names[reference.lower()])
    return sheets


def evidence_order(kept, formulas, named_ranges):
    """When not everything fits, the model goes first: cells on sheets holding
    formulas, then sheets those formulas read, then the rest. Stable within
    each group, so the agent still reads each sheet top to bottom."""
    formula_sheets = {f["sheet"] for f in formulas}
    read = sheets_read_by_formulas(formulas, named_ranges)
    rank = lambda sheet: 0 if sheet in formula_sheets else 1 if sheet in read else 2
    return sorted(kept, key=lambda item: rank(item[0]["sheet"]))


def blank_entry(cell):
    """An empty cell a reader would point at: the value slot beside an input
    label, or a case-table cell with no value. Listed so the gap can be cited;
    a case table with a row missing its volatility lost its whole
    identification when the agent cited the empty cell as the reason."""
    return {"sheet": cell.parent.title, "cell": cell.coordinate, "value": None,
            "type": "blank", "number_format": cell.number_format}


def summarise_unreferenced(gathered, read):
    """Keep a large sheet that no formula reads as a sample and a count."""
    counts = {}
    for entry, *_ in gathered: counts[entry["sheet"]] = counts.get(entry["sheet"], 0) + 1
    quiet = {s for s, n in counts.items() if s not in read and n > UNREFERENCED_MIN_CELLS}
    kept, summaries = [], {}
    for item in gathered:
        entry, _, row, col = item
        if entry["sheet"] not in quiet:
            kept.append(item); continue
        info = summaries.setdefault(entry["sheet"], {"sheet": entry["sheet"], "cells": counts[entry["sheet"]],
                                                     "listed": 0, "rows": [row, row], "columns": [col, col]})
        info["rows"] = [min(info["rows"][0], row), max(info["rows"][1], row)]
        info["columns"] = [min(info["columns"][0], col), max(info["columns"][1], col)]
        if info["listed"] < UNREFERENCED_SAMPLE_CELLS:
            info["listed"] += 1; kept.append(item)
    for info in summaries.values():
        (r0, r1), (c0, c1) = info.pop("rows"), info.pop("columns")
        info["range"] = f"{get_column_letter(c0)}{r0}:{get_column_letter(c1)}{r1}"
        info["note"] = "No formula in the workbook reads this sheet; only its first cells are listed."
    return kept, list(summaries.values())


def summarise_case_rows(gathered, case_tables):
    """List a case table's first and last rows cell by cell; the rest are
    described by the `case_tables` entry, which the agent also receives."""
    hidden, summaries = {}, []
    for table in case_tables:
        rows = [r["row"] for r in table.get("rows", [])]
        if len(rows) <= CASE_ROWS_LISTED_FIRST + CASE_ROWS_LISTED_LAST: continue
        listed = set(rows[:CASE_ROWS_LISTED_FIRST] + rows[-CASE_ROWS_LISTED_LAST:])
        letters = (set(table["columns"].values()) | {table.get("declared_column")} | set(table.get("duplicate_declared", []))
                   | set(table.get("computed_columns", [])) | {u["column"] for u in table.get("unmapped_columns", [])})
        hidden[table["sheet"]] = hidden.get(table["sheet"], set()) | {(r, c) for r in rows if r not in listed for c in letters if c}
        columns = sorted((c for c in letters if c), key=lambda c: (len(c), c))
        summaries.append({"sheet": table["sheet"], "header_row": table["header_row"], "rows": len(rows),
                          "range": f"{columns[0]}{rows[0]}:{columns[-1]}{rows[-1]}",
                          "rows_listed": sorted(listed),
                          "note": "Every row has the same columns; only these rows are listed cell by cell."})
    if not hidden: return gathered, []
    kept = [item for item in gathered
            if (item[2], get_column_letter(item[3])) not in hidden.get(item[0]["sheet"], set()) or item[0]["type"] == "f"]
    return kept, summaries


def compact_evidence(gathered):
    """Keep every stored value and every distinct formula; send a repeated
    formula shape once, with its count, range and a few example cells.

    `gathered` is [(entry, clipped, row, col)]. Returns the kept
    (entry, clipped) pairs, the shape summaries and how many were summarised.
    Nothing is dropped from the formula list the tracer walks - only from what
    the agent is asked to read.
    """
    shapes = {}
    for index, (entry, _, row, col) in enumerate(gathered):
        if entry["type"] == "f" and isinstance(entry["value"], str):
            shapes.setdefault((entry["sheet"], formula_pattern(entry["value"], row, col)), []).append(index)
    drop, repeated = set(), []
    for (sheet, pattern), indices in shapes.items():
        if len(indices) < REPEAT_THRESHOLD: continue
        examples = indices[:REPEAT_EXAMPLES - 1] + indices[-1:]
        drop.update(set(indices) - set(examples))
        rows = [gathered[i][2] for i in indices]
        cols = [gathered[i][3] for i in indices]
        summary = {"sheet": sheet, "pattern": pattern[:600], "count": len(indices),
                   "range": f"{get_column_letter(min(cols))}{min(rows)}:{get_column_letter(max(cols))}{max(rows)}",
                   "examples": [gathered[i][0]["cell"] for i in examples]}
        # What the cells nobody lists actually hold. A schedule column sized
        # for forty periods holds ten dates and thirty blanks; without this the
        # reader of the summary cannot tell where the data stops.
        held = [(gathered[i][0]["cell"], gathered[i][0].get("saved")) for i in indices]
        filled = [(cell, value) for cell, value in held if value is not None]
        if filled:
            summary["saved_values"] = {"non_blank": len(filled), "blank": len(held) - len(filled),
                                       "first": {"cell": filled[0][0], "value": filled[0][1]},
                                       "last": {"cell": filled[-1][0], "value": filled[-1][1]}}
        repeated.append(summary)
    kept = [(entry, clipped) for i, (entry, clipped, _, _) in enumerate(gathered) if i not in drop]
    return kept, repeated, len(drop)


def normalise(text):
    """The one spelling rule, shared by the label scan and the header scan."""
    return str(text).strip().lower().replace("_", " ")


ALIAS_INDEX = {normalise(a): p for p, aliases in ALIASES.items() for a in aliases}
OUTPUT_INDEX = {normalise(a): "declared_value" for a in OUTPUT_ALIASES["declared_value"]}


def _cell_value(cell):
    value = cell.value
    if value is None: return None
    if hasattr(value, "isoformat"): return value.isoformat()[:10]
    if isinstance(value, str) and not value.strip(): return None
    return value


def detect_case_tables(workbook):
    """Header rows that name several model inputs and at least one output.

    A developer submitting test cases writes them as a table: one row per case,
    a column per parameter, and a column holding the result they claim. Finding
    that is what lets the framework price each of their cases rather than one
    scalar trade read off a label.
    """
    tables = []
    for sheet in workbook:
        for row in sheet.iter_rows(min_row=1, max_row=min(sheet.max_row, MAX_HEADER_SCAN_ROWS)):
            columns, declared, unmapped = {}, [], []
            for cell in row:
                if not isinstance(cell.value, str) or not cell.value.strip(): continue
                key = normalise(cell.value)
                if key in ALIAS_INDEX: columns.setdefault(ALIAS_INDEX[key], []).append(cell.column_letter)
                elif key in OUTPUT_INDEX: declared.append(cell.column_letter)
                else: unmapped.append({"column": cell.column_letter, "header": cell.value.strip()})
            # Two named inputs and a result is a table; either alone is a caption.
            if len(columns) < 2 or not declared: continue
            header_row = row[0].row
            # A result column of live formulas is the workbook computing each
            # case, not the developer's claim about it. Headed "Model value"
            # beside a stored "Declared value", it was taken for a second
            # declared column and every row was refused as not a number.
            computed = [c for c in declared if sheet[f"{c}{header_row + 1}"].data_type == "f"]
            declared = [c for c in declared if c not in computed]
            if not declared: continue
            table = {"sheet": sheet.title, "header_row": header_row,
                     "columns": {p: c[0] for p, c in sorted(columns.items())},
                     "duplicate_columns": sorted(p for p, c in columns.items() if len(c) > 1),
                     "declared_column": declared[0], "duplicate_declared": declared[1:],
                     "computed_columns": computed,
                     "unmapped_columns": unmapped, "rows": [], "blockers": []}
            watched = list(table["columns"].values()) + [table["declared_column"]]
            for data in sheet.iter_rows(min_row=header_row + 1, max_row=sheet.max_row):
                number = data[0].row
                present = {c: _cell_value(sheet[f"{c}{number}"]) for c in watched}
                # A wholly empty row ends the table. A partly empty one is a case
                # that cannot run, named as such - ending there would silently
                # drop every case below it.
                if all(v is None for v in present.values()): break
                if len(table["rows"]) >= MAX_CASES:
                    table["blockers"].append(f"Case table exceeds {MAX_CASES} rows; split the submission")
                    break
                values, blockers = {}, []
                for parameter, column in table["columns"].items():
                    if present[column] is None: blockers.append(f"{sheet.title} row {number}: no value for {parameter}")
                    else: values[parameter] = present[column]
                claimed = present[table["declared_column"]]
                if claimed is None: blockers.append(f"{sheet.title} row {number}: no declared output")
                elif isinstance(claimed, bool) or not isinstance(claimed, (int, float)):
                    blockers.append(f"{sheet.title} row {number}: declared output is not a number")
                    claimed = None
                table["rows"].append({"row": number, "label": f"{sheet.title} row {number}",
                                      "values": values, "declared": claimed, "blockers": blockers})
            if table["rows"]: table["first_row"], table["last_row"] = table["rows"][0]["row"], table["rows"][-1]["row"]
            else: table["blockers"].append(f"Case table at {sheet.title} row {header_row} has no data rows")
            tables.append(table)
    return tables


def _reference_key(reference, sheet):
    """Resolve a scalar formula reference without evaluating workbook code."""
    if "!" in reference:
        sheet, reference = reference.rsplit("!", 1)
        sheet = sheet.strip("'").replace("''", "'")
    reference = reference.replace("$", "").upper()
    return (sheet, reference) if re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]*", reference) else None


# A label that is as often a column heading as a label for one value: what
# stands beside it is taken as a quotation only when it names a currency or a
# scale of one (a rate's "Unit | %" is not the output's unit).
HEADING_LABELS = frozenset({'unit', 'units'})
# Words that head a column, never a quotation: under any label, the next
# heading in a header row ("Measure | Output unit | Value | Comment").
HEADING_WORDS = frozenset({
    'value', 'values', 'model', 'notes', 'note', 'formula', 'formulas', 'comment', 'comments', 'source', 'sources',
    'description', 'result', 'results', 'notional', 'input', 'inputs', 'output', 'outputs', 'parameter', 'parameters',
    'remarks', 'remark', 'field', 'item', 'name', 'type', 'label', 'measure', 'cell', 'reference', 'check', 'status',
    'leg', 'legs', 'date', 'dates', 'rate', 'rates', 'quantity', 'details', 'explanation', 'calculation', 'test',
    'unit', 'units', 'basis', 'sign', 'market value', 'output unit', 'sign convention', 'quotation basis', 'quotation'})


def quotation_text(parameter, value, label=None):
    """Is this the workbook's statement of how its output is quoted? Under an
    explicit label ("Output unit", "Sign convention") any short text but a
    column heading; beside a bare "Unit" heading only a currency or a scale
    of one; a swap's position text as its sign."""
    from workbook_conventions import SCALES, _measure_key, measure_spelling
    from workbook_specification import position_sides
    if not isinstance(value, str) or not value.strip() or len(value) >= 60: return False
    spelled = measure_spelling(parameter, value)
    if str(label or '').strip().lower() in HEADING_LABELS:
        return parameter == 'unit' and spelled is not None and (spelled in SCALES or bool(re.fullmatch(r'[A-Z]{3}(?:_[a-z]+)?', spelled)))
    if spelled is not None or parameter == 'sign_convention' and position_sides(value): return True
    return _measure_key(value) not in HEADING_WORDS


def named_quotation(parameter, value):
    """Does the text name a quotation the framework reads?"""
    from workbook_conventions import measure_spelling
    from workbook_specification import position_sides
    return (measure_spelling(parameter, value) is not None
            or parameter == 'sign_convention' and bool(position_sides(value)))


def header_row(sheet, row):
    """Four or more text cells and no number, date or formula: a row of headings."""
    texts, other = 0, 0
    for cell in sheet[row]:
        if cell.value is None: continue
        if cell.data_type == 's' and isinstance(cell.value, str): texts += 1
        else: other += 1
    return texts >= 4 and other == 0


def plausible_input(parameter, value, label=None):
    """Exclude headings, prose and missing markers without converting unknown conventions."""
    if missing(value): return False
    if parameter.endswith('_date'):
        from datetime import date
        try: date.fromisoformat(value); return True
        except (TypeError, ValueError): return False
    if parameter == 'day_count':
        # Any usual spelling of a registered convention ("ACT/365", "30/360").
        from workbook_specification import canonical_choice
        return canonical_choice('day_count', value) in DAY_COUNTS or type(value) is int and value in (360, 365)
    if parameter == 'currency': return isinstance(value, str) and bool(re.fullmatch(r'[A-Z]{3}', value))
    if parameter == 'option_type': return isinstance(value, str) and value.lower() in ('call', 'put')
    choices = {'exercise_style': EXERCISE_STYLES, 'premium_style': PREMIUM_STYLES, 'terminal_smoothing': SMOOTHINGS}.get(parameter)
    if choices: return isinstance(value, str) and value.strip().lower() in choices
    if parameter == 'steps': return numeric(value) and float(value).is_integer()
    if parameter == 'include_settlement_date_flows': return type(value) is bool
    if parameter in ('quotation_basis', 'sign_convention', 'unit'):
        # Beside a bare "Unit" heading stands the next heading ("Model"); under
        # an explicit label the text is the workbook's statement, kept as
        # written even where the framework cannot read it (quotation_text).
        return quotation_text(parameter, value, label)
    if parameter == 'quote_basis': return isinstance(value, str) and len(value) < 60
    return numeric(value)


def dependency_cells(reference, sheet, named_ranges=None, dropped=None):
    """Resolve bounded ranges/names as well as scalar references for provenance tracing."""
    from openpyxl.utils.cell import range_boundaries, get_column_letter
    if reference in (named_ranges or {}):
        result = []
        for item in named_ranges[reference]: result += dependency_cells(item['range'], item['sheet'], dropped=dropped)
        return result
    if '!' in reference:
        sheet, reference = reference.rsplit('!', 1)
        sheet = sheet.strip("'").replace("''", "'")
    reference = reference.replace('$', '').upper()
    if not re.fullmatch(r'[A-Z]{1,3}[1-9]\d*(?::[A-Z]{1,3}[1-9]\d*)?', reference): return []
    left, top, right, bottom = range_boundaries(reference)
    if (right-left+1)*(bottom-top+1) > 10000:
        if dropped is not None: dropped.append(f'{sheet}!{reference}')
        return []
    return [(sheet, f'{get_column_letter(c)}{r}') for r in range(top,bottom+1) for c in range(left,right+1)]


def trace_output(inspection, output, notes=None):
    """Walk the output's dependency closure. Limits that CUT the walk are not
    silent: `notes`, when given, records exactly what provenance was lost."""
    formulas = {(f['sheet'], f['cell']): f for f in inspection['formulas']}
    pending, visited = [(output['sheet'], output['cell'])], set()
    dropped = [] if notes is not None else None
    while pending:
        if len(visited) >= 20000:
            if notes is not None:
                notes.append('Output dependency trace stopped at 20000 cells; provenance beyond that point is not established')
            break
        key = pending.pop()
        if key in visited: continue
        visited.add(key)
        formula = formulas.get(key)
        if formula:
            for reference in formula['dependencies']:
                pending.extend(dependency_cells(reference, key[0], inspection.get('named_ranges'), dropped))
    if dropped:
        shown = sorted(set(dropped))[:5]
        notes.append('Dependency ranges above 10000 cells were not traced: ' + ', '.join(shown)
                     + ('' if len(set(dropped)) <= 5 else f' and {len(set(dropped))-5} more'))
    return visited


def detect_cycles(formulas, named_ranges, budget=50000, report=5):
    """Static circular-reference detection over the formula dependency graph.

    Excel with DisplayAlerts off resolves a cycle to whatever iteration left
    behind, and that number passes every downstream numeric check - so a cycle
    must be found here, before anything trusts a recalculated value.
    """
    keys = {(f['sheet'], f['cell']) for f in formulas}
    graph = {}
    for f in formulas:
        edges = []
        for reference in f['dependencies']:
            edges += [k for k in dependency_cells(reference, f['sheet'], named_ranges) if k in keys]
        graph[(f['sheet'], f['cell'])] = edges
    color, cycles, seen = {}, [], set()
    for start in graph:
        if start in color or len(cycles) >= report: continue
        stack, path = [(start, iter(graph[start]))], [start]
        color[start] = 'active'
        while stack:
            node, edges = stack[-1]
            advanced = False
            for child in edges:
                budget -= 1
                if budget <= 0: return cycles
                if color.get(child) == 'active':
                    loop = path[path.index(child):] + [child]
                    # One finding per loop, and never more than `report`: a
                    # cell that named itself twice was reported twice, and the
                    # cap was only checked between starting cells.
                    if frozenset(loop) not in seen and len(cycles) < report:
                        seen.add(frozenset(loop))
                        cycles.append(loop)
                elif child not in color:
                    color[child] = 'active'
                    path.append(child)
                    stack.append((child, iter(graph[child])))
                    advanced = True
                    break
            if not advanced:
                stack.pop()
                color[node] = 'done'
                if path and path[-1] == node: path.pop()
    return cycles


def infer_option_model(formulas, inputs, axis):
    """Model identity uses distinguishing inputs; execution metadata is separate.

    FX rate labels must actually feed a connected normal/log pricing expression.
    The evidence is retained so the UI can explain the inference. This identifies
    the intended model family, not the correctness of the implementation.
    """
    available = set(inputs) | axis
    text = " ".join(f["formula"].upper() for f in formulas)
    if not ("NORM" in text and "LN(" in text): return [], []
    signatures = {
        "black_scholes_merton": {"spot", "strike", "volatility", "risk_free_rate", "dividend_yield"},
        "black_forward": {"forward", "strike", "volatility", "discount_factor"},
        "garman_kohlhagen": {"spot", "strike", "volatility", "domestic_discount_factor", "foreign_discount_factor"},
    }
    candidates = [a for a, keys in signatures.items() if keys <= available]
    evidence = []
    rate_keys = {"spot", "strike", "volatility", "domestic_rate", "foreign_rate"}
    if rate_keys <= set(inputs) and all(len(inputs[k]) == 1 for k in rate_keys):
        required_cells = {(inputs[k][0]["sheet"], inputs[k][0]["cell"]) for k in rate_keys}
        by_cell = {(f["sheet"], f["cell"]): f for f in formulas}
        for formula in formulas:
            if "NORM" not in formula["formula"].upper(): continue
            pending, visited, expressions = [(formula["sheet"], formula["cell"])], set(), []
            while pending and len(visited) < 4096:
                key = pending.pop()
                if key is None or key in visited: continue
                visited.add(key)
                if key in by_cell:
                    node = by_cell[key]
                    expressions.append(node["formula"].upper())
                    pending.extend(_reference_key(r, node["sheet"]) for r in node["dependencies"])
            connected = " ".join(expressions)
            if required_cells <= visited and "LN(" in connected and "EXP(" in connected:
                if "garman_kohlhagen" not in candidates: candidates.append("garman_kohlhagen")
                evidence.append(f"{formula['sheet']}!{formula['cell']}: normal-CDF/log option expression depends on spot, strike, volatility and separate domestic/foreign rates")
    if candidates and not evidence:
        evidence.append("Normal-CDF/log option formulas and distinguishing labelled model inputs")
    return candidates, evidence


def infer_fx_conventions(formulas, inputs):
    """Recognise explicit rate discounting and Actual/N time arithmetic.

    Match expressions after substituting labelled cells, never filenames, cell
    positions, or example values. Unrecognised conventions remain unresolved.
    Derived entries deliberately have no writable cell mapping.
    """
    symbols = {(v[0]["sheet"], v[0]["cell"]): k.upper() for k, v in inputs.items() if len(v) == 1}
    def expression(formula):
        parts = []
        for token in Tokenizer(formula["formula"]).items:
            if token.type == "WSPACE": continue
            if token.type == "OPERAND" and token.subtype == "RANGE":
                key = _reference_key(token.value, formula["sheet"])
                parts.append(symbols.get(key, token.value.replace("$", "").upper()))
            else: parts.append(token.value.upper().replace("_XLFN.", ""))
        return "".join(parts)
    times = []
    for formula in formulas:
        if expression(formula) == "(EXPIRY_DATE-VALUATION_DATE)/DAY_COUNT_BASIS":
            times.append(formula)
            symbols[(formula["sheet"], formula["cell"])] = "TIME_TO_EXPIRY"
    if not times: return {}, []
    discounted = [f for f in formulas if all(s in expression(f) for s in (
        "EXP(-DOMESTIC_RATE*TIME_TO_EXPIRY)", "EXP(-FOREIGN_RATE*TIME_TO_EXPIRY)", "NORM.S.DIST("))]
    if not discounted: return {}, []
    derived, evidence = {}, []
    def add(key, value, reason):
        if key not in inputs:
            derived[key] = {"value": value, "derived": True, "reason": reason}
            evidence.append(reason)
    basis = inputs.get("day_count_basis", [])
    if len(basis) == 1 and basis[0]["value"] in (360, 365):
        add("day_count", {360: "Actual360", 365: "Actual365Fixed"}[basis[0]["value"]],
            f"{times[0]['sheet']}!{times[0]['cell']}: actual date difference divided by {basis[0]['value']}")
    expiry = inputs.get("expiry_date", [])
    if len(expiry) == 1:
        add("delivery_date", expiry[0]["value"],
            f"{discounted[0]['sheet']}!{discounted[0]['cell']}: both currency legs discounted to expiry")
    add("rate_compounding", "continuous", "Domestic and foreign rates enter exponential discount factors EXP(-rate*time)")
    return derived, evidence


def inspect_workbook(path, *, evidence_limit=None, evidence_chars_limit=None):
    evidence_limit = MAX_EVIDENCE_CELLS if evidence_limit is None else evidence_limit
    evidence_chars_limit = MAX_EVIDENCE_CHARS if evidence_chars_limit is None else evidence_chars_limit
    path = Path(path)
    if path.suffix.lower() not in WORKBOOK_SUFFIXES: raise ValueError("Only formula-based .xlsx or .xlsm workbooks are supported")
    if path.stat().st_size > 50*1024*1024: raise ValueError("Workbook exceeds 50 MB")
    # An encrypted .xlsx is an OLE compound file, not a zip: BadZipFile here
    # is a submission fault the uploader can act on, never a server fault.
    try:
        with zipfile.ZipFile(path) as archive:
            names = [n.lower() for n in archive.namelist()]
            if sum(i.file_size for i in archive.infolist()) > 200*1024*1024: raise ValueError("Expanded workbook exceeds limit")
            # A VBA project is accepted and never executed: every Excel
            # recalculation runs under AutomationSecurity=3, so no macro,
            # event or user-defined function can run, and a formula that
            # calls one is blocked below by its unknown name. The project is
            # recorded so the report and the reviewer see it. Excel 4.0 macro
            # sheets stay refused: they are formula cells, not a project.
            vba = [i for i in archive.infolist() if "vbaproject" in i.filename.lower()]
            macro_project = {"part": vba[0].filename, "bytes": vba[0].file_size} if vba else None
            custom_xml = describe_custom_xml(archive)
        if any(any(x in n for x in ("externallinks/", "connections.xml", "macrosheets/",
                                    "embeddings/", "activex", "customui", "querytables/", ".xlbin")) for n in names):
            raise ValueError("Excel 4.0 macro sheets, ActiveX, custom UI, query tables, embedded objects, external links and connections are unsupported")
        wb = load_workbook(path, data_only=False, keep_links=False)
    except ValueError: raise
    except Exception as exc:
        raise ValueError("Not a readable .xlsx or .xlsm workbook (corrupt, password-protected, or not an xlsx)") from exc
    # The same file read a second time for what each formula last evaluated
    # to. These are the values the file SAVED, not a recalculation: they are
    # how a formula-driven schedule, curve or term is read as the workbook
    # built it, they are labelled `saved` wherever they travel, and the native
    # Excel recalculation confirms the ones that were priced from. A workbook
    # nothing ever calculated (written by a script) has none.
    try:
        saved_book = load_workbook(path, data_only=True, keep_links=False)
    except Exception:
        saved_book = None
    def saved_value(sheet_title, coordinate):
        """(value, error) the file saved for a formula cell."""
        if saved_book is None or sheet_title not in saved_book.sheetnames: return None, None
        cell = saved_book[sheet_title][coordinate]
        if cell.data_type == "e": return None, str(cell.value)
        return _cell_value(cell), None
    formulas, blocked, inputs, unsupported_cells = [], [], {}, []
    # A pivot cache can feed GETPIVOTDATA and refresh tables, so it is held
    # for review. Custom XML cannot feed anything: it is described instead
    # (`custom_xml`), and validation records what it is.
    if any("pivotcache" in n for n in names):
        blocked.append("Workbook carries pivot-cache content; inert under AutomationSecurity=3 but requires review")
    evidence_cells, evidence_chars, omitted_cells = [], 0, 0
    evidence_truncated = False
    gathered = []
    try:
        named_ranges = {}
        for name, definition in wb.defined_names.items():
            if definition.type == 'RANGE':
                named_ranges[name] = [{'sheet': s, 'range': r.replace('$','')} for s,r in definition.destinations]
        for sheet in wb:
            if sheet.max_row * sheet.max_column > 1_000_000: raise ValueError("Worksheet is too large to inspect safely")
        # Detected first, because the label scan below reads the cell to the
        # RIGHT of every label it recognises. Over a header row that makes
        # `spot price | strike price` yield spot="strike price" - a second hit
        # for spot, which is ambiguity, which is permanent needs_review on
        # every correctly formed case table. The table's own region is its own.
        case_tables = detect_case_tables(wb)
        claimed = {(t["sheet"], r) for t in case_tables
                   for r in range(t["header_row"], t.get("last_row", t["header_row"]) + 1)}
        blanks = {}
        for table in case_tables:
            letters = set(table["columns"].values()) | ({table["declared_column"]} if table.get("declared_column") else set())
            for case in table.get("rows", []):
                for letter in letters:
                    cell = wb[table["sheet"]][f"{letter}{case['row']}"]
                    if cell.value is None: blanks[(cell.parent.title, cell.coordinate)] = cell
        for sheet in wb:
            for row in sheet:
                for cell in row:
                    if cell.value is not None:
                        value = _cell_value(cell)
                        clipped = isinstance(value, str) and len(value) > 2000
                        entry = {"sheet": sheet.title, "cell": cell.coordinate,
                                 "value": value[:2000] if clipped else value,
                                 "type": cell.data_type, "number_format": cell.number_format}
                        if cell.data_type == "f":
                            saved, saved_error = saved_value(sheet.title, cell.coordinate)
                            if isinstance(saved, str): saved = saved[:2000]
                            if saved is not None: entry["saved"] = saved
                            elif saved_error: entry["saved_error"] = saved_error
                        gathered.append((entry, clipped, cell.row, cell.column))
                    if (sheet.title, cell.row) in claimed and cell.data_type != "f": continue
                    value = cell.value
                    if cell.data_type == "f":
                        if not isinstance(value, str): raise ValueError("Array/data-table formulas require manual conversion")
                        tokens = Tokenizer(value).items
                        functions = [t.value[:-1].upper().removeprefix("_XLFN.") for t in tokens if t.type == "FUNC" and t.subtype == "OPEN"]
                        dependencies = value_dependencies(tokens)
                        unknown = set(functions) - ALLOWED_FUNCTIONS
                        if unknown or any("[" in ref or "|" in ref for ref in dependencies):
                            text = f"{sheet.title}!{cell.coordinate}: unsupported {sorted(unknown) or 'external/structured reference'}"
                            blocked.append(text)
                            # Blocking until identification maps the outputs;
                            # `scope_unsupported` then keeps only what they read.
                            unsupported_cells.append({"sheet": sheet.title, "cell": cell.coordinate,
                                                      "functions": sorted(unknown), "text": text})
                        record = {"sheet": sheet.title, "cell": cell.coordinate, "formula": value, "dependencies": dependencies}
                        saved, saved_error = saved_value(sheet.title, cell.coordinate)
                        if saved is not None: record["saved"] = saved
                        elif saved_error: record["saved_error"] = saved_error
                        formulas.append(record)
                    elif isinstance(value, str):
                        key = value.strip().lower().replace("_", " ")
                        for parameter, aliases in ALIASES.items():
                            if key in [a.replace("_", " ") for a in aliases]:
                                next_col = cell.column + 1
                                for merged in sheet.merged_cells.ranges:
                                    if cell.coordinate in merged: next_col = merged.max_col + 1; break
                                neighbour = sheet.cell(cell.row, next_col)
                                # Direct linked summaries share their original source; equal hardcodes do not.
                                seen = set()
                                while neighbour.data_type == 'f' and (neighbour.parent.title, neighbour.coordinate) not in seen:
                                    seen.add((neighbour.parent.title, neighbour.coordinate))
                                    ref = _reference_key(neighbour.value[1:], neighbour.parent.title)
                                    if not ref or ref[0] not in wb.sheetnames: break
                                    neighbour = wb[ref[0]][ref[1]]
                                # Only the leftmost entry on its row is an input
                                # label with a slot. `Unit | currency` reads
                                # "currency" as a label too, and a header row
                                # `Year | Discount factor` names a column; the
                                # empty cell beside either is no missing input.
                                if neighbour.value is None and all(
                                        sheet.cell(cell.row, j).value is None for j in range(1, cell.column)):
                                    blanks[(neighbour.parent.title, neighbour.coordinate)] = neighbour
                                value = _cell_value(neighbour)
                                # Across a header row ("Measure | Output unit | Value | Comment")
                                # only a quotation the framework reads is a quotation; the
                                # next heading is not ("Sign convention | Short | Source | term sheet" is).
                                if (parameter in ('unit', 'quotation_basis', 'sign_convention') and header_row(sheet, cell.row)
                                        and not named_quotation(parameter, value)): continue
                                if neighbour.data_type != 'f' and plausible_input(parameter, value, key):
                                    candidate = {"sheet": neighbour.parent.title, "cell": neighbour.coordinate,
                                                 "value": value, "scale": 1, "number_format": neighbour.number_format,
                                                 **({"label": key} if parameter in ('unit', 'quotation_basis', 'sign_convention') else {})}
                                    bucket = inputs.setdefault(parameter, [])
                                    if not any((v['sheet'],v['cell']) == (candidate['sheet'],candidate['cell']) for v in bucket): bucket.append(candidate)
        # Summaries before the size limits: a sheet no formula reads, the
        # middle rows of a case table and repeated formula shapes are what
        # crowded the model itself out of the evidence.
        listed = {(entry["sheet"], entry["cell"]) for entry, *_ in gathered}
        extra = [(blank_entry(c), False, c.row, c.column) for k, c in blanks.items() if k not in listed]
        if extra:
            position = {s.title: i for i, s in enumerate(wb)}
            gathered = sorted(gathered + extra, key=lambda item: (position.get(item[0]["sheet"], len(position)), item[2], item[3]))
        before = len(gathered)
        unreferenced = []
        if formulas:
            gathered, unreferenced = summarise_unreferenced(gathered, sheets_read_by_formulas(formulas, named_ranges))
        gathered, case_rows = summarise_case_rows(gathered, case_tables)
        kept, repeated_formulas, summarised = compact_evidence(gathered)
        summarised += before - len(gathered)
        if (len(kept) > evidence_limit
                or sum(len(json.dumps(e, default=str)) for e, _ in kept) > evidence_chars_limit):
            kept = evidence_order(kept, formulas, named_ranges)
        for entry, clipped in kept:
            size = len(json.dumps(entry, default=str))
            if len(evidence_cells) < evidence_limit and evidence_chars + size <= evidence_chars_limit:
                evidence_cells.append(entry)
                evidence_chars += size
                evidence_truncated |= clipped
            else:
                omitted_cells += 1
                evidence_truncated = True
        for name, destinations in named_ranges.items():
            parameter = ALIAS_INDEX.get(normalise(name))
            if not parameter or len(destinations) != 1: continue
            destination = destinations[0]
            if ':' in destination['range'] or destination['sheet'] not in wb.sheetnames: continue
            cell = wb[destination['sheet']][destination['range']]
            value = _cell_value(cell)
            if cell.data_type != 'f' and plausible_input(parameter, value):
                bucket = inputs.setdefault(parameter, [])
                candidate = {'sheet': cell.parent.title, 'cell': cell.coordinate, 'value': value, 'scale': 1, 'number_format': cell.number_format}
                if not any((v['sheet'],v['cell']) == (candidate['sheet'],candidate['cell']) for v in bucket): bucket.append(candidate)
        for cycle in detect_cycles(formulas, named_ranges):
            shown = [f"{s}!{c}" for s, c in cycle[:10]]
            if len(cycle) > 10: shown.append("...")
            blocked.append("Circular reference: " + " -> ".join(shown))
        # Structural ambiguity is kept apart from `ambiguous_inputs`, whose
        # meaning ("this parameter matched more than one cell") the workbench
        # renders as fixed prose.
        ambiguous_structure = []
        if len(case_tables) > 1:
            ambiguous_structure.append("More than one case table: " + "; ".join(
                f"{t['sheet']} row {t['header_row']}" for t in case_tables))
        table = case_tables[0] if len(case_tables) == 1 else None
        if table:
            ambiguous_structure += [f"{p}: named by more than one case-table column" for p in table["duplicate_columns"]]
            if table["duplicate_declared"]:
                ambiguous_structure.append("More than one declared-output column: " + ", ".join(
                    [table["declared_column"]] + table["duplicate_declared"]))
        # A parameter the case table carries varies per case, so the table wins
        # over any workbook-level label for it - and is therefore not ambiguous.
        axis = set(table["columns"]) if table else set()
        overrides = sorted(k for k in inputs if k in axis)
        formula_text = " ".join(f["formula"].upper() for f in formulas)
        candidates, inference_evidence = infer_option_model(formulas, inputs, axis)
        derived = {}
        if candidates == ["garman_kohlhagen"]:
            derived, conventions_evidence = infer_fx_conventions(formulas, inputs)
            inference_evidence += conventions_evidence
        unresolved = []
        if not candidates and "NORM" in formula_text and "LN(" in formula_text:
            available = set(inputs) | axis
            options = ("black_scholes_merton", "garman_kohlhagen", "black_forward")
            if not candidates:
                nearest = min(options, key=lambda a: len(set(ADAPTERS[a]["required"]) - available))
                missing = sorted(set(ADAPTERS[nearest]["required"]) - available)
                where = f"Case table at {table['sheet']} row {table['header_row']}" if table else "No case table found"
                unresolved.append(f"{where}; {', '.join(missing)} "
                                  f"{'is' if len(missing) == 1 else 'are'} neither a column nor a labelled value "
                                  f"(closest adapter: {nearest})")
        # A generic discounted sum cannot unambiguously identify an IRS.
        # An explicit "Output unit" outranks a bare "Unit" heading elsewhere.
        for k in ('unit', 'quotation_basis', 'sign_convention'):
            stated = [c for c in inputs.get(k) or [] if str(c.get('label') or '') not in HEADING_LABELS]
            if stated and len(stated) < len(inputs[k]): inputs[k] = stated
        mapping = {k:v[0] for k,v in inputs.items() if len(v)==1 and k not in axis}
        mapping.update(derived)
        ambiguous = [k for k,v in inputs.items() if len(v)>1 and k not in axis]
        pricing_blockers = []
        if len(candidates) == 1:
            constants = {k: v["value"] for k, v in mapping.items()}
            rows = table["rows"] if table else [{"values": {}, "blockers": []}]
            for row in rows:
                pricing_blockers += row["blockers"] + requirements(candidates[0], {**constants, **row["values"]})
            pricing_blockers = list(dict.fromkeys(pricing_blockers + blocked))
        else:
            pricing_blockers = ["Model identity requires review"]
        return {"workbook_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "formulas": formulas,
                "named_ranges": named_ranges, "macro_project": macro_project, "custom_xml": custom_xml,
                "unsupported_cells": unsupported_cells, "inspection_version": INSPECTION_VERSION,
                # Whether the file carries what its formulas evaluated to.
                "saved_values": ("none_needed" if not formulas else
                                 "present" if any("saved" in f for f in formulas) else "absent"),
                "layout": [{"sheet": s.title, "merged_ranges": [str(r) for r in s.merged_cells.ranges],
                            "tables": [{"name": t.name, "range": t.ref} for t in s.tables.values()]} for s in wb],
                "workbook_evidence": {"cells": evidence_cells, "truncated": evidence_truncated,
                                      "omitted_cells": omitted_cells,
                                      "repeated_formulas": repeated_formulas, "summarised_cells": summarised,
                                      "unreferenced_sheets": unreferenced, "case_rows": case_rows},
                "inference_method": "deterministic_hints",
                "input_candidates": inputs, "suggested_inputs": mapping, "adapter_candidates": candidates,
                "ambiguous_inputs": ambiguous, "blocked": blocked,
                "case_tables": case_tables, "case_table": table, "overrides": overrides,
                "unmapped_columns": table["unmapped_columns"] if table else [],
                "ambiguous_structure": ambiguous_structure, "unresolved": unresolved,
                "inference_evidence": inference_evidence, "pricing_blockers": pricing_blockers,
                "pricing_readiness": "blocked" if pricing_blockers or ambiguous or ambiguous_structure else "ready",
                "state": "identified" if (len(candidates)==1 and not ambiguous and not blocked
                                          and not ambiguous_structure and not unresolved) else "needs_review"}
    finally:
        wb.close()
        if saved_book is not None: saved_book.close()


def validate_case_inputs(binding, inputs):
    """Pure dict work: is every input this case needs actually pinned down?

    Separated from the structural checks because it runs once per case, while
    the structural half re-walks every cell of a workbook that may be 50 MB.
    """
    issues = []
    # A parameter carried by a case-table column varies per case by design, so
    # it is pinned by the column rather than by a workbook-wide convention.
    written = set(binding.get("input_cells", {})) | set((binding.get("case_axis") or {}).get("columns", {}))
    for key, value in (inputs or {}).items():
        if isinstance(value,(dict,list)) and binding.get('structured_cells'):
            from workbook_specification import flatten_inputs, get_path
            mapped={m['path'] for m in binding['structured_cells']}
            for path,leaf in flatten_inputs({key:value}).items():
                try: fixed=get_path(binding.get('conventions',{}),path)
                except (KeyError,IndexError,TypeError): fixed=None
                if path not in mapped and fixed != leaf:
                    issues.append(f'{path}: neither mapped nor explicitly fixed in workbook conventions')
            continue
        if key not in written and binding.get("conventions", {}).get(key) != value:
            issues.append(f"{key}: neither mapped nor explicitly fixed in workbook conventions")
    return issues


def read_only_marked(binding, inspection):
    """The binding with every structured mapping that reads formula cells (or a
    translated value) marked read-only, whoever assembled it."""
    cells = binding.get('structured_cells')
    if not cells: return binding
    from workbook_specification import extract_structured
    _, sources, _ = extract_structured(inspection['workbook_evidence'], cells, formulas=inspection.get('formulas'))
    return {**binding, 'structured_cells': [
        {**m, 'read_only': True} if sources.get(m.get('path'), {}).get('read_only') and not m.get('read_only') else m
        for m in cells]}


def validate_binding_structure(path, binding, inspection=None):
    inspection = inspection or inspect_workbook(path)
    # The same scoping identification applies, against the outputs bound here.
    scope = scope_unsupported(inspection, binding.get("output_cells") or {})
    unsupported = {c["text"] for c in inspection.get("unsupported_cells") or []}
    issues = [b for b in inspection["blocked"] if b not in unsupported or b in scope["blocking"]]
    issues += [f"{u['measure']} at {u['cell']} {u['reason']}; remove it from the output mapping"
               for u in scope["unvalidated"]]
    if inspection["workbook_sha256"] != binding["workbook_sha256"]: issues.append("Workbook hash changed")
    if binding.get("adapter") not in ADAPTERS: issues.append("Select a supported adapter")
    wb = load_workbook(path, data_only=False, keep_links=False)
    try:
        used = set()
        for kind in ("input_cells", "output_cells"):
            for name, mapping in binding.get(kind, {}).items():
                if mapping.get("sheet") not in wb.sheetnames or not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]*", mapping.get("cell", "")):
                    issues.append(f"{name}: invalid sheet/cell"); continue
                key = (mapping["sheet"], mapping["cell"])
                if key in used: issues.append(f"{name}: duplicate mapping")
                used.add(key)
                cell = wb[key[0]][key[1]]
                if kind == "input_cells" and cell.data_type == "f": issues.append(f"{name}: cannot overwrite a formula")
                if kind == "output_cells" and cell.data_type != "f": issues.append(f"{name}: output must be a formula cell")
                if float(mapping.get("scale", 1)) == 0: issues.append(f"{name}: scale cannot be zero")
        if binding.get('structured_cells'):
            from workbook_specification import extract_structured
            _, _, errors = extract_structured(inspection['workbook_evidence'], binding['structured_cells'],
                                              formulas=inspection.get('formulas'))
            issues.extend(errors)
        if "value" not in binding.get("output_cells", {}) and not (binding.get("case_axis") or {}).get("declared"):
            issues.append("Map the base valuation output as value")
        axis = binding.get("case_axis") or {}
        for name, column in sorted(axis.get("columns", {}).items()):
            letter = column.get("column") if isinstance(column, dict) else column
            if axis.get("sheet") not in wb.sheetnames or not re.fullmatch(r"[A-Z]{1,3}", str(letter or "")):
                issues.append(f"{name}: invalid case-table sheet/column")
        if axis and not (isinstance(axis.get("first_row"), int) and isinstance(axis.get("last_row"), int)
                         and 0 < axis["first_row"] <= axis["last_row"]):
            issues.append("case_axis: first_row and last_row must be a positive ascending range")
    finally: wb.close()
    return issues


def validate_binding(path, binding, inputs=None, inspection=None):
    """The whole check, structure and inputs. Kept as it was for single-case
    callers; `execute_job` splits the two so one walk covers every case."""
    return validate_binding_structure(path, binding, inspection) + validate_case_inputs(binding, inputs)


# Every disposable Excel copy lives under one parent, beside a pid.json naming
# the EXCEL.EXE it belongs to, so a killed worker's leftovers are findable and
# the sweep never has to guess which Excel process is whose.
EXCEL_TMP = Path(__file__).parent / "output" / "workbench" / "excel-tmp"


def _remove_when_released(directory, timeout=30):
    """Delete the disposable copy once Excel has let go of it.

    A workbook copy is a copy of someone's model, so it is not left behind and
    a failure to remove one is reported. It is reported as a WARNING on the
    result, though: a completed recalculation is not turned into a failure by
    its own housekeeping.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            shutil.rmtree(directory)
            return None
        except OSError as exc:
            if time.monotonic() >= deadline:
                return f"Disposable copy could not be removed ({directory}): {exc}"
            time.sleep(0.25)


def sweep_excel_leftovers():
    """Kill recorded stale EXCEL.EXE processes and remove their leftover copies.

    Only PIDs this framework recorded, and only when the process is still an
    EXCEL.EXE - never a scan of the process table. Directories younger than
    ten minutes may belong to a live worker and are left alone.
    """
    if os.name != "nt" or not EXCEL_TMP.exists(): return []
    removed = []
    for directory in EXCEL_TMP.iterdir():
        try:
            if time.time() - directory.stat().st_mtime < 600: continue
        except OSError: continue
        pidfile = directory / "pid.json"
        pid = None
        try:
            if pidfile.exists(): pid = json.loads(pidfile.read_text())["pid"]
        except (OSError, ValueError, KeyError): pid = None
        if pid:
            listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                    capture_output=True, text=True)
            if "excel.exe" in (listed.stdout or "").lower():
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
                time.sleep(0.5)
        try: shutil.rmtree(directory)
        except OSError: continue
        removed.append(str(directory))
    return removed


def excel_date(text):
    """An ISO date as the serial number Excel stores for it.

    Never a datetime: pywin32 takes a naive datetime as local time and hands
    Excel the UTC instant. East of Greenwich, midnight on 2026-10-12 arrived as
    22:00 on the 11th, every EDATE built on it fell a day early, and the
    recalculation disagreed with the file for no fault of the workbook.
    """
    from datetime import datetime
    delta = datetime.fromisoformat(text) - datetime(1899, 12, 30)
    return delta.days + delta.seconds / 86400 if delta.seconds else delta.days


def _choice_tokens(formula, workbook, home=None):
    """The values a data-validation list offers: a literal list ("Call,Put"),
    a range (on `home`, the cell's own sheet, when none is named), or a
    defined name pointing at one."""
    from openpyxl.utils.cell import range_boundaries
    text = (formula or '').strip()
    if text.startswith('"') and text.endswith('"'):
        return [t.strip() for t in text[1:-1].split(',') if t.strip()]
    if text in workbook.defined_names:
        text = workbook.defined_names[text].attr_text
    sheet, _, address = text.rpartition('!')
    sheet = sheet.strip("'").replace("''", "'") or home
    try:
        ws = workbook[sheet] if sheet else None
        left, top, right, bottom = range_boundaries(address.replace('$', ''))
    except (KeyError, ValueError, TypeError):
        return []
    if ws is None or None in (left, top, right, bottom): return []
    return [str(ws.cell(r, c).value).strip() for r in range(top, bottom + 1) for c in range(left, right + 1)
            if ws.cell(r, c).value not in (None, '')][:50]


def choice_lists(path, cells):
    """{(sheet, cell): [tokens]} for the cells among `cells` that carry an
    in-cell drop-down: the workbook's own vocabulary for a choice."""
    from openpyxl.utils.cell import range_boundaries
    wanted = {(c['sheet'], c['cell']) for c in cells if c.get('sheet') and c.get('cell')}
    if not wanted: return {}
    found = {}
    try:
        wb = load_workbook(path, data_only=True, keep_links=False)
    except Exception:  # noqa: BLE001 - no vocabulary is a scenario not run, never a failure
        return {}
    try:
        for sheet, cell in wanted:
            if sheet not in wb.sheetnames: continue
            column, row = re.match(r'([A-Z]+)(\d+)', cell).groups()
            for rule in wb[sheet].data_validations.dataValidation:
                if rule.type != 'list': continue
                for area in str(rule.sqref).split():
                    try: left, top, right, bottom = range_boundaries(area)
                    except ValueError: continue
                    from openpyxl.utils import column_index_from_string
                    col = column_index_from_string(column)
                    if left <= col <= right and top <= int(row) <= bottom:
                        tokens = _choice_tokens(rule.formula1, wb, sheet)
                        if tokens: found[(sheet, cell)] = tokens
    finally:
        wb.close()
    return found


def workbook_spelling(path, value, held, current, options=()):
    """`value`, a canonical choice, as the workbook writes it.

    The workbook's own drop-down decides where it has one. Otherwise the cell
    holds the current choice spelled some way ("Call", "PUT", "Futures style"),
    and the new choice is spelled the same way. A cell that holds a code the
    framework cannot invert ("C", 1) gives no spelling: NotWritable.
    """
    if not isinstance(value, str): return value
    # A date is written as a date; only a choice ("Put") needs the workbook's spelling.
    if path.rsplit('.', 1)[-1].endswith('_date') and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value.strip()): return value
    from workbook_conventions import coerce_convention
    for token in options:
        try:
            if coerce_convention(path, token) == value: return token
        except ValueError:
            continue
    def plain(text): return re.sub(r'[\s_-]+', '_', str(text).strip()).casefold()
    if isinstance(held, str) and isinstance(current, str) and plain(held) == plain(current):
        separator = next((s for s in (' ', '-', '_') if s in held.strip()), None)
        words = value.split('_')
        if separator is None:
            # One word held, several to write: how the workbook joins them is not shown.
            if len(words) > 1:
                raise NotWritable(f"{path}: the cell holds {held!r}, and how the workbook spells {value!r} is not shown")
            separator = '_'
        text = separator.join(words)
        if held.strip().isupper(): return text.upper()
        if held.strip()[:1].isupper():
            return separator.join(w.capitalize() for w in words) if all(w[:1].isupper() for w in held.split(separator) if w) \
                else text[:1].upper() + text[1:]
        return text
    if held is None:
        raise NotWritable(f"{path}: what the cell holds is not recorded, so the workbook's spelling of {value!r} is not known")
    raise NotWritable(f"{path}: the cell holds {held!r}, and the workbook's spelling of {value!r} is not known")


# A canonical field the workbook holds in another unit, and the factor that
# turns the canonical value back into the workbook's: written into the
# workbook's own cell when that cell is a stored value, never over a formula.
UNIT_INVERSES = {'spread': ('spread_bp', 10000), 'rate': ('rate_percent', 100)}


def _unit_inverse(path, structured, provenance):
    """The single stored cell that holds `path` in another unit, as a scalar
    write {sheet, cell, scale}, or None."""
    prefix, _, leaf = path.rpartition('.')
    if leaf not in UNIT_INVERSES: return None
    held, factor = UNIT_INVERSES[leaf]
    sibling = f'{prefix}.{held}' if prefix else held
    mapping = next((m for m in structured if m['path'] == sibling), None)
    source = (provenance or {}).get(sibling) or {}
    if not mapping or source.get('basis') == 'saved' or not re.fullmatch(r'\$?[A-Z]{1,3}\$?\d+', mapping.get('range', '')):
        return None
    return sibling, {'sheet': mapping['sheet'], 'cell': mapping['range'].replace('$', ''), 'scale': 1 / factor}


def scenario_binding(binding, base_inputs, inputs, provenance, options=None):
    """The binding and inputs that give the workbook one scenario, writing
    only what the scenario changes.

    Unchanged inputs are left as the workbook holds them - in its own
    spelling, its own units, its own formulas - so the base run recalculates
    the workbook exactly as it was built. A changed input is written only to
    a stored cell the framework may overwrite; anything else raises
    NotWritable with the reason.
    """
    from workbook_specification import AS_BUILT_CURVE_FIELDS, AS_BUILT_LEG_FIELDS, flatten_inputs
    options = options or {}
    before, after = flatten_inputs(base_inputs), flatten_inputs(inputs)
    changed = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
    scalars = binding.get('input_cells') or {}
    structured = binding.get('structured_cells') or []
    written, values = {}, dict(inputs)
    for path in changed:
        top = path.split('.')[0].split('[')[0]
        if path in scalars or (top in scalars and path == top):
            mapping, source = scalars[top], (provenance or {}).get(top) or {}
            if source.get('basis') == 'saved':
                at = source.get('cell') or source.get('range')
                raise NotWritable(f"{top} is computed by the workbook's own formula"
                                  + (f" in {source['sheet']}!{at}" if source.get('sheet') and at else '')
                                  + ', which a scenario may not overwrite')
            values[top] = workbook_spelling(top, inputs[top], source.get('value'), base_inputs.get(top),
                                            options.get((mapping.get('sheet'), mapping.get('cell')), ()))
            written[top] = mapping
            continue
        owner = next((m for m in structured if path == m['path'] or path.startswith(m['path'] + '.')
                      or path.startswith(m['path'] + '[')), None)
        if owner and not owner.get('read_only') and owner['path'].rsplit('.', 1)[-1] not in AS_BUILT_CURVE_FIELDS | AS_BUILT_LEG_FIELDS:
            continue
        inverse = None if owner else _unit_inverse(path, structured, provenance)
        if inverse:
            # Written as a scalar: the worker divides by the scale, so the
            # cell receives the value in the workbook's own unit.
            key, mapping = inverse
            written[key], values[key] = mapping, after[path]
            continue
        # Where the input came from: its own record, or the record of the
        # whole it belongs to (a curve the framework evaluated, say).
        probe, source = path, {}
        while probe:
            source = (provenance or {}).get(probe) or {}
            shorter = re.sub(r'(\.[^.\[]+|\[\d+\])$', '', probe)
            if source or shorter == probe: break
            probe = shorter
        status = source.get('status')
        if source.get('basis') == 'saved':
            # Read from a formula cell: writing over it would replace the
            # workbook's own calculation, so the scenario is not its.
            at = source.get('range') or source.get('cell')
            raise NotWritable(f"{path} is computed by the workbook's own formula"
                              + (f" in {source['sheet']}!{at}" if source.get('sheet') and at else '')
                              + ', which a scenario may not overwrite')
        why = ('computed by the workbook\'s own formulas or held in another form' if owner else
               'a convention no workbook cell states' if status in ('inferred', 'assumed') else
               'held in a form the framework translated on the way in' if status == 'derived' else
               'not held in a cell the framework can write')
        detail = str(source.get('reason') or '').split('. ')[0].strip().rstrip('.')
        raise NotWritable(f"{path} is {why}" + (f" ({detail[:200]})" if detail and status in ('derived', 'inferred', 'assumed') else ''))
    # Every changed input has been placed or refused above, so the scenario's
    # own values are what the unwritten inputs are pinned to.
    return {**binding, 'input_cells': written, 'conventions': inputs}, values


# The word pairs a workbook may hold a two-way flag in, each (true, false).
BOOLEAN_WORDS = (('pay', 'receive'), ('payer', 'receiver'), ('true', 'false'), ('yes', 'no'), ('y', 'n'))


def boolean_spelling(path, value, held):
    """A True/False written over a cell that holds a word, as that word's
    counterpart in the cell's own spelling ("Payer" -> "Receiver"); a word the
    pairs do not know is NotWritable rather than overwritten with a boolean."""
    word = held.strip()
    for true_word, false_word in BOOLEAN_WORDS:
        if word.casefold() in (true_word, false_word):
            new = true_word if value else false_word
            if word.isupper(): return new.upper()
            if word[:1].isupper(): return new.capitalize()
            return new
    raise NotWritable(f"{path}: the cell holds {held!r}, and the workbook's word for {value} is not known")


def structured_writes(binding, inputs, original):
    """Which cells a run writes for its structured inputs: {(sheet, row, col): value}.

    `original(mapping)` returns what the mapped range holds now, as rows. A
    mapping whose cells already hold the input is not written. A `read_only`
    mapping never is: its cells are computed by the workbook's own formulas, or
    hold a value that was translated on its way in (a tenor-based curve, a
    swap-level position, basis points), and overwriting either would replace
    the workbook's calculation with the framework's.
    """
    from openpyxl.utils.cell import range_boundaries
    from workbook_specification import AS_BUILT_CURVE_FIELDS, AS_BUILT_LEG_FIELDS, decode_value, get_path
    writes = {}
    for mapping in binding.get('structured_cells', []):
        path = mapping['path']
        if mapping.get('read_only'): continue
        # A binding assembled by hand may not carry the flag: a field held in
        # the workbook's own representation is read-only by what it is.
        if path.rsplit('.', 1)[-1] in AS_BUILT_CURVE_FIELDS | AS_BUILT_LEG_FIELDS: continue
        value = get_path(inputs, path)
        left, top, right, bottom = range_boundaries(mapping['range'])
        held = original(mapping)
        # Keep explicit pay/receive spellings and empty fixing objects unchanged on the base run.
        comparable = [[v.isoformat()[:10] if hasattr(v,'isoformat') else v for v in r] for r in held]
        if decode_value(path, comparable) == value: continue
        if isinstance(value, dict):
            matrix = [[json.dumps(value)]] if left == right and top == bottom else [[d, v] for d,v in value.items()]
        elif isinstance(value, list): matrix = [[v] for v in value] if left == right else [value]
        else:
            if isinstance(value, bool) and isinstance(held[0][0], str):
                value = boolean_spelling(path, value, held[0][0])
            matrix = [[value]]
        if len(matrix) != bottom-top+1 or any(len(r) != right-left+1 for r in matrix):
            raise ValueError(f'{path}: mutation would change the bound range shape')
        for r, row in enumerate(matrix):
            for c, value in enumerate(row):
                if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value): value = excel_date(value)
                key = (mapping['sheet'], top+r, left+c)
                if key in writes and writes[key] != value: raise ValueError('Conflicting mutations to a shared source cell')
                writes[key] = value
    return writes


def _excel_worker(payload):
    import threading
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    excel, book, excel_pid, watchdog, result = None, None, None, None, None
    # The disposable copy is cleaned up by hand rather than by
    # TemporaryDirectory. Excel's Quit() returns before EXCEL.EXE has released
    # the file, so removing the directory on the way out of the `with` raised
    # WinError 32 and reported a perfectly good recalculation as a failure.
    EXCEL_TMP.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="moddoc-excel-", dir=EXCEL_TMP)
    try:
        # The copy keeps the submission's own extension: Excel refuses a
        # macro-enabled package under an .xlsx name as a format mismatch.
        target = Path(tmp) / ("submission" + Path(payload["path"]).suffix.lower())
        shutil.copy2(payload["path"], target)
        excel = win32com.client.DispatchEx("Excel.Application")
        excel.Visible = False
        excel.DisplayAlerts = False
        excel.AutomationSecurity = 3
        excel.AskToUpdateLinks = False
        # DispatchEx launches EXCEL.EXE as a COM server OUTSIDE this worker's
        # process tree: a parent that kills the worker never reaches it. The
        # recorded PID and the watchdog are what close that gap - the watchdog
        # kills Excel just before the parent's timeout would orphan it, and
        # the pid.json lets the startup sweep finish anything that escaped.
        try:
            import win32process
            excel_pid = win32process.GetWindowThreadProcessId(excel.Hwnd)[1]
        except Exception: excel_pid = None
        (Path(tmp) / "pid.json").write_text(json.dumps({"pid": excel_pid, "started_at": time.time()}))
        budget = payload.get("timeout")
        if excel_pid and budget and budget > 10:
            def kill_excel():
                subprocess.run(["taskkill", "/PID", str(excel_pid), "/T", "/F"], capture_output=True)
            watchdog = threading.Timer(budget - 5, kill_excel)
            watchdog.daemon = True
            watchdog.start()
        try:
            book = excel.Workbooks.Open(str(target), UpdateLinks=0, ReadOnly=False, IgnoreReadOnlyRecommended=True)
        except Exception as exc:
            # openpyxl read this file and Excel will not: a defined name Excel
            # reserves (R, C), a part it must repair, a format it refuses. With
            # alerts off the repair prompt cannot be answered, so Open fails.
            # That is the submission's fault, and "rerun when resolved" sent a
            # reviewer to rerun it forever.
            raise ValueError("Excel could not open the submitted workbook (a repair prompt or an "
                             "invalid part, such as a reserved defined name like R or C); open it in "
                             f"Excel and save a clean copy. Excel reported: {exc}") from exc
        if excel.Iteration: raise ValueError("Workbook enables iterative calculation; circular results are not accepted")
        for key, mapping in payload["binding"]["input_cells"].items():
            value = payload["inputs"][key]
            if isinstance(value, (dict,list)): raise ValueError("Map structured data through explicit scalar bindings; automatic array writes unsupported")
            if isinstance(value, (int,float)): value /= float(mapping.get("scale",1))
            elif key.endswith("_date"):
                value = excel_date(value)
            book.Worksheets(mapping["sheet"]).Range(mapping["cell"]).Value = value
        def original(mapping):
            from openpyxl.utils.cell import range_boundaries
            left, top, right, bottom = range_boundaries(mapping['range'])
            held = book.Worksheets(mapping['sheet']).Range(mapping['range']).Value
            return [[held]] if left == right and top == bottom else [list(r) for r in held]
        writes = structured_writes(payload['binding'], payload['inputs'], original)
        for (sheet, row, col), value in writes.items(): book.Worksheets(sheet).Cells(row,col).Value = value
        excel.CalculateFullRebuild()
        result = {}
        # What the workbook's own formulas give for inputs that were read from
        # the values saved in the file, so the saved values can be confirmed
        # against a native recalculation. Never allowed to fail the run.
        if payload.get("read_ranges"):
            result["ranges"] = {}
            for key, wanted in payload["read_ranges"].items():
                try:
                    raw = book.Worksheets(wanted["sheet"]).Range(wanted["range"]).Value
                    rows = [list(r) for r in raw] if isinstance(raw, tuple) else [[raw]]
                    result["ranges"][key] = [[_plain_value(v) for v in row] for row in rows]
                except Exception as exc:
                    result["ranges"][key] = {"error": str(exc) or type(exc).__name__}
        # Reading a case table's computed column, one row's #DIV/0! is that
        # case's finding; it must not cost the other rows their comparison.
        per_cell = bool(payload.get("errors_as_values"))
        for key, mapping in payload["binding"]["output_cells"].items():
            cell = book.Worksheets(mapping["sheet"]).Range(mapping["cell"])
            if excel.WorksheetFunction.IsError(cell):
                if per_cell: result.setdefault("errors", {})[key] = f"Excel formula error: {cell.Text}"; continue
                raise ValueError(f"Excel formula error in {key}: {cell.Text}")
            value = cell.Value
            if not isinstance(value, (int,float)):
                if per_cell: result.setdefault("errors", {})[key] = "nonnumeric Excel output"; continue
                raise ValueError(f"Nonnumeric Excel output: {key}")
            result[key] = float(value) * float(mapping.get("scale",1))
        # Only for a workbook the framework wrote itself (the audit workbook):
        # saved once Excel has calculated it, so every viewer shows the values.
        # A submission is never saved - it is a disposable copy here anyway.
        if payload.get("save_to"):
            book.SaveAs(str(payload["save_to"]), FileFormat=51)
        book.Close(SaveChanges=False)
        book = None
        excel.Quit()
        excel = None
        return result
    finally:
        if watchdog is not None: watchdog.cancel()
        # A Close() that raises must not skip Quit(), and a Quit() that raises
        # must not leave EXCEL.EXE alive: the recorded PID is the backstop.
        try:
            if book is not None: book.Close(SaveChanges=False)
        except Exception: pass
        try:
            if excel is not None: excel.Quit()
        except Exception:
            if excel_pid: subprocess.run(["taskkill", "/PID", str(excel_pid), "/T", "/F"], capture_output=True)
        book = excel = None
        # Drop our COM pointers before waiting, or EXCEL.EXE never exits.
        gc.collect()
        pythoncom.CoUninitialize()
        warning = _remove_when_released(tmp)
        if warning and isinstance(result, dict): result["cleanup_warning"] = warning


def _plain_value(value):
    """A COM cell value as JSON: dates as ISO text, blanks as None."""
    if value is None: return None
    if hasattr(value, "isoformat"): return value.isoformat()[:10]
    if isinstance(value, bool): return value
    if isinstance(value, (int, float)): return value
    import decimal
    if isinstance(value, decimal.Decimal): return float(value)   # a currency-formatted cell
    text = str(value)
    return text if text.strip() else None


def recalculate_cells(path, cells, timeout=180):
    """Recalculate a workbook's own formulas as saved, write nothing, read `cells`.

    For a system-test evidence workbook: the tester's check (=(AL107-10490)*
    10*1000) recalculated by Excel with macros disabled, beside the value the
    file saved. There is no adapter and no input to write, so the pricing
    binding checks do not apply; these do. Each cell must be a formula, and
    nothing it reads may be something the framework cannot evaluate - traced,
    failing closed when the trace is incomplete.
    """
    inspection = inspect_workbook(path)
    unsupported = {(c["sheet"], c["cell"]): c for c in inspection.get("unsupported_cells") or []}
    texts = {c["text"] for c in unsupported.values()}
    other = [b for b in inspection["blocked"] if b not in texts]
    if other: raise ValueError("; ".join(other))
    formulas = {(f["sheet"], f["cell"]) for f in inspection["formulas"]}
    for key, cell in cells.items():
        if (cell["sheet"], cell["cell"]) not in formulas: raise ValueError(f"{key}: {cell['sheet']}!{cell['cell']} is not a formula")
        notes = []
        closure = trace_output(inspection, cell, notes)
        lost = notes + _untraceable(inspection, closure)
        reads = closure & unsupported.keys()
        if reads or lost:
            raise ValueError(f"{key}: {cell['sheet']}!{cell['cell']} " + (f"reads {len(reads)} cell(s) Excel cannot evaluate here"
                                                                          if reads else "has dependencies that could not be traced"))
    binding = {"input_cells": {}, "structured_cells": [], "output_cells": {k: {**v, "scale": 1} for k, v in cells.items()}}
    try:
        p = subprocess.run([sys.executable, __file__, "--worker"],
                           input=json.dumps({"path": str(Path(path).resolve()), "binding": binding, "inputs": {},
                                             "timeout": timeout, "errors_as_values": True}),
                           text=True, encoding="utf-8", capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ExcelUnavailable(f"Excel recalculation timed out after {timeout:.0f} seconds") from None
    try:
        result = json.loads(p.stdout or "{}")
    except json.JSONDecodeError:
        raise ExcelUnavailable("Excel worker produced unreadable output: " + (p.stderr or p.stdout or "no output").strip()[-2000:]) from None
    if p.returncode:
        message = result.get("error") or p.stderr or "Excel worker failed without a reason"
        if result.get("category") == "model": raise ValueError(message)
        raise ExcelUnavailable(message)
    return result


def recalculate_and_save(source, target, cells, timeout=300):
    """Calculate a framework-written workbook in Excel and save it with its values.

    openpyxl writes formulas without results, so an audit workbook opened in
    anything but Excel shows empty cells until something calculates it. This
    opens it once in Excel (macros disabled), recalculates everything, saves
    the calculated copy to `target` and returns `cells` as Excel computed them.
    Never used on a submission: those are only ever read.
    """
    target = Path(target).resolve()
    binding = {"input_cells": {}, "structured_cells": [],
               "output_cells": {k: {**v, "scale": 1} for k, v in cells.items()}}
    staging = target.with_name(f"{target.stem}.calculated{target.suffix}")
    staging.unlink(missing_ok=True)
    try:
        p = subprocess.run([sys.executable, __file__, "--worker"],
                           input=json.dumps({"path": str(Path(source).resolve()), "binding": binding, "inputs": {},
                                             "timeout": timeout, "errors_as_values": True, "save_to": str(staging)}),
                           text=True, encoding="utf-8", capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ExcelUnavailable(f"Excel recalculation timed out after {timeout:.0f} seconds") from None
    try:
        result = json.loads(p.stdout or "{}")
    except json.JSONDecodeError:
        raise ExcelUnavailable("Excel worker produced unreadable output: " + (p.stderr or p.stdout or "no output").strip()[-2000:]) from None
    if p.returncode:
        message = result.get("error") or p.stderr or "Excel worker failed without a reason"
        if result.get("category") == "model": raise ValueError(message)
        raise ExcelUnavailable(message)
    if not staging.exists(): raise ExcelUnavailable("Excel did not save the calculated workbook")
    import os
    os.replace(staging, target)
    return result


_INSPECTIONS = {}


def _inspection(path):
    """The inspection of a file that has not changed since it was last
    inspected: a validation recalculates one submission many times, and each
    inspection walks every cell of a workbook that may be large."""
    try: stat = Path(path).stat()
    except OSError: return None      # the checks that follow say what is wrong with it
    key = (str(Path(path).resolve()), stat.st_mtime_ns, stat.st_size)
    if key not in _INSPECTIONS:
        if len(_INSPECTIONS) > 8: _INSPECTIONS.clear()
        _INSPECTIONS[key] = inspect_workbook(path)
    return _INSPECTIONS[key]


def execute_workbook(path, binding, inputs, timeout=120, *, errors_as_values=False, read_ranges=None):
    """`read_ranges` ({key: {sheet, range}}) are read back after the
    recalculation and returned under `ranges`, untouched by any write."""
    # One inspection serves the checks and the read-only marking.
    inspection = _inspection(path)
    issues = validate_binding(path, binding, inputs, inspection=inspection)
    # A binding the checks refuse was never run: nothing about the workbook
    # was learned, so it is NotWritable (still a ValueError to older callers).
    if issues: raise NotWritable("; ".join(issues))
    if binding.get('structured_cells') and inspection: binding = read_only_marked(binding, inspection)
    try:
        p = subprocess.run([sys.executable, __file__, "--worker"],
                           input=json.dumps({"path": str(Path(path).resolve()), "binding": binding,
                                             "inputs": inputs, "timeout": timeout,
                                             "errors_as_values": errors_as_values,
                                             "read_ranges": read_ranges or {}}),
                           text=True, encoding="utf-8", capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ExcelUnavailable(f"Excel recalculation timed out after {timeout:.0f} seconds") from None
    try:
        result = json.loads(p.stdout or "{}")
    except json.JSONDecodeError:
        tail = (p.stderr or p.stdout or "").strip()[-2000:]
        raise ExcelUnavailable("Excel worker produced unreadable output: " + (tail or "no output")) from None
    if p.returncode:
        message = result.get("error") or p.stderr or "Excel worker failed without a reason"
        # The worker separates its own workbook checks from the machinery
        # around them: only a model fault may be reported as one.
        if result.get("category") == "not_writable": raise NotWritable(message)
        if result.get("category") == "model": raise ValueError(message)
        raise ExcelUnavailable(message)
    return result


if __name__ == "__main__":
    try: print(json.dumps(_excel_worker(json.load(sys.stdin))))
    except Exception as exc:
        category = "not_writable" if isinstance(exc, NotWritable) else "model" if isinstance(exc, ValueError) else "environment"
        print(json.dumps({"error": str(exc) or type(exc).__name__, "category": category})); sys.exit(1)
