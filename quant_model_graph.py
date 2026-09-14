"""
quant_model_graph.py - RDFLib loading, SHACL validation, provenance/
approval-gate validation, OWL-RL closure, promotion, and query helpers
for the quant-model metadata layer (quant_model_ontology.ttl,
quant_model_drafts.ttl, quant_model_shapes.ttl).

This module never authors model metadata itself - it only loads,
checks, reasons over, moves, and reports on graphs that
quant_model_agent.py (or a human editing the Turtle directly) produced.
That split mirrors this repository's existing fibo_ontology.py, which
also only loads/reasons over a Turtle file someone else wrote.

FILE ROLES (see each file's own header for details):
  quant_model_ontology.ttl  - vocabulary (qf: classes/properties) PLUS
                              approved model metadata. Starts as
                              vocabulary-only; promote() appends approved
                              models to it.
  quant_model_drafts.ttl    - agent-drafted, not-yet-approved model
                              metadata. NEVER treated as authoritative by
                              query_model() - see that function's
                              docstring.
  quant_model_shapes.ttl    - SHACL shapes checked by validate_shacl().

ASSERTED VS. INFERRED, AND WHY SHACL RUNS BEFORE ANY REASONING:
  Exactly like fibo_ontology.py, reason() keeps the parsed source
  (asserted) separate from what owlrl's OWL-RL closure adds (inferred),
  via graph set-subtraction - one graph is the single source of truth,
  not two files that could drift apart. Unlike fibo_ontology.py, this
  module ALSO runs SHACL (validate_shacl) - and deliberately runs it
  against the ASSERTED graph, before any OWL-RL closure. Validating
  post-closure could make a required fact look "present" only because
  OWL-RL derived it, when the approval gate calls for it to have been
  directly authored (e.g. a model's own qf:hasSource, qf:hasAssumption).
  Reasoning is for classification (SECTION 3 of the ontology), not for
  satisfying provenance requirements.

WHAT PROMOTION DOES AND DOES NOT CHECK:
  promote() re-runs SHACL and validate_provenance() itself immediately
  before moving anything - it does not trust a validation result that
  might be stale. It still does NOT check "is qf:approver a real
  developer" or "did a human actually read this" - that check is
  procedural (who is allowed to run the `approve` CLI command / whose
  name is passed to --approver), not something a graph library can
  verify.
"""

from __future__ import annotations

import importlib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from rdflib import BNode, Graph, Literal, Namespace, RDF, RDFS, URIRef
from rdflib.namespace import OWL
from rdflib.namespace import XSD
import owlrl

import research_pipeline as rp

ROOT = Path(__file__).parent
ONTOLOGY_PATH = ROOT / "quant_model_ontology.ttl"
ONTOLOGY_HEADER_PATH = ROOT / "quant_model_ontology_header.ttl"
DRAFTS_HEADER_PATH = ROOT / "quant_model_drafts_header.ttl"
DRAFTS_PATH = ROOT / "quant_model_drafts.ttl"
SHAPES_PATH = ROOT / "quant_model_shapes.ttl"
SOURCES_DIR = ROOT / "quant_model_sources"
RESEARCH_LOG_PATH = SOURCES_DIR / "research_log.jsonl"
VIEW_DATA_PATH = ROOT / "quant_model_view.json"


def harden_stdio() -> None:
    """Make this process printable regardless of the console's code page.

    Windows Store Python inherits a legacy CP-1252 console. Every CLI here
    prints research-derived prose - model names, SHACL reports, JSON findings -
    and scholarly claims legitimately contain characters CP-1252 cannot encode
    (a variance approximation written with an actual U+2248). Without this the
    work succeeds, the graph is written, and only the final print raises
    UnicodeEncodeError, so a caller reading the exit code concludes the whole
    action failed. Every ``main()`` in this project calls it first.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")

QF = Namespace("http://learning.local/quantmodel#")
DCT = Namespace("http://purl.org/dc/terms/")
SKOS = Namespace("http://www.w3.org/2004/02/skos/core#")

# Real FIBO namespaces (same URIs fibo_ontology.py uses) - this module
# cross-references FIBO classes/individuals but never edits them.
FIBO_OPT = Namespace("https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/Options/")
FIBO_EXCONV = Namespace("https://spec.edmcouncil.org/fibo/ontology/SEC/Debt/ExerciseConventions/")

REVIEW_STATUSES = {"Draft", "NeedsReview", "Approved", "Deprecated"}

# Object properties that "belong to" a model - promote()/extract_model_subgraph()
# walk exactly these (plus qf:sourceEvidence one hop further) to find every
# triple that is part of one model's self-contained metadata record, so
# promoting model A never drags in, or leaves behind half of, model B's draft.
_OWNERSHIP_PROPERTIES = [
    QF.hasEquation, QF.hasInput, QF.hasOutput, QF.hasAssumption,
    QF.hasLimitation, QF.hasCalibrationParameter, QF.implementedBy,
    QF.hasSource, QF.validatedBy,
    # modelFamily and numericalMethod belong here too. The live research
    # pipeline can MINT new controlled-vocabulary individuals (qf:LevyProcess,
    # qf:FourierTransform) that the hand-written ontology never declared;
    # build_draft_graph types them, but if the walk does not follow these two
    # predicates the type triples are left behind. The draft then validates at
    # draft time (validate_draft sees the whole built graph) and FAILS at
    # promotion time (which sees only the extracted subgraph) with a confusing
    # "must be assigned a qf:modelFamily" on a model that plainly has one.
    QF.modelFamily, QF.numericalMethod, QF.hasVariant,
    # qf:validUnder belongs here for the SAME reason, and was missed. Scope
    # individuals hang off a record's CHILDREN (an equation valid under the
    # two-stage formulation), not off the model, and the research pipeline
    # mints them per model. Left out of the walk, a draft that validated on
    # the whole built graph failed on its extracted subgraph with five
    # "Every qf:validUnder target must be a named qf:ModelScope" violations
    # against scopes that are correctly typed in the drafts file - blocking
    # promotion permanently, and showing the record as SHACL-failing in the
    # viewer. Had it passed, promotion would have copied the model across and
    # left its scopes behind in the drafts file.
    QF.validUnder,
]


# ---------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------

def _parse(path: Path) -> Graph:
    g = Graph()
    if path.exists():
        g.parse(path, format="turtle")
    return g


def load_ontology() -> Graph:
    """Vocabulary plus whatever models have been promoted so far."""
    return _parse(ONTOLOGY_PATH)


def load_drafts() -> Graph:
    """Agent-drafted, not-yet-approved model metadata."""
    return _parse(DRAFTS_PATH)


def load_shapes() -> Graph:
    return _parse(SHAPES_PATH)


def _invalidate_context_cache() -> None:
    """Make a long-running retrieval process observe graph writes next call."""
    try:
        import context_index
    except ImportError:
        return
    context_index.reset_cache()


def _write_ontology(g: Graph) -> None:
    """Serializes `g` to quant_model_ontology.ttl, ALWAYS prepending
    quant_model_ontology_header.ttl's text first. This exists because
    rdflib's Turtle serializer does not preserve source comments on a
    parse-modify-serialize round trip - writing straight to
    ONTOLOGY_PATH via Graph.serialize() would silently delete the
    provenance/disclaimer header on every promotion. The header lives in
    its own file specifically so editing documentation never requires
    touching this module, and so a promotion can never accidentally lose
    it again."""

    header = ONTOLOGY_HEADER_PATH.read_text(encoding="utf-8") if ONTOLOGY_HEADER_PATH.exists() else ""
    body = g.serialize(format="turtle")
    ONTOLOGY_PATH.write_text(header + "\n" + body, encoding="utf-8")
    _invalidate_context_cache()


def _write_drafts(g: Graph) -> None:
    """Same header-preservation treatment as _write_ontology(), for
    quant_model_drafts.ttl."""
    header = DRAFTS_HEADER_PATH.read_text(encoding="utf-8") if DRAFTS_HEADER_PATH.exists() else ""
    body = g.serialize(format="turtle")
    DRAFTS_PATH.write_text(header + "\n" + body, encoding="utf-8")
    _invalidate_context_cache()


def combined_asserted() -> Graph:
    """Ontology + drafts merged, asserted triples only (no OWL-RL closure).
    Used by the developer view, which needs to show BOTH approved and
    draft models side by side with their asserted/unapproved status
    visible - never presented to an end user as "the" authoritative
    graph. See query_model() for the end-user-facing, approved-only path.
    """
    g = Graph()
    for t in load_ontology():
        g.add(t)
    for t in load_drafts():
        g.add(t)
    return g


# ---------------------------------------------------------------------
# OWL-RL reasoning - same asserted/inferred partition technique as
# fibo_ontology.py's build(), generalized to any source graph.
# ---------------------------------------------------------------------

def reason(source: Graph) -> tuple[Graph, Graph, Graph]:
    """Returns (asserted, inferred, combined). `inferred` is exactly
    `combined - asserted` - never a separately-maintained file, so there
    is no risk of the two drifting apart."""

    asserted = Graph()
    for t in source:
        asserted.add(t)

    combined = Graph()
    for t in asserted:
        combined.add(t)
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(combined)

    inferred = combined - asserted
    return asserted, inferred, combined


# ---------------------------------------------------------------------
# SHACL validation - runs against ASSERTED triples only (see module
# docstring for why). Requires pyshacl (added to requirements.txt).
# ---------------------------------------------------------------------

def validate_shacl(data_graph: Graph, shapes_graph: Optional[Graph] = None,
                   *, stage: str = "draft") -> tuple[bool, str]:
    """Validate against quant_model_shapes.ttl at one of two strictnesses.

    stage="draft"    - sh:Warning constraints are tolerated. A draft is allowed
                       to be incomplete; the enrichable fields (exercise
                       convention, early exercise, family, numerical method)
                       may be missing PROVIDED the record declares the gap via
                       qf:fieldNotDetermined. Demanding them here is what used
                       to force the research coordinator to invent values.
    stage="approval" - warnings become blocking. Completeness is required to
                       become canonical, which is the right place to require it.

    One shapes file, one severity distinction, two gates - rather than two shape
    files that would drift apart.
    """
    import pyshacl

    shapes_graph = shapes_graph if shapes_graph is not None else load_shapes()
    conforms, results_graph, results_text = pyshacl.validate(
        data_graph,
        shacl_graph=shapes_graph,
        inference="none",   # validate what was actually asserted, not an OWL-RL-expanded copy
        abort_on_first=False,
        allow_infos=True,
        allow_warnings=(stage == "draft"),
    )
    return bool(conforms), results_text


# ---------------------------------------------------------------------
# Provenance / approval-gate validation - the checks SHACL's shape
# language cannot express on its own. See README.md's "A model must not
# become Approved unless..." list; every bullet there maps to a check
# below except "SHACL validation passes" (validate_shacl, above) and "a
# developer has approved it" (procedural - see promote()).
# ---------------------------------------------------------------------

def resolve_implementation(model_uri: URIRef, g: Graph) -> dict:
    """Checks the model's qf:implementedBy target. Three outcomes:
      - {"status": "unavailable"} - explicitly marked qf:ImplementationUnavailable.
        This SATISFIES the approval gate (an honest "not built yet" is
        acceptable; a silently missing link is not).
      - {"status": "valid", "python_path": ...} - qf:pythonPath resolves to
        a real, importable Python callable, checked with importlib, not
        just present as a string.
      - {"status": "broken", "python_path": ..., "error": ...} - a path is
        asserted but does not import. This FAILS the approval gate - an
        unresolvable link is worse than an honest "unavailable".
      - {"status": "missing"} - no qf:implementedBy triple at all.
    """
    impls = list(g.objects(model_uri, QF.implementedBy))
    if not impls:
        return {"status": "missing"}
    impl = impls[0]
    if impl == QF.ImplementationUnavailable:
        return {"status": "unavailable"}
    path_literals = list(g.objects(impl, QF.pythonPath))
    if not path_literals:
        return {"status": "broken", "error": "qf:Implementation individual has neither qf:pythonPath nor qf:ImplementationUnavailable"}
    python_path = str(path_literals[0])
    module_path, _, attr = python_path.rpartition(".")
    try:
        module = importlib.import_module(module_path)
        target = module
        for part in attr.split("."):
            target = getattr(target, part)
        if not callable(target):
            return {"status": "broken", "python_path": python_path, "error": f"{python_path} exists but is not callable"}
        return {"status": "valid", "python_path": python_path}
    except Exception as exc:  # noqa: BLE001 - reporting the failure IS the check
        return {"status": "broken", "python_path": python_path, "error": f"{type(exc).__name__}: {exc}"}


def validate_provenance(
    model_uri: URIRef,
    g: Graph,
    *,
    stage: str = "approval",
) -> list[str]:
    """Return human-readable provenance/consistency problems.

    ``stage="draft"`` accepts enrichable fields that are explicitly recorded
    as ``qf:fieldNotDetermined``. The default approval stage rejects those same
    gaps. Core evidence and implementation integrity are required at both
    stages. Callers operate on the asserted graph for one model.
    """

    issues: list[str] = []
    label = next(g.objects(model_uri, RDFS.label), model_uri)

    if not list(g.objects(model_uri, QF.hasSource)):
        issues.append(f"{label}: no qf:hasSource - at least one authoritative source is required.")
    if not list(g.objects(model_uri, QF.hasInput)):
        issues.append(f"{label}: no qf:hasInput.")
    if not list(g.objects(model_uri, QF.hasOutput)):
        issues.append(f"{label}: no qf:hasOutput.")
    if not list(g.objects(model_uri, QF.hasAssumption)):
        issues.append(f"{label}: no qf:hasAssumption - assumptions must be explicit, never implied.")

    has_equation = bool(list(g.objects(model_uri, QF.hasEquation)))
    model_qualitative = (model_uri, QF.qualitativeOnly, Literal(True)) in g
    if not has_equation and not model_qualitative:
        issues.append(f"{label}: no qf:hasEquation, and not marked qf:qualitativeOnly - equation metadata is required unless the model is qualitative-only by design.")

    statuses = list(g.objects(model_uri, QF.reviewStatus))
    if len(statuses) != 1:
        issues.append(f"{label}: expected exactly one qf:reviewStatus, found {len(statuses)}.")
    else:
        status_name = str(statuses[0]).rsplit("#", 1)[-1]
        if status_name not in REVIEW_STATUSES:
            issues.append(f"{label}: qf:reviewStatus {status_name!r} is not one of {sorted(REVIEW_STATUSES)}.")

    undetermined = sorted(str(o) for o in g.objects(model_uri, QF.fieldNotDetermined))
    undetermined_set = set(undetermined)
    # A field declared inapplicable is a settled fact about the model, not an
    # unresolved gap, and is therefore acceptable at BOTH stages. A survival
    # model has no exercise convention and no further research can find one.
    inapplicable = {str(o) for o in g.objects(model_uri, QF.fieldNotApplicable)}
    conflicting = sorted(undetermined_set & inapplicable)
    if conflicting:
        issues.append(
            f"{label}: {conflicting} are declared BOTH qf:fieldNotDetermined and "
            "qf:fieldNotApplicable - a field cannot be simultaneously unresolved "
            "and meaningless."
        )
    early = list(g.objects(model_uri, QF.supportsEarlyExercise))
    exercise_conv = list(g.objects(model_uri, QF.requiresExerciseConvention))
    # Exercise support is optional. A model may not price an exercisable
    # product, or its source may simply not define an exercise semantic. Do not
    # turn that absence into a fabricated false value or an approval failure;
    # present values are still checked below for consistency.
    if early and exercise_conv:
        supports_early = early[0].toPython() if isinstance(early[0], Literal) else None
        conv_name = str(exercise_conv[0]).rsplit("/", 1)[-1]
        # Guardrail explicitly requested for this project: a model whose
        # documented base form targets European exercise must not ALSO
        # claim to support early exercise without qualification (a
        # dedicated qf:Limitation explaining the discrepancy). This is
        # the check tests/test_quant_models.py exercises directly against
        # Black-Scholes-Merton.
        if conv_name == "EuropeanExerciseConvention" and supports_early is True:
            qualified = any(
                True for lim in g.objects(model_uri, QF.hasLimitation)
                for _ in g.triples((lim, RDF.type, QF.Limitation))
            )
            if not qualified:
                issues.append(
                    f"{label}: requires EuropeanExerciseConvention but also claims "
                    f"qf:supportsEarlyExercise true with no qualifying qf:hasLimitation - "
                    f"this looks like an unqualified American-early-exercise claim on a "
                    f"European-only model."
                )
        if conv_name == "AmericanExerciseConvention" and supports_early is False:
            issues.append(
                f"{label}: requires AmericanExerciseConvention but states "
                f"qf:supportsEarlyExercise false - inconsistent."
            )

    # Research gaps block approval. A field the pipeline could not establish is
    # not the same as a field the model does not have, and only a human can
    # close that difference - so a draft carrying qf:fieldNotDetermined must
    # never be promoted on the strength of SHACL passing, which it will, since
    # the graph shape is identical either way.
    for field, values in (("supports_early_exercise", early),
                          ("requires_exercise_convention", exercise_conv),
                          ("applies_to", list(g.objects(model_uri, QF.appliesTo)) +
                           list(g.objects(model_uri, QF.appliesToText)))):
        if field in inapplicable and values:
            issues.append(
                f"{label}: {field} is declared qf:fieldNotApplicable but a value "
                "is asserted anyway."
            )

    blocking_gaps = sorted(
        field for field in undetermined
        if field not in {"requires_exercise_convention", "supports_early_exercise"}
    )
    if blocking_gaps and stage == "approval":
        issues.append(
            f"{label}: research did not establish {blocking_gaps} - these fields have no "
            f"evidence behind them and must be resolved by a reviewer before approval."
        )

    # Generic scope consistency: an explicit incompatibility is acceptable
    # only when the two resources are qualified by disjoint formulation
    # scopes. This never inspects model names or prose labels.
    owned_nodes = {
        obj for predicate in _OWNERSHIP_PROPERTIES
        for obj in g.objects(model_uri, predicate)
    }
    checked_pairs: set[tuple[str, str]] = set()
    for left in owned_nodes:
        for right in g.objects(left, QF.incompatibleWith):
            if right not in owned_nodes:
                continue
            pair = tuple(sorted((str(left), str(right))))
            if pair in checked_pairs:
                continue
            checked_pairs.add(pair)
            left_scopes = set(g.objects(left, QF.validUnder))
            right_scopes = set(g.objects(right, QF.validUnder))
            if not left_scopes or not right_scopes:
                issues.append(
                    f"{label}: incompatible facts {left} and {right} must both "
                    "declare qf:validUnder scopes."
                )
            elif left_scopes & right_scopes:
                issues.append(
                    f"{label}: incompatible facts {left} and {right} overlap in "
                    f"qf:validUnder scope(s) {sorted(map(str, left_scopes & right_scopes))}."
                )

    # Scope-vs-evidence coverage. A fact qualified with qf:validUnder must
    # rest on at least one source that actually reaches that scope. The live
    # failure this catches: the Black-Scholes PDE carries Merton's (r-q)
    # dividend drift and is scoped to the continuous-dividend extension, but
    # its only evidence was Black & Scholes (1973) - whose own recorded
    # claimText ends "...and no dividends (the base assumptions and the PDE)".
    # Both SHACL and the checks above passed it, because nothing compared a
    # claim's scope against the scope its sources cover.
    #
    # Evidence that declares no qf:establishesScope is treated as
    # scope-agnostic and satisfies any scope - silence is not a counter-claim,
    # and requiring the property everywhere would turn every unscoped record
    # into a wall of false positives.
    for node in sorted(owned_nodes, key=str):
        fact_scopes = set(g.objects(node, QF.validUnder))
        if not fact_scopes:
            continue
        evidence = list(g.objects(node, QF.sourceEvidence))
        if not evidence:
            continue
        covered: set = set()
        scope_agnostic = False
        for ev in evidence:
            ev_scopes = set(g.objects(ev, QF.establishesScope))
            if not ev_scopes:
                scope_agnostic = True
                break
            covered |= ev_scopes
        if scope_agnostic:
            continue
        uncovered = fact_scopes - covered
        if uncovered:
            issues.append(
                f"{label}: {node} is scoped to "
                f"{sorted(str(scope).rsplit('#', 1)[-1] for scope in uncovered)} "
                "but none of its qf:sourceEvidence establishes that scope - cite a "
                "source that covers it, or correct the fact's qf:validUnder."
            )

    impl_status = resolve_implementation(model_uri, g)
    if impl_status["status"] == "missing":
        issues.append(f"{label}: no qf:implementedBy - must be either a resolvable Python path or the explicit qf:ImplementationUnavailable marker.")
    elif impl_status["status"] == "broken":
        issues.append(f"{label}: qf:implementedBy points to {impl_status.get('python_path')!r}, which does not resolve to a callable ({impl_status.get('error')}).")

    return issues


# ---------------------------------------------------------------------
# Lookup / description helpers
# ---------------------------------------------------------------------

_WORD = re.compile(r"[A-Za-z]+")

# Generic terms that appear in nearly every model's label/definition
# ("model", "option", ...) - excluded from match SCORING so a query like
# "SABR model" (or, worse, a query that shares no real content word with
# any model at all) can't false-positive-match an unrelated model purely
# because both labels happen to contain the word "model". Never excluded
# from anything else (e.g. from what's displayed) - matching only.
_STOPWORDS = {"model", "models", "the", "a", "an", "of", "and", "for", "option", "options", "pricing", "method"}


def _tokens(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(text or "")}


def _match_tokens(text: str) -> set[str]:
    return _tokens(text) - _STOPWORDS


def _label(g: Graph, subject) -> Optional[str]:
    if subject is None:
        return None
    for _, _, label in g.triples((subject, RDFS.label, None)):
        return str(label)
    return str(subject).rsplit("#", 1)[-1]


def find_model(g: Graph, query: str) -> Optional[URIRef]:
    """Best label-token-overlap match among qf:QuantitativeModel
    individuals in g - same technique as fibo_ontology.py's
    _find_example, generalized to score by token overlap instead of
    requiring an exact namespace prefix filter.

    KNOWN LIMITATION, observed during a live retrieval-agent run and left
    undisguised rather than silently patched over: a COMPOUND query that
    names two models (e.g. "Heston model ... relation to Black-Scholes")
    can match whichever named model happens to be the only - or the
    highest-scoring - candidate in the graph being searched, even if it
    is not the model the caller cared most about. This showed up as
    query_model() correctly, defensibly returning the real, approved
    Black-Scholes-Merton record for such a compound query about Heston
    (which does not exist in the approved graph at all, so it was never
    a candidate) - not as a case of an unapproved draft being mislabeled
    approved.

    THE MITIGATION THIS ONCE CLAIMED DOES NOT HOLD, and a later live run
    proved it. It used to say a capable caller, in practice the LLM
    driving research_quant_model, would notice the mismatch and re-query
    with a more specific single-model string. Asked about Merton's 1974
    structural credit model the agent did exactly that, re-querying with
    the year, the qualifier "structural credit risk" and the paper's own
    title, and one shared surname still matched this function to
    Black-Scholes-Merton, which was returned to the user labelled
    APPROVED. Do not rely on the caller being specific enough: a score
    threshold of "greater than zero" gives it nothing to be specific
    against, and here there was exactly one candidate to win by default.

    The protection lives in the caller instead.
    quant_model_agent._model_identity_matches() re-checks whatever this
    returns and requires the query to COVER the record's identity rather
    than merely touch it. Any new caller of find_model() must apply that
    check too. This function still does not attempt query segmentation or
    semantic matching - that would be a meaningfully bigger change for a
    project-specific lookup helper."""

    # An exact identifier is not a search. A caller holding a URI or a local
    # name already knows which record it wants, and token overlap can only
    # lose that certainty: "DiscountedCashFlowModel" tokenises to {discounted,
    # cash, flow} with `model` a stopword, and a full URI tokenises to
    # something no label matches at all.
    stripped = query.strip()
    for subject in set(g.subjects(RDF.type, QF.QuantitativeModel)):
        if stripped in (str(subject), str(subject).rsplit("#", 1)[-1]):
            return subject

    q_tokens = _match_tokens(query)
    if not q_tokens:
        return None  # query was entirely stopwords/empty - too generic to match anything
    best, best_score = None, 0
    for subject in set(g.subjects(RDF.type, QF.QuantitativeModel)):
        score = len(_match_tokens(_label(g, subject)) & q_tokens)
        local_name_tokens = _match_tokens(re.sub(r"(?<!^)(?=[A-Z])", " ", str(subject).rsplit("#", 1)[-1]))
        score = max(score, len(local_name_tokens & q_tokens))
        if score > best_score:
            best, best_score = subject, score
    return best if best_score > 0 else None


def _list_typed(g: Graph, model_uri, prop) -> list[dict]:
    out = []
    for obj in g.objects(model_uri, prop):
        out.append({
            "uri": str(obj),
            "label": _label(g, obj),
            "definition": next((str(d) for d in g.objects(obj, SKOS.definition)), None),
            "comment": next((str(c) for c in g.objects(obj, RDFS.comment)), None),
            "evidence": [_describe_evidence(g, ev) for ev in g.objects(obj, QF.sourceEvidence)],
        })
    return out


def _describe_evidence(g: Graph, ev_uri) -> dict:
    role_uri = next(iter(g.objects(ev_uri, QF.sourceRole)), None)
    return {
        "uri": str(ev_uri),
        "title": next((str(t) for t in g.objects(ev_uri, DCT.title)), None),
        "creators": next((str(c) for c in g.objects(ev_uri, DCT.creator)), None),
        "citation": next((str(c) for c in g.objects(ev_uri, DCT.bibliographicCitation)), None),
        "url": next((str(u) for u in g.objects(ev_uri, QF.sourceURL)), None),
        "claim_text": next((str(c) for c in g.objects(ev_uri, QF.claimText)), None),
        "retrieval_date": next((str(d) for d in g.objects(ev_uri, QF.retrievalDate)), None),
        "source_role": (
            str(role_uri).rsplit("#", 1)[-1] if role_uri is not None else "UnclassifiedSource"
        ),
    }


def describe_model(model_uri: URIRef, asserted: Graph, inferred: Graph, combined: Graph) -> dict:
    """Full multi-layer description of one model, keeping asserted and
    OWL-RL-inferred type facts visibly separate - the same discipline
    fibo_ontology.py's describe_exercise_style() uses."""

    # Blank-node restriction classes (the anonymous owl:intersectionOf
    # class each equivalentClass axiom introduces) and owl:Thing are real
    # OWL-RL entailments but not useful to show a developer - every
    # individual is trivially owl:Thing, and a blank-node "type" has no
    # stable name to display. Filtered here, at presentation time only;
    # reason()'s asserted/inferred graphs still contain them untouched.
    def _named_types(g: Graph) -> list[str]:
        return sorted(
            str(t).rsplit("#", 1)[-1]
            for t in g.objects(model_uri, RDF.type)
            if not isinstance(t, BNode) and t != OWL.Thing
        )

    asserted_types = _named_types(asserted)
    inferred_types = _named_types(inferred)

    review_status = next((str(s).rsplit("#", 1)[-1] for s in combined.objects(model_uri, QF.reviewStatus)), None)
    impl_check = resolve_implementation(model_uri, combined)
    fibo_links = {
        "appliesTo": [str(o).rsplit("/", 1)[-1] for o in combined.objects(model_uri, QF.appliesTo)],
        "appliesToText": [str(o) for o in combined.objects(model_uri, QF.appliesToText)],
        "requiresExerciseConvention": [str(o).rsplit("/", 1)[-1] for o in combined.objects(model_uri, QF.requiresExerciseConvention)],
    }

    return {
        "uri": str(model_uri),
        "local_name": str(model_uri).rsplit("#", 1)[-1],
        "label": _label(combined, model_uri),
        "definition": next((str(d) for d in combined.objects(model_uri, SKOS.definition)), None),
        "asserted_types": asserted_types,
        "inferred_types": inferred_types,
        "model_family": next((_label(combined, o) for o in combined.objects(model_uri, QF.modelFamily)), None),
        "numerical_method": next((_label(combined, o) for o in combined.objects(model_uri, QF.numericalMethod)), None),
        "supports_early_exercise": next((bool(o.toPython()) for o in combined.objects(model_uri, QF.supportsEarlyExercise)), None),
        "fibo_links": fibo_links,
        "inputs": _list_typed(combined, model_uri, QF.hasInput),
        "outputs": _list_typed(combined, model_uri, QF.hasOutput),
        "assumptions": _list_typed(combined, model_uri, QF.hasAssumption),
        "limitations": _list_typed(combined, model_uri, QF.hasLimitation),
        "calibration_parameters": _list_typed(combined, model_uri, QF.hasCalibrationParameter),
        "equations": [
            {
                "uri": str(eq),
                "label": _label(combined, eq),
                "definition": next((str(d) for d in combined.objects(eq, SKOS.definition)), None),
                "latex": next((str(l) for l in combined.objects(eq, QF.latex)), None),
                "content_mathml": next((str(m) for m in combined.objects(eq, QF.contentMathML)), None),
                "qualitative_only": (eq, QF.qualitativeOnly, Literal(True)) in combined,
                "evidence": [_describe_evidence(combined, ev) for ev in combined.objects(eq, QF.sourceEvidence)],
            }
            for eq in combined.objects(model_uri, QF.hasEquation)
        ],
        "sources": [_describe_evidence(combined, ev) for ev in combined.objects(model_uri, QF.hasSource)],
        "implementation": impl_check,
        "generalizes": [_label(combined, o) for o in combined.objects(model_uri, QF.generalizes)],
        "generalized_by": [_label(combined, s) for s in combined.subjects(QF.generalizes, model_uri)],
        "alternative_to": [_label(combined, o) for o in combined.objects(model_uri, QF.alternativeTo)],
        "review_status": review_status,
        # Fields research could not establish. Surfaced here so the developer
        # viewer can show them: a gap that only exists in a log file is barely
        # better than no gap record at all, since the review that has to close
        # it happens in the viewer.
        "not_determined": sorted(str(o) for o in combined.objects(model_uri, QF.fieldNotDetermined)),
        "not_applicable": sorted(str(o) for o in combined.objects(model_uri, QF.fieldNotApplicable)),
    }


# ---------------------------------------------------------------------
# Query - the ONLY function retrieval_agent.py's query_quant_model tool
# should call. It looks up the APPROVED graph exclusively.
# ---------------------------------------------------------------------

def query_model(query: str) -> Optional[dict]:
    """Looks up `query` against qf:Approved models ONLY - never drafts,
    never NeedsReview. Returns None if no approved model matches (the
    caller - research_quant_model / the retrieval agent - should treat
    that as "not yet documented as canonical", not as a hard failure).
    This is the single choke point that keeps unapproved drafts from
    ever being returned as authoritative; see
    tests/test_quant_models.py's test_unapproved_draft_not_returned_*
    for the regression test."""

    ontology = load_ontology()
    model_uri = find_model(ontology, query)
    if model_uri is None:
        return None
    status = next((str(s).rsplit("#", 1)[-1] for s in ontology.objects(model_uri, QF.reviewStatus)), None)
    if status != "Approved":
        return None
    asserted, inferred, combined = reason(ontology)
    return describe_model(model_uri, asserted, inferred, combined)


def lookup_any(query: str) -> dict:
    """Looks across BOTH approved and draft graphs and reports which one
    (if either) matched, without ever claiming a draft is approved. Used
    by research_quant_model's "check before researching" step and by the
    developer view."""

    ontology = load_ontology()
    drafts = load_drafts()
    approved_hit = find_model(ontology, query)
    if approved_hit is not None:
        status = next((str(s).rsplit("#", 1)[-1] for s in ontology.objects(approved_hit, QF.reviewStatus)), None)
        if status == "Approved":
            return {"found": True, "where": "approved", "model_uri": str(approved_hit)}
    draft_hit = find_model(drafts, query)
    if draft_hit is not None:
        status = next((str(s).rsplit("#", 1)[-1] for s in drafts.objects(draft_hit, QF.reviewStatus)), None)
        return {"found": True, "where": "draft", "model_uri": str(draft_hit), "review_status": status}
    return {"found": False, "where": None}


def format_model_answer(desc: dict, *, authority: str = "approved") -> str:
    """Renders describe_model()'s dict as one labeled, prompt-ready block
    - the same discipline fibo_ontology.py's format_answer() uses (an
    explicit Asserted:/Entailed:/Source-backed section breakdown, not
    just a final answer). ONLY call this with a description that came
    from query_model() (i.e. already confirmed qf:Approved), unless the
    caller explicitly passes ``authority="unapproved"`` for a draft rendered
    inside quant_model_agent.format_research_answer()."""

    authority_label = (
        "approved"
        if authority == "approved"
        else "unapproved draft"
    )

    inapplicable = set(desc.get("not_applicable") or ())
    early_exercise = desc.get("supports_early_exercise")
    early_exercise_text = (
        str(early_exercise)
        if isinstance(early_exercise, bool)
        else "not applicable to this kind of model"
        if "supports_early_exercise" in inapplicable
        else "not determined"
    )

    # Same rule for every other enrichable field on this header. A live draft
    # printed "Model family: None" three lines above a RESEARCH GAPS block
    # that correctly named model_family as unresolved.
    def _stated(value) -> str:
        text = "" if value is None else str(value).strip()
        return text or "not determined"

    lines = [
        f"QUANT-MODEL METADATA ({authority_label}, project-specific ontology - not an industry standard): {desc['label']}",
        f"  Definition: {desc['definition']}",
        f"  Model family: {_stated(desc['model_family'])}; "
        f"numerical method: {_stated(desc['numerical_method'])}",
        f"  Supports early exercise: {early_exercise_text}",
        f"  Asserted types: {', '.join(desc['asserted_types'])}",
    ]
    if desc["inferred_types"]:
        lines += [
            "",
            "OWL-RL ENTAILMENT (derived by the reasoner, not asserted directly):",
            f"  {', '.join(desc['inferred_types'])}",
        ]
    fibo_links = desc.get("fibo_links") or {}
    applies_to = fibo_links.get("appliesTo") or []
    applies_to_text = fibo_links.get("appliesToText") or []
    exercise_conventions = fibo_links.get("requiresExerciseConvention") or []
    if applies_to or applies_to_text or exercise_conventions:
        lines += [
            "",
            "FIBO CROSS-REFERENCE (real FIBO classes this record links to, from fibo_ontology.ttl's vocabulary):",
            f"  Applies to: {', '.join(applies_to) or '(none stated)'}",
            f"  Source wording: {', '.join(applies_to_text) or '(none stated)'}",
            f"  Requires exercise convention: {', '.join(exercise_conventions) or '(none stated)'}",
        ]
    for heading, field_name in (
        ("INPUTS", "inputs"),
        ("OUTPUTS", "outputs"),
        ("CALIBRATION PARAMETERS", "calibration_parameters"),
    ):
        items = desc.get(field_name, []) or []
        if not items:
            continue
        lines += ["", f"{heading}:"]
        for item in items:
            label = item.get("label") or str(item.get("uri", "")).rsplit("#", 1)[-1]
            definition = item.get("definition")
            lines.append(
                f"  - {label}: {definition}" if definition else f"  - {label}"
            )
    if desc["equations"]:
        lines += ["", "EQUATIONS:"]
        for eq in desc["equations"]:
            tag = " (qualitative description only - see source for exact formula)" if eq["qualitative_only"] else ""
            lines.append(f"  - {eq['label']}{tag}")
            if eq.get("latex"):
                lines.append(f"      {eq['latex']}")
    if desc["assumptions"]:
        lines += ["", "ASSUMPTIONS:"] + [f"  - {a['label']}: {a['definition']}" for a in desc["assumptions"]]
    if desc["limitations"]:
        lines += ["", "KNOWN LIMITATIONS:"] + [f"  - {l['label']}: {l['definition']}" for l in desc["limitations"]]
    if desc["sources"]:
        lines += ["", "SOURCE-BACKED CLAIMS (grouped by declared source role):"]
        source_headings = {
            "OriginalSource": "ORIGINAL SOURCES",
            "FoundationalSource": "FOUNDATIONAL SOURCES",
            "ExtensionSource": "LATER EXTENSIONS",
            "ValidationSource": "VALIDATION EVIDENCE",
            "ImplementationSource": "IMPLEMENTATION SOURCES",
            "SecondarySource": "SECONDARY SOURCES",
            "DiscoverySource": "DISCOVERY SOURCES (LEADS, NOT INDEPENDENT VERIFICATION)",
            "UnclassifiedSource": "LINKED EVIDENCE (ROLE NOT DETERMINED)",
        }
        grouped_sources: dict[str, list[dict]] = {}
        for evidence in desc["sources"]:
            role = evidence.get("source_role") or "UnclassifiedSource"
            if role not in source_headings:
                role = "UnclassifiedSource"
            grouped_sources.setdefault(role, []).append(evidence)
        for role in source_headings:
            evidence_items = grouped_sources.get(role, [])
            if not evidence_items:
                continue
            lines += ["", source_headings[role] + ":"]
            for ev in evidence_items:
                lines.append(f"  - {ev['citation'] or ev['title']}")
                if ev.get("claim_text"):
                    lines.append(f"      Claim: {ev['claim_text']}")
                if ev.get("url"):
                    lines.append(f"      {ev['url']}")
    impl = desc["implementation"]
    lines += ["", f"IMPLEMENTATION: {impl['status']}" + (f" ({impl.get('python_path')})" if impl.get("python_path") else "")]
    if desc["generalizes"]:
        lines.append(f"GENERALIZES: {', '.join(desc['generalizes'])}")
    if desc["alternative_to"]:
        lines.append(f"ALTERNATIVE TO: {', '.join(desc['alternative_to'])}")
    if desc.get("not_applicable"):
        lines += [
            "",
            "NOT APPLICABLE TO THIS KIND OF MODEL (settled, not a gap):",
            f"  {', '.join(desc['not_applicable'])}",
        ]
    if desc.get("not_determined"):
        lines += [
            "",
            "RESEARCH GAPS (must be resolved before approval):",
            f"  {', '.join(desc['not_determined'])}",
        ]
    lines.append(f"REVIEW STATUS: {desc['review_status']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------
# Promotion (draft -> approved)
# ---------------------------------------------------------------------

def extract_model_subgraph(g: Graph, model_uri: URIRef) -> Graph:
    """Every triple belonging to one model's self-contained record: the
    model's own direct triples, plus everything reachable by walking
    _OWNERSHIP_PROPERTIES and then qf:sourceEvidence one hop further.
    Evidence/equation/input/etc. individuals are namespaced per model
    (e.g. qf:BlackScholesMerton_SpotPrice) specifically so this walk
    never needs to guess where one model's metadata ends and another's
    begins."""

    sub = Graph()
    frontier = {model_uri}
    seen_subjects = set()
    while frontier:
        s = frontier.pop()
        if s in seen_subjects:
            continue
        seen_subjects.add(s)
        for p, o in g.predicate_objects(s):
            sub.add((s, p, o))
            if p in _OWNERSHIP_PROPERTIES or p == QF.sourceEvidence:
                frontier.add(o)
    return sub


def _contract_view(g: Graph, model_uri: URIRef) -> dict:
    """The slice of a model rp.prices_exercisable_claims reads, out of RDF."""
    view: dict = {}
    for key, predicate in (("inputs", QF.hasInput), ("outputs", QF.hasOutput),
                           ("equations", QF.hasEquation)):
        view[key] = [
            {"label": str(next(g.objects(node, RDFS.label), "")),
             "definition": str(next(g.objects(node, SKOS.definition), ""))}
            for node in g.objects(model_uri, predicate)
        ]
    view["applies_to"] = [str(obj) for obj in g.objects(model_uri, QF.appliesTo)]
    view["applies_to"] += [str(obj) for obj in g.objects(model_uri, QF.appliesToText)]
    return view


def repair_draft_vocabulary() -> dict:
    """Re-type controlled-vocabulary individuals that a draft references but
    never typed, and settle the instrument link on models that price nothing.

    The live research pipeline can mint new qf:ModelFamily / qf:NumericalMethod
    individuals (qf:LevyProcess, qf:ForwardRateModel, qf:FourierTransform).
    build_draft_graph types them, but drafts written by EARLIER versions of that
    builder did not - so those drafts satisfy SHACL at creation time and fail it
    later, with a confusing "must be assigned a qf:modelFamily" on a model that
    visibly has one. Same class of problem as an unrecorded research gap: a
    defect that only becomes visible long after the run that caused it.

    The instrument half is the same class of problem one field further on.
    qf:appliesTo went years with no producer: only the RDF builder read it, so
    every model researched by the autonomous path carried it empty, and an
    empty field is indistinguishable from a considered decision. Now that the
    refiner audits it, a discounted-cash-flow or leveraged-buyout record - which
    prices no contract at all and has no FIBO instrument class, now or ever -
    would queue a research job that cannot succeed and block its own approval
    forever. The compiler already settles this for new records; this settles it
    for the ones written before it did.

    Idempotent. Returns what it changed.
    """
    drafts = load_drafts()
    repaired: dict[str, list[str]] = {
        "modelFamily": [], "numericalMethod": [], "appliesToInapplicable": [],
    }
    for prop, cls in ((QF.modelFamily, QF.ModelFamily),
                      (QF.numericalMethod, QF.NumericalMethod)):
        for obj in set(drafts.objects(None, prop)):
            if not isinstance(obj, URIRef) or (obj, RDF.type, cls) in drafts:
                continue
            drafts.add((obj, RDF.type, cls))
            if not list(drafts.objects(obj, RDFS.label)):
                local = str(obj).rsplit("#", 1)[-1]
                spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", local).lower()
                drafts.add((obj, RDFS.label, Literal(spaced, lang="en")))
            repaired[str(prop).rsplit("#", 1)[-1]].append(str(obj).rsplit("#", 1)[-1])

    marker = Literal("applies_to")
    for model_uri in sorted(set(drafts.subjects(RDF.type, QF.QuantitativeModel)), key=str):
        if (list(drafts.objects(model_uri, QF.appliesTo)) or
                list(drafts.objects(model_uri, QF.appliesToText))):
            continue
        settled = set(drafts.objects(model_uri, QF.fieldNotApplicable))
        if marker in settled or rp.prices_exercisable_claims(
                _contract_view(drafts, model_uri)):
            continue
        drafts.add((model_uri, QF.fieldNotApplicable, marker))
        # A field cannot be both meaningless and an open gap.
        drafts.remove((model_uri, QF.fieldNotDetermined, marker))
        repaired["appliesToInapplicable"].append(str(model_uri).rsplit("#", 1)[-1])

    if any(repaired.values()):
        _write_drafts(drafts)
        append_research_log({
            "action": "repair_draft_vocabulary", "repaired": repaired,
            "note": "typed controlled-vocabulary individuals left untyped by an "
                    "earlier build_draft_graph, and settled qf:appliesTo on "
                    "models that price no contract",
        })
    return repaired


def append_research_log(record: dict) -> None:
    """Appends one JSON-lines record to quant_model_sources/research_log.jsonl
    for developer observability, per the background-research-trigger
    requirement: queried model name, graph lookup result, sources
    consulted, draft status, validation result, approval status,
    timestamp. Never overwrites - always appends, so the log is a
    complete audit trail across runs."""

    SOURCES_DIR.mkdir(exist_ok=True)
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), **record}
    with open(RESEARCH_LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def read_research_log() -> list[dict]:
    if not RESEARCH_LOG_PATH.exists():
        return []
    with open(RESEARCH_LOG_PATH, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


@dataclass
class PromotionResult:
    ok: bool
    model_key: str
    issues: list[str] = field(default_factory=list)
    shacl_report: str = ""


def promote(query: str, approver: str, notes: str = "") -> PromotionResult:
    """Moves one model's full subgraph from quant_model_drafts.ttl to
    quant_model_ontology.ttl, IF AND ONLY IF it currently passes both
    SHACL and validate_provenance(). Re-checks both from scratch - never
    trusts an earlier, possibly-stale validation run. Sets
    qf:reviewStatus to qf:Approved, records qf:approvedBy and a fresh
    qf:ValidationResult, and rewrites both .ttl files on disk."""

    drafts = load_drafts()
    model_uri = find_model(drafts, query)
    if model_uri is None:
        return PromotionResult(ok=False, model_key=query, issues=[f"No draft model matches {query!r}."])

    model_key = str(model_uri).rsplit("#", 1)[-1]

    # Validate against the vocabulary + this model's own draft triples
    # only (not the whole drafts file, so one model's issues never block
    # another's promotion).
    model_graph = extract_model_subgraph(drafts, model_uri)
    check_graph = Graph()
    for t in load_ontology():
        check_graph.add(t)
    for t in model_graph:
        check_graph.add(t)

    # Approval strictness: the enrichable fields are sh:Warning at draft time
    # but blocking here. Becoming canonical is exactly where completeness is
    # required.
    conforms, shacl_report = validate_shacl(check_graph, stage="approval")
    issues = [] if conforms else [f"SHACL validation failed:\n{shacl_report}"]
    issues += validate_provenance(model_uri, check_graph)

    if issues:
        append_research_log({
            "queried_model": query, "action": "promote_attempt", "model_key": model_key,
            "draft_status": "validation_failed", "validation_result": "fail",
            "approval_status": "rejected", "issues": issues,
        })
        return PromotionResult(ok=False, model_key=model_key, issues=issues, shacl_report=shacl_report)

    # Passed - move the subgraph, stamp approval metadata, write both files.
    now = datetime.now(timezone.utc)
    validation_uri = QF[f"{model_key}_ValidationResult_{int(now.timestamp())}"]

    ontology = load_ontology()
    for t in model_graph:
        ontology.add(t)
    # .set() removes every existing (model_uri, reviewStatus, *) triple -
    # including the draft's NeedsReview/Draft value we just copied in -
    # then adds exactly this one, so the promoted model ends up with
    # reviewStatus Approved and nothing else.
    ontology.set((model_uri, QF.reviewStatus, QF.Approved))
    ontology.add((model_uri, QF.approvedBy, Literal(approver)))
    ontology.add((model_uri, DCT.modified, Literal(now.date().isoformat(), datatype=XSD.date)))
    if notes:
        ontology.add((model_uri, RDFS.comment, Literal(f"Approval note: {notes}")))

    ontology.add((validation_uri, RDF.type, QF.ValidationResult))
    ontology.add((validation_uri, RDFS.label, Literal(f"Validation run for {model_key}")))
    ontology.add((validation_uri, DCT.created, Literal(now.isoformat(), datatype=XSD.dateTime)))
    ontology.add((validation_uri, RDFS.comment, Literal("SHACL conforms; provenance gate passed; approved.")))
    ontology.add((model_uri, QF.validatedBy, validation_uri))

    # Remove the promoted subgraph's triples from drafts, but keep any
    # OTHER model's triples untouched.
    remaining_drafts = Graph()
    promoted_triples = set(model_graph)
    for t in drafts:
        if t not in promoted_triples:
            remaining_drafts.add(t)

    _write_ontology(ontology)
    _write_drafts(remaining_drafts)

    append_research_log({
        "queried_model": query, "action": "promote", "model_key": model_key,
        "draft_status": "promoted", "validation_result": "pass",
        "approval_status": "approved", "approved_by": approver,
    })
    return PromotionResult(ok=True, model_key=model_key)


# ---------------------------------------------------------------------
# Developer-view export
# ---------------------------------------------------------------------

def export_view_data() -> dict:
    """Everything quant_model_view.html needs: every model (approved AND
    draft, clearly labeled), asserted-vs-inferred types, sources,
    validation state, and a draft-vs-approved diff for any model that
    exists in both graphs (e.g. an older Approved version vs. a newer
    re-drafted one). Written to quant_model_view.json by `python
    quant_model_graph.py export`."""

    ontology = load_ontology()
    drafts = load_drafts()
    asserted, inferred, combined = reason(combined_asserted())

    models = []
    seen = set()
    for source_graph, where in ((ontology, "approved"), (drafts, "draft")):
        for uri in set(source_graph.subjects(RDF.type, QF.QuantitativeModel)):
            key = str(uri)
            desc = describe_model(uri, asserted, inferred, combined)
            desc["where"] = where
            if key in seen:
                # exists in both graphs (e.g. re-drafted after approval) - keep both, tagged
                desc["where"] = "draft+approved-exists"
            seen.add(key)

            # Live validation, recomputed at export time (not a stale
            # cached result from whenever it was last drafted/promoted) -
            # this is what quant_model_view.html's "validation failures"
            # section shows.
            model_subgraph = extract_model_subgraph(source_graph, uri)
            check_graph = Graph()
            for t in ontology:
                check_graph.add(t)
            for t in model_subgraph:
                check_graph.add(t)
            conforms, shacl_report = validate_shacl(check_graph)
            desc["shacl_conforms"] = conforms
            desc["shacl_report"] = None if conforms else shacl_report
            desc["provenance_issues"] = validate_provenance(uri, check_graph)

            models.append(desc)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "models": models,
        "research_log": read_research_log()[-50:],
        "context": _context_panel_data(),
        "disclaimer": "Project-specific quant-model ontology - not an industry standard. See quant_model_ontology.ttl header.",
    }


def _context_panel_data() -> dict:
    """Index status, budget profiles and recent retrieval metrics for
    quant_model_view.html's Context tab.

    Guarded: the retrieval layer is optional, and `export` must still work
    before `python context_index.py build` has ever been run - otherwise
    regenerating the viewer would require the index to exist first.
    """
    try:
        import context_budget
        import context_index
        import context_metrics
        from dataclasses import asdict as _asdict

        records = context_metrics.read_metrics(limit=200)
        return {
            "available": True,
            "index": context_index.manifest_summary(),
            "profiles": {name: _asdict(p) for name, p in context_budget.PROFILES.items()},
            "hard_ceiling_tokens": context_budget.HARD_CEILING_TOKENS,
            "chars_per_token": context_budget.CHARS_PER_TOKEN,
            "recent": context_metrics.reconcile(records)[-50:],
            "summary": context_metrics.summarize(records),
        }
    except Exception as exc:  # noqa: BLE001 - reporting is the point
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


def export_view_json(path: Path = VIEW_DATA_PATH) -> Path:
    data = export_view_data()
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


# ---------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------

def _print_issues(label: str, issues: list[str]) -> None:
    if not issues:
        print(f"[PASS] {label}")
    else:
        print(f"[FAIL] {label}")
        for issue in issues:
            print(f"    - {issue}")


def main() -> None:
    harden_stdio()
    if len(sys.argv) < 2:
        print("Usage: python quant_model_graph.py {check|validate|export|repair}")
        raise SystemExit(1)
    cmd = sys.argv[1]

    if cmd == "check":
        ontology = load_ontology()
        asserted, inferred, combined = reason(ontology)
        print(f"Ontology graph: {len(asserted)} asserted triples, {len(inferred)} OWL-RL-inferred triples.")
        partition_ok = len(asserted) + len(inferred) == len(combined) and not (set(asserted) & set(inferred))
        print(f"[{'PASS' if partition_ok else 'FAIL'}] asserted/inferred form a clean partition")
        conforms, report = validate_shacl(asserted)
        print(f"[{'PASS' if conforms else 'FAIL'}] vocabulary-only graph is SHACL-valid (expected: no qf:QuantitativeModel individuals yet means trivially conformant, or all promoted models conform)")
        if not conforms:
            print(report)

    elif cmd == "validate":
        target = sys.argv[2] if len(sys.argv) > 2 else None
        drafts = load_drafts()
        models = [find_model(drafts, target)] if target else sorted(set(drafts.subjects(RDF.type, QF.QuantitativeModel)))
        for model_uri in models:
            if model_uri is None:
                print(f"No draft found matching {target!r}")
                continue
            check_graph = Graph()
            for t in load_ontology():
                check_graph.add(t)
            for t in extract_model_subgraph(drafts, model_uri):
                check_graph.add(t)
            conforms, report = validate_shacl(check_graph)
            issues = ([] if conforms else [report]) + validate_provenance(model_uri, check_graph)
            _print_issues(str(model_uri).rsplit("#", 1)[-1], issues)

    elif cmd == "export":
        path = export_view_json()
        print(f"Wrote {path}")

    elif cmd == "repair":
        print(json.dumps(repair_draft_vocabulary(), indent=2))

    else:
        print(f"Unknown command {cmd!r}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
