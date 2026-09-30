"""Reading a developer's workbook, and refusing to guess about it.

A submission arrives unlabelled: formulas and cells, no model name. Two things
must never happen. The framework must not decide what the workbook is when the
evidence is ambiguous, and it must not fall back to the value Excel last saved
when recalculation fails - a cached number looks exactly like a computed one
and is the difference between a validation and a screenshot.
"""

from __future__ import annotations

import zipfile

import pytest
from openpyxl import Workbook

from pricing_engine import ADAPTERS
from workbook_execution import (ALLOWED_FUNCTIONS, execute_workbook,
                                inspect_workbook, validate_binding)


BSM_LABELS = [
    ("valuation date", "2020-04-20"), ("currency", "ZAR"), ("expiry date", "2021-04-20"),
    ("day count", "Actual365Fixed"), ("spot price", 100.0), ("strike price", 100.0),
    ("volatility", 0.2), ("risk free rate", 0.05), ("dividend yield", 0.0),
    ("option type", "call"),
]


def build(tmp_path, name="submission.xlsx", *, labels=BSM_LABELS,
          formula="=NORM.S.DIST(LN(B5/B6),TRUE)", extra=()):
    """A minimal formula-based submission: labels in A, values in B, price in D1."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Pricing"
    for row, (label, value) in enumerate(labels, 1):
        sheet.cell(row, 1, label)
        sheet.cell(row, 2, value)
    sheet["D1"] = formula
    for cell, value in extra:
        sheet[cell] = value
    path = tmp_path / name
    book.save(path)
    return path


def binding_for(path, **overrides):
    inspection = inspect_workbook(path)
    return {"workbook_sha256": inspection["workbook_sha256"],
            "adapter": "black_scholes_merton",
            "input_cells": {"spot": {"sheet": "Pricing", "cell": "B5", "scale": 1}},
            "output_cells": {"value": {"sheet": "Pricing", "cell": "D1", "scale": 1}},
            "conventions": {}, **overrides}


# ---------------------------------------------------------------------------
# Inspection.
# ---------------------------------------------------------------------------

def test_only_a_formula_based_xlsx_is_accepted(tmp_path):
    other = tmp_path / "submission.xlsm"
    other.write_bytes(b"not a workbook")
    with pytest.raises(ValueError) as caught:
        inspect_workbook(other)
    assert ".xlsx" in str(caught.value)


def test_inspection_reports_the_hash_the_binding_will_be_pinned_to(tmp_path):
    inspection = inspect_workbook(build(tmp_path))
    assert len(inspection["workbook_sha256"]) == 64


def test_labelled_neighbours_are_offered_as_input_candidates(tmp_path):
    inspection = inspect_workbook(build(tmp_path))
    assert inspection["suggested_inputs"]["spot"]["cell"] == "B5"
    assert inspection["suggested_inputs"]["volatility"]["value"] == 0.2


def test_a_label_appearing_twice_is_ambiguous_rather_than_resolved(tmp_path):
    """Two cells both labelled "spot price" is a question for a reviewer."""
    path = build(tmp_path, extra=(("A20", "spot price"), ("B20", 101.0)))
    inspection = inspect_workbook(path)
    assert "spot" in inspection["ambiguous_inputs"]
    assert inspection["state"] == "needs_review"


def test_an_unsupported_function_is_blocked_and_named(tmp_path):
    path = build(tmp_path, formula="=RAND()+B5")
    inspection = inspect_workbook(path)
    assert inspection["blocked"] and "RAND" in inspection["blocked"][0]
    assert inspection["state"] == "needs_review"


def test_a_volatile_today_is_not_an_allowed_function():
    """A workbook that reprices itself against the clock cannot reproduce a
    historical valuation date."""
    assert "TODAY" not in ALLOWED_FUNCTIONS
    assert "NORM.S.DIST" in ALLOWED_FUNCTIONS


def test_an_external_workbook_reference_is_blocked(tmp_path):
    path = build(tmp_path, formula="=[1]Market!A1+B5")
    assert inspect_workbook(path)["blocked"]


def test_a_workbook_carrying_macros_is_refused_outright(tmp_path):
    path = build(tmp_path)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("xl/vbaProject.bin", b"\x00")
    with pytest.raises(ValueError) as caught:
        inspect_workbook(path)
    assert "Macros" in str(caught.value)


def test_an_unrecognisable_workbook_stays_unidentified(tmp_path):
    """No adapter is better than the wrong adapter."""
    path = build(tmp_path, labels=[("notional", 1_000_000)], formula="=B1*2")
    inspection = inspect_workbook(path)
    assert inspection["adapter_candidates"] == []
    assert inspection["state"] == "needs_review"


def test_an_unambiguous_option_workbook_identifies_itself(tmp_path):
    inspection = inspect_workbook(build(tmp_path))
    assert "black_scholes_merton" in inspection["adapter_candidates"]


# ---------------------------------------------------------------------------
# Bindings. The frozen agreement about what this workbook's cells mean.
# ---------------------------------------------------------------------------

def test_a_binding_against_a_changed_workbook_is_rejected(tmp_path):
    path = build(tmp_path)
    binding = binding_for(path, workbook_sha256="0" * 64)
    assert "Workbook hash changed" in validate_binding(path, binding)


def test_an_input_may_not_be_mapped_onto_a_formula_cell(tmp_path):
    """Overwriting a formula silently changes the model being validated."""
    path = build(tmp_path)
    binding = binding_for(path, input_cells={"spot": {"sheet": "Pricing", "cell": "D1"}})
    assert any("cannot overwrite a formula" in i for i in validate_binding(path, binding))


def test_an_output_must_be_a_calculated_cell(tmp_path):
    path = build(tmp_path)
    binding = binding_for(path, output_cells={"value": {"sheet": "Pricing", "cell": "B5"}})
    assert any("output must be a formula" in i for i in validate_binding(path, binding))


def test_the_base_valuation_output_must_be_mapped(tmp_path):
    path = build(tmp_path)
    binding = binding_for(path, output_cells={"delta": {"sheet": "Pricing", "cell": "D1"}})
    assert "Map the base valuation output as value" in validate_binding(path, binding)


def test_two_names_may_not_point_at_the_same_cell(tmp_path):
    path = build(tmp_path)
    binding = binding_for(path, input_cells={
        "spot": {"sheet": "Pricing", "cell": "B5"},
        "strike": {"sheet": "Pricing", "cell": "B5"}})
    assert any("duplicate mapping" in i for i in validate_binding(path, binding))


def test_a_zero_scale_is_rejected_rather_than_zeroing_the_input(tmp_path):
    path = build(tmp_path)
    binding = binding_for(path, input_cells={
        "spot": {"sheet": "Pricing", "cell": "B5", "scale": 0}})
    assert any("scale cannot be zero" in i for i in validate_binding(path, binding))


def test_a_missing_sheet_is_named_rather_than_skipped(tmp_path):
    path = build(tmp_path)
    binding = binding_for(path, input_cells={"spot": {"sheet": "Ghost", "cell": "B5"}})
    assert any("invalid sheet/cell" in i for i in validate_binding(path, binding))


def test_an_input_that_is_neither_mapped_nor_fixed_blocks_the_run(tmp_path):
    """The workbook and QuantLib must receive equivalent inputs. A volatility
    QuantLib was given but the workbook never saw is not a comparison."""
    path = build(tmp_path)
    issues = validate_binding(path, binding_for(path), {"spot": 100.0, "volatility": 0.2})
    assert any(i.startswith("volatility:") for i in issues)


def test_an_input_the_workbook_fixes_by_convention_is_accepted(tmp_path):
    path = build(tmp_path)
    binding = binding_for(path, conventions={"volatility": 0.2})
    issues = validate_binding(path, binding, {"spot": 100.0, "volatility": 0.2})
    assert not any(i.startswith("volatility:") for i in issues)


# ---------------------------------------------------------------------------
# Execution.
# ---------------------------------------------------------------------------

def test_execution_refuses_an_invalid_binding_before_it_opens_excel(tmp_path):
    path = build(tmp_path)
    with pytest.raises(ValueError) as caught:
        execute_workbook(path, binding_for(path, workbook_sha256="0" * 64),
                         {"spot": 100.0}, timeout=5)
    assert "Workbook hash changed" in str(caught.value)


def test_a_blocked_function_stops_execution_with_the_diagnosis_intact(tmp_path):
    path = build(tmp_path, formula="=RAND()+B5")
    with pytest.raises(ValueError) as caught:
        execute_workbook(path, binding_for(path), {"spot": 100.0}, timeout=5)
    assert "RAND" in str(caught.value)


# ---------------------------------------------------------------------------
# Case tables. A developer submits the inputs they tested on and the outputs
# they claim for them, and the framework has to read both out without guessing.
# ---------------------------------------------------------------------------

CONSTANTS = [("valuation date", "2020-04-20"), ("currency", "ZAR"),
             ("expiry date", "2021-04-20"), ("day count", "Actual365Fixed"),
             ("option type", "call")]
CASE_HEADER = ["spot price", "strike price", "volatility",
               "risk free rate", "dividend yield", "model value"]
CASE_ROWS = [(100, 100, 0.2, 0.05, 0.0, 10.450584),
             (110, 100, 0.2, 0.05, 0.0, 17.662954)]


def build_case_table(tmp_path, *, constants=CONSTANTS, header=CASE_HEADER,
                     rows=CASE_ROWS, sheet_name="Cases", header_row=8,
                     extra=(), second_sheet=None, name="cases.xlsx"):
    """Constants as labels down column A, a case table below them."""
    book = Workbook()
    sheet = book.active
    sheet.title = sheet_name
    for row, (label, value) in enumerate(constants, 1):
        sheet.cell(row, 1, label)
        sheet.cell(row, 2, value)
    for column, title in enumerate(header, 1):
        sheet.cell(header_row, column, title)
    for offset, values in enumerate(rows, header_row + 1):
        for column, value in enumerate(values, 1):
            if value is not None:
                sheet.cell(offset, column, value)
    sheet["Z1"] = "=(LN(1)+0.5)/0.2"
    sheet["Z2"] = "=NORM.S.DIST(Z1,TRUE)"
    for cell, value in extra:
        sheet[cell] = value
    if second_sheet:
        other = book.create_sheet(second_sheet)
        for column, title in enumerate(header, 1):
            other.cell(1, column, title)
        for column, value in enumerate(rows[0], 1):
            other.cell(2, column, value)
    path = tmp_path / name
    book.save(path)
    return path


def test_a_case_table_is_found_with_its_columns_and_its_output(tmp_path):
    table = inspect_workbook(build_case_table(tmp_path))["case_table"]
    assert table["sheet"] == "Cases" and table["header_row"] == 8
    assert table["columns"] == {"spot": "A", "strike": "B", "volatility": "C",
                                "risk_free_rate": "D", "dividend_yield": "E"}
    assert table["declared_column"] == "F"
    assert [row["declared"] for row in table["rows"]] == [10.450584, 17.662954]


def test_the_table_ends_at_a_blank_row_and_ignores_what_is_below_it(tmp_path):
    path = build_case_table(tmp_path, extra=(("A12", "notes"), ("B12", "ignore me")))
    table = inspect_workbook(path)["case_table"]
    assert [row["row"] for row in table["rows"]] == [9, 10]


def test_a_partly_filled_row_is_a_blocked_case_not_the_end_of_the_table(tmp_path):
    """Stopping there would silently drop every case below it."""
    rows = [CASE_ROWS[0], (None, 100, 0.2, 0.05, 0.0, 5.0), CASE_ROWS[1]]
    table = inspect_workbook(build_case_table(tmp_path, rows=rows))["case_table"]
    assert len(table["rows"]) == 3
    assert table["rows"][1]["blockers"] == ["Cases row 10: no value for spot"]
    assert table["rows"][2]["blockers"] == []


def test_a_declared_output_that_is_not_a_number_is_named_not_coerced(tmp_path):
    rows = [(100, 100, 0.2, 0.05, 0.0, "see tab 2")]
    table = inspect_workbook(build_case_table(tmp_path, rows=rows))["case_table"]
    assert table["rows"][0]["declared"] is None
    assert "declared output is not a number" in table["rows"][0]["blockers"][0]


def test_an_unrecognised_header_column_is_recorded_by_name(tmp_path):
    """Trade ids and counterparties are normal. Refusing every table that has
    one makes the feature unusable; guessing what one means is worse."""
    header = ["trade id"] + CASE_HEADER
    rows = [("T-1",) + CASE_ROWS[0], ("T-2",) + CASE_ROWS[1]]
    result = inspect_workbook(build_case_table(tmp_path, header=header, rows=rows))
    assert result["unmapped_columns"] == [{"column": "A", "header": "trade id"}]
    assert result["state"] == "identified"


def test_a_case_table_header_row_is_not_read_as_a_labelled_input(tmp_path):
    """The label scan reads the cell to the RIGHT of a label it recognises.
    Over a header row that makes spot's value the string "strike price" - a
    second hit, hence ambiguity, hence permanent needs_review."""
    result = inspect_workbook(build_case_table(tmp_path))
    assert result["ambiguous_inputs"] == []
    assert "strike price" not in [c["value"] for c in result["input_candidates"].get("spot", [])]


def test_identification_uses_the_columns_and_the_labels_together(tmp_path):
    """Neither set alone covers the adapter: the table carries what varies and
    the labels carry what does not."""
    result = inspect_workbook(build_case_table(tmp_path))
    assert result["adapter_candidates"] == ["black_scholes_merton"]
    assert result["state"] == "identified"


def test_a_parameter_in_both_a_column_and_a_label_resolves_to_the_column(tmp_path):
    """The per-case value has to win or the table is decorative - and it must
    not register as ambiguity either."""
    constants = CONSTANTS + [("spot price", 999.0)]
    result = inspect_workbook(build_case_table(tmp_path, constants=constants))
    assert result["overrides"] == ["spot"]
    assert result["ambiguous_inputs"] == []
    assert "spot" not in result["suggested_inputs"]
    assert result["state"] == "identified"


def test_two_case_tables_leave_the_submission_in_review_naming_both(tmp_path):
    result = inspect_workbook(build_case_table(tmp_path, second_sheet="Scenarios"))
    assert result["state"] == "needs_review"
    assert result["case_table"] is None
    assert "Cases row 8" in result["ambiguous_structure"][0]
    assert "Scenarios row 1" in result["ambiguous_structure"][0]


def test_the_same_parameter_in_two_columns_is_structural_ambiguity(tmp_path):
    header = CASE_HEADER + ["spot"]
    rows = [CASE_ROWS[0] + (101.0,)]
    result = inspect_workbook(build_case_table(tmp_path, header=header, rows=rows))
    assert result["state"] == "needs_review"
    assert any("more than one case-table column" in s for s in result["ambiguous_structure"])


def test_a_workbook_with_neither_shape_says_what_it_could_not_resolve(tmp_path):
    header = ["spot price", "strike price", "model value"]
    rows = [(100, 100, 10.45)]
    result = inspect_workbook(build_case_table(tmp_path, constants=[], header=header, rows=rows))
    assert result["state"] == "needs_review"
    assert result["unresolved"]
    assert "volatility" in result["unresolved"][0]
    assert "black_scholes_merton" in result["unresolved"][0]


def test_a_labels_only_workbook_is_unchanged_by_any_of_this(tmp_path):
    """The whole single-case path has to behave exactly as it did."""
    result = inspect_workbook(build(tmp_path))
    assert result["state"] == "identified"
    assert result["case_table"] is None
    assert result["case_tables"] == []
    assert result["overrides"] == []
    assert sorted(result["suggested_inputs"]) == sorted(
        p for p in ADAPTERS["black_scholes_merton"]["required"])


# ---------------------------------------------------------------------------
# Circular references, and the difference between a broken environment and a
# broken workbook.
# ---------------------------------------------------------------------------

def test_circular_references_are_a_blocked_finding(tmp_path):
    """Excel with alerts off resolves a cycle to whatever iteration leaves
    behind, and that number passes every numeric check downstream. The cycle
    has to be caught statically, before anything trusts a recalculation."""
    book = Workbook()
    sheet = book.active
    sheet["A1"] = "=B1*2"
    sheet["B1"] = "=A1+1"
    sheet["C1"] = 5
    sheet["D1"] = "=C1*2"
    path = tmp_path / "circular.xlsx"
    book.save(path)
    inspection = inspect_workbook(path)
    hits = [b for b in inspection["blocked"] if b.startswith("Circular reference")]
    assert len(hits) == 1
    assert "A1" in hits[0] and "B1" in hits[0]
    assert inspection["state"] == "needs_review"


def test_a_self_referencing_cell_is_its_own_cycle(tmp_path):
    book = Workbook()
    book.active["A1"] = "=A1+1"
    path = tmp_path / "self.xlsx"
    book.save(path)
    inspection = inspect_workbook(path)
    assert any("Circular reference" in b and "A1" in b for b in inspection["blocked"])


def test_excel_environment_faults_are_not_model_verdicts(tmp_path, monkeypatch):
    """A missing Excel, a timeout or an unreadable worker is the machinery
    failing, and must surface as ExcelUnavailable - rerunnable - while the
    worker's own workbook checks stay ordinary model faults."""
    import json as jsonlib
    import subprocess
    from types import SimpleNamespace

    import workbook_execution as we

    monkeypatch.setattr(we, "validate_binding", lambda *a, **k: [])

    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired("worker", 3)
    monkeypatch.setattr(we.subprocess, "run", timed_out)
    with pytest.raises(we.ExcelUnavailable, match="timed out"):
        we.execute_workbook(tmp_path / "b.xlsx", {}, {}, timeout=3)

    garbage = SimpleNamespace(stdout="Fatal: registry corrupt", stderr="traceback tail", returncode=1)
    monkeypatch.setattr(we.subprocess, "run", lambda *a, **k: garbage)
    with pytest.raises(we.ExcelUnavailable, match="unreadable"):
        we.execute_workbook(tmp_path / "b.xlsx", {}, {})

    environment = SimpleNamespace(stdout=jsonlib.dumps({"error": "COM is busy", "category": "environment"}),
                                  stderr="", returncode=1)
    monkeypatch.setattr(we.subprocess, "run", lambda *a, **k: environment)
    with pytest.raises(we.ExcelUnavailable, match="COM is busy"):
        we.execute_workbook(tmp_path / "b.xlsx", {}, {})

    model = SimpleNamespace(stdout=jsonlib.dumps({"error": "Nonnumeric Excel output: value", "category": "model"}),
                            stderr="", returncode=1)
    monkeypatch.setattr(we.subprocess, "run", lambda *a, **k: model)
    with pytest.raises(ValueError, match="Nonnumeric") as caught:
        we.execute_workbook(tmp_path / "b.xlsx", {}, {})
    assert not isinstance(caught.value, we.ExcelUnavailable)


def test_the_sweep_removes_only_stale_recorded_leftovers(tmp_path, monkeypatch):
    """A dead worker's directory goes; a directory young enough to belong to a
    live worker stays. Only recorded PIDs are ever considered for a kill."""
    import json as jsonlib
    import os
    import time

    import workbook_execution as we

    monkeypatch.setattr(we, "EXCEL_TMP", tmp_path / "excel-tmp")
    stale = we.EXCEL_TMP / "moddoc-excel-stale"
    stale.mkdir(parents=True)
    (stale / "pid.json").write_text(jsonlib.dumps({"pid": 999999999}))
    (stale / "submission.xlsx").write_bytes(b"leftover")
    old = time.time() - 3600
    os.utime(stale, (old, old))
    fresh = we.EXCEL_TMP / "moddoc-excel-fresh"
    fresh.mkdir()
    removed = we.sweep_excel_leftovers()
    assert not stale.exists()
    assert fresh.exists()
    assert removed == [str(stale)]


def test_a_corrupt_or_encrypted_workbook_is_a_clear_submission_fault(tmp_path):
    """An encrypted .xlsx is an OLE compound file, not a zip. That is the
    uploader's 422 with a message they can act on, never a raw BadZipFile."""
    fake = tmp_path / "locked.xlsx"
    fake.write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 64)
    with pytest.raises(ValueError, match="corrupt, password-protected"):
        inspect_workbook(fake)


def test_active_content_parts_are_refused_and_passive_parts_are_findings(tmp_path):
    path = build(tmp_path)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("xl/activeX/activeX1.xml", b"<ocx/>")
    with pytest.raises(ValueError, match="ActiveX"):
        inspect_workbook(path)
    passive = build(tmp_path, name="passive.xlsx")
    with zipfile.ZipFile(passive, "a") as archive:
        archive.writestr("customXml/item1.xml", b"<data/>")
    inspection = inspect_workbook(passive)
    assert any("custom XML" in b for b in inspection["blocked"])
    assert inspection["state"] == "needs_review"


def test_truncated_provenance_traces_are_reported_not_silent():
    from workbook_execution import trace_output
    inspection = {"formulas": [{"sheet": "S", "cell": "A1", "formula": "=SUM(B1:AZ9999)",
                                "dependencies": ["B1:AZ9999"]}], "named_ranges": {}}
    notes = []
    visited = trace_output(inspection, {"sheet": "S", "cell": "A1"}, notes)
    assert ("S", "A1") in visited
    assert notes and "were not traced" in notes[0] and "B1:AZ9999" in notes[0]


def test_a_workbook_excel_cannot_open_is_the_submissions_fault_not_the_environments(tmp_path, monkeypatch):
    """openpyxl read the file; Excel refused it (a reserved defined name such as
    R, with the repair prompt suppressed). "Rerun when resolved" sent a reviewer
    to rerun it forever; it is a workbook fault with an action."""
    import json
    import win32com.client
    from workbook_execution import _excel_worker

    book = Workbook(); book.active["A1"] = 1; path = tmp_path / "bad.xlsx"; book.save(path)

    class FakeWorkbooks:
        def Open(self, *args, **kwargs):
            raise RuntimeError("Open method of Workbooks class failed")

    class FakeExcel:
        Workbooks = FakeWorkbooks()
        Hwnd = 0
        Iteration = False
        def Quit(self): pass

    monkeypatch.setattr(win32com.client, "DispatchEx", lambda name: FakeExcel())
    with pytest.raises(ValueError, match="Excel could not open the submitted workbook"):
        _excel_worker({"path": str(path), "binding": {"input_cells": {}, "output_cells": {}},
                       "inputs": {}, "timeout": 5})


# ---------------------------------------------------------------------------
# Repeated formula shapes. A lattice is one shape copied a thousand times;
# sending every copy spent a whole agent budget on reading in a stress run.
# ---------------------------------------------------------------------------

def test_a_computed_result_column_is_not_a_second_declared_column(tmp_path):
    """A case table with a live "Model value" formula column beside a stored
    "Declared value" column: the formulas are the workbook computing each case,
    not the developer's claim, and must not be read as declared outputs."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Book"
    sheet["A1"], sheet["B1"] = "valuation date", "2026-01-02"
    for c, header in enumerate(["Trade", "Spot", "Strike", "Volatility", "Model value", "Declared value"], 1):
        sheet.cell(3, c, header)
    for r, (spot, strike, vol, declared) in enumerate([(100, 95, .2, 9.1), (100, 105, .25, 6.2)], 4):
        sheet.cell(r, 1, f"T-{r}")
        sheet.cell(r, 2, spot); sheet.cell(r, 3, strike); sheet.cell(r, 4, vol)
        sheet.cell(r, 5, f"=B{r}-C{r}+D{r}")
        sheet.cell(r, 6, declared)
    path = tmp_path / "book.xlsx"
    book.save(path)
    (table,) = inspect_workbook(path)["case_tables"]
    assert table["declared_column"] == "F" and table["duplicate_declared"] == []
    assert table["computed_columns"] == ["E"]
    assert [row["declared"] for row in table["rows"]] == [9.1, 6.2]
    assert not any("not a number" in b for row in table["rows"] for b in row["blockers"])


def test_a_formula_shape_is_its_references_relative_to_its_cell():
    from workbook_execution import formula_pattern
    assert formula_pattern("=A3*(1+$B$1)^3", 3, 2) == "=R[0]C[-1]*(#+R1C2)^#"
    assert formula_pattern("=A4*(1+$B$1)^4", 4, 2) == formula_pattern("=A3*(1+$B$1)^3", 3, 2)
    assert formula_pattern("='Leg 3M'!L9+Curves!B$2", 1, 1) == "='Leg 3M'!R[8]C[11]+Curves!R2C[1]"
    assert formula_pattern("=SUM(B3:B42)", 1, 5) == "=SUM(R[2]C[-3]:R[41]C[-3])"


def test_a_repeated_formula_shape_is_sent_once_with_its_count(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Grid"
    sheet["A1"], sheet["B1"] = "Rate", 0.05
    for r in range(3, 43):
        sheet[f"A{r}"], sheet[f"B{r}"] = r, f"=A{r}*(1+$B$1)^{r}"
    sheet["D1"], sheet["E1"] = "Total", "=SUM(B3:B42)"
    path = tmp_path / "grid.xlsx"
    book.save(path)
    result = inspect_workbook(path)
    evidence = result["workbook_evidence"]
    (shape,) = evidence["repeated_formulas"]
    assert shape["count"] == 40 and shape["range"] == "B3:B42" and shape["examples"] == ["B3", "B4", "B42"]
    assert shape["pattern"] == "=R[0]C[-1]*(#+R1C2)^#"
    cells = {c["cell"] for c in evidence["cells"]}
    assert {"B3", "B4", "B42", "E1", "A20"} <= cells, "every stored value and each distinct formula stays"
    assert "B20" not in cells and evidence["summarised_cells"] == 37
    assert not evidence["truncated"], "summarised is complete, not truncated"
    assert len(result["formulas"]) == 41, "the tracer still walks every formula"


def test_a_short_table_is_sent_cell_by_cell():
    from workbook_execution import REPEAT_THRESHOLD, compact_evidence
    gathered = [({"sheet": "S", "cell": f"B{r}", "value": f"=A{r}*2", "type": "f"}, False, r, 2)
                for r in range(1, REPEAT_THRESHOLD)]
    kept, repeated, summarised = compact_evidence(gathered)
    assert len(kept) == REPEAT_THRESHOLD - 1 and repeated == [] and summarised == 0


def test_a_fifty_step_lattice_fits_the_evidence_whole(tmp_path):
    import importlib.util
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("stress", root / "samples" / "build_stress_workbooks.py")
    stress = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stress)
    book = Workbook()
    stress.k08_crr_put_european(book)
    path = tmp_path / "tree.xlsx"
    book.save(path)
    evidence = inspect_workbook(path)["workbook_evidence"]
    cells = {(c["sheet"], c["cell"]) for c in evidence["cells"]}
    assert not evidence["truncated"] and len(evidence["cells"]) < 200
    assert ("Tree", "B2") in cells and ("Inputs", "B30") in cells and ("Inputs", "B13") in cells
    assert sum(s["count"] for s in evidence["repeated_formulas"]) > 1300


def build_noise_first(tmp_path, *, pricer_reads_noise=False):
    """A large market-data sheet ahead of a small pricer, as in the stress
    workbook whose model was crowded out of the evidence entirely."""
    book = Workbook()
    data = book.active
    data.title = "MarketData"
    for r in range(1, 301):
        for c in range(1, 31):
            data.cell(r, c, 100 + (r * 7 + c * 13) % 97 / 3)
    pricer = book.create_sheet("Pricer")
    pricer["A1"], pricer["B1"] = "Spot", 100
    pricer["A2"], pricer["B2"] = "Volatility", 0.2
    pricer["A3"], pricer["B3"] = "Value", "=B1*NORM.S.DIST(B2,TRUE)" + ("+MarketData!A1*0" if pricer_reads_noise else "")
    path = tmp_path / "noise.xlsx"
    book.save(path)
    return path


def test_a_large_sheet_no_formula_reads_is_sampled_not_listed(tmp_path):
    from workbook_execution import UNREFERENCED_SAMPLE_CELLS
    evidence = inspect_workbook(build_noise_first(tmp_path))["workbook_evidence"]
    sheets = [c["sheet"] for c in evidence["cells"]]
    assert sheets.count("MarketData") == UNREFERENCED_SAMPLE_CELLS and sheets.count("Pricer") == 6
    (summary,) = evidence["unreferenced_sheets"]
    assert summary["sheet"] == "MarketData" and summary["cells"] == 9000 and summary["range"] == "A1:AD300"
    assert not evidence["truncated"], "a described sheet is complete evidence, not truncation"


def test_when_evidence_must_be_cut_the_model_sheet_goes_first(tmp_path):
    """The pricer reads the data sheet, so the data sheet is listed in full
    and the size limit applies: the pricer's cells survive the cut."""
    evidence = inspect_workbook(build_noise_first(tmp_path, pricer_reads_noise=True),
                                evidence_limit=100)["workbook_evidence"]
    assert evidence["unreferenced_sheets"] == [] and evidence["truncated"]
    cells = {(c["sheet"], c["cell"]) for c in evidence["cells"]}
    assert {("Pricer", "B1"), ("Pricer", "B2"), ("Pricer", "B3")} <= cells
    assert evidence["cells"][0]["sheet"] == "Pricer"


def test_a_small_workbook_keeps_its_sheet_order(tmp_path):
    book = Workbook()
    book.active.title = "Notes"
    book.active["A1"] = "read me"
    pricer = book.create_sheet("Pricer")
    pricer["A1"], pricer["B1"] = "Spot", 100
    pricer["A2"], pricer["B2"] = "Value", "=B1*2"
    path = tmp_path / "small.xlsx"
    book.save(path)
    evidence = inspect_workbook(path)["workbook_evidence"]
    assert [c["sheet"] for c in evidence["cells"]] == ["Notes", "Pricer", "Pricer", "Pricer", "Pricer"]


def test_a_long_case_table_lists_its_first_and_last_rows(tmp_path):
    from workbook_execution import CASE_ROWS_LISTED_FIRST
    rows = [(100 + i, 100, 0.2, 0.05, 0.0, 10.0 + i) for i in range(40)]
    evidence = inspect_workbook(build_case_table(tmp_path, rows=rows))["workbook_evidence"]
    (summary,) = evidence["case_rows"]
    assert summary["rows"] == 40 and summary["range"] == "A9:F48"
    assert summary["rows_listed"] == list(range(9, 9 + CASE_ROWS_LISTED_FIRST)) + [48]
    listed_rows = {int(c["cell"][1:]) for c in evidence["cells"] if c["sheet"] == "Cases" and c["cell"][0] in "ABCDEF"}
    assert 20 not in listed_rows and {9, 13, 48} <= listed_rows
    assert not evidence["truncated"]


def test_an_empty_case_table_cell_is_listed_so_the_gap_can_be_cited(tmp_path):
    rows = [(100, 100, 0.2, 0.05, 0.0, 10.450584), (110, 100, None, 0.05, 0.0, None)]
    evidence = inspect_workbook(build_case_table(tmp_path, rows=rows))["workbook_evidence"]
    blanks = {c["cell"]: c for c in evidence["cells"] if c["type"] == "blank"}
    assert set(blanks) == {"C10", "F10"} and blanks["C10"]["value"] is None


def test_an_empty_slot_beside_an_input_label_is_listed_but_not_beside_a_value(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Pricer"
    sheet["A1"] = "Volatility"                      # the value is missing
    sheet["A2"], sheet["B2"] = "Unit", "currency"   # "currency" also reads as a label
    sheet["A4"], sheet["B4"], sheet["C4"] = "Year", "Discount factor", "Survival"  # a header row
    sheet["A5"], sheet["B5"] = "Value", "=1+1"
    path = tmp_path / "gaps.xlsx"
    book.save(path)
    blanks = [c["cell"] for c in inspect_workbook(path)["workbook_evidence"]["cells"] if c["type"] == "blank"]
    assert blanks == ["B1"]
