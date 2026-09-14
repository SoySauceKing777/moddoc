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

import hashlib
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

_POSITIVE_CAPABILITY_WORDS = {
    "can", "handle", "handles", "support", "supports", "allow", "allows",
    "value", "values",
}
_QUERY_NEGATION = re.compile(r"\b(?:cannot|can't|does\s+not|do\s+not|not|without)\b")
_CARD_NEGATION = re.compile(
    r"\b(?:cannot|can't|does\s+not|do\s+not|no\s+native|not\s+support|without)\b"
)


def _capability_polarity_multiplier(query: str, card_text: str) -> float:
    """Downweight a negative capability card for a positive capability ask."""
    query_tokens = set(cindex.match_tokens(query))
    asks_positive = (
        bool(query_tokens & _POSITIVE_CAPABILITY_WORDS)
        and not _QUERY_NEGATION.search(query.lower())
    )
    return 0.5 if asks_positive and _CARD_NEGATION.search(card_text.lower()) else 1.0

# --- traversal -------------------------------------------------------
HOP1_ALLOW: dict[URIRef, float] = {
    # A node's own definition outranks every relationship it has. Without it a
    # packet can describe what a model connects to and never once say what the
    # model IS, which is how "tell me about Black-Scholes" came back as 38
    # relationship triples and no prose.
    SKOS.definition: 1.00,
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
            OWL.sameAs, OWL.versionInfo, QF.validUnder, QF.incompatibleWith,
            # Read by validate_provenance() to check a claim's scope against
            # the scope its sources cover. It qualifies the EVIDENCE, not the
            # claim, so surfacing it beside a source line would read as though
            # the citation itself only held under that scope.
            QF.establishesScope}

# Datatype properties worth showing as card content when a node is reached.
_VALUE_PROPS = (QF.supportsEarlyExercise, QF.reviewStatus, QF.pythonPath,
                QF.unitNote, QF.claimText, QF.latex, QF.qualitativeOnly,
                QF.sourceRole, DCT.bibliographicCitation, DCT.title,
                QF.sourceURL, QF.retrievalDate)

SOURCE_QUALITY = {"PeerReviewedPaper": 1.0, "AcademicBook": 0.8,
                  "OfficialDocumentation": 0.7, "InstitutionalSource": 0.5}

_SOURCE_ROLE_KEYS = {
    "OriginalSource": "original",
    "FoundationalSource": "foundational",
    "ExtensionSource": "extension",
    "ValidationSource": "validation",
    "ImplementationSource": "implementation",
    "SecondarySource": "secondary",
    "UnclassifiedSource": "unclassified",
}

# Required child fields are bundled by ontology predicate, never by model name.
# If a model declares qf:hasEquation, its relationship, human-readable form (or
# explicit qualitative-only marker), description, and evidence handle travel as
# one retrieval unit. Under pressure the whole equation is omitted instead of
# emitting a name with no form.
_ATOMIC_CHILD_RULES: dict[URIRef, set[URIRef]] = {
    QF.hasEquation: {QF.latex, QF.qualitativeOnly, SKOS.definition},
}

# Descriptive detail for a model's child nodes. DELIBERATELY NOT an atomic
# bundle: an assumption's definition enriches it, but a named assumption with
# no definition is still a true and useful fact, so under budget pressure the
# definition must be the thing that goes - not the assumption. Atomic bundling
# would drop the pair together. These are emitted as ordinary lower-ranked
# facts (one hop out) and shed in rank order like anything else.
_CHILD_DETAIL_RULES: dict[URIRef, set[URIRef]] = {
    QF.hasAssumption: {SKOS.definition},
    QF.hasLimitation: {SKOS.definition},
    QF.hasInput: {SKOS.definition, QF.unitNote},
    QF.hasOutput: {SKOS.definition},
    QF.hasCalibrationParameter: {SKOS.definition},
    QF.implementedBy: {QF.pythonPath, SKOS.definition},
}

# Set-valued predicates whose members are a COMPLETE answer or none of one.
# A model's six assumptions are a closed list: presenting five of them reads
# as the whole set and is simply wrong. Every emitted member shares one
# completion group, and context_answer expands a selection to the whole group
# so a partial list cannot be rendered. This is a selection rule, not a
# budgeting one - the budget may still truncate the set, and then only what
# survived into the packet is answerable.
_COMPLETION_SET_PREDICATES: frozenset[URIRef] = frozenset({
    QF.hasAssumption, QF.hasLimitation, QF.hasInput, QF.hasOutput,
    QF.hasCalibrationParameter, QF.hasEquation,
})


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
    subject_label: str = ""
    predicate_label: str = ""
    object_label: Optional[str] = None
    literal_value: Optional[str] = None
    scope_uris: tuple[str, ...] = ()
    scope_labels: tuple[str, ...] = ()
    source_role: Optional[str] = None
    entity_kind: Optional[str] = None
    bundle_id: Optional[str] = None
    bundle_kind: Optional[str] = None
    atomic_bundle: bool = False
    # Groups this fact may not be presented apart from. Separate from
    # bundle_id on purpose: bundle_id binds facts for the BUDGET (they are
    # emitted or dropped together), completion_groups binds them for
    # SELECTION (whatever was emitted is answered together). A fact can sit in
    # several groups at once - its sibling set and its own detail group - so
    # context_answer expands a selection to a fixed point.
    completion_groups: tuple[str, ...] = ()
    # Enrichment for a fact that already stands on its own (an assumption's
    # definition, an input's unit note). Ranked into a band strictly below
    # every load-bearing fact so detail is always what the budget sheds first.
    detail: bool = False
    answer_tag: Optional[str] = None
    emission_order: Optional[int] = None
    fact_id: str = ""

    def __post_init__(self) -> None:
        if not self.predicate_label:
            self.predicate_label = cindex._local(self.predicate)
        if not self.fact_id:
            identity = "\x1f".join((
                self.subject_uri,
                self.predicate,
                self.object_uri or "",
                self.literal_value or "",
                self.statement,
                self.status,
                self.graph_source,
            ))
            self.fact_id = "f-" + hashlib.sha256(
                identity.encode("utf-8")
            ).hexdigest()[:12]


# Public name for callers that want the typed retrieval contract without
# depending on the older ContextFact class name.
FactRecord = ContextFact


@dataclass(frozen=True)
class FactConflict:
    left_fact_id: str
    right_fact_id: str
    left_statement: str
    right_statement: str
    left_scopes: tuple[str, ...]
    right_scopes: tuple[str, ...]
    resolution: str  # scoped | unresolved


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
    conflicts: list[FactConflict] = field(default_factory=list)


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
    # A convention/leg/instrument word describes the requested FIELD when the
    # query also names a concrete model. A live comprehensive BSM query was
    # misclassified as `product` solely because it included "exercise
    # convention", which then displaced the PDE card. Generic questions such
    # as "which pricing model goes with American exercise?" still have no
    # concrete model identity and correctly take the product path.
    if (toks & _PRODUCT_WORDS_STRONG) and not mentions_model(query, index):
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

    # Lexical and embedding similarity both ignore logical polarity. For the
    # observed query "Which model handles American early exercise?", two cards
    # saying a method *does not* handle it outranked the actual capable model.
    # Apply a bounded penalty only when the query asks for a positive
    # capability and does not itself contain a negation.
    for uri in list(fused):
        card = index.cards.get(uri)
        if card is not None:
            fused[uri] *= _capability_polarity_multiplier(query, card.text)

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
        # Definitions are full sentences and punctuate themselves; labels and
        # codes do not. Appending unconditionally produced ".." on every one of
        # the sixteen definitions a model packet now carries.
        text = str(o).rstrip()
        tail = "" if text.endswith((".", "!", "?")) else "."
        return f"{subj} {gloss} {text}{tail}"
    return f"{subj} {gloss} {_label_of(view, index, str(o))}."


def _scope_values(view: _GraphView, index: cindex.LoadedIndex,
                  uri: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    scope_uris = tuple(dict.fromkeys(
        str(o) for _s, p, o in view.out(uri)
        if p == QF.validUnder and isinstance(o, URIRef)
    ))
    return scope_uris, tuple(_label_of(view, index, item) for item in scope_uris)


def _source_role(view: _GraphView, evidence_uri: str) -> Optional[str]:
    role = view.value(evidence_uri, QF.sourceRole)
    if not role:
        return "unclassified"
    return _SOURCE_ROLE_KEYS.get(cindex._local(role), "unclassified")


def _bundle_token(uri: str) -> str:
    return "b-" + hashlib.sha256(uri.encode("utf-8")).hexdigest()[:10]


# ---------------------------------------------------------------------
# Expansion and ranking
# ---------------------------------------------------------------------

def _facts_for_node(view: _GraphView, index: cindex.LoadedIndex, uri: str, hop: int,
                    allow: dict | set, *, include_value_props: bool = True,
                    bundle_id: Optional[str] = None,
                    bundle_kind: Optional[str] = None,
                    atomic_bundle: bool = False) -> list[ContextFact]:
    out: list[ContextFact] = []
    allowed_preds = allow if isinstance(allow, dict) else {p: 0.8 for p in allow}
    subject_card = index.cards.get(uri)
    node_kind = subject_card.kind if subject_card else None
    if node_kind in {"equation", "evidence"}:
        bundle_id = bundle_id or uri
        bundle_kind = bundle_kind or node_kind
        atomic_bundle = True
    for triple in view.out(uri):
        s, p, o = triple
        if p in HOP_DENY:
            continue
        if node_kind in {"equation", "evidence"} and p == RDF.type:
            continue
        prior = allowed_preds.get(p)
        if prior is None and (not include_value_props or p not in _VALUE_PROPS):
            continue
        # Several equation records define themselves by their own label
        # ("closed-form European put price is defined as closed-form European
        # put price"). Restating the label spends budget to say nothing, and
        # once definitions became first-class this reached seed nodes too - not
        # just the atomic-child path that used to filter it.
        if p == SKOS.definition and isinstance(o, Literal):
            if str(o).strip().casefold() == _label_of(view, index, uri).strip().casefold():
                continue
        if isinstance(o, URIRef) and isinstance(o, URIRef) and p == RDF.type and o.__class__.__name__ == "BNode":
            continue
        part, status = view.source_of(triple)
        evidence_uri = None
        if p in (QF.hasSource, QF.sourceEvidence):
            evidence_uri = str(o)
        relation_bundle_id = bundle_id
        relation_bundle_kind = bundle_kind
        relation_atomic = atomic_bundle
        if p in (QF.hasSource, QF.sourceEvidence):
            # An evidence handle is useful for a later batched lookup, but it
            # is not required to make the equation/content bundle complete.
            relation_bundle_id = None
            relation_bundle_kind = None
            relation_atomic = False
        if p in _ATOMIC_CHILD_RULES and isinstance(o, URIRef):
            relation_bundle_id = str(o)
            relation_bundle_kind = index.cards[str(o)].kind if str(o) in index.cards else "child"
            relation_atomic = True
        completion_groups: tuple[str, ...] = ()
        if p in _COMPLETION_SET_PREDICATES:
            # The whole sibling set, keyed by owner and predicate so two
            # models' assumption lists never merge.
            completion_groups += (f"set{uri}{p}",)
        if p in _CHILD_DETAIL_RULES and isinstance(o, URIRef):
            # ...and this member's own detail, so selecting "assumes X" also
            # carries X's definition when the budget kept it.
            completion_groups += (f"detail{o}",)
        scope_subject = str(o) if isinstance(o, URIRef) else uri
        scope_uris, scope_labels = _scope_values(view, index, scope_subject)
        role_subject = (
            evidence_uri
            or (uri if node_kind == "evidence" else "")
        )
        source_role = _source_role(view, role_subject) if role_subject else None
        value_url = str(o) if p == QF.sourceURL else None
        statement = (f"{_label_of(view, index, uri)} is available online."
                     if value_url else _render_statement(view, index, s, p, o))
        out.append(ContextFact(
            subject_uri=uri, predicate=str(p),
            object_uri=str(o) if isinstance(o, URIRef) else None,
            statement=statement,
            status=status, graph_source=part, evidence_uri=evidence_uri,
            relevance=0.0, hop=hop, value_url=value_url,
            subject_label=_label_of(view, index, uri),
            object_label=(_label_of(view, index, str(o))
                          if isinstance(o, URIRef) else None),
            literal_value=str(o) if isinstance(o, Literal) else None,
            scope_uris=scope_uris, scope_labels=scope_labels,
            source_role=source_role, entity_kind=node_kind,
            bundle_id=relation_bundle_id, bundle_kind=relation_bundle_kind,
            atomic_bundle=relation_atomic,
            completion_groups=completion_groups,
        ))
    return out


def _atomic_child_facts(view: _GraphView, index: cindex.LoadedIndex,
                        parent_facts: Sequence[ContextFact]) -> list[ContextFact]:
    """Expand required child values for shape-like relationship bundles."""
    out: list[ContextFact] = []
    seen: set[str] = set()
    for parent in parent_facts:
        pred = URIRef(parent.predicate)
        if pred not in _ATOMIC_CHILD_RULES or not parent.object_uri:
            continue
        child_uri = parent.object_uri
        if child_uri in seen:
            continue
        seen.add(child_uri)
        out.extend(_facts_for_node(
            view, index, child_uri, hop=parent.hop + 1,
            allow=_ATOMIC_CHILD_RULES[pred], include_value_props=False,
            bundle_id=child_uri, bundle_kind=parent.bundle_kind or "child",
            atomic_bundle=True,
        ))
    return out


def _child_detail_facts(view: _GraphView, index: cindex.LoadedIndex,
                        parent_facts: Sequence[ContextFact]) -> list[ContextFact]:
    """Descriptive values for a model's children - definitions above all.

    Mirrors _atomic_child_facts but emits ORDINARY facts: no bundle, no atomic
    flag. Each one joins its parent's detail completion group, so a selected
    assumption carries its definition, while the budget stays free to drop the
    definition and keep the assumption.
    """
    out: list[ContextFact] = []
    seen: set[str] = set()
    for parent in parent_facts:
        pred = URIRef(parent.predicate)
        if pred not in _CHILD_DETAIL_RULES or not parent.object_uri:
            continue
        child_uri = parent.object_uri
        if child_uri in seen:
            continue
        seen.add(child_uri)
        for fact in _facts_for_node(
            view, index, child_uri, hop=parent.hop + 1,
            allow=_CHILD_DETAIL_RULES[pred], include_value_props=False,
        ):
            fact.completion_groups += (f"detail{child_uri}",)
            fact.detail = True
            out.append(fact)
    return out


def _dedupe_facts(facts: Iterable[ContextFact]) -> list[ContextFact]:
    return list({fact.fact_id: fact for fact in facts}.values())


def _detect_fact_conflicts(facts: Sequence[ContextFact], view: _GraphView) -> list[FactConflict]:
    """Find selected incompatible facts and distinguish scoped from unresolved pairs."""
    by_object = {fact.object_uri: fact for fact in facts if fact.object_uri}
    conflicts: list[FactConflict] = []
    emitted: set[tuple[str, str]] = set()
    for object_uri, left in by_object.items():
        if not object_uri:
            continue
        for _s, predicate, target in view.out(object_uri):
            if predicate != QF.incompatibleWith or not isinstance(target, URIRef):
                continue
            right = by_object.get(str(target))
            if right is None:
                continue
            pair = tuple(sorted((left.fact_id, right.fact_id)))
            if pair in emitted:
                continue
            emitted.add(pair)
            left_scopes = left.scope_labels
            right_scopes = right.scope_labels
            disjoint_scopes = bool(
                left.scope_uris and right.scope_uris
                and set(left.scope_uris).isdisjoint(right.scope_uris)
            )
            conflicts.append(FactConflict(
                left_fact_id=left.fact_id,
                right_fact_id=right.fact_id,
                left_statement=left.statement,
                right_statement=right.statement,
                left_scopes=left_scopes,
                right_scopes=right_scopes,
                resolution="scoped" if disjoint_scopes else "unresolved",
            ))
    return conflicts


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
        score = (0.40 * semantic + 0.20 * exact + 0.15 * approval
                 + 0.10 * _source_quality(view, f) + 0.10 * distance + 0.05 * prior)
        if f.detail:
            # Compressed into [0.30, 0.45): above TAU_FACT so detail is kept
            # when there is room, below every load-bearing fact so it can
            # never displace one. Scored naively, a child definition outranked
            # the model's own family, inputs and equations and pushed them out
            # of the packet entirely.
            score = 0.30 + 0.15 * score
        f.relevance = round(score, 4)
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
_DRILLDOWN_TARGET_PREDICATES = {str(QF.hasEquation), str(QF.implementedBy)}


def _required_answer_tag(fact: ContextFact, query_class: str) -> Optional[str]:
    """Return the one authority tag the answering agent must copy.

    ``asserted`` versus ``entailed`` is a truth-status distinction, while the
    five answer tags are provenance distinctions.  Encoding the precedence
    here removes an ambiguity from the old prose-only contract: an entailed
    FIBO or quant-model type is always labelled as an OWL-RL entailment, never
    as an asserted graph fact.
    """
    if fact.graph_source == "draft":
        return None
    if fact.status == "entailed":
        return "[OWL-RL entailment]"
    if fact.graph_source == "fibo_local_policy":
        return "[Local teaching policy]"
    if fact.graph_source == "fibo":
        return "[FIBO fact]"
    if query_class == "evidence" or fact.entity_kind == "evidence" or fact.predicate in {
            str(QF.hasSource), str(QF.sourceEvidence)}:
        return "[Source-backed claim]"
    return "[Quant-model metadata]"


def _fact_units(facts: Sequence[ContextFact]) -> list[list[ContextFact]]:
    """Return atomic bundles and singleton facts in first-ranked order."""
    bundled: dict[str, list[ContextFact]] = {}
    for fact in facts:
        if fact.atomic_bundle and fact.bundle_id:
            bundled.setdefault(fact.bundle_id, []).append(fact)

    units: list[list[ContextFact]] = []
    emitted: set[str] = set()
    for fact in facts:
        if fact.atomic_bundle and fact.bundle_id:
            if fact.bundle_id in emitted:
                continue
            emitted.add(fact.bundle_id)
            units.append(bundled[fact.bundle_id])
        else:
            units.append([fact])
    bundle_priority = {
        "hasEquation": 0,
        "latex": 1,
        "qualitativeOnly": 2,
        "definition": 3,
        "sourceEvidence": 4,
        "bibliographicCitation": 0,
        "claimText": 1,
        "sourceRole": 2,
        "title": 3,
        "sourceURL": 4,
        "retrievalDate": 5,
    }
    for unit in units:
        if len(unit) > 1:
            unit.sort(key=lambda item: bundle_priority.get(item.predicate_label, 50))
    return units


def _format_fact_line(fact: ContextFact, qclass: str,
                      emitted_subject_uris: set[str],
                      emitted_evidence_uris: set[str],
                      expandable_subject_uris: set[str], *,
                      show_bundle: bool = True) -> str:
    """Render the compact wire representation consumed by the agent.

    Authority, provenance, predicate, scope and source-role data stay on the
    typed ``ContextFact`` held by the Python ledger. Repeating them in prompt
    text made a complete 63-fact packet roughly 55% metadata. Claude only
    needs the stable id, canonical statement and the occasional tool handle;
    the deterministic renderer reads the richer record after selection.
    """
    metadata = [f"id={fact.fact_id}"]
    if show_bundle and fact.atomic_bundle and fact.bundle_id:
        metadata.append(f"bundle={_bundle_token(fact.bundle_id)}")
    line = f"  - {fact.statement}  [{'; '.join(metadata)}]\n"
    if (fact.subject_uri in expandable_subject_uris
            and fact.subject_uri not in emitted_subject_uris):
        line += f"      uri={fact.subject_uri}\n"
        emitted_subject_uris.add(fact.subject_uri)
    if fact.evidence_uri and fact.evidence_uri not in emitted_evidence_uris:
        line += f"      evidence={fact.evidence_uri}\n"
        emitted_evidence_uris.add(fact.evidence_uri)
    if fact.object_uri and fact.predicate in _DRILLDOWN_TARGET_PREDICATES:
        line += f"      target_uri={fact.object_uri}\n"
    if fact.reason:
        line += f"      Reason: {fact.reason}\n"
    return line


def format_packet(query: str, qclass: str, facts: Sequence[ContextFact],
                  budget: context_budget.ContextBudget,
                  draft_pointer: Optional[str], research_suggested: bool,
                  conflicts: Optional[Sequence[FactConflict]] = None) -> str:
    """Renders facts as prose. Never serializes RDF; every line is built from
    labels and PREDICATE_GLOSS, so no Turtle can reach a prompt."""
    header = f"CONTEXT PACKET  (query class: {qclass}; approved graph only)\n"
    parts: list[str] = [header]
    budget.try_add(header)

    grouped: dict[str, list[ContextFact]] = {}
    for f in facts:
        grouped.setdefault(f.graph_source, []).append(f)

    more = False
    # A URI is an expansion handle, not useful prose. Printing the same model
    # URI below all 30-40 of its facts consumed hundreds of tokens in live
    # runs, so emit each subject handle once while leaving evidence handles on
    # the individual facts they support.
    emitted_subject_uris: set[str] = set()
    emitted_evidence_uris: set[str] = set()
    subject_counts: dict[str, int] = {}
    for fact in facts:
        if fact.subject_uri:
            subject_counts[fact.subject_uri] = subject_counts.get(fact.subject_uri, 0) + 1
    # Expose expansion handles for substantial nodes, not every one-line
    # assumption/input child. Exact equation/implementation targets and
    # evidence handles are emitted separately below.
    expandable_subject_uris = {
        uri for uri, count in subject_counts.items() if count >= 3
    }
    emission_order = 0
    for source in ("fibo", "approved", "fibo_local_policy", "draft"):
        block = grouped.get(source)
        if not block:
            continue
        title = f"\n{_SECTION.get(source, source.upper())}:\n"
        if not budget.try_add(title):
            more = True
            break
        parts.append(title)
        for unit in _fact_units(block):
            line = "".join(
                _format_fact_line(
                    fact, qclass, emitted_subject_uris, emitted_evidence_uris,
                    expandable_subject_uris, show_bundle=(index == 0),
                )
                for index, fact in enumerate(unit)
            )
            if not budget.try_add(line):
                more = True
                break
            for fact in unit:
                fact.answer_tag = _required_answer_tag(fact, qclass)
                fact.emission_order = emission_order
                emission_order += 1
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

    if conflicts:
        conflict_lines = ["\nCONSISTENCY CHECK (machine-derived from qf:incompatibleWith):\n"]
        for conflict in conflicts:
            if conflict.resolution == "scoped":
                conflict_lines.append(
                    "  - resolution=scoped; "
                    f"left={conflict.left_fact_id} under "
                    f"{', '.join(conflict.left_scopes)}; "
                    f"right={conflict.right_fact_id} under "
                    f"{', '.join(conflict.right_scopes)}. Present both only with these "
                    "scope qualifications.\n"
                )
            else:
                conflict_lines.append(
                    "  - resolution=unresolved; "
                    f"left={conflict.left_fact_id}; right={conflict.right_fact_id}. "
                    "Do not resolve or merge these claims; report the unresolved tension.\n"
                )
        note = "".join(conflict_lines)
        if budget.force_note(note):
            parts.append(note)

    if facts and not more:
        if qclass == "evidence":
            note = ("\nPACKET STATUS: COMPLETE. Use only the citation and claim lines "
                    "returned here; do not add facts remembered about a paper.\n")
        else:
            note = ("\nPACKET STATUS: COMPLETE FOR SELECTED NODES. Do not expand a detail "
                    "already present. Select facts by id in the structured answer. Selecting one "
                    "member of a bundle selects the complete bundle. An equation name "
                    "without its form is not a complete answer to a request for the equation "
                    "itself; expand its exact target_uri. If "
                    "bibliographic details were requested, call get_evidence once with every "
                    "needed evidence URI.\n")
        if budget.force_note(note):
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

_POINTER_GENERIC_NAME_TOKENS = {
    "model", "method", "pricing", "option", "stochastic", "volatility",
    "interest", "rate", "market", "framework",
}

_MISSING_MODEL_GENERIC_PREFIX = _POINTER_GENERIC_NAME_TOKENS | {
    "a", "an", "about", "and", "are", "assume", "assumes", "calibration",
    "currency", "define", "does", "equation", "explain", "financial", "for",
    "graph", "governing", "how", "is", "me", "numerical", "of", "options",
    "price", "quantitative", "tell", "the", "this", "to", "what", "which",
    "with",
}


def _looks_like_named_model_request(query: str) -> bool:
    """Recognise an unindexed model identity without treating every model
    question as a missing model.

    The words ``model`` and ``method`` express domain intent, not identity:
    "what does the model assume?" and "which method walks backwards through a
    grid?" are retrieval paraphrases, not requests to research new models. A
    distinctive token immediately before ``model``/``framework`` is the safe
    generic signal for names such as Vasicek, Garman-Kohlhagen, or local
    volatility. A bare all-caps token remains only a *shape* signal; the
    separate intent threshold prevents tickers such as AAPL from firing.
    """
    stripped = query.strip()
    if re.fullmatch(r"[A-Z][A-Z0-9-]{1,11}", stripped):
        return True
    for marker in re.finditer(r"\b(?:model|framework)\b", query, re.IGNORECASE):
        prefix = re.findall(r"[A-Za-z0-9]+", query[:marker.start()].lower())[-7:]
        if set(prefix) - _MISSING_MODEL_GENERIC_PREFIX:
            return True
    return False


def _query_names_model(query: str, card: cindex.NodeCard) -> bool:
    """Require model identity, not merely topical overlap.

    ``model`` and ``stochastic volatility`` occur on many cards, so sharing one
    of those words cannot establish that the query names a model.  Conversely,
    common shortened identities such as ``Black-Scholes`` must still match the
    longer ``BlackScholesMerton`` local name.
    """
    query_tokens = set(cindex.match_tokens(query))
    local_tokens = (
        set(cindex.match_tokens(card.local_name)) - _POINTER_GENERIC_NAME_TOKENS
    )
    if local_tokens and local_tokens <= query_tokens:
        return True
    if len(local_tokens) >= 3 and len(local_tokens & query_tokens) >= 2:
        return True

    # Parenthetical names/acronyms are identity-bearing parts of canonical
    # labels: ``(HJM)``, ``(BGM)``, and ``(Cox-Ross-Rubinstein)``.
    for parenthetical in re.findall(r"\(([^)]+)\)", card.label):
        tokens = set(cindex.match_tokens(parenthetical))
        if tokens and tokens <= query_tokens:
            return True

    # Curated all-caps aliases such as CRR and MC are safe exact identities.
    # Multi-token aliases are accepted only when they share an identity token
    # with the local name; this admits ``Black Scholes`` and ``binomial
    # lattice`` without treating a descriptive alias such as ``vanilla closed
    # form`` as a model name.
    for alias in card.aliases:
        tokens = set(cindex.match_tokens(alias)) - _POINTER_GENERIC_NAME_TOKENS
        is_acronym = bool(re.fullmatch(r"[A-Z0-9-]{2,12}", alias))
        is_identity_phrase = len(tokens) >= 2 and bool(tokens & local_tokens)
        if tokens and tokens <= query_tokens and (is_acronym or is_identity_phrase):
            return True
    return False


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
    hits = sub.search(query, limit=5, partitions={"draft"})
    if not hits:
        return None, 0
    card = next(
        (draft_cards[uri] for uri, _score in hits
         if _query_names_model(query, draft_cards[uri])),
        None,
    )
    if card is None:
        return None, 0
    # The URI goes on its own `uri=` line rather than inline: every URI in a
    # packet lives in a designated field, which is what makes the "no
    # serialized RDF in prompts" check a simple structural assertion.
    return (f"UNAPPROVED DRAFT EXISTS (NOT canonical, NOT included above):\n"
            f"  A {card.review_status or 'Draft'} record exists for \"{card.label}\".\n"
            f"      uri={card.uri}\n"
            f"  Call research_quant_model to review it. It is not approved."), 1


def retrieve_context(query: str, max_tokens: Optional[int] = None, *,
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
        node_facts = _facts_for_node(view, index, uri, hop=0, allow=HOP1_ALLOW)
        facts.extend(node_facts)
        card = index.cards.get(uri)
        if card is not None and card.kind == "model":
            child_facts = _atomic_child_facts(view, index, node_facts)
            facts.extend(child_facts)
            facts.extend(_child_detail_facts(view, index, node_facts))
            traversed.update(
                fact.object_uri for fact in node_facts
                if fact.predicate in {str(p) for p in _ATOMIC_CHILD_RULES}
                and fact.object_uri
            )

    facts = _dedupe_facts(facts)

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
        facts = _dedupe_facts(facts)
        scored = rank_facts(facts, query, index, view, seed_scores)

    kept = [f for f in scored if f.relevance >= TAU_FACT]

    pointer, n_drafts = _draft_pointer(query, index) if visibility == "approved_only" else (None, 0)

    # Is any candidate actually the MODEL the query named, rather than merely
    # adjacent content?
    #
    # Gating research on "no candidates at all" was too strict, and a live
    # Hull-White test showed why: the approved graph has no Hull-White record,
    # but "short RATE model" lexically matched FIBO's interest-rate classes, so
    # ten facts came back, `candidates` was non-empty, and research was never
    # suggested for a model that is plainly absent. Adjacent content is not an
    # answer to "what is X".
    q_tokens = set(cindex.match_tokens(query))
    named_model_found = any(
        (card := index.cards.get(uri)) is not None
        and card.kind == "model"
        and (set(cindex.match_tokens(card.local_name)) |
             set(cindex.match_tokens(" ".join(card.aliases)))) & q_tokens
        for uri, _score in candidates
    )

    research = False
    if not named_model_found:
        # Intent alone is not identity. Otherwise a paraphrase such as "what
        # does the model assume about constant volatility?" launches research
        # despite having retrieved the right approved assumption card.
        research = bool(n_drafts) or (
            intent_confidence(query, index) >= TAU_INTENT
            and _looks_like_named_model_request(query)
        )

    # A governed-research decision means no approved model identity matched.
    # Topical neighbours may still have cleared lexical/semantic gates
    # (observed: Garman-Kohlhagen packed Black-Scholes because both discuss
    # currency options). Those facts are true but are not context for the
    # requested model, and exposing them invites a blended answer. Make every
    # research hand-off a clean abstention, regardless of which intent class
    # the unknown model's domain words initially selected.
    named_approved_model_found = any(
        (card := index.cards.get(uri)) is not None
        and card.kind == "model"
        and card.partition in {"approved", "fibo"}
        and _query_names_model(query, card)
        for uri, _score in candidates
    )
    if research or (pointer and not named_approved_model_found):
        kept = []
        candidates = []

    conflicts = _detect_fact_conflicts(kept, view)
    text = format_packet(query, qclass, kept, budget, pointer, research, conflicts)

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
                         metrics=m, draft_pointer=pointer, research_suggested=research,
                         conflicts=conflicts)


_PREDICATE_ALIASES = {
    "isimplementedby": "implementedBy",
    "implementation": "implementedBy",
    "isdefinedbyequation": "hasEquation",
    "isdefinedby": "hasEquation",
    "equation": "hasEquation",
    "hasexerciseconvention": "requiresExerciseConvention",
    "exerciseconvention": "requiresExerciseConvention",
    "calibrationparameter": "hasCalibrationParameter",
    "rdf:type": "type",
    "rdfs:subclassof": "subClassOf",
}
_IMPLEMENTATION_STATUS_ALIASES = {"hasstatus", "implementationstatus", "status"}
_EXPAND_ALLOW = {
    **HOP1_ALLOW,
    **{predicate: 0.80 for predicate in _VALUE_PROPS},
}


def _canonical_predicate_name(name: str) -> str:
    """Resolve common agent phrasings to an allow-listed local predicate."""
    stripped = name.strip()
    locals_by_case = {cindex._local(p).casefold(): cindex._local(p)
                      for p in _EXPAND_ALLOW}
    lowered = stripped.casefold()
    alias = _PREDICATE_ALIASES.get(lowered, stripped)
    return locals_by_case.get(alias.casefold(), alias)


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

    allow = dict(_EXPAND_ALLOW)
    if predicates:
        requested = {p.strip() for p in predicates if p.strip()}
        wanted = {_canonical_predicate_name(p) for p in requested}
        if any(name.casefold() in _IMPLEMENTATION_STATUS_ALIASES
               for name in requested):
            # There is no qf:implementationStatus predicate. The status is
            # represented by the implementation's rdf:type plus either its
            # qf:pythonPath or the ImplementationUnavailable marker. Return
            # those descriptor fields instead of wasting a zero-result call.
            wanted.update({"type", "pythonPath"})
        allow = {p: w for p, w in _EXPAND_ALLOW.items()
                 if cindex._local(p) in wanted or str(p) in wanted}
        if not allow:
            text = (f"None of the requested predicates {sorted(requested)} are traversable. "
                    f"Allowed: {sorted(cindex._local(p) for p in _EXPAND_ALLOW)}.")
            m = context_metrics.ContextMetrics(tool="expand_node", query=uri,
                                               max_tokens=budget.max_tokens)
            return ContextPacket(uri, "expand", profile.name, [], [], text, m)

    facts = _facts_for_node(
        view, index, uri, hop=0, allow=allow,
        include_value_props=not bool(predicates),
    )
    facts = _dedupe_facts([*facts, *_atomic_child_facts(view, index, facts)])
    facts = rank_facts(facts, _label_of(view, index, uri), index, view, {uri: 0.9})
    conflicts = _detect_fact_conflicts(facts, view)
    text = format_packet(
        f"expand {uri}", "expand", facts, budget, None, False, conflicts,
    )

    m = context_metrics.ContextMetrics(
        tool="expand_node", query=uri, query_class="expand", profile=profile.name,
        index_version=index.manifest.get("index_version", ""),
        candidate_count=1, candidates_after_gate=1, seeds_expanded=1,
        traversed_nodes=1, hops_used=1, facts_considered=len(facts),
        facts_selected=len(facts), retrieval_tokens=context_budget.estimate_tokens(text),
        retrieval_chars=len(text), max_tokens=budget.max_tokens,
        utilization=budget.utilization, truncation_reason=budget.truncation_reason,
        elapsed_ms=(time.perf_counter() - t0) * 1000)
    return ContextPacket(
        uri, "expand", profile.name, [uri], facts, text, m,
        conflicts=conflicts,
    )


_EVIDENCE_FACT_PRIORITY = {
    str(DCT.bibliographicCitation): 0,
    str(QF.claimText): 1,
    str(QF.sourceRole): 2,
    str(DCT.title): 3,
    str(QF.sourceURL): 4,
    str(QF.retrievalDate): 5,
    str(RDF.type): 6,
}


def _prioritize_evidence_groups(groups: Sequence[Sequence[ContextFact]]) -> list[ContextFact]:
    """Interleave evidence by useful field so every source gets a citation and
    supported claim before lower-value retrieval metadata consumes the budget."""
    ordered: list[ContextFact] = []
    priorities = sorted(set(_EVIDENCE_FACT_PRIORITY.values()))
    for priority in priorities:
        for group in groups:
            ordered.extend(
                fact for fact in group
                if _EVIDENCE_FACT_PRIORITY.get(fact.predicate, 99) == priority
            )
    for group in groups:
        ordered.extend(
            fact for fact in group
            if fact.predicate not in _EVIDENCE_FACT_PRIORITY
        )
    return ordered


def get_evidence(evidence_uris: str | Sequence[str],
                 max_tokens: int = 3000) -> ContextPacket:
    """Return one budgeted packet for one or more exact evidence URIs.

    Batching is deliberate: a comprehensive model answer commonly cites three
    papers, and the old one-URI interface forced one model turn per citation.
    Evidence datatype properties (title, citation, claim text, URL, retrieval
    date) are card content reached at hop 0, not a traversal step.
    """
    t0 = time.perf_counter()
    index = cindex.load_index()
    profile = context_budget.PROFILES["evidence"]
    budget = context_budget.ContextBudget.build(profile, max_tokens)
    view = _GraphView(index.partitions, "approved_only")

    supplied = [evidence_uris] if isinstance(evidence_uris, str) else list(evidence_uris)
    unique_uris = list(dict.fromkeys(uri.strip() for uri in supplied if uri.strip()))
    unique_uris = unique_uris[:profile.max_candidates]

    groups: list[list[ContextFact]] = []
    found_uris: list[str] = []
    for evidence_uri in unique_uris:
        group = _facts_for_node(view, index, evidence_uri, hop=0, allow=HOP1_ALLOW)
        if not group:
            continue
        group = rank_facts(
            group, _label_of(view, index, evidence_uri), index, view,
            {evidence_uri: 0.95},
        )
        groups.append(group)
        found_uris.append(evidence_uri)

    facts = _prioritize_evidence_groups(groups)
    query = "evidence batch: " + ", ".join(unique_uris)
    text = format_packet(query, "evidence", facts, budget, None, False)

    m = context_metrics.ContextMetrics(
        tool="get_evidence", query=query, query_class="evidence",
        profile=profile.name, index_version=index.manifest.get("index_version", ""),
        candidate_count=len(unique_uris), candidates_after_gate=len(found_uris),
        seeds_expanded=len(found_uris), traversed_nodes=len(found_uris),
        hops_used=1, facts_considered=len(facts), facts_selected=len(facts),
        retrieval_tokens=context_budget.estimate_tokens(text), retrieval_chars=len(text),
        max_tokens=budget.max_tokens, utilization=budget.utilization,
        truncation_reason=budget.truncation_reason,
        elapsed_ms=(time.perf_counter() - t0) * 1000)
    return ContextPacket(query, "evidence", profile.name, found_uris,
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
