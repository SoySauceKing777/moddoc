# ontology/build_graph.py
#
# Assembles the engine-selection RDF graph: the hand-authored facts in
# vocab.ttl (which engines/instruments/characteristics exist, which
# characteristics are equivalences vs. boundaries) plus auto-generated
# mdx:prices triples mined from quantlib_index's own engine_map - then
# runs an RDFS/OWL-RL reasoner (owlrl) over the result so domain/range
# typing and the AllDisjointProperties/FunctionalProperty constraints in
# vocab.ttl are actually entailed, not just declared.

from pathlib import Path

import owlrl
from rdflib import RDF, Graph, Namespace

from quantlib_index.search import load as load_quantlib_index

MDX = Namespace("http://moddoc.local/ontology#")
VOCAB_PATH = Path(__file__).parent / "vocab.ttl"

# Provenance tiers quantlib_index itself treats as verified (see
# quantlib_index/harvest.py) - excludes "inferred-from-name", the
# lowest-confidence, unverified name-shape guess. Asserting a fact into an
# ontology meant to be trusted is a stronger claim than surfacing it as a
# ranked hint the way quantlib_index.answer() does, so the bar is higher
# here than it is there.
_TRUSTED_PROVENANCE = {"cpp-header", "swig-template", "python-docs", "corpus-only"}

_graph = None


def _mint(name: str):
    """QuantLib class names (AnalyticEuropeanEngine, VanillaOption, ...)
    are already valid RDF local names - used directly, so an engine named
    the same way in vocab.ttl and in quantlib_index resolves to the same
    individual instead of two disconnected ones."""

    return MDX[name]


def _add_quantlib_facts(graph: Graph) -> None:
    index = load_quantlib_index()

    for engine_name, entry in index.get("engine_map", {}).items():
        instrument = entry.get("instrument")
        provenance = entry.get("provenance")

        if not instrument or provenance not in _TRUSTED_PROVENANCE:
            continue

        graph.add((_mint(engine_name), MDX.prices, _mint(instrument)))
        graph.add((_mint(engine_name), RDF.type, MDX.PricingEngine))


def build() -> Graph:
    """Build the graph fresh: hand-authored vocab + quantlib_index facts,
    then materialize RDFS/OWL-RL entailment. Not cached - call graph()
    for the cached singleton most callers want.
    """

    graph = Graph()
    graph.bind("mdx", MDX)
    graph.parse(VOCAB_PATH, format="turtle")

    _add_quantlib_facts(graph)

    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(graph)

    return graph


def graph() -> Graph:
    """Build once, reuse - same shape as pricing/engine.py's
    discover_engines() relative to its callers."""

    global _graph

    if _graph is None:
        _graph = build()

    return _graph
