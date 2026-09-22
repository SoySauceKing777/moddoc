"""Conservative .xlsx inspection and isolated Excel recalculation."""
from __future__ import annotations
import gc
import hashlib
import json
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
from pricing_engine import ADAPTERS

ALLOWED_FUNCTIONS = frozenset('ABS ACOS AND ASIN ATAN AVERAGE CEILING COS COUNT COUNTA DATE DATEDIF DAY DAYS EXP FACT FLOOR IF IFERROR INDEX INT ISBLANK ISERROR ISNUMBER LEFT LEN LN LOG LOG10 LOOKUP MATCH MAX MID MIN MOD MONTH NORM.DIST NORM.S.DIST NORM.INV NORM.S.INV NOT OR PI POWER PRODUCT RIGHT ROUND ROUNDDOWN ROUNDUP ROW ROWS SIGN SIN SQRT SUM SUMIF SUMIFS SUMPRODUCT TAN TEXT TODAY TRUNC VALUE VLOOKUP XLOOKUP YEAR YEARFRAC'.split()) - {"TODAY"}
ALIASES = {
    "spot": ["spot", "spot price", "underlying price"], "strike": ["strike", "strike price"],
    "volatility": ["volatility", "sigma"], "risk_free_rate": ["risk free rate", "risk_free_rate", "r"],
    "dividend_yield": ["dividend yield", "dividend_yield", "q"], "option_type": ["option type", "put/call"],
    "valuation_date": ["valuation date", "as of date", "valuation_date"], "expiry_date": ["expiry date", "maturity date"],
    "delivery_date": ["delivery date"], "day_count": ["day count"], "currency": ["currency"],
    "forward": ["forward", "forward price"], "discount_factor": ["discount factor"],
    "domestic_discount_factor": ["domestic discount factor"], "foreign_discount_factor": ["foreign discount factor"],
}


def inspect_workbook(path):
    path = Path(path)
    if path.suffix.lower() != ".xlsx": raise ValueError("Only formula-based .xlsx workbooks are supported")
    if path.stat().st_size > 50*1024*1024: raise ValueError("Workbook exceeds 50 MB")
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if sum(i.file_size for i in archive.infolist()) > 200*1024*1024: raise ValueError("Expanded workbook exceeds limit")
        if any(any(x in n.lower() for x in ("externallinks/", "vbaproject", "connections.xml", "macrosheets/", "embeddings/")) for n in names):
            raise ValueError("Macros, embedded objects, external links and connections are unsupported")
    wb = load_workbook(path, data_only=False, keep_links=False)
    formulas, blocked, inputs = [], [], {}
    try:
        for sheet in wb:
            if sheet.max_row * sheet.max_column > 1_000_000: raise ValueError("Worksheet is too large to inspect safely")
            for row in sheet:
                for cell in row:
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
                                neighbour = sheet.cell(cell.row, cell.column+1)
                                if neighbour.value is not None and neighbour.data_type != "f":
                                    inputs.setdefault(parameter, []).append({"sheet": sheet.title, "cell": neighbour.coordinate,
                                        "value": neighbour.value.isoformat()[:10] if hasattr(neighbour.value, "isoformat") else neighbour.value,
                                        "scale": 1, "number_format": neighbour.number_format})
        formula_text = " ".join(f["formula"].upper() for f in formulas)
        candidates = []
        if "NORM" in formula_text and "LN(" in formula_text:
            for adapter in ("black_scholes_merton", "garman_kohlhagen", "black_forward"):
                required = set(ADAPTERS[adapter]["required"])
                if required.issubset(inputs): candidates.append(adapter)
        # A generic discounted sum cannot unambiguously identify an IRS.
        mapping = {k:v[0] for k,v in inputs.items() if len(v)==1}
        ambiguous = [k for k,v in inputs.items() if len(v)>1]
        return {"workbook_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "formulas": formulas,
                "input_candidates": inputs, "suggested_inputs": mapping, "adapter_candidates": candidates,
                "ambiguous_inputs": ambiguous, "blocked": blocked,
                "state": "identified" if len(candidates)==1 and not ambiguous and not blocked else "needs_review"}
    finally: wb.close()


def validate_binding(path, binding, inputs=None):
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
        if "value" not in binding.get("output_cells", {}): issues.append("Map the base valuation output as value")
        if inputs:
            for key, value in inputs.items():
                if key not in binding.get("input_cells", {}) and binding.get("conventions", {}).get(key) != value:
                    issues.append(f"{key}: neither mapped nor explicitly fixed in workbook conventions")
    finally: wb.close()
    return issues


def _remove_when_released(directory, timeout=30):
    """Delete the disposable copy once Excel has let go of it.

    A workbook copy is a copy of someone's model, so it is not left behind and
    the failure to remove one is not swallowed. Excel exits asynchronously, so
    this waits for it rather than deleting on the first attempt or passing
    `ignore_cleanup_errors`.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            shutil.rmtree(directory)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


def _excel_worker(payload):
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    excel, book = None, None
    # The disposable copy is cleaned up by hand rather than by
    # TemporaryDirectory. Excel's Quit() returns before EXCEL.EXE has released
    # the file, so removing the directory on the way out of the `with` raised
    # WinError 32 and reported a perfectly good recalculation as a failure.
    tmp = tempfile.mkdtemp(prefix="moddoc-excel-")
    try:
        target = Path(tmp) / "submission.xlsx"
        shutil.copy2(payload["path"], target)
        excel = win32com.client.DispatchEx("Excel.Application")
        excel.Visible = False
        excel.DisplayAlerts = False
        excel.AutomationSecurity = 3
        excel.AskToUpdateLinks = False
        book = excel.Workbooks.Open(str(target), UpdateLinks=0, ReadOnly=False, IgnoreReadOnlyRecommended=True)
        for key, mapping in payload["binding"]["input_cells"].items():
            value = payload["inputs"][key]
            if isinstance(value, (dict,list)): raise ValueError("Map structured data through explicit scalar bindings; automatic array writes unsupported")
            if isinstance(value, (int,float)): value /= float(mapping.get("scale",1))
            elif key.endswith("_date"):
                from datetime import datetime
                value = datetime.fromisoformat(value)
            book.Worksheets(mapping["sheet"]).Range(mapping["cell"]).Value = value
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
        if book is not None: book.Close(SaveChanges=False)
        if excel is not None: excel.Quit()
        book = excel = None
        # Drop our COM pointers before waiting, or EXCEL.EXE never exits.
        gc.collect()
        pythoncom.CoUninitialize()
        _remove_when_released(tmp)


def execute_workbook(path, binding, inputs, timeout=120):
    issues = validate_binding(path, binding, inputs)
    if issues: raise ValueError("; ".join(issues))
    p = subprocess.run([sys.executable, __file__, "--worker"], input=json.dumps({"path": str(Path(path).resolve()), "binding": binding, "inputs": inputs}),
                       text=True, encoding="utf-8", capture_output=True, timeout=timeout)
    result = json.loads(p.stdout or "{}")
    if p.returncode: raise ValueError(result.get("error") or p.stderr)
    return result


if __name__ == "__main__":
    try: print(json.dumps(_excel_worker(json.load(sys.stdin))))
    except Exception as exc:
        print(json.dumps({"error": str(exc)})); sys.exit(1)
