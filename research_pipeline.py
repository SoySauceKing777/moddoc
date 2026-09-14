"""Typed, deterministic research-record assembly.

The live agents in :mod:`quant_model_agent` are evidence collectors.  They are
allowed to discover papers and extract claims, but they are deliberately *not*
allowed to decide whether malformed bibliography is acceptable or to assemble
the final record.  Those are reproducible data-engineering operations and live
here instead.

This module has no SDK, network, RDF, or project-file dependency.  Keeping the
boundary pure makes fault-injection tests cheap and lets a cached evidence packet
be revalidated when the schema changes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from enum import Enum
import hashlib
import re
import unicodedata
from typing import Any, Iterable, Mapping, Optional
from urllib.parse import urlsplit, urlunsplit


class FieldStatus(str, Enum):
    """The explicit states a researched field can have."""

    COMPLETE = "complete"
    NOT_APPLICABLE = "not_applicable"
    NOT_FOUND = "not_found"
    TEMPORARY_FAILURE = "temporary_failure"
    INVALID_EVIDENCE = "invalid_evidence"


class ResearchStatus(str, Enum):
    """Typed terminal states for the live research pipeline."""

    RECORD_READY = "record_ready"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    VALIDATION_FAILED = "validation_failed"
    INTERNAL_ERROR = "internal_error"


@dataclass(frozen=True)
class SourceIssue:
    source_id: str
    field: str
    reason: str
    role: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class DroppedClaim:
    role: str
    field: str
    evidence_ref: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass
class SourceAdmission:
    packets: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    source_issues: list[SourceIssue] = field(default_factory=list)
    dropped_claims: list[DroppedClaim] = field(default_factory=list)
    sources_before: int = 0
    claims_before: int = 0


@dataclass
class CompilationResult:
    record: Optional[dict[str, Any]]
    errors: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ResearchOutcome:
    status: ResearchStatus
    stage: str
    message: str
    retryable: bool = False
    record: Optional[dict[str, Any]] = None
    errors: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status is ResearchStatus.RECORD_READY and self.record is not None

    def public_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "stage": self.stage,
            "message": self.message,
            "retryable": self.retryable,
            "errors": self.errors,
            "warnings": self.warnings,
            "coverage": self.coverage,
        }


CANONICAL_FIELDS = frozenset({
    "label",
    "definition",
    "model_family",
    "sources",
    "inputs",
    "outputs",
    "assumptions",
    "equations",
    "limitations",
    "numerical_method",
    "requires_exercise_convention",
    "supports_early_exercise",
    "calibration_parameters",
    "applies_to",
})

CORE_RECORD_FIELDS = frozenset({
    "label", "definition", "sources", "inputs", "outputs", "assumptions", "equations",
})

ENRICHABLE_FIELDS = frozenset({
    "model_family", "numerical_method", "limitations",
    "requires_exercise_convention", "supports_early_exercise",
    "calibration_parameters", "applies_to",
})

REQUIRED_SOURCE_FIELDS = (
    "id", "title", "creators", "year", "url", "claim_text", "source_role",
)

SOURCE_ROLES = frozenset({
    "original", "foundational", "extension", "validation",
    "implementation", "secondary", "discovery", "unclassified",
})

# The local instrument vocabulary qf:appliesTo is allowed to point at, most
# specific class first.  Every entry is a real FIBO class that
# fibo_ontology.ttl actually declares beneath fibo-fbc-fi-fi:FinancialInstrument;
# tests/test_research_architecture.py re-derives this tuple from that profile so
# the two cannot drift apart.
#
# The exact-link list remains closed on purpose.  The CURIE resolver behind qf:appliesTo validates the
# PREFIX and nothing else, so an unconstrained field would happily mint a
# plausible-looking class URI - fibo-der-drc-opt:BarrierOption reads perfectly
# and exists nowhere - and the graph would carry a dangling FIBO reference that
# no reasoner or query could ever resolve.  A model whose instrument this list
# cannot name (a swaption, a cap, a credit default swap, a whole company) is
# should be preserved as qf:appliesToText rather than rounded off to the nearest
# available class or left as an unexplained gap.
INSTRUMENT_CLASS_CURIES: tuple[str, ...] = (
    "fibo-der-drc-opt:EquityOption",
    "fibo-der-drc-opt:VanillaOption",
    "fibo-fbc-fi-fi:Option",
    "fibo-der-rtd-irswp:FixedFloatInterestRateSwap",
    "fibo-der-rtd-irswp:InterestRateSwap",
    "fibo-der-drc-swp:RatesSwap",
    "fibo-der-drc-swp:Swap",
    "fibo-fbc-fi-fi:DerivativeInstrument",
    "fibo-fbc-fi-fi:FinancialInstrument",
)

_INSTRUMENT_CURIE_RANK = {
    curie: index for index, curie in enumerate(INSTRUMENT_CLASS_CURIES)
}

_INSTRUMENT_ALIASES = {
    "equityindexoption": "fibo-der-drc-opt:EquityOption",
    "equityoptions": "fibo-der-drc-opt:EquityOption",
    "stockoption": "fibo-der-drc-opt:EquityOption",
    "stockoptions": "fibo-der-drc-opt:EquityOption",
    "europeanoption": "fibo-der-drc-opt:VanillaOption",
    "europeanoptions": "fibo-der-drc-opt:VanillaOption",
    "americanoption": "fibo-der-drc-opt:VanillaOption",
    "americanoptions": "fibo-der-drc-opt:VanillaOption",
    "plainvanillaoption": "fibo-der-drc-opt:VanillaOption",
    "vanillaoptions": "fibo-der-drc-opt:VanillaOption",
    "vanillacall": "fibo-der-drc-opt:VanillaOption",
    "vanillaput": "fibo-der-drc-opt:VanillaOption",
    "calloption": "fibo-der-drc-opt:VanillaOption",
    "putoption": "fibo-der-drc-opt:VanillaOption",
    "options": "fibo-fbc-fi-fi:Option",
    "optioncontract": "fibo-fbc-fi-fi:Option",
    "fixedfloatswap": "fibo-der-rtd-irswp:FixedFloatInterestRateSwap",
    "fixedforfloatinginterestrateswap": "fibo-der-rtd-irswp:FixedFloatInterestRateSwap",
    "vanillainterestrateswap": "fibo-der-rtd-irswp:InterestRateSwap",
    "interestrateswaps": "fibo-der-rtd-irswp:InterestRateSwap",
    "irswap": "fibo-der-rtd-irswp:InterestRateSwap",
    "ratesswaps": "fibo-der-drc-swp:RatesSwap",
    "swaps": "fibo-der-drc-swp:Swap",
    "swapcontract": "fibo-der-drc-swp:Swap",
    "derivative": "fibo-fbc-fi-fi:DerivativeInstrument",
    "derivatives": "fibo-fbc-fi-fi:DerivativeInstrument",
    "derivativecontract": "fibo-fbc-fi-fi:DerivativeInstrument",
    "derivativesecurity": "fibo-fbc-fi-fi:DerivativeInstrument",
    "financialinstruments": "fibo-fbc-fi-fi:FinancialInstrument",
    "instrument": "fibo-fbc-fi-fi:FinancialInstrument",
}


def normalise_instrument(value: Any) -> Optional[str]:
    """Map one permitted answer onto a FIBO instrument-class CURIE, or reject.

    Rejection is the useful half.  Anything this returns None for is a class
    the teaching profile does not declare, and writing it would put an
    unresolvable FIBO URI into the graph.
    """
    raw = _text(value)
    if raw in _INSTRUMENT_CURIE_RANK:
        return raw
    key = re.sub(r"[^a-z0-9]+", "", raw.lower())
    if not key:
        return None
    for curie in INSTRUMENT_CLASS_CURIES:
        if key == curie.split(":", 1)[1].lower():
            return curie
    return _INSTRUMENT_ALIASES.get(key)


def normalise_instruments(values: Any) -> list[str]:
    """Reduce a claim value to the admissible CURIEs it names, most specific first.

    Accepts the array the value shape asks for, a bare string, and the
    ``{"local_name": ...}`` object shape agents reach for by habit because
    every other list-valued field in the schema uses it.
    """
    if values is None:
        return []
    if isinstance(values, (str, Mapping)):
        values = [values]
    if not isinstance(values, Iterable):
        return []
    found: set[str] = set()
    for item in values:
        if isinstance(item, (list, tuple, set)):
            found.update(normalise_instruments(item))
            continue
        if isinstance(item, Mapping):
            item = (item.get("value") or item.get("curie")
                    or item.get("local_name") or item.get("label"))
        curie = normalise_instrument(item)
        if curie:
            found.add(curie)
    return sorted(found, key=_INSTRUMENT_CURIE_RANK.__getitem__)


_SOURCE_ROLE_ALIASES = {
    "originalpaper": "original",
    "originalpublication": "original",
    "originalresearch": "original",
    "primarysource": "original",
    "foundationalpaper": "foundational",
    "foundationalsource": "foundational",
    "laterextension": "extension",
    "extensionpaper": "extension",
    "empiricalvalidation": "validation",
    "validationevidence": "validation",
    "implementationsource": "implementation",
    "officialimplementation": "implementation",
    "secondarysource": "secondary",
    "review": "secondary",
    "discoverysource": "discovery",
    "aidecovery": "discovery",
    "aioverview": "discovery",
    "browserai": "discovery",
    "unknown": "unclassified",
    "notdetermined": "unclassified",
}

_PEER_REVIEWED_TYPES = {
    "peerreviewedpaper",
    "peerreviewedjournalarticle",
    "journalarticle",
}
_AI_OVERVIEW_TYPES = {"aioverview", "aianswer", "browserai", "browseroverview"}
_NON_PEER_REVIEWED_MARKERS = (
    "arxiv", "ssrn", "working paper", "working-paper", "preprint",
    "thesis", "dissertation",
    "conference proceedings", "conference series",
)

# Scholarly books and chapters in edited academic volumes are authoritative,
# and for whole classes of model they are the ONLY literature: a leveraged
# buyout run found fifteen sources and every one was refused for being a book
# chapter, leaving the record one field short of compiling. Admitted under
# their own type rather than as journal articles, so a reviewer still sees
# which is which.
_ACADEMIC_BOOK_TYPES = {
    "academicbook", "book", "bookchapter", "textbook", "monograph",
    "editedvolume", "chapter", "scholarlybook",
}
# Searched against title AND venue: a chapter announces itself in either.
_BOOK_SHAPE_PATTERNS = (
    r"\bchapter\s+(?:\d+|[ivxlcdm]+)\b",
    r"\bchapter\s+in\b",
    r"\bhandbook\b",
)
# Searched against the VENUE only. "Limit order book" is everywhere in quant
# titles, so a bare "book" in a title says nothing about the publication.
_BOOK_VENUE_PATTERN = re.compile(r"\bbook\b|\bpress\b|\bspringer\b|\bwiley\b|\belsevier\b")
_GENERIC_TARGET_TOKENS = {
    "model", "models", "pricing", "price", "option", "options", "risk",
    "stochastic", "volatility", "diffusion", "simulation", "method",
    "framework", "interest", "rate", "rates", "term", "structure", "market",
}
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")
_DOI_PATTERN = re.compile(r"10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.IGNORECASE)


def _text(value: Any) -> str:
    if isinstance(value, (list, tuple, set)):
        return ", ".join(str(item).strip() for item in value if str(item).strip())
    return "" if value is None else str(value).strip()


def _normalise_doi(value: Any) -> str:
    doi = _text(value).lower()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi)
    doi = re.sub(r"^doi:\s*", "", doi)
    return doi.rstrip("/., ")


def _extract_doi(*values: Any) -> str:
    for value in values:
        match = _DOI_PATTERN.search(_text(value))
        if match:
            return _normalise_doi(match.group(0))
    return ""


def _normalise_url(value: Any) -> str:
    raw = _text(value)
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return raw
    # Fragments and analytics query strings do not identify a different paper.
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "", ""))


def _source_type(value, *, title="", venue="") -> str:
    """Canonical source type, read off the citation as well as the label.

    Agents label inconsistently, and the gate used to reward the inaccurate
    ones: two Elsevier chapters were admitted to the discounted cash flow
    record as "PeerReviewedPaper" while the honestly-labelled leveraged
    buyout chapters were refused. The bibliographic shape decides, so the
    same kind of source gets the same type however it was described.
    """
    raw = re.sub(r"[^a-z]+", "", _text(value).lower())
    if raw in _ACADEMIC_BOOK_TYPES:
        return "AcademicBook"
    haystack = " ".join((_text(title).lower(), _text(venue).lower()))
    if any(re.search(pattern, haystack) for pattern in _BOOK_SHAPE_PATTERNS):
        return "AcademicBook"
    if _BOOK_VENUE_PATTERN.search(_text(venue).lower()):
        return "AcademicBook"
    if raw in _PEER_REVIEWED_TYPES:
        return "PeerReviewedPaper"
    if raw in _AI_OVERVIEW_TYPES:
        return "AIOverview"
    return _text(value)


def normalise_source_role(value: Any) -> str:
    """Return a closed source-role value without guessing from a title.

    Missing or unfamiliar roles become ``unclassified``. That state is valid
    for a draft and deliberately blocks approval through SHACL; silently
    calling every peer-reviewed paper "original" would be much worse.
    """
    raw = _text(value).lower().strip()
    if raw in SOURCE_ROLES:
        return raw
    key = re.sub(r"[^a-z]+", "", raw)
    return _SOURCE_ROLE_ALIASES.get(key, "unclassified")


def normalise_source(
    source: Mapping[str, Any],
    *,
    retrieval_date: Optional[str] = None,
    assume_peer_reviewed: bool = False,
) -> dict[str, Any]:
    """Normalise representation without inventing bibliographic facts."""

    out = dict(source)
    aliases = {
        "venue": ("venue", "journal", "container_title", "publication"),
        "creators": ("creators", "authors", "author"),
        "url": ("url", "source_url", "link"),
        "claim_text": ("claim_text", "supported_claim", "supports_claim"),
    }
    for target, names in aliases.items():
        if not out.get(target):
            for name in names:
                if out.get(name):
                    out[target] = out[name]
                    break

    for key in ("id", "title", "creators", "venue", "pages", "claim_text"):
        out[key] = _text(out.get(key))
    out["doi"] = _normalise_doi(out.get("doi")) or _extract_doi(
        out.get("url"), out.get("claim_text"),
    )
    out["url"] = _normalise_url(out.get("url"))
    if not out["url"] and out["doi"]:
        out["url"] = f"https://doi.org/{out['doi']}"
    if not out["id"]:
        identity = out["doi"] or out["url"] or f"{out['title']}|{out.get('year', '')}"
        if identity.strip("|"):
            out["id"] = "source-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
    out["year"] = _text(out.get("year"))
    out["retrieval_date"] = _text(out.get("retrieval_date")) or retrieval_date or date.today().isoformat()
    out["source_type"] = _source_type(
        out.get("source_type"), title=out.get("title"), venue=out.get("venue"),
    )
    out["source_role"] = normalise_source_role(out.get("source_role"))
    if not out["source_type"] and assume_peer_reviewed:
        # Compatibility for hand-reviewed repository fixtures. Live admission
        # never sets this flag and therefore cannot promote an unknown source.
        out["source_type"] = "PeerReviewedPaper"
    return out


def source_issues(
    source: Mapping[str, Any],
    *,
    role: str = "",
    peer_reviewed_only: bool = True,
) -> list[SourceIssue]:
    source_id = _text(source.get("id")) or "<unknown>"
    issues: list[SourceIssue] = []
    source_type_key = re.sub(r"[^a-z]+", "", _text(source.get("source_type")).lower())
    required_fields = tuple(
        name for name in REQUIRED_SOURCE_FIELDS
        if not (name == "year" and source_type_key in _AI_OVERVIEW_TYPES)
    )
    for name in required_fields:
        if not _text(source.get(name)):
            issues.append(SourceIssue(source_id, name, "missing", role))
    year = _text(source.get("year"))
    if year and not re.fullmatch(r"(?:18|19|20|21)\d{2}", year):
        issues.append(SourceIssue(source_id, "year", "invalid_year", role))
    url = _text(source.get("url"))
    if url and not re.match(r"^https?://[^\s]+$", url, re.IGNORECASE):
        issues.append(SourceIssue(source_id, "url", "invalid_url", role))

    if peer_reviewed_only:
        source_type = re.sub(r"[^a-z]+", "", _text(source.get("source_type")).lower())
        if source_type not in _PEER_REVIEWED_TYPES | _ACADEMIC_BOOK_TYPES | _AI_OVERVIEW_TYPES:
            issues.append(SourceIssue(source_id, "source_type", "peer_review_not_verified", role))
        publication_text = " ".join(
            _text(source.get(key)).lower() for key in ("title", "venue", "source_type")
        )
        marker = next((item for item in _NON_PEER_REVIEWED_MARKERS if item in publication_text), None)
        # A book-shaped citation is no longer a rejection: _source_type gives
        # it qf:AcademicBook, so it is admitted under its own type instead of
        # being refused or smuggled in as a journal article.
        if marker:
            issues.append(SourceIssue(source_id, "source_type", f"excluded_publication:{marker}", role))
    return issues


def _canonical_source_keys(source: Mapping[str, Any]) -> tuple[str, ...]:
    """Return every stable identity available for cross-provider deduplication."""
    doi = _normalise_doi(source.get("doi"))
    if not doi:
        url = _normalise_url(source.get("url"))
        match = re.search(r"doi\.org/(10\.[^?#]+)", url, re.IGNORECASE)
        doi = _normalise_doi(match.group(1)) if match else ""
    keys: list[str] = []
    if doi:
        keys.append(f"doi:{doi}")
    url = _normalise_url(source.get("url"))
    if url:
        keys.append(f"url:{url.lower()}")
    title = re.sub(r"[^a-z0-9]+", " ", _text(source.get("title")).lower()).strip()
    if title:
        keys.append(f"title:{title}|{_text(source.get('year'))}")
        # Providers disagree surprisingly often about whether ``year`` means
        # online-first or print publication.  The rBergomi original appeared
        # once as 2015 and once as 2016, so the year-qualified key retained the
        # same paper twice.  An exact *long* normalized title is strong enough
        # to bridge that metadata discrepancy; keeping the threshold avoids
        # merging distinct papers with generic titles such as "Calibration".
        if len(title) >= 24:
            keys.append(f"title-only:{title}")
    return tuple(dict.fromkeys(keys))


def canonical_source_key(source: Mapping[str, Any]) -> str:
    keys = _canonical_source_keys(source)
    return keys[0] if keys else "source:unknown"


def source_supports_target(source: Mapping[str, Any], target_name: str) -> bool:
    """Require a distinctive target token in the citation or supported claim."""
    target_tokens = {
        token.lower() for token in _ascii_words(target_name)
    } - _GENERIC_TARGET_TOKENS
    if not target_tokens:
        # There is no distinctive token with which code could perform a safe
        # comparison. Leave this ambiguous case to the later identity gate;
        # rejecting every source here would turn generic test/model labels into
        # certain false negatives.
        return True
    source_text = " ".join(
        _text(source.get(field))
        for field in ("title", "creators", "claim_text")
    )
    source_tokens = {token.lower() for token in _ascii_words(source_text)}
    return bool(target_tokens & source_tokens)


# Bermudan belongs here on the definition: a Bermudan claim is exercisable on
# dates BEFORE maturity, which is early exercise, and pricing one needs the
# same optimal-stopping step. Leaving it out was not a stricter guardrail, it
# was a blind spot - the BGM/LIBOR Market Model returned not_found four times
# because its canonical early-exercise application is the Bermudan swaption.
# _EXERCISE_CONVENTION_MENTIONS already declares a "bermudan" category, but
# that branch is unreachable: its key comes from the claimed VALUE, and the
# field contract admits only the European and American CURIEs.
_EARLY_EXERCISE_SUBJECT = (
    r"(?:early[- ]exercise|bermudan(?:[- ]style)?"
    r"|american(?:[- ]style)?(?:\s+(?:option|options|exercise))?)"
)
_EARLY_EXERCISE_NEGATIVE = (
    rf"\b(?:does|do|did)\s+not\s+(?:support|handle|price|value|allow|permit)\b[^.;:]{{0,120}}"
    rf"{_EARLY_EXERCISE_SUBJECT}",
    rf"\b(?:cannot|can't|unable\s+to)\s+(?:support|handle|price|value|allow|permit)\b[^.;:]{{0,120}}"
    rf"{_EARLY_EXERCISE_SUBJECT}",
    rf"\b(?:no\s+support\s+for|excludes?)\s+{_EARLY_EXERCISE_SUBJECT}",
    r"\b(?:base\s+)?(?:model|method|formula|algorithm)\s+(?:is\s+)?"
    r"(?:limited|restricted)\s+to\s+european(?:[- ]style)?(?:\s+options?)?",
    r"\bsupports?\s+only\s+european(?:[- ]style)?(?:\s+options?)?",
)
_EARLY_EXERCISE_POSITIVE = (
    rf"\b(?:supports?|handles?|prices?|values?|allows?|permits?)\b[^.;:]{{0,120}}"
    rf"{_EARLY_EXERCISE_SUBJECT}",
    rf"\b(?:applicable|applied)\s+to\s+{_EARLY_EXERCISE_SUBJECT}",
    r"\b(?:includes?|uses?|solves?)\b[^.;:]{0,120}"
    r"(?:early[- ]exercise\s+premium|free\s+boundary|optimal[- ]stopping)",
)


def early_exercise_evidence_is_explicit(value: Any,
                                        source: Mapping[str, Any]) -> bool:
    """Whether one source explicitly supports an early-exercise Boolean.

    A paper pricing European options, or saying that American exercise was not
    considered, does *not* establish that the mathematical model cannot support
    it.  This guard therefore accepts ``False`` only for an explicit inability
    or base-method restriction, and ``True`` only for an explicit capability.
    Ambiguous evidence becomes a declared research gap instead of a fabricated
    Boolean.
    """
    if not isinstance(value, bool):
        return False
    text = " ".join(
        _text(source.get(field))
        for field in ("title", "claim_text")
    ).lower()
    negative = any(re.search(pattern, text) for pattern in _EARLY_EXERCISE_NEGATIVE)
    positive = any(re.search(pattern, text) for pattern in _EARLY_EXERCISE_POSITIVE)
    return (positive and not negative) if value else negative


_EXERCISE_CONVENTION_MENTIONS = {
    "european": (
        r"\beuropean(?:[- ]style)?\s+(?:option|options|claim|claims|exercise|"
        r"vanilla|call|put|payoff)",
        r"\bexercis\w*\s+(?:only\s+)?at\s+(?:expiry|expiration|maturity)\b",
    ),
    "american": (
        r"\bamerican(?:[- ]style)?\s+(?:option|options|claim|claims|exercise)",
        r"\bearly[- ]exercise\b",
        r"\boptimal[- ]stopping\b",
        r"\bfree\s+boundary\b",
    ),
    "bermudan": (
        r"\bbermudan(?:[- ]style)?\b",
    ),
}


def exercise_convention_evidence_is_explicit(value: Any,
                                             source: Mapping[str, Any]) -> bool:
    """Whether one source actually places the model under a stated convention.

    Motivating failure: a Discounted Cash Flow draft was written asserting
    ``requiresExerciseConvention EuropeanExerciseConvention``. DCF is not an
    option model and has no exercise convention at all, and the record's own
    cited source says valuing options requires techniques other than the DCF
    formula. ``supports_early_exercise`` was correctly left undetermined on
    the same record, because that field had a gate and this one did not.

    The two fields describe the same thing from opposite ends, so they read
    the same evidence. A source supports EUROPEAN either by naming
    European-style claims or by stating the documented inability to handle
    early exercise; it supports AMERICAN only by an explicit capability, and
    never from a sentence that denies one. Merely discussing the model, or
    naming options in order to rule them out, supports neither.
    """
    if not isinstance(value, str):
        return False
    key = next(
        (name for name in _EXERCISE_CONVENTION_MENTIONS if name in value.lower()),
        None,
    )
    if key is None:
        return False
    text = " ".join(
        _text(source.get(field))
        for field in ("title", "claim_text")
    ).lower()
    mentions = any(
        re.search(pattern, text) for pattern in _EXERCISE_CONVENTION_MENTIONS[key]
    )
    # Reuse the early-exercise reading so the pair cannot drift apart.
    denies_early = any(re.search(p, text) for p in _EARLY_EXERCISE_NEGATIVE)
    allows_early = any(re.search(p, text) for p in _EARLY_EXERCISE_POSITIVE)
    if key == "european":
        return mentions or denies_early
    if key == "american":
        return (mentions or allows_early) and not denies_early
    return mentions and not denies_early


# qf:PricingModel is defined in the ontology as "a quantitative model whose
# primary output is a theoretical value (price) for a financial instrument".
# Every compiled record used to assert it unconditionally, so a discrete-time
# survival model whose outputs are hazard probabilities, a survival function
# and regression coefficients was typed a pricing model - false by the
# ontology's own definition, and the first line of its rendered record.
#
# qf:QuantitativeModel is the honest floor and the builder always asserts it,
# so declining to add qf:PricingModel leaves a true, still-valid record rather
# than a gap.
_PRICE_OUTPUT = re.compile(
    r"\b(?:pric\w+|valuation|premium|yield|"
    r"(?:fair|present|intrinsic|theoretical|net\s+asset|option|market)"
    r"\s+value)\b",
    re.IGNORECASE,
)


# An enterprise/investor value is not a traded contract's price. Checked
# BEFORE the broader price test, which reads "value" generously and would
# otherwise claim a discounted-cash-flow record for qf:PricingModel.
_VALUATION_OUTPUT = re.compile(
    r"\b(?:intrinsic\s+value|enterprise\s+value|equity\s+value|firm\s+value|"
    r"terminal\s+value|continuing\s+value|net\s+present\s+value|npv|"
    r"internal\s+rate\s+of\s+return|irr|money\s+multiple|cost\s+of\s+capital)\b",
    re.IGNORECASE,
)
# A traded contract, decided first: an option-pricing record that happens to
# mention cost of capital is still a pricing model.
_INSTRUMENT_PRICE_OUTPUT = re.compile(
    r"\b(?:option\s+price|option\s+value|bond\s+price|derivative\s+value|"
    r"implied\s+volatilit\w+|volatility\s+surface|futures\s+price|premium)\b",
    re.IGNORECASE,
)


def classify_model_type(definition, outputs) -> str:
    """The qf: class this record's OUTPUTS earn it.

    Ordered most specific first. A record that names no price, no valuation
    and no risk measure is a model estimated from data.
    """
    haystack = " ".join(_field_texts(outputs))
    if _INSTRUMENT_PRICE_OUTPUT.search(haystack):
        return "PricingModel"
    if _VALUATION_OUTPUT.search(haystack):
        return "ValuationModel"
    if prices_a_financial_instrument(definition, outputs):
        return "PricingModel"
    return "StatisticalModel"


def prices_a_financial_instrument(definition: Any, outputs: Any) -> bool:
    """Whether this record's OUTPUTS say it produces a price.

    The class turns on what the model produces, so the decision is read off
    the compiled outputs, not the definition and never the model's name. A
    definition is prose about the model and readily says "pricing" for a model
    that prices nothing - every real pricing model in this graph names a price
    or a value in an output, and the survival model names none.

    The definition is consulted only when a record has no outputs at all,
    where there is nothing better to read.
    """
    parts: list[str] = []
    for output in outputs or ():
        if isinstance(output, Mapping):
            parts.append(_text(output.get("label")))
            parts.append(_text(output.get("definition")))
        else:
            parts.append(_text(output))
    haystack = " ".join(part for part in parts if part)
    if not haystack:
        haystack = _text(definition)
    return bool(_PRICE_OUTPUT.search(haystack))


# Exercise semantics apply to a model that prices something exercisable. Read
# off the record's INPUTS, OUTPUTS, EQUATIONS and instruments - never the
# definition, which is prose and names options in order to rule them out (the
# Discounted Cash Flow definition does exactly that).
_EXERCISABLE_CONTENT = re.compile(
    r"\b(?:option|options|optionality|exercis\w+|call|put|strike|swaption|"
    r"caplet|floorlet|contingent\s+claim|payoff|moneyness|smile|skew)\b",
    re.IGNORECASE,
)


def _field_texts(items: Any) -> list:
    out = []
    for item in items or ():
        if isinstance(item, Mapping):
            out.append(_text(item.get("label")))
            out.append(_text(item.get("definition")))
            out.append(_text(item.get("description")))
        else:
            out.append(_text(item))
    return [value for value in out if value]


def prices_exercisable_claims(record: Mapping[str, Any]) -> bool:
    """Whether exercise convention and early exercise mean anything here.

    Verified against every model in this repository's graph: all fifteen
    option-pricing records match and the discounted-cash-flow and discrete
    hazard records do not.
    """
    parts: list = []
    for field in ("inputs", "outputs", "equations"):
        parts.extend(_field_texts(record.get(field)))
    parts.extend(
        re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", _text(value).rsplit(":", 1)[-1])
        for value in record.get("applies_to") or ()
    )
    return bool(_EXERCISABLE_CONTENT.search(" ".join(part for part in parts if part)))


def canonical_claim_field(role: str, field_name: Any) -> Optional[str]:
    """Map role-local labels onto the downstream record vocabulary."""

    raw = _text(field_name)
    key = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")
    if key in CANONICAL_FIELDS:
        return key
    if role == "identity":
        if key in {"model_name", "name", "model_identity"}:
            return "label"
        if "family" in key:
            return "model_family"
        return None
    if role in {"mechanics", "theory"}:
        if "instrument" in key or "applies" in key:
            return "applies_to"
        if "definition" in key:
            return "definition"
        if "equation" in key or "dynamics" in key or "stochastic_process" in key:
            return "equations"
        if "assumption" in key:
            return "assumptions"
        if "input" in key:
            return "inputs"
        if "output" in key:
            return "outputs"
        if "family" in key:
            return "model_family"
    if role == "interface":
        if "input" in key:
            return "inputs"
        if "output" in key:
            return "outputs"
    if role == "method":
        if "instrument" in key or "applies" in key or "underlying_contract" in key:
            return "applies_to"
        if "early_exercise" in key or "supports_early" in key:
            return "supports_early_exercise"
        if "exercise" in key:
            return "requires_exercise_convention"
        if "method" in key or "implementation" in key:
            return "numerical_method"
    if role == "calibration":
        if "parameter" in key and "method" not in key:
            return "calibration_parameters"
        return None
    if role == "limitations":
        return "limitations"
    return None


def _claim_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Mapping):
        for key in ("definition", "description", "claim_text", "label", "value"):
            if value.get(key):
                return _text(value[key])
    if isinstance(value, list):
        return "; ".join(_claim_text(item) for item in value if _claim_text(item))
    return _text(value)


def _definition_from_source_claim(value: Any) -> str:
    """Project a prose claim while dropping a trailing bibliography fragment."""
    text = _text(value)
    return re.split(
        r"\s+(?=(?:DOI\s+10\.|Published\s+in\b))",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()


# Claim text accumulates when several specialists cite the SAME paper for
# different fields. Each paraphrases the sentence it needed, so exact-string
# dedupe never fires and one source ends up restating a claim three ways.
# Measured on a live Discounted Cash Flow draft: one chapter carried 1,312
# characters of claim text where every other source in the record carried 244
# to 343, and three of its four sentences were the same assertion.
#
# Compared on CONTENT tokens rather than characters: two paraphrases of one
# claim share nearly all their nouns, while genuinely different claims about
# the same paper do not. On that record the duplicate pairs scored 65-86% and
# every distinct pair scored 19-28%, so the cut sits in a wide empty band.
_CLAIM_STOPWORDS = frozenset("""
the a an of to and or in for is are that which it its as by with on at from
be this these those than then also such more most can may not no its their
""".split())

CLAIM_REDUNDANCY_THRESHOLD = 0.6

_SENTENCE_SPLIT = re.compile(r"(?<=[.])\s+")


def _claim_tokens(text: str) -> set:
    return {
        word for word in re.findall(r"[a-z0-9]+", text.lower())
        if len(word) > 2 and word not in _CLAIM_STOPWORDS
    }


def _claim_containment(left: str, right: str) -> float:
    """How much of the SHORTER sentence the longer one already contains."""
    left_tokens, right_tokens = _claim_tokens(left), _claim_tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    overlap = len(left_tokens & right_tokens)
    return overlap / min(len(left_tokens), len(right_tokens))


def dedupe_claim_sentences(text: Any) -> str:
    """Drop sentences an already-kept sentence subsumes.

    Keeps the LONGER of any redundant pair, in the position the first of them
    held, so the result stays deterministic and never loses the more
    informative phrasing. A sentence that merely discusses the same paper is
    untouched; only near-restatements of one claim collapse.
    """
    body = _text(text)
    if not body:
        return ""
    kept: list[str] = []
    for sentence in (part.strip() for part in _SENTENCE_SPLIT.split(body)):
        if not sentence:
            continue
        match = next(
            (index for index, existing in enumerate(kept)
             if _claim_containment(sentence, existing) >= CLAIM_REDUNDANCY_THRESHOLD),
            None,
        )
        if match is None:
            kept.append(sentence)
        elif len(sentence) > len(kept[match]):
            kept[match] = sentence
    return " ".join(kept)


def merge_claim_text(*texts: Any) -> str:
    """Join claim text from several packets without restating one claim."""
    joined = " ".join(_text(value) for value in texts if _text(value))
    return dedupe_claim_sentences(joined)


def _merge_source(existing: dict[str, Any], incoming: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    for key, value in incoming.items():
        if not merged.get(key) and value not in (None, "", [], {}):
            merged[key] = value
    merged["claim_text"] = merge_claim_text(
        existing.get("claim_text"), incoming.get("claim_text"),
    )
    existing_role = normalise_source_role(existing.get("source_role"))
    incoming_role = normalise_source_role(incoming.get("source_role"))
    if existing_role == "unclassified" and incoming_role != "unclassified":
        merged["source_role"] = incoming_role
    elif (incoming_role != "unclassified" and existing_role != "unclassified"
          and incoming_role != existing_role):
        # Conflicting semantic roles are not safely resolvable by arrival order.
        merged["source_role"] = "unclassified"
    else:
        merged["source_role"] = existing_role
    return merged


def admit_evidence_packets(
    packets: Iterable[Mapping[str, Any]],
    *,
    max_sources: int = 14,
    max_claims_per_field: int = 3,
    peer_reviewed_only: bool = True,
    target_name: str = "",
) -> SourceAdmission:
    """Validate, deduplicate, cap, and relink specialist evidence."""

    packet_list = [dict(packet) for packet in packets]
    sources_before = sum(len(packet.get("sources", []) or []) for packet in packet_list)
    claims_before = sum(len(packet.get("claims", []) or []) for packet in packet_list)
    aliases: dict[tuple[int, str], Optional[str]] = {}
    seen: dict[str, dict[str, Any]] = {}
    identity_index: dict[str, str] = {}
    used_ids: set[str] = set()
    issues: list[SourceIssue] = []

    for packet_index, packet in enumerate(packet_list):
        role = _text(packet.get("role")) or "specialist"
        supporting_claims: dict[str, list[str]] = {}
        for claim in packet.get("claims", []) or []:
            if not isinstance(claim, Mapping):
                continue
            ref = _text(claim.get("evidence_ref"))
            text = _claim_text(claim.get("value"))
            if ref and text:
                supporting_claims.setdefault(ref, []).append(text)

        for raw_source in packet.get("sources", []) or []:
            if not isinstance(raw_source, Mapping):
                issues.append(SourceIssue("<unknown>", "source", "not_an_object", role))
                continue
            source = normalise_source(raw_source)
            original_id = _text(source.get("id"))
            if not source.get("claim_text") and original_id in supporting_claims:
                source["claim_text"] = merge_claim_text(
                    *dict.fromkeys(supporting_claims[original_id]))
            found = source_issues(source, role=role, peer_reviewed_only=peer_reviewed_only)
            if target_name and not source_supports_target(source, target_name):
                found.append(SourceIssue(
                    original_id or "<unknown>", "target",
                    "requested_model_not_identified", role,
                ))
            if found:
                issues.extend(found)
                aliases[(packet_index, original_id)] = None
                continue

            identity_keys = _canonical_source_keys(source)
            existing_key = next(
                (identity_index[key] for key in identity_keys if key in identity_index),
                None,
            )
            if existing_key is not None:
                merged = _merge_source(seen[existing_key], source)
                seen[existing_key] = merged
                for identity_key in (*identity_keys, *_canonical_source_keys(merged)):
                    identity_index[identity_key] = existing_key
                aliases[(packet_index, original_id)] = _text(merged["id"])
                continue

            key = canonical_source_key(source)
            safe_id = re.sub(r"[^A-Za-z0-9]+", "-", original_id).strip("-") or "source"
            # Admission is deliberately idempotent: freshly collected packets
            # are admitted before caching and admitted again when several
            # packets are merged. Do not grow ids into
            # ``identity-identity-paper`` on the second pass.
            role_prefix = f"{role}-"
            scoped_id = safe_id if safe_id.startswith(role_prefix) else f"{role_prefix}{safe_id}"
            if scoped_id in used_ids:
                scoped_id += "-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
            used_ids.add(scoped_id)
            source["id"] = scoped_id
            seen[key] = source
            for identity_key in identity_keys:
                identity_index[identity_key] = key
            aliases[(packet_index, original_id)] = scoped_id

    all_sources = list(seen.values())
    source_by_id = {_text(source.get("id")): source for source in all_sources}
    source_order = {
        _text(source.get("id")): index for index, source in enumerate(all_sources)
    }
    source_fields: dict[str, set[str]] = {source_id: set() for source_id in source_by_id}
    source_claim_counts: dict[str, int] = {source_id: 0 for source_id in source_by_id}
    field_sources: dict[str, list[str]] = {}
    for packet_index, packet in enumerate(packet_list):
        role = _text(packet.get("role")) or "specialist"
        for claim in packet.get("claims", []) or []:
            if not isinstance(claim, Mapping):
                continue
            source_id = aliases.get((packet_index, _text(claim.get("evidence_ref"))))
            field_name = canonical_claim_field(role, claim.get("field"))
            if not source_id or not field_name:
                continue
            source_fields[source_id].add(field_name)
            source_claim_counts[source_id] += 1
            if source_id not in field_sources.setdefault(field_name, []):
                field_sources[field_name].append(source_id)

    # A first-N source cap silently discarded every limitation in the BGM run
    # because identity/mechanics papers happened to arrive first. Select one
    # source per field before filling spare slots; the same small cap now
    # preserves schema coverage rather than reflecting agent completion order.
    field_priority = (
        "label", "definition", "inputs", "outputs", "assumptions", "equations",
        "model_family", "numerical_method", "requires_exercise_convention",
        "supports_early_exercise", "applies_to", "calibration_parameters",
        "limitations",
    )
    selected_ids: list[str] = []
    for field_name in field_priority:
        candidates = field_sources.get(field_name, [])
        if not candidates:
            continue
        best = max(
            candidates,
            key=lambda source_id: (
                len(source_fields[source_id]),
                source_claim_counts[source_id],
                -source_order[source_id],
            ),
        )
        if best not in selected_ids:
            selected_ids.append(best)
        if len(selected_ids) >= max_sources:
            break
    remaining = sorted(
        (source_id for source_id in source_by_id if source_id not in selected_ids),
        key=lambda source_id: (
            -len(source_fields[source_id]),
            -source_claim_counts[source_id],
            source_order[source_id],
        ),
    )
    selected_ids.extend(remaining[:max(0, max_sources - len(selected_ids))])
    sources = [source_by_id[source_id] for source_id in selected_ids]
    kept_ids = {_text(source.get("id")) for source in sources}
    aliases = {key: value for key, value in aliases.items() if value in kept_ids}

    per_field: dict[str, int] = {}
    dropped: list[DroppedClaim] = []
    compacted: list[dict[str, Any]] = []
    for packet_index, packet in enumerate(packet_list):
        role = _text(packet.get("role")) or "specialist"
        claims_out: list[dict[str, Any]] = []
        for raw_claim in packet.get("claims", []) or []:
            if not isinstance(raw_claim, Mapping):
                continue
            ref = _text(raw_claim.get("evidence_ref"))
            canonical_ref = aliases.get((packet_index, ref))
            raw_field = _text(raw_claim.get("field"))
            field_name = canonical_claim_field(role, raw_field)
            if not canonical_ref:
                dropped.append(DroppedClaim(role, raw_field, ref, "source_rejected_or_capped"))
                continue
            if not field_name:
                # Bibliographic identity fragments (authors/year/title) belong
                # to SourceRecord, not to the model-field ledger.
                dropped.append(DroppedClaim(role, raw_field, ref, "not_a_record_field"))
                continue
            per_field[field_name] = per_field.get(field_name, 0) + 1
            if per_field[field_name] > max_claims_per_field:
                dropped.append(DroppedClaim(role, raw_field, ref, "field_claim_cap"))
                continue
            claim = dict(raw_claim)
            claim["original_field"] = raw_field
            claim["field"] = field_name
            claim["evidence_ref"] = canonical_ref
            claims_out.append(claim)
        compacted.append({**packet, "role": role, "claims": claims_out, "sources": []})
    # A source only belongs in the final record when at least one retained
    # claim cites it.  Otherwise claim caps can leave behind impressive-looking
    # but semantically disconnected bibliography, as happened with a CGMY
    # limitations paper whose claim had already been dropped.
    referenced_ids = {
        _text(claim.get("evidence_ref"))
        for packet in compacted
        for claim in packet.get("claims", [])
        if _text(claim.get("evidence_ref"))
    }
    sources = [
        source for source in sources
        if _text(source.get("id")) in referenced_ids
    ]
    if compacted:
        compacted[0] = {**compacted[0], "sources": sources}
    return SourceAdmission(
        packets=compacted,
        sources=sources,
        source_issues=issues,
        dropped_claims=dropped,
        sources_before=sources_before,
        claims_before=claims_before,
    )


def _ascii_words(value: Any) -> list[str]:
    text = unicodedata.normalize("NFKD", _text(value)).encode("ascii", "ignore").decode("ascii")
    return re.findall(r"[A-Za-z0-9]+", text)


def safe_identifier(value: Any, *, fallback: str = "Item", suffix: str = "") -> str:
    words = _ascii_words(value)
    identifier = "".join(word[:1].upper() + word[1:] for word in words)
    if not identifier or not identifier[0].isalpha():
        identifier = fallback + identifier
    if suffix and not identifier.lower().endswith(suffix.lower()):
        identifier += suffix
    return identifier[:96]


def _humanise_identifier(value: str) -> str:
    text = value.replace("_", " ").replace("-", " ")
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return " ".join(text.split()).strip().capitalize()


def _item_from_claim(
    claim: Mapping[str, Any],
    *,
    prefix: str,
    index: int,
    used_names: set[str],
) -> dict[str, Any]:
    value = claim.get("value")
    value_map = dict(value) if isinstance(value, Mapping) else {}
    description = (
        _text(value_map.get("definition"))
        or _text(value_map.get("description"))
        or _claim_text(value)
    )
    proposed = value_map.get("local_name") or claim.get("original_field") or f"{prefix}{index}"
    generic = re.sub(r"[^a-z]", "", _text(proposed).lower()) in {
        "input", "inputs", "output", "outputs", "assumption", "assumptions",
        "limitation", "limitations", "equation", "equations", "calibratedparameter",
        "calibrationparameters",
    }
    local_name = safe_identifier(
        f"{prefix}{index}" if generic else proposed,
        fallback=f"{prefix}{index}",
    )
    base = local_name
    discriminator = 2
    while local_name in used_names:
        local_name = f"{base}{discriminator}"
        discriminator += 1
    used_names.add(local_name)
    label = _text(value_map.get("label"))
    if not label:
        label = _humanise_identifier(local_name)
    result: dict[str, Any] = {
        "local_name": local_name,
        "label": label,
        "definition": description or label,
    }
    if value_map.get("valid_under"):
        result["valid_under"] = safe_identifier(
            value_map["valid_under"], fallback="ModelScope",
        )
    incompatible = value_map.get("incompatible_with")
    if isinstance(incompatible, (list, tuple)):
        result["incompatible_with"] = [
            safe_identifier(item, fallback="Fact") for item in incompatible if _text(item)
        ]
    if claim.get("evidence_ref"):
        result["evidence_ref"] = _text(claim.get("evidence_ref"))
    return result


def _family_identifier(value: Any, model_name: str) -> Optional[str]:
    raw = _text(value)
    if raw and _SAFE_IDENTIFIER.fullmatch(raw):
        return raw
    text = f"{raw} {model_name}".lower()
    if "libor market" in text or "market model of interest rate" in text:
        return "LiborMarketModelFamily"
    if "short-rate" in text or "short rate" in text:
        return "ShortRateModelFamily"
    if "affine" in text and "stochastic volatility" in text:
        return "AffineStochasticVolatilityModelFamily"
    if "stochastic volatility" in text:
        return "StochasticVolatilityModelFamily"
    if "jump" in text and "diffusion" in text:
        return "JumpDiffusionModelFamily"
    if "levy" in text:
        return "LevyProcessModelFamily"
    if "interest rate" in text or "forward rate" in text or "term structure" in text:
        return "InterestRateModelFamily"
    return None


def _method_identifier(values: Iterable[Any]) -> Optional[str]:
    texts = [_text(value) for value in values if _text(value)]
    for raw in texts:
        if _SAFE_IDENTIFIER.fullmatch(raw):
            return raw
    text = " ".join(texts).lower()
    # Method selection is a controlled vocabulary mapping, not free-form model
    # inference. Prefer the method used for the broad model over a special-case
    # closed form when both are documented.
    # Comparison papers frequently say a quadratic approximation is cheaper
    # than finite differences.  Match the target method first so the benchmark
    # does not become the model's own numericalMethod (observed on the live BAW
    # run).
    if "quadratic approximation" in text or "quadratic-approximation" in text:
        return "QuadraticApproximationMethod"
    if "fourier" in text or "fast fourier" in text or " fft" in f" {text}":
        return "FourierTransformPricing"
    if "monte carlo" in text or "simulation" in text:
        return "MonteCarloSimulation"
    if "finite difference" in text or "crank-nicolson" in text or "pde" in text:
        return "FiniteDifferenceMethod"
    if "lattice" in text or "tree" in text:
        return "LatticeMethod"
    if "closed form" in text or "closed-form" in text or "analytic" in text:
        return "ClosedFormEvaluation"
    return None


def _normalise_exercise(value: Any) -> Optional[str]:
    raw = _text(value)
    permitted = {
        "fibo-sec-dbt-ex:EuropeanExerciseConvention",
        "fibo-sec-dbt-ex:AmericanExerciseConvention",
    }
    if raw in permitted:
        return raw
    short = raw.lower().strip(" .")
    if short in {"european", "european exercise", "europeanexerciseconvention"}:
        return next(item for item in permitted if "European" in item)
    if short in {"american", "american exercise", "americanexerciseconvention"}:
        return next(item for item in permitted if "American" in item)
    return None


def _claim_values(claims: Iterable[Mapping[str, Any]], field_name: str) -> list[Any]:
    return [claim.get("value") for claim in claims if claim.get("field") == field_name]


_ITEM_TOKEN_EQUIVALENTS = {
    "conditionally": "conditional",
    "normality": "normal",
    "options": "option",
    "prices": "price",
    "futures": "future",
    "variances": "volatility",
    "variance": "volatility",
}
_ITEM_TOKEN_STOPWORDS = {
    "a", "an", "and", "assumption", "model", "of", "property", "the",
}


def _structured_item_signature(item: Mapping[str, Any]) -> frozenset[str]:
    """Conservative label signature for cross-specialist duplicate removal."""
    words = re.findall(r"[a-z0-9]+", _text(item.get("label")).lower())
    return frozenset(
        _ITEM_TOKEN_EQUIVALENTS.get(word, word)
        for word in words
        if word not in _ITEM_TOKEN_STOPWORDS
    )


def _near_duplicate_signature(signature: frozenset[str],
                              seen: Iterable[frozenset[str]]) -> bool:
    """Require substantial multi-token agreement; never merge short labels."""
    if len(signature) < 3:
        return False
    for previous in seen:
        if len(previous) < 3:
            continue
        union = signature | previous
        if union and len(signature & previous) / len(union) >= 0.80:
            return True
    return False


def _expand_item_claims(claims: Iterable[Mapping[str, Any]], field_name: str) -> list[dict[str, Any]]:
    expanded: list[dict[str, Any]] = []
    seen_local_names: set[str] = set()
    seen_signatures: list[frozenset[str]] = []
    for claim in claims:
        if claim.get("field") != field_name:
            continue
        value = claim.get("value")
        if isinstance(value, list):
            for item in value:
                if isinstance(item, Mapping):
                    local_key = re.sub(
                        r"[^a-z0-9]+", "", _text(item.get("local_name")).lower()
                    )
                    if local_key and local_key in seen_local_names:
                        continue
                    signature = _structured_item_signature(item)
                    if _near_duplicate_signature(signature, seen_signatures):
                        continue
                    if local_key:
                        seen_local_names.add(local_key)
                    if signature:
                        seen_signatures.append(signature)
                expanded.append({**claim, "value": item})
        else:
            expanded.append(dict(claim))
    return expanded


def compile_record(
    model_name: str,
    packets: Iterable[Mapping[str, Any]],
    coverage: Mapping[str, Any],
    *,
    warnings: Optional[list[dict[str, Any]]] = None,
) -> CompilationResult:
    """Compile validated field claims into the graph builder's JSON contract."""

    packet_list = [dict(packet) for packet in packets]
    sources = [dict(source) for packet in packet_list for source in packet.get("sources", []) or []]
    source_ids = {_text(source.get("id")) for source in sources}
    claims: list[dict[str, Any]] = []
    for packet in packet_list:
        for claim in packet.get("claims", []) or []:
            if isinstance(claim, Mapping) and _text(claim.get("evidence_ref")) in source_ids:
                claims.append(dict(claim))
    source_by_id = {_text(source.get("id")): source for source in sources}

    errors: list[dict[str, Any]] = []
    compiled_warnings = list(warnings or [])
    identity_values = _claim_values(claims, "label")
    label = next((_text(value) for value in identity_values if _text(value)), "") or " ".join(model_name.split())
    definition = next(
        (_claim_text(value) for value in _claim_values(claims, "definition") if _claim_text(value)),
        "",
    )
    if not definition:
        # The identity collector often places the original paper's abstract
        # statement in SourceRecord.claim_text while using its claim row for
        # the canonical label. Reusing that admitted text is a deterministic
        # projection of cited evidence, not an LLM-authored synthesis.
        candidates = [
            _definition_from_source_claim(
                source_by_id.get(_text(claim.get("evidence_ref")), {}).get("claim_text")
            )
            for claim in claims if claim.get("field") == "label"
        ]
        definition = next((text for text in candidates if len(text) >= 40), "")
        if definition:
            compiled_warnings.append({
                "kind": "deterministic_projection",
                "field": "definition",
                "reason": "used_identity_source_claim_text",
            })

    used_names: set[str] = set()
    list_fields: dict[str, list[dict[str, Any]]] = {}
    prefixes = {
        "inputs": "Input",
        "outputs": "Output",
        "assumptions": "Assumption",
        "limitations": "Limitation",
        "calibration_parameters": "CalibrationParameter",
    }
    for field_name, prefix in prefixes.items():
        field_claims = _expand_item_claims(claims, field_name)
        list_fields[field_name] = [
            _item_from_claim(claim, prefix=prefix, index=index, used_names=used_names)
            for index, claim in enumerate(field_claims, 1)
        ]

    equations: list[dict[str, Any]] = []
    for index, claim in enumerate(_expand_item_claims(claims, "equations"), 1):
        item = _item_from_claim(
            claim, prefix="Equation", index=index, used_names=used_names,
        )
        value = claim.get("value")
        value_map = dict(value) if isinstance(value, Mapping) else {}
        equation = {
            "local_name": item["local_name"],
            "label": item["label"],
            "description": item["definition"],
            "evidence_ref": item.get("evidence_ref"),
        }
        for key in ("latex", "content_mathml"):
            if value_map.get(key):
                equation[key] = _text(value_map[key])
        if value_map.get("valid_under"):
            equation["valid_under"] = safe_identifier(
                value_map["valid_under"], fallback="ModelScope",
            )
        incompatible = value_map.get("incompatible_with")
        if isinstance(incompatible, (list, tuple)):
            equation["incompatible_with"] = [
                safe_identifier(item, fallback="Fact")
                for item in incompatible if _text(item)
            ]
        if not equation.get("latex") and not equation.get("content_mathml"):
            equation["qualitative_only"] = True
        elif value_map.get("qualitative_only") is True:
            equation["qualitative_only"] = True
        equations.append(equation)

    family_values = _claim_values(claims, "model_family")
    family = next(
        (resolved for value in family_values if (resolved := _family_identifier(value, model_name))),
        None,
    )
    method = _method_identifier(_claim_values(claims, "numerical_method"))
    instruments = normalise_instruments(_claim_values(claims, "applies_to"))
    exercise = next(
        (normalised for value in _claim_values(claims, "requires_exercise_convention")
         if (normalised := _normalise_exercise(value))),
        None,
    )
    explicit_early_values: list[bool] = []
    for claim in claims:
        if claim.get("field") != "supports_early_exercise":
            continue
        value = claim.get("value")
        source = source_by_id.get(_text(claim.get("evidence_ref")), {})
        if early_exercise_evidence_is_explicit(value, source):
            explicit_early_values.append(value)
        else:
            compiled_warnings.append({
                "kind": "claim_rejected",
                "field": "supports_early_exercise",
                "reason": "boolean_not_explicitly_supported_by_source",
                "evidence_ref": _text(claim.get("evidence_ref")),
            })
    early_value_set = set(explicit_early_values)
    if len(early_value_set) == 1:
        early = explicit_early_values[0]
    else:
        early = None
        if len(early_value_set) > 1:
            compiled_warnings.append({
                "kind": "claim_conflict",
                "field": "supports_early_exercise",
                "reason": "sources_support_conflicting_boolean_values",
            })

    record: dict[str, Any] = {
        "model_key": re.sub(r"[^a-z0-9]+", "-", model_name.lower()).strip("-"),
        "uri_local_name": safe_identifier(label, fallback="QuantModel"),
        "label": label,
        "definition": definition,
        "rdf_types": [classify_model_type(definition, list_fields["outputs"])],
        "inputs": list_fields["inputs"],
        "outputs": list_fields["outputs"],
        "assumptions": list_fields["assumptions"],
        "limitations": list_fields["limitations"],
        "equations": equations,
        "calibration_parameters": list_fields["calibration_parameters"],
        "implementation": {"available": False},
        "sources": sources,
        "drafted_by": "deterministic-research-compiler",
        "version": "2.0",
    }
    if family:
        record["model_family"] = family
    if method:
        record["numerical_method"] = method
    if instruments:
        record["applies_to"] = instruments
    # Both exercise fields carry their supporting refs forward, so the
    # downstream record contract can re-check them against the sources that
    # justified them. Only supports_early_exercise used to, which made the
    # same check on requires_exercise_convention fail against an empty list
    # no matter what the sources said.
    def _supporting_refs(field: str, value, gate) -> list[str]:
        return list(dict.fromkeys(
            _text(claim.get("evidence_ref"))
            for claim in claims
            if claim.get("field") == field
            and claim.get("value") == value
            and gate(
                claim.get("value"),
                source_by_id.get(_text(claim.get("evidence_ref")), {}),
            )
        ))

    if exercise:
        record["requires_exercise_convention"] = exercise
        record.setdefault("_field_evidence", {})["requires_exercise_convention"] = (
            _supporting_refs("requires_exercise_convention", exercise,
                             exercise_convention_evidence_is_explicit)
        )
    if early is not None:
        record["supports_early_exercise"] = early
        record.setdefault("_field_evidence", {})["supports_early_exercise"] = (
            _supporting_refs("supports_early_exercise", early,
                             early_exercise_evidence_is_explicit)
        )

    populated = {
        "label": bool(record["label"]),
        "definition": bool(record["definition"]),
        "sources": bool(record["sources"]),
        "inputs": bool(record["inputs"]),
        "outputs": bool(record["outputs"]),
        "assumptions": bool(record["assumptions"]),
        "equations": bool(record["equations"]),
        "limitations": bool(record["limitations"]),
        "calibration_parameters": bool(record["calibration_parameters"]),
        "model_family": bool(family),
        "numerical_method": bool(method),
        "requires_exercise_convention": bool(exercise),
        "supports_early_exercise": early is not None,
        "applies_to": bool(instruments),
    }
    missing_core = sorted(field for field in CORE_RECORD_FIELDS if not populated[field])
    for field_name in missing_core:
        errors.append({"field": field_name, "reason": "missing_supported_value"})

    not_determined = set(coverage.get("not_determined", []) or [])
    not_determined.difference_update(
        field_name for field_name, is_populated in populated.items() if is_populated
    )
    not_determined.update(
        field_name for field_name in ENRICHABLE_FIELDS if not populated[field_name]
    )
    # Exercise fields on a model that prices nothing exercisable are not a
    # research gap the pipeline should keep chasing - they are meaningless for
    # this kind of model, and saying so is the only way such a record can ever
    # be approved. Never applied to a field the research DID establish.
    #
    # applies_to rides the same test, and the distinction it draws is the point.
    # A discounted-cash-flow or leveraged-buyout model prices no contract at
    # all, so naming an instrument is meaningless: not applicable. A model
    # that prices a contract the exact FIBO vocabulary cannot name - a
    # swaption under BGM, a cap under HJM - can now preserve that evidence as
    # qf:appliesToText instead of being rounded off to the nearest class.
    not_applicable: set = set()
    if not prices_exercisable_claims(record):
        not_applicable = {
            field for field in ("requires_exercise_convention",
                                "supports_early_exercise", "applies_to")
            if field not in populated or not populated[field]
        }
        not_determined.difference_update(not_applicable)
    record["not_applicable"] = sorted(not_applicable)
    record["not_determined"] = sorted(not_determined)
    compiled_coverage = dict(coverage)
    states = dict(compiled_coverage.get("fields", {}) or {})
    for field_name, is_populated in populated.items():
        if is_populated:
            states[field_name] = FieldStatus.COMPLETE.value
        elif field_name in not_determined:
            states[field_name] = FieldStatus.NOT_FOUND.value
    compiled_coverage["fields"] = states
    compiled_coverage["not_determined"] = sorted(not_determined)
    compiled_coverage["not_applicable"] = sorted(not_applicable)
    compiled_coverage["complete"] = not missing_core and not not_determined
    record["_coverage"] = compiled_coverage

    if "stochastic" in f"{model_name} {definition}".lower():
        record["rdf_types"].append("StochasticModel")
    return CompilationResult(
        record=None if errors else record,
        errors=errors,
        warnings=compiled_warnings,
    )
