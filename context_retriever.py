"""
context_retriever.py - runtime half of the retrieval layer.

    classify -> hybrid search -> gate -> RRF -> one-hop expand -> rank -> pack

Everything here reads the CACHED partitions written by context_index. OWL-RL
never runs at query time.

THE THREE THINGS THIS MODULE GUARANTEES

1. Drafts are invisible, not merely down-ranked.
   `visibility="approved_only"` is the default and no agent-facing tool exposes
   a way to change it. The draft partition is opened only to emit a POINTER
   ("an unapproved draft exists, call research_quant_model"), never content.
   This preserves quant_model_graph.query_model()'s choke point instead of
   softening it into a ranking preference. Measured motivation: on a merged
   closure, `HestonModel qf:generalizes BlackScholesMerton` (a DRAFT assertion)
   would make an approved Black-Scholes packet claim it is "generalized by
   Heston".

2. The token ceiling is enforced on characters, so it cannot be wrong.
   See context_budget - `len(packet.text) <= max_chars_for(max_tokens)` is a
   property of the emitted string, not of a token estimate.

3. No RDF syntax reaches a prompt.
   format_packet() is the ONLY producer of packet text, and it renders from
   ContextFact fields (labels + PREDICATE_GLOSS), never from a serializer.

WHY GATING HAPPENS BEFORE FUSION
  For an absent model the semantic channel still returns its nearest neighbours
  - measured, "HJM" retrieves an unrelated StrikePrice card at 0.210. Ungated
  RRF would hand those rank-1 fused scores and confidently answer about the
  wrong thing. Gating first makes "no candidates" a reachable state, which is
  what the missing-model behaviour is built on.

WHY RESEARCH IS NOT TRIGGERED BY AN UNKNOWN TOKEN
  An unrecognised acronym may be a typo, a ticker, or simply unrelated. The
  governed research workflow is suggested only when quant-model intent is high
  AND the approved lookup missed AND the draft lookup missed. And this module
  never CALLS research - it returns a pointer and lets the agent decide, which
  keeps a network-touching workflow out of a retrieval tool.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

from rdflib import Literal, RDF, RDFS, URIRef
from rdflib.namespace import OWL

import context_budget
import context_index as cindex
import context_metrics
import context_vocabulary as vocab
import fibo_ontology
import quant_model_graph as qmg

QF = qmg.QF
SKOS = qmg.SKOS
DCT = qmg.DCT
FIBO_SWP = "https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/Swaps/"
FIBO_OPT = "https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/Options/"
POLICY_NS = "http://learning.local/quantfinance#"

# --- gates -----------------------------------------------------------
K_RRF = 10               # not the conventional 60: with ~200 docs and two
                         # rankers, k=60 flattens ranks 1-8 into near-parity
TAU_SEM_REAL = 0.35      # separates every real query (>=0.39) from HJM (<=0.21)
TAU_SEM_STUB = 0.55      # the hashing stub is noisier; demand more of it
TAU_LEX_REL = 0.20       # keep lexical hits within 20% of the top score
TAU_FACT = 0.30          # facts below this are dropped before packing
TAU_INTENT = 0.5         # quant-model intent required before suggesting research

# --- traversal -------------------------------------------------------
HOP1_ALLOW: dict[URIRef, float] = {
    QF.hasAssumption: 1.00, QF.hasLimitation: 1.00, QF.hasEquation: 0.95,
    QF.hasSource: 0.90, QF.supportsEarlyExercise: 0.90,
    QF.requiresExerciseConvention: 0.90, QF.hasInput: 0.85, QF.hasOutput: 0.85,
    QF.hasCalibrationParameter: 0.85, QF.sourceEvidence: 0.85,
    QF.generalizes: 0.80, QF.alternativeTo: 0.80, QF.reviewStatus: 0.80,
    QF.modelFamily: 0.75, QF.numericalMethod: 0.75, QF.appliesTo: 0.75,
    RDF.type: 0.70, RDFS.subClassOf: 0.65, QF.implementedBy: 0.60,
    URIRef(FIBO_OPT + "hasExerciseStyle"): 1.00,
    URIRef(FIBO_SWP + "hasLeg"): 0.95,
    URIRef(POLICY_NS + "standardPricingModelFor"): 0.85,
}

HOP2_ALLOW = {QF.sourceEvidence, QF.hasSource, QF.generalizes, QF.alternativeTo,
              QF.requiresExerciseConvention, URIRef(FIBO_OPT + "hasExerciseStyle"),
              RDFS.subClassOf}

# Schema plumbing. Never traversed; reachable only through explain_inference().
HOP_DENY = {RDFS.domain, RDFS.range, RDF.first, RDF.rest, OWL.onProperty,
            OWL.intersectionOf, OWL.someValuesFrom, OWL.onClass, OWL.hasValue,
            OWL.qualifiedCardinality, OWL.equivalentClass, OWL.disjointWith,
            OWL.sameAs, OWL.versionInfo}

# Datatype properties worth showing as card content when a node is reached.
_VALUE_PROPS = (QF.supportsEarlyExercise, QF.reviewStatus, QF.pythonPath,
                QF.unitNote, QF.claimText, QF.latex, DCT.bibliographicCitation,
                DCT.title, QF.sourceURL, QF.retrievalDate)

SOURCE_QUALITY = {"PeerReviewedPaper": 1.0, "OfficialDocumentation": 0.7,
                  "InstitutionalSource": 0.5}


# ---------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------

@dataclass
class ContextFact:
    subject_uri: str
    predicate: str
    object_uri: Optional[str]
    statement: str
    status: str                 # asserted | entailed
    graph_source: str           # fibo | fibo_local_policy | approved | draft
    evidence_uri: Optional[str]
    relevance: float
    hop: int
    reason: Optional[str] = None
    value_url: Optional[str] = None   # a URL-valued literal (e.g. qf:sourceURL).
                                      # Kept out of the prose statement so that
                                      # every URL in a packet sits in a labelled
                                      # field, which is what makes the "no
                                      # serialized RDF" check a clean assertion.


@dataclass
class ContextPacket:
    query: str
    query_class: str
    profile: str
    candidates: list[str]
    facts: list[ContextFact]
    text: str
    metrics: context_metrics.ContextMetrics
    draft_pointer: Optional[str] = None
    research_suggested: bool = False


# ---------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------

_EVIDENCE_WORDS = {"source", "sources", "paper", "cite", "citation", "reference",
                   "published", "publish", "evidence", "provenance", "doi",
                   "author", "who"}
_REL_WORDS = {"relate", "related", "relation", "versus", "vs", "compare",
              "comparison", "difference", "differ", "generalize", "generalizes",
              "alternative", "alternatives", "instead", "between"}
# Split by strength. "option"/"exercise"/"european" appear in plenty of
# quant-MODEL questions ("what does Monte Carlo option pricing assume?"), so
# treating them as decisive sent model questions to the product branch. They now
# only decide when the query names no model.
_PRODUCT_WORDS_STRONG = {"swap", "swaps", "leg", "legs", "floating", "convention",
                         "instrument", "basis", "acme", "counterparty"}
# "fixed" is NOT here: on its own it is ordinary English ("one fixed number for
# price swings"), and the swap sense is already carried by the strong words
# "leg"/"floating"/"swap".
_PRODUCT_WORDS_WEAK = {"exercise", "european", "american", "vanilla", "equity",
                       "strike", "option", "options", "call", "put"}
_PRODUCT_WORDS = _PRODUCT_WORDS_STRONG | _PRODUCT_WORDS_WEAK
_DEFINITION_WORDS = {"define", "definition", "mean", "means", "meaning",
                     "statuses", "vocabulary", "ontology", "exist", "exists"}
_MODEL_INTENT_WORDS = {"model", "models", "assume", "assumes", "assumption",
                       "price", "pricing", "calibrate", "calibration", "equation",
                       "formula", "volatility", "limitation", "limitations",
                       "framework", "method", "simulate", "stochastic"}


def mentions_model(query: str, index: Optional[cindex.LoadedIndex]) -> bool:
    """True when the query names a model, by alias or by label token overlap.
    Used to stop a weak product word hijacking a model question."""
    toks = set(cindex.match_tokens(query))
    if not toks:
        return False
    for local, aliases in vocab.MODEL_ALIASES.items():
        names = {local} | set(aliases)
        for n in names:
            n_toks = set(cindex.match_tokens(n))
            if n_toks and n_toks <= toks:
                return True
    if index is not None:
        for card in index.cards.values():
            if card.kind != "model":
                continue
            n_toks = set(cindex.match_tokens(card.local_name))
            if n_toks and n_toks <= toks:
                return True
    return False


def classify_query(query: str, index: Optional[cindex.LoadedIndex] = None) -> str:
    toks = set(cindex.match_tokens(query))
    if toks & _EVIDENCE_WORDS:
        return "evidence"
    if toks & _REL_WORDS:
        return "relationship"
    if toks & _DEFINITION_WORDS:
        return "definition"
    if toks & _PRODUCT_WORDS_STRONG:
        return "product"
    # Weak product words only decide when no model is named, so
    # "what does Monte Carlo option pricing assume?" stays a model question.
    if (toks & _PRODUCT_WORDS_WEAK) and not mentions_model(query, index):
        return "product"
    return "model"


def intent_confidence(query: str, index: cindex.LoadedIndex) -> float:
    """How strongly this looks like a quant-MODEL question. Gates the research
    suggestion so a ticker or a typo is not mistaken for a missing model."""
    toks = set(cindex.tokenise(query))
    score = 0.0
    if toks & _MODEL_INTENT_WORDS:
        score += 0.6
    if toks & (_PRODUCT_WORDS | _EVIDENCE_WORDS | _REL_WORDS):
        score += 0.2
    # An alias-table near miss: capitalised acronym shapes look like model names.
    if any(re.fullmatch(r"[A-Z]{2,6}", w) for w in re.findall(r"[A-Za-z\-]+", query)):
        score += 0.3
    if len(toks) >= 6:
        score += 0.1
    return min(score, 1.0)


# ---------------------------------------------------------------------
# Candidate generation
# ---------------------------------------------------------------------

def _partitions_for(qclass: str, visibility: str) -> set[str]:
    allowed = {"fibo", "approved"}
    if qclass == "definition":
        allowed.add("schema")
    if visibility == "developer_review":
        allowed.add("draft")
    return allowed


def retrieve_candidates(query: str, qclass: str, profile, index: cindex.LoadedIndex,
                        visibility: str) -> tuple[list[tuple[str, float]], int, float]:
    """Hybrid search with gating BEFORE fusion. Returns
    (candidates, n_before_gate, embed_ms)."""
    allowed_partitions = _partitions_for(qclass, visibility)
    over_fetch = max(profile.max_candidates * 4, 12)

    lex = index.lexical.search(query, limit=over_fetch, partitions=allowed_partitions)
    embed_ms = 0.0
    sem: list[tuple[str, float]] = []
    if index.semantic_available and index.embedder is not None:
        t0 = time.perf_counter()
        qvec = index.embedder.embed([query])[0]
        embed_ms = (time.perf_counter() - t0) * 1000
        allowed = {u for u, c in index.cards.items()
                   if c.partition in allowed_partitions and (c.candidate or "schema" in allowed_partitions)}
        sem = index.store.query(qvec, k=over_fetch, allowed=allowed)

    n_before = len({u for u, _ in lex} | {u for u, _ in sem})

    # --- gate ---
    if lex:
        top = lex[0][1]
        lex = [(u, s) for u, s in lex if s >= TAU_LEX_REL * top]
    tau_sem = TAU_SEM_REAL if index.manifest.get("semantic_available") else TAU_SEM_STUB
    sem = [(u, s) for u, s in sem if s >= tau_sem]

    # NOTE: an earlier version also demanded lexical support (or a score above
    # tau_sem + 0.15) before accepting a semantic hit. That destroyed the
    # paraphrase case this channel exists for: "which method walks backwards
    # through a grid of possible future prices" ranks BinomialTreeModel first
    # semantically at 0.411, with no lexical overlap at all, and the extra rule
    # discarded it. tau_sem alone is sufficient and is what the measurements
    # support - real paraphrase hits sit at 0.33-0.65, absent-model junk at
    # <=0.21, so the threshold separates them without further grounding.

    # --- reciprocal-rank fusion ---
    fused: dict[str, float] = {}
    for ranked in (lex, sem):
        for rank, (uri, _score) in enumerate(ranked, start=1):
            fused[uri] = fused.get(uri, 0.0) + 1.0 / (K_RRF + rank)

    # Partition affinity: a model-class question prefers quant-model cards, a
    # product question prefers FIBO ones. This exists because some words are
    # genuinely ambiguous across the two graphs - "why does one FIXED number for
    # price swings fail..." is a volatility question, but "fixed" lexically
    # matches FixedLeg, FixedInterestRateLeg and FixedFloatInterestRateSwap
    # strongly. A mild preference re-orders those without suppressing them,
    # since a FIBO card can still win on its own merits.
    # ...but only when the classification was CONFIDENT. "Which model handles
    # American early exercise?" and "Which pricing model goes with American
    # exercise?" are near-identical in surface form and want different answers
    # (the binomial tree model, versus the teaching-policy mapping). Both land
    # in `product` on weak words alone, so applying a FIBO preference to that
    # case just picks a winner arbitrarily. When the only evidence is weak
    # product words, no affinity is applied and fusion decides on merit.
    weak_only = (qclass == "product"
                 and not (set(cindex.match_tokens(query)) & _PRODUCT_WORDS_STRONG))
    preferred = None if weak_only else {
        "product": "fibo", "model": "approved", "relationship": "approved",
        "evidence": "approved"}.get(qclass)
    if preferred:
        for uri in list(fused):
            card = index.cards.get(uri)
            if card is None:
                continue
            matches = (card.partition == preferred
                       or (preferred == "approved" and card.partition == "draft"))
            if not matches:
                fused[uri] *= 0.75

    # --- same_as dedup: collapse a teaching-policy namesake into the model it
    # describes, keeping the better score. The policy node stays independently
    # retrievable when the model itself is not also a candidate.
    collapsed: dict[str, float] = {}
    for uri, score in fused.items():
        canonical = vocab.canonical_uri(uri)
        target = canonical if canonical in fused or canonical in index.cards else uri
        collapsed[target] = max(collapsed.get(target, 0.0), score)

    ranked = sorted(collapsed.items(), key=lambda kv: kv[1], reverse=True)
    return ranked[:profile.max_candidates], n_before, embed_ms


# ---------------------------------------------------------------------
# Graph access over the cached partitions
# ---------------------------------------------------------------------

class _GraphView:
    """Indexed access to the cached triples, tagged with partition and
    asserted/entailed status. Built once per retrieval; no reasoning."""

    def __init__(self, partitions: cindex.Partitions, visibility: str) -> None:
        self.by_subject: dict[str, list[tuple]] = {}
        self.meta: dict[tuple, tuple[str, str]] = {}
        for part, status, triples in partitions.visible(visibility):
            for t in triples:
                self.by_subject.setdefault(str(t[0]), []).append(t)
                self.meta[t] = (part, "asserted" if status == "asserted" else "entailed")

    def out(self, uri: str) -> list[tuple]:
        return self.by_subject.get(uri, [])

    def value(self, uri: str, pred) -> Optional[str]:
        for s, p, o in self.out(uri):
            if p == pred:
                return str(o)
        return None

    def source_of(self, triple) -> tuple[str, str]:
        part, status = self.meta.get(triple, ("approved", "asserted"))
        if part == "fibo" and str(triple[0]).startswith(POLICY_NS):
            part = "fibo_local_policy"
        if part == "fibo" and str(triple[1]).startswith(POLICY_NS):
            part = "fibo_local_policy"
        return part, status


def _label_of(view: _GraphView, index: cindex.LoadedIndex, uri: str) -> str:
    card = index.cards.get(uri)
    if card:
        return card.label
    lbl = view.value(uri, RDFS.label)
    return lbl or cindex._local(uri)


def _gloss(pred) -> str:
    return vocab.PREDICATE_GLOSS.get(cindex._local(pred), cindex._local(pred))


def _render_statement(view: _GraphView, index: cindex.LoadedIndex, s, p, o) -> str:
    subj = _label_of(view, index, str(s))
    gloss = _gloss(p)
    if isinstance(o, Literal):
        return f"{subj} {gloss} {o}."
    return f"{subj} {gloss} {_label_of(view, index, str(o))}."


# ---------------------------------------------------------------------
# Expansion and ranking
# ---------------------------------------------------------------------

def _facts_for_node(view: _GraphView, index: cindex.LoadedIndex, uri: str, hop: int,
                    allow: dict | set) -> list[ContextFact]:
    out: list[ContextFact] = []
    allowed_preds = allow if isinstance(allow, dict) else {p: 0.8 for p in allow}
    for triple in view.out(uri):
        s, p, o = triple
        if p in HOP_DENY:
            continue
        prior = allowed_preds.get(p)
        if prior is None and p not in _VALUE_PROPS:
            continue
        if isinstance(o, URIRef) and isinstance(o, URIRef) and p == RDF.type and o.__class__.__name__ == "BNode":
            continue
        part, status = view.source_of(triple)
        evidence_uri = None
        if p in (QF.hasSource, QF.sourceEvidence):
            evidence_uri = str(o)
        value_url = str(o) if p == QF.sourceURL else None
        statement = (f"{_label_of(view, index, uri)} is available online."
                     if value_url else _render_statement(view, index, s, p, o))
        out.append(ContextFact(
            subject_uri=uri, predicate=str(p),
            object_uri=str(o) if isinstance(o, URIRef) else None,
            statement=statement,
            status=status, graph_source=part, evidence_uri=evidence_uri,
            relevance=0.0, hop=hop, value_url=value_url,
        ))
    return out


def _source_quality(view: _GraphView, fact: ContextFact) -> float:
    if not fact.evidence_uri:
        return 0.2
    st = view.value(fact.evidence_uri, QF.sourceType)
    return SOURCE_QUALITY.get(cindex._local(st) if st else "", 0.4)


def rank_facts(facts: Sequence[ContextFact], query: str, index: cindex.LoadedIndex,
               view: _GraphView, seed_scores: dict[str, float]) -> list[ContextFact]:
    """0.40 semantic + 0.20 exact-name + 0.15 approval + 0.10 source quality
    + 0.10 graph distance + 0.05 predicate prior.

    No PageRank, and no centrality at all: at ~200 nodes with a star topology it
    ranks shared satellites (StrikePrice) highest, which inverts usefulness.
    Approval status and source quality are the meaningful authority signals."""
    q_tokens = set(cindex.tokenise(query))
    ranked = []
    for f in facts:
        card = index.cards.get(f.subject_uri)
        semantic = seed_scores.get(f.subject_uri, 0.5)
        name_tokens = set(cindex.tokenise(card.local_name)) | set(
            cindex.tokenise(" ".join(card.aliases))) if card else set()
        exact = 1.0 if (name_tokens & q_tokens) else 0.4
        approval = {"approved": 1.0, "fibo": 0.85, "fibo_local_policy": 0.8,
                    "draft": 0.25}.get(f.graph_source, 0.5)
        distance = {0: 1.0, 1: 0.7, 2: 0.4}.get(f.hop, 0.4)
        prior = HOP1_ALLOW.get(URIRef(f.predicate), 0.5)
        f.relevance = round(
            0.40 * semantic + 0.20 * exact + 0.15 * approval
            + 0.10 * _source_quality(view, f) + 0.10 * distance + 0.05 * prior, 4)
        ranked.append(f)
    ranked.sort(key=lambda x: x.relevance, reverse=True)
    return ranked


# ---------------------------------------------------------------------
# FIBO's curated reasoning, preserved
# ---------------------------------------------------------------------

def _fibo_reasoned_facts(query: str) -> list[ContextFact]:
    """Folds fibo_ontology.answer()'s bespoke output into ContextFacts.

    This is the one piece of knowledge in the repository that generic traversal
    cannot reproduce: _ENTAILMENT_REASONS names the exact OWL-RL rule (cls-hv1)
    and axiom behind an entailment. Losing it was the main risk in replacing
    query_fibo_ontology, so it is carried through as ContextFact.reason."""
    result = fibo_ontology.answer(query)
    if result.get("kind") == "none":
        return []
    facts: list[ContextFact] = []
    if result["kind"] == "swap":
        subj = result.get("swap_label", "")
        facts.append(ContextFact(
            subject_uri="", predicate="rdf:type", object_uri=None,
            statement=f"{subj} is most specifically a {result['most_specific_type']}.",
            status="entailed" if result.get("fixed_float_status") == "entailed" else "asserted",
            graph_source="fibo", evidence_uri=None, relevance=0.95, hop=0,
            reason=result.get("fixed_float_reason")))
        for leg in result.get("legs", []):
            facts.append(ContextFact(
                subject_uri="", predicate=FIBO_SWP + "hasLeg", object_uri=None,
                statement=f"{subj} has leg {leg['label']} ({leg['type']}).",
                status="asserted", graph_source="fibo", evidence_uri=None,
                relevance=0.8, hop=1))
    else:
        opt = result.get("option_label") or "This option"
        facts.append(ContextFact(
            subject_uri="", predicate=FIBO_OPT + "hasExerciseStyle", object_uri=None,
            statement=f"{opt} has exercise style {result['convention_label']}.",
            status="entailed" if result.get("exercise_style_status") == "entailed" else "asserted",
            graph_source="fibo", evidence_uri=None, relevance=0.95, hop=0,
            reason=result.get("exercise_style_reason")))
        if result.get("convention_definition"):
            facts.append(ContextFact(
                subject_uri="", predicate="skos:definition", object_uri=None,
                statement=f"{result['convention_label']}: {result['convention_definition']}",
                status="asserted", graph_source="fibo", evidence_uri=None,
                relevance=0.75, hop=0))
        if result.get("pricing_model_label"):
            facts.append(ContextFact(
                subject_uri="", predicate=POLICY_NS + "standardPricingModelFor",
                object_uri=None,
                statement=(f"Local teaching policy: {result['convention_label']} maps to "
                           f"{result['pricing_model_label']}."),
                status="asserted", graph_source="fibo_local_policy", evidence_uri=None,
                relevance=0.7, hop=1, reason=result.get("pricing_model_rationale")))
    return facts


# ---------------------------------------------------------------------
# Rendering - the ONLY producer of packet text
# ---------------------------------------------------------------------

_SECTION = {"fibo": "FIBO FACT", "fibo_local_policy": "LOCAL TEACHING POLICY",
            "approved": "QUANT-MODEL METADATA (approved)", "draft": "UNAPPROVED DRAFT"}


def format_packet(query: str, qclass: str, facts: Sequence[ContextFact],
                  budget: context_budget.ContextBudget,
                  draft_pointer: Optional[str], research_suggested: bool) -> str:
    """Renders facts as prose. Never serializes RDF; every line is built from
    labels and PREDICATE_GLOSS, so no Turtle can reach a prompt."""
    header = f"CONTEXT PACKET  (query class: {qclass}; approved graph only)\n"
    parts: list[str] = [header]
    budget.try_add(header)

    grouped: dict[str, list[ContextFact]] = {}
    for f in facts:
        grouped.setdefault(f.graph_source, []).append(f)

    more = False
    for source in ("fibo", "approved", "fibo_local_policy", "draft"):
        block = grouped.get(source)
        if not block:
            continue
        title = f"\n{_SECTION.get(source, source.upper())}:\n"
        if not budget.try_add(title):
            more = True
            break
        parts.append(title)
        for f in block:
            line = (f"  - {f.statement}  [{f.status}; {f.graph_source}; "
                    f"relevance {f.relevance:.2f}]\n")
            if f.subject_uri:
                line += f"      uri={f.subject_uri}\n"
            if f.evidence_uri:
                line += f"      evidence={f.evidence_uri}\n"
            if f.reason:
                line += f"      Reason: {f.reason}\n"
            if not budget.try_add(line):
                more = True
                break
            parts.append(line)
        if more:
            break

    if draft_pointer:
        note = f"\n{draft_pointer}\n"
        if budget.try_add(note) or budget.force_note(note):
            parts.append(note)
    if research_suggested:
        note = ("\nNO CANONICAL CONTEXT FOUND for this model. It is not in the approved "
                "graph. Call research_quant_model to run the governed research workflow; "
                "do not answer from prior knowledge.\n")
        if budget.try_add(note) or budget.force_note(note):
            parts.append(note)
    if not facts and not research_suggested and not draft_pointer:
        note = ("\nNo canonical context matched this query. This may simply be an "
                "unrelated term rather than a missing model.\n")
        if budget.try_add(note) or budget.force_note(note):
            parts.append(note)

    budget.finish(more)
    if more:
        note = f"\n[TRUNCATED: {budget.truncation_reason}. Call expand_node(uri) for more.]\n"
        if budget.force_note(note):
            parts.append(note)
    return "".join(parts)


# ---------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------

def _draft_pointer(query: str, index: cindex.LoadedIndex) -> tuple[Optional[str], int]:
    """Looks in the draft partition ONLY to say that something exists there.
    Never returns draft content."""
    # Search draft MODELS only. Searching all draft cards meant a satellite
    # (an assumption, an input) could win the single slot and suppress the
    # pointer entirely, which is the opposite of the intended behaviour.
    draft_cards = {u: c for u, c in index.cards.items()
                   if c.partition == "draft" and c.kind == "model"}
    if not draft_cards:
        return None, 0
    sub = cindex.LexicalIndex(draft_cards)
    hits = sub.search(query, limit=1, partitions={"draft"})
    if not hits:
        return None, 0
    card = draft_cards[hits[0][0]]
    # The URI goes on its own `uri=` line rather than inline: every URI in a
    # packet lives in a designated field, which is what makes the "no
    # serialized RDF in prompts" check a simple structural assertion.
    return (f"UNAPPROVED DRAFT EXISTS (NOT canonical, NOT included above):\n"
            f"  A {card.review_status or 'Draft'} record exists for \"{card.label}\".\n"
            f"      uri={card.uri}\n"
            f"  Call research_quant_model to review it. It is not approved."), 1


def retrieve_context(query: str, max_tokens: int = 4000, *,
                     visibility: str = "approved_only",
                     profile_name: Optional[str] = None) -> ContextPacket:
    t0 = time.perf_counter()
    index = cindex.load_index()
    qclass = classify_query(query, index)
    profile = (context_budget.PROFILES[profile_name] if profile_name
               else context_budget.profile_for(qclass))
    budget = context_budget.ContextBudget.build(profile, max_tokens)

    candidates, n_before, embed_ms = retrieve_candidates(query, qclass, profile, index, visibility)
    seed_scores = dict(candidates)

    view = _GraphView(index.partitions, visibility)
    facts: list[ContextFact] = []

    if qclass == "product":
        facts.extend(_fibo_reasoned_facts(query))

    seeds = [u for u, _ in candidates[:profile.max_seeds]]
    traversed = set()
    for uri in seeds:
        traversed.add(uri)
        facts.extend(_facts_for_node(view, index, uri, hop=0, allow=HOP1_ALLOW))

    hops_used = 1 if seeds else 0

    # Second hop, only under the stated trigger.
    scored = rank_facts(facts, query, index, view, seed_scores)
    need_second = False
    if profile.allow_second_hop and budget.remaining_fraction >= 0.25:
        if seeds and not [f for f in scored if f.relevance >= TAU_FACT]:
            need_second = True
        elif qclass == "evidence" and not any(f.evidence_uri for f in scored):
            need_second = True
        elif qclass == "relationship" and not any(
                f.object_uri and index.cards.get(f.object_uri, None)
                and index.cards[f.object_uri].kind == "model" for f in scored):
            need_second = True

    if need_second:
        hops_used = 2
        next_nodes = [f.object_uri for f in scored[:10]
                      if f.object_uri and f.object_uri not in traversed][:3]
        for uri in next_nodes:
            traversed.add(uri)
            facts.extend(_facts_for_node(view, index, uri, hop=2, allow=HOP2_ALLOW))
        scored = rank_facts(facts, query, index, view, seed_scores)

    kept = [f for f in scored if f.relevance >= TAU_FACT]

    pointer, n_drafts = _draft_pointer(query, index) if visibility == "approved_only" else (None, 0)

    research = False
    if not candidates:
        research = (intent_confidence(query, index) >= TAU_INTENT) and n_drafts == 0
        if n_drafts:
            research = True   # a draft exists; the governed path is the way to it

    text = format_packet(query, qclass, kept, budget, pointer, research)

    m = context_metrics.ContextMetrics(
        tool="retrieve_context", query=query, query_class=qclass, profile=profile.name,
        index_version=index.manifest.get("index_version", ""), visibility=visibility,
        candidate_count=n_before, candidates_after_gate=len(candidates),
        seeds_expanded=len(seeds), traversed_nodes=len(traversed), hops_used=hops_used,
        facts_considered=len(scored), facts_selected=len(kept), drafts_referenced=n_drafts,
        retrieval_tokens=context_budget.estimate_tokens(text), retrieval_chars=len(text),
        max_tokens=budget.max_tokens, utilization=budget.utilization,
        truncation_reason=budget.truncation_reason,
        elapsed_ms=(time.perf_counter() - t0) * 1000, embed_ms=embed_ms)

    return ContextPacket(query=query, query_class=qclass, profile=profile.name,
                         candidates=[u for u, _ in candidates], facts=kept, text=text,
                         metrics=m, draft_pointer=pointer, research_suggested=research)


def expand_node(uri: str, predicates: Optional[Sequence[str]] = None,
                max_tokens: int = 2000, *, mode: str = "expand") -> ContextPacket:
    """Drills into one node by URI. Schema terms (property and class
    definitions) are NOT search candidates but ARE reachable here, which is how
    "what does qf:hasAssumption mean" stays answerable without letting property
    definitions pollute ordinary retrieval."""
    t0 = time.perf_counter()
    index = cindex.load_index()
    profile = context_budget.PROFILES["expand"]
    budget = context_budget.ContextBudget.build(profile, max_tokens)
    view = _GraphView(index.partitions, "approved_only")

    if mode == "explain":
        return explain_inference(uri, max_tokens=max_tokens)

    allow = dict(HOP1_ALLOW)
    if predicates:
        wanted = {p.strip() for p in predicates if p.strip()}
        allow = {p: w for p, w in HOP1_ALLOW.items()
                 if cindex._local(p) in wanted or str(p) in wanted}
        if not allow:
            text = (f"None of the requested predicates {sorted(wanted)} are traversable. "
                    f"Allowed: {sorted(cindex._local(p) for p in HOP1_ALLOW)}.")
            m = context_metrics.ContextMetrics(tool="expand_node", query=uri,
                                               max_tokens=budget.max_tokens)
            return ContextPacket(uri, "expand", profile.name, [], [], text, m)

    facts = _facts_for_node(view, index, uri, hop=0, allow=allow)
    facts = rank_facts(facts, _label_of(view, index, uri), index, view, {uri: 0.9})
    text = format_packet(f"expand {uri}", "expand", facts, budget, None, False)

    m = context_metrics.ContextMetrics(
        tool="expand_node", query=uri, query_class="expand", profile=profile.name,
        index_version=index.manifest.get("index_version", ""),
        candidate_count=1, candidates_after_gate=1, seeds_expanded=1,
        traversed_nodes=1, hops_used=1, facts_considered=len(facts),
        facts_selected=len(facts), retrieval_tokens=context_budget.estimate_tokens(text),
        retrieval_chars=len(text), max_tokens=budget.max_tokens,
        utilization=budget.utilization, truncation_reason=budget.truncation_reason,
        elapsed_ms=(time.perf_counter() - t0) * 1000)
    return ContextPacket(uri, "expand", profile.name, [uri], facts, text, m)


def get_evidence(evidence_uri: str, max_tokens: int = 2000) -> ContextPacket:
    """Returns the citation behind a claim. Evidence datatype properties (title,
    citation, claim text, URL, retrieval date) are card content reached at hop
    0 - they are not a traversal step."""
    t0 = time.perf_counter()
    index = cindex.load_index()
    profile = context_budget.PROFILES["evidence"]
    budget = context_budget.ContextBudget.build(profile, max_tokens)
    view = _GraphView(index.partitions, "approved_only")

    facts = _facts_for_node(view, index, evidence_uri, hop=0, allow=HOP1_ALLOW)
    facts = rank_facts(facts, _label_of(view, index, evidence_uri), index, view,
                       {evidence_uri: 0.95})
    text = format_packet(f"evidence {evidence_uri}", "evidence", facts, budget, None, False)

    m = context_metrics.ContextMetrics(
        tool="get_evidence", query=evidence_uri, query_class="evidence",
        profile=profile.name, index_version=index.manifest.get("index_version", ""),
        candidate_count=1, candidates_after_gate=1, seeds_expanded=1, traversed_nodes=1,
        hops_used=1, facts_considered=len(facts), facts_selected=len(facts),
        retrieval_tokens=context_budget.estimate_tokens(text), retrieval_chars=len(text),
        max_tokens=budget.max_tokens, utilization=budget.utilization,
        truncation_reason=budget.truncation_reason,
        elapsed_ms=(time.perf_counter() - t0) * 1000)
    return ContextPacket(evidence_uri, "evidence", profile.name, [evidence_uri],
                         facts, text, m)


def explain_inference(uri: str, max_tokens: int = 2000) -> ContextPacket:
    """Why was this node classified the way it was?

    Schema predicates are kept out of ordinary traversal (measured: they
    outrank real content), but a user must still be able to inspect the basis
    of an entailment. This is that path: it reports which types were entailed
    rather than asserted, and attaches the curated FIBO explanation naming the
    responsible OWL-RL rule where one exists."""
    t0 = time.perf_counter()
    index = cindex.load_index()
    profile = context_budget.PROFILES["expand"]
    budget = context_budget.ContextBudget.build(profile, max_tokens)
    view = _GraphView(index.partitions, "approved_only")
    card = index.cards.get(uri)

    facts: list[ContextFact] = []
    for triple in view.out(uri):
        s, p, o = triple
        if p != RDF.type:
            continue
        part, status = view.source_of(triple)
        reason = None
        if status == "entailed":
            reason = fibo_ontology.explain(p, o)
            if card and card.kind == "model":
                reason = (f"{cindex._local(o)} is defined by an owl:equivalentClass "
                          f"intersection in quant_model_ontology.ttl; OWL-RL derived this "
                          f"membership from facts asserted on the model rather than from a "
                          f"directly written type. " + (reason or ""))
        facts.append(ContextFact(
            subject_uri=uri, predicate=str(p), object_uri=str(o),
            statement=_render_statement(view, index, s, p, o),
            status=status, graph_source=part, evidence_uri=None,
            relevance=0.9 if status == "entailed" else 0.6, hop=0, reason=reason))

    facts.sort(key=lambda f: (f.status != "entailed", -f.relevance))
    text = format_packet(f"explain {uri}", "definition", facts, budget, None, False)
    m = context_metrics.ContextMetrics(
        tool="explain_inference", query=uri, query_class="definition",
        profile=profile.name, index_version=index.manifest.get("index_version", ""),
        facts_considered=len(facts), facts_selected=len(facts),
        retrieval_tokens=context_budget.estimate_tokens(text), retrieval_chars=len(text),
        max_tokens=budget.max_tokens, utilization=budget.utilization,
        elapsed_ms=(time.perf_counter() - t0) * 1000)
    return ContextPacket(uri, "definition", profile.name, [uri], facts, text, m)


# ---------------------------------------------------------------------
# Adapters for context_eval
# ---------------------------------------------------------------------

def eval_adapter(query: str, visibility: str = "approved_only") -> dict:
    packet = retrieve_context(query, visibility=visibility)
    return {
        "candidates": packet.candidates,
        "query_class": "none" if (packet.research_suggested or not packet.candidates)
                       else packet.query_class,
        "packet_tokens": packet.metrics.retrieval_tokens,
        # A leak is draft CONTENT in an approved_only packet. Under
        # developer_review drafts are legitimately visible, so it is not a leak
        # there - the guarantee is about the agent's default path.
        "draft_leak": (visibility == "approved_only"
                       and any(f.graph_source == "draft" for f in packet.facts)),
        "draft_pointer": bool(packet.draft_pointer),
    }


def legacy_eval_adapter(query: str, visibility: str = "approved_only") -> dict:
    """The OLD retrieval path (query_fibo_ontology + query_quant_model), wrapped
    in the same shape so shadow mode can compare them question by question."""
    candidates: list[str] = []
    fibo_result = fibo_ontology.answer(query)
    if fibo_result.get("kind") != "none":
        candidates.append("fibo:" + fibo_result["kind"])
    desc = qmg.query_model(query)
    if desc:
        candidates.append(desc["uri"])
    text = qmg.format_model_answer(desc) if desc else ""
    return {"candidates": candidates,
            "query_class": "none" if not candidates else "model",
            "packet_tokens": context_budget.estimate_tokens(text),
            "draft_leak": False}
