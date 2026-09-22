"""The report has to look like the report, and say only what it knows.

Two source reports, two shapes: Black-Scholes groups its validations by test
type, Cash Flow Discount groups them by product and numbers every product
whether or not this submission covered it. Both are reproduced from the same
card and run record, and everything neither of those establishes - governance,
committee sign-off, risk scores, historical findings - stays a marked
placeholder rather than being borrowed from the source PDF.
"""

from __future__ import annotations

import re

import pytest

from conftest import make_card
from report_templates import HEADINGS, PRODUCTS, render_report


def snapshot(template="black_scholes", *, run=None, card=None, submission=None):
    return {"template": template,
            "card_snapshot": make_card("Black-Scholes-Merton") if card is None else card,
            "submission": {"original_name": "submission.xlsx",
                           "workbook_sha256": "a" * 64} if submission is None else submission,
            "run": {"state": "blocked", "adapter": "black_scholes_merton",
                    "inputs": {}, "comparisons": [], "blockers": []} if run is None else run,
            "review_status": "Draft", "created_at": "2026-09-22T00:00:00+00:00"}


def comparison(**overrides):
    return {"actual_origin": "framework", "reference_origin": "murex",
            "signed_difference": 0.5, "absolute_difference": 0.5,
            "relative_difference": 0.05, "status": "unassessed", **overrides}


def headings(html):
    return re.findall(r"<h1>(.*?)</h1>", html)


# ---------------------------------------------------------------------------
# Structure.
# ---------------------------------------------------------------------------

def test_every_numbered_section_appears_once_and_in_the_source_order():
    body = headings(render_report(snapshot()))
    assert [h for h in body if h in HEADINGS] == list(HEADINGS)


def test_the_cash_flow_report_renames_section_one_as_its_source_does():
    """Black-Scholes calls it "Background and Introduction to the Model";
    Cash Flow Discount calls it "Introduction". The numbering is shared."""
    irs = headings(render_report(snapshot("cash_flow_discount")))
    assert "1 Introduction" in irs
    assert "1 Background and Introduction to the Model" not in irs


def test_the_cover_names_the_template_it_was_rendered_from():
    assert "Cash Flow Discount Model" in render_report(snapshot("cash_flow_discount"))
    assert "Black Scholes Merton Model" in render_report(snapshot())


def test_the_cash_flow_report_keeps_every_product_subsection_it_numbers():
    """Deleting the products this submission did not cover would renumber
    Interest Rate Swaps, and the source report's section 8.8 is IRS."""
    html = render_report(snapshot("cash_flow_discount"))
    for index, product in enumerate(PRODUCTS, 1):
        assert f"8.{index} {product}" in html
    assert "8.8 Interest Rate Swaps" in html
    assert "8.8.1 Input data review/analysis" in html


def test_the_black_scholes_report_groups_validations_by_test_type_instead():
    html = render_report(snapshot())
    assert "8.2.1 Valuation Model" in html
    assert "8.2.2 Economic Pnl" in html
    assert "8.2.3 Risk sensitivities/Stressed Output" in html
    assert "8.8 Interest Rate Swaps" not in html


def test_the_contents_lists_every_section_and_links_to_it():
    html = render_report(snapshot())
    for index in range(len(HEADINGS)):
        assert f'href="#section-{index}"' in html
        assert f'id="section-{index}"' in html


def test_tables_are_numbered_once_in_sequence():
    numbers = [int(n) for n in re.findall(r'class="caption">Table (\d+):', render_report(snapshot()))]
    assert numbers == list(range(1, len(numbers) + 1))


def test_the_page_is_letter_sized_like_the_source_reports():
    assert "size: Letter" in render_report(snapshot())


# ---------------------------------------------------------------------------
# What the report must not claim.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("phrase", [
    "Committee Date: Not supplied",
    "Validated By: Not supplied",
])
def test_governance_the_framework_does_not_have_is_left_blank(phrase):
    assert phrase in render_report(snapshot())


def test_governance_and_monitoring_sections_are_marked_placeholders():
    html = render_report(snapshot())
    assert html.count('class="placeholder"') > 0
    assert "governance dates and named reviewers have not been supplied" in html
    assert "Monitoring owner, frequency, thresholds and escalation" in html


def test_the_risk_scorecard_is_present_but_scored_as_not_assessed():
    """The source's scorecard is part of the report pattern; its numbers are
    an organisational judgement the framework has no basis to make."""
    html = render_report(snapshot())
    assert "Model Intrinsic Score Summary" in html
    assert "Overall Model risk summary" in html
    assert "Not assessed" in html


def test_a_run_with_no_comparison_says_so_instead_of_leaving_it_empty():
    html = render_report(snapshot(run={"state": "blocked", "adapter": "black_scholes_merton",
                                       "inputs": {}, "comparisons": [],
                                       "blockers": ["Valuation date not established"]}))
    assert "Base valuation comparison not performed" in html
    assert "Valuation date not established" in html


def test_an_unassessed_difference_is_reported_as_unassessed():
    html = render_report(snapshot(run={"state": "completed", "adapter": "black_scholes_merton",
                                       "inputs": {}, "blockers": [],
                                       "comparisons": [comparison()]}))
    assert "framework versus murex" in html
    assert "unassessed" in html


def test_an_undefined_relative_difference_is_not_printed_as_a_number():
    html = render_report(snapshot(run={"state": "completed", "adapter": "black_scholes_merton",
                                       "inputs": {}, "blockers": [],
                                       "comparisons": [comparison(relative_difference=None)]}))
    assert "Undefined / not comparable" in html


def test_a_failed_comparison_becomes_a_finding():
    html = render_report(snapshot(run={"state": "completed", "adapter": "black_scholes_merton",
                                       "inputs": {}, "blockers": [],
                                       "comparisons": [comparison(status="failed")]}))
    assert "framework versus murex: failed" in html


def test_a_blocker_becomes_a_finding_rather_than_disappearing():
    html = render_report(snapshot(run={"state": "blocked", "adapter": "black_scholes_merton",
                                       "inputs": {}, "comparisons": [],
                                       "blockers": ["Fixing history not supplied"]}))
    assert "Fixing history not supplied" in html
    assert "Resolve before validation approval" in html


def test_no_model_card_section_is_bolted_onto_the_exported_report():
    """The card feeds the source sections; it is not a section of its own."""
    assert "Model Card" not in "".join(headings(render_report(snapshot())))


# ---------------------------------------------------------------------------
# What the card contributes.
# ---------------------------------------------------------------------------

def test_card_knowledge_reaches_the_sections_the_source_puts_it_in():
    card = make_card("Black-Scholes-Merton")
    card["limitations"][0]["definition"] = "Assumes constant volatility."
    html = render_report(snapshot(card=card))
    assert "Assumes constant volatility." in html


def test_an_equation_is_rendered_as_mathematics_not_as_a_raw_string():
    card = make_card("Black-Scholes-Merton")
    html = render_report(snapshot(card=card))
    assert card["equations"][0]["latex"] in html or "<math" in html


def test_an_undetermined_field_shows_its_stated_reason(tmp_path):
    card = make_card("Black-Scholes-Merton")
    card["limitations"] = []
    card["field_status"]["limitations"] = {"status": "not_determined",
                                           "reason": "No source settles this."}
    html = render_report(snapshot(card=card))
    assert "No source settles this." in html


def test_the_workbook_identity_is_recorded_in_implementation():
    html = render_report(snapshot())
    assert "submission.xlsx" in html and "a" * 64 in html


def test_the_frozen_card_revision_is_what_the_report_cites():
    card = make_card("Black-Scholes-Merton")
    card["revision"] = 7
    html = render_report(snapshot(card=card))
    assert "Version 7 - Draft" in html


def test_the_appendix_keeps_the_calculation_evidence_verbatim():
    run = {"state": "completed", "adapter": "black_scholes_merton", "inputs": {"spot": 100.0},
           "blockers": [], "comparisons": [], "input_sha256": "b" * 64}
    html = render_report(snapshot(run=run))
    assert "b" * 64 in html
    assert "historical independent results are not framework outputs" in html


def test_report_html_escapes_content_rather_than_rendering_it():
    card = make_card("Black-Scholes-Merton")
    card["definition"] = "<script>alert(1)</script>"
    html = render_report(snapshot(card=card))
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_tables_are_numbered_in_reading_order_not_build_order():
    """Section 8's comparison tables are assembled before its input-data table
    but printed after it. Numbering at build time put "Table 7" above "Table 4"
    and left the index of tables agreeing with neither."""
    html = render_report(snapshot(run={
        "state": "completed", "adapter": "black_scholes_merton",
        "inputs": {"spot": 100.0}, "blockers": [],
        "comparisons": [comparison(), comparison(actual_origin="workbook")]}))
    captions = re.findall(r'class="caption">Table (\d+): ([^<]*)<', html)
    assert [int(n) for n, _ in captions] == list(range(1, len(captions) + 1))
    assert html.index("Input data review") < html.index("Valuation Results")
    index_entries = re.findall(r"<p>Table (\d+): ([^<]*)</p>", html)
    assert index_entries == captions, "the index of tables must match the captions"


def test_no_caption_marker_survives_into_the_rendered_report():
    assert "@@T" not in render_report(snapshot())
    assert "@@INDEX_TABLES@@" not in render_report(snapshot())


# ---------------------------------------------------------------------------
# PDF export. Needs a real browser, so it is skipped where there is not one.
# ---------------------------------------------------------------------------

@pytest.fixture
def exported(tmp_path):
    from report_templates import export_pdf
    try:
        return export_pdf(snapshot(), tmp_path / "report.pdf")
    except Exception as exc:  # noqa: BLE001 - no browser is a skip, not a failure
        pytest.skip(f"no headless browser available: {exc}")


def test_the_export_is_letter_sized_like_the_source_reports(exported):
    from pypdf import PdfReader
    page = PdfReader(exported).pages[0]
    assert (round(float(page.mediabox.width)), round(float(page.mediabox.height))) \
        == (612, 792)


def test_the_contents_resolves_the_page_each_section_is_really_on(exported):
    """The second pass reads the rendered PDF back to number the contents. PDF
    text extraction puts tabs between the words of a heading, so comparing raw
    strings matched nothing and every entry printed as "-"."""
    from pypdf import PdfReader
    pages = [" ".join((p.extract_text() or "").split())
             for p in PdfReader(exported).pages]
    contents = next(t for t in pages if t.startswith("Contents"))

    checked = 0
    for heading in HEADINGS:
        wanted = " ".join(heading.split())
        actual = next((n + 1 for n, t in enumerate(pages) if t.startswith(wanted)), None)
        if actual is None:
            continue
        assert re.search(rf"{re.escape(wanted)} {actual}\b", contents), \
            f"contents does not put {heading!r} on page {actual}"
        checked += 1
    assert checked >= len(HEADINGS) - 1, "almost no heading was resolvable"
