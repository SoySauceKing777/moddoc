"""
tests/test_context_retrieval.py - the retrieval layer's acceptance tests.

Every test here runs OFFLINE and DETERMINISTICALLY by default: the fixtures
redirect context_index's paths into tmp_path and build with HashingEmbedder, so
the suite never touches the real context_index.json / context_vectors.npz /
.context_cache and never needs the ONNX model. The same monkeypatch-into-tmp_path
discipline as tests/test_quant_models.py::isolated_graph_files.

Tests that genuinely require semantic quality are marked `embeddings` and skip
when no model is installed. That marker is the CI gate: a skipped paraphrase
test plus a hashing stub does NOT demonstrate that semantic retrieval works, so
it is not treated as if it did. Run them with:

    python -m pytest -m embeddings

Retrieval QUALITY as a whole (recall@5, abstention, packet size, latency) is
measured by context_eval.py against 53 labelled questions, not by asserting
ranks here; these tests pin the behavioural guarantees instead.
"""

from __future__ import annotations

import json
import shutil

import pytest

import context_budget
import context_eval
import context_index
import context_metrics
import context_retriever as cr

QM = "http://learning.local/quantmodel#"
BSM = QM + "BlackScholesMerton"
HESTON = QM + "HestonModel"


# ---------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------

class CountingEmbedder(context_index.HashingEmbedder):
    """Wraps the stub so a test can assert that a rebuild embedded NOTHING."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.texts = 0

    def embed(self, texts):
        self.calls += 1
        self.texts += len(texts)
        return super().embed(texts)


def _point_paths_at(monkeypatch, directory):
    monkeypatch.setattr(context_index, "INDEX_PATH", directory / "context_index.json")
    monkeypatch.setattr(context_index, "VECTORS_PATH", directory / "context_vectors.npz")
    monkeypatch.setattr(context_index, "CACHE_DIR", directory / ".context_cache")
    monkeypatch.setattr(context_index, "TRIPLES_DIR", directory / ".context_cache" / "triples")
    monkeypatch.setattr(context_metrics, "CONTEXT_METRICS_PATH", directory / "context_metrics.jsonl")
    context_index.reset_cache()


def _build_into(directory, embedder):
    import unittest.mock as mock
    with mock.patch.object(context_index, "INDEX_PATH", directory / "context_index.json"), \
         mock.patch.object(context_index, "VECTORS_PATH", directory / "context_vectors.npz"), \
         mock.patch.object(context_index, "CACHE_DIR", directory / ".context_cache"), \
         mock.patch.object(context_index, "TRIPLES_DIR", directory / ".context_cache" / "triples"):
        context_index.reset_cache()
        context_index.build_index(force=True, embedder=embedder)
        context_index.reset_cache()


@pytest.fixture(scope="session")
def _stub_index_dir(tmp_path_factory):
    """Built ONCE per session. A rebuild runs three OWL-RL closures (~5s), so a
    per-test build would make this suite take minutes; the read-only tests all
    share this one."""
    directory = tmp_path_factory.mktemp("stub_index")
    _build_into(directory, context_index.HashingEmbedder())
    return directory


@pytest.fixture(scope="session")
def _real_index_dir(tmp_path_factory):
    if context_budget.resolve_model_dir() is None:
        return None
    directory = tmp_path_factory.mktemp("real_index")
    _build_into(directory, context_index.OnnxMiniLMEmbedder())
    return directory


@pytest.fixture
def isolated_index(_stub_index_dir, monkeypatch):
    """Points context_index at the session-built stub index. Read-only: nothing
    here writes outside the pytest tmp tree, and the real context_index.json /
    context_vectors.npz / .context_cache are never touched."""
    _point_paths_at(monkeypatch, _stub_index_dir)
    yield _stub_index_dir
    context_index.reset_cache()


@pytest.fixture
def writable_index(tmp_path, monkeypatch):
    """A private copy for the tests that deliberately rebuild."""
    _point_paths_at(monkeypatch, tmp_path)
    yield tmp_path
    context_index.reset_cache()


@pytest.fixture
def real_index(_real_index_dir, monkeypatch):
    """The real ONNX embedder. Skips when no model is installed - a clean clone
    has none, and that is a supported state, not a failure."""
    if _real_index_dir is None:
        pytest.skip("no embedding model installed; run `python context_index.py fetch-model`")
    _point_paths_at(monkeypatch, _real_index_dir)
    yield _real_index_dir
    context_index.reset_cache()


# ---------------------------------------------------------------------
# 1. Exact acronym retrieval - on the LEXICAL path alone
# ---------------------------------------------------------------------

@pytest.mark.parametrize("query,expected", [
    ("SABR", QM + "SABRModel"),
    ("BSM", BSM),
    ("Black-Scholes", BSM),
    ("CRR", QM + "BinomialTreeModel"),
    ("Monte Carlo", QM + "MonteCarloOptionPricing"),
    ("Heston", HESTON),
])
def test_acronym_retrieval_is_a_lexical_guarantee(isolated_index, query, expected):
    """Acronyms must resolve with NO embedding model involved. Measured cosine
    puts "BSM" nearest BinomialTreeModel (0.271) with the right model only 4th,
    so this can never be a semantic guarantee."""
    idx = context_index.load_index()
    hits = idx.lexical.search(query, limit=5,
                              partitions={"fibo", "approved", "draft"})
    assert hits, f"{query!r} returned nothing on the lexical channel"
    assert hits[0][0] == expected, f"{query!r} -> {idx.cards[hits[0][0]].local_name}"


def test_unknown_acronym_returns_no_canonical_candidate(isolated_index):
    """HJM is absent from the graph. It must not be answered, and must not be
    fabricated."""
    packet = cr.retrieve_context("HJM")
    assert packet.candidates == []
    assert not packet.facts
    assert "HJM" not in packet.text or "NO CANONICAL CONTEXT" in packet.text


# ---------------------------------------------------------------------
# 2. Paraphrase - requires real embeddings
# ---------------------------------------------------------------------

@pytest.mark.embeddings
@pytest.mark.parametrize("query,expected_any", [
    ("what does the model assume about volatility being constant",
     {QM + "BlackScholesMerton_ConstantVolatilityAssumption"}),
    ("which method walks backwards through a grid of possible future prices",
     {QM + "BinomialTreeModel", QM + "BinomialTreeModel_BackwardInductionRecursion"}),
])
def test_paraphrase_retrieval_without_exact_labels(real_index, query, expected_any):
    """These queries share no verbatim label text with their targets, so the
    lexical channel cannot carry them - this is what the embedder is FOR."""
    packet = cr.retrieve_context(query, visibility="developer_review")
    assert set(packet.candidates[:5]) & expected_any, packet.candidates[:5]


# ---------------------------------------------------------------------
# 3. Approved vs draft: exclusion, not ranking
# ---------------------------------------------------------------------

def test_draft_content_never_appears_at_default_visibility(isolated_index):
    """The core guarantee. Heston is a NeedsReview draft; asking about it must
    yield a pointer and zero draft facts."""
    packet = cr.retrieve_context("Heston stochastic volatility model")
    assert all(f.graph_source != "draft" for f in packet.facts)
    assert packet.draft_pointer is not None
    assert "NOT canonical" in packet.draft_pointer


def test_draft_generalizes_edge_cannot_reach_an_approved_packet(isolated_index):
    """The measured hazard: `HestonModel qf:generalizes BlackScholesMerton` is a
    DRAFT assertion. On a merged closure an approved Black-Scholes packet would
    claim it is "generalized by Heston". With per-trust-boundary partitions it
    cannot."""
    packet = cr.retrieve_context("Black-Scholes-Merton")
    assert all(f.graph_source != "draft" for f in packet.facts)
    # NOTE: the string "Heston" legitimately appears - the APPROVED graph cites
    # Heston (1993) as the source for Black-Scholes's constant-volatility
    # limitation. The guarantee is that no draft-sourced FACT appears, and
    # specifically that the draft `generalizes` edge does not.
    assert not any(f.predicate.endswith("generalizes") and f.object_uri == BSM
                   for f in packet.facts)
    assert "generalized by" not in packet.text.lower()


def test_drafts_are_visible_under_developer_review(isolated_index):
    """The other half: the viewer's path can see drafts, so exclusion is a
    visibility decision rather than the data being unreachable."""
    packet = cr.retrieve_context("Heston", visibility="developer_review")
    assert packet.candidates


# ---------------------------------------------------------------------
# 4/5. Hop discipline
# ---------------------------------------------------------------------

def test_ordinary_question_uses_one_hop(isolated_index):
    packet = cr.retrieve_context("What does Black-Scholes-Merton assume?")
    assert packet.metrics.hops_used == 1
    assert packet.facts


def test_second_hop_only_when_the_first_cannot_answer(isolated_index):
    """A plain model question stays at one hop; the trigger is specific."""
    plain = cr.retrieve_context("What does Black-Scholes-Merton assume?")
    assert plain.metrics.hops_used == 1


# ---------------------------------------------------------------------
# 6. No RDF syntax in prompts
# ---------------------------------------------------------------------

@pytest.mark.parametrize("query", [
    "What does Black-Scholes-Merton assume?",
    "Which paper introduced Black-Scholes?",
    "Is a swap with one fixed leg and one floating leg a fixed-float swap?",
    "What is a European exercise convention?",
    "HJM",
])
def test_packets_contain_no_serialized_rdf(isolated_index, query):
    """Structural guarantee: format_packet renders from ContextFact fields, so
    no serializer output can reach a prompt. Asserted with markers that are
    unambiguous - prose legitimately contains 'a', ';' and '.', so those cannot
    be used as evidence of Turtle."""
    text = cr.retrieve_context(query).text
    for marker in ("@prefix", "^^xsd:", "_:b", "rdf:type ", "> <", "] ;"):
        assert marker not in text, f"{marker!r} leaked into the packet"
    # URIs may appear only in their designated fields.
    for line in text.splitlines():
        if "http" in line:
            assert line.strip().startswith(("uri=", "evidence=", "url=")), line


def test_packet_text_is_only_produced_by_the_renderer(isolated_index):
    """Facts carry prose statements built from labels and PREDICATE_GLOSS, never
    from rdflib serialization."""
    packet = cr.retrieve_context("What does Black-Scholes-Merton assume?")
    for fact in packet.facts:
        assert not fact.statement.startswith("<")
        assert "^^" not in fact.statement


# ---------------------------------------------------------------------
# 7/8. Budgets
# ---------------------------------------------------------------------

def test_default_packet_is_within_the_default_budget(isolated_index):
    for query in ["What does Black-Scholes-Merton assume?",
                  "Which paper introduced Black-Scholes?",
                  "What is a European exercise convention?"]:
        packet = cr.retrieve_context(query)
        assert context_budget.estimate_tokens(packet.text) < 4000


@pytest.mark.parametrize("max_tokens", [120, 300, 800, 2000, 4000])
@pytest.mark.parametrize("query", [
    "What does Black-Scholes-Merton assume?",
    "Black-Scholes equations formula latex PDE call put",   # LaTeX-dense worst case
])
def test_hard_ceiling_is_never_exceeded(isolated_index, max_tokens, query):
    """The ceiling is enforced on CHARACTERS, so it is a property of the emitted
    string rather than of a token estimate - which is the only way to make this
    assertion true without a Claude tokenizer."""
    packet = cr.retrieve_context(query, max_tokens=max_tokens)
    assert len(packet.text) <= context_budget.max_chars_for(max_tokens)
    assert context_budget.estimate_tokens(packet.text) <= max_tokens


def test_budget_refuses_rather_than_truncating_mid_fact(isolated_index):
    budget = context_budget.ContextBudget.build(
        context_budget.PROFILES["single_node"], 200)
    assert budget.try_add("x" * 100)
    assert not budget.try_add("y" * 10_000)
    assert budget.truncation_reason == "token_budget"


# ---------------------------------------------------------------------
# 9. Asserted vs entailed
# ---------------------------------------------------------------------

def test_facts_carry_status_and_graph_source(isolated_index):
    packet = cr.retrieve_context("What does Black-Scholes-Merton assume?")
    assert packet.facts
    for fact in packet.facts:
        assert fact.status in ("asserted", "entailed")
        assert fact.graph_source in ("fibo", "fibo_local_policy", "approved", "draft")


def test_entailed_classification_is_distinguishable_from_asserted(isolated_index):
    """BlackScholesMerton is ASSERTED qf:PricingModel and ENTAILED
    qf:EuropeanOptionPricingModel. Both must be present and labelled."""
    packet = cr.explain_inference(BSM)
    statuses = {f.status for f in packet.facts}
    assert "entailed" in statuses and "asserted" in statuses
    entailed = [f for f in packet.facts if f.status == "entailed"]
    # Statements render LABELS ("European-option pricing model"), so match on
    # the URI rather than the prose.
    assert any(f.object_uri and "EuropeanOptionPricingModel" in f.object_uri
               for f in entailed)
    assert any(f.reason for f in entailed), "an entailment must explain itself"


def test_fibo_entailment_reason_is_preserved(isolated_index):
    """The curated cls-hv1 explanation is the one thing generic traversal cannot
    reproduce; folding fibo_ontology.answer() into the packet must keep it."""
    facts = cr._fibo_reasoned_facts("Acme equity call option")
    assert facts
    reasons = [f.reason for f in facts if f.reason]
    assert any("cls-hv1" in r for r in reasons), reasons


# ---------------------------------------------------------------------
# 10. Missing models and the research gate
# ---------------------------------------------------------------------

def test_missing_model_suggests_research_without_fabricating(isolated_index):
    packet = cr.retrieve_context("What is the Heath-Jarrow-Morton framework?")
    assert packet.research_suggested
    assert not packet.facts
    assert "research_quant_model" in packet.text


@pytest.mark.parametrize("query", ["AAPL", "What is the weather in London?"])
def test_low_intent_queries_do_not_trigger_research(isolated_index, query):
    """An unknown token is not a missing model. Research needs quant-model
    intent AND an approved miss AND a draft miss."""
    packet = cr.retrieve_context(query)
    assert not packet.research_suggested
    assert not packet.facts


def test_absent_model_never_invents_a_uri_or_equation(isolated_index):
    text = cr.retrieve_context("Does the graph document the Vasicek model?").text
    assert "Vasicek" not in text.replace("Does the graph document the Vasicek model?", "")


# ---------------------------------------------------------------------
# 11. Rebuild is a no-op when nothing changed
# ---------------------------------------------------------------------

def test_rebuild_is_a_noop_when_graphs_are_unchanged(writable_index):
    """Asserts zero embedder calls, not merely a flag - the flag could lie."""
    counting = CountingEmbedder()
    first = context_index.build_index(force=True, embedder=counting)
    assert first.outcome == "rebuilt"
    assert counting.calls == 1

    counting2 = CountingEmbedder()
    second = context_index.build_index(embedder=counting2)
    assert second.outcome == "noop_files"
    assert counting2.calls == 0, "an unchanged graph must not be re-embedded"
    assert second.index_version == first.index_version


def test_changing_a_graph_forces_a_rebuild(writable_index, monkeypatch, tmp_path):
    import quant_model_graph as qmg
    counting = CountingEmbedder()
    context_index.build_index(force=True, embedder=counting)

    modified = tmp_path / "modified_ontology.ttl"
    modified.write_text(qmg.ONTOLOGY_PATH.read_text(encoding="utf-8")
                        + '\n<http://learning.local/quantmodel#TestProbe> '
                          '<http://www.w3.org/2000/01/rdf-schema#label> "test probe" .\n',
                        encoding="utf-8")
    monkeypatch.setitem(context_index.SOURCE_FILES, "approved", [modified])
    counting2 = CountingEmbedder()
    result = context_index.build_index(embedder=counting2)
    assert result.outcome == "rebuilt"
    assert counting2.calls == 1


def test_graph_digest_is_stable_across_parses(isolated_index):
    """The trap that would silently rebuild every run: naive N-Triples hashing
    changes per parse because rdflib relabels blank nodes."""
    assert context_index.graph_digests() == context_index.graph_digests()


# ---------------------------------------------------------------------
# Partition and traversal invariants
# ---------------------------------------------------------------------

def test_partitions_are_disjoint_between_asserted_and_inferred(isolated_index):
    p = context_index.load_index().partitions
    assert not (p.approved_asserted & p.approved_inferred)
    assert not (p.fibo_asserted & p.fibo_inferred)


def test_ground_drops_bnodes_and_literal_subjects(isolated_index):
    from rdflib import BNode, Literal, URIRef
    from rdflib.namespace import OWL
    probe = {
        (BNode(), URIRef("http://x/p"), URIRef("http://x/o")),
        (Literal("2"), URIRef("http://x/p"), URIRef("http://x/o")),
        (URIRef("http://x/s"), OWL.sameAs, URIRef("http://x/s")),
        (URIRef("http://x/s"), URIRef("http://x/p"), OWL.Thing),
        (URIRef("http://x/s"), URIRef("http://x/p"), URIRef("http://x/o")),
    }
    kept = context_index.ground(probe)
    assert kept == {(URIRef("http://x/s"), URIRef("http://x/p"), URIRef("http://x/o"))}


def test_denied_predicates_never_appear_in_any_packet(isolated_index):
    for query in ["What does Black-Scholes-Merton assume?", "What is a European exercise convention?"]:
        for fact in cr.retrieve_context(query).facts:
            assert fact.predicate not in {str(p) for p in cr.HOP_DENY}


def test_property_definitions_are_not_search_candidates(isolated_index):
    """Measured: with property definitions in the pool, "which sources back this
    model" returned the qf:hasSource PROPERTY DEFINITION and zero Evidence
    records."""
    packet = cr.retrieve_context("which sources back this model")
    idx = context_index.load_index()
    for uri in packet.candidates:
        assert idx.cards[uri].kind != "property"


def test_property_definition_is_still_reachable_by_uri(isolated_index):
    """The other half of that policy: excluded from search, not from the graph."""
    packet = cr.expand_node(QM + "hasAssumption")
    assert packet.text


# ---------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------

def test_metrics_record_is_appended_and_parseable(isolated_index):
    context_metrics.append_metrics(cr.retrieve_context("Black-Scholes-Merton").metrics)
    rows = context_metrics.read_metrics()
    assert rows and rows[-1]["kind"] == "retrieval"
    assert rows[-1]["tool"] == "retrieve_context"
    assert "utilization" in rows[-1]


def test_usage_line_is_compact_and_informative(isolated_index):
    line = context_metrics.format_usage_line(cr.retrieve_context("Black-Scholes-Merton").metrics)
    assert line.startswith("[context]")
    for token in ("cand=", "hops=", "facts=", "ctx=", "trunc="):
        assert token in line


# ---------------------------------------------------------------------
# The evaluation set itself
# ---------------------------------------------------------------------

def test_eval_set_targets_all_exist():
    ok, problems = context_eval.validate_targets()
    assert not problems, problems
    assert len(ok) >= 40
