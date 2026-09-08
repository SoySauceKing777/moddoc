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
from pathlib import Path

import pytest
from rdflib import Graph, Literal, RDF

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


def test_drafts_parse_and_contain_four_unapproved_models():
    g = qmg.load_drafts()
    assert len(g) > 0
    model_names = {str(s).rsplit("#", 1)[-1] for s in g.subjects(RDF.type, QF.QuantitativeModel)}
    assert model_names == {"BinomialTreeModel", "HestonModel", "SABRModel", "MonteCarloOptionPricing"}
    for name in model_names:
        status = list(g.objects(QF[name], QF.reviewStatus))
        assert status == [QF.NeedsReview], f"{name} should be NeedsReview, got {status}"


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
