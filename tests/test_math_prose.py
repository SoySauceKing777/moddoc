"""Agent prose that quotes formulas is typeset by parsing, never by guessing.

The identification agent's evidence notes quote the workbook's cell formulas
(Excel notation) and restate them mathematically (a shorthand). Printed as
text both read as pseudo-code. A quoted span is recognised only when the
whole of it parses as one expression: Excel spans become code, symbolic
spans become MathML, and anything else - a span the parser refuses, or one
that uses prose words as operands - stays exactly as written.
"""
from __future__ import annotations

import re

import pytest

import math_render as mr


def plain(html):
    """The visible text of rendered prose, with code and math spans marked."""
    html = re.sub(r"<math.*?</math>", lambda m: "MATH[" + re.sub(r"<[^>]+>", "", m.group()) + "]", html)
    return html.replace('<code class="cell-formula">', "CODE[").replace("</code>", "]")


def test_a_symbolic_restatement_is_typeset_inline():
    html = mr.prose("Final valuation: S*e^(-qT)*N(d1)-K*e^(-rT)*N(d2) for a call (and the symmetric put payoff).")
    assert html.count("<math") == 1 and 'display="inline"' in html
    assert "<msup>" in html and "<msub>" in html, "e^{-qT} and d_1 are typeset"
    assert "for a call (and the symmetric put payoff)." in plain(html), "prose in parentheses is left alone"


def test_the_cell_formula_is_code_and_the_restatement_beside_it_is_maths():
    text = ("Value = B5*EXP(-B9*E4)*NORM.S.DIST(E5,TRUE) - B6*EXP(-B8*E4)*NORM.S.DIST(E6,TRUE): "
            "the classic two-term payoff S*e^{-qT}N(d1) - K*e^{-rT}N(d2).")
    shown = plain(mr.prose(text))
    assert shown.startswith("Value CODE[= B5*EXP(-B9*E4)*NORM.S.DIST(E5,TRUE) - B6*EXP(-B8*E4)*NORM.S.DIST(E6,TRUE)]")
    assert shown.count("MATH[") == 1 and "CODE[" in shown


def test_a_fraction_is_stacked_only_when_a_side_is_a_sum_or_product():
    assert r"\frac{\ln\left(S/K\right) + " in mr.shorthand_to_latex("d1 = (ln(S/K)+(r-q+vol^2/2)*T)/(vol*sqrt(T))")
    assert mr.shorthand_to_latex("N(d1)/N(d2)") == r"N\left(d_{1}\right)/N\left(d_{2}\right)"
    assert mr.shorthand_to_latex("d1/d2") == "d_{1}/d_{2}"


def test_prose_words_are_never_typeset_as_algebra():
    """'payer-sign * floating coupon' is a sentence with a times sign in it."""
    text = "Leg B signed PV = payer-sign * floating coupon * inclusion flag * discount factor."
    html = mr.prose(text)
    assert "<math" not in html and "<code" not in html and plain(html) == text
    assert "<math" not in mr.prose("feeding the discount/growth exponents")
    assert plain(mr.prose("Option type = 'call', selecting the branch.")) == "Option type = &#x27;call&#x27;, selecting the branch."


def test_a_prose_word_after_a_cell_reference_is_not_pulled_into_the_code():
    shown = plain(mr.prose("the ten curve nodes (Inputs!E7:E10) - the rest are unused."))
    assert shown == "the ten curve nodes (CODE[Inputs!E7:E10]) - the rest are unused."


def test_a_value_with_thousands_separators_stays_whole():
    shown = plain(mr.prose("notional Fixed!B4=5,000,000, coupon Fixed!B6=7%."))
    assert shown == "notional CODE[Fixed!B4=5,000,000], coupon CODE[Fixed!B6=7%]."


def test_a_bare_cell_reference_or_range_is_code():
    shown = plain(mr.prose("rate pulled from Trade!E9 across A1:AF1 and 'Leg 3M'!L9."))
    assert shown == "rate pulled from CODE[Trade!E9] across CODE[A1:AF1] and CODE[&#x27;Leg 3M&#x27;!L9]."


def test_a_leading_equals_sign_marks_an_excel_formula_only_with_cells_in_it():
    assert plain(mr.prose("=E3*F3*D3, i.e. notional*rate*tau.")) == "CODE[=E3*F3*D3], i.e. notional*rate*tau."
    assert plain(mr.prose("Steps = 30, matching the lattice.")) == "Steps = 30, matching the lattice."


def test_capitalised_labels_and_two_letter_products_typeset_as_symbols():
    latex = mr.shorthand_to_latex("T = (ExpiryDate-ValuationDate)/365")
    assert latex == r"T = \frac{\mathrm{ExpiryDate} - \mathrm{ValuationDate}}{365}"
    assert mr.shorthand_to_latex("e^(-qT)") == r"e^{-q\,T}"
    assert mr.shorthand_to_latex("Down=1/Up") == r"\mathrm{Down} = 1/\mathrm{Up}"


def test_markup_in_prose_is_escaped_and_no_span_can_smuggle_html():
    html = mr.prose("The <b>bold</b> tag & S*e^{<script>x</script>} stays text.")
    assert "<b>" not in html and "<script" not in html and "&lt;b&gt;" in html


@pytest.mark.parametrize("text", ["", None, "((", "S*", "= ", "N(", "a ^ ^ b", ")))("])
def test_malformed_input_never_raises_and_is_shown_as_written(text):
    html = mr.prose(text)
    assert "<math" not in html and "<code" not in html
    assert plain(html) == (text or "").replace("&", "&amp;")


def test_the_documentation_carries_each_cited_cells_own_content():
    from model_documentation import cited_cells
    submission = {"formulas": [{"sheet": "Valuation", "cell": "B20", "formula": "=(LN(B6/B7))/(B8*SQRT(B19))"}],
                  "workbook_evidence": {"cells": [{"sheet": "Valuation", "cell": "B11", "value": "call"}]}}
    evidence = [{"sheet": "Valuation", "cell": "B20", "observation": "d1"},
                {"sheet": "Valuation", "cell": "B11", "observation": "type"},
                {"sheet": "Valuation", "cell": "Z9", "observation": "unknown"}]
    out = cited_cells(submission, evidence)
    assert out[0]["formula"] == "=(LN(B6/B7))/(B8*SQRT(B19))" and "value" not in out[0]
    assert out[1]["value"] == "call" and "formula" not in out[1]
    assert "formula" not in out[2] and "value" not in out[2]
    assert evidence[0] == {"sheet": "Valuation", "cell": "B20", "observation": "d1"}, "the decision itself is untouched"


def test_the_report_shows_cell_content_beside_the_observation_where_it_has_it():
    from analysis_report import cell_content, prose, table
    row = table(["Workbook evidence", "Cell content", "Observation"],
                [["Valuation!B20", cell_content({"formula": "=(LN(B6/B7))/(B8*SQRT(B19))"}), prose("d1 = ln(S/K)/(vol*sqrt(T))")]])
    assert 'code class="cell-formula">=(LN(B6/B7))/(B8*SQRT(B19))</code>' in row
    assert "<math" in row
    assert cell_content({"value": 0.24}) == "0.24000000" and cell_content({}) == "-"


# ---------------------------------------------------------------------------
# The notations researched cards and agents actually write. Each of these was
# printed as pseudo-code in a stored report before the grammar read it.
# ---------------------------------------------------------------------------

def test_latex_between_delimiters_is_typeset_inline_and_shown_as_source_when_it_cannot_be():
    html = mr.prose(r"computed as $V = e^{-r_d t_d} \cdot N \cdot (F \cdot N(d_1) - K \cdot N(d_2))$ using Black-76.")
    assert html.count("<math") == 1 and 'display="inline"' in html and "<msup>" in html
    assert plain(html).startswith("computed as MATH[") and plain(html).endswith("] using Black-76.")
    assert 'display="inline"' in mr.prose(r"the term \(\sigma\sqrt{T}\) here") and 'display="block"' in mr.prose(r"a $$V = \int_0^T f$$ b")
    broken = mr.prose(r"see $\left( a$ here")
    assert "<math" not in broken and 'class="unrendered"' in broken and r"$\left( a$" in broken


def test_dollar_signs_that_are_money_or_excel_references_are_never_latex():
    assert "<math" not in mr.prose("costs $5 and $10 each, strike K")
    shown = plain(mr.prose("the coupon =Leg!$B$9*Leg!$B$10*D3 and Trade!$E$4=\"pay\" branch"))
    assert shown == "the coupon CODE[=Leg!$B$9*Leg!$B$10*D3] and CODE[Trade!$E$4=&quot;pay&quot;] branch"


def test_unicode_mathematics_is_read_as_the_same_formula():
    assert mr.shorthand_to_latex("UpFactor = exp(σ√Δt)") == r"\mathrm{UpFactor} = \exp\left(\sigma\,\sqrt{\Delta\,t}\right)"
    assert mr.shorthand_to_latex("d1 = [ln(S/K) + (r − q + σ²/2)T] / (σ√T)").startswith(r"d_{1} = \frac{")
    html = mr.prose("the same strike and maturity: C − P = S − PV(K). Under the assumption")
    assert plain(html) == "the same strike and maturity: MATH[C−P=S−PV(K)]. Under the assumption"
    assert plain(mr.prose("sensitivity to a change in σ. vega")) == "sensitivity to a change in σ. vega", "a symbol alone is a word"


def test_camel_case_quantities_and_subscripts_are_symbols():
    latex = mr.shorthand_to_latex("RiskNeutralProbability = (exp(RiskFreeRate·Δt) − DownFactor)/(UpFactor − DownFactor)")
    assert latex.startswith(r"\mathrm{RiskNeutralProbability} = \frac{")
    assert mr.shorthand_to_latex("u_i = ln(S_i/S_{i-1})") == r"u_{i} = \ln\left(\frac{S_{i}}{S_{i - 1}}\right)"
    assert mr.shorthand_to_latex("P_foreign/P_domestic") == r"P_{\mathrm{foreign}}/P_{\mathrm{domestic}}"
    assert "<math" in mr.prose("N(D1Term) is not the cell D1"), "a cell reference does not run on into letters"


def test_operands_set_apart_by_spaces_are_a_product_only_where_the_right_side_is_plainly_a_formula():
    assert plain(mr.prose("the call price C = S e^(−qT) N(d1) − K e^(−rT) N(d2). compute")) == \
        "the call price MATH[C=Se−qTN(d1)−Ke−rTN(d2)]. compute"
    assert mr.shorthand_to_latex("D = exp(-r dt)") == r"D = \exp\left(-r\,\mathrm{dt}\right)", "inside a call, spaces separate factors"
    assert mr.shorthand_to_latex("σ√Δt + (√Δ t)") == r"\sigma\,\sqrt{\Delta\,t} + \left(\sqrt{\Delta}\,t\right)", \
        "a root covers what is written tight against it"
    assert "<math" not in mr.prose("the price S (the spot) and K are inputs; see e.g. the note")
    assert "<math" not in mr.prose("strike K and spot S are read")


def test_uppercase_functions_without_cells_are_mathematics_not_excel():
    assert plain(mr.prose("discount by EXP(-r*T) here")) == "discount by MATH[exp(−rT)] here"
    assert plain(mr.prose("as NORM.S.DIST(E5,TRUE) shows")) == "as CODE[NORM.S.DIST(E5,TRUE)] shows"


def test_a_possessive_apostrophe_does_not_swallow_the_rest_of_the_sentence():
    shown = plain(mr.prose("each period's fixed coupon as Notional*Rate*Tau (=Leg!$B$9*D3, in column D), type 'call'."))
    assert shown == "each period&#x27;s fixed coupon as MATH[NotionalRateTau] (CODE[=Leg!$B$9*D3], in column D), type &#x27;call&#x27;."


def test_a_formula_the_agent_quoted_is_still_the_formula():
    shown = plain(mr.prose("Formula '=$B$3+$B$7*$B$4' sums; the note 'see sheet 2' is text."))
    assert shown == "Formula &#x27;CODE[=$B$3+$B$7*$B$4]&#x27; sums; the note &#x27;see sheet 2&#x27; is text."


def test_a_long_formula_quoted_in_a_sentence_is_set_on_its_own_line():
    """MathML cannot wrap, so a formula wider than a line is clipped in print
    when set inline; past a visible width it is set in display on its own line."""
    long = ("OptionValue(i,j) = exp(-RiskFreeRate*dt)*[RiskNeutralProbability*OptionValue(i+1,j+1)"
            " + (1-RiskNeutralProbability)*OptionValue(i+1,j)] at each node")
    html = mr.prose(long)
    assert re.search(r'<span class="math-wide" style="font-size:\d+%"><math', html) and 'display="block"' in html
    assert html.endswith(" at each node"), "a formula wider than a line is also scaled to fit the page"
    medium = mr.prose("the probability RiskNeutralProbability = (exp(RiskFreeRate*dt) - DownFactor)/(UpFactor - DownFactor) here")
    assert '<span class="math-wide"><math' in medium, "wider than inline allows, narrower than a line: own line, full size"
    short = mr.prose("the call price C = S*N(d1) - K*e^(-rT)*N(d2) here")
    assert "math-wide" not in short and 'display="inline"' in short
