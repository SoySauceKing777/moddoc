# ontology/query.py
#
# Agent-facing entry point over the built graph (build_graph.graph()):
# answer()/format_answer() match quantlib_index.search's shape so the
# search_engine_ontology tool in agents/model_agent.py wraps this exactly
# the way _search_quantlib_api already wraps quantlib_index.answer/
# format_answer. Deliberately lexical, no embeddings - the graph is a
# dozen hand-authored characteristics plus a few hundred quantlib_index
# facts, well within what a simple label-token overlap can rank.

import re

from rdflib.namespace import RDF, RDFS

from .build_graph import MDX, graph

_WORD = re.compile(r"[A-Za-z]+")


def _tokens(text) -> set:
    return {w.lower() for w in _WORD.findall(text or "")}


def _label(g, subject) -> str:
    for _, _, label in g.triples((subject, RDFS.label, None)):
        return str(label)

    return str(subject).rsplit("#", 1)[-1]


def search(query: str, limit: int = 3) -> list:
    """Rank ProductCharacteristics against a free-text query by label
    token overlap. Returns (subject, label) pairs, highest overlap first.
    """

    g = graph()
    query_tokens = _tokens(query)

    if not query_tokens:
        return []

    scored = []

    for subject in g.subjects(RDF.type, MDX.ProductCharacteristic):
        label = _label(g, subject)
        overlap = len(query_tokens & _tokens(label))

        if overlap:
            scored.append((overlap, subject, label))

    scored.sort(key=lambda item: (-item[0], item[2]))

    return [(subject, label) for _, subject, label in scored[:limit]]


def _describe_characteristic(g, subject, label) -> dict:
    equivalent_to = next(g.objects(subject, MDX.equivalentTo), None)
    requires_engine = next(g.objects(subject, MDX.requiresEngine), None)
    mapping = next(g.objects(subject, MDX.inputMapping), None)
    reason = next(g.objects(subject, MDX.reason), None)

    if equivalent_to is not None:
        return {
            "characteristic": label,
            "kind": "equivalence",
            "engine": _label(g, equivalent_to),
            "mapping": str(mapping) if mapping else None,
            "reason": str(reason) if reason else None,
        }

    return {
        "characteristic": label,
        "kind": "boundary",
        "engine": _label(g, requires_engine) if requires_engine is not None else None,
        "mapping": None,
        "reason": str(reason) if reason else None,
    }


def _engines_for_instrument(g, query_tokens: set, limit: int = 5) -> list:
    """Instruments whose (inferred) label overlaps the query, with the
    engines quantlib_index verified price them - the payoff of merging
    quantlib_index's own facts into the graph, not just the hand-authored
    equivalence/boundary knowledge.
    """

    matches = []

    for instrument in g.subjects(RDF.type, MDX.Instrument):
        label = _label(g, instrument)

        if _tokens(label) & query_tokens:
            engines = sorted(_label(g, e) for e in g.subjects(MDX.prices, instrument))

            if engines:
                matches.append({"instrument": label, "engines": engines})

    return matches[:limit]


def answer(query: str) -> dict:
    """Which hand-authored characteristics match the query (equivalence or
    boundary), plus which quantlib_index-verified engines price any
    instrument whose name overlaps it.
    """

    g = graph()
    query_tokens = _tokens(query)

    return {
        "query": query,
        "matches": [_describe_characteristic(g, subject, label) for subject, label in search(query)],
        "instrument_matches": _engines_for_instrument(g, query_tokens),
    }


def format_answer(result: dict) -> str:
    """Render answer() as one prompt-ready block."""

    if not result["matches"] and not result["instrument_matches"]:
        return "No matching engine-selection knowledge found in the ontology."

    blocks = []

    for match in result["matches"]:
        if match["kind"] == "equivalence":
            blocks.append(
                f"EQUIVALENCE - {match['characteristic']}: adapt {match['engine']}. "
                f"{match['mapping']} {match['reason']}"
            )
        else:
            blocks.append(
                f"BOUNDARY - {match['characteristic']}: needs {match['engine'] or 'an unwired engine'}. "
                f"{match['reason']}"
            )

    for instrument_match in result["instrument_matches"]:
        blocks.append(
            f"KNOWN ENGINES for {instrument_match['instrument']}: {', '.join(instrument_match['engines'])}"
        )

    return "\n\n".join(blocks)
