"""Documentation is a deliverable in every state, and it never overstates one.

A complete swap must yield a technically complete document - equations,
methodology, a sourced input dictionary and reproducibility hashes - while an
incomplete submission keeps its documentation explicitly partial, listing every
unresolved gap instead of inventing conventions or ownership. The rendered
report has to carry the same story: every section heading, executed outcomes
and blocked outcomes alike, and the partial-documentation notice when gaps
remain.
"""

from __future__ import annotations

from conftest import (UNPRICED_ADAPTER, UNPRICED_FAMILY, make_swap_submission,
                      make_unpriced_inputs)
from model_documentation import build_documentation
from model_validation import run_validation
from analysis_report import HEADINGS
from report_templates import render_report


def documentation_for(submission, **kwargs):
    validation = run_validation(submission, **kwargs)
    return build_documentation(submission, validation, {}), validation


def test_a_complete_swap_documents_completely():
    documentation, validation = documentation_for(make_swap_submission())
    assert documentation["completeness"]["technical"] == "complete"
    assert documentation["completeness"]["gaps"] == []
    assert len(documentation["equations"]) >= 5
    assert any("floating" in e["name"].lower() for e in documentation["equations"])
    parameters = {row["parameter"]: row for row in documentation["inputs"]}
    assert parameters["currency"]["source"] == "Trade!B8"
    assert parameters["legs[0].rate"]["unit"] == "decimal annual rate"
    # Findings mirror the validation record exactly: here the one blocked
    # recalculation, and nothing invented alongside it.
    assert [f["test"] for f in documentation["findings"]] == ["workbook_recalculation"]
    assert documentation["governance"]["reviewed_by"] == "Not supplied"
    assert documentation["workbook_sha256"] == "0" * 64
    assert documentation["specification_sha256"] and documentation["validation_sha256"]


def test_missing_inputs_keep_documentation_explicitly_partial():
    inputs = make_swap_submission()["specification"]["inputs"]
    inputs.pop("legs")
    inputs.pop("settlement_date")
    submission = make_swap_submission(inputs=inputs, identity_basis="presumed")
    documentation, validation = documentation_for(submission)
    assert documentation["completeness"]["technical"] == "partial"
    gaps = documentation["completeness"]["gaps"]
    assert any("Missing input: legs" in gap for gap in gaps)
    assert "Model identity remains unconfirmed" in gaps
    # Only supplied inputs reach the dictionary; nothing is filled in for them.
    assert not any(row["parameter"].startswith("legs") for row in documentation["inputs"])
    blocked = {f["test"] for f in documentation["findings"]}
    assert "base_valuation" in blocked and "independent_repricing" in blocked


def test_a_futures_lattice_documents_its_own_rules_and_names_its_cross_check():
    """The document states the lattice the framework actually ran - its
    up-probability, smoothing and premium style - and says in plain words that
    QuantLib's tree is the cross-check, not the reference."""
    from conftest import make_tree_submission
    documentation, validation = documentation_for(make_tree_submission())
    assert documentation["content_basis"] == "implemented"
    assert documentation["scope"] == "CRR binomial option on futures"
    names = [e["name"] for e in documentation["equations"]]
    assert "Up-move probability" in names and "Terminal smoothing" in names
    assert any("(1 - d)/(u - d)" in text or "(1 - d) / (u - d)" in text for text in
               [e["expression"] for e in documentation["equations"]] + documentation["limitations"])
    assert any("cross-check" in text for text in documentation["limitations"])
    assert not any("d1" in e["expression"] for e in documentation["equations"])
    snapshot = {"template": "model_validation", "documentation": documentation,
                "run": {"id": "run-tree", "validation": validation},
                "submission": {"specification": make_tree_submission()["specification"],
                               "original_name": "futures_option_tree.xlsx"}}
    html = render_report(snapshot)
    assert "framework_crr_lattice+quantlib_black (QuantLib 1.43)" in html
    assert "per_unit_futures_style" in html


def test_an_unpriced_family_never_borrows_another_familys_equations():
    """A hazard-rate CDS documented with Black-Scholes equations would be the
    exact fabrication this layer exists to refuse. The document still renders
    completely, carrying the coverage gap instead."""
    submission = make_swap_submission(inputs=make_unpriced_inputs(),
                                      specification={"adapter": UNPRICED_ADAPTER},
                                      inferred_model_name="Hazard-rate CDS")
    documentation, validation = documentation_for(submission)
    assert documentation["equations"] == []
    assert documentation["content_basis"] == "coverage_gap"
    assert documentation["completeness"]["technical"] == "partial"
    assert any(UNPRICED_FAMILY in gap for gap in documentation["completeness"]["gaps"])
    assert documentation["scope"] == "Hazard-rate CDS"
    snapshot = {"template": "model_validation", "documentation": documentation,
                "run": {"id": "run-cds", "validation": validation},
                "submission": {"specification": submission["specification"],
                               "original_name": submission["original_name"]}}
    html = render_report(snapshot)
    assert UNPRICED_FAMILY in html
    assert "d1" not in html.split("Mathematical specification")[1].split("Calculation methodology")[0]


def test_the_rendered_report_carries_every_section_and_outcome():
    submission = make_swap_submission()
    documentation, validation = documentation_for(submission)
    snapshot = {"template": "model_validation", "documentation": documentation,
                "run": {"id": "run-1", "validation": validation},
                "submission": {"specification": submission["specification"],
                               "original_name": submission["original_name"]}}
    html = render_report(snapshot)
    for heading in HEADINGS:
        assert heading in html, heading
    assert "PASSED" in html and "BLOCKED" in html
    assert "93,416.76682194" in html
    assert "complete_floating_irs.xlsx" in html
    assert "no model approval granted" in html


def test_partial_documentation_is_announced_on_the_report_itself():
    inputs = make_swap_submission()["specification"]["inputs"]
    inputs.pop("legs")
    submission = make_swap_submission(inputs=inputs)
    documentation, validation = documentation_for(submission)
    snapshot = {"template": "model_validation", "documentation": documentation,
                "run": {"id": "run-2", "validation": validation},
                "submission": {"specification": submission["specification"],
                               "original_name": submission["original_name"]}}
    html = render_report(snapshot)
    assert "Documentation remains partial" in html
    assert "Missing input: legs" in html


# ---------------------------------------------------------------------------
# Card-sourced enrichment: researched content documents, cites and discloses -
# and never unblocks a number.
# ---------------------------------------------------------------------------

def test_card_content_maps_only_complete_fields_with_citations(card_builder):
    from model_documentation import card_content
    body = card_content(card_builder("Hazard-rate CDS"))
    assert body["equations"]
    assert all(e["basis"] == "researched" and e["evidence_refs"] for e in body["equations"])
    assert all(m["basis"] == "researched" for m in body["methodology"])
    incomplete = card_builder("Hazard-rate CDS", not_determined=("equations",))
    assert card_content(incomplete)["equations"] == []
    assert card_content({})["methodology"] == []


def test_a_known_unpriced_family_documents_from_the_researched_card(card_builder):
    from analysis_report import entry_text
    submission = make_swap_submission(inputs=make_unpriced_inputs(),
                                      specification={"adapter": UNPRICED_ADAPTER},
                                      inferred_model_name="Hazard-rate CDS")
    validation = run_validation(submission)
    documentation = build_documentation(submission, validation, card_builder("Hazard-rate CDS"))
    assert documentation["content_basis"] == "researched"
    assert documentation["equations"] and documentation["equations"][0]["evidence_refs"]
    assert any("numerical pricing tests remain blocked" in entry_text(l).lower()
               for l in documentation["limitations"])
    # Researched documentation is content, not a fabricated implementation:
    # the coverage gap stops being a missing-methodology gap, and numerics
    # stay blocked regardless of card quality.
    assert not any("No implemented methodology" in gap for gap in documentation["completeness"]["gaps"])
    snapshot = {"template": "model_validation", "documentation": documentation,
                "run": {"id": "run-cds-card", "validation": validation},
                "submission": {"specification": submission["specification"],
                               "original_name": submission["original_name"]}}
    html = render_report(snapshot)
    assert "Source-backed research" in html
    assert "not an implemented pricing path" in html
    assert "BLOCKED" in html


def test_a_vba_project_is_a_stated_limitation_of_the_documentation():
    from conftest import make_swap_submission
    from model_documentation import build_documentation
    from model_validation import run_validation
    submission = make_swap_submission(macro_project={"part": "xl/vbaProject.bin", "bytes": 2048})
    documentation = build_documentation(submission, run_validation(submission), {})
    texts = [l["text"] if isinstance(l, dict) else l for l in documentation["limitations"]]
    assert any("VBA project (2,048 bytes) that was never executed" in t for t in texts)
    assert documentation["completeness"]["technical"] == "complete", "a macro project is not a documentation gap"


def test_guidance_that_steered_the_identification_is_disclosed_in_the_report():
    submission = make_swap_submission()
    submission["reviewer_guidance"] = [
        {"by": "A Reviewer", "text": "The swap is on the Trade sheet", "at": "2026-10-12T09:00:00+00:00", "source": "submission"},
        {"by": "B Reviewer", "text": "B7 is the fixed rate", "at": "2026-10-12T09:05:00+00:00"}]
    documentation, validation = documentation_for(submission)
    assert [(g["by"], g["source"]) for g in documentation["identity"]["guidance"]] == [
        ("A Reviewer", "submission"), ("B Reviewer", "correction")]
    html = render_report({"template": "model_validation", "documentation": documentation,
                          "run": {"validation": validation, "id": "run"},
                          "submission": submission, "created_at": "2026-10-12T09:10:00+00:00"})
    assert "Identification was guided by A Reviewer, with the workbook" in html
    assert "The swap is on the Trade sheet" in html and "B Reviewer, in a correction" in html
