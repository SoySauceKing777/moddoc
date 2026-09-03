# test_ontology.py
#
# The engine-selection ontology exists to replace prose an agent re-reads
# and re-reasons over with a graph it can query and get real inference
# from - so the tests are about that graph actually being correct and the
# reasoner actually having run, not just that the file parses:
#
#   - every WiredEngine really is a registered engine (discover_engines());
#   - the OWL disjointness/functional constraints in vocab.ttl actually
#     hold over the built graph, not just declared;
#   - RDFS domain/range inference actually fires - an instrument typed
#     only via mdx:prices's range, never asserted explicitly;
#   - the agent-facing answer()/format_answer() return the right facts.

import pytest

from ontology.build_graph import MDX, graph
from ontology.query import answer
from pricing.engine import discover_engines
from rdflib.namespace import RDF, RDFS


@pytest.fixture(scope="module")
def g():
    return graph()


# ---------------------------------------------------------------------------
# Wired engines in the ontology match the real registry
# ---------------------------------------------------------------------------

def test_every_wired_engine_is_really_registered(g):
    engines = discover_engines()
    wired_subjects = list(g.subjects(RDF.type, MDX.WiredEngine))
    assert wired_subjects, "no WiredEngine individuals found in the graph"

    for subject in wired_subjects:
        label = next(g.objects(subject, RDFS.label), None)
        assert label is not None, f"{subject} has no rdfs:label"
        assert str(label) in engines, (
            f"vocab.ttl claims '{label}' is wired, but discover_engines() doesn't have it - "
            "the ontology has drifted from the real engine registry"
        )


# ---------------------------------------------------------------------------
# OWL constraints actually hold over the built (post-reasoning) graph
# ---------------------------------------------------------------------------

def test_no_characteristic_is_both_equivalence_and_boundary(g):
    for subject in g.subjects(RDF.type, MDX.ProductCharacteristic):
        has_equivalence = next(g.objects(subject, MDX.equivalentTo), None) is not None
        has_boundary = next(g.objects(subject, MDX.requiresEngine), None) is not None

        assert not (has_equivalence and has_boundary), (
            f"{subject} is asserted as both an equivalence and a boundary - "
            "these are declared owl:AllDisjointProperties in vocab.ttl"
        )


def test_every_characteristic_is_one_or_the_other(g):
    for subject in g.subjects(RDF.type, MDX.ProductCharacteristic):
        has_equivalence = next(g.objects(subject, MDX.equivalentTo), None) is not None
        has_boundary = next(g.objects(subject, MDX.requiresEngine), None) is not None

        assert has_equivalence or has_boundary, f"{subject} has neither - dead entry"


# ---------------------------------------------------------------------------
# RDFS inference actually ran, not just that the graph parses
# ---------------------------------------------------------------------------

def test_rdfs_range_inference_actually_fired(g):
    """mdx:prices declares rdfs:range mdx:Instrument in vocab.ttl. Bond is
    never explicitly typed mdx:Instrument anywhere in vocab.ttl or the
    quantlib_index-derived facts - if it shows up as one anyway, the
    RDFS entailment rule (not just triple storage) actually ran.
    """

    bond = MDX["Bond"]
    engines_pricing_bond = list(g.subjects(MDX.prices, bond))

    assert engines_pricing_bond, "expected at least one engine priced against Bond in quantlib_index"
    assert (bond, RDF.type, MDX.Instrument) in g, (
        "Bond was never entailed as an Instrument - RDFS range inference didn't fire"
    )


def test_low_confidence_provenance_excluded(g):
    """inferred-from-name is the lowest-confidence, unverified provenance
    tier - it must not become an asserted mdx:prices fact in an ontology
    meant to be trusted."""

    from quantlib_index.search import load as load_quantlib_index

    index = load_quantlib_index()
    inferred_only = [
        name for name, entry in index["engine_map"].items()
        if entry.get("provenance") == "inferred-from-name"
    ]

    assert inferred_only, "expected at least one inferred-from-name engine to test against"

    for name in inferred_only:
        assert not list(g.triples((MDX[name], MDX.prices, None))), (
            f"{name} has provenance 'inferred-from-name' but was asserted into the graph anyway"
        )


# ---------------------------------------------------------------------------
# Agent-facing answer()
# ---------------------------------------------------------------------------

def test_answer_fx_option_returns_black_scholes_equivalence():
    result = answer("FX option European exercise")

    equivalences = [m for m in result["matches"] if m["kind"] == "equivalence"]
    assert equivalences, "expected at least one equivalence match for an FX option"
    assert equivalences[0]["engine"] == "Black-Scholes"
    assert "q=foreign rate" in equivalences[0]["mapping"]


def test_answer_corporate_bond_returns_boundary_not_equivalence():
    result = answer("credit-sensitive corporate bond")

    assert not any(m["kind"] == "equivalence" for m in result["matches"]), (
        "a risky bond must never come back as an equivalence to a wired engine"
    )
    boundaries = [m for m in result["matches"] if m["kind"] == "boundary"]
    assert boundaries
    assert boundaries[0]["engine"] == "RiskyBondEngine"
