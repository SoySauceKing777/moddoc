"""The quant-model record: what a model record contains, and what makes one valid.

This module is the single source of truth for the schema.  Everything else -
the graph writer, the research agents, the retrieval engine, the workbench -
imports its field list, its value shapes and its validator from here, so there
is exactly one place where "what is a model record" is answered.

WHAT CHANGED, AND WHY IT MATTERS
--------------------------------
The previous schema carried fourteen fields, a trimmed external ontology, a closed
nine-CURIE instrument vocabulary and a set of OWL-RL classification axioms.
Four of those fields - model_family, numerical_method,
requires_exercise_convention, supports_early_exercise - existed mainly to feed
the axioms, and they were also the fields research most often failed to
establish: no journal article says "the BGM model belongs to the market-model
family" in those words.  The instrument vocabulary was worse than incomplete,
it was closed: a swaption, a cap, a CDS or a whole company had no admissible
value, so a real answer had to be discarded or rounded off to a neighbouring
class.

What remains is what the record is actually for: what a model IS, what it takes
in, what it emits, what it assumes, where it breaks, and who says so.

THE TWO RULES THAT SURVIVED THE CUT
-----------------------------------
1. A draft is allowed to be incomplete.  It is not allowed to LOOK complete.
   Every unpopulated field must be explicitly declared, either as
   ``not_determined`` (research could not establish it) or ``not_applicable``
   (it is meaningless for this kind of model).  Silence is the one state the
   validator refuses, because a silently missing field is indistinguishable
   from a researched one.

2. Nothing an agent says reaches the graph unshaped.  ``coerce_value`` accepts
   the shapes an agent plausibly returns and rejects everything else; it never
   parses prose into structure, because guessing where one parameter ends and
   the next begins is inventing data.
"""

from __future__ import annotations

import re
import unicodedata
import copy
import hashlib
import json
import uuid
from enum import Enum
from typing import Any, Iterable, Optional

from rdflib import Namespace, RDFS

QF = Namespace("http://learning.local/quantmodel#")
SKOS = Namespace("http://www.w3.org/2004/02/skos/core#")
DCT = Namespace("http://purl.org/dc/terms/")


class FieldStatus(str, Enum):
    """The explicit states a researched field can end in."""

    COMPLETE = "complete"
    NOT_APPLICABLE = "not_applicable"
    NOT_FOUND = "not_found"
    TEMPORARY_FAILURE = "temporary_failure"
    INVALID_EVIDENCE = "invalid_evidence"


# ---------------------------------------------------------------------------
# The fields.
# ---------------------------------------------------------------------------

# Identity.  These two can never be a declared gap: a record with no name and
# no definition is not an incomplete record, it is not a record.
IDENTITY_FIELDS = ("label", "definition")

# Fields whose value is a list of named things, each of which becomes a node.
LIST_FIELDS = (
    "instruments",
    "applicability",
    "equations",
    "methodology",
    "inputs",
    "outputs",
    "conventions",
    "calibration_parameters",
    "calibration_methodology",
    "assumptions",
    "limitations",
    "validation_specification",
)

CORE_FIELDS = IDENTITY_FIELDS + LIST_FIELDS + ("sources",)

# What a field agent is dispatched for.  Identity is established by the
# coordinator before any of these run, so it is not in the fan-out.
RESEARCH_FIELDS = LIST_FIELDS + ("sources",)

REVIEW_STATUSES = ("Draft", "NeedsReview", "Approved", "Deprecated")

# field -> the predicate linking a model to it.
FIELD_PREDICATES = {
    "label": RDFS.label,
    "definition": SKOS.definition,
    "instruments": QF.pricesInstrument,
    "equations": QF.hasEquation,
    "inputs": QF.hasInput,
    "outputs": QF.hasOutput,
    "calibration_parameters": QF.hasCalibrationParameter,
    "assumptions": QF.hasAssumption,
    "limitations": QF.hasLimitation,
    "sources": QF.hasSource,
}

# field -> the rdf:type its child nodes carry.
CHILD_CLASSES = {
    "instruments": QF.Instrument,
    "equations": QF.Equation,
    "inputs": QF.ModelInput,
    "outputs": QF.ModelOutput,
    "calibration_parameters": QF.CalibrationParameter,
    "assumptions": QF.Assumption,
    "limitations": QF.Limitation,
    "sources": QF.Evidence,
}

# field -> the infix in a per-model child URI, qf:<Model>_<Infix>_<LocalName>.
# Short and fixed so a URI stays readable and, more importantly, stable: the
# same record must always produce the same URIs or every rewrite churns the
# whole file.
CHILD_INFIX = {
    "equations": "Eq",
    "inputs": "In",
    "outputs": "Out",
    "calibration_parameters": "Cp",
    "assumptions": "As",
    "limitations": "Li",
    "sources": "Ev",
}

# Fields whose child nodes are SHARED between models rather than owned by one.
# This is what makes the graph a graph instead of a set of disconnected stars:
# two models that price equity options reach the same qf:Instrument node, so
# "which models price this?" is one hop rather than a scan.
SHARED_FIELDS = frozenset({"instruments"})

# Fields whose per-model child nodes ALSO link out to a shared concept node, so
# "which models calibrate a mean-reversion speed?" is one hop, while each
# model keeps its own definition of what that parameter means for it.
CONCEPT_LINKED_FIELDS = frozenset({"calibration_parameters", "inputs", "outputs"})

# Human-facing gloss for each field, shown in the workbench and used to frame
# the research question so the collector and the cross-examination judge the
# same proposition.
FIELD_GLOSS = {
    "label": "The canonical human-readable name of the model.",
    "definition": (
        "What the model is and what it does, in one or two sentences, "
        "distinguishing it from the wider family it belongs to."
    ),
    "instruments": (
        "The contracts, securities and products this model is normally applied "
        "to, worded as the sources word them - equity options, caps and floors, "
        "swaptions, credit default swaps, a whole company, a stock portfolio. "
        "Things that are priced or explained, never a use case or a computation "
        "such as a cost-of-capital estimate. Free text on purpose: the previous "
        "closed vocabulary could not name most of these."
    ),
    "equations": (
        "The governing mathematical equations of the model, as LaTeX where a "
        "cited page actually shows the formula."
    ),
    "inputs": (
        "What must be supplied to run the model - market data, curves, contract "
        "terms - as distinct from the parameters fitted to market data."
    ),
    "outputs": (
        "The quantities the model computes or prices for its user, as distinct "
        "from the parameters fitted to data on the way (those are calibration "
        "parameters) and from the inputs it was given."
    ),
    "calibration_parameters": (
        "The parameters FITTED to market data, as distinct from directly "
        "observed inputs (spot, strike, maturity) and from outputs."
    ),
    "assumptions": (
        "Preconditions the derivation relies on. An assumption is something "
        "that must be true for the model to be valid."
    ),
    "limitations": (
        "Documented weaknesses of this model specifically. A limitation is a "
        "consequence of, or a departure from, an assumption - not a generic "
        "caveat that would apply to any model."
    ),
    "sources": (
        "The original and foundational literature for the model: who published "
        "it, when, and where a reviewer can read it."
    ),
}

# What an agent must return for each field. Quoted into the research prompt
# verbatim, and enforced by coerce_value() - the prompt and the parser must
# describe the same shape or the agent is being graded on a contract it was
# never shown.
FIELD_VALUE_SHAPES = {
    "label":
        '"value" MUST be the exact human-readable model name as one JSON string.',
    "definition":
        '"value" MUST be one concise JSON string defining this exact model.',
    "instruments":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"EquityOption","label":"equity option"}]. '
        'Word each one as the cited pages word it and do NOT generalise to a '
        'broader product class the pages do not name. At most six.',
    "equations":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"ModelDynamics","label":"model dynamics",'
        '"definition":"one sentence","latex":"dS_t = \\\\mu S_t dt + \\\\sigma S_t dW_t"}]. '
        'If a cited page does not actually show the formula, omit "latex" and '
        'describe the equation in "definition" instead. Never invent notation.',
    "inputs":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"SpotPrice","label":"spot price","symbol":"S",'
        '"definition":"one sentence"}]. Do NOT return prose outside the array.',
    "outputs":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"OptionPrice","label":"option price","symbol":"C",'
        '"definition":"one sentence"}]. Do NOT return prose outside the array.',
    "calibration_parameters":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"MeanReversionSpeed","label":"mean reversion speed",'
        '"symbol":"kappa","definition":"one sentence"}]. '
        'Do NOT return prose outside the array.',
    "assumptions":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"NoArbitrage","label":"no arbitrage",'
        '"definition":"one sentence"}]. Do NOT return prose outside the array.',
    "limitations":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"ConstantVolatility","label":"assumes constant volatility",'
        '"definition":"one sentence"}]. Do NOT return prose outside the array.',
    "sources":
        '"value" MUST be a JSON array of objects: '
        '[{"title":"The Pricing of Options and Corporate Liabilities",'
        '"creators":"Fischer Black, Myron Scholes","year":1973,'
        '"url":"https://doi.org/10.1086/260062"}]. '
        'Only works you can actually cite a page for. At most five.',
}

# Every list item must be named this way. Item-level quorum counts items by
# local_name, so two overviews that call the same parameter "H" and "Hurst"
# count as two parameters and neither reaches quorum. Pinning the convention in
# the prompt makes the answers agree by construction; a matcher loose enough to
# merge H with Hurst also merges MeanReversionSpeed with MeanReversionLevel.
LOCAL_NAME_RULE = (
    ' Every "local_name" must be the full conventional English name of the item '
    'in PascalCase - HurstIndex, VolatilityOfVolatility, MeanReversionSpeed - '
    'never a single letter, a bare Greek symbol, or an abbreviation. "label" is '
    'that same name written normally ("volatility of volatility"). Put any '
    'mathematical notation in "symbol" instead - "symbol":"sigma", not '
    '"label":"sigma".'
)

MAX_ITEMS = {
    "instruments": 6,
    "equations": 6,
    "inputs": 12,
    "outputs": 8,
    "calibration_parameters": 10,
    "assumptions": 10,
    "limitations": 10,
    # This collection is also the evidence store for all eight field agents,
    # not just the short bibliography returned by the sources agent.
    "sources": 32,
}

# One catalogue drives research, forms, RDF and the card API. Model-specific
# requirements belong in these typed entries, not in separate field catalogues.
SCHEMA_VERSION = 2
CARD_DISPOSITIONS = ("complete", "partial", "not_determined", "not_applicable", "conflicted")
for _field, _class, _infix, _gloss in (
    ("applicability", "Applicability", "Ap", "Supported variants of THIS model, payoff/exercise characteristics and boundaries of use - markets, regions, frequencies, product types it is and is not valid for. A separately published extension is a different model, not a variant."),
    ("methodology", "MethodologyStep", "Step", "Ordered calculation steps. Reference canonical input, equation and output local_names; never executable code."),
    ("conventions", "Convention", "Cv", "Required conventions the inputs and outputs depend on: date, day-count, calendar, settlement, compounding and curve conventions for pricing models; data frequency, weighting, rebalancing, universe, lag and benchmark conventions for statistical or factor models. Do not guess defaults."),
    ("calibration_methodology", "CalibrationStep", "Cal", "How the calibration parameters are obtained from data: the fitting, estimation or inversion procedure, the market or historical data it requires, and its convergence or acceptance criteria. A regression or a closed-form inversion is a procedure and belongs here; explicitly inapplicable only when the model has no parameter fitted to data."),
    ("validation_specification", "ValidationSpecification", "Vs", "Comparable measures, benchmark requirements, invariants and acceptance-policy references. Never invent approved tolerances."),
):
    FIELD_GLOSS[_field] = _gloss
    FIELD_PREDICATES[_field] = QF["has" + _class]
    CHILD_CLASSES[_field] = QF[_class]
    CHILD_INFIX[_field] = _infix
    FIELD_VALUE_SHAPES[_field] = ('"value" MUST be an array of named objects with local_name, label, definition and evidence_refs. ' + _gloss)
    MAX_ITEMS[_field] = 100
FIELD_VALUE_SHAPES["methodology"] += ' Each step requires integer order and input_refs, equation_refs, output_refs arrays.'
FIELD_VALUE_SHAPES["calibration_methodology"] += ' Each step requires integer order.'
ORDERED_FIELDS = frozenset({"methodology", "calibration_methodology"})
FIELD_VALUE_SHAPES["inputs"] += ' Include data_type, shape, unit, role, constraints, required_when and evidence_refs where established.'
FIELD_VALUE_SHAPES["outputs"] += ' Include data_type, unit, currency, quotation_basis, sign_convention and evidence_refs where established.'
FIELD_VALUE_SHAPES["sources"] += ' Local evidence may instead use source_type PDF, document_sha256, page, table and document_path; never fabricate a URL.'
STRUCTURED_KEYS = frozenset({
    "data_type", "shape", "unit", "role", "constraints", "required_when",
    "currency", "quotation_basis", "sign_convention", "order", "input_refs",
    "equation_refs", "output_refs", "evidence_refs", "evidence_ref", "evidence",
    "supported_values", "required", "policy_ref", "benchmark_requirements",
    "invariant", "method", "convergence_criteria", "value_type",
})


def schema_contract() -> dict:
    return {"schema_version": SCHEMA_VERSION, "fields": list(CORE_FIELDS),
            "research_fields": list(RESEARCH_FIELDS), "gloss": dict(FIELD_GLOSS),
            "shapes": dict(FIELD_VALUE_SHAPES), "review_statuses": list(REVIEW_STATUSES),
            "dispositions": list(CARD_DISPOSITIONS)}


def card_fingerprint(record: dict) -> str:
    data = {f: record.get(f) for f in CORE_FIELDS}
    data.update({k: record.get(k) for k in ("field_status", "field_provenance", "review_status")})
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def migrate_card(record: dict) -> dict:
    """Non-destructive view migration; missing knowledge remains missing."""
    out = copy.deepcopy(record)
    uri = out.get("model_uri") or out.get("uri") or str(QF[local_name(out.get("label", "Unknown"))])
    out.update(model_uri=uri, card_id=out.get("card_id") or str(uuid.uuid5(uuid.NAMESPACE_URL, uri)),
               schema_version=SCHEMA_VERSION, revision=out.get("revision", 1))
    legacy = record.get("schema_version", 1) < SCHEMA_VERSION
    if legacy:
        out["legacy_review_status"] = out.get("review_status", "Draft")
        out["review_status"] = "Draft"
    statuses = out.setdefault("field_status", {})
    for field in CORE_FIELDS:
        out.setdefault(field, "" if field in IDENTITY_FIELDS else [])
        if field not in statuses:
            na = field in out.get("not_applicable", [])
            gap = field in out.get("not_determined", [])
            state = "not_applicable" if na else "partial" if gap and out[field] else "complete" if out[field] else "not_determined"
            stated = ((out.get("field_provenance") or {}).get(field) or {}).get("reason")
            statuses[field] = {"status": state, "reason": stated if stated and state != "complete" else "Carried forward from legacy evidence; new requirements not yet reviewed." if legacy else "" if state == "complete" else "Not yet established."}
    out["not_determined"] = [f for f, m in statuses.items() if m["status"] == "not_determined"]
    out["not_applicable"] = [f for f, m in statuses.items() if m["status"] == "not_applicable"]
    return out


def validate_card(record: dict, *, approval: bool = False) -> list[str]:
    """Strict boundary for v2 cards; no silent omission of structured data."""
    issues = []
    if record.get("schema_version") != SCHEMA_VERSION:
        issues.append("schema_version: expected 2")
    source_keys = {str(s.get(k)) for s in record.get("sources", []) for k in ("id", "uri", "url") if s.get(k)}
    # A page an overview cited is a page a reviewer can open.
    source_keys |= {str(u) for s in record.get("sources", []) for u in (s.get("cited_urls") or [])}
    for field in CORE_FIELDS:
        meta = record.get("field_status", {}).get(field, {})
        status = meta.get("status")
        value = record.get(field)
        if status not in CARD_DISPOSITIONS:
            issues.append(f"{field}: explicit disposition required")
        if status != "complete" and not meta.get("reason"):
            issues.append(f"{field}: explanation required")
        if status == "complete" and not value:
            issues.append(f"{field}: complete field has no value")
        if status in ("not_applicable", "not_determined") and value:
            issues.append(f"{field}: gap cannot carry a value")
        if approval and status not in ("complete", "not_applicable"):
            issues.append(f"{field}: unresolved field blocks approval")
        if field in IDENTITY_FIELDS:
            if not isinstance(value, str) or not value.strip():
                issues.append(f"{field}: required identity")
            continue
        if not isinstance(value, list):
            issues.append(f"{field}: expected array")
            continue
        names = set()
        orders = []
        for i, item in enumerate(value):
            path = f"{field}[{i}]"
            if not isinstance(item, dict):
                issues.append(f"{path}: expected object")
                continue
            key = item.get("id") or item.get("url") if field == "sources" else item.get("local_name")
            if not key or key in names:
                issues.append(f"{path}: missing or duplicate identifier")
            names.add(key)
            if field == "sources":
                if _coerce_source(item) is None:
                    issues.append(f"{path}: citable URL or document hash/page required")
                continue
            refs = item.get("evidence_refs") or item.get("evidence") or [item.get("evidence_ref")]
            if isinstance(refs, str): refs = [refs]
            refs = [r for r in refs if r]
            # A fresh record names field evidence by id (evidence_refs); one
            # read back from the graph names it by URI (evidence). Reading only
            # the first spelling flagged every shared-node field - instruments
            # - as evidence-less the moment the record was stored.
            provenance = record.get("field_provenance", {}).get(field, {})
            refs += list(provenance.get("evidence_refs") or []) + list(provenance.get("evidence") or [])
            if status == "complete" and not refs:
                issues.append(f"{path}: complete claim requires evidence")
            if any(ref not in source_keys for ref in refs):
                issues.append(f"{path}: unresolved evidence reference")
            if field in ("methodology", "calibration_methodology"):
                order = item.get("order")
                if type(order) is not int or order < 1:
                    issues.append(f"{path}: positive integer order required")
                else: orders.append(order)
            for ref_field, target in (("input_refs", "inputs"), ("equation_refs", "equations"), ("output_refs", "outputs")):
                known = {x.get("local_name") for x in record.get(target, [])}
                if any(x not in known for x in item.get(ref_field, [])):
                    issues.append(f"{path}.{ref_field}: unresolved reference")
        if len(orders) != len(set(orders)):
            issues.append(f"{field}: duplicate step order")
    return issues


# ---------------------------------------------------------------------------
# Text helpers. Shared by the graph writer (URI minting), the research
# consensus (item counting) and retrieval (name resolution) so that all three
# agree on when two strings name the same thing.
# ---------------------------------------------------------------------------

def ascii_fold(text: Any) -> str:
    """Strip accents, so Levy and Lévy are one identifier rather than two."""
    decomposed = unicodedata.normalize("NFKD", str(text))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def pascal(text: Any) -> str:
    """PascalCase a name without destroying casing already in it.

    str.title() lowercases every letter after the first of each word, so a
    correctly-cased "VolatilityFunctionParameters" was being written into the
    graph as qf:..._Volatilityfunctionparameters. Leaving any word that already
    carries an uppercase letter alone handles both directions.
    """
    words = re.findall(r"[A-Za-z0-9]+", ascii_fold(text))
    return "".join(
        word if any(ch.isupper() for ch in word) else word[:1].upper() + word[1:]
        for word in words
    )


_STOPWORDS = frozenset({
    "the", "a", "an", "of", "and", "or", "is", "are", "to", "for", "in", "on",
    "with", "that", "this", "it", "as", "by", "model", "models", "method",
    "pricing", "option", "options",
})


def tokens(text: Any) -> frozenset[str]:
    """Content words, for measuring how much two names overlap."""
    return frozenset(
        word for word in re.findall(r"[a-z0-9]+", ascii_fold(text).lower())
        if word not in _STOPWORDS and len(word) > 2
    )


def jaccard(left: Iterable[str], right: Iterable[str]) -> float:
    left, right = frozenset(left), frozenset(right)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


_SAFE_LOCAL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")


def _safe_local_name(candidate: str) -> str:
    # A name that starts with a digit - "2Y swap rate", "10Y yield", "3-factor
    # model" - is a real name in this domain, and refusing it silently dropped
    # the item (or, for a model label, raised at assembly after the research
    # had been paid for). It is prefixed rather than refused.
    if candidate and candidate[0].isdigit():
        candidate = "N" + candidate
    return candidate if _SAFE_LOCAL_NAME.fullmatch(candidate) else ""


def local_name(raw: Any, *, fallback: str = "") -> str:
    """A URI-safe local name, or "" if `raw` cannot honestly become one.

    Returning "" rather than raising is deliberate: one unusable item must cost
    that item, not the whole record.
    """
    # str(None) is "None", which passes every check and minted items literally
    # named None. Absence has to stay absence here.
    candidate = _safe_local_name(pascal(raw)[:64]) if raw is not None else ""
    if candidate:
        return candidate
    return _safe_local_name(pascal(fallback)[:64]) if fallback else ""


# ---------------------------------------------------------------------------
# Coercion. What an agent said -> what the graph may store, or nothing.
# ---------------------------------------------------------------------------

_MAX_TEXT = 2000
_MAX_DEFINITION = 1200


def _clean_text(value: Any, *, limit: int = _MAX_TEXT) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit].strip()


# A list item is a NAME. A sentence is not, and turning one into a node would
# mint qf:..._ASentenceNotAList and show a reviewer a parameter that is really
# a fragment of prose. Length alone is too weak a test: "spot price and strike"
# is short and is still two items badly joined, not one item.
# "the" is deliberately NOT a marker: "at the money strike" is a real name. The
# word cap carries that weight instead - five words is comfortably more than any
# term in this domain needs and comfortably fewer than a sentence.
_LOOKS_LIKE_PROSE = re.compile(r"[,;:.]|\b(?:and|or|which|that|with|must|should)\b",
                               re.IGNORECASE)
_MAX_NAME_WORDS = 5


def _is_name(text: str) -> bool:
    return (bool(text) and len(text) <= 120
            and len(text.split()) <= _MAX_NAME_WORDS
            and not _LOOKS_LIKE_PROSE.search(text))


# What an agent writes when it has nothing to list. Coerced as names these
# became list items - a run recorded a calibration step called NotApplicable,
# and three rounds saying "N/A" reached quorum on it as a fact - so a null-ish
# name is refused as an item here, and the research layer reads the same words
# as a not-applicable verdict instead (see model_research.run_overview).
_NULLISH = frozenset({
    "", "none", "null", "nil", "na", "n/a", "n.a", "not applicable",
    "notapplicable", "not-applicable", "inapplicable", "does not apply",
    "not relevant", "unknown", "not established", "not determined",
    "not specified", "unspecified", "not found", "nothing", "no", "tbd", "-",
})


def is_nullish(text: Any) -> bool:
    """Is this the absence of an answer written as if it were one?"""
    if text is None:
        return True
    words = " ".join(str(text).casefold().replace("_", " ").split())
    return words.strip(" .,;:!?()[]{}\"'") in _NULLISH


def nullish_value(value: Any) -> bool:
    """Is the WHOLE value a statement that there is nothing to list?

    A null value is "not established" and an empty list is no answer; neither
    is a verdict. A string saying "not applicable", or a list whose every item
    says so, is one.
    """
    def stated(text: Any) -> bool:
        # A blank is garbage, not a statement; only words make a verdict.
        return text is not None and str(text).strip() != "" and is_nullish(text)

    if isinstance(value, str):
        return stated(value)
    if isinstance(value, dict):
        value = [value]
    if isinstance(value, (list, tuple)) and value:
        return all(
            stated(one) if isinstance(one, str)
            else isinstance(one, dict) and stated(
                one.get("local_name") or one.get("name") or one.get("label")
                or one.get("value"))
            for one in value
        )
    return False


# The keys an agent wraps a list in when it ignores the contract. One round
# answering {"items": [...]} carried a complete, correct list and counted as
# no answer at all, because nothing unwrapped it.
_WRAPPER_KEYS = ("items", "values", "list", "entries", "results", "data")


def unwrap_value(field: str, value: Any) -> Any:
    """A list an agent wrapped in an object, unwrapped; anything else as is."""
    if not isinstance(value, dict) or field in IDENTITY_FIELDS:
        return value
    for key in (field, *_WRAPPER_KEYS):
        if isinstance(value.get(key), list):
            return value[key]
    lists = [inner for inner in value.values() if isinstance(inner, list)]
    if len(value) == 1 and len(lists) == 1:
        return lists[0]
    return value


def _as_order(value: Any) -> Optional[int]:
    """A step order as the positive integer the schema wants, or None.

    Agents write "1", 1.0 and true. Stored as written, a string order beside an
    integer one made the record unreadable: the item sort compared them and
    the whole workbench export died on one model's one step.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() and number >= 1 else None


def _coerce_item(field: str, item: Any) -> Optional[dict]:
    """One list entry -> {local_name, label, definition, ...}, or None.

    Accepts the object shape the prompt asks for and the bare string agents
    reach for by habit. Refuses prose, because a sentence is not a list item
    and splitting one into items would be inventing structure.
    """
    if isinstance(item, str):
        label = _clean_text(item, limit=200)
        if not _is_name(label) or is_nullish(label):
            return None
        name = local_name(label)
        return {"local_name": name, "label": label, "definition": ""} if name else None

    if not isinstance(item, dict):
        return None

    raw_name = next((item.get(key) for key in
                     ("local_name", "name", "symbol", "parameter", "label", "value")
                     if item.get(key) and not is_nullish(item.get(key))), None)
    label = _clean_text(item.get("label") or raw_name, limit=200)
    if is_nullish(label):
        label = _clean_text(raw_name, limit=200)
    name = local_name(raw_name, fallback=label)
    if not name or not label:
        return None

    out = {
        "local_name": name,
        "label": label,
        # Notation belongs in its own key. When it shared "label", a live run
        # wrote inputs whose labels were the single characters S, K, T, r, q
        # and a Greek sigma - correct, and unreadable in any listing.
        "symbol": _clean_text(item.get("symbol") or item.get("notation") or "",
                              limit=40),
        "definition": _clean_text(
            item.get("definition") or item.get("description") or "",
            limit=_MAX_DEFINITION,
        ),
    }
    # An agent that ignored the rule and answered "label":"S" still gets a
    # readable record: promote the notation and rebuild the label from the name.
    if len(out["label"]) <= 3 and len(name) > 3:
        out["symbol"] = out["symbol"] or out["label"]
        out["label"] = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).lower()
    if field == "equations":
        latex = item.get("latex")
        # A LaTeX string is only worth storing if it carries actual notation.
        # An agent that could not find the formula sometimes echoes the label,
        # and a "formula" with no operators in it is exactly that.
        out["latex"] = _clean_text(latex, limit=600) if isinstance(latex, str) else ""
        if out["latex"] and not re.search(r"[\\^_=+{}]", out["latex"]):
            out["latex"] = ""
    for key in STRUCTURED_KEYS:
        if key in item:
            out[key] = copy.deepcopy(item[key])
    if "order" in out:
        order = _as_order(out["order"])
        if order is None:
            del out["order"]
        else:
            out["order"] = order
    return out


_URL_RE = re.compile(r"^https?://", re.IGNORECASE)


def _coerce_source(item: Any) -> Optional[dict]:
    """One source entry -> a citable record, or None.

    A source with no URL is refused. The whole point of the review gate is that
    a human can go and check the claim, and a citation nobody can open is
    indistinguishable from one that does not exist.
    """
    if not isinstance(item, dict):
        return None
    url = _clean_text(item.get("url") or item.get("link"), limit=500)
    title = _clean_text(item.get("title"), limit=400)
    local_evidence = (item.get("source_type") in ("PDF", "Workbook")
                      and re.fullmatch(r"[a-fA-F0-9]{64}", str(item.get("document_sha256", "")))
                      and (item.get("page") or item.get("cell")))
    if not title or not (_URL_RE.match(url) or local_evidence):
        return None
    year = item.get("year")
    if isinstance(year, str) and year.strip().isdigit():
        year = int(year.strip())
    if not isinstance(year, int) or not (1500 <= year <= 2200):
        year = None
    creators = item.get("creators") or item.get("authors") or ""
    if isinstance(creators, (list, tuple)):
        creators = ", ".join(_clean_text(one, limit=120) for one in creators if one)
    result = {
        "id": _clean_text(item.get("id"), limit=64),
        "title": title,
        "creators": _clean_text(creators, limit=400),
        "year": year,
        "url": url,
        "source_type": _clean_text(item.get("source_type"), limit=60) or "WebSource",
        "source_role": _clean_text(item.get("source_role"), limit=40) or "unclassified",
        "claim_text": _clean_text(item.get("claim_text"), limit=4000),
        "retrieval_date": _clean_text(item.get("retrieval_date"), limit=20),
        "cited_urls": [
            u for u in (_clean_text(one, limit=500) for one in item.get("cited_urls") or [])
            if _URL_RE.match(u)
        ][:8],
        "citation_domains": sorted({
            _clean_text(one, limit=200).casefold()
            for one in item.get("citation_domains") or []
            if _clean_text(one, limit=200)
        })[:16],
    }
    for key in ("document_sha256", "document_path", "page", "page_end", "table", "cell", "sheet"):
        if key in item:
            result[key] = copy.deepcopy(item[key])
    return result


def coerce_value(field: str, value: Any) -> Any:
    """Normalise one field value into its canonical shape, or return None.

    None always means "this is not a usable value for this field" and must
    leave the field a declared gap. It never means "empty is fine".
    """
    if field not in CORE_FIELDS or value is None:
        return None

    if field in IDENTITY_FIELDS:
        text = _clean_text(value, limit=_MAX_DEFINITION if field == "definition" else 200)
        return text or None

    value = unwrap_value(field, value)
    if isinstance(value, (str, dict)):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return None

    coerce = _coerce_source if field == "sources" else (
        lambda item: _coerce_item(field, item)
    )
    seen: set[str] = set()
    out: list[dict] = []
    for item in value:
        coerced = coerce(item)
        if not coerced:
            continue
        key = (coerced.get("id") or coerced.get("url") or coerced.get("local_name") or "").casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(coerced)
    if len(out) > MAX_ITEMS.get(field, 100):
        raise ValueError(f"{field}: exceeds supported item count; split the request, nothing was saved")
    # Steps are ordered by the list the agent wrote. When any step arrived
    # without a usable order, the list position is the only order there is,
    # and numbering by it is reading the answer, not inventing one.
    if field in ORDERED_FIELDS and out and any("order" not in item for item in out):
        for index, item in enumerate(out, start=1):
            item["order"] = index
    return out or None


# ---------------------------------------------------------------------------
# Admission. The gate every researched packet passes before it can be written.
# ---------------------------------------------------------------------------

def admit_packet(packet: Any, field: str) -> dict:
    """Decide whether one research packet may be written, and in what shape.

    Replaces the old peer-review-only admission boundary. AI Overview consensus
    is the primary evidence path now, not a fallback, so the gate checks that
    the value has the right SHAPE and that at least one page was actually cited
    - not that the citation was peer reviewed. A reviewer decides authority;
    this function only decides legibility.

    Returns {"ok", "value", "sources", "issues"}. ``ok`` is False whenever the
    field must stay a declared gap.
    """
    issues: list[str] = []
    if field not in CORE_FIELDS:
        return {"ok": False, "value": None, "sources": [],
                "issues": [f"unknown_field:{field}"]}
    if not isinstance(packet, dict):
        return {"ok": False, "value": None, "sources": [],
                "issues": ["packet_not_an_object"]}

    claims = packet.get("claims") or []
    claim = next(
        (one for one in claims
         if isinstance(one, dict) and one.get("field") in (field, None)),
        None,
    )
    if claim is None:
        return {"ok": False, "value": None, "sources": [],
                "issues": [f"no_claim_for_field:{field}"]}

    try:
        value = coerce_value(field, claim.get("value"))
    except ValueError as exc:
        value = None
        issues.append(str(exc))
    if value is None:
        issues.append(f"value_failed_shape:{field}")

    sources = [
        source for source in (
            _coerce_source(one) for one in (packet.get("sources") or [])
            if isinstance(one, dict)
        ) if source
    ]
    if not sources:
        # No cited page means nothing a reviewer could ever check, which is
        # indistinguishable from the model answering out of memory.
        issues.append("no_citable_source")

    return {"ok": not issues, "value": value, "sources": sources, "issues": issues}


# ---------------------------------------------------------------------------
# Validation. The two-stage gate that decides Draft vs NeedsReview vs Approved.
# ---------------------------------------------------------------------------

def validate_record(record: Any, *, stage: str = "draft") -> list[str]:
    """Return the reasons `record` may not advance, or [] if it may.

    A draft is allowed to be incomplete. It is not allowed to look complete.

      stage="draft"     a field may be missing IF it is declared as a gap.
      stage="approval"  every core field must carry a value; a not_determined
                        gap now blocks, because approval is the claim that this
                        record is finished.

    ``not_applicable`` passes at BOTH stages. Some models price no contract and
    calibrate nothing; demanding a value there is asking for a fact that does
    not exist, which is how records used to acquire invented ones.
    """
    if stage not in ("draft", "approval"):
        raise ValueError(f"stage must be 'draft' or 'approval', not {stage!r}")
    if not isinstance(record, dict):
        return ["record_is_not_an_object"]

    issues: list[str] = []
    undetermined = set(record.get("not_determined") or ())
    inapplicable = set(record.get("not_applicable") or ())

    status = record.get("review_status")
    if status not in REVIEW_STATUSES:
        issues.append(
            f"review_status must be one of {', '.join(REVIEW_STATUSES)}, got {status!r}"
        )

    for field in sorted(undetermined & inapplicable):
        issues.append(
            f"{field}: declared both not_determined and not_applicable - "
            "these mean different things and cannot both be true"
        )
    for field in sorted((undetermined | inapplicable) - set(CORE_FIELDS)):
        issues.append(f"gap declared on unknown field {field!r}")

    for field in CORE_FIELDS:
        has_value = bool(record.get(field))
        declared = field in undetermined or field in inapplicable

        if field in IDENTITY_FIELDS and declared:
            issues.append(
                f"{field} cannot be a declared gap - a record with no {field} "
                "is not an incomplete record, it is not a record"
            )
            continue
        # ``sources`` serves two related purposes in the RDF shape: it holds
        # the foundational literature returned by the sources specialist, and
        # it holds the evidence pages attached by every other field
        # specialist.  A failed sources specialist can therefore leave an
        # honest ``not_determined`` marker alongside real evidence.  That is a
        # valid incomplete draft, but the marker must still block approval.
        if field == "sources" and has_value and field in undetermined:
            if stage == "approval":
                issues.append(
                    "sources: research could not establish the foundational "
                    "literature; resolve it before approval"
                )
            continue
        if has_value and declared:
            issues.append(
                f"{field}: carries a value AND is declared a gap - "
                "one of the two is wrong"
            )
            continue
        if has_value:
            continue
        if field in IDENTITY_FIELDS:
            issues.append(f"{field} is required")
        elif field == "sources":
            # Required at both stages. A record citing nothing cannot be
            # reviewed at all, so it must never reach NeedsReview.
            issues.append("sources: a record must cite at least one source")
        elif not declared:
            issues.append(
                f"{field} is missing and undeclared - mark it not_determined "
                "or not_applicable so the gap is visible"
            )
        elif field in undetermined and stage == "approval":
            issues.append(
                f"{field}: research could not establish this; resolve or mark it "
                "not_applicable before approval"
            )

    return issues
