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
