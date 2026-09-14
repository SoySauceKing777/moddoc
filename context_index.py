"""
context_index.py - build-time half of the retrieval layer: trust-boundary graph
partitions, node cards, a lexical index, an optional vector index, and the
version manifest that makes rebuilding an unchanged graph a no-op.

TRUST-BOUNDARY PARTITIONS (the reason drafts cannot leak)
  Three closures are computed INDEPENDENTLY, never one merged union:

      fibo      = closure(fibo_ontology.ttl)
      approved  = closure(quant_model_ontology.ttl)
      draft     = closure(quant_model_ontology.ttl + quant_model_drafts.ttl)
                    minus everything already in `approved`

  Verified before adopting this: dropping FIBO from the quant-model closures
  loses ZERO qf: type entailments (45 == 45 approved, 132 == 132 with drafts),
  and Black-Scholes-Merton is still entailed qf:EuropeanOptionPricingModel from
  quant_model_ontology.ttl alone. So independence costs nothing here.

  It buys the central guarantee. Measured on a merged graph, these two triples
  exist:

      BinomialTreeModel qf:generalizes BlackScholesMerton
      HestonModel       qf:generalizes BlackScholesMerton

  Both are DRAFT assertions. quant_model_graph.describe_model() reads
  `combined.subjects(QF.generalizes, model_uri)`, so on a merged closure an
  approved Black-Scholes card would state "generalized by Heston" - a
  NeedsReview draft presented as canonical. With independent partitions those
  triples live in `draft`, and an approved-visibility query never opens that
  partition. The leak is structurally impossible rather than filtered.

ground() IS MANDATORY BEFORE ANY SET ARITHMETIC
  rdflib relabels blank nodes on every parse, so naive subtraction between two
  closures reports ~197 spurious "lost" triples that are pure BNode relabelling.
  OWL-RL also emits owl:sameAs reflexivity in bulk (229 of 332 draft-derived
  triples). ground() drops both, plus owl:Thing membership, before anything is
  stored or subtracted.

VERSIONING IS TWO-TIER
  1. Source FILE BYTES hash matches -> no-op in ~2ms; nothing is parsed.
     (Naive triple-hashing cannot be used: the same file parsed twice yields
     different digests because of those blank nodes.)
  2. Bytes differ but rdflib.compare.to_isomorphic().graph_digest() matches ->
     refresh the manifest only. This is the promote() case, where
     _write_ontology re-serializes the whole file and changes bytes without
     changing meaning.
  3. Otherwise: full rebuild.

WHAT GETS EMBEDDED
  NodeCard.text only - prose, capped, never Turtle, never a raw URI, never
  contentMathML (XML costs ~1.5 chars/token and would wreck both the embedding
  and the character-denominated budget). The RDF URI is the vector record id.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Protocol, Sequence, runtime_checkable

from rdflib import BNode, Graph, Literal, RDF, RDFS, URIRef
from rdflib.compare import to_isomorphic
from rdflib.namespace import OWL
import owlrl

import context_budget
import context_vocabulary as vocab
import fibo_ontology
import quant_model_graph as qmg

ROOT = Path(__file__).parent
INDEX_PATH = ROOT / "context_index.json"
VECTORS_PATH = ROOT / "context_vectors.npz"
CACHE_DIR = ROOT / ".context_cache"
TRIPLES_DIR = CACHE_DIR / "triples"
MODEL_LOCK_PATH = ROOT / "context_model.lock"
MODELS_DIR = ROOT / "models" / "all-MiniLM-L6-v2"

# Bump either when the meaning of a card or the traversal policy changes; both
# participate in index_version, so a change forces a rebuild.
CARD_SCHEMA_VERSION = "2"
ALLOWLIST_VERSION = "2"

DEFINITION_CAP = 400
CARD_TEXT_CAP = 900
LATEX_CAP = 200

QF = qmg.QF
SKOS = qmg.SKOS
DCT = qmg.DCT
POLICY_NS = "http://learning.local/quantfinance#"
EXAMPLE_NS = "http://learning.local/example#"
FIBO_NS = "https://spec.edmcouncil.org/fibo/"

SOURCE_FILES = {
    "fibo": [fibo_ontology.TTL_PATH],
    "approved": [qmg.ONTOLOGY_PATH],
    "draft": [qmg.ONTOLOGY_PATH, qmg.DRAFTS_PATH],
}

# Predicates that make a node "owned" by a model - used to attribute a
# satellite (an assumption, an input, an equation) to its parent.
_OWNERSHIP = (QF.hasAssumption, QF.hasLimitation, QF.hasEquation, QF.hasInput,
              QF.hasOutput, QF.hasCalibrationParameter, QF.hasSource,
              QF.implementedBy, QF.hasVariant)


# ---------------------------------------------------------------------
# Partitions
# ---------------------------------------------------------------------

def ground(g: Iterable) -> set:
    """Keeps only triples safe for set arithmetic and storage:

      - no blank nodes (rdflib relabels them per parse, which makes both
        set-subtraction and content hashing unstable);
      - no owl:sameAs reflexivity (OWL-RL emits it in bulk - 229 of 332
        draft-derived triples were nothing else);
      - no owl:Thing membership (true of everything, informative about nothing);
      - no LITERAL subjects. OWL-RL's datatype reasoning produces triples like
        `"2"^^xsd:nonNegativeInteger rdf:type xsd:nonNegativeInteger`, which are
        legal in an in-memory rdflib graph but are NOT valid N-Triples, so they
        break round-tripping through the .nt cache. They are also not facts
        about anything we card or traverse.
    """
    return {t for t in g
            if not any(isinstance(x, BNode) for x in t)
            and isinstance(t[0], URIRef)
            and t[1] != OWL.sameAs
            and t[2] != OWL.Thing}


def _closure(paths: Sequence[Path]) -> set:
    g = Graph()
    for p in paths:
        g.parse(p, format="turtle")
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(g)
    return ground(g)


def _asserted(paths: Sequence[Path]) -> set:
    g = Graph()
    for p in paths:
        g.parse(p, format="turtle")
    return ground(g)


@dataclass
class Partitions:
    """Six triple sets: asserted and inferred, per trust boundary."""
    fibo_asserted: set
    fibo_inferred: set
    approved_asserted: set
    approved_inferred: set
    draft_asserted: set
    draft_inferred: set

    def all_sets(self) -> dict[str, set]:
        return {
            "fibo.asserted": self.fibo_asserted, "fibo.inferred": self.fibo_inferred,
            "approved.asserted": self.approved_asserted, "approved.inferred": self.approved_inferred,
            "draft.asserted": self.draft_asserted, "draft.inferred": self.draft_inferred,
        }

    def visible(self, visibility: str = "approved_only") -> list[tuple[str, str, set]]:
        """Returns (partition, status, triples) for the partitions a given
        visibility may read. `approved_only` never returns draft triples - the
        guarantee that replaces ranking drafts lower."""
        out = [("fibo", "asserted", self.fibo_asserted),
               ("fibo", "inferred", self.fibo_inferred),
               ("approved", "asserted", self.approved_asserted),
               ("approved", "inferred", self.approved_inferred)]
        if visibility == "developer_review":
            out += [("draft", "asserted", self.draft_asserted),
                    ("draft", "inferred", self.draft_inferred)]
        return out

    def graph_for(self, visibility: str = "approved_only") -> Graph:
        g = Graph()
        for _, _, triples in self.visible(visibility):
            for t in triples:
                g.add(t)
        return g


def build_partitions() -> Partitions:
    fibo_a = _asserted(SOURCE_FILES["fibo"])
    fibo_c = _closure(SOURCE_FILES["fibo"])
    appr_a = _asserted(SOURCE_FILES["approved"])
    appr_c = _closure(SOURCE_FILES["approved"])
    full_a = _asserted(SOURCE_FILES["draft"])
    full_c = _closure(SOURCE_FILES["draft"])

    return Partitions(
        fibo_asserted=fibo_a,
        fibo_inferred=fibo_c - fibo_a,
        approved_asserted=appr_a,
        approved_inferred=appr_c - appr_a,
        draft_asserted=full_a - appr_a,
        draft_inferred=(full_c - appr_c) - (full_a - appr_a),
    )


def write_partitions(p: Partitions) -> None:
    TRIPLES_DIR.mkdir(parents=True, exist_ok=True)
    for name, triples in p.all_sets().items():
        g = Graph()
        for t in triples:
            g.add(t)
        g.serialize(destination=str(TRIPLES_DIR / f"{name}.nt"), format="nt", encoding="utf-8")


def read_partitions() -> Optional[Partitions]:
    sets = {}
    for name in ("fibo.asserted", "fibo.inferred", "approved.asserted",
                 "approved.inferred", "draft.asserted", "draft.inferred"):
        path = TRIPLES_DIR / f"{name}.nt"
        if not path.exists():
            return None
        g = Graph()
        g.parse(path, format="nt")
        sets[name] = set(g)
    return Partitions(
        fibo_asserted=sets["fibo.asserted"], fibo_inferred=sets["fibo.inferred"],
        approved_asserted=sets["approved.asserted"], approved_inferred=sets["approved.inferred"],
        draft_asserted=sets["draft.asserted"], draft_inferred=sets["draft.inferred"],
    )


# ---------------------------------------------------------------------
# Node cards
# ---------------------------------------------------------------------

# kind -> (is a default search candidate?, ranking prior)
KIND_POLICY: dict[str, tuple[bool, float]] = {
    "model":           (True, 1.25),
    "assumption":      (True, 1.05),
    "limitation":      (True, 1.05),
    "equation":        (True, 1.00),
    "calibration":     (True, 1.00),
    "input":           (True, 0.85),
    "output":          (True, 0.85),
    "evidence":        (True, 0.60),
    "implementation":  (True, 0.70),
    "fibo_class":      (True, 1.00),
    "fibo_individual": (True, 0.90),
    "policy":          (True, 0.90),
    # Schema: indexed and reachable by URI, but NOT default candidates.
    # Measured: with these in the pool, "which sources back this model" returns
    # the qf:hasSource PROPERTY DEFINITION (0.440) and zero real Evidence
    # records, and the qf:Limitation CLASS (0.657) outranks every real
    # limitation. They are searched only for `definition` queries.
    "vocabulary":      (False, 0.90),
    "qf_class":        (False, 0.70),
    "property":        (False, 0.50),
}


@dataclass
class NodeCard:
    uri: str
    local_name: str
    label: str
    aliases: tuple[str, ...]
    kind: str
    partition: str               # fibo | approved | draft | schema
    candidate: bool
    prior: float
    review_status: Optional[str]
    definition: str
    types_asserted: tuple[str, ...]
    types_inferred: tuple[str, ...]
    source_titles: tuple[str, ...]
    owner_model: Optional[str]
    text: str
    same_as: Optional[str] = None   # canonical URI when two namespaces name the
                                    # same real-world model; see vocab.SAME_AS

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> "NodeCard":
        return cls(**{**d,
                      "aliases": tuple(d["aliases"]),
                      "types_asserted": tuple(d["types_asserted"]),
                      "types_inferred": tuple(d["types_inferred"]),
                      "source_titles": tuple(d["source_titles"])})


_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|\d+")


def _local(uri) -> str:
    s = str(uri)
    return s.rsplit("#", 1)[-1] if "#" in s else s.rsplit("/", 1)[-1]


def _derive_aliases(local_name: str, label: str) -> tuple[str, ...]:
    """Mechanical aliases: the CamelCase split of the local name, plus initials
    of any multi-word capitalized run in the label or its parenthetical. Yields
    BSM from 'Black-Scholes-Merton model' and CRR from
    'binomial tree model (Cox-Ross-Rubinstein)' with no hand-maintenance."""
    out: set[str] = set()
    parts = _CAMEL.findall(local_name)
    if len(parts) > 1:
        out.add(" ".join(parts))
    for chunk in re.findall(r"\(([^)]*)\)", label) + [label]:
        words = re.findall(r"[A-Z][a-zA-Z]+", chunk)
        if len(words) >= 2:
            out.add("".join(w[0] for w in words))
    return tuple(sorted(a for a in out if a and a.lower() != local_name.lower()))


def _kind_of(uri: URIRef, types: set[str], partitions: Partitions) -> str:
    s = str(uri)
    if s.startswith(POLICY_NS):
        return "policy"
    if s.startswith(EXAMPLE_NS):
        return "fibo_individual"
    if s.startswith(FIBO_NS):
        return "fibo_class" if "Class" in types else "fibo_individual"
    if "QuantitativeModel" in types:
        return "model"
    for t, kind in (("Assumption", "assumption"), ("Limitation", "limitation"),
                    ("Equation", "equation"), ("CalibrationParameter", "calibration"),
                    ("ModelInput", "input"), ("ModelOutput", "output"),
                    ("Evidence", "evidence"), ("Implementation", "implementation")):
        if t in types:
            return kind
    if types & {"ReviewStatus", "SourceType", "SourceRole", "ModelScope",
                "ModelFamily", "NumericalMethod"}:
        return "vocabulary"
    if types & {"ObjectProperty", "DatatypeProperty", "FunctionalProperty",
                "SymmetricProperty"}:
        return "property"
    if "Class" in types:
        return "qf_class"
    return "vocabulary"


def _clip(text: str, cap: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= cap else text[: cap - 1].rsplit(" ", 1)[0] + "…"


def build_cards(p: Partitions) -> dict[str, NodeCard]:
    """One card per retrievable URI. Only NodeCard.text is embedded."""
    # Which partition each subject belongs to, and its asserted/inferred types.
    partition_of: dict[str, str] = {}
    for name, status, triples in (("fibo", "a", p.fibo_asserted), ("fibo", "i", p.fibo_inferred),
                                  ("approved", "a", p.approved_asserted), ("approved", "i", p.approved_inferred),
                                  ("draft", "a", p.draft_asserted), ("draft", "i", p.draft_inferred)):
        for s, _, _ in triples:
            partition_of.setdefault(str(s), name)

    asserted_all = p.fibo_asserted | p.approved_asserted | p.draft_asserted
    inferred_all = p.fibo_inferred | p.approved_inferred | p.draft_inferred
    combined = asserted_all | inferred_all

    def objects(subj, pred):
        return [o for s, pp, o in combined if s == subj and pp == pred]

    # owner model, by reverse lookup over ownership predicates (exact, rather
    # than parsing the "<Model>_<Field>" naming convention out of the URI).
    owner: dict[str, str] = {}
    for s, pred, o in asserted_all:
        if pred in _OWNERSHIP:
            owner.setdefault(str(o), str(s))

    labelled = {s for s, pred, _ in asserted_all if pred == RDFS.label}
    cards: dict[str, NodeCard] = {}

    for subj in sorted(labelled, key=str):
        if isinstance(subj, BNode):
            continue
        uri = str(subj)
        local = _local(subj)
        if "ValidationResult" in local:
            continue  # pipeline bookkeeping, not knowledge

        label = str(next((o for o in objects(subj, RDFS.label)), local))
        ta = tuple(sorted(_local(o) for s2, pp, o in asserted_all
                          if s2 == subj and pp == RDF.type and not isinstance(o, BNode)))
        ti = tuple(sorted(_local(o) for s2, pp, o in inferred_all
                          if s2 == subj and pp == RDF.type and not isinstance(o, BNode)))
        kind = _kind_of(subj, set(ta) | set(ti), p)
        candidate, prior = KIND_POLICY.get(kind, (False, 0.5))
        partition = "schema" if not candidate else partition_of.get(uri, "approved")

        definition = _clip(str(next((o for o in objects(subj, SKOS.definition)), "")), DEFINITION_CAP)
        review = next((_local(o) for o in objects(subj, QF.reviewStatus)), None)
        aliases = tuple(sorted(set(_derive_aliases(local, label))
                               | set(vocab.MODEL_ALIASES.get(local, ()))))

        source_titles = tuple(
            _clip(str(t), 120)
            for ev in objects(subj, QF.hasSource)
            for t in objects(ev, DCT.title)
        )[:3]

        # kind-specific line
        extra = ""
        if kind == "model":
            fam = next((_local(o) for o in objects(subj, QF.modelFamily)), "?")
            meth = next((_local(o) for o in objects(subj, QF.numericalMethod)), "?")
            early = next((str(o) for o in objects(subj, QF.supportsEarlyExercise)), "?")
            conv = next((_local(o) for o in objects(subj, QF.requiresExerciseConvention)), "?")
            extra = (f"Family: {fam}. Numerical method: {meth}. "
                     f"Supports early exercise: {early}. Exercise convention: {conv}.")
        elif kind in ("assumption", "limitation", "equation", "calibration", "input", "output"):
            own = owner.get(uri)
            if own:
                own_label = str(next((o for o in objects(URIRef(own), RDFS.label)), _local(own)))
                extra = f"{kind.capitalize()} of {own_label}."
            if kind == "equation":
                latex = next((str(o) for o in objects(subj, QF.latex)), "")
                if latex:
                    extra += " " + _clip(latex, LATEX_CAP)
        elif kind == "evidence":
            cite = next((str(o) for o in objects(subj, DCT.bibliographicCitation)), "")
            claim = next((str(o) for o in objects(subj, QF.claimText)), "")
            role = next((_local(o) for o in objects(subj, QF.sourceRole)), "UnclassifiedSource")
            extra = _clip(f"Source role: {role}. {cite} {claim}", 300)
        elif kind == "implementation":
            path = next((str(o) for o in objects(subj, QF.pythonPath)), None)
            extra = f"Python path: {path}." if path else "No implementation available."
        elif kind == "policy":
            extra = "Local teaching policy - NOT a FIBO assertion."

        lines = [f"{label} [{kind}]"]
        if aliases:
            lines.append("Also known as: " + ", ".join(aliases))
        if ta:
            lines.append("Types: " + ", ".join(ta))
        if ti:
            lines.append("Entailed types: " + ", ".join(ti))
        if definition:
            lines.append(definition)
        if extra:
            lines.append(extra)
        if source_titles:
            lines.append("Sources: " + "; ".join(source_titles))
        if review:
            lines.append(f"Review status: {review}")
        text = _clip("\n".join(lines), CARD_TEXT_CAP)

        cards[uri] = NodeCard(
            uri=uri, local_name=local, label=label, aliases=aliases, kind=kind,
            partition=partition, candidate=candidate, prior=prior,
            review_status=review, definition=definition,
            types_asserted=ta, types_inferred=ti, source_titles=source_titles,
            owner_model=owner.get(uri), text=text,
            same_as=(vocab.SAME_AS.get(uri) or None),
        )
    return cards


# ---------------------------------------------------------------------
# Lexical index (techniques ported from quantlib_index/search.py)
# ---------------------------------------------------------------------

FIELD_WEIGHTS = {"name": 6.0, "alias": 5.0, "label": 4.0, "types": 2.0,
                 "definition": 1.0, "extra": 1.0}
EXPANSION_WEIGHT = 0.35     # expanded tokens score below literal ones
EXACT_NAME_BONUS = 12.0
DISTINCTIVE_DF_FRACTION = 0.25   # a token in >25% of cards is not selective
_NAME_FIELDS = {"name", "alias", "label"}


# English function words only. This list deliberately does NOT strip the domain
# words quant_model_graph._STOPWORDS removes ("option", "pricing", "method",
# "model") - that list exists to stop a bare "model" token matching every model
# label in find_model(), but here those words carry real signal: "option" is the
# difference between a FIBO product question and a generic one, and dropping it
# would make FIBO product queries unmatchable. The divergence is intentional.
#
# Without this filter, "What is the Heath-Jarrow-Morton framework?" matched 8
# cards purely on "what/is/the" appearing in card text, defeating the
# missing-model behaviour.
CONTEXT_STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "do", "does", "did", "doing", "have", "has", "had",
    "what", "which", "who", "whom", "whose", "how", "why", "when", "where",
    "of", "for", "to", "in", "on", "at", "by", "with", "from", "into", "about",
    "and", "or", "but", "if", "then", "than", "that", "this", "these", "those",
    "it", "its", "as", "can", "could", "should", "would", "will", "may", "might",
    "i", "me", "my", "we", "us", "our", "you", "your", "they", "them", "their",
    "there", "here", "any", "some", "all", "not", "no", "yes", "get", "give",
    "tell", "show", "does", "actually", "really", "just", "still", "also",
}


def tokenise(text: str) -> list[str]:
    """Raw CamelCase-aware tokens, no stopword filtering - used where every
    token matters (alias derivation, statement rendering)."""
    return [t.lower() for t in _CAMEL.findall(text or "")]


def match_tokens(text: str) -> list[str]:
    """Tokens used for SCORING. Function words removed; see CONTEXT_STOPWORDS."""
    return [t for t in tokenise(text) if t not in CONTEXT_STOPWORDS]


class LexicalIndex:
    """Field-weighted TF-IDF-ish scoring over node cards. Rebuilt from cards at
    load time (204 cards is a few milliseconds), so there are no postings to
    serialize and none to go stale."""

    def __init__(self, cards: dict[str, NodeCard]) -> None:
        self.cards = cards
        self.postings: dict[str, dict[str, float]] = {}
        self.name_postings: dict[str, set[str]] = {}
        self.exact: dict[str, str] = {}
        self.lengths: dict[str, int] = {}
        for uri, c in cards.items():
            fields = {
                "name": c.local_name,
                "alias": " ".join(c.aliases),
                "label": c.label,
                "types": " ".join(c.types_asserted + c.types_inferred),
                "definition": c.definition,
                "extra": c.text,
            }
            self.lengths[uri] = len(c.text)
            for fname, ftext in fields.items():
                weight = FIELD_WEIGHTS[fname]
                for tok in set(match_tokens(ftext)):  # set(): a word repeated 9
                    self.postings.setdefault(tok, {})  # times is not 9x as relevant
                    self.postings[tok][uri] = self.postings[tok].get(uri, 0.0) + weight
                    if fname in _NAME_FIELDS:
                        self.name_postings.setdefault(tok, set()).add(uri)
            # Exact-match keys resolve to the HIGHEST-PRIOR card claiming them,
            # not to whichever was indexed first. Both quantmodel#BlackScholesMerton
            # and the quantfinance# teaching-policy node derive the alias "BSM";
            # without this, insertion order decided which one "BSM" retrieved,
            # and the policy node was measured winning.
            for key in [c.local_name.lower(), c.label.lower()] + [a.lower() for a in c.aliases]:
                incumbent = self.exact.get(key)
                if incumbent is None or cards[incumbent].prior < c.prior:
                    self.exact[key] = uri
        self.total = max(len(cards), 1)

    def _idf(self, token: str) -> float:
        import math
        return math.log(1 + self.total / (1 + len(self.postings.get(token, {}))))

    def search(self, query: str, limit: int = 20, *,
               partitions: Optional[set[str]] = None) -> list[tuple[str, float]]:
        literal = match_tokens(query)
        if not literal:
            return []
        expanded = [t for t in match_tokens(" ".join(vocab.expand_query_tokens(literal)))]
        scores: dict[str, float] = {}
        distinctive_named: set[str] = set()      # distinctive token in a NAME field
        distinctive_count: dict[str, int] = {}   # distinctive tokens matched anywhere

        # A token is DISTINCTIVE if it appears in few cards. "model" is in most
        # model labels and carries almost no selectivity; "vasicek" is in none.
        # Requiring at least one distinctive match is what stops
        # "Does the graph document the Vasicek model?" from retrieving five
        # cards on the strength of the word "model" alone - measured, that was
        # the last false-positive path into the missing-model behaviour.
        distinctive_df = max(2, int(DISTINCTIVE_DF_FRACTION * self.total))

        for tokens, weight in ((literal, 1.0), (expanded, EXPANSION_WEIGHT)):
            for tok in tokens:
                idf = self._idf(tok)
                posting = self.postings.get(tok, {})
                is_distinctive = 0 < len(posting) <= distinctive_df
                named = self.name_postings.get(tok, set())
                for uri, field_weight in posting.items():
                    scores[uri] = scores.get(uri, 0.0) + idf * field_weight * weight
                    if is_distinctive and weight == 1.0:
                        distinctive_count[uri] = distinctive_count.get(uri, 0) + 1
                        if uri in named:
                            distinctive_named.add(uri)

        # Exact whole-query identifier match. Gated exactly as search.py gates
        # it: only for a single-token query or a genuinely compound name, so
        # an expansion like "vanilla" -> "vanillaoption" cannot inherit it.
        key = " ".join(literal)
        target = self.exact.get(key) or self.exact.get(query.strip().lower())
        if target and (len(literal) == 1 or len(_CAMEL.findall(self.cards[target].local_name)) > 1):
            import math
            scores[target] = scores.get(target, 0.0) + EXACT_NAME_BONUS * math.log(1 + self.total)

        out = []
        for uri, score in scores.items():
            card = self.cards.get(uri)
            if card is None:
                continue
            # Grounding rule. A candidate must be selected by something
            # selective: a distinctive token appearing in its NAME/alias/label,
            # or at least two distinctive tokens anywhere, or an exact
            # whole-query name match.
            #
            # Both halves are needed. Requiring only "some distinctive token"
            # let "Does the graph document the Vasicek model?" retrieve five
            # cards on the strength of "graph"; requiring a name match alone
            # would break paraphrase queries, which name nothing at all.
            if not (uri in distinctive_named
                    or distinctive_count.get(uri, 0) >= 2
                    or uri == target):
                continue
            if partitions is not None and card.partition not in partitions:
                continue
            if not card.candidate and (partitions is None or "schema" not in partitions):
                continue
            # Length normalization, then the kind prior. The prior is applied
            # here rather than only at fusion so that two cards with nearly
            # identical text (the model vs. its teaching-policy namesake) are
            # separated on the lexical channel too, which is the channel that
            # has to carry acronyms on its own.
            # 0.0005, not quantlib_index/search.py's 0.002: that constant was
            # calibrated against uncapped symbol documentation. Our cards are
            # capped at CARD_TEXT_CAP, so 0.002 spreads a 900-char model card
            # (2.8x divisor) against a 200-char stub (1.4x) hard enough to undo
            # the kind prior - measured, it let a short teaching-policy node
            # outrank the model it describes.
            normalized = score / (1 + 0.0005 * self.lengths.get(uri, 0))
            out.append((uri, normalized * card.prior))
        out.sort(key=lambda kv: kv[1], reverse=True)
        return out[:limit]


# ---------------------------------------------------------------------
# Adapter protocols. Written BEFORE any vector database exists, which is the
# point: at 204 cards a brute-force numpy scan is microseconds, so shipping a
# vector DB would be pure dependency weight. The Protocol is the placeholder -
# a Chroma or FAISS backend is one new class implementing five methods.
# ---------------------------------------------------------------------

@runtime_checkable
class EmbeddingProvider(Protocol):
    name: str
    dim: int
    def embed(self, texts: Sequence[str]) -> "list[list[float]]": ...
    def fingerprint(self) -> str: ...


@runtime_checkable
class VectorStore(Protocol):
    def upsert(self, ids: Sequence[str], vectors, metadatas: Sequence[dict]) -> None: ...
    def query(self, vector, k: int, allowed: Optional[set[str]] = None) -> list[tuple[str, float]]: ...
    def save(self, path: Path) -> None: ...
    def __len__(self) -> int: ...


class OnnxMiniLMEmbedder:
    """all-MiniLM-L6-v2 via onnxruntime + tokenizers directly.

    Verified to reproduce chromadb's DefaultEmbeddingFunction to within 3e-08
    (bit-identical vectors) while avoiding chromadb entirely - importing its
    embedding function pulls 878 modules and 27 transitive requirements
    (kubernetes, uvicorn, grpcio, opentelemetry) into a repository whose
    requirements.txt is otherwise six lines.

    Model: sentence-transformers/all-MiniLM-L6-v2, Apache-2.0. Acquired
    deliberately via `python context_index.py fetch-model`, checksum-pinned in
    context_model.lock. Absence is a supported state - the layer degrades to
    lexical-only rather than downloading anything implicitly.
    """
    name = "onnx-all-MiniLM-L6-v2"
    dim = 384

    def __init__(self, model_dir: Optional[Path] = None) -> None:
        self.model_dir = model_dir or context_budget.resolve_model_dir()
        if self.model_dir is None:
            raise FileNotFoundError(
                "No embedding model found. Run `python context_index.py fetch-model`, "
                "or set MODDOC_EMBED_MODEL_DIR. Retrieval works without it (lexical-only)."
            )
        from tokenizers import Tokenizer
        import onnxruntime as ort
        self._tok = Tokenizer.from_file(str(self.model_dir / "tokenizer.json"))
        self._tok.enable_truncation(max_length=256)
        self._tok.enable_padding()
        self._sess = ort.InferenceSession(str(self.model_dir / "model.onnx"),
                                          providers=["CPUExecutionProvider"])

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        import numpy as np
        encs = self._tok.encode_batch(list(texts))
        ids = np.array([e.ids for e in encs], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
        out = self._sess.run(None, {"input_ids": ids, "attention_mask": mask,
                                    "token_type_ids": np.zeros_like(ids)})[0]
        m = mask[..., None].astype(np.float32)
        pooled = (out * m).sum(1) / np.clip(m.sum(1), 1e-9, None)
        pooled = pooled / np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)
        return pooled.astype("float32").tolist()

    def fingerprint(self) -> str:
        h = hashlib.sha256((self.model_dir / "model.onnx").read_bytes()).hexdigest()[:16]
        return f"{self.name}/{self.dim}/sha256:{h}"


class HashingEmbedder:
    """Deterministic, dependency-free stub used by tests and as the fallback
    when no model is installed. Signed hashed bag-of-words with idf-ish damping:
    it carries real token-overlap signal, so ranking tests exercise the actual
    fusion logic rather than degenerating to noise. It is NOT a semantic model -
    paraphrase tests are marked `embeddings` and require the real one."""
    name = "stub-hash"
    dim = 64

    def __init__(self, dim: int = 64, seed: int = 0) -> None:
        self.dim = dim
        self.seed = seed

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        import numpy as np
        out = np.zeros((len(texts), self.dim), dtype="float32")
        for i, text in enumerate(texts):
            for tok in tokenise(text):
                h = int(hashlib.md5(f"{self.seed}:{tok}".encode()).hexdigest()[:8], 16)
                out[i, h % self.dim] += 1.0 if h & 1 else -1.0
        norms = np.clip(np.linalg.norm(out, axis=1, keepdims=True), 1e-9, None)
        return (out / norms).tolist()

    def fingerprint(self) -> str:
        return f"{self.name}/{self.dim}/seed{self.seed}"


class NumpyVectorStore:
    """Brute-force cosine over a float32 matrix. At n=204 a full scan is
    microseconds - measured 3.3ms to embed a query versus ~0.05ms to score
    every card against it, so the search is entirely dominated by embedding."""

    def __init__(self) -> None:
        import numpy as np
        self.ids: list[str] = []
        self.matrix = np.zeros((0, 0), dtype="float32")

    def upsert(self, ids: Sequence[str], vectors, metadatas: Sequence[dict] | None = None) -> None:
        import numpy as np
        self.ids = list(ids)
        self.matrix = np.asarray(vectors, dtype="float32")

    def query(self, vector, k: int, allowed: Optional[set[str]] = None) -> list[tuple[str, float]]:
        import numpy as np
        if not self.ids:
            return []
        v = np.asarray(vector, dtype="float32").reshape(-1)
        sims = self.matrix @ v
        order = np.argsort(-sims)
        out: list[tuple[str, float]] = []
        for idx in order:
            uri = self.ids[int(idx)]
            if allowed is not None and uri not in allowed:
                continue
            out.append((uri, float(sims[int(idx)])))
            if len(out) >= k:
                break
        return out

    def save(self, path: Path) -> None:
        import numpy as np
        np.savez_compressed(path, ids=np.array(self.ids, dtype=object), matrix=self.matrix)

    @classmethod
    def load(cls, path: Path) -> "NumpyVectorStore":
        import numpy as np
        store = cls()
        with np.load(path, allow_pickle=True) as data:
            store.ids = [str(x) for x in data["ids"]]
            store.matrix = data["matrix"]
        return store

    def __len__(self) -> int:
        return len(self.ids)


# ---------------------------------------------------------------------
# Versioning and build
# ---------------------------------------------------------------------

def file_fingerprints() -> dict[str, str]:
    out = {}
    for paths in SOURCE_FILES.values():
        for p in paths:
            out[p.name] = hashlib.sha256(Path(p).read_bytes()).hexdigest()[:16]
    return out


def graph_digests() -> dict[str, str]:
    """Semantic digests, stable across parses. Naive N-Triples hashing is NOT -
    the same file parsed twice yields different digests because rdflib relabels
    blank nodes."""
    out = {}
    for name, paths in SOURCE_FILES.items():
        g = Graph()
        for p in paths:
            g.parse(p, format="turtle")
        out[name] = to_isomorphic(g).graph_digest().__str__()[:20]
    return out


def _index_version(files: dict, digests: dict, embedder_fp: str) -> str:
    payload = json.dumps({"files": files, "digests": digests, "embedder": embedder_fp,
                          "card": CARD_SCHEMA_VERSION, "allow": ALLOWLIST_VERSION},
                         sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


@dataclass
class BuildResult:
    outcome: str          # noop_files | noop_semantic | rebuilt
    index_version: str
    n_cards: int
    n_embedded: int
    elapsed_s: float
    partitions: dict = field(default_factory=dict)


def default_embedder() -> "EmbeddingProvider":
    """The real model when installed, the deterministic stub otherwise. Falling
    back is a supported state, not a failure: lexical retrieval alone must meet
    the acronym and recall targets."""
    try:
        return OnnxMiniLMEmbedder()
    except Exception:
        return HashingEmbedder()


def build_index(*, force: bool = False,
                embedder: Optional["EmbeddingProvider"] = None,
                store: Optional["VectorStore"] = None) -> BuildResult:
    t0 = time.perf_counter()
    embedder = embedder or default_embedder()
    files = file_fingerprints()

    manifest = {}
    if INDEX_PATH.exists():
        try:
            manifest = json.loads(INDEX_PATH.read_text(encoding="utf-8")).get("manifest", {})
        except Exception:
            manifest = {}

    same_config = (manifest.get("embedder") == embedder.fingerprint()
                   and manifest.get("card_schema_version") == CARD_SCHEMA_VERSION
                   and manifest.get("allowlist_version") == ALLOWLIST_VERSION)

    # Tier 1: file bytes unchanged -> nothing is parsed at all.
    if not force and same_config and manifest.get("files") == files and VECTORS_PATH.exists():
        return BuildResult("noop_files", manifest.get("index_version", ""),
                           manifest.get("n_cards", 0), 0, time.perf_counter() - t0,
                           manifest.get("partitions", {}))

    digests = graph_digests()

    # Tier 2: bytes changed but meaning did not (the promote() re-serialize
    # case) -> refresh the manifest, skip closure and embedding entirely.
    if not force and same_config and manifest.get("graph_digests") == digests and VECTORS_PATH.exists():
        manifest["files"] = files
        payload = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
        payload["manifest"] = manifest
        INDEX_PATH.write_text(json.dumps(payload, indent=1), encoding="utf-8")
        return BuildResult("noop_semantic", manifest.get("index_version", ""),
                           manifest.get("n_cards", 0), 0, time.perf_counter() - t0,
                           manifest.get("partitions", {}))

    # Tier 3: full rebuild.
    partitions = build_partitions()
    write_partitions(partitions)
    cards = build_cards(partitions)

    store = store or NumpyVectorStore()
    uris = list(cards)
    t_embed = time.perf_counter()
    vectors = embedder.embed([cards[u].text for u in uris]) if uris else []
    embed_s = time.perf_counter() - t_embed
    store.upsert(uris, vectors, [{"partition": cards[u].partition} for u in uris])
    store.save(VECTORS_PATH)

    part_counts = {k: len(v) for k, v in partitions.all_sets().items()}
    version = _index_version(files, digests, embedder.fingerprint())
    payload = {
        "manifest": {
            "index_version": version,
            "card_schema_version": CARD_SCHEMA_VERSION,
            "allowlist_version": ALLOWLIST_VERSION,
            "embedder": embedder.fingerprint(),
            "semantic_available": not isinstance(embedder, HashingEmbedder),
            "files": files,
            "graph_digests": digests,
            "partitions": part_counts,
            "n_cards": len(cards),
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "embed_seconds": round(embed_s, 3),
        },
        "cards": {u: c.to_json() for u, c in cards.items()},
    }
    INDEX_PATH.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    return BuildResult("rebuilt", version, len(cards), len(uris),
                       time.perf_counter() - t0, part_counts)


@dataclass
class LoadedIndex:
    manifest: dict
    cards: dict[str, NodeCard]
    lexical: LexicalIndex
    store: Optional["VectorStore"]
    partitions: Partitions
    embedder: Optional["EmbeddingProvider"] = None

    @property
    def semantic_available(self) -> bool:
        return bool(self.manifest.get("semantic_available")) and self.store is not None


_CACHED: Optional[LoadedIndex] = None


def load_index(auto_build: bool = True, *, embedder: Optional["EmbeddingProvider"] = None) -> LoadedIndex:
    """Module-level cached singleton. The cached asserted/inferred triples are
    read from .nt files here - OWL-RL never runs at query time."""
    global _CACHED
    if _CACHED is not None:
        return _CACHED
    if auto_build:
        build_index(embedder=embedder)
    if not INDEX_PATH.exists():
        raise FileNotFoundError("No index. Run `python context_index.py build`.")

    payload = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    cards = {u: NodeCard.from_json(d) for u, d in payload["cards"].items()}
    partitions = read_partitions()
    if partitions is None:
        partitions = build_partitions()
        write_partitions(partitions)

    store = None
    if VECTORS_PATH.exists():
        try:
            store = NumpyVectorStore.load(VECTORS_PATH)
        except Exception:
            store = None

    emb = embedder
    if emb is None and payload["manifest"].get("semantic_available"):
        try:
            emb = OnnxMiniLMEmbedder()
        except Exception:
            emb = None

    _CACHED = LoadedIndex(payload["manifest"], cards, LexicalIndex(cards), store, partitions, emb)
    return _CACHED


def reset_cache() -> None:
    global _CACHED
    _CACHED = None


def manifest_summary() -> dict:
    if not INDEX_PATH.exists():
        return {"available": False}
    m = json.loads(INDEX_PATH.read_text(encoding="utf-8"))["manifest"]
    stale = m.get("files") != file_fingerprints()
    kinds: dict[str, int] = {}
    for c in json.loads(INDEX_PATH.read_text(encoding="utf-8"))["cards"].values():
        kinds[c["kind"]] = kinds.get(c["kind"], 0) + 1
    return {"available": True, "stale": stale, "kinds": kinds, **m}


# ---------------------------------------------------------------------
# Model acquisition
# ---------------------------------------------------------------------

def fetch_model() -> int:
    """Installs the embedding model into models/ deliberately, and records its
    sha256 in context_model.lock.

    This copies from an already-present source (a chroma ONNX cache) rather
    than downloading. That is on purpose: an implicit 79MB network fetch is
    exactly the behaviour this project should not have - it happened once by
    accident during design, which is what motivated pinning it here.
    """
    if (MODELS_DIR / "model.onnx").exists():
        print(f"Already installed: {MODELS_DIR}")
        return 0
    src = Path.home() / ".cache" / "chroma" / "onnx_models" / "all-MiniLM-L6-v2" / "onnx"
    if not (src / "model.onnx").exists():
        print(
            "No local copy of all-MiniLM-L6-v2 found.\n"
            "  Expected at: " + str(src) + "\n"
            "  Obtain it (Apache-2.0, sentence-transformers/all-MiniLM-L6-v2) and place\n"
            "  model.onnx + tokenizer.json in " + str(MODELS_DIR) + ",\n"
            "  or set MODDOC_EMBED_MODEL_DIR.\n"
            "  Retrieval works without it: the index falls back to lexical-only."
        )
        return 1
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    for name in ("model.onnx", "tokenizer.json", "config.json", "vocab.txt",
                 "special_tokens_map.json", "tokenizer_config.json"):
        if (src / name).exists():
            shutil.copy2(src / name, MODELS_DIR / name)
    digest = hashlib.sha256((MODELS_DIR / "model.onnx").read_bytes()).hexdigest()
    MODEL_LOCK_PATH.write_text(json.dumps({
        "model": "sentence-transformers/all-MiniLM-L6-v2 (ONNX)",
        "license": "Apache-2.0",
        "dim": 384,
        "files": {"model.onnx": f"sha256:{digest}"},
        "installed_from": str(src),
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }, indent=2), encoding="utf-8")
    print(f"Installed to {MODELS_DIR}\nsha256(model.onnx) = {digest[:32]}...\nLock: {MODEL_LOCK_PATH}")
    return 0


def verify_model() -> bool:
    """Checks the installed model against context_model.lock. A mismatch is
    refused rather than silently used."""
    if not MODEL_LOCK_PATH.exists():
        return True
    lock = json.loads(MODEL_LOCK_PATH.read_text(encoding="utf-8"))
    expected = lock.get("files", {}).get("model.onnx", "").removeprefix("sha256:")
    model_dir = context_budget.resolve_model_dir()
    if not expected or model_dir is None:
        return True
    actual = hashlib.sha256((model_dir / "model.onnx").read_bytes()).hexdigest()
    return actual == expected


# ---------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description="Build and inspect the context index.")
    ap.add_argument("command", choices=["build", "rebuild", "status", "card", "fetch-model", "verify"])
    ap.add_argument("uri", nargs="?")
    ap.add_argument("--stub", action="store_true", help="force the deterministic stub embedder")
    args = ap.parse_args()

    if args.command in ("build", "rebuild"):
        emb = HashingEmbedder() if args.stub else None
        r = build_index(force=(args.command == "rebuild"), embedder=emb)
        print(json.dumps(asdict(r), indent=2))
    elif args.command == "status":
        print(json.dumps(manifest_summary(), indent=2))
    elif args.command == "card":
        idx = load_index()
        card = idx.cards.get(args.uri) or next(
            (c for c in idx.cards.values() if c.local_name == args.uri), None)
        print(card.text if card else f"No card for {args.uri!r}")
    elif args.command == "fetch-model":
        raise SystemExit(fetch_model())
    elif args.command == "verify":
        print("model checksum OK" if verify_model() else "MODEL CHECKSUM MISMATCH")


if __name__ == "__main__":
    main()
