# ontology
#
# RDF/OWL formalization of engine-selection knowledge: skills.md's old
# EQUIVALENCE/BOUNDARY entries plus quantlib_index's engine-instrument
# mappings, merged into one graph and reasoned over with RDFS/OWL-RL
# (owlrl) rather than read as prose. See vocab.ttl for the hand-authored
# facts and build_graph.py for how it's assembled; query.py is the
# agent-facing entry point (answer/format_answer, wrapped by the
# search_engine_ontology tool in agents/model_agent.py).

from .query import answer, format_answer, search

__all__ = ["answer", "format_answer", "search"]
