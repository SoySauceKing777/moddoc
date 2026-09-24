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
from pricing_engine import ADAPTERS, requirements
from workbook_specification import missing, numeric, DAY_COUNTS

ALLOWED_FUNCTIONS = frozenset('ABS ACOS AND ASIN ATAN AVERAGE CEILING COS COUNT COUNTA DATE DATEDIF DAY DAYS EXP FACT FLOOR IF IFERROR INDEX INT ISBLANK ISERROR ISNUMBER LEFT LEN LN LOG LOG10 LOOKUP MATCH MAX MID MIN MOD MONTH NORM.DIST NORM.S.DIST NORM.INV NORM.S.INV NOT OR PI POWER PRODUCT RIGHT ROUND ROUNDDOWN ROUNDUP ROW ROWS SIGN SIN SQRT SUM SUMIF SUMIFS SUMPRODUCT TAN TEXT TODAY TRUNC VALUE VLOOKUP XLOOKUP YEAR YEARFRAC'.split()) - {"TODAY"}
ALIASES = {
    "spot": ["spot", "spot price", "underlying price", "spot rate", "fx spot"], "strike": ["strike", "strike price", "strike rate"],
    "volatility": ["volatility", "sigma"], "risk_free_rate": ["risk free rate", "risk_free_rate", "r"],
    "dividend_yield": ["dividend yield", "dividend_yield", "q"], "option_type": ["option type", "put/call"],
    "valuation_date": ["valuation date", "as of date", "valuation_date"], "expiry_date": ["expiry date", "maturity date"],
    "delivery_date": ["delivery date"], "day_count": ["day count"], "currency": ["currency"],
    "forward": ["forward", "forward price"], "discount_factor": ["discount factor"],
    "domestic_discount_factor": ["domestic discount factor"], "foreign_discount_factor": ["foreign discount factor"],
    "domestic_rate": ["domestic rate", "domestic interest rate", "home interest rate"],
    "foreign_rate": ["foreign rate", "foreign interest rate"],
    "day_count_basis": ["day-count basis", "day count basis"],
    "quote_basis": ["quote basis", "quotation basis"],
}
ALLOWED_FUNCTIONS = ALLOWED_FUNCTIONS | {"LOWER", "UPPER", "TRIM", "COUNTIF", "COUNTIFS", "COUNTBLANK", "EDATE", "EOMONTH", "WORKDAY", "WORKDAY.INTL", "NETWORKDAYS", "NETWORKDAYS.INTL", "WEEKDAY"}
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


class ExcelUnavailable(RuntimeError):
    """The Excel environment failed, not the workbook: a rerunnable blocked
    check, never a verdict on the model's implementation."""
MAX_HEADER_SCAN_ROWS = 200
MAX_EVIDENCE_CELLS = 1200
MAX_EVIDENCE_CHARS = 140000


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
            table = {"sheet": sheet.title, "header_row": header_row,
                     "columns": {p: c[0] for p, c in sorted(columns.items())},
                     "duplicate_columns": sorted(p for p, c in columns.items() if len(c) > 1),
                     "declared_column": declared[0], "duplicate_declared": declared[1:],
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


def plausible_input(parameter, value):
    """Exclude headings, prose and missing markers without converting unknown conventions."""
    if missing(value): return False
    if parameter.endswith('_date'):
        from datetime import date
        try: date.fromisoformat(value); return True
        except (TypeError, ValueError): return False
    if parameter == 'day_count': return value in DAY_COUNTS or type(value) is int and value in (360, 365)
    if parameter == 'currency': return isinstance(value, str) and bool(re.fullmatch(r'[A-Z]{3}', value))
    if parameter == 'option_type': return isinstance(value, str) and value.lower() in ('call', 'put')
    if parameter == 'include_settlement_date_flows': return type(value) is bool
    if parameter in ('quote_basis', 'quotation_basis', 'sign_convention', 'unit'): return isinstance(value, str) and len(value) < 60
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
    color, cycles = {}, []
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
    if path.suffix.lower() != ".xlsx": raise ValueError("Only formula-based .xlsx workbooks are supported")
    if path.stat().st_size > 50*1024*1024: raise ValueError("Workbook exceeds 50 MB")
    # An encrypted .xlsx is an OLE compound file, not a zip: BadZipFile here
    # is a submission fault the uploader can act on, never a server fault.
    try:
        with zipfile.ZipFile(path) as archive:
            names = [n.lower() for n in archive.namelist()]
            if sum(i.file_size for i in archive.infolist()) > 200*1024*1024: raise ValueError("Expanded workbook exceeds limit")
        if any(any(x in n for x in ("externallinks/", "vbaproject", "connections.xml", "macrosheets/",
                                    "embeddings/", "activex", "customui", "querytables/", ".xlbin")) for n in names):
            raise ValueError("Macros, ActiveX, custom UI, query tables, embedded objects, external links and connections are unsupported")
        wb = load_workbook(path, data_only=False, keep_links=False)
    except ValueError: raise
    except Exception as exc:
        raise ValueError("Not a readable .xlsx workbook (corrupt, password-protected, or not an xlsx)") from exc
    formulas, blocked, inputs = [], [], {}
    # Passive content Excel cannot execute under forced macro-disable, but a
    # reviewer should still see it named rather than discover it later.
    for part, label in (("pivotcache", "pivot-cache"), ("customxml", "custom XML")):
        if any(part in n for n in names):
            blocked.append(f"Workbook carries {label} content; inert under AutomationSecurity=3 but requires review")
    evidence_cells, evidence_chars, omitted_cells = [], 0, 0
    evidence_truncated = False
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
        for sheet in wb:
            for row in sheet:
                for cell in row:
                    if cell.value is not None:
                        value = _cell_value(cell)
                        clipped = isinstance(value, str) and len(value) > 2000
                        entry = {"sheet": sheet.title, "cell": cell.coordinate,
                                 "value": value[:2000] if clipped else value,
                                 "type": cell.data_type, "number_format": cell.number_format}
                        size = len(json.dumps(entry, default=str))
                        if len(evidence_cells) < evidence_limit and evidence_chars + size <= evidence_chars_limit:
                            evidence_cells.append(entry)
                            evidence_chars += size
                            evidence_truncated |= clipped
                        else:
                            omitted_cells += 1
                            evidence_truncated = True
                    if (sheet.title, cell.row) in claimed and cell.data_type != "f": continue
                    value = cell.value
                    if cell.data_type == "f":
                        if not isinstance(value, str): raise ValueError("Array/data-table formulas require manual conversion")
                        tokens = Tokenizer(value).items
                        functions = [t.value[:-1].upper().removeprefix("_XLFN.") for t in tokens if t.type == "FUNC" and t.subtype == "OPEN"]
                        dependencies = [t.value for t in tokens if t.type == "OPERAND" and t.subtype == "RANGE"]
                        unknown = set(functions) - ALLOWED_FUNCTIONS
                        if unknown or any("[" in ref or "|" in ref for ref in dependencies): blocked.append(f"{sheet.title}!{cell.coordinate}: unsupported {sorted(unknown) or 'external/structured reference'}")
                        formulas.append({"sheet": sheet.title, "cell": cell.coordinate, "formula": value, "dependencies": dependencies})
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
                                value = _cell_value(neighbour)
                                if neighbour.data_type != 'f' and plausible_input(parameter, value):
                                    candidate = {"sheet": neighbour.parent.title, "cell": neighbour.coordinate,
                                                 "value": value, "scale": 1, "number_format": neighbour.number_format}
                                    bucket = inputs.setdefault(parameter, [])
                                    if not any((v['sheet'],v['cell']) == (candidate['sheet'],candidate['cell']) for v in bucket): bucket.append(candidate)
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
                "named_ranges": named_ranges,
                "layout": [{"sheet": s.title, "merged_ranges": [str(r) for r in s.merged_cells.ranges],
                            "tables": [{"name": t.name, "range": t.ref} for t in s.tables.values()]} for s in wb],
                "workbook_evidence": {"cells": evidence_cells, "truncated": evidence_truncated,
                                      "omitted_cells": omitted_cells},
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
    finally: wb.close()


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


def validate_binding_structure(path, binding):
    inspection = inspect_workbook(path)
    issues = list(inspection["blocked"])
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
            _, _, errors = extract_structured(inspection['workbook_evidence'], binding['structured_cells'])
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


def validate_binding(path, binding, inputs=None):
    """The whole check, structure and inputs. Kept as it was for single-case
    callers; `execute_job` splits the two so one walk covers every case."""
    return validate_binding_structure(path, binding) + validate_case_inputs(binding, inputs)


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
        target = Path(tmp) / "submission.xlsx"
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
        book = excel.Workbooks.Open(str(target), UpdateLinks=0, ReadOnly=False, IgnoreReadOnlyRecommended=True)
        if excel.Iteration: raise ValueError("Workbook enables iterative calculation; circular results are not accepted")
        for key, mapping in payload["binding"]["input_cells"].items():
            value = payload["inputs"][key]
            if isinstance(value, (dict,list)): raise ValueError("Map structured data through explicit scalar bindings; automatic array writes unsupported")
            if isinstance(value, (int,float)): value /= float(mapping.get("scale",1))
            elif key.endswith("_date"):
                from datetime import datetime
                value = datetime.fromisoformat(value)
            book.Worksheets(mapping["sheet"]).Range(mapping["cell"]).Value = value
        from workbook_specification import get_path, decode_value
        from openpyxl.utils.cell import range_boundaries
        from datetime import datetime
        writes = {}
        for mapping in payload['binding'].get('structured_cells', []):
            path = mapping['path']
            value = get_path(payload['inputs'], path)
            left, top, right, bottom = range_boundaries(mapping['range'])
            target_range = book.Worksheets(mapping['sheet']).Range(mapping['range'])
            original = target_range.Value
            original = [[original]] if left == right and top == bottom else [list(r) for r in original]
            # Keep explicit pay/receive spellings and empty fixing objects unchanged on the base run.
            comparable = [[v.isoformat()[:10] if hasattr(v,'isoformat') else v for v in r] for r in original]
            if decode_value(path, comparable) == value: continue
            if isinstance(value, dict):
                matrix = [[json.dumps(value)]] if left == right and top == bottom else [[d, v] for d,v in value.items()]
            elif isinstance(value, list): matrix = [[v] for v in value] if left == right else [value]
            else:
                if path.endswith('.payer') and isinstance(original[0][0], str) and original[0][0].lower() in ('pay','receive'):
                    value = 'pay' if value else 'receive'
                matrix = [[value]]
            if len(matrix) != bottom-top+1 or any(len(r) != right-left+1 for r in matrix):
                raise ValueError(f'{path}: mutation would change the bound range shape')
            for r, row in enumerate(matrix):
                for c, value in enumerate(row):
                    if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value): value = datetime.fromisoformat(value)
                    key = (mapping['sheet'], top+r, left+c)
                    if key in writes and writes[key] != value: raise ValueError('Conflicting mutations to a shared source cell')
                    writes[key] = value
        for (sheet, row, col), value in writes.items(): book.Worksheets(sheet).Cells(row,col).Value = value
        excel.CalculateFullRebuild()
        result = {}
        for key, mapping in payload["binding"]["output_cells"].items():
            cell = book.Worksheets(mapping["sheet"]).Range(mapping["cell"])
            if excel.WorksheetFunction.IsError(cell): raise ValueError(f"Excel formula error in {key}: {cell.Text}")
            value = cell.Value
            if not isinstance(value, (int,float)): raise ValueError(f"Nonnumeric Excel output: {key}")
            result[key] = float(value) * float(mapping.get("scale",1))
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


def execute_workbook(path, binding, inputs, timeout=120):
    issues = validate_binding(path, binding, inputs)
    if issues: raise ValueError("; ".join(issues))
    try:
        p = subprocess.run([sys.executable, __file__, "--worker"],
                           input=json.dumps({"path": str(Path(path).resolve()), "binding": binding,
                                             "inputs": inputs, "timeout": timeout}),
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
        if result.get("category") == "model": raise ValueError(message)
        raise ExcelUnavailable(message)
    return result


if __name__ == "__main__":
    try: print(json.dumps(_excel_worker(json.load(sys.stdin))))
    except Exception as exc:
        category = "model" if isinstance(exc, ValueError) else "environment"
        print(json.dumps({"error": str(exc) or type(exc).__name__, "category": category})); sys.exit(1)
