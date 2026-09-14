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
import quant_model_graph as qmg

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


def test_named_model_profile_is_not_hijacked_by_exercise_convention(isolated_index):
    query = ("Black-Scholes-Merton model family inputs outputs assumptions governing "
             "equation calibration parameters numerical method exercise convention "
             "early exercise limitations implementation")
    index = context_index.load_index()
    assert cr.classify_query(query, index) == "model"


def test_everyday_constant_volatility_paraphrase_is_lexically_grounded(isolated_index):
    query = "why does one fixed number for price swings fail to match quoted market prices"
    rows = context_index.load_index().lexical.search(
        query, limit=5, partitions={"approved"},
    )

    assert rows[0][0] == QM + "BlackScholesMerton_ConstantVolatilityLimitation"

    packet = cr.retrieve_context(query)
    assert packet.draft_pointer is None
    assert QM + "BlackScholesMerton_ConstantVolatilityLimitation" in packet.candidates[:5]


def test_positive_capability_query_penalizes_negative_capability_card():
    query = "Which model handles American early exercise?"
    assert cr._capability_polarity_multiplier(
        query, "The basic method does not value early exercise.",
    ) == 0.5
    assert cr._capability_polarity_multiplier(
        query, "The model supports American early exercise.",
    ) == 1.0
    assert cr._capability_polarity_multiplier(
        "Which model cannot handle early exercise?",
        "The basic method does not value early exercise.",
    ) == 1.0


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
    assert not packet.candidates
    assert not packet.facts, "a pointer-only model miss must not include unrelated approved facts"
    assert all(f.graph_source != "draft" for f in packet.facts)
    assert packet.draft_pointer is not None
    assert "NOT canonical" in packet.draft_pointer


def test_pointer_only_abstention_ignores_generic_approved_model_matches(isolated_index):
    """Question framing must not let the generic token ``model`` defeat the
    pointer-only abstention for an exact draft identity."""
    query = "What is the rough Bergomi rBergomi stochastic volatility model?"
    index = context_index.load_index()

    assert cr._query_names_model(query, index.cards[QM + "RoughBergomiModel"])
    assert not cr._query_names_model(query, index.cards[BSM])
    assert not cr._query_names_model(query, index.cards[QM + "BinomialTreeModel"])

    packet = cr.retrieve_context(query)
    assert packet.draft_pointer is not None
    assert not packet.candidates
    assert not packet.facts


def test_graph_write_invalidates_the_in_process_context_index(tmp_path, monkeypatch):
    monkeypatch.setattr(qmg, "DRAFTS_PATH", tmp_path / "drafts.ttl")
    monkeypatch.setattr(qmg, "DRAFTS_HEADER_PATH", tmp_path / "missing-header.ttl")
    monkeypatch.setattr(context_index, "_CACHED", object())

    qmg._write_drafts(qmg.Graph())

    assert context_index._CACHED is None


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
    """Both halves of the trigger, because only asserting the one-hop half makes
    this a duplicate of the test above - it would still pass if the second hop
    were unreachable, which is the failure it exists to catch.

    A relationship question is the cheapest reliable trigger: hop 1 reaches
    Black-Scholes's own attributes, none of whose objects is a model card, so
    the stated `qclass == "relationship"` condition fires. Deterministic on the
    hashing stub - it follows from the graph shape, not from embedding scores.
    """
    plain = cr.retrieve_context("What does Black-Scholes-Merton assume?")
    assert plain.metrics.hops_used == 1

    related = cr.retrieve_context("How does Black-Scholes-Merton relate to other models?")
    assert related.metrics.hops_used == 2
    # The counter must reflect traversal, not merely have been incremented.
    assert [f for f in related.facts if f.hop == 2]
    assert related.metrics.traversed_nodes > plain.metrics.traversed_nodes
    # A wider hop is still bound by the trust boundary: the one edge that would
    # answer this question directly (Heston generalizes Black-Scholes) is a
    # DRAFT assertion, and reaching further must not be a way around that.
    assert all(f.graph_source != "draft" for f in related.facts)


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
            assert line.strip().startswith(("uri=", "target_uri=", "evidence=", "url=")), line


def test_packet_text_is_only_produced_by_the_renderer(isolated_index):
    """Facts carry prose statements built from labels and PREDICATE_GLOSS, never
    from rdflib serialization."""
    packet = cr.retrieve_context("What does Black-Scholes-Merton assume?")
    for fact in packet.facts:
        assert not fact.statement.startswith("<")
        assert "^^" not in fact.statement


def test_packet_keeps_authority_on_typed_facts_not_prompt_text(isolated_index):
    packet = cr.retrieve_context("Black-Scholes-Merton model")
    asserted = next(
        fact for fact in packet.facts
        if "belongs to model family closed-form" in fact.statement
    )
    assert asserted.graph_source == "approved"
    assert asserted.answer_tag == "[Quant-model metadata]"

    entailed = next(
        fact for fact in packet.facts
        if "European-option pricing model" in fact.statement
    )
    assert entailed.status == "entailed"
    assert entailed.answer_tag == "[OWL-RL entailment]"

    sourced = next(fact for fact in packet.facts if "documented by" in fact.statement)
    assert sourced.answer_tag == "[Source-backed claim]"
    for redundant in ("answer_tag=", "graph_source=", "status=", "predicate="):
        assert redundant not in packet.text


def test_model_packet_emits_stable_fact_ids_and_complete_equation_bundles(isolated_index):
    # No max_tokens: this test asserts an UNtruncated packet, so it has to ask
    # for the profile's own budget rather than a number that predates the
    # definitions the packet now carries.
    packet = cr.retrieve_context("Black-Scholes-Merton model")
    emitted = [fact for fact in packet.facts if fact.answer_tag]
    equations = [fact for fact in emitted if fact.predicate == str(qmg.QF.hasEquation)]

    assert equations
    assert packet.metrics.truncation_reason is None
    assert all(f"id={fact.fact_id}" in packet.text for fact in emitted)
    for relationship in equations:
        bundle = [
            fact for fact in emitted
            if fact.bundle_id == relationship.bundle_id and fact.atomic_bundle
        ]
        assert any(fact.predicate == str(qmg.QF.latex) for fact in bundle) or any(
            fact.predicate == str(qmg.QF.qualitativeOnly) for fact in bundle
        )


def test_scope_conflict_is_detected_from_graph_relations(isolated_index):
    packet = cr.retrieve_context("Black-Scholes-Merton model", max_tokens=4000)

    assert len(packet.conflicts) == 1
    conflict = packet.conflicts[0]
    assert conflict.resolution == "scoped"
    assert conflict.left_scopes != conflict.right_scopes
    assert "CONSISTENCY CHECK" in packet.text
    assert "resolution=scoped" in packet.text


def test_source_roles_are_explicit_and_not_inferred_from_titles(isolated_index):
    packet = cr.retrieve_context("Black-Scholes-Merton model", max_tokens=4000)
    source_facts = [
        fact for fact in packet.facts
        if fact.predicate == str(qmg.QF.hasSource)
    ]

    assert {fact.source_role for fact in source_facts} == {
        "original", "foundational", "extension",
    }
    assert "source_role=" not in packet.text


def test_repeated_subject_uri_is_emitted_once(isolated_index):
    packet = cr.retrieve_context("Black-Scholes-Merton model")
    exact_subject_lines = [
        line for line in packet.text.splitlines()
        if line.strip() == f"uri={BSM}"
    ]
    assert len(exact_subject_lines) == 1


def test_equation_relation_exposes_a_safe_drilldown_target(isolated_index):
    packet = cr.retrieve_context("Black-Scholes-Merton governing equation", max_tokens=2500)
    pde = QM + "BlackScholesMerton_PDE"
    assert f"target_uri={pde}" in packet.text

    expanded = cr.expand_node(pde, max_tokens=1000)
    assert "has the form" in expanded.text
    assert "\\frac{\\partial V}" in expanded.text


def test_expand_node_normalizes_observed_agent_predicate_aliases(isolated_index):
    packet = cr.expand_node(
        BSM, ["isImplementedBy", "isDefinedByEquation"], max_tokens=2000,
    )
    predicates = {fact.predicate for fact in packet.facts}
    assert str(qmg.QF.implementedBy) in predicates
    assert str(qmg.QF.hasEquation) in predicates
    assert "None of the requested predicates" not in packet.text


def test_implementation_status_aliases_return_descriptor_instead_of_zero(isolated_index):
    packet = cr.expand_node(
        QM + "BlackScholesMerton_Implementation",
        ["hasStatus", "implementationStatus", "status"],
        max_tokens=1000,
    )
    predicates = {fact.predicate for fact in packet.facts}
    assert str(qmg.QF.pythonPath) in predicates
    assert str(qmg.RDF.type) in predicates
    assert "None of the requested predicates" not in packet.text


def test_evidence_batch_prioritizes_every_citation_and_claim(isolated_index):
    uris = [
        QM + "BlackScholesMerton_Evidence_BlackScholes1973",
        QM + "BlackScholesMerton_Evidence_Merton1973",
        QM + "BlackScholesMerton_Evidence_Heston1993",
    ]
    packet = cr.get_evidence(uris, max_tokens=3000)

    assert packet.candidates == uris
    assert packet.metrics.candidate_count == 3
    assert packet.text.count("CONTEXT PACKET") == 1
    for expected in (
        "Journal of Political Economy",
        "Bell Journal of Economics and Management Science",
        "Review of Financial Studies",
        "supports the claim",
        "has source role",
        "id=f-",
    ):
        assert expected in packet.text
    assert "answer_tag=" not in packet.text
    assert "url=http" not in packet.text


def test_evidence_batch_deduplicates_repeated_uri(isolated_index):
    uri = QM + "BlackScholesMerton_Evidence_BlackScholes1973"
    packet = cr.get_evidence([uri, uri], max_tokens=1000)
    assert packet.candidates == [uri]
    assert packet.metrics.candidate_count == 1
    assert packet.text.count("Journal of Political Economy") == 1


# ---------------------------------------------------------------------
# 7/8. Budgets
# ---------------------------------------------------------------------

def test_default_packet_is_within_the_default_budget(isolated_index):
    """Default retrieval remains below the product's 4,000-token target."""
    assert context_budget.PROFILES["single_node"].max_tokens == 4000
    assert context_budget.PROFILES["comparison"].max_tokens == 4000
    for query in ["What does Black-Scholes-Merton assume?",
                  "Which paper introduced Black-Scholes?",
                  "What is a European exercise convention?"]:
        packet = cr.retrieve_context(query)
        ceiling = context_budget.PROFILES[packet.profile].max_tokens
        assert context_budget.estimate_tokens(packet.text) < ceiling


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


def test_named_model_miss_drops_topically_related_canonical_facts(isolated_index):
    """A research hand-off is an abstention, even when domain terms retrieve
    a different approved model with high lexical overlap."""
    packet = cr.retrieve_context("Garman-Kohlhagen currency option pricing model")

    assert packet.research_suggested
    assert packet.candidates == []
    assert packet.facts == []
    assert "Black-Scholes" not in packet.text
    assert "American exercise" not in packet.text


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


# ---------------------------------------------------------------------
# Definitions, completion sets, and the detail band
#
# A live run of "tell me about the black scholes model" came back as 38
# relationship triples with not one sentence of meaning in it, and listed five
# of the model's six assumptions as though that were the whole set. Both are
# retrieval-layer defects, and both are pinned here.
# ---------------------------------------------------------------------

def test_a_model_packet_states_what_the_model_is(isolated_index):
    packet = cr.retrieve_context("Black-Scholes model")
    own_definition = [
        fact for fact in packet.facts
        if fact.subject_uri == BSM
        and fact.predicate == str(cr.SKOS.definition)
        and fact.answer_tag
    ]
    assert own_definition, "packet described the model without ever defining it"
    assert "geometric Brownian motion" in own_definition[0].statement


def test_child_definitions_travel_with_the_facts_they_explain(isolated_index):
    """Most children arrive defined, and a definition never arrives orphaned.

    NOT every child: detail is the first thing the budget sheds, so demanding
    a definition for all of them would fail the moment a wider record is added
    - and would be asserting the opposite of the shedding rule the next test
    pins down.
    """
    import context_answer

    packet = cr.retrieve_context("Black-Scholes model")
    emitted = [fact for fact in packet.facts if fact.answer_tag]
    defined = {
        fact.subject_uri for fact in emitted
        if fact.predicate == str(cr.SKOS.definition)
    }
    children = {
        fact.object_uri for fact in emitted
        if fact.predicate_label in {"hasAssumption", "hasInput", "hasOutput",
                                    "hasLimitation", "hasCalibrationParameter"}
    }
    assert children, "no child facts retrieved at all"
    covered = children & defined
    assert len(covered) >= 0.7 * len(children), (
        f"only {len(covered)} of {len(children)} children were defined"
    )

    # Nothing is defined that the model does not actually link to.
    model_linked = children | {BSM} | {
        fact.object_uri for fact in emitted if fact.object_uri
    }
    assert defined <= model_linked

    # A surviving definition is bound to its parent: selecting the parent
    # fact renders the definition with it.
    context_answer.ANSWER_LEDGER.reset()
    context_answer.ANSWER_LEDGER.add_packet(packet)
    parent = next(
        fact for fact in emitted
        if fact.predicate_label == "hasAssumption" and fact.object_uri in defined
    )
    expanded = set(context_answer.ANSWER_LEDGER.expanded_ids([parent.fact_id]))
    assert any(
        context_answer.ANSWER_LEDGER.facts[fid].subject_uri == parent.object_uri
        and context_answer.ANSWER_LEDGER.facts[fid].predicate == str(cr.SKOS.definition)
        for fid in expanded
    )


def test_detail_never_displaces_a_load_bearing_fact(isolated_index):
    """Definitions rank into their own band below every substantive fact.

    Scored naively they outranked the model's family, inputs and equations and
    pushed them out of the packet entirely - a strictly worse answer than
    having no definitions at all.
    """
    packet = cr.retrieve_context("Black-Scholes model")
    detail = [fact for fact in packet.facts if fact.detail]
    substantive = [fact for fact in packet.facts if not fact.detail]
    assert detail and substantive
    assert max(f.relevance for f in detail) < min(f.relevance for f in substantive)

    # Under pressure, detail is what goes. Squeezed deliberately: the full
    # profile budget now fits the whole record, so an unconstrained packet
    # drops nothing and would assert nothing.
    squeezed = cr.retrieve_context("Black-Scholes model", max_tokens=3000)
    dropped = [fact for fact in squeezed.facts if not fact.answer_tag]
    kept = [fact for fact in squeezed.facts if fact.answer_tag]
    assert dropped, "budget of 3000 should not have fitted the whole record"
    assert any(fact.detail for fact in dropped)
    assert not any(not fact.detail for fact in dropped), (
        "enrichment displaced a substantive fact"
    )
    substantive_dropped = [fact for fact in dropped if not fact.detail]
    substantive_kept = [fact for fact in kept if not fact.detail]
    assert len(substantive_kept) > len(substantive_dropped)


def test_a_models_assumption_set_cannot_be_answered_in_part(isolated_index):
    """The exact live failure: five of six assumptions rendered as the set."""
    import context_answer

    packet = cr.retrieve_context("Black-Scholes model")
    context_answer.ANSWER_LEDGER.reset()
    context_answer.ANSWER_LEDGER.add_packet(packet)
    ledger = context_answer.ANSWER_LEDGER

    assumptions = [
        fact for fact in packet.facts
        if fact.predicate_label == "hasAssumption" and fact.answer_tag
    ]
    assert len(assumptions) >= 3

    partial = [fact.fact_id for fact in assumptions[:-1]]
    expanded = set(ledger.expanded_ids(partial))
    assert {fact.fact_id for fact in assumptions} <= expanded

    # The same rule holds for every other closed set on the record.
    for predicate in ("hasInput", "hasOutput", "hasLimitation", "hasEquation"):
        members = [
            fact for fact in packet.facts
            if fact.predicate_label == predicate and fact.answer_tag
        ]
        if len(members) < 2:
            continue
        one = ledger.expanded_ids([members[0].fact_id])
        assert {fact.fact_id for fact in members} <= set(one), predicate


def test_evidence_scope_bookkeeping_never_reaches_a_packet(isolated_index):
    """qf:establishesScope qualifies the SOURCE, not the claim.

    Printed beside a citation it would read as though the citation itself only
    held under that scope, so it is denied at traversal like qf:validUnder.
    """
    packet = cr.retrieve_context("Black-Scholes model")
    assert not [
        fact for fact in packet.facts
        if fact.predicate == str(qmg.QF.establishesScope)
    ]
    assert "establishesScope" not in packet.text
