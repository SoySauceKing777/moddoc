"""
quant_model_agent.py - the research-agent workflow: discover a source,
extract structured evidence, deterministically draft Turtle metadata,
validate it, and (only on explicit developer approval) promote it into
the approved graph in quant_model_ontology.ttl.

WHY EVIDENCE IS JSON, AND TURTLE IS BUILT BY CODE, NOT BY AN LLM DIRECTLY:
  The design brief for this module is explicit: "OWL-RL is ... not a
  text-to-RDF converter." The same discipline applies one step earlier -
  this module does not ask an LLM to free-write Turtle either. Instead:
    1. Evidence is captured as a structured JSON record (see
       quant_model_sources/*.json for the schema by example) - a title,
       authors, venue, page range, URL, retrieval date, and the specific
       claim text, for every source-backed assertion.
    2. build_draft_graph() deterministically turns that JSON into RDF
       triples with a fixed, auditable mapping (one function, no LLM
       call, same input always produces the same graph).
  This makes every draft reproducible and diffable, and it means a
  malformed or hallucinated LLM response can only ever produce bad
  DATA (caught by validate_draft()'s SHACL + provenance checks), never
  syntactically-broken or structurally-surprising Turtle.

TWO WAYS TO GET AN EVIDENCE RECORD:
  1. Offline (used by this repository's five initial models, and by
     tests): a hand-reviewed JSON file already sitting in
     quant_model_sources/. `draft_from_file()` and the `draft` CLI
     command use this path - no network access needed, fully
     deterministic, safe for CI.
  2. Live (best-effort, requires the Claude Agent SDK to be authenticated
     and network access): `research_via_agent()` runs five narrow evidence
     collectors. They use Consensus first and WebSearch as a fallback, and
     return source-and-claim packets rather than final metadata. Code then
     admits only complete peer-reviewed sources, removes duplicate or
     target-mismatched evidence, and compiles the final JSON record
     deterministically. One typed field dispatcher makes a bounded recovery
     attempt for unresolved core fields. Agents never emit final JSON, RDF,
     or Turtle, and infrastructure failures remain distinct from genuine
     evidence gaps.

REVIEW STATUS LIFECYCLE (workflow steps 6-9 in the design brief):
  build_draft_graph() always stamps qf:Draft (step 6, "mark every
  generated model as qf:Draft"). validate_draft() then runs SHACL +
  provenance validation (step 7); if it passes, the draft is bumped to
  qf:NeedsReview (still not authoritative - see
  quant_model_graph.query_model()) and appended to
  quant_model_drafts.ttl. It only reaches qf:Approved via
  quant_model_graph.promote(), called by this module's `approve` CLI
  command - a human (or, for this repository's initial demo slice, the
  person running the pipeline end to end at the user's explicit request
  - see README.md's "About the demo approval" note) reviewing the model
  in quant_model_view.html and deciding to run it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from rdflib import Graph, Literal, RDF, RDFS, URIRef
from rdflib.namespace import XSD
from claude_agent_sdk import ClaudeAgentOptions, create_sdk_mcp_server, tool

import quant_model_graph as qmg
import research_pipeline as rp
from quant_model_graph import (
    DCT, QF, SKOS,
    append_research_log, describe_model, find_model, load_drafts,
    load_ontology, lookup_any, promote as _promote, query_model, reason,
    validate_provenance, validate_shacl,
)


CONSENSUS_SEARCH_URL = "https://api.consensus.app/v1/search"
CONSENSUS_TOOL_LOG = qmg.ROOT / "quant_model_sources" / "consensus_tool_log.jsonl"
CONSENSUS_CACHE_DIR = qmg.ROOT / "quant_model_sources" / ".consensus_cache"
RESEARCH_CACHE_DIR = qmg.ROOT / "quant_model_sources" / ".research_cache"
RESEARCH_PIPELINE_LOG = qmg.ROOT / "quant_model_sources" / ".research_debug" / "pipeline.jsonl"
CONSENSUS_CACHE_TTL_SECONDS = int(os.environ.get("CONSENSUS_CACHE_TTL_SECONDS", "604800"))
RESEARCH_CACHE_TTL_SECONDS = int(os.environ.get("QM_RESEARCH_CACHE_TTL", "604800"))
CONSENSUS_MIN_INTERVAL_SECONDS = float(os.environ.get("CONSENSUS_MIN_INTERVAL_SECONDS", "1.05"))
CONSENSUS_HTTP_ATTEMPTS = max(1, int(os.environ.get("CONSENSUS_HTTP_ATTEMPTS", "2")))
# Include this in every specialist/final-record cache key. Bump it whenever the
# evidence schema, specialist instructions, or compilation policy changes.
RESEARCH_CACHE_VERSION = "quant-model-evidence-v14"
# Read the previous evidence packets once through the stricter v2 admission
# boundary.  This preserves expensive successful searches while ensuring a
# cached malformed source can no longer bypass the new contract.
LEGACY_RESEARCH_CACHE_VERSIONS = (
    "quant-model-evidence-v13",
    "quant-model-evidence-v12",
    "quant-model-evidence-v11",
    "quant-model-evidence-v10",
    "quant-model-evidence-v9",
    "quant-model-evidence-v8",
    "quant-model-evidence-v7",
    "quant-model-evidence-v6",
    "quant-model-evidence-v5",
    "quant-model-evidence-v4",
    "quant-model-evidence-v3",
    "quant-model-evidence-v2",
    "quant-model-evidence-v1",
)
_CONSENSUS_NETWORK_LOCK = threading.Lock()
_CONSENSUS_LAST_REQUEST_AT = 0.0


def _log_research_pipeline(stage: str, model_name: str, **details) -> None:
    """Write secret-free diagnostics for failures previously collapsed to None."""
    try:
        RESEARCH_PIPELINE_LOG.parent.mkdir(parents=True, exist_ok=True)
        event = {"timestamp": time.time(), "stage": stage, "model": model_name, **details}
        with RESEARCH_PIPELINE_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _stable_cache_digest(payload: dict) -> str:
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _research_cache_path(kind: str, cache_key: dict, *, version: Optional[str] = None):
    cache_version = version or RESEARCH_CACHE_VERSION
    digest = _stable_cache_digest({
        "version": cache_version,
        "kind": kind,
        "key": cache_key,
    })
    return RESEARCH_CACHE_DIR / kind / f"{digest}.json"


def _read_research_cache(
    kind: str,
    cache_key: dict,
    *,
    include_legacy: bool = True,
) -> Optional[dict]:
    """Read a successful evidence packet or final record if it is still fresh."""
    versions = (
        (RESEARCH_CACHE_VERSION, *LEGACY_RESEARCH_CACHE_VERSIONS)
        if include_legacy else (RESEARCH_CACHE_VERSION,)
    )
    for version in dict.fromkeys(versions):
        path = _research_cache_path(kind, cache_key, version=version)
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            if envelope.get("version") != version:
                continue
            age = time.time() - float(envelope["cached_at"])
            payload = envelope["payload"]
            if age < RESEARCH_CACHE_TTL_SECONDS and isinstance(payload, dict):
                return payload
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            continue
    return None


def _write_research_cache(kind: str, cache_key: dict, payload: dict) -> None:
    """Atomically persist only successful structured research output."""
    if not isinstance(payload, dict) or payload.get("error"):
        return
    # "We found nothing" is not a finding, and caching it for the full TTL is
    # what froze the refiner backlog: a field that failed once came back
    # not_found in 1.6s for a week, so no gate fix, prompt change or retry
    # could ever reach it, and the failure cost nothing that would reveal it.
    # An empty result is also the cheapest kind to recompute.
    if "claims" in payload and not payload["claims"]:
        return
    path = _research_cache_path(kind, cache_key)
    temporary = path.with_name(
        f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp"
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps({
            "version": RESEARCH_CACHE_VERSION,
            "cached_at": time.time(),
            "payload": payload,
        }, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _consensus_cache_path(query: str, page_size: int = 10):
    normalized = " ".join(query.split()).casefold()
    cache_key = hashlib.sha256(
        f"{CONSENSUS_SEARCH_URL}|{page_size}|{normalized}".encode("utf-8")
    ).hexdigest()
    return CONSENSUS_CACHE_DIR / f"{cache_key}.json"


def _read_consensus_cache(query: str, page_size: int = 10) -> Optional[dict]:
    path = _consensus_cache_path(query, page_size)
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        age = time.time() - float(envelope["cached_at"])
        if age < CONSENSUS_CACHE_TTL_SECONDS:
            response = envelope["response"]
            if isinstance(response, dict) and response.get("results"):
                return {**response, "cache_hit": True, "cache_age_seconds": round(age)}
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    return None


def _write_consensus_cache(query: str, response: dict, page_size: int = 10) -> None:
    try:
        CONSENSUS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = _consensus_cache_path(query, page_size)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"cached_at": time.time(), "response": response}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except OSError:
        # Caching improves resilience but must never make research fail.
        pass


def _consensus_api_key() -> Optional[str]:
    """Load the key from the process environment or the ignored repo .env."""
    key = os.environ.get("CONSENSUS_API_KEY")
    if key:
        return key.strip()
    env_path = qmg.ROOT / ".env"
    if not env_path.exists():
        return None
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("CONSENSUS_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"\'') or None
    return None


def _consensus_request(query: str) -> dict:
    global _CONSENSUS_LAST_REQUEST_AT
    page_size = 10
    cached = _read_consensus_cache(query, page_size)
    if cached is not None:
        return cached
    key = _consensus_api_key()
    if not key:
        return {"configured": False, "error": "CONSENSUS_API_KEY is not configured."}
    params = urllib.parse.urlencode({"query": query, "page_size": page_size})
    error = "Consensus API request failed."
    # All nested agents share this process. Serialize uncached requests so five
    # specialists cannot violate Consensus' one-request-per-second limit, and
    # re-check the cache after acquiring the lock in case another role just
    # fetched the same query.
    with _CONSENSUS_NETWORK_LOCK:
        cached = _read_consensus_cache(query, page_size)
        if cached is not None:
            return cached
        for attempt in range(1, CONSENSUS_HTTP_ATTEMPTS + 1):
            wait_for = CONSENSUS_MIN_INTERVAL_SECONDS - (
                time.monotonic() - _CONSENSUS_LAST_REQUEST_AT
            )
            if wait_for > 0:
                time.sleep(wait_for)
            _CONSENSUS_LAST_REQUEST_AT = time.monotonic()
            request = urllib.request.Request(
                f"{CONSENSUS_SEARCH_URL}?{params}",
                headers={"x-api-key": key, "Accept": "application/json"},
                method="GET",
            )
            try:
                with urllib.request.urlopen(request, timeout=15) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                error = f"Consensus API HTTP {exc.code}."
                if exc.code not in {429, 500, 502, 503, 504}:
                    return {"configured": True, "error": error}
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                error = f"Consensus API request failed: {type(exc).__name__}."
            if attempt == CONSENSUS_HTTP_ATTEMPTS:
                return {"configured": True, "error": error}
            time.sleep(min(2 ** (attempt - 1), 4))
    response = {"configured": True, "query": query, "results": payload}
    _write_consensus_cache(query, response, page_size)
    return response


@tool(
    "consensus_search",
    "Search Consensus for peer-reviewed academic papers. Use this first for model research. Some models are documented only in academic books or textbooks; for those, fall back to WebSearch over publisher pages and cite the book or chapter. "
    "The result is discovery evidence only: verify that returned papers identify the exact "
    "requested model before using them in a draft.",
    {"query": str},
)
async def _consensus_search(args):
    result = _consensus_request(args["query"])
    # Keep an auditable, secret-free trace that the nested agent reached this
    # tool.  This is deliberately separate from research_log.jsonl because a
    # failed search is still useful evidence about routing/latency.
    try:
        event = {
            "query": args["query"],
            "configured": result.get("configured", False),
            "cache_hit": bool(result.get("cache_hit")),
            "error": result.get("error"),
            "result_count": len(result.get("results", {}).get("results", []))
            if isinstance(result.get("results"), dict) else None,
        }
        with CONSENSUS_TOOL_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}


CONSENSUS_MCP_SERVER = create_sdk_mcp_server(
    name="consensus",
    version="1.0.0",
    tools=[_consensus_search],
)

FIBO_PREFIXES = {
    "fibo-fbc-fi-fi": "https://spec.edmcouncil.org/fibo/ontology/FBC/FinancialInstruments/FinancialInstruments/",
    "fibo-fbc-fi-ip": "https://spec.edmcouncil.org/fibo/ontology/FBC/FinancialInstruments/InstrumentPricing/",
    "fibo-der-drc-swp": "https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/Swaps/",
    "fibo-der-drc-bsc": "https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/DerivativesBasics/",
    "fibo-der-drc-opt": "https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/Options/",
    "fibo-der-rtd-irswp": "https://spec.edmcouncil.org/fibo/ontology/DER/RateDerivatives/IRSwaps/",
    "fibo-sec-dbt-ex": "https://spec.edmcouncil.org/fibo/ontology/SEC/Debt/ExerciseConventions/",
}


def _resolve_curie(curie: str) -> URIRef:
    prefix, _, local = curie.partition(":")
    if prefix not in FIBO_PREFIXES:
        raise ValueError(f"Unknown FIBO prefix {prefix!r} in {curie!r}")
    return URIRef(FIBO_PREFIXES[prefix] + local)


def _slug(source_id: str) -> str:
    """'black-scholes-1973' -> 'BlackScholes1973' - a deterministic,
    collision-resistant local-name fragment for an Evidence individual."""
    return "".join(part.capitalize() for part in re.split(r"[-_]", source_id) if part)


_SAFE_LOCAL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")


def _require_local_name(value: str, field: str) -> str:
    """Reject prose before it can be accidentally turned into a qf: URI."""
    if not isinstance(value, str) or not _SAFE_LOCAL_NAME.fullmatch(value):
        raise ValueError(
            f"{field} must be an ASCII ontology identifier in PascalCase, got {value!r}"
        )
    return value


def _label_for_local_name(value: str) -> str:
    """Create a stable human-readable label for generated vocabulary nodes."""
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value).replace("_", " ")
    return words[:1].upper() + words[1:]


def _fmt_citation(src: dict) -> str:
    parts = [src["creators"], f"({src['year']})." if src.get("year") else "", f'"{src["title"]}."', src.get("venue", "")]
    if src.get("volume"):
        vol = src["volume"]
        vol += f"({src['issue']})" if src.get("issue") else ""
        parts.append(vol + ",")
    if src.get("pages"):
        parts.append(f"pp. {src['pages']}.")
    # Defensive str(): a source that reached here without going through
    # _normalize_source can still carry a list-valued field, and a citation
    # helper should not be the thing that aborts a whole research run.
    return " ".join(str(p) for p in parts if p)


# ---------------------------------------------------------------------
# Deterministic evidence -> Turtle builder
# ---------------------------------------------------------------------

def build_draft_graph(evidence: dict) -> tuple[Graph, URIRef]:
    """Deterministically turns one evidence JSON record into an RDF
    graph. Every individual sub-resource (input/output/assumption/
    limitation/calibration-parameter/equation/implementation/evidence) is
    namespaced as qf:<ModelLocalName>_<FieldLocalName> so that
    extract_model_subgraph() can later isolate exactly this model's
    triples with no risk of colliding with another model's draft. Always
    stamps qf:reviewStatus qf:Draft - see module docstring for the
    Draft -> NeedsReview -> Approved lifecycle."""

    g = Graph()
    model_local = evidence["uri_local_name"]
    model_uri = QF[model_local]

    def sub(name: str) -> URIRef:
        return QF[f"{model_local}_{name}"]

    # Named formulation scopes are data, not model-specific code. Any record
    # may declare them and attach a fact to one with ``valid_under``.
    scope_uris: dict[str, URIRef] = {}

    def ensure_scope(local_name: str, label: str = "", definition: str = "") -> URIRef:
        local = _require_local_name(local_name, "scope")
        if local in scope_uris:
            return scope_uris[local]
        uri = sub(local)
        scope_uris[local] = uri
        g.add((uri, RDF.type, QF.ModelScope))
        g.add((uri, RDFS.label, Literal(
            label or _label_for_local_name(local), lang="en")))
        if definition:
            g.add((uri, SKOS.definition, Literal(definition, lang="en")))
        return uri

    for scope in evidence.get("scopes", []) or []:
        if not isinstance(scope, dict) or not scope.get("local_name"):
            continue
        ensure_scope(
            scope["local_name"], str(scope.get("label") or ""),
            str(scope.get("definition") or ""),
        )

    def qualify_item(item_uri: URIRef, item: dict) -> None:
        if item.get("valid_under"):
            g.add((item_uri, QF.validUnder, ensure_scope(str(item["valid_under"]))))
        for target_local in item.get("incompatible_with", []) or []:
            target = sub(_require_local_name(str(target_local), "incompatible_with"))
            g.add((item_uri, QF.incompatibleWith, target))

    # --- Evidence individuals (built first so equations/assumptions/etc. can reference them) ---
    evidence_uris: dict[str, URIRef] = {}
    for raw_src in evidence.get("sources", []):
        # Normalize at the builder boundary as a final defence. Live records,
        # cached records, and hand-written offline fixtures all reach this path.
        src = _normalize_source(raw_src)
        ev_uri = sub(f"Evidence_{_slug(src['id'])}")
        evidence_uris[src["id"]] = ev_uri
        g.add((ev_uri, RDF.type, QF.Evidence))
        g.add((ev_uri, RDFS.label, Literal(src["title"], lang="en")))
        g.add((ev_uri, DCT.title, Literal(src["title"])))
        g.add((ev_uri, DCT.creator, Literal(src["creators"])))
        if src.get("year"):
            g.add((ev_uri, DCT.issued, Literal(str(src["year"]))))
        g.add((ev_uri, QF.claimText, Literal(src["claim_text"])))
        # Sources carried through from specialist packets do not always carry a
        # retrieval_date - that field used to be added by the coordinator, which
        # no longer retypes sources. Today IS the retrieval date, so defaulting
        # is accurate rather than a placeholder.
        g.add((ev_uri, QF.retrievalDate, Literal(
            src.get("retrieval_date") or time.strftime("%Y-%m-%d"), datatype=XSD.date)))
        if src.get("source_type"):
            g.add((ev_uri, QF.sourceType, QF[src["source_type"]]))
        source_role = rp.normalise_source_role(src.get("source_role"))
        role_local = {
            "original": "OriginalSource",
            "foundational": "FoundationalSource",
            "extension": "ExtensionSource",
            "validation": "ValidationSource",
            "implementation": "ImplementationSource",
            "secondary": "SecondarySource",
            "discovery": "DiscoverySource",
            "unclassified": "UnclassifiedSource",
        }[source_role]
        g.add((ev_uri, QF.sourceRole, QF[role_local]))
        if src.get("url"):
            g.add((ev_uri, QF.sourceURL, Literal(src["url"], datatype=XSD.anyURI)))
        g.add((ev_uri, DCT.bibliographicCitation, Literal(_fmt_citation(src))))

    def link_evidence(subject: URIRef, evidence_ref: Optional[str]) -> None:
        if evidence_ref and evidence_ref in evidence_uris:
            g.add((subject, QF.sourceEvidence, evidence_uris[evidence_ref]))

    # --- Model core ---
    g.add((model_uri, RDF.type, QF.QuantitativeModel))
    for t in evidence.get("rdf_types", ["PricingModel"]):
        g.add((model_uri, RDF.type, QF[t]))
    g.add((model_uri, RDFS.label, Literal(evidence["label"], lang="en")))
    g.add((model_uri, SKOS.definition, Literal(evidence["definition"], lang="en")))
    for scope_uri in scope_uris.values():
        g.add((model_uri, QF.hasVariant, scope_uri))
    if evidence.get("model_family"):
        family_local = _require_local_name(evidence["model_family"], "model_family")
        family_uri = QF[family_local]
        g.add((model_uri, QF.modelFamily, family_uri))
        g.add((family_uri, RDF.type, QF.ModelFamily))
        g.add((family_uri, RDFS.label, Literal(_label_for_local_name(family_local), lang="en")))
    if evidence.get("numerical_method"):
        method_local = _require_local_name(evidence["numerical_method"], "numerical_method")
        method_uri = QF[method_local]
        g.add((model_uri, QF.numericalMethod, method_uri))
        g.add((method_uri, RDF.type, QF.NumericalMethod))
        g.add((method_uri, RDFS.label, Literal(_label_for_local_name(method_local), lang="en")))
    if evidence.get("numerical_method_note"):
        g.add((model_uri, RDFS.comment, Literal(evidence["numerical_method_note"], lang="en")))
    for item in evidence.get("applies_to", []):
        curie = (item.get("label") or item.get("value") or item.get("curie")
                 if isinstance(item, dict) else item)
        curie = str(curie).strip()
        admitted = rp.normalise_instrument(curie)
        if admitted is None:
            if re.match(r"^[A-Za-z][A-Za-z0-9-]*:[A-Za-z]", curie):
                raise ValueError(f"{curie!r} is not a FIBO instrument class")
            g.add((model_uri, QF.appliesToText, Literal(str(curie).strip())))
        else:
            g.add((model_uri, QF.appliesTo, _resolve_curie(admitted)))
    if evidence.get("requires_exercise_convention"):
        g.add((model_uri, QF.requiresExerciseConvention, _resolve_curie(evidence["requires_exercise_convention"])))
    if "supports_early_exercise" in evidence:
        g.add((model_uri, QF.supportsEarlyExercise, Literal(bool(evidence["supports_early_exercise"]))))
    for target_local in evidence.get("generalizes", []):
        g.add((model_uri, QF.generalizes, QF[target_local]))
    for target_local in evidence.get("alternative_to", []):
        g.add((model_uri, QF.alternativeTo, QF[target_local]))
    for src in evidence.get("sources", []):
        g.add((model_uri, QF.hasSource, evidence_uris[src["id"]]))

    # --- Inputs / outputs ---
    for kind, prop in (("inputs", QF.hasInput), ("outputs", QF.hasOutput)):
        for item in evidence.get(kind, []):
            item_uri = sub(item["local_name"])
            g.add((model_uri, prop, item_uri))
            g.add((item_uri, RDF.type, QF.ModelInput if kind == "inputs" else QF.ModelOutput))
            for extra in item.get("extra_types", []):
                g.add((item_uri, RDF.type, _resolve_curie(extra)))
            g.add((item_uri, RDFS.label, Literal(item["label"], lang="en")))
            g.add((item_uri, SKOS.definition, Literal(item["definition"], lang="en")))
            if item.get("unit_note"):
                g.add((item_uri, QF.unitNote, Literal(item["unit_note"])))
            if item.get("qudt_unit"):
                g.add((item_uri, QF.qudtUnit, URIRef("http://qudt.org/vocab/unit/" + item["qudt_unit"])))
            qualify_item(item_uri, item)
            link_evidence(item_uri, item.get("evidence_ref"))

    # --- Assumptions / limitations (both carry qf:sourceEvidence + optional extra owl:Class typing) ---
    for kind, prop, cls in (
        ("assumptions", QF.hasAssumption, QF.Assumption),
        ("limitations", QF.hasLimitation, QF.Limitation),
    ):
        for item in evidence.get(kind, []):
            local = item.get("individual_local_name", item["local_name"])
            item_uri = sub(local)
            g.add((model_uri, prop, item_uri))
            g.add((item_uri, RDF.type, cls))
            for extra in item.get("extra_types", []):
                g.add((item_uri, RDF.type, QF[extra]))
            g.add((item_uri, RDFS.label, Literal(item["label"], lang="en")))
            g.add((item_uri, SKOS.definition, Literal(item["definition"], lang="en")))
            qualify_item(item_uri, item)
            link_evidence(item_uri, item.get("evidence_ref"))

    # --- Calibration parameters ---
    for item in evidence.get("calibration_parameters", []):
        item_uri = sub(item["local_name"])
        g.add((model_uri, QF.hasCalibrationParameter, item_uri))
        g.add((item_uri, RDF.type, QF.CalibrationParameter))
        g.add((item_uri, RDFS.label, Literal(item["label"], lang="en")))
        g.add((item_uri, SKOS.definition, Literal(item["definition"], lang="en")))
        if item.get("comment"):
            g.add((item_uri, RDFS.comment, Literal(item["comment"], lang="en")))
        qualify_item(item_uri, item)
        link_evidence(item_uri, item.get("evidence_ref"))

    # --- Equations ---
    for item in evidence.get("equations", []):
        eq_uri = sub(item["local_name"])
        g.add((model_uri, QF.hasEquation, eq_uri))
        g.add((eq_uri, RDF.type, QF.Equation))
        g.add((eq_uri, RDFS.label, Literal(item["label"], lang="en")))
        definition = item.get("description") or item["label"]
        g.add((eq_uri, SKOS.definition, Literal(definition, lang="en")))
        if item.get("latex"):
            g.add((eq_uri, QF.latex, Literal(item["latex"])))
        if item.get("content_mathml"):
            g.add((eq_uri, QF.contentMathML, Literal(item["content_mathml"])))
        if item.get("qualitative_only"):
            g.add((eq_uri, QF.qualitativeOnly, Literal(True)))
        qualify_item(eq_uri, item)
        link_evidence(eq_uri, item.get("evidence_ref"))

    # --- Generalizes evidence (a claim about the relationship itself, not about the target model) ---
    if evidence.get("generalizes_evidence_ref") and evidence.get("generalizes"):
        for target_local in evidence["generalizes"]:
            rel_ev = evidence_uris.get(evidence["generalizes_evidence_ref"])
            if rel_ev is not None:
                g.add((model_uri, QF.sourceEvidence, rel_ev))
        if evidence.get("generalizes_note"):
            g.add((model_uri, RDFS.comment, Literal(evidence["generalizes_note"], lang="en")))

    # --- Implementation ---
    impl = evidence.get("implementation", {"available": False})
    if impl.get("available"):
        impl_uri = sub("Implementation")
        g.add((model_uri, QF.implementedBy, impl_uri))
        g.add((impl_uri, RDF.type, QF.Implementation))
        g.add((impl_uri, RDFS.label, Literal(f"Python implementation for {evidence['label']}", lang="en")))
        g.add((impl_uri, QF.pythonPath, Literal(impl["python_path"])))
        if impl.get("package"):
            g.add((impl_uri, RDFS.comment, Literal(impl["package"])))
        if impl.get("comment"):
            g.add((impl_uri, DCT.description, Literal(impl["comment"])))
    else:
        g.add((model_uri, QF.implementedBy, QF.ImplementationUnavailable))

    g.add((model_uri, QF.reviewStatus, QF.Draft))
    g.add((model_uri, QF.draftedBy, Literal(evidence.get("drafted_by", "quant_model_agent.py"))))

    # Record research gaps IN THE GRAPH, not only in a log file.
    #
    # An absent qf:hasCalibrationParameter is ambiguous: Monte Carlo genuinely
    # has no calibration parameters, while Variance Gamma's were simply never
    # researched because the owning specialist timed out. SHACL cannot tell
    # those apart - it sees the same absence - so the distinction has to be
    # asserted explicitly. A reviewer, the viewer, and validate_provenance()
    # can then all see which fields were never established.
    for field in sorted({str(x) for x in evidence.get("not_determined", []) or []}):
        g.add((model_uri, QF.fieldNotDetermined, Literal(field)))
    # ...and the separate, settled state: a field that is meaningless for this
    # kind of model. Not a gap, and no amount of further research closes it.
    for field in sorted({str(x) for x in evidence.get("not_applicable", []) or []}):
        g.add((model_uri, QF.fieldNotApplicable, Literal(field)))
    coverage = evidence.get("_coverage")
    if isinstance(coverage, dict) and coverage.get("roles_failed"):
        g.add((model_uri, RDFS.comment, Literal(
            "Research coverage incomplete: specialist role(s) "
            f"{sorted(coverage['roles_failed'])} failed, so "
            f"{sorted(evidence.get('not_determined', []))} could not be established "
            "from sources. Resolve before approval.", lang="en")))
    if evidence.get("version"):
        g.add((model_uri, RDFS.comment, Literal(f"Draft schema version {evidence['version']}", lang="en")))

    return g, model_uri


# ---------------------------------------------------------------------
# Offline drafting (evidence already sitting in quant_model_sources/)
# ---------------------------------------------------------------------

def load_evidence_file(model_key: str) -> dict:
    path = qmg.SOURCES_DIR / f"{model_key.replace('-', '_')}.json"
    if not path.exists():
        raise FileNotFoundError(f"No offline evidence file at {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def validate_draft(g: Graph, model_uri: URIRef) -> tuple[bool, list[str], str]:
    """Runs SHACL + provenance validation for one freshly-built draft
    against the vocabulary. Returns (passed, issues, shacl_report)."""

    check_graph = Graph()
    for t in load_ontology():
        check_graph.add(t)
    for t in g:
        check_graph.add(t)

    conforms, shacl_report = validate_shacl(check_graph)
    issues = [] if conforms else [shacl_report]
    issues += validate_provenance(model_uri, check_graph, stage="draft")
    return (len(issues) == 0), issues, shacl_report


def _replace_existing_draft_records(
    drafts: Graph, new_graph: Graph, model_uri: URIRef, evidence: dict,
) -> None:
    """Replace both the canonical URI and a prior query-derived URI safely.

    Live research keeps the original query in ``model_key`` while the identity
    specialist may shorten the final label/URI. That produced two rBergomi
    drafts: the first query-derived URI and the later canonical URI. Replacing
    only a fuzzy label match also made behavior depend on RDF set iteration.

    Controlled model-family/method individuals may be shared by other models,
    so their descriptive triples survive when a non-replaced model still
    references them.
    """
    target_uris = {model_uri}
    model_key = str(evidence.get("model_key") or "").strip()
    if model_key:
        alias_local = rp.safe_identifier(model_key, fallback="QuantModel")
        target_uris.add(QF[alias_local])
        # ``model_key`` is lowercase, while an early URI could preserve an
        # acronym's internal case (rBergomi -> RBergomi). RDF URI comparison is
        # case-sensitive, so locate only a full local-name casefold match—not a
        # fuzzy token match—to retire that mechanically generated alias.
        for candidate in drafts.subjects(RDF.type, QF.QuantitativeModel):
            candidate_local = str(candidate).rsplit("#", 1)[-1]
            if candidate_local.casefold() == alias_local.casefold():
                target_uris.add(candidate)
    target_uris = {
        uri for uri in target_uris
        if (uri, RDF.type, QF.QuantitativeModel) in drafts
    }

    shared_vocabulary: set[URIRef] = set()
    for target in target_uris:
        for prop in (QF.modelFamily, QF.numericalMethod):
            for node in drafts.objects(target, prop):
                if any(owner not in target_uris for owner in drafts.subjects(prop, node)):
                    shared_vocabulary.add(node)

    # Preserve inbound model relationships by redirecting an old alias to the
    # canonical URI before removing the alias record.
    for target in target_uris - {model_uri}:
        for prop in (QF.generalizes, QF.alternativeTo):
            for subject in list(drafts.subjects(prop, target)):
                drafts.remove((subject, prop, target))
                drafts.add((subject, prop, model_uri))

    for target in target_uris:
        for triple in qmg.extract_model_subgraph(drafts, target):
            if triple[0] not in shared_vocabulary:
                drafts.remove(triple)
    for triple in new_graph:
        drafts.add(triple)


def draft_from_evidence(evidence: dict, persist: bool = True) -> dict:
    """Builds, validates, and (if persist) appends one model's draft to
    quant_model_drafts.ttl. Bumps qf:Draft -> qf:NeedsReview if and only
    if validation passes - see module docstring for the lifecycle."""

    g, model_uri = build_draft_graph(evidence)
    passed, issues, shacl_report = validate_draft(g, model_uri)
    if passed:
        g.set((model_uri, QF.reviewStatus, QF.NeedsReview))

    if persist:
        drafts = load_drafts()
        _replace_existing_draft_records(drafts, g, model_uri, evidence)
        qmg._write_drafts(drafts)

    append_research_log({
        "queried_model": evidence["label"],
        "action": "draft",
        "model_key": evidence["model_key"],
        "graph_lookup_result": "not_found_before_drafting",
        "sources_consulted": [s["title"] for s in evidence.get("sources", [])],
        "draft_status": "NeedsReview" if passed else "Draft (validation failed)",
        "validation_result": "pass" if passed else "fail",
        "approval_status": "pending",
        "issues": issues,
    })

    return {
        "model_uri": str(model_uri),
        "review_status": "NeedsReview" if passed else "Draft",
        "validation_passed": passed,
        "issues": issues,
    }


def draft_from_file(model_key: str, persist: bool = True) -> dict:
    return draft_from_evidence(load_evidence_file(model_key), persist=persist)


# The exact JSON shape each enrichable field's `value` must take.
#
# Omitting this was the actual reason the first live enrichment resolved
# nothing. Both specialists SUCCEEDED and returned correct, well-sourced
# findings - the calibration role returned Madan/Carr/Chang's three parameters,
# the method role correctly distinguished the European closed form from the
# PIDE/linear-complementarity treatment needed for early exercise - but both
# returned them as English prose, because nothing ever told them otherwise.
# The deterministic applier could not write prose, so the whole pass was lost.
_INSTRUMENT_CHOICES = ", ".join(
    f'"{curie}"' for curie in rp.INSTRUMENT_CLASS_CURIES
)

_FIELD_VALUE_SHAPES: dict[str, str] = {
    "label":
        '"value" MUST be the exact, human-readable model name as one JSON string.',
    "definition":
        '"value" MUST be one concise JSON string defining this exact model.',
    "inputs":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"ForwardRateCurve","label":"forward-rate curve",'
        '"definition":"one sentence"}]. Do NOT return prose outside the array.',
    "outputs":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"DerivativeValue","label":"derivative value",'
        '"definition":"one sentence"}]. Do NOT return prose outside the array.',
    "assumptions":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"NoArbitrage","label":"no arbitrage",'
        '"definition":"one sentence"}]. Do NOT return prose outside the array.',
    "equations":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"ModelDynamics","label":"model dynamics",'
        '"description":"one sentence","latex":"..."}]. If a formula cannot be '
        'verified, omit latex and set qualitative_only=true; never invent notation.',
    "calibration_parameters":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"Sigma","label":"volatility (sigma)","definition":"one sentence"}]. '
        'local_name must be short ASCII PascalCase. Do NOT return prose.',
    "requires_exercise_convention":
        '"value" MUST be exactly one of the two strings '
        '"fibo-sec-dbt-ex:EuropeanExerciseConvention" or '
        '"fibo-sec-dbt-ex:AmericanExerciseConvention". Do NOT return prose. '
        'If the base model is European-only, choose European and put any nuance about '
        'early-exercise extensions in claim_text on the source instead.',
    "supports_early_exercise":
        '"value" MUST be the JSON boolean true or false (not a string, not a sentence). '
        'Judge the BASE model as published, not later extensions. Return a Boolean only '
        'when the cited source explicitly says the base model/method can or cannot value '
        'American or early-exercise claims. A paper that merely prices European options, '
        'or says American exercise was not considered, is NOT evidence for false; omit the '
        'claim so the field remains not_determined.',
    "model_family":
        '"value" MUST be a short ASCII PascalCase identifier, e.g. "LevyProcess".',
    "numerical_method":
        '"value" MUST be a short ASCII PascalCase identifier, e.g. "FourierInversion".',
    "limitations":
        '"value" MUST be a JSON array of objects: '
        '[{"local_name":"SlowConvergence","label":"...","definition":"..."}].',
    "applies_to":
        '"value" MUST be a JSON array of short instrument names or FIBO CURIEs. '
        'Use a FIBO class from the permitted list when one is an exact match; '
        'otherwise preserve the source wording as a short name such as '
        '"interest-rate derivatives", "caplets", "caps", "floors", or '
        '"swaptions". Do not add a broader or adjacent FIBO class merely because '
        'it sounds related: for example, source wording "index options" must stay '
        '"index options" and must not be paired with EquityOption unless the source '
        'itself supports equity options. Return at most four names and never invent a class URI. '
        f'Permitted FIBO classes when applicable: {_INSTRUMENT_CHOICES}.',
}

_EXERCISE_CONVENTION_ALIASES = {
    "european": "fibo-sec-dbt-ex:EuropeanExerciseConvention",
    "americanexerciseconvention": "fibo-sec-dbt-ex:AmericanExerciseConvention",
    "european exercise": "fibo-sec-dbt-ex:EuropeanExerciseConvention",
    "americanexercise": "fibo-sec-dbt-ex:AmericanExerciseConvention",
    "american": "fibo-sec-dbt-ex:AmericanExerciseConvention",
    "americanexerciseconventions": "fibo-sec-dbt-ex:AmericanExerciseConvention",
    "europeanexerciseconvention": "fibo-sec-dbt-ex:EuropeanExerciseConvention",
}


def _normalize_exercise_convention(value) -> Optional[str]:
    """Map a permitted answer onto the FIBO CURIE, or reject.

    Normalizing "European" to the CURIE is a mechanical mapping, not an
    invention. A prose paragraph is neither, and is rejected - a previous
    version merely checked for a colon, which a sentence like
    "...solved differently for each: the base model..." satisfies, crashing
    _resolve_curie and aborting the entire enrichment pass.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text in _EXERCISE_CONVENTION_ALIASES.values():
        return text
    key = text.lower().strip(" .")
    if key in _EXERCISE_CONVENTION_ALIASES:
        return _EXERCISE_CONVENTION_ALIASES[key]
    # Anything longer than a short label is prose, not an identifier.
    return None


def _coerce_bool(value) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    return None


def _coerce_parameter_list(value) -> list[dict]:
    """Accept the shapes an agent plausibly returns for a parameter list, but
    never parse prose - a sentence is not a parameter list, and guessing where
    one parameter ends and the next begins would be inventing structure."""
    if not isinstance(value, list):
        return []
    out: list[dict] = []
    for item in value:
        if isinstance(item, str) and item.strip() and len(item) <= 60:
            local = re.sub(r"[^A-Za-z0-9]", "", item.title())
            if local:
                out.append({"local_name": local, "label": item.strip()})
        elif isinstance(item, dict):
            local = (item.get("local_name") or item.get("name")
                     or item.get("symbol") or item.get("parameter"))
            if local:
                out.append({"local_name": re.sub(r"[^A-Za-z0-9]", "", str(local).title()),
                            "label": item.get("label") or str(local),
                            "definition": item.get("definition") or item.get("description") or ""})
    return out


def _apply_enrichment(g: Graph, model_uri: URIRef, field: str, value,
                      evidence_uri: Optional[URIRef]) -> bool:
    """Write one researched field into an existing draft graph.

    Deliberately a bounded switch over the declared research fields rather than
    a general JSON->RDF merge: drafts do not retain the evidence JSON they were
    built from, so a second pass cannot simply re-run build_draft_graph. Keeping
    the writable surface small and explicit is what stops an enrichment/refiner
    pass from rewriting parts of a record nobody asked it to touch.
    """
    model_local = str(model_uri).rsplit("#", 1)[-1]

    def remove_owned(prop: URIRef) -> None:
        for old_uri in list(g.objects(model_uri, prop)):
            g.remove((model_uri, prop, old_uri))
            # Every item written here is model-namespaced.  Refuse to erase a
            # shared/external node if a hand-edited graph ever points at one.
            if str(old_uri).startswith(f"{QF}{model_local}_"):
                g.remove((old_uri, None, None))

    def qualify(item_uri: URIRef, item: dict) -> None:
        valid_under = item.get("valid_under")
        if valid_under:
            scope_local = _require_local_name(str(valid_under), "valid_under")
            scope_uri = QF[f"{model_local}_{scope_local}"]
            g.add((scope_uri, RDF.type, QF.ModelScope))
            if not list(g.objects(scope_uri, RDFS.label)):
                g.add((scope_uri, RDFS.label, Literal(
                    _label_for_local_name(scope_local), lang="en")))
            g.add((item_uri, QF.validUnder, scope_uri))
        for other in item.get("incompatible_with", []) or []:
            other_local = _require_local_name(str(other), "incompatible_with")
            g.add((item_uri, QF.incompatibleWith,
                   QF[f"{model_local}_{other_local}"]))

    if field == "label":
        if not _claim_value_shape_valid(field, value):
            return False
        g.set((model_uri, RDFS.label, Literal(value.strip(), lang="en")))
        return True
    if field == "definition":
        if not _claim_value_shape_valid(field, value):
            return False
        g.set((model_uri, SKOS.definition, Literal(value.strip(), lang="en")))
        return True
    if field in {"inputs", "outputs", "assumptions", "limitations"}:
        if not _claim_value_shape_valid(field, value):
            return False
        prop, cls = {
            "inputs": (QF.hasInput, QF.ModelInput),
            "outputs": (QF.hasOutput, QF.ModelOutput),
            "assumptions": (QF.hasAssumption, QF.Assumption),
            "limitations": (QF.hasLimitation, QF.Limitation),
        }[field]
        remove_owned(prop)
        for item in value:
            local = _require_local_name(item["local_name"], field)
            uri = QF[f"{model_local}_{local}"]
            g.add((model_uri, prop, uri))
            g.add((uri, RDF.type, cls))
            g.add((uri, RDFS.label, Literal(item["label"], lang="en")))
            g.add((uri, SKOS.definition, Literal(item["definition"], lang="en")))
            qualify(uri, item)
            if evidence_uri is not None:
                g.add((uri, QF.sourceEvidence, evidence_uri))
        return True
    if field == "equations":
        if not _claim_value_shape_valid(field, value):
            return False
        remove_owned(QF.hasEquation)
        for item in value:
            local = _require_local_name(item["local_name"], field)
            uri = QF[f"{model_local}_{local}"]
            g.add((model_uri, QF.hasEquation, uri))
            g.add((uri, RDF.type, QF.Equation))
            g.add((uri, RDFS.label, Literal(item["label"], lang="en")))
            g.add((uri, SKOS.definition, Literal(
                item.get("description") or item["label"], lang="en")))
            if item.get("latex"):
                g.add((uri, QF.latex, Literal(item["latex"])))
            if item.get("content_mathml"):
                g.add((uri, QF.contentMathML, Literal(item["content_mathml"])))
            if item.get("qualitative_only"):
                g.add((uri, QF.qualitativeOnly, Literal(True)))
            qualify(uri, item)
            if evidence_uri is not None:
                g.add((uri, QF.sourceEvidence, evidence_uri))
        return True
    if field == "calibration_parameters":
        items = _coerce_parameter_list(value)
        if not items:
            return False
        # Enrichment is a replacement for a field explicitly marked missing or
        # invalid, not an append. Keeping stale generic Parameter1 nodes beside
        # a corrected H/Eta/Rho list made the graph internally contradictory.
        remove_owned(QF.hasCalibrationParameter)
        wrote = False
        for item in items:
            if not item.get("local_name"):
                continue
            local = _require_local_name(item["local_name"], "calibration_parameter")
            uri = QF[f"{model_local}_{local}"]
            g.add((model_uri, QF.hasCalibrationParameter, uri))
            g.add((uri, RDF.type, QF.CalibrationParameter))
            g.add((uri, RDFS.label, Literal(item.get("label") or local, lang="en")))
            if item.get("definition"):
                g.add((uri, SKOS.definition, Literal(item["definition"], lang="en")))
            qualify(uri, item)
            if evidence_uri is not None:
                g.add((uri, QF.sourceEvidence, evidence_uri))
            wrote = True
        return wrote
    if field == "applies_to":
        values = value if isinstance(value, list) else [value]
        values = [str(item.get("label") or item.get("value") or item.get("curie"))
                  if isinstance(item, dict) else str(item)
                  for item in values]
        values = list(dict.fromkeys(item.strip() for item in values if item.strip()))
        if not values or any(
            re.match(r"^[A-Za-z][A-Za-z0-9-]*:[A-Za-z]", item)
            and rp.normalise_instrument(item) is None
            for item in values
        ):
            return False
        remove_owned(QF.appliesTo)
        remove_owned(QF.appliesToText)
        wrote = False
        for value_text in values:
            curie = rp.normalise_instrument(value_text)
            if curie:
                g.add((model_uri, QF.appliesTo, _resolve_curie(curie)))
            else:
                g.add((model_uri, QF.appliesToText, Literal(value_text)))
            wrote = True
        return wrote
    if field == "requires_exercise_convention":
        curie = _normalize_exercise_convention(value)
        if curie is None:
            return False
        g.set((model_uri, QF.requiresExerciseConvention, _resolve_curie(curie)))
        return True
    if field == "supports_early_exercise":
        flag = _coerce_bool(value)
        if flag is None:
            return False
        g.set((model_uri, QF.supportsEarlyExercise, Literal(flag)))
        return True
    if field in ("model_family", "numerical_method"):
        if not isinstance(value, str):
            return False
        local = _require_local_name(value, field)
        uri = QF[local]
        prop, cls = ((QF.modelFamily, QF.ModelFamily) if field == "model_family"
                     else (QF.numericalMethod, QF.NumericalMethod))
        g.set((model_uri, prop, uri))
        g.add((uri, RDF.type, cls))
        if not list(g.objects(uri, RDFS.label)):
            g.add((uri, RDFS.label, Literal(_label_for_local_name(local), lang="en")))
        return True
    return False


async def enrich_draft(query: str, *, specialist_runner=None) -> dict:
    """Second pass: close the gaps a first pass declared.

    The first pass establishes identity, mechanics and sources - the things that
    make a record exist at all - and DECLARES whatever it could not determine.
    This pass reads those declarations as a work queue, runs one targeted
    specialist per owning role, writes back what it finds, and clears only the
    markers it actually resolved.

    Three properties that matter:
      - it is resumable. A gap that survives this pass stays declared, so the
        pass can be run again, or handed to a human, without losing state.
      - it is targeted. It searches for the specific missing fields rather than
        re-researching the whole model, which is what made the single broad
        pass exhaust its budget.
      - it never invents. A field it cannot source stays declared, exactly as
        before - enrichment can only ever turn `not_determined` into evidence,
        never into a guess.
    """
    drafts = load_drafts()
    model_uri = find_model(drafts, query)
    if model_uri is None:
        return {"ok": False, "error": f"No draft model matches {query!r}."}

    gaps = sorted(str(o) for o in drafts.objects(model_uri, QF.fieldNotDetermined))
    if not gaps:
        return {"ok": True, "model": str(model_uri), "gaps": [], "note": "nothing to enrich"}

    model_label = str(next(drafts.objects(model_uri, RDFS.label), query))
    model_local = str(model_uri).rsplit("#", 1)[-1]

    # Which roles own the outstanding gaps (deduplicated - three gaps often map
    # to one role, and running it once is both cheaper and more coherent).
    roles: dict[str, list[str]] = {}
    for field in gaps:
        primary, fallback = _FIELD_OWNERS.get(field, ((), ()))
        for role in (primary or fallback):
            roles.setdefault(role, []).append(field)
            break

    runner = specialist_runner or _run_research_specialist
    resolved: list[str] = []
    still_missing: list[str] = []

    for role, fields in sorted(roles.items()):
        shapes = " ".join(f"For field '{f}': {_FIELD_VALUE_SHAPES[f]}"
                          for f in fields if f in _FIELD_VALUE_SHAPES)
        brief = (f"ONLY find these specific fields for the model: {fields}. "
                 "Return one claim per field, each with an evidence_ref. "
                 f"VALUE FORMAT IS MANDATORY - {shapes} "
                 "Put explanation and nuance in the source's claim_text, never in `value`; "
                 "a prose `value` cannot be stored and the finding will be discarded. "
                 "If a field genuinely is not addressed by the literature, omit it rather "
                 "than guessing - an unfound field stays flagged for a human, which is a "
                 "better outcome than a plausible invention.")
        # Field-level query, not the role-level one: this pass knows exactly
        # which fact is missing, so it should search for that fact.
        search = _enrichment_search_instruction(model_label, fields)
        packet = await runner(model_label, role, brief, search_override=search)
        _log_research_pipeline("enrich_specialist", model_label, role=role,
                               fields=fields, error=packet.get("error"),
                               claims=len(packet.get("claims", []) or []))
        if packet.get("error"):
            still_missing.extend(fields)
            continue

        # Attach any new sources first so claims can reference them.
        evidence_uris: dict[str, URIRef] = {}
        for src in packet.get("sources", []) or []:
            if not isinstance(src, dict) or not src.get("id"):
                continue
            ev_uri = QF[f"{model_local}_Evidence_{_slug(str(src['id']))}"]
            evidence_uris[str(src["id"])] = ev_uri

            # An enrichment source id can collide with one the FIRST pass
            # already recorded (both slugify "Kou 2002" the same way). If the
            # evidence node already exists, link to it and leave its metadata
            # alone: re-adding produced a SECOND qf:retrievalDate and broke
            # maxCount 1, and overwriting would rewrite when the source was
            # originally consulted, which is not this pass's fact to change.
            if (ev_uri, RDF.type, QF.Evidence) not in drafts:
                drafts.add((ev_uri, RDF.type, QF.Evidence))
                drafts.add((ev_uri, DCT.title, Literal(src.get("title", ""))))
                if src.get("creators"):
                    drafts.add((ev_uri, DCT.creator, Literal(src["creators"])))
                if src.get("claim_text"):
                    drafts.add((ev_uri, QF.claimText, Literal(src["claim_text"])))
                if src.get("url"):
                    drafts.add((ev_uri, QF.sourceURL, Literal(src["url"], datatype=XSD.anyURI)))
                drafts.add((ev_uri, QF.retrievalDate, Literal(
                    time.strftime("%Y-%m-%d"), datatype=XSD.date)))
            drafts.add((model_uri, QF.hasSource, ev_uri))

        for claim in packet.get("claims", []) or []:
            if not isinstance(claim, dict):
                continue
            field = str(claim.get("field", ""))
            if field not in fields:
                _log_research_pipeline(
                    "enrich_claim_off_target", model_label, role=role,
                    claim_field=field, wanted=fields)
                continue
            ev_uri = evidence_uris.get(str(claim.get("evidence_ref", "")))
            try:
                applied = _apply_enrichment(drafts, model_uri, field, claim.get("value"), ev_uri)
            except Exception as exc:  # noqa: BLE001
                # One malformed claim must not abort the pass. A prose value
                # whose text happened to contain a colon previously reached
                # _resolve_curie and raised, losing every other finding in the
                # same run - including a correct calibration answer.
                _log_research_pipeline(
                    "enrich_claim_error", model_label, role=role, field=field,
                    error_type=type(exc).__name__, error=str(exc)[:300])
                applied = False
            if applied:
                drafts.remove((model_uri, QF.fieldNotDetermined, Literal(field)))
                resolved.append(field)
            else:
                # A claim that arrives but cannot be written is the same class
                # of silent failure this whole change exists to remove: the
                # research succeeded and the result was dropped without a word.
                # Log the shape so the mismatch between what the agent returns
                # and what the applier expects is visible.
                _log_research_pipeline(
                    "enrich_claim_rejected", model_label, role=role, field=field,
                    value_type=type(claim.get("value")).__name__,
                    value_preview=repr(claim.get("value"))[:400],
                    had_evidence=ev_uri is not None,
                    evidence_ref=str(claim.get("evidence_ref", ""))[:60])

        still_missing.extend(f for f in fields if f not in resolved)

    if resolved:
        drafts.add((model_uri, RDFS.comment, Literal(
            f"Enrichment pass resolved {sorted(set(resolved))}; "
            f"{sorted(set(still_missing))} remain undetermined.", lang="en")))
        qmg._write_drafts(drafts)

    append_research_log({
        "queried_model": query, "action": "enrich", "model_key": model_local,
        "gaps_before": gaps, "resolved": sorted(set(resolved)),
        "still_missing": sorted(set(still_missing)),
        "approval_status": "blocked" if still_missing else "unblocked_by_this_change",
    })
    return {"ok": True, "model": str(model_uri), "gaps_before": gaps,
            "resolved": sorted(set(resolved)), "still_missing": sorted(set(still_missing))}


def flag_research_gap(query: str, fields: list[str], *, reason: str = "",
                      clear: bool = False,
                      values: Optional[dict] = None) -> dict:
    """Record (or resolve) qf:fieldNotDetermined markers on an existing draft.

    Two uses, both part of the human-review loop:

      flag-gap   annotate a draft whose research left a field unestablished.
                 Needed for drafts written BEFORE coverage tracking existed -
                 their gaps are real but were never recorded, so they currently
                 look complete.
      clear-gap  a reviewer has established the field from a source and is
                 closing the gap, which unblocks approval. Pass ``values`` to
                 record WHAT they established; without it the marker is merely
                 removed and an enrichable field stays absent, which fails the
                 approval shapes on the next breath and tells the reviewer
                 nothing about why.

    A value is written through _apply_enrichment - the same validated path the
    research pipeline uses - so a reviewer cannot put a shape into the graph
    that the pipeline itself would have rejected. A field whose value will not
    apply keeps its marker rather than being silently cleared.

    Deliberately a command rather than a hand edit of the Turtle: it goes
    through the same load/serialize path, and it leaves a research-log entry, so
    "who decided this field was fine" stays answerable.
    """
    drafts = load_drafts()
    model_uri = find_model(drafts, query)
    if model_uri is None:
        return {"ok": False, "error": f"No draft model matches {query!r}."}

    before = sorted(str(o) for o in drafts.objects(model_uri, QF.fieldNotDetermined))
    supplied = dict(values or {})
    rejected: list[str] = []
    applied: list[str] = []
    for field in fields:
        if clear and field in supplied:
            # _apply_enrichment RAISES on prose where an identifier is
            # required. A reviewer typing a sentence should get the same
            # bounded rejection a specialist does, not a traceback.
            try:
                written = _apply_enrichment(drafts, model_uri, field, supplied[field], None)
            except (ValueError, TypeError):
                written = False
            if written:
                applied.append(field)
            else:
                rejected.append(field)
                continue
        triple = (model_uri, QF.fieldNotDetermined, Literal(field))
        drafts.remove(triple) if clear else drafts.add(triple)
    if rejected:
        return {"ok": False, "model": str(model_uri), "before": before,
                "error": f"values rejected for {rejected} - see _FIELD_VALUE_SHAPES"}
    if applied and reason:
        for field in applied:
            drafts.add((model_uri, RDFS.comment, Literal(
                f"Reviewer resolved {field} = {supplied[field]!r}: {reason}", lang="en")))
    if reason:
        drafts.add((model_uri, RDFS.comment, Literal(
            f"{'Gap resolved' if clear else 'Research gap recorded'}: "
            f"{sorted(fields)} - {reason}", lang="en")))
    qmg._write_drafts(drafts)

    after = sorted(str(o) for o in drafts.objects(model_uri, QF.fieldNotDetermined))
    append_research_log({
        "queried_model": query, "action": "clear_gap" if clear else "flag_gap",
        "model_key": str(model_uri).rsplit("#", 1)[-1],
        "fields": sorted(fields), "reason": reason,
        "values_applied": {field: supplied[field] for field in applied},
        "not_determined_before": before, "not_determined_after": after,
        "approval_status": "blocked" if after else "unblocked_by_this_change",
    })
    return {"ok": True, "model": str(model_uri), "before": before, "after": after,
            "values_applied": {field: supplied[field] for field in applied}}


def approve(query: str, approver: str, notes: str = "") -> qmg.PromotionResult:
    return _promote(query, approver, notes)


# ---------------------------------------------------------------------
# Live evidence collection (requires claude_agent_sdk auth + network).
# Tests inject deterministic field packets; production collectors only retrieve
# claims and never compile JSON or write RDF.
# ---------------------------------------------------------------------

def _research_record_issues(record: dict) -> list[str]:
    """Check the JSON contract before deterministic RDF construction.

    SHACL catches graph shape after construction. This earlier check catches
    incomplete agent output while it is still ordinary JSON, which makes the
    nested researcher retry only the missing evidence instead of constructing
    a graph with silently absent downstream fields.
    """
    issues: list[str] = []

    # A record splits into what makes it a RECORD AT ALL and what makes it
    # COMPLETE. Pass 1 must produce the former; the latter can be filled by a
    # targeted enrichment pass (see enrich_draft). Demanding everything up front
    # is what pressured the coordinator into inventing exercise conventions.
    core_required = ("uri_local_name", "label", "definition", "sources",
                     "inputs", "outputs", "assumptions", "equations",
                     "implementation")
    enrichable = ("model_family", "numerical_method", "limitations",
                  "requires_exercise_convention", "supports_early_exercise",
                  "calibration_parameters", "applies_to")
    required = core_required + enrichable

    # Fields the research stage proved it could not establish. These are allowed
    # to be absent - that is the whole point of declaring them - but the record
    # must SAY so rather than omitting them silently.
    not_determined = {str(x) for x in record.get("not_determined", [])
                      if isinstance(record.get("not_determined"), list)}
    # ...and fields that are meaningless for this kind of model. Also allowed
    # to be absent, but for a different and permanent reason, so they are not
    # folded into the gap list a reviewer is asked to close.
    not_applicable = {str(x) for x in record.get("not_applicable", [])
                      if isinstance(record.get("not_applicable"), list)}
    overlap = sorted(not_determined & not_applicable)
    if overlap:
        issues.append(f"gap_and_inapplicable:{','.join(overlap)}")

    for key in required:
        if key in not_applicable:
            continue  # settled: this kind of model has no such field
        if key in not_determined:
            continue  # a declared, recorded gap, not a silent omission
        if key not in record or record[key] in (None, "", [], {}):
            if key in enrichable:
                # Not an error: an enrichable field that pass 1 could not
                # establish becomes a DECLARED gap, which the draft carries as
                # qf:fieldNotDetermined and a later enrichment pass can close.
                # The alternative - rejecting the whole record - throws away
                # good identity and mechanics evidence over a missing detail.
                not_determined.add(key)
            else:
                issues.append(f"missing:{key}")
    record["not_determined"] = sorted(not_determined - not_applicable)
    record["not_applicable"] = sorted(not_applicable)

    # A field cannot be both meaningless and asserted.
    for key in sorted(not_applicable):
        if record.get(key) not in (None, "", [], {}):
            issues.append(f"inapplicable_but_asserted:{key}")

    # The fabrication guard. A field whose owning specialists ALL failed must not
    # come back carrying a confident value: that value cannot have come from
    # evidence, only from the coordinator's priors. This is the check that would
    # have caught Variance Gamma asserting European exercise and
    # supportsEarlyExercise=false after its `method` specialist timed out.
    coverage = record.get("_coverage")
    if isinstance(coverage, dict):
        for field, state in (coverage.get("fields") or {}).items():
            if state != "not_determined":
                continue
            if field in _EVIDENCE_ONLY_FIELDS and record.get(field) not in (None, "", [], {}):
                if field not in not_determined:
                    issues.append(f"unbacked:{field}")
    for key in ("uri_local_name", "model_family", "numerical_method"):
        if key in record and (not isinstance(record[key], str) or
                              not _SAFE_LOCAL_NAME.fullmatch(record[key])):
            issues.append(f"invalid_identifier:{key}")
    for key in ("inputs", "outputs", "assumptions", "equations", "sources"):
        if key in record and (not isinstance(record[key], list) or not record[key]):
            issues.append(f"empty_or_invalid:{key}")
    source_ids = {
        source.get("id") for source in record.get("sources", [])
        if isinstance(source, dict)
    }
    if record.get("drafted_by") == "deterministic-research-compiler":
        source_by_id = {
            source.get("id"): source for source in record.get("sources", [])
            if isinstance(source, dict) and source.get("id")
        }
        field_evidence = (
            record["_field_evidence"]
            if isinstance(record.get("_field_evidence"), dict) else {}
        )

        def _supported(field: str, gate) -> bool:
            return any(
                ref in source_by_id and gate(record[field], source_by_id[ref])
                for ref in field_evidence.get(field, [])
            )

        # Both exercise fields are evidence-only. They were not always gated
        # alike: a Discounted Cash Flow draft correctly left
        # supports_early_exercise undetermined and, in the same record,
        # asserted a European exercise convention for a model that is not an
        # option model at all and whose own cited source says valuing options
        # needs a technique other than DCF.
        if isinstance(record.get("supports_early_exercise"), bool) and not _supported(
                "supports_early_exercise", rp.early_exercise_evidence_is_explicit):
            issues.append("unsupported_semantics:supports_early_exercise")
        if record.get("requires_exercise_convention") and not _supported(
                "requires_exercise_convention",
                rp.exercise_convention_evidence_is_explicit):
            issues.append("unsupported_semantics:requires_exercise_convention")
    for group in ("assumptions", "limitations", "equations"):
        for item in record.get(group, []):
            if not isinstance(item, dict) or not item.get("evidence_ref"):
                issues.append(f"unlinked_evidence:{group}")
            elif item["evidence_ref"] not in source_ids:
                issues.append(f"unknown_evidence_ref:{group}:{item['evidence_ref']}")
    seen_source_ids: set[str] = set()
    for index, source in enumerate(record.get("sources", [])):
        if not isinstance(source, dict):
            issues.append(f"incomplete:source:{index}:not_an_object")
            continue
        source_id = str(source.get("id") or index)
        source_type = str(source.get("source_type") or "").replace(" ", "").lower()
        required_source_fields = ("id", "title", "creators", "url", "claim_text", "source_role")
        if source_type != "aioverview":
            required_source_fields = (*required_source_fields, "year")
        for field in required_source_fields:
            if not source.get(field):
                issues.append(f"incomplete:source:{source_id}:{field}")
        if source.get("source_role") not in rp.SOURCE_ROLES:
            issues.append(f"invalid:source:{source_id}:source_role")
        if source_id in seen_source_ids:
            issues.append(f"duplicate:source:{source_id}")
        seen_source_ids.add(source_id)
    if not isinstance(record.get("implementation"), dict):
        issues.append("invalid:implementation")
    return sorted(set(issues))


_SPECIALIST_BRIEFS = {
    "identity": "Find the exact model identity, original scholarly publication (a peer-reviewed paper, or an academic book/chapter where that is where the model is documented), authors, year, pages, DOI/URL, and model family. Reject related models.",
    "mechanics": "Find the definition, governing equation or dynamics, assumptions, required inputs, and produced outputs. Use qualitative_only when the source does not safely expose a formula.",
    "method": "Find the numerical/pricing method and the exercise convention (European/American) the model is applied under. Distinguish the model from an implementation of it.",
    "calibration": "Find the calibration parameters the model is fitted with, and how they are estimated. If the sources genuinely do not discuss calibration, say so explicitly rather than returning nothing.",
    "limitations": "Find documented limitations, scope, failure modes, and practical limitations. Link every claim to a source id.",
}

# A broad specialist still has a narrow, explicit output surface. Supplying
# the same field contract here that targeted enrichment already receives keeps
# malformed prose out of the JSON checkpoint instead of asking the compiler to
# guess structure later.
# Fields whose value must be visible in the cited source's own words. A
# Discounted Cash Flow draft asserted a European exercise convention for a
# model that prices no options at all, because only the early-exercise half of
# this pair was ever gated.
_EXERCISE_EVIDENCE_GATES = {
    "supports_early_exercise": rp.early_exercise_evidence_is_explicit,
    "requires_exercise_convention": rp.exercise_convention_evidence_is_explicit,
}


_ROLE_OUTPUT_FIELDS: dict[str, tuple[str, ...]] = {
    "identity": ("label", "model_family"),
    "mechanics": ("definition", "equations", "assumptions", "inputs", "outputs"),
    "method": (
        "numerical_method", "requires_exercise_convention",
        "supports_early_exercise", "applies_to",
    ),
    "calibration": ("calibration_parameters",),
    "limitations": ("limitations",),
}

# Which specialist roles can supply each downstream field, in preference order.
#
# This mapping is what makes a research GAP distinguishable from a research
# FINDING. Two live runs (Kou, Variance Gamma) both lost the same two roles to
# timeout/budget, and because `calibration_parameters` had exactly one possible
# owner, the resulting record showed zero calibration parameters - which reads
# as "this model has none" rather than "nobody ever looked". Declaring more than
# one owner gives the evidence a second chance; declaring owners AT ALL is what
# lets _coverage_report() tell the two cases apart afterwards.
# Each entry is (primary_owners, fallback_owners).
#
# The split matters, and a test caught the reason. Only a PRIMARY owner - a role
# whose brief explicitly tells it to hunt for the field - can confirm that the
# field is genuinely absent. A fallback may happen to mention it (and if it
# does, the field is populated), but a successful fallback run says nothing
# about absence: `mechanics` never went looking for calibration parameters, so
# "mechanics succeeded and did not mention calibration" is not evidence that the
# model has none. Treating fallbacks as confirming would have re-created the
# exact bug this whole change exists to fix, one level further in.
_FIELD_OWNERS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "label": (("identity",), ("mechanics",)),
    "definition": (("mechanics",), ("identity",)),
    "model_family": (("identity",), ("mechanics",)),
    "sources": (("identity", "mechanics", "method", "calibration", "limitations"), ()),
    "inputs": (("mechanics",), ("method",)),
    "outputs": (("mechanics",), ("method",)),
    "assumptions": (("mechanics",), ("limitations",)),
    "equations": (("mechanics",), ("method",)),
    "limitations": (("limitations",), ("mechanics",)),
    "numerical_method": (("method",), ("mechanics",)),
    "requires_exercise_convention": (("method",), ("limitations",)),
    "supports_early_exercise": (("method",), ("limitations",)),
    "calibration_parameters": (("calibration",), ("method", "mechanics")),
    "applies_to": (("method",), ("mechanics",)),
}

# Fields a coordinator must never infer on its own. If every owning role failed,
# these are reported as not-determined instead of being filled from priors -
# see _coverage_report and the `not_determined` contract key.
_EVIDENCE_ONLY_FIELDS = frozenset({
    "requires_exercise_convention", "supports_early_exercise",
    "calibration_parameters", "numerical_method", "model_family",
    "applies_to",
})

# Per-role search templates. Previously `identity` received a single broad
# template asking for the WHOLE schema (definition, equations, assumptions,
# family, inputs, outputs, exercise treatment, methods, calibration, limitations
# AND publication details) while every other role got the one-line fallback
# "Search specifically for the {role} evidence for X". That is backwards: the
# narrowest role did the widest search and blew its budget, and the roles that
# needed precise queries got vague ones.
_ROLE_QUERY_TEMPLATES: dict[str, str] = {
    "identity": (
        "Find the original scholarly publication introducing the {model} model - a peer-reviewed paper, or an academic book or chapter where that is the literature: "
        "authors, year, pages, and DOI. Prefer the paper that "
        "first defines the model over later surveys. Exclude unrelated models."
    ),
    "mechanics": (
        "Find scholarly sources - peer-reviewed papers or academic books/chapters - describing the {model} model's definition, its "
        "stochastic process or governing equations, its stated assumptions, and the "
        "inputs it requires and outputs it produces."
    ),
    "method": (
        "Find scholarly sources - peer-reviewed papers or academic books/chapters - describing how the {model} model is actually "
        "evaluated: the numerical or pricing method (closed form, Fourier/characteristic "
        "function, lattice, PDE, or simulation), which instrument it is used to price, and "
        "whether it is applied to European or American exercise."
    ),
    "calibration": (
        "Find scholarly sources - peer-reviewed papers or academic books/chapters - describing calibration of the {model} model: which "
        "parameters are fitted, what each parameter controls, and how they are estimated "
        "from market data."
    ),
    "limitations": (
        "Find scholarly sources - peer-reviewed papers or academic books/chapters - documenting limitations, failure modes, scope "
        "restrictions, and practical difficulties of the {model} model."
    ),
}


# Per-FIELD search queries, used by the enrichment pass.
#
# _ROLE_QUERY_TEMPLATES above are for the first pass, where a role is hunting a
# whole area. Enrichment is chasing one named field that a previous run failed
# to establish, and sending the broad role query for that is a waste of the
# retry: asking "how is this model evaluated" when what is missing is the
# calibration parameter list searches for the wrong thing. These go into the
# Consensus query directly, and into the WebSearch fallback if Consensus
# returns no exact-model paper.
_FIELD_QUERY_TEMPLATES: dict[str, str] = {
    "label": (
        "What is the exact canonical name of the {model} model, and which original "
        "peer-reviewed paper introduced it?"
    ),
    "definition": (
        "How does peer-reviewed literature define the {model} model? Distinguish this "
        "exact model from its parent family and later extensions."
    ),
    "inputs": (
        "Which state variables, market data, curves, and contract terms are explicit inputs "
        "to the {model} model?"
    ),
    "outputs": (
        "Which quantities does the {model} model produce or price according to the literature?"
    ),
    "assumptions": (
        "Which mathematical and financial assumptions define the {model} model in the "
        "original or authoritative peer-reviewed literature?"
    ),
    "equations": (
        "What stochastic dynamics or governing equations define the {model} model? Quote no "
        "formula unless its notation can be verified from a peer-reviewed source."
    ),
    "calibration_parameters": (
        "Which parameters of the {model} model are calibrated to market data, what does each "
        "parameter control, and how are they estimated? Prefer the original paper's parameter "
        "definition or an empirical calibration study that lists the parameters explicitly."
    ),
    "requires_exercise_convention": (
        "Is the {model} model applied to European-exercise options, American-exercise options, "
        "or both? Include papers that price American or early-exercise options under this model."
    ),
    "supports_early_exercise": (
        "Does the original peer-reviewed publication for the {model} model explicitly value "
        "American-style options or include an early-exercise premium, free boundary, or optimal-"
        "stopping step? A journal paper whose title or abstract explicitly says the method values "
        "American options is direct evidence. Prefer that original journal article, never SSRN, "
        "a preprint, or a later extension. Return false only when a peer-reviewed source explicitly "
        "limits the base method to European exercise."
    ),
    "model_family": (
        "What class of stochastic process does the {model} model belong to - Levy process, "
        "jump-diffusion, stochastic volatility, short-rate, or forward-rate?"
    ),
    "numerical_method": (
        "What numerical or analytical method prices options under the {model} model - closed "
        "form, Fourier or characteristic-function inversion, Laplace transform, PDE, lattice, "
        "or Monte Carlo simulation?"
    ),
    "limitations": (
        "What limitations, failure modes, empirical shortcomings, or practical difficulties of "
        "the {model} model are documented in the literature?"
    ),
    "applies_to": (
        "What does the {model} apply to?"
    ),
}


def _enrichment_search_instruction(model_name: str, fields: list[str]) -> str:
    """Compose the Consensus-first / WebSearch-second instruction for a set of
    outstanding fields.

    Fields are searched together when they share a role (exercise convention and
    early-exercise support are the same literature), so one call answers both
    rather than spending two."""
    # Draft labels often already end in "Model"/"model", and the templates say
    # "the {model} model" - which produced "the Variance Gamma Option Pricing
    # Model model" in a query that goes verbatim to Consensus. Trim the
    # duplicated head noun rather than degrading the search.
    name = re.sub(r"\s+(model|method)$", "", model_name.strip(), flags=re.IGNORECASE)
    queries = [
        _FIELD_QUERY_TEMPLATES[f].format(model=name)
        for f in fields if f in _FIELD_QUERY_TEMPLATES
    ]
    if not queries:
        queries = [f"Find {', '.join(fields)} for the {model_name} model."]
    joined = " ".join(queries)
    return (
        f"{joined} "
        "WIDEN THE NET: search the model's acronyms, alternate spellings, original authors, "
        "parent-family terminology, and adjacent contract names before concluding that a field "
        "is absent. Treat broad discovery and exact claim verification as separate steps. "
        "SEARCH ORDER: call Consensus first with this exact question. If Consensus returns no "
        "paper that addresses the requested field for THIS model specifically, escalate to "
        "WebSearch restricted to journal, publisher, or institutional pages - a parameter list "
        "or exercise-style statement often appears in a paper's abstract page even when "
        "Consensus has no indexed match. Report a field as unfound rather than answering it "
        "from general knowledge."
    )


def _consensus_research_template(model_name: str) -> str:
    """The broad literature query, kept for the single-agent fallback path.

    No longer used by the `identity` specialist - see _ROLE_QUERY_TEMPLATES for
    why asking the narrowest role to run the widest search was the main cause of
    that role exhausting its budget.
    """
    return (
        f"Identify peer-reviewed finance literature on the {model_name} model, "
        "prioritizing the original publication and authoritative follow-up studies. "
        "Return papers that explicitly describe the model's definition, stochastic "
        "process and governing equations, assumptions, model family, inputs, outputs, "
        "European or American exercise treatment, numerical or pricing methods, "
        "calibration parameters and estimation procedures, limitations, and the exact "
        "original publication details including authors, year, journal, pages, and DOI. "
        "Exclude papers about unrelated models unless they directly analyze or compare "
        "the requested model."
    )


_MAX_CLAIMS_PER_FIELD = 3


def _normalize_source(src: dict) -> dict:
    """Coerce one specialist source record into the shape the RDF builder needs.

    Sources used to be retyped by the coordinator, which normalised them as a
    side effect of writing them out. Now that code carries them through
    verbatim (to stop the coordinator timing out on transcription), that
    normalisation has to happen HERE, explicitly - two live runs died on it one
    field at a time: first a missing `retrieval_date`, then `creators` arriving
    as ["Hull", "White"] instead of a string, which blew up _fmt_citation.

    Normalising shape is not the same as inventing content: joining an author
    list or stringifying a year changes presentation, never the claim.
    """
    return rp.normalise_source(src, assume_peer_reviewed=True)


_MAX_SOURCES = 14   # bounds the persisted record while preserving per-field coverage


def _admit_packets(results: list[dict], model_name: str = "") -> rp.SourceAdmission:
    """Apply the source registry once, before any claim can reach compilation."""
    admission = rp.admit_evidence_packets(
        results,
        max_sources=_MAX_SOURCES,
        max_claims_per_field=_MAX_CLAIMS_PER_FIELD,
        peer_reviewed_only=True,
        target_name=model_name,
    )
    _log_research_pipeline(
        "packets_admitted", model_name,
        sources_before=admission.sources_before,
        sources_after=len(admission.sources),
        claims_before=admission.claims_before,
        claims_after=sum(len(r.get("claims", [])) for r in admission.packets),
        source_issues=[issue.to_dict() for issue in admission.source_issues],
        dropped_claims=[claim.to_dict() for claim in admission.dropped_claims],
    )
    return admission


def _compact_packets(results: list[dict], model_name: str = "") -> list[dict]:
    """Compatibility wrapper around deterministic source admission/compaction."""
    return _admit_packets(results, model_name).packets


def _coverage_report(results: list[dict]) -> dict:
    """Turn raw specialist packets into a per-field coverage verdict.

    Three outcomes per field, and the distinction between the last two is the
    entire point:

      populated       at least one successful specialist produced a claim for it
      empty_confirmed a specialist that owns the field RAN SUCCESSFULLY and
                      reported nothing - so "no calibration parameters" is a
                      finding about the model
      not_determined  every role that could have supplied it failed - so the
                      absence says nothing about the model, only about the run

    Without this, both of the last two arrive at the compiler as an absent key
    and become indistinguishable from each other.
    """
    ok_roles: set[str] = set()
    failed_roles: dict[str, str] = {}
    claimed_fields: set[str] = set()
    invalid_fields: set[str] = set()

    for result in results:
        role = result.get("role")
        if not isinstance(role, str):
            continue
        if result.get("error"):
            failed_roles[role] = str(result["error"])
            continue
        ok_roles.add(role)
        invalid_fields.update(
            str(field) for field in result.get("invalid_fields", []) or []
        )
        for claim in result.get("claims", []) or []:
            if isinstance(claim, dict) and claim.get("field"):
                claimed_fields.add(str(claim["field"]))

    fields: dict[str, str] = {}
    for field, (primary, _fallback) in _FIELD_OWNERS.items():
        if field in claimed_fields:
            # Any owner, primary or fallback, may SUPPLY the value.
            fields[field] = "populated"
        elif field in invalid_fields:
            # The role ran, but evidence for this field failed source
            # admission. That is an unknown result, not a confirmed absence.
            fields[field] = "not_determined"
        elif any(owner in ok_roles for owner in primary):
            # Only a primary owner may confirm an ABSENCE - it is the only role
            # that actually went looking.
            fields[field] = "empty_confirmed"
        else:
            fields[field] = "not_determined"

    not_determined = sorted(f for f, state in fields.items() if state == "not_determined")
    return {
        "roles_ok": sorted(ok_roles),
        "roles_failed": failed_roles,
        "fields": fields,
        "not_determined": not_determined,
        "complete": not not_determined,
    }


def _json_from_text(text_out: str) -> Optional[dict]:
    match = re.search(r"\{.*\}", text_out, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


# Raised with the budgets: a specialist given twice the money needs the time to
# spend it, and mechanics was already timing out at 110s on its old cap.
_SPECIALIST_TIMEOUT_SECONDS = int(os.environ.get("QM_SPECIALIST_TIMEOUT", "180"))

def _auto_enrich_enabled() -> bool:
    """Whether a fresh draft closes its own declared gaps before being handed back.

    Read at CALL time, not import time, so a test run or a budget-constrained
    session can turn it off without reimporting. Set QM_AUTO_ENRICH=0 to skip
    the second pass - it spends one targeted specialist per owning role - and
    use `python quant_model_agent.py enrich <model>` by hand instead.
    """
    return os.environ.get("QM_AUTO_ENRICH", "1").strip().lower() not in {"0", "false", "no"}
_SPECIALIST_RETRIES = int(os.environ.get("QM_SPECIALIST_RETRIES", "1"))

# Live measurements show that calibration/mechanics need more room than a
# bibliographic identity lookup. Per-role ceilings avoid both premature
# failures and paying the largest allowance for every collector.
# Budget exhaustion was the single largest cause of failed collection: fifteen
# of the run failures logged were "Reached maximum budget", and every role that
# DID succeed peaked within 80-95% of its old cap. The caps were set at the
# working cost, so any search needing one extra turn died. Roughly doubled,
# with the heaviest role (mechanics owns definition, equations, assumptions,
# inputs and outputs) given the most room.
#
# A full five-role pass can now spend about $1.90 before retries. Scale the
# whole table with QM_SPECIALIST_BUDGET_SCALE - 0.5 restores roughly the old
# behaviour, 2.0 doubles it again.
_SPECIALIST_BUDGET_SCALE = float(os.environ.get("QM_SPECIALIST_BUDGET_SCALE", "1") or 1)
_SPECIALIST_BUDGET_USD = {
    role: round(base * _SPECIALIST_BUDGET_SCALE, 4)
    for role, base in {
        "identity": 0.35,
        "mechanics": 0.45,
        "method": 0.35,
        "calibration": 0.40,
        "limitations": 0.35,
    }.items()
}


def _specialist_cache_key(model_name: str, role: str, brief: str,
                          search_instruction: str) -> dict:
    return {
        "model": " ".join(model_name.split()).casefold(),
        "role": role,
        "brief": brief,
        "search_instruction": search_instruction,
    }


def _record_cache_key(model_name: str) -> dict:
    # A completed record is the durable checkpoint between costly evidence
    # retrieval and deterministic graph construction.
    return {"model": " ".join(model_name.split()).casefold()}


def _coordinator_cache_key(model_name: str) -> dict:
    """Legacy cache-key alias retained while v1 coordinator records age out."""
    return _record_cache_key(model_name)


def _record_matches_research_target(model_name: str, record: dict) -> bool:
    return (
        _model_identity_matches(
            model_name, record.get("uri_local_name", ""), record.get("label", "")
        )
        and _evidence_supports_target(model_name, record)
    )


def _structured_item_shape_valid(item, *, equation: bool = False) -> bool:
    """Return whether one list item can be mapped without inventing fields."""
    if not isinstance(item, dict):
        return False
    required = ("local_name", "label")
    if not all(isinstance(item.get(key), str) and item[key].strip() for key in required):
        return False
    prose = item.get("description") if equation else item.get("definition")
    if not isinstance(prose, str) or not prose.strip():
        return False
    if equation and not (item.get("latex") or item.get("content_mathml")):
        return item.get("qualitative_only") is True
    return True


def _claim_value_shape_valid(field: str, value) -> bool:
    """Validate the LLM-facing JSON value shape before source admission.

    This is intentionally structural rather than semantic. It can prove that
    a parameter list is machine-mappable; it cannot decide whether a paper's
    parameter interpretation is true, which remains a review concern.
    """
    if field in {"label", "definition"}:
        return isinstance(value, str) and bool(value.strip())
    if field in {"model_family", "numerical_method"}:
        return (
            isinstance(value, str)
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{1,95}", value.strip()) is not None
        )
    if field == "requires_exercise_convention":
        return _normalize_exercise_convention(value) is not None
    if field == "supports_early_exercise":
        return isinstance(value, bool)
    if field == "applies_to":
        values = value if isinstance(value, list) else [value]
        normalized = [
            str(item.get("label") or item.get("value") or item.get("curie") or "").strip()
            if isinstance(item, dict) else item.strip() if isinstance(item, str) else ""
            for item in values
        ]
        return bool(normalized) and all(
            item
            and not (
                re.match(r"^[A-Za-z][A-Za-z0-9-]*:[A-Za-z]", item)
                and rp.normalise_instrument(item) is None
            )
            for item in normalized
        )
    if field in {
        "inputs", "outputs", "assumptions", "limitations",
        "calibration_parameters",
    }:
        return (
            isinstance(value, list)
            and bool(value)
            and all(_structured_item_shape_valid(item) for item in value)
        )
    if field == "equations":
        return (
            isinstance(value, list)
            and bool(value)
            and all(_structured_item_shape_valid(item, equation=True) for item in value)
        )
    return True


def _select_admissible_evidence_ref(raw_ref, sources, model_name: str, role: str):
    """Reduce an accidental multi-reference value to one admitted source id.

    The downstream contract deliberately uses one ``evidence_ref`` per claim.
    Agents nevertheless sometimes return ``"S1, S2"``. Selecting the first
    cited source that independently passes the same admission rules preserves
    provenance without duplicating the claim (which would duplicate every
    structured list item during compilation).
    """
    source_by_id = {
        str(source.get("id", "")).strip(): source
        for source in sources
        if isinstance(source, dict) and str(source.get("id", "")).strip()
    }
    if isinstance(raw_ref, (list, tuple, set)):
        candidates = [str(item).strip() for item in raw_ref if str(item).strip()]
    else:
        text = "" if raw_ref is None else str(raw_ref).strip()
        candidates = [text] if text in source_by_id else [
            item.strip() for item in re.split(r"[,;]", text) if item.strip()
        ]
    for candidate in candidates:
        source = source_by_id.get(candidate)
        if source is None:
            continue
        normalized = rp.normalise_source(source)
        if rp.source_issues(normalized, role=role, peer_reviewed_only=True):
            continue
        if model_name and not rp.source_supports_target(normalized, model_name):
            continue
        return candidate
    return raw_ref


def _sanitize_specialist_packet(packet: dict, model_name: str, role: str) -> dict:
    """Reject malformed bibliography and every claim that depends on it.

    This runs before a successful packet is cached.  A later schema version can
    still re-admit legacy packets, but new cache entries never contain the
    incomplete source record that made the old coordinator repair impossible.
    """
    raw_sources = packet.get("sources", []) or []
    raw_claims = packet.get("claims", []) or []
    raw_claim_count = len(raw_claims)
    shape_issues: list[dict[str, str]] = []
    semantic_issues: list[dict[str, str]] = []
    shape_valid_claims: list[dict] = []
    normalized_refs: list[dict[str, str]] = []
    for claim in raw_claims:
        if not isinstance(claim, dict):
            shape_issues.append({"field": "<unknown>", "reason": "claim_not_an_object"})
            continue
        normalized_claim = dict(claim)
        original_ref = normalized_claim.get("evidence_ref")
        selected_ref = _select_admissible_evidence_ref(
            original_ref, raw_sources, model_name, role,
        )
        normalized_claim["evidence_ref"] = selected_ref
        if selected_ref != original_ref:
            normalized_refs.append({
                "from": str(original_ref), "to": str(selected_ref),
            })
        canonical = rp.canonical_claim_field(role, normalized_claim.get("field"))
        if canonical and not _claim_value_shape_valid(canonical, normalized_claim.get("value")):
            shape_issues.append({"field": canonical, "reason": "invalid_value_shape"})
            continue
        # Both exercise fields must be read off a source, never inferred.
        # Dropping the claim HERE is what turns an unsupported value into a
        # declared research gap, instead of an assertion nobody can trace.
        gate = _EXERCISE_EVIDENCE_GATES.get(canonical)
        if gate is not None:
            source = next((
                raw_source for raw_source in raw_sources
                if isinstance(raw_source, dict)
                and str(raw_source.get("id", "")).strip() == str(selected_ref).strip()
            ), {})
            if not gate(normalized_claim.get("value"), source):
                semantic_issues.append({
                    "field": canonical,
                    "reason": "value_not_explicitly_supported_by_source",
                })
                continue
        shape_valid_claims.append(normalized_claim)

    admission = rp.admit_evidence_packets(
        [{**packet, "role": role, "claims": shape_valid_claims}],
        max_sources=_MAX_SOURCES,
        max_claims_per_field=_MAX_CLAIMS_PER_FIELD,
        peer_reviewed_only=True,
        target_name=model_name,
    )
    sanitized = admission.packets[0] if admission.packets else {
        "role": role, "claims": [], "sources": []
    }
    if (normalized_refs or shape_issues or semantic_issues
            or admission.source_issues or admission.dropped_claims):
        _log_research_pipeline(
            "specialist_evidence_admission", model_name, role=role,
            normalized_evidence_refs=normalized_refs,
            shape_issues=shape_issues,
            semantic_issues=semantic_issues,
            source_issues=[issue.to_dict() for issue in admission.source_issues],
            dropped_claims=[claim.to_dict() for claim in admission.dropped_claims],
        )
    # A malformed value is a failed response contract, even when another claim
    # in the packet happened to be usable. Retrying the one broad role is much
    # cheaper than compiling generic Input1/Parameter1 nodes and repairing each
    # field downstream.
    if shape_issues:
        invalid_fields = sorted(
            {issue["field"] for issue in shape_issues}
            | {issue["field"] for issue in semantic_issues}
        )
        return {
            **sanitized,
            "error": "invalid_specialist_shape",
            "retryable": True,
            "invalid_fields": invalid_fields,
            "shape_issues": shape_issues,
            "source_issues": [issue.to_dict() for issue in admission.source_issues],
        }
    # Claims existed, but none survived. This is invalid evidence, not proof
    # that the model lacks the requested field.
    if raw_claim_count and not sanitized.get("claims"):
        return {
            **sanitized,
            "error": "invalid_specialist_evidence",
            "retryable": True,
            "invalid_fields": sorted({
                issue["field"] for issue in semantic_issues
            }),
            "source_issues": [issue.to_dict() for issue in admission.source_issues],
        }
    if admission.source_issues:
        sanitized["source_warnings"] = [
            issue.to_dict() for issue in admission.source_issues
        ]
    invalid_fields = sorted({
        canonical
        for dropped in admission.dropped_claims
        if dropped.reason == "source_rejected_or_capped"
        and (canonical := rp.canonical_claim_field(role, dropped.field))
    } | {issue["field"] for issue in semantic_issues})
    if invalid_fields:
        sanitized["invalid_fields"] = invalid_fields
    return sanitized


async def _run_research_specialist(model_name: str, role: str, brief: str,
                                   attempt: int = 1,
                                   search_override: Optional[str] = None) -> dict:
    """Run one narrow evidence agent; it never emits RDF or final metadata."""

    # An enrichment pass supplies its own field-level query; a first pass uses
    # the role-level one. It is part of the key because a targeted enrichment
    # result must never masquerade as the broader first-pass packet.
    search_instruction = search_override or _ROLE_QUERY_TEMPLATES.get(
        role, "Search specifically for the {role} evidence for {model}."
    ).format(model=model_name, role=role)
    cache_key = _specialist_cache_key(model_name, role, brief, search_instruction)
    cached = _read_research_cache("specialist", cache_key)
    if cached is not None:
        cached = _sanitize_specialist_packet(dict(cached), model_name, role)
        if not cached.get("error"):
            # Migrate a valid legacy hit to the current version after admission.
            _write_research_cache("specialist", cache_key, cached)
            _log_research_pipeline(
                "specialist_cache_hit", model_name, role=role,
                claims=len(cached.get("claims", [])), sources=len(cached.get("sources", [])),
            )
            return cached
        _log_research_pipeline(
            "specialist_cache_rejected", model_name, role=role,
            error=cached.get("error"), source_issues=cached.get("source_issues", []),
        )

    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, query

    options = ClaudeAgentOptions(
        model="claude-sonnet-5",
        tools=["WebSearch", "mcp__consensus__consensus_search"],
        mcp_servers={"consensus": CONSENSUS_MCP_SERVER},
        allowed_tools=["WebSearch", "mcp__consensus__consensus_search"],
        strict_mcp_config=True,
        system_prompt=(
            "You are a narrow evidence specialist. Call Consensus first, at most twice. "
            "If Consensus errors, times out, or returns no exact-model paper, use WebSearch "
            "as a fallback, limited to authoritative journal, publisher, or institutional pages. "
            "Return ONLY JSON. Never write Turtle, RDF, code, or prose. "
            "Every claim must have an evidence_ref matching a returned source id. "
            "evidence_ref is exactly ONE id, never a list or comma-separated ids. "
            "Use the peer-reviewed journal issue year, not a preprint/upload year; "
            "if online-first and print years differ, use the print issue year and mention "
            "the online-first year in source claim_text. "
            "Every source must carry source_role as exactly one of original, foundational, "
            "extension, validation, implementation, secondary, discovery, or unclassified. Use original "
            "only when the source itself introduces the target model; use unclassified rather "
            "than inferring a role from title or publication year. "
            "Do not substitute a related model."
        ),
        max_turns=4,
        max_budget_usd=_SPECIALIST_BUDGET_USD.get(role, 0.35 * _SPECIALIST_BUDGET_SCALE),
    )
    output_fields = _ROLE_OUTPUT_FIELDS.get(role, ())
    shape_contract = " ".join(
        f"For field '{field}': {_FIELD_VALUE_SHAPES[field]}"
        for field in output_fields
    )
    prompt = (
        f"Target model: {model_name}. Your role is {role}. {search_instruction} {brief} "
        f"Return claims only for these fields: {list(output_fields)}. "
        f"VALUE FORMAT IS MANDATORY. {shape_contract} "
        "For a list item that applies only to a named formulation or variant, add "
        "\"valid_under\":\"ShortPascalCaseScope\" inside that value object. If two returned "
        "items cannot both apply under one scope, each may list the other's local_name in an "
        "\"incompatible_with\" array. Never add either qualifier without explicit source support. "
        f"Return no more than {_MAX_CLAIMS_PER_FIELD} claims per field and no more "
        "than 6 cited sources; omit papers that support no returned claim. "
        "Return {\"role\":..., \"claims\":[{\"field\":...,\"value\":...,\"evidence_ref\":...}], "
        "\"sources\":[{\"id\":...,\"title\":...,\"creators\":...,\"year\":...,"
        "\"pages\":...,\"url\":...,"
        "\"source_type\":\"PeerReviewedPaper|AcademicBook|AIOverview\","
        "\"source_role\":\"original|foundational|extension|validation|implementation|secondary|discovery|unclassified\","
        "\"claim_text\":...}]} . Use empty claims only if Consensus has no exact-model evidence."
    )
    text_out = ""
    agent_metrics: dict = {}
    started_at = time.perf_counter()

    async def collect() -> None:
        nonlocal text_out, agent_metrics
        async for message in query(prompt=prompt, options=options):
            if isinstance(message, AssistantMessage):
                text_out += "".join(block.text for block in message.content if isinstance(block, TextBlock))
            elif isinstance(message, ResultMessage):
                usage = getattr(message, "usage", None) or {}
                if not isinstance(usage, dict):
                    usage = getattr(usage, "__dict__", {}) or {}
                agent_metrics = {
                    "turns": getattr(message, "num_turns", None),
                    "cost_usd": getattr(message, "total_cost_usd", None),
                    "input_tokens": usage.get("input_tokens") or usage.get("inputTokens"),
                    "output_tokens": usage.get("output_tokens") or usage.get("outputTokens"),
                    "cache_read_tokens": (
                        usage.get("cache_read_input_tokens")
                        or usage.get("cacheReadInputTokens")
                    ),
                }

    try:
        await asyncio.wait_for(collect(), timeout=_SPECIALIST_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        _log_research_pipeline("specialist_timeout", model_name, role=role, attempt=attempt)
        return {"role": role, "claims": [], "sources": [],
                "error": "specialist_timeout", "retryable": True}
    except Exception as exc:
        # A budget exhaustion is worth retrying once with a tighter query; a
        # programming error is not. Both were previously collapsed into the same
        # opaque "specialist_timeout_or_failure".
        retryable = "budget" in str(exc).lower()
        _log_research_pipeline(
            "specialist_exception", model_name, role=role, attempt=attempt,
            error_type=type(exc).__name__, error=str(exc)[:500], retryable=retryable,
        )
        return {"role": role, "claims": [], "sources": [],
                "error": f"specialist_exception:{type(exc).__name__}", "retryable": retryable}
    parsed = _json_from_text(text_out)
    if not isinstance(parsed, dict):
        _log_research_pipeline(
            "specialist_invalid_json", model_name, role=role,
            text_length=len(text_out), text_preview=text_out[-500:],
        )
        return {"role": role, "claims": [], "sources": [], "error": "invalid_specialist_json"}
    # The DISPATCHED role is authoritative, not whatever the agent calls itself.
    # A live Hull-White run had the `mechanics` specialist return
    # "role": "evidence_specialist"; _coverage_report keys field ownership by
    # role name, so its 15 claims were attributed to a role that owns nothing
    # and `equations` was reported not_determined even though every specialist
    # had succeeded. Coverage must never depend on an LLM's self-labelling.
    if parsed.get("role") != role:
        _log_research_pipeline(
            "specialist_role_relabelled", model_name, dispatched=role,
            returned=str(parsed.get("role"))[:60])
    parsed["role"] = role
    parsed = _sanitize_specialist_packet(parsed, model_name, role)
    if parsed.get("error"):
        return parsed
    _write_research_cache("specialist", cache_key, parsed)
    _log_research_pipeline(
        "specialist_complete", model_name, role=role,
        claims=len(parsed.get("claims", [])), sources=len(parsed.get("sources", [])),
        elapsed_ms=round((time.perf_counter() - started_at) * 1000, 1),
        agent_metrics=agent_metrics,
    )
    return parsed


async def research_model_field(
    model_name: str,
    field_name: str,
    *,
    specialist_runner=None,
) -> dict:
    """Research one schema field through a single typed dispatcher.

    Exposing one dispatcher instead of thirteen near-identical MCP tools keeps
    the agent's tool schema small.  The field enum selects a narrow query and a
    mandatory value shape; unrelated claims are discarded mechanically.
    """
    if field_name not in _FIELD_OWNERS:
        return {
            "role": "field",
            "requested_field": field_name,
            "field_status": rp.FieldStatus.NOT_APPLICABLE.value,
            "claims": [],
            "sources": [],
            "error": f"unsupported_research_field:{field_name}",
            "retryable": False,
        }

    primary, fallback = _FIELD_OWNERS[field_name]
    # _FIELD_OWNERS declares a fallback role for a reason, and recovery used to
    # ignore it: it asked the primary twice and gave up. `assumptions` owns a
    # fallback to `limitations`, so three separate runs died on that field
    # while a role that reads the same papers was never asked.
    roles = list(dict.fromkeys((primary or ()) + (fallback or ()))) or ["mechanics"]
    role = roles[0]
    shape = _FIELD_VALUE_SHAPES.get(
        field_name,
        '"value" must contain only the requested field in valid JSON.',
    )
    brief = (
        f"Research ONLY the downstream field '{field_name}'. {shape} "
        "Return exactly one claim object for this field when supported. Every "
        "claim must cite a complete scholarly source record - a peer-reviewed "
        "paper, or an academic book or chapter where that is where the model is "
        "documented. Do not return "
        "claims for adjacent fields and do not infer an answer from general knowledge."
    )
    search = _enrichment_search_instruction(model_name, [field_name])
    runner = specialist_runner or _run_research_specialist

    def _has_field(candidate: dict, candidate_role: str) -> bool:
        return any(
            isinstance(claim, dict)
            and rp.canonical_claim_field(candidate_role, claim.get("field")) == field_name
            for claim in candidate.get("claims", []) or []
        )

    try:
        packet = await runner(
            model_name, role, brief, search_override=search,
        )
        # Some runners already exhaust their own provider cascade. Repeating
        # those packets here used to multiply one refiner field into primary
        # retry + two role fallbacks, even though every role would run the same
        # Scholar/Web query. The marker is intentionally opt-in so the normal
        # first-pass specialist behavior is unchanged.
        terminal_for_field = bool(packet.get("terminal_for_field"))
        if (packet.get("error") and packet.get("retryable")
                and not terminal_for_field):
            packet = await runner(
                model_name, role, brief, attempt=2, search_override=search,
            )
            terminal_for_field = bool(packet.get("terminal_for_field"))
        # Only now is the declared fallback worth its cost: the owning role
        # either failed or came back without the field.
        for next_role in roles[1:]:
            if terminal_for_field:
                break
            if not packet.get("error") and _has_field(packet, role):
                break
            _log_research_pipeline(
                "field_specialist_fallback", model_name, field=field_name,
                role=role, fallback_role=next_role,
            )
            candidate = await runner(
                model_name, next_role, brief, search_override=search,
            )
            if not candidate.get("error") and _has_field(candidate, next_role):
                packet, role = candidate, next_role
                break
    except Exception as exc:  # noqa: BLE001 - isolate one field from the run
        _log_research_pipeline(
            "field_specialist_exception", model_name, field=field_name, role=role,
            error_type=type(exc).__name__, error=str(exc)[:500],
        )
        return {
            "role": role,
            "requested_field": field_name,
            "field_status": rp.FieldStatus.TEMPORARY_FAILURE.value,
            "claims": [],
            "sources": [],
            "error": f"field_specialist_exception:{type(exc).__name__}",
            "retryable": True,
        }

    packet = {**packet, "role": role, "requested_field": field_name}
    if not packet.get("error"):
        packet = _sanitize_specialist_packet(packet, model_name, role)

    matching_claims: list[dict] = []
    for claim in packet.get("claims", []) or []:
        if not isinstance(claim, dict):
            continue
        canonical = rp.canonical_claim_field(role, claim.get("field"))
        if canonical == field_name:
            matching_claims.append({**claim, "field": canonical})
    packet["claims"] = matching_claims

    if packet.get("error"):
        packet["field_status"] = (
            rp.FieldStatus.INVALID_EVIDENCE.value
            if "evidence" in str(packet["error"])
            else rp.FieldStatus.TEMPORARY_FAILURE.value
        )
    elif matching_claims:
        packet["field_status"] = rp.FieldStatus.COMPLETE.value
    else:
        packet["field_status"] = rp.FieldStatus.NOT_FOUND.value

    _log_research_pipeline(
        "field_specialist_complete", model_name, field=field_name, role=role,
        field_status=packet["field_status"], claims=len(matching_claims),
        sources=len(packet.get("sources", []) or []), error=packet.get("error"),
    )
    return packet


async def _recover_missing_core_fields(
    model_name: str,
    missing_fields: list[str],
    *,
    specialist_runner=None,
) -> list[dict]:
    """Run one bounded, field-specific recovery round for core record gaps."""
    requested = {field for field in missing_fields if field in rp.CORE_RECORD_FIELDS}
    # Sources are returned alongside claims, not as a claim value. Asking the
    # identity specialist for the exact label gives it a narrow reason to find
    # an original paper and therefore replenishes the source registry.
    if "sources" in requested:
        requested.remove("sources")
        requested.add("label")
    if not requested:
        return []

    semaphore = asyncio.Semaphore(2)

    async def run_one(field_name: str) -> dict:
        async with semaphore:
            return await research_model_field(
                model_name, field_name, specialist_runner=specialist_runner,
            )

    return await asyncio.gather(*(run_one(field) for field in sorted(requested)))


def _outcome_warnings(packets: list[dict], admission: rp.SourceAdmission) -> list[dict]:
    warnings: list[dict] = [
        {"kind": "source_rejected", **issue.to_dict()}
        for issue in admission.source_issues
    ]
    for packet in packets:
        warnings.extend(
            {"kind": "source_rejected", **warning}
            for warning in packet.get("source_warnings", []) or []
            if isinstance(warning, dict)
        )
    # Claim-cap events are useful diagnostics. Bibliographic identity fragments
    # are intentionally dropped and would only make the public warning noisy.
    warnings.extend(
        {"kind": "claim_dropped", **claim.to_dict()}
        for claim in admission.dropped_claims
        if claim.reason not in {"not_a_record_field"}
    )
    unique: list[dict] = []
    seen: set[str] = set()
    for warning in warnings:
        key = json.dumps(warning, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            unique.append(warning)
    return unique


def _categorically_excluded_sources(warnings) -> set:
    """Exclusion reasons that account for EVERY rejected source in a run.

    Returns the reasons only when nothing was rejected for any other cause, so
    a run that merely lost one preprint among usable papers is still reported
    retryable. A publication kind does not change between attempts.
    """
    reasons = set()
    for warning in warnings or ():
        if not isinstance(warning, dict):
            return set()
        reason = str(warning.get("reason", ""))
        if warning.get("kind") == "source_rejected" and reason.startswith(
                "excluded_publication:"):
            reasons.add(reason.split(":", 1)[1])
        elif warning.get("kind") == "source_rejected":
            return set()
    return reasons


async def _research_via_specialists(
    model_name: str,
    *,
    specialist_runner=None,
) -> rp.ResearchOutcome:
    """Collect evidence, admit sources, and compile JSON without an LLM merge."""
    final_cache_key = _record_cache_key(model_name)
    for cache_kind in ("record", "coordinator"):
        cached = _read_research_cache(
            cache_kind, final_cache_key,
            include_legacy=(cache_kind == "coordinator"),
        )
        if cached is None:
            continue
        cached = dict(cached)
        cached["sources"] = [
            rp.normalise_source(source)
            for source in cached.get("sources", [])
            if isinstance(source, dict)
        ]
        cache_issues = _research_record_issues(cached)
        source_issues = [
            issue.to_dict()
            for source in cached.get("sources", [])
            for issue in rp.source_issues(source, peer_reviewed_only=True)
        ]
        if not cache_issues and not source_issues and _record_matches_research_target(model_name, cached):
            _write_research_cache("record", final_cache_key, cached)
            _log_research_pipeline("record_cache_hit", model_name, cache_kind=cache_kind)
            return rp.ResearchOutcome(
                status=rp.ResearchStatus.RECORD_READY,
                stage="record_cache",
                message="A validated deterministic research record was restored from cache.",
                record=cached,
                warnings=list(cached.get("_research_warnings", []) or []),
                coverage=dict(cached.get("_coverage", {}) or {}),
            )
        _log_research_pipeline(
            "record_cache_rejected", model_name, cache_kind=cache_kind,
            issues=cache_issues, source_issues=source_issues,
        )

    runner = specialist_runner or _run_research_specialist
    semaphore = asyncio.Semaphore(2)

    async def run_limited(role: str, brief: str) -> dict:
        try:
            async with semaphore:
                result = await runner(model_name, role, brief)
            for attempt in range(2, _SPECIALIST_RETRIES + 2):
                if not result.get("error") or not result.get("retryable"):
                    break
                _log_research_pipeline(
                    "specialist_retry", model_name, role=role, attempt=attempt,
                )
                async with semaphore:
                    result = await runner(model_name, role, brief, attempt=attempt)
            return {**result, "role": role}
        except Exception as exc:  # noqa: BLE001 - one role must not cancel peers
            _log_research_pipeline(
                "specialist_unhandled_exception", model_name, role=role,
                error_type=type(exc).__name__, error=str(exc)[:500],
            )
            return {
                "role": role, "claims": [], "sources": [],
                "error": f"specialist_exception:{type(exc).__name__}",
                "retryable": True,
            }

    packets = await asyncio.gather(*(
        run_limited(role, brief) for role, brief in _SPECIALIST_BRIEFS.items()
    ))
    _log_research_pipeline(
        "specialists_collected", model_name,
        summaries=[{
            "role": packet.get("role"),
            "claims": len(packet.get("claims", []) or []),
            "sources": len(packet.get("sources", []) or []),
            "error": packet.get("error"),
        } for packet in packets],
    )

    admission = _admit_packets(packets, model_name)
    coverage = _coverage_report(admission.packets)
    warnings = _outcome_warnings(packets, admission)
    compiled = rp.compile_record(
        model_name, admission.packets, coverage, warnings=warnings,
    )
    warnings = compiled.warnings

    if compiled.record is None:
        missing = [
            str(error.get("field")) for error in compiled.errors
            if error.get("reason") == "missing_supported_value"
        ]
        recovery_packets = await _recover_missing_core_fields(
            model_name, missing, specialist_runner=specialist_runner,
        )
        if recovery_packets:
            packets.extend(recovery_packets)
            admission = _admit_packets(packets, model_name)
            coverage = _coverage_report(admission.packets)
            warnings = _outcome_warnings(packets, admission)
            compiled = rp.compile_record(
                model_name, admission.packets, coverage, warnings=warnings,
            )
            warnings = compiled.warnings

    if compiled.record is None:
        failures = dict(coverage.get("roles_failed", {}) or {})
        # A run whose sources were ALL refused for what they are, rather than
        # for anything that varies between attempts, will fail identically
        # forever. Reporting it retryable invited exactly that: a leveraged
        # buyout run was retried and returned the same result for the same
        # $0.61, because every one of its fifteen sources was an excluded kind
        # of publication.
        categorical = _categorically_excluded_sources(warnings)
        if categorical:
            status = rp.ResearchStatus.INSUFFICIENT_EVIDENCE
            message = (
                "Every source found was an excluded kind of publication "
                f"({', '.join(sorted(categorical))}), so no core field could be "
                "supported. Retrying will find the same sources. Widen the "
                "admissible source types, or supply a reviewed evidence file."
            )
            retryable = False
        elif failures:
            status = rp.ResearchStatus.TEMPORARILY_UNAVAILABLE
            message = "One or more evidence collectors failed and core fields remain unresolved."
            retryable = True
        elif warnings:
            status = rp.ResearchStatus.VALIDATION_FAILED
            message = "Available claims did not survive the source-admission contract."
            retryable = True
        else:
            status = rp.ResearchStatus.INSUFFICIENT_EVIDENCE
            message = "Peer-reviewed evidence did not support every core record field."
            retryable = False
        _log_research_pipeline(
            "deterministic_compile_failed", model_name, status=status.value,
            errors=compiled.errors, coverage=coverage, warnings=warnings,
        )
        return rp.ResearchOutcome(
            status=status,
            stage="deterministic_compile",
            message=message,
            retryable=retryable,
            errors=compiled.errors,
            warnings=warnings,
            coverage=coverage,
        )

    record = compiled.record
    contract_issues = _research_record_issues(record)
    if contract_issues:
        errors = [{"reason": issue} for issue in contract_issues]
        _log_research_pipeline(
            "deterministic_contract_rejected", model_name, issues=contract_issues,
        )
        return rp.ResearchOutcome(
            status=rp.ResearchStatus.VALIDATION_FAILED,
            stage="record_contract",
            message="The deterministic record failed its downstream JSON contract.",
            retryable=False,
            errors=errors,
            warnings=warnings,
            coverage=coverage,
        )
    if not _record_matches_research_target(model_name, record):
        _log_research_pipeline("deterministic_identity_rejected", model_name)
        return rp.ResearchOutcome(
            status=rp.ResearchStatus.INSUFFICIENT_EVIDENCE,
            stage="identity_gate",
            message="The admitted sources did not directly identify the requested model.",
            retryable=False,
            warnings=warnings,
            coverage=coverage,
        )

    record["_research_warnings"] = warnings
    _write_research_cache("record", final_cache_key, record)
    _log_research_pipeline(
        "deterministic_record_complete", model_name,
        sources=len(record.get("sources", [])),
        not_determined=record.get("not_determined", []),
    )
    return rp.ResearchOutcome(
        status=rp.ResearchStatus.RECORD_READY,
        stage="deterministic_compile",
        message="Evidence was admitted and compiled into a validated research record.",
        record=record,
        warnings=warnings,
        coverage=coverage,
    )


def _research_target_name(query: str) -> str:
    """Strip the outer agent's evidence checklist from the model name."""
    target = query.split(":", 1)[0].strip()
    return target or query.strip()


async def research_via_agent(model_name: str) -> rp.ResearchOutcome:
    """Run governed evidence collection and deterministic record compilation."""
    return await _research_via_specialists(model_name)


# ---------------------------------------------------------------------
# The background-research trigger - the ONE function retrieval_agent.py's
# research_quant_model tool calls. Implements the flow from the design
# brief: check approved -> check draft -> offline evidence -> live agent
# -> honest "not documented".
# ---------------------------------------------------------------------

async def research_quant_model(query: str) -> dict:
    approved = query_model(query)
    if approved is not None and not _model_identity_matches(
        query, approved.get("uri", ""), approved.get("label", "")
    ):
        # A broad graph lookup found a related model, not the requested one.
        # Do not let that false positive suppress the governed research path.
        approved = None
    if approved is not None:
        append_research_log({
            "queried_model": query, "action": "lookup", "graph_lookup_result": "found_approved",
            "sources_consulted": [], "draft_status": "n/a", "validation_result": "n/a",
            "approval_status": "approved",
        })
        return {"status": "approved", **approved}

    existing = lookup_any(query)
    if (
        existing["found"]
        and existing["where"] == "draft"
        and not _model_identity_matches(query, existing.get("model_uri", ""))
    ):
        # Same guard for drafts: shared domain vocabulary is not model identity.
        existing = {"found": False, "where": None}

    if existing["found"] and existing["where"] == "draft":
        drafts = load_drafts()
        model_uri = URIRef(existing["model_uri"])
        asserted, inferred, combined = reason(drafts)
        desc = describe_model(model_uri, asserted, inferred, combined)
        append_research_log({
            "queried_model": query, "action": "lookup", "graph_lookup_result": "found_existing_draft",
            "sources_consulted": [s.get("title") for s in desc.get("sources", [])],
            "draft_status": existing.get("review_status"), "validation_result": "previously_validated",
            "approval_status": "pending",
        })
        return {
            "status": existing.get("review_status", "NeedsReview").lower(),
            "message": (
                "An existing draft was found. It remains unapproved and "
                "must not be treated as canonical until promotion."
            ),
            **desc,
        }

    # Nothing found anywhere - try offline evidence first (deterministic,
    # no network), then live agent research (best-effort).
    model_key = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")
    evidence = None
    for candidate in qmg.SOURCES_DIR.glob("*.json") if qmg.SOURCES_DIR.exists() else []:
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        # The source directory also contains registries/log exports whose JSON
        # root is a list (for example discovery_leads.json).  Only model evidence
        # records are mappings; ignore every other JSON shape instead of letting
        # an unrelated support file crash research routing.
        if not isinstance(data, dict):
            continue
        if (
            data.get("model_key") == model_key
            or (
                _tokens_overlap(data.get("label", ""), query)
                and _model_identity_matches(
                    query, data.get("uri_local_name", ""), data.get("label", "")
                )
            )
        ):
            evidence = data
            break

    sources_consulted: list[str] = []
    if evidence is None:
        live_result = await research_via_agent(_research_target_name(query))
        if isinstance(live_result, rp.ResearchOutcome):
            if live_result.ok:
                evidence = live_result.record
            else:
                public = live_result.public_dict()
                status_map = {
                    rp.ResearchStatus.INSUFFICIENT_EVIDENCE: "insufficient_evidence",
                    rp.ResearchStatus.TEMPORARILY_UNAVAILABLE: "research_unavailable",
                    rp.ResearchStatus.VALIDATION_FAILED: "research_validation_failed",
                    rp.ResearchStatus.INTERNAL_ERROR: "research_error",
                }
                public_status = status_map.get(live_result.status, "research_error")
                append_research_log({
                    "queried_model": query,
                    "action": "research",
                    "graph_lookup_result": live_result.status.value,
                    "sources_consulted": [],
                    "draft_status": "none",
                    "validation_result": live_result.stage,
                    "approval_status": "n/a",
                })
                return {
                    "status": public_status,
                    "message": live_result.message,
                    "research_stage": live_result.stage,
                    "retryable": live_result.retryable,
                    "research_errors": public["errors"],
                    "research_warnings": public["warnings"],
                    "coverage": public["coverage"],
                }
        else:
            # Backward compatibility for an injected/older runner. The governed
            # implementation itself always returns ResearchOutcome.
            evidence = live_result

    if evidence is None:
        append_research_log({
            "queried_model": query, "action": "research", "graph_lookup_result": "not_found",
            "sources_consulted": [], "draft_status": "none", "validation_result": "n/a",
            "approval_status": "n/a",
        })
        return {
            "status": "not_documented",
            "message": (
                f"{query!r} is not yet documented in the approved quant-model graph, "
                "and no sufficiently authoritative source was found to draft it "
                "automatically. Add a reviewed evidence file under quant_model_sources/ "
                "or ask a developer to research and draft it."
            ),
        }

    if not _model_identity_matches(
        query, evidence.get("uri_local_name", ""), evidence.get("label", "")
    ):
        append_research_log({
            "queried_model": query, "action": "research", "graph_lookup_result": "identity_mismatch",
            "sources_consulted": [s.get("title") for s in evidence.get("sources", [])],
            "draft_status": "none", "validation_result": "rejected_identity_mismatch",
            "approval_status": "n/a",
        })
        return {
            "status": "not_documented",
            "message": (
                f"The research result did not identify {query!r} itself; it described a "
                "different or merely related model, so no draft was created."
            ),
        }

    if not _evidence_supports_target(query, evidence):
        append_research_log({
            "queried_model": query, "action": "research", "graph_lookup_result": "source_mismatch",
            "sources_consulted": [s.get("title") for s in evidence.get("sources", [])],
            "draft_status": "none", "validation_result": "rejected_source_mismatch",
            "approval_status": "n/a",
        })
        return {
            "status": "not_documented",
            "message": (
                f"No cited source directly identified {query!r}; related-model evidence "
                "was rejected and no draft was created."
            ),
        }

    sources_consulted = [s.get("title") for s in evidence.get("sources", [])]
    result = draft_from_evidence(evidence, persist=True)

    # A first pass establishes identity, mechanics and sources, and DECLARES
    # what it could not reach. Those declarations are a work queue, so close
    # them now rather than leaving every fresh draft to a manual `enrich` a
    # reviewer has to know to run. Targeted and resumable by construction: it
    # searches for the named fields only, writes back only what it sources,
    # and a gap it cannot close stays declared exactly as before.
    #
    # Fields marked qf:fieldNotApplicable are not in the queue - enrich_draft
    # reads qf:fieldNotDetermined - so a survival model is never sent looking
    # for an exercise convention it cannot have.
    enrichment: dict = {}
    if result["validation_passed"] and _auto_enrich_enabled():
        try:
            enrichment = await enrich_draft(result["model_uri"])
        except Exception as exc:  # noqa: BLE001 - enrichment is best-effort
            enrichment = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        _log_research_pipeline(
            "auto_enrich", query,
            resolved=enrichment.get("resolved"),
            still_missing=enrichment.get("still_missing"),
            error=enrichment.get("error"),
        )

    status = "needsreview" if result["validation_passed"] else "draft_incomplete"
    message = (
        f"No approved metadata existed for {query!r}, so a new draft was researched "
        f"and {'validated' if result['validation_passed'] else 'built, but it did NOT pass validation'} "
        "just now. It is NOT yet an approved fact - a developer must review it in "
        "quant_model_view.html before it is treated as canonical."
    )
    payload = {
        "status": status,
        "message": message,
        "model_uri": result["model_uri"],
        "sources_consulted": sources_consulted,
        "validation_issues": result["issues"],
    }
    if enrichment:
        payload["enrichment"] = {
            "resolved": enrichment.get("resolved") or [],
            "still_missing": enrichment.get("still_missing") or [],
            "error": enrichment.get("error"),
        }
    if result["validation_passed"]:
        # Show what was actually drafted, not just a status message -
        # read it back from wherever draft_from_evidence() just wrote it
        # (drafts.ttl on success).
        drafts = load_drafts()
        model_uri = URIRef(result["model_uri"])
        asserted, inferred, combined = reason(drafts)
        payload.update(describe_model(model_uri, asserted, inferred, combined))
    return payload


def format_research_answer(result: dict) -> str:
    """Renders research_quant_model()'s result dict as one labeled,
    prompt-ready block - mirrors quant_model_graph.format_model_answer()
    but for the background-research path, where the headline fact is
    almost always going to be "this is NOT an approved canonical fact
    yet" and that must be impossible to miss."""

    status = result["status"]
    if status == "approved":
        return qmg.format_model_answer(result)

    if status == "not_documented":
        return f"NOT YET DOCUMENTED: {result['message']}"

    if status in {
        "insufficient_evidence", "research_unavailable",
        "research_validation_failed", "research_error",
    }:
        headings = {
            "insufficient_evidence": "INSUFFICIENT PEER-REVIEWED EVIDENCE",
            "research_unavailable": "RESEARCH TEMPORARILY UNAVAILABLE",
            "research_validation_failed": "RESEARCH EVIDENCE REJECTED",
            "research_error": "RESEARCH PIPELINE ERROR",
        }
        lines = [f"{headings[status]}: {result.get('message', '')}"]
        if result.get("research_stage"):
            lines.append(f"  Failed stage: {result['research_stage']}")
        lines.append(f"  Retryable: {'yes' if result.get('retryable') else 'no'}")
        errors = result.get("research_errors", []) or []
        if errors:
            lines.append("  Unresolved contract fields/issues:")
            for error in errors[:12]:
                if isinstance(error, dict):
                    detail = error.get("field") or error.get("reason") or str(error)
                else:
                    detail = str(error)
                lines.append(f"    - {detail}")
        coverage = result.get("coverage", {}) or {}
        if coverage.get("roles_failed"):
            lines.append(
                "  Failed collectors: " + ", ".join(sorted(coverage["roles_failed"]))
            )
        if coverage.get("not_determined"):
            lines.append(
                "  Not determined: " + ", ".join(coverage["not_determined"])
            )
        rejected = result.get("research_warnings", []) or []
        if rejected:
            lines.append(f"  Rejected evidence/claims: {len(rejected)} diagnostic(s).")
        lines.append("  No draft was created from this unsuccessful run.")
        return "\n".join(lines)

    lines = [
        f"QUANT-MODEL METADATA - {status.upper()} (NOT APPROVED - do not present as a canonical/authoritative fact):",
        f"  {result.get('message', '')}",
    ]
    if result.get("sources_consulted"):
        lines.append(f"  Sources consulted: {', '.join(result['sources_consulted'])}")
    if result.get("validation_issues"):
        lines.append("  Validation issues:")
        lines += [f"    - {issue}" for issue in result["validation_issues"]]
    if "label" in result:
        # a full describe_model()-shaped dict (existing draft found) - reuse
        # the same rendering, but the NEEDSREVIEW/DRAFT status line above
        # already carries the "not approved" warning.
        lines.append("")
        lines.append(qmg.format_model_answer(result, authority="unapproved"))
    return "\n".join(lines)


def _tokens_overlap(label: str, query: str) -> bool:
    label_tokens = set(re.findall(r"[a-z]+", label.lower()))
    query_tokens = set(re.findall(r"[a-z]+", query.lower()))
    return bool(label_tokens & query_tokens) and len(label_tokens & query_tokens) >= min(2, len(label_tokens))


_GENERIC_MODEL_TOKENS = {
    "model", "models", "pricing", "price", "option", "options", "risk",
    "stochastic", "volatility", "diffusion", "simulation", "method",
    "framework", "interest", "rate", "rates", "term", "structure",
    "european", "american", "jump", "jumps", "quantitative",
}


def _model_identity_matches(query: str, *identifiers: str) -> bool:
    """Require the record's identity to be COVERED by the query, not merely
    touched by it.

    This was a non-empty set intersection, so a single shared distinctive token
    was enough to reuse a record. A live run asked for the "Merton 1974
    structural credit risk model (On the Pricing of Corporate Debt)" and the
    surname `merton` alone matched the approved Black-Scholes-Merton record,
    which research_quant_model then returned, labelled APPROVED, as the answer
    to a question about corporate debt. One surname, two unrelated models: an
    intersection test cannot separate them, and removing `merton` from
    _GENERIC_MODEL_TOKENS would only break the queries that legitimately name
    Black-Scholes-Merton.

    The rule below is the one context_retriever._query_names_model already
    applies to the same question, which is why retrieval declined that match
    while this path accepted it.

    Each identifier is judged on its OWN. Merging a local name and a label into
    one bag makes the coverage test unreachable for anything whose two spellings
    differ, which is most of the graph.
    """
    query_tokens = set(re.findall(r"[a-z]+", query.lower())) - _GENERIC_MODEL_TOKENS
    if not query_tokens:
        return False

    for identifier in identifiers:
        name = str(identifier)
        # Callers pass a bare local name, a full URI, or a label. Only a URI
        # should be cut down; a label may legitimately contain "/", as the CGMY
        # draft's "Levy model / tempered stable process" does.
        if name.startswith(("http://", "https://")):
            name = name.rsplit("#", 1)[-1].rsplit("/", 1)[-1]
        # Split camelCase WITHOUT shredding acronyms: "SABRModel" must become
        # "SABR Model", not "S A B R Model". Splitting before every capital
        # erased SABR, CGMY and BGM entirely once single letters were dropped.
        expanded = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
        record_tokens = {
            token
            for token in re.findall(r"[a-z]+", expanded.lower())
            if len(token) > 1
        } - _GENERIC_MODEL_TOKENS
        if not record_tokens:
            continue

        if record_tokens <= query_tokens:
            return True
        # A shortened identity must still reach the whole record: "Black-Scholes"
        # names Black-Scholes-Merton; "Merton" on its own does not.
        #
        # Only a LOCAL NAME earns this relaxation. A label is prose and carries
        # incidental words, so two of its tokens prove nothing: "Cox-Ingersoll-
        # Ross" shares cox and ross with the label "binomial tree model
        # (Cox-Ross-Rubinstein)" and is a different model entirely.
        # The bar rises with the name's length instead of staying flat. Two
        # shared tokens out of three is an abbreviation; two out of ten is a
        # coincidence, which is how "Levy process" reached the CGMY draft. A
        # plain ratio was tried first and is wrong here, because a local name
        # like CarrGemanMadanYorCGMYPureJumpLevyModelTemperedStableProcess is
        # half identity and half description, so the full author list scores
        # only 0.4 while naming the model exactly.
        shared = record_tokens & query_tokens
        needed = 2 if len(record_tokens) <= 3 else 3
        if (
            " " not in name.strip()
            and len(record_tokens) >= 3
            and len(shared) >= needed
        ):
            return True
        # Parenthetical acronyms are identity-bearing parts of canonical labels:
        # (HJM), (BGM), (CGMY), (Cox-Ross-Rubinstein).
        for parenthetical in re.findall(r"\(([^)]+)\)", name):
            tokens = {
                token
                for token in re.findall(r"[a-z]+", parenthetical.lower())
                if len(token) > 1
            } - _GENERIC_MODEL_TOKENS
            if tokens and tokens <= query_tokens:
                return True
    return False


def _evidence_supports_target(query: str, evidence: dict) -> bool:
    """Require at least one cited source to mention the requested model."""
    target_tokens = set(re.findall(r"[a-z]+", _research_target_name(query).lower()))
    target_tokens -= _GENERIC_MODEL_TOKENS
    if not target_tokens:
        return False
    for source in evidence.get("sources", []):
        source_text = " ".join(
            str(source.get(field, ""))
            for field in ("title", "creators", "claim_text")
        )
        source_tokens = set(re.findall(r"[a-z]+", source_text.lower()))
        if target_tokens & source_tokens:
            return True
    return False


# ---------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------

def main() -> None:
    qmg.harden_stdio()
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(1)
    cmd = sys.argv[1]

    if cmd == "draft":
        model_key = sys.argv[2]
        result = draft_from_file(model_key)
        print(json.dumps(result, indent=2))

    elif cmd == "validate":
        model_key = sys.argv[2]
        evidence = load_evidence_file(model_key)
        g, model_uri = build_draft_graph(evidence)
        passed, issues, _ = validate_draft(g, model_uri)
        print(f"[{'PASS' if passed else 'FAIL'}] {model_key}")
        for issue in issues:
            print(f"  - {issue}")

    elif cmd == "approve":
        query = sys.argv[2]
        approver_flag = "--approver"
        approver = "unspecified"
        if approver_flag in sys.argv:
            approver = sys.argv[sys.argv.index(approver_flag) + 1]
        result = approve(query, approver)
        if result.ok:
            print(f"[APPROVED] {result.model_key} by {approver!r}")
        else:
            print(f"[REJECTED] {result.model_key}")
            for issue in result.issues:
                print(f"  - {issue}")

    elif cmd == "research":
        query = " ".join(sys.argv[2:])
        result = asyncio.run(research_quant_model(query))
        print(json.dumps(result, indent=2, default=str))

    elif cmd == "enrich":
        result = asyncio.run(enrich_draft(" ".join(sys.argv[2:])))
        print(json.dumps(result, indent=2))

    elif cmd in ("flag-gap", "clear-gap"):
        model_query = sys.argv[2]
        fields = [f.strip() for f in (
            sys.argv[sys.argv.index("--fields") + 1] if "--fields" in sys.argv else ""
        ).split(",") if f.strip()]
        reason = sys.argv[sys.argv.index("--reason") + 1] if "--reason" in sys.argv else ""
        # --values pairs positionally with --fields: what the reviewer
        # established, not merely that they consider the gap closed.
        raw_values = (sys.argv[sys.argv.index("--values") + 1]
                      if "--values" in sys.argv else "")
        supplied = [v.strip() for v in raw_values.split(",")] if raw_values else []
        values = dict(zip(fields, supplied)) if supplied else None
        changed = flag_research_gap(model_query, fields, values=values,
                                    reason=reason, clear=(cmd == "clear-gap"))
        print(json.dumps(changed, indent=2))

    else:
        print(f"Unknown command {cmd!r}. See module docstring / README.md.")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
