"""Equations are typeset, sanitised, and never silently replaced by pseudo-code.

Reports printed the implemented families' formulas as plain text because the
templates carried none as LaTeX; researched formulas were typeset in inline
style at script size; and the converter copied text-mode arguments through
verbatim, so LaTeX written from a web page could put a live <script> into a
report served from the workbench's own origin.
"""
from __future__ import annotations

import re

import pytest

import math_render as mr
from model_documentation import FAMILY_CONTENT, template_latex


def test_an_equation_is_typeset_in_block_display():
    html = mr.equation_block(r"d_1 = \frac{\ln(S/K)}{\sigma\sqrt{T}}")
    assert html.startswith('<div class="equation"><math') and 'display="block"' in html
    assert "<mfrac>" in html


@pytest.mark.parametrize("latex", [r"$x^2$", r"\[x^2\]", r"\(x^2\)", r"$$x^2$$"])
def test_math_delimiters_stored_with_the_formula_are_removed(latex):
    assert "$" not in mr.to_mathml(latex) and "\\" not in mr.to_mathml(latex)
    assert "<msup>" in mr.to_mathml(latex)


def test_markup_inside_text_mode_is_escaped_not_executed():
    html = mr.to_mathml(r"\text{<script>alert(1)</script>} + \mathrm{<img src=x onerror=alert(1)>}")
    tags = set(re.findall(r"</?([A-Za-z][\w.:-]*)", html))
    assert tags <= mr.ELEMENTS, f"non-MathML tags survived: {tags - mr.ELEMENTS}"
    assert not re.search(r"\s(on\w+|href|src|style)\s*=", html), "an attribute outside the whitelist survived"
    assert "alert(1)" in html, "the text itself stays, escaped"


def test_links_and_handlers_never_survive():
    html = mr.to_mathml(r"\href{javascript:alert(1)}{y}")
    assert "href" not in html and "javascript" not in html
    assert "<mi>y</mi>" in html


def test_output_that_is_not_well_formed_xml_is_still_typeset_safely():
    """`\\text{AT&T}` yields a bare ampersand; a parse-based sanitiser would drop it."""
    html = mr.to_mathml(r"\text{AT&T} < 1")
    assert "AT&amp;T" in html and "<mtext>" in html


def test_a_formula_that_cannot_be_typeset_shows_its_source_and_says_so(monkeypatch):
    def refuse(*args, **kwargs): raise ValueError("unsupported")
    monkeypatch.setattr("latex2mathml.converter.convert", refuse)
    html = mr.equation_block(r"\foo{<b>x</b>}")
    assert 'class="equation unrendered"' in html and "could not be typeset" in html
    assert "&lt;b&gt;" in html and "<b>" not in html


def test_plain_text_without_latex_is_escaped():
    assert mr.equation_block(None, "V = a < b") == '<div class="equation plain">V = a &lt; b</div>'


@pytest.mark.parametrize("family", sorted(FAMILY_CONTENT))
def test_every_implemented_family_equation_has_latex_that_typesets_completely(family):
    for equation in FAMILY_CONTENT[family]()["equations"]:
        assert equation.get("latex"), f"{family}: {equation['name']} has no LaTeX"
        mathml = mr.to_mathml(equation["latex"])
        assert mathml and 'display="block"' in mathml, equation["name"]
        visible = re.sub(r"<[^>]+>", "", mathml)
        assert not re.search(r"\\[A-Za-z]+", visible), f"{equation['name']}: a command leaked as text"
        assert template_latex(equation["expression"]) == equation["latex"]


def test_a_report_frozen_before_the_templates_had_latex_is_still_typeset():
    """The stored snapshot carries the plain expression alone; the renderer
    typesets it from the template whose expression it exactly is."""
    from analysis_report import equation_html
    frozen = {"name": "Up-move probability", "expression": "p = (1 - d) / (u - d)", "interpretation": ""}
    assert "<mfrac>" in equation_html(frozen)
    # An expression no template owns is typeset from its shorthand when the
    # whole of it parses as one formula, and shown as prose when it does not.
    unknown = {"name": "x", "expression": "q = r / s", "interpretation": ""}
    assert equation_html(unknown).startswith('<div class="equation"><math') and "<mi>q</mi>" in equation_html(unknown)
    words = {"name": "y", "expression": "see the card for the payoff", "interpretation": ""}
    assert equation_html(words) == '<div class="equation plain">see the card for the payoff</div>'


# ---------------------------------------------------------------------------
# Formulas quoted in prose - the templates' own interpretations and
# methodology, researched card text, and the workbench's card view - are
# typeset wherever they are drawn, not printed as source.
# ---------------------------------------------------------------------------

def _delimited_spans(text):
    return re.findall(r"\\\((.+?)\\\)", text)


@pytest.mark.parametrize("family", sorted(FAMILY_CONTENT))
def test_every_formula_the_templates_quote_in_prose_typesets(family):
    content = FAMILY_CONTENT[family]()
    lines = [e["interpretation"] for e in content["equations"]] + content["methodology"] + content["assumptions"] + content["limitations"]
    quoted = 0
    for line in lines:
        html = mr.prose(line)
        assert 'class="unrendered"' not in html, line
        assert "<script" not in html
        spans = _delimited_spans(line)
        quoted += len(spans)
        assert r"\(" not in html and html.count("<math") >= len(spans), f"a formula was left as source in {line!r}"
        visible = re.sub(r"<[^>]+>", "", html)
        assert not re.search(r"\\[A-Za-z]+", visible), f"a command leaked as text in {line!r}"
    assert quoted, f"{family}: the templates quote no formula in prose"


def test_the_analysis_report_typesets_prose_in_every_section_it_draws_it():
    from analysis_report import paras, prose
    assert "<math" in paras([{"text": "the up factor u = exp(σ√Δt) sets the move", "basis": "researched", "evidence_refs": ["S1"]}])
    assert "<math" in prose(r"where \(D = e^{-r\,\Delta t}\) discounts one step")
    assert "<math" not in paras(["Inputs describe consistent currency, units and settlement conventions."])


def test_the_source_report_template_typesets_card_prose_and_latex_free_equations():
    from conftest import make_card
    from report_templates import render_report
    card = make_card("Black-Scholes-Merton")
    card["equations"] = [
        {"label": "Call value", "definition": "C = S*N(d1) - K*exp(-r*T)*N(d2)", "evidence_refs": card["sources"][0]["id"]},
        {"label": "Caplet", "definition": r"each caplet is worth $N\,\tau\,P(t,T_{i+1})[F N(d_1) - K N(d_2)]$ per unit",
         "latex": r"V = N\,\tau\,P(t,T_{i+1})\left[F\,N(d_1) - K\,N(d_2)\right]", "evidence_refs": card["sources"][0]["id"]},
    ]
    card["methodology"] = [{"label": "up factor", "definition": "set UpFactor = exp(σ√Δt) and DownFactor = 1/UpFactor", "order": 1,
                            "evidence_refs": card["sources"][0]["id"]}]
    html = render_report({"template": "black_scholes", "card_snapshot": card,
                          "submission": {"original_name": "s.xlsx", "workbook_sha256": "a" * 64},
                          "run": {"state": "blocked", "adapter": "black_scholes_merton", "inputs": {}, "comparisons": [], "blockers": []},
                          "review_status": "Draft", "created_at": "2026-10-07T00:00:00+00:00"})
    assert html.count('<div class="equation"><math') == 2, "the LaTeX-free equation is drawn in display from its definition"
    assert "C = S*N(d1)" not in html and "exp(σ√Δt)" not in html and "$N" not in html
    assert "<msqrt>" in html


def test_the_workbench_export_carries_typeset_definitions_and_latex_free_equations():
    """The page draws what the export typeset: a definition that quotes a
    formula, and an equation a researcher recorded without LaTeX."""
    import model_graph as mg
    from conftest import make_record
    record = make_record("Shorthand model", definition="prices a call as C = S*N(d1) - K*e^(-rT)*N(d2) under lognormal spot")
    record["equations"] = [{"local_name": "CallValue", "label": "Call value",
                            "definition": "C = S*N(d1) - K*exp(-r*T)*N(d2)"}]
    record["methodology"][0]["definition"] = "set UpFactor = exp(σ√Δt) and DownFactor = 1/UpFactor"
    mg.write_record(record)
    model = next(m for m in mg.export_view_data()["models"] if m["label"] == "Shorthand model")
    assert "<math" in model["definition_html"] and "<msup>" in model["definition_html"]
    equation = model["equations"][0]
    assert not equation.get("latex") and equation["mathml"].startswith("<math") and "<mfrac>" not in equation["mathml"]
    assert "<msqrt>" in model["methodology"][0]["definition_html"]
    assert "definition_html" not in equation or "<math" in equation["definition_html"]
