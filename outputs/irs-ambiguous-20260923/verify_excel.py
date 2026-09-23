"""Verify the generated workbook's formulas in native Excel and restore inputs."""
from pathlib import Path
import gc
import math
import pythoncom
import win32com.client

path = Path(__file__).with_name("cashflow_inputs_outputs.xlsx").resolve()
pythoncom.CoInitialize()
excel = book = None
try:
    excel = win32com.client.DispatchEx("Excel.Application")
    excel.Visible = False
    excel.DisplayAlerts = False
    excel.AutomationSecurity = 3
    book = excel.Workbooks.Open(str(path), UpdateLinks=0)
    sheet = book.Worksheets("Calculator")
    excel.CalculateFullRebuild()
    baseline = float(sheet.Range("H5").Value)
    assert math.isclose(baseline, 1387522.2866999372, rel_tol=1e-12)
    rate = sheet.Range("C7").Value
    sheet.Range("C7").Value = rate * 2
    excel.CalculateFullRebuild()
    assert math.isclose(float(sheet.Range("H5").Value), baseline*2, rel_tol=1e-12)
    sheet.Range("C7").Value = rate
    excel.CalculateFullRebuild()
    for row in range(1, 35):
        for col in range(1, 9):
            cell = sheet.Cells(row, col)
            assert not excel.WorksheetFunction.IsError(cell), f"Formula error at {cell.Address}"
    assert math.isclose(float(sheet.Range("H5").Value), baseline, rel_tol=1e-12)
    book.Save()
    print(f"Native Excel: all formulas error-free; rate sensitivity and restoration passed. PV={baseline:.8f}")
finally:
    if book is not None: book.Close(SaveChanges=False)
    if excel is not None: excel.Quit()
    book = excel = None
    gc.collect()
    pythoncom.CoUninitialize()
