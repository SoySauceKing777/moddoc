"""
tests/test_quant_models.py - unit and validation tests for the
quant-model metadata layer (quant_model_ontology.ttl,
quant_model_drafts.ttl, quant_model_shapes.ttl, quant_model_graph.py,
quant_model_agent.py, quant_model_impl/black_scholes.py).

IMPORTANT - what these tests do NOT cover: whether Claude actually picks
the right tool (query_fibo_ontology vs. query_quant_model vs.
research_quant_model vs. a numerical-pricing path) for a given natural-
language question is a live-model decision, not something a unit test
can pin down deterministically (and running it for real costs money and
needs network + SDK auth). These tests instead cover the DETERMINISTIC
logic each tool delegates to - query_model(), research_quant_model(),
and fibo_ontology.answer() - directly. A manual, documented example of
an actual end-to-end agent run is in README.md's "Running the retrieval
agent" section.

Tests that WRITE (promotion, drafting) redirect quant_model_graph's path
constants to a pytest tmp_path via monkeypatch, so running this suite
never mutates the real quant_model_ontology.ttl / quant_model_drafts.ttl
/ research_log.jsonl this repository ships with.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
from pathlib import Path

import pytest
from rdflib import Graph, Literal, RDF, RDFS

import quant_model_agent as qma
import quant_model_graph as qmg
from quant_model_impl.black_scholes import black_scholes_price

QF = qmg.QF
ROOT = Path(__file__).parent.parent


# ---------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------

def test_ontology_parses_and_has_vocabulary():
    g = qmg.load_ontology()
    assert len(g) > 0
    assert (QF.QuantitativeModel, RDF.type, qmg.OWL.Class) in g
    assert (QF.BlackScholesMerton, QF.reviewStatus, QF.Approved) in g


def test_drafts_parse_and_contain_only_unapproved_models():
    """Asserts the INVARIANT rather than a fixed roster.

    This previously pinned the exact set {BinomialTree, Heston, SABR,
    MonteCarlo}, which made every successful live research run break the test -
    a passing pipeline should not look like a regression. What actually matters
    is that nothing in the drafts file is Approved: promotion is the only way
    into the approved graph, and it moves a model OUT of here.
    """
    g = qmg.load_drafts()
    assert len(g) > 0
    model_names = {str(s).rsplit("#", 1)[-1] for s in g.subjects(RDF.type, QF.QuantitativeModel)}
    # The four seeded models must still be here; live research may have added more.
    assert {"BinomialTreeModel", "HestonModel", "SABRModel",
            "MonteCarloOptionPricing"} <= model_names
    for name in model_names:
        status = list(g.objects(QF[name], QF.reviewStatus))
        assert status and QF.Approved not in status, f"{name} must not be Approved in drafts"
        assert status[0] in (QF.NeedsReview, QF.Draft), f"{name} has status {status}"


def test_shapes_file_parses():
    shapes = qmg.load_shapes()
    assert len(shapes) > 0


# ---------------------------------------------------------------------
# SHACL validation
# ---------------------------------------------------------------------

def test_shacl_passes_for_approved_ontology():
    conforms, report = qmg.validate_shacl(qmg.load_ontology())
    assert conforms, report


def test_shacl_passes_for_every_current_draft():
    drafts = qmg.load_drafts()
    check_graph = Graph()
    for t in qmg.load_ontology():
        check_graph.add(t)
    for t in drafts:
        check_graph.add(t)
    conforms, report = qmg.validate_shacl(check_graph)
    assert conforms, report


def test_shacl_fails_when_a_required_field_is_missing():
    # uri_local_name is changed so this test fixture's individual never
    # collides with the real, already-approved qf:BlackScholesMerton in
    # load_ontology() - merging the two graphs under the SAME URI would
    # backfill the very field this test strips (a real bug caught while
    # writing this suite: without the rename, the merged graph still had
    # the real model's qf:hasAssumption triples, silently masking the
    # missing-field case this test exists to exercise).
    evidence = copy.deepcopy(json.loads((ROOT / "quant_model_sources" / "black_scholes_merton.json").read_text()))
    evidence["uri_local_name"] = "TestBSMMissingAssumptions"
    evidence["assumptions"] = []  # strip a required field
    g, model_uri = qma.build_draft_graph(evidence)
    check_graph = Graph()
    for t in qmg.load_ontology():
        check_graph.add(t)
    for t in g:
        check_graph.add(t)
    conforms, report = qmg.validate_shacl(check_graph)
    assert not conforms
    assert "hasAssumption" in report or "assumption" in report.lower()


def test_provenance_fails_when_source_is_missing():
    # See test_shacl_fails_when_a_required_field_is_missing's comment on
    # why uri_local_name must be changed to something that does not
    # collide with the real qf:BlackScholesMerton individual.
    evidence = copy.deepcopy(json.loads((ROOT / "quant_model_sources" / "black_scholes_merton.json").read_text()))
    evidence["uri_local_name"] = "TestBSMMissingSource"
    evidence["sources"] = []
    evidence["assumptions"] = [a for a in evidence["assumptions"]]  # keep assumptions, drop only sources
    for a in evidence["assumptions"]:
        a.pop("evidence_ref", None)
    for l in evidence["limitations"]:
        l.pop("evidence_ref", None)
    for e in evidence["equations"]:
        e.pop("evidence_ref", None)
    g, model_uri = qma.build_draft_graph(evidence)
    check_graph = Graph()
    for t in qmg.load_ontology():
        check_graph.add(t)
    for t in g:
        check_graph.add(t)
    issues = qmg.validate_provenance(model_uri, check_graph)
    assert any("hasSource" in issue for issue in issues)


# ---------------------------------------------------------------------
# Asserted / inferred partition
# ---------------------------------------------------------------------

def test_asserted_inferred_partition_is_clean_for_ontology():
    asserted, inferred, combined = qmg.reason(qmg.load_ontology())
    assert len(asserted) + len(inferred) == len(combined)
    assert not (set(asserted) & set(inferred))


def test_asserted_inferred_partition_is_clean_for_combined_graph():
    asserted, inferred, combined = qmg.reason(qmg.combined_asserted())
    assert len(asserted) + len(inferred) == len(combined)
    assert not (set(asserted) & set(inferred))


# ---------------------------------------------------------------------
# OWL-RL model classification (the flagship entailments)
# ---------------------------------------------------------------------

def test_black_scholes_merton_european_classification_is_entailed_not_asserted():
    asserted, inferred, combined = qmg.reason(qmg.load_ontology())
    desc = qmg.describe_model(QF.BlackScholesMerton, asserted, inferred, combined)
    assert "EuropeanOptionPricingModel" in desc["inferred_types"]
    assert "EuropeanOptionPricingModel" not in desc["asserted_types"]
    assert set(desc["asserted_types"]) == {"PricingModel", "QuantitativeModel"}


def test_heston_stochastic_volatility_classification_is_entailed():
    asserted, inferred, combined = qmg.reason(qmg.combined_asserted())
    desc = qmg.describe_model(QF.HestonModel, asserted, inferred, combined)
    assert "StochasticVolatilityModel" in desc["inferred_types"]
    assert "StochasticVolatilityModel" not in desc["asserted_types"]
    assert "EuropeanOptionPricingModel" in desc["inferred_types"]


def test_sabr_stochastic_volatility_classification_is_entailed():
    asserted, inferred, combined = qmg.reason(qmg.combined_asserted())
    desc = qmg.describe_model(QF.SABRModel, asserted, inferred, combined)
    assert "StochasticVolatilityModel" in desc["inferred_types"]


def test_binomial_tree_american_classification_is_entailed():
    asserted, inferred, combined = qmg.reason(qmg.combined_asserted())
    desc = qmg.describe_model(QF.BinomialTreeModel, asserted, inferred, combined)
    assert "AmericanOptionPricingModel" in desc["inferred_types"]
    assert "AmericanOptionPricingModel" not in desc["asserted_types"]


def test_monte_carlo_is_not_misclassified_american():
    """Negative control: Monte Carlo's base method (as documented) is
    European-only - it must NOT be entailed AmericanOptionPricingModel."""
    asserted, inferred, combined = qmg.reason(qmg.combined_asserted())
    desc = qmg.describe_model(QF.MonteCarloOptionPricing, asserted, inferred, combined)
    assert "AmericanOptionPricingModel" not in desc["inferred_types"]
    assert "EuropeanOptionPricingModel" in desc["inferred_types"]


def test_black_scholes_is_not_misclassified_stochastic_volatility():
    """Negative control for the 'not from one weak fact' guardrail:
    Black-Scholes-Merton must NOT be entailed StochasticVolatilityModel -
    it has no StochasticVolatilityAssumption individual, and is not even
    asserted qf:StochasticModel."""
    asserted, inferred, combined = qmg.reason(qmg.load_ontology())
    desc = qmg.describe_model(QF.BlackScholesMerton, asserted, inferred, combined)
    assert "StochasticVolatilityModel" not in desc["inferred_types"]
    assert "StochasticModel" not in desc["asserted_types"]


# ---------------------------------------------------------------------
# The explicit guardrail: Black-Scholes must not be claimed to support
# American early exercise without qualification.
# ---------------------------------------------------------------------

def test_black_scholes_does_not_claim_unqualified_american_support():
    g = qmg.load_ontology()
    assert (QF.BlackScholesMerton, QF.supportsEarlyExercise, Literal(False)) in g
    assert (QF.BlackScholesMerton, QF.requiresExerciseConvention, qmg.FIBO_EXCONV.EuropeanExerciseConvention) in g
    issues = qmg.validate_provenance(QF.BlackScholesMerton, g)
    assert issues == []


def test_guardrail_catches_an_unqualified_american_claim_on_a_european_model():
    """Positive control for the guardrail itself: build a deliberately
    inconsistent graph (European exercise convention + early-exercise
    support claimed + no qualifying limitation) and confirm
    validate_provenance actually flags it, so the passing test above
    isn't passing merely because the check never fires."""
    g = Graph()
    for t in qmg.load_ontology():
        g.add(t)
    bad = QF.TestBadModel
    g.add((bad, RDF.type, QF.QuantitativeModel))
    g.add((bad, RDF.type, QF.PricingModel))
    g.add((bad, qmg.RDFS.label, Literal("bad test model")))
    g.add((bad, qmg.SKOS.definition, Literal("a deliberately inconsistent test fixture")))
    g.add((bad, QF.requiresExerciseConvention, qmg.FIBO_EXCONV.EuropeanExerciseConvention))
    g.add((bad, QF.supportsEarlyExercise, Literal(True)))  # inconsistent, and NOT qualified by any hasLimitation
    g.add((bad, QF.reviewStatus, QF.Draft))
    issues = qmg.validate_provenance(bad, g)
    assert any("unqualified" in issue.lower() or "inconsistent" in issue.lower() for issue in issues)


# ---------------------------------------------------------------------
# Source provenance
# ---------------------------------------------------------------------

def test_black_scholes_has_authoritative_sources_with_full_citation_fields():
    asserted, inferred, combined = qmg.reason(qmg.load_ontology())
    desc = qmg.describe_model(QF.BlackScholesMerton, asserted, inferred, combined)
    assert len(desc["sources"]) >= 2
    titles = {s["title"] for s in desc["sources"]}
    assert "The Pricing of Options and Corporate Liabilities" in titles
    for source in desc["sources"]:
        assert source["title"]
        assert source["claim_text"]
        assert source["retrieval_date"]
        assert source["url"]
        assert source["source_role"] != "UnclassifiedSource"
    assert {source["source_role"] for source in desc["sources"]} == {
        "OriginalSource", "FoundationalSource", "ExtensionSource",
    }


def test_incompatible_facts_are_accepted_only_under_disjoint_scopes():
    g = qmg.load_ontology()
    assert qmg.validate_provenance(QF.BlackScholesMerton, g) == []

    g.remove((
        QF.BlackScholesMerton_NoDividendsAssumption,
        QF.validUnder,
        QF.BlackScholesMerton_OriginalScope,
    ))
    g.add((
        QF.BlackScholesMerton_NoDividendsAssumption,
        QF.validUnder,
        QF.BlackScholesMerton_ContinuousDividendScope,
    ))

    issues = qmg.validate_provenance(QF.BlackScholesMerton, g)
    assert any("incompatible facts" in issue and "overlap" in issue for issue in issues)


def test_every_assumption_and_limitation_has_source_evidence():
    asserted, inferred, combined = qmg.reason(qmg.load_ontology())
    desc = qmg.describe_model(QF.BlackScholesMerton, asserted, inferred, combined)
    for item in desc["assumptions"] + desc["limitations"]:
        assert item["evidence"], f"{item['label']} has no qf:sourceEvidence"


# ---------------------------------------------------------------------
# Unapproved drafts must never be returned as authoritative
# ---------------------------------------------------------------------

@pytest.mark.parametrize("query", ["Heston", "SABR model", "binomial tree", "Monte Carlo"])
def test_unapproved_draft_not_returned_by_query_model(query):
    assert qmg.query_model(query) is None


def test_approved_model_is_returned_by_query_model():
    desc = qmg.query_model("Black-Scholes")
    assert desc is not None
    assert desc["review_status"] == "Approved"


def test_lookup_any_reports_draft_without_claiming_approval():
    result = qmg.lookup_any("Heston")
    assert result["found"] is True
    assert result["where"] == "draft"
    assert result.get("review_status") != "Approved"


# ---------------------------------------------------------------------
# Implementation link resolution
# ---------------------------------------------------------------------

def test_black_scholes_implementation_resolves_to_real_callable():
    g = qmg.load_ontology()
    status = qmg.resolve_implementation(QF.BlackScholesMerton, g)
    assert status["status"] == "valid"
    assert status["python_path"] == "quant_model_impl.black_scholes.black_scholes_price"


def test_unavailable_implementation_is_a_pass_not_a_failure():
    g = qmg.combined_asserted()
    status = qmg.resolve_implementation(QF.HestonModel, g)
    assert status["status"] == "unavailable"
    issues = qmg.validate_provenance(QF.HestonModel, g)
    assert not any("implementedBy" in issue for issue in issues)


def test_broken_implementation_path_is_flagged():
    g = Graph()
    for t in qmg.load_ontology():
        g.add(t)
    bad_impl = QF.TestBrokenImpl
    g.add((bad_impl, RDF.type, QF.Implementation))
    g.add((bad_impl, QF.pythonPath, Literal("quant_model_impl.black_scholes.this_function_does_not_exist")))
    model = QF.TestModelWithBrokenImpl
    g.add((model, QF.implementedBy, bad_impl))
    status = qmg.resolve_implementation(model, g)
    assert status["status"] == "broken"


# ---------------------------------------------------------------------
# Black-Scholes numerical implementation
# ---------------------------------------------------------------------

def test_black_scholes_put_call_parity():
    import math
    S, K, r, sigma, T, q = 100.0, 105.0, 0.03, 0.25, 0.75, 0.02
    call = black_scholes_price(S, K, r, sigma, T, q, "call")
    put = black_scholes_price(S, K, r, sigma, T, q, "put")
    assert abs((call - put) - (S * math.exp(-q * T) - K * math.exp(-r * T))) < 1e-9


def test_black_scholes_monotonic_in_spot():
    base = black_scholes_price(100, 100, 0.05, 0.2, 1.0, option_type="call")
    higher = black_scholes_price(101, 100, 0.05, 0.2, 1.0, option_type="call")
    assert higher > base


def test_black_scholes_rejects_invalid_inputs():
    with pytest.raises(ValueError):
        black_scholes_price(-1, 100, 0.05, 0.2, 1.0)
    with pytest.raises(ValueError):
        black_scholes_price(100, 100, 0.05, 0.2, 1.0, option_type="straddle")


# ---------------------------------------------------------------------
# Draft promotion rules (isolated via tmp_path - never touches the real
# quant_model_ontology.ttl / quant_model_drafts.ttl this repo ships)
# ---------------------------------------------------------------------

@pytest.fixture
def isolated_graph_files(tmp_path, monkeypatch):
    """Redirects every quant_model_graph path constant into tmp_path,
    seeded with a COPY of the real vocabulary (so shapes/classification
    axioms are available) but an EMPTY drafts file. Both graph.py's own
    internal lookups and agent.py's `qmg.<CONST>` references are affected
    equally, since monkeypatch.setattr mutates the shared module object.
    """
    ontology_copy = tmp_path / "ontology.ttl"
    ontology_copy.write_text(qmg.ONTOLOGY_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    drafts_copy = tmp_path / "drafts.ttl"
    drafts_copy.write_text("", encoding="utf-8")

    monkeypatch.setattr(qmg, "ONTOLOGY_PATH", ontology_copy)
    monkeypatch.setattr(qmg, "DRAFTS_PATH", drafts_copy)
    monkeypatch.setattr(qmg, "RESEARCH_LOG_PATH", tmp_path / "research_log.jsonl")
    monkeypatch.setattr(qmg, "SOURCES_DIR", tmp_path)
    yield tmp_path


def test_promotion_succeeds_for_a_valid_draft(isolated_graph_files):
    evidence = json.loads((ROOT / "quant_model_sources" / "binomial_tree.json").read_text())
    result = qma.draft_from_evidence(evidence, persist=True)
    assert result["validation_passed"]
    assert result["review_status"] == "NeedsReview"

    promo = qmg.promote("binomial tree", approver="test-suite")
    assert promo.ok, promo.issues

    ontology_after = qmg.load_ontology()
    assert (QF.BinomialTreeModel, QF.reviewStatus, QF.Approved) in ontology_after
    drafts_after = qmg.load_drafts()
    assert (QF.BinomialTreeModel, None, None) not in drafts_after


def test_promotion_rejects_a_draft_missing_assumptions(isolated_graph_files):
    evidence = copy.deepcopy(json.loads((ROOT / "quant_model_sources" / "sabr.json").read_text()))
    evidence["assumptions"] = []
    result = qma.draft_from_evidence(evidence, persist=True)
    assert not result["validation_passed"]
    assert result["review_status"] == "Draft"  # stayed Draft, never bumped to NeedsReview

    promo = qmg.promote("SABR", approver="test-suite")
    assert not promo.ok
    assert promo.issues

    # Nothing should have been added to the (empty-seeded) ontology copy.
    ontology_after = qmg.load_ontology()
    assert (QF.SABRModel, QF.reviewStatus, QF.Approved) not in ontology_after


def test_research_quant_model_answers_immediately_for_approved_model():
    result = asyncio.run(qma.research_quant_model("Black-Scholes-Merton"))
    assert result["status"] == "approved"
    assert result["review_status"] == "Approved"


def test_research_quant_model_surfaces_existing_draft_without_claiming_approval():
    result = asyncio.run(qma.research_quant_model("Heston"))
    assert result["status"] != "approved"
    text = qma.format_research_answer(result)
    assert "NOT APPROVED" in text


def test_format_model_answer_labels_entailment_and_sources():
    desc = qmg.query_model("Black-Scholes-Merton")
    text = qmg.format_model_answer(desc)
    assert "OWL-RL ENTAILMENT" in text
    assert "SOURCE-BACKED CLAIMS" in text
    assert "REVIEW STATUS: Approved" in text


# ---------------------------------------------------------------------
# Routing inputs (deterministic parts only - see module docstring)
# ---------------------------------------------------------------------

def test_fibo_question_routes_to_fibo_ontology_module():
    import fibo_ontology
    result = fibo_ontology.answer("European call option")
    assert result["kind"] == "option"


def test_quant_model_question_routes_to_query_model():
    assert qmg.query_model("Black-Scholes-Merton") is not None
    assert qmg.query_model("a completely nonexistent model xyz") is None


# ---------------------------------------------------------------------
# Developer viewer (quant_model_view.html + quant_model_view.json)
#
# The viewer is a second renderer over the SAME describe_model() dicts
# format_model_answer() renders as text. Nothing else pins the two
# together, and they have already drifted once: the text renderer learned
# to print "not determined" for an unestablished field while the viewer
# kept interpolating the raw value and showed a bare `null`. These tests
# hold the two renderers to the same vocabulary.
# ---------------------------------------------------------------------

VIEW_HTML = (ROOT / "quant_model_view.html").read_text(encoding="utf-8")


def test_export_view_data_carries_every_field_the_viewer_reads():
    data = qmg.export_view_data()
    assert data["models"], "viewer export produced no models"
    for model in data["models"]:
        for field in ("uri", "label", "definition", "review_status", "where",
                      "model_family", "numerical_method", "supports_early_exercise",
                      "asserted_types", "inferred_types", "fibo_links",
                      "inputs", "outputs", "calibration_parameters",
                      "equations", "assumptions", "limitations", "sources",
                      "implementation", "not_determined",
                      "not_applicable", "generalizes", "generalized_by",
                      "alternative_to", "shacl_conforms", "provenance_issues"):
            assert field in model, f"{model.get('label')!r} is missing {field!r}"
        for source in model["sources"]:
            # Never absent: _describe_evidence() falls back to
            # UnclassifiedSource so the viewer can group every source.
            assert source["source_role"]


def test_viewer_renders_an_unestablished_field_as_not_determined():
    """The regression that shipped a literal `null` to the reviewer."""
    assert "${m.supports_early_exercise}" not in VIEW_HTML
    assert "'not determined'" in VIEW_HTML

    # Whichever drafts currently declare the gap, the Boolean must be absent
    # rather than defaulted - a reviewer resolving every gap simply leaves
    # nothing for this half of the test to check.
    for model in qmg.export_view_data()["models"]:
        if "supports_early_exercise" in model["not_determined"]:
            assert model["supports_early_exercise"] is None


def test_viewer_and_text_renderer_share_one_source_role_vocabulary():
    text_roles = {
        "OriginalSource", "FoundationalSource", "ExtensionSource",
        "ValidationSource", "ImplementationSource", "SecondarySource",
        "DiscoverySource", "UnclassifiedSource",
    }
    # Exactly the roles quant_model_graph.format_model_answer() groups by,
    # and exactly the individuals the ontology declares.
    ontology = qmg.load_ontology()
    declared = {
        str(role).rsplit("#", 1)[-1]
        for role in ontology.subjects(RDF.type, QF.SourceRole)
    }
    assert declared == text_roles

    viewer_roles = set(re.findall(r"\['(\w+Source)',", VIEW_HTML))
    assert viewer_roles == text_roles

    approved = qmg.query_model("Black-Scholes-Merton")
    rendered = qmg.format_model_answer(approved)
    assert "SOURCE-BACKED CLAIMS (grouped by declared source role)" in rendered


def test_viewer_exposes_a_dependency_free_interactive_graph():
    """The graph must remain usable from the repository's local HTTP server."""
    for marker in (
        'id="view-graph"',
        'id="knowledgeGraph"',
        'id="graphMode"',
        'id="graphFocus"',
        'id="graphFilters"',
        "function buildGraphData(",
        "function fitGraphToView(",
        "function selectGraphNode(",
    ):
        assert marker in VIEW_HTML
    assert '<script src=' not in VIEW_HTML


def test_viewer_graph_model_relationships_resolve_inside_the_export():
    data = qmg.export_view_data()
    labels = {model["label"] for model in data["models"]}
    for model in data["models"]:
        for field in ("generalizes", "generalized_by", "alternative_to"):
            assert set(model[field]) <= labels, (
                f"{model['label']!r}.{field} contains a node absent from the viewer export"
            )


# ---------------------------------------------------------------------
# Scope-vs-evidence coverage
#
# The live defect: the Black-Scholes PDE carries Merton's (r-q) dividend
# drift and is scoped to the continuous-dividend extension, but its only
# citation was Black & Scholes (1973) - whose own recorded claim ends
# "...and no dividends (the base assumptions and the PDE)". SHACL passed it
# and so did every provenance check, because nothing compared a claim's scope
# against the scope its sources cover.
# ---------------------------------------------------------------------

def test_every_scoped_fact_rests_on_a_source_that_reaches_its_scope():
    g = qmg.load_ontology()
    assert qmg.validate_provenance(QF.BlackScholesMerton, g) == []


def test_a_scoped_fact_cited_only_outside_its_scope_is_rejected():
    g = qmg.load_ontology()
    # Reintroduce exactly the shipped error.
    g.remove((QF.BlackScholesMerton_PDE, QF.sourceEvidence,
              QF.BlackScholesMerton_Evidence_Merton1973))

    issues = qmg.validate_provenance(QF.BlackScholesMerton, g)
    assert any(
        "BlackScholesMerton_PDE" in issue
        and "ContinuousDividendScope" in issue
        and "none of its qf:sourceEvidence establishes that scope" in issue
        for issue in issues
    ), issues


def test_evidence_that_declares_no_scope_supports_any_scope():
    """Silence is not a counter-claim.

    Requiring qf:establishesScope everywhere would turn every unscoped record
    in the drafts graph into a wall of false positives.
    """
    g = qmg.load_ontology()
    g.remove((QF.BlackScholesMerton_Evidence_Merton1973, QF.establishesScope,
              QF.BlackScholesMerton_ContinuousDividendScope))
    g.remove((QF.BlackScholesMerton_Evidence_BlackScholes1973, QF.establishesScope,
              QF.BlackScholesMerton_OriginalScope))
    assert qmg.validate_provenance(QF.BlackScholesMerton, g) == []


def test_the_dividend_adjusted_pde_cites_mertons_extension():
    g = qmg.load_ontology()
    cited = set(g.objects(QF.BlackScholesMerton_PDE, QF.sourceEvidence))
    latex = str(next(iter(g.objects(QF.BlackScholesMerton_PDE, QF.latex))))
    assert "(r-q)" in latex
    assert QF.BlackScholesMerton_Evidence_Merton1973 in cited
    assert QF.BlackScholesMerton_Evidence_BlackScholes1973 in cited


# ---------------------------------------------------------------------
# Subgraph extraction must be self-contained
#
# A model's record is validated twice against different graphs: the whole
# built graph at draft time, and the EXTRACTED subgraph at promotion time and
# in the viewer. Any individual the walk fails to follow makes those two
# disagree - the draft passes, and approval fails forever on triples that are
# plainly present in the file. It has happened twice: once for modelFamily and
# numericalMethod, then again for the scope individuals behind qf:validUnder.
# ---------------------------------------------------------------------

def test_extraction_carries_every_individual_a_model_owns():
    """Per-model namespacing is the contract; the walk must honour it.

    Sub-resources are minted as qf:<ModelLocalName>_<Field> precisely so
    extraction knows where one model's record ends. Any such URI referenced by
    the subgraph must arrive complete, whatever predicate points at it.
    """
    drafts = qmg.load_drafts()
    for model_uri in sorted(set(drafts.subjects(RDF.type, QF.QuantitativeModel)), key=str):
        prefix = str(model_uri).rsplit("#", 1)[-1] + "_"
        subgraph = qmg.extract_model_subgraph(drafts, model_uri)
        referenced = {
            obj for obj in subgraph.objects(None, None)
            if isinstance(obj, type(model_uri))
            and str(obj).rsplit("#", 1)[-1].startswith(prefix)
        }
        for uri in referenced:
            missing = set(drafts.triples((uri, None, None))) - set(subgraph)
            assert not missing, (
                f"{prefix}record left {len(missing)} triple(s) of {uri} behind: "
                f"{sorted(str(t[1]) for t in missing)}"
            )


def test_a_scope_survives_extraction_as_a_typed_model_scope():
    """The specific shape SHACL checks, on the draft that exposed the gap."""
    drafts = qmg.load_drafts()
    model_uri = qmg.find_model(drafts, "Discounted Cash Flow")
    assert model_uri is not None
    subgraph = qmg.extract_model_subgraph(drafts, model_uri)
    scopes = set(subgraph.objects(None, QF.validUnder))
    assert scopes, "this draft is the regression fixture and must carry scopes"
    for scope in scopes:
        assert (scope, RDF.type, QF.ModelScope) in subgraph


def test_draft_stage_verdict_is_the_same_on_the_extracted_record():
    """What the pipeline validated must be what promotion validates."""
    drafts = qmg.load_drafts()
    ontology = qmg.load_ontology()
    for model_uri in sorted(set(drafts.subjects(RDF.type, QF.QuantitativeModel)), key=str):
        check = Graph()
        for triple in ontology:
            check.add(triple)
        for triple in qmg.extract_model_subgraph(drafts, model_uri):
            check.add(triple)
        conforms, report = qmg.validate_shacl(check, stage="draft")
        assert conforms, f"{model_uri} fails draft SHACL once extracted:\n{report[:900]}"


def test_an_unestablished_field_never_renders_as_none():
    """"Model family: None" shipped to a reviewer three lines above a
    RESEARCH GAPS block that correctly named model_family as unresolved."""
    asserted, inferred, combined = qmg.reason(qmg.combined_asserted())
    drafts = qmg.load_drafts()
    for model_uri in sorted(set(drafts.subjects(RDF.type, QF.QuantitativeModel)), key=str):
        desc = qmg.describe_model(model_uri, asserted, inferred, combined)
        text = qmg.format_model_answer(desc, authority="draft")
        header = text.split("\n\n", 1)[0]
        assert ": None" not in header and " None;" not in header, header
        for field in ("model_family", "numerical_method"):
            if desc[field] is None:
                assert "not determined" in header


# ---------------------------------------------------------------------
# The ontology covers models that are not pricing models
#
# qf:QuantitativeModelShape required an option-exercise convention from every
# model it targets, which is every model. A survival model or a
# discounted-cash-flow model was therefore asked for a fact that does not
# exist for it, the evidence gates correctly refused to invent one, and the
# record could never be approved. "Does not apply" and "was not established"
# are different claims and now have different vocabulary.
# ---------------------------------------------------------------------

def test_a_model_that_prices_nothing_exercisable_can_still_be_approved():
    """The exercise fields must not be an unclearable blocker."""
    drafts = qmg.load_drafts()
    ontology = qmg.load_ontology()
    model_uri = qmg.find_model(drafts, "discrete hazard rate")
    assert model_uri is not None

    check = Graph()
    for triple in ontology:
        check.add(triple)
    for triple in qmg.extract_model_subgraph(drafts, model_uri):
        check.add(triple)

    conforms, report = qmg.validate_shacl(check, stage="approval")
    blockers = [
        line for line in report.splitlines()
        if "ExerciseConvention" in line or "early exercise" in line
    ]
    assert not blockers, f"exercise still blocks a non-option model:\n{blockers}"

    issues = qmg.validate_provenance(model_uri, check, stage="approval")
    assert not any("exercise" in issue.lower() for issue in issues), issues
    # What DOES block it is a real gap a reviewer can close.
    assert not conforms
    assert any("model_family" in issue for issue in issues)


def test_inapplicable_and_undetermined_are_different_claims():
    drafts = qmg.load_drafts()
    model_uri = qmg.find_model(drafts, "discrete hazard rate")
    asserted, inferred, combined = qmg.reason(qmg.combined_asserted())
    desc = qmg.describe_model(model_uri, asserted, inferred, combined)

    assert "supports_early_exercise" in desc["not_applicable"]
    assert "supports_early_exercise" not in desc["not_determined"]
    assert desc["not_determined"], "a real research gap should remain"

    text = qmg.format_model_answer(desc, authority="draft")
    assert "NOT APPLICABLE TO THIS KIND OF MODEL" in text
    assert "RESEARCH GAPS" in text
    assert "Supports early exercise: not applicable" in text


def test_no_record_declares_a_field_both_missing_and_meaningless():
    drafts = qmg.load_drafts()
    ontology = qmg.load_ontology()
    for model_uri in sorted(set(drafts.subjects(RDF.type, QF.QuantitativeModel)), key=str):
        check = Graph()
        for triple in ontology:
            check.add(triple)
        for triple in qmg.extract_model_subgraph(drafts, model_uri):
            check.add(triple)
        issues = qmg.validate_provenance(model_uri, check, stage="draft")
        assert not any("simultaneously unresolved" in issue for issue in issues), issues
        assert not any("declared qf:fieldNotApplicable but a value" in issue
                       for issue in issues), issues


def test_the_taxonomy_has_a_home_for_a_model_that_prices_nothing():
    ontology = qmg.load_ontology()
    families = {
        str(cls).rsplit("#", 1)[-1]
        for cls in ontology.subjects(RDFS.subClassOf, QF.QuantitativeModel)
    }
    assert {"PricingModel", "RiskModel", "StochasticModel", "StatisticalModel"} <= families

    drafts = qmg.load_drafts()
    hazard = qmg.find_model(drafts, "discrete hazard rate")
    types = set(drafts.objects(hazard, RDF.type))
    assert QF.StatisticalModel in types
    assert QF.PricingModel not in types
