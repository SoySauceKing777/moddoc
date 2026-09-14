"""Targeted, post-research refinement for the quantitative-model graph.

This module is deliberately separate from :mod:`retrieval_agent` and from the
first-pass model researcher.  Retrieval remains read-only and latency-bound;
the refiner runs as an explicit maintenance job:

    deterministic audit -> one field agent -> independent verifier
        -> deterministic RDF update -> SHACL/provenance validation

Only draft records are writable.  Approved records are audited and reported,
but never silently changed.  An interrupted run is also honest: every silent
gap discovered in a draft is persisted as ``qf:fieldNotDetermined`` before any
network call begins.
"""

from __future__ import annotations

import argparse
import asyncio
import ast
from dataclasses import asdict, dataclass
from enum import Enum
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Optional

from rdflib import Graph, Literal, RDF, RDFS, URIRef
from rdflib.namespace import XSD

import quant_model_agent as qma
import quant_model_graph as qmg
import research_pipeline as rp
import discovery_leads
from windows_popen_transport import WindowsPopenTransport


SCHOLAR_GATEWAY_MCP_URL = os.environ.get(
    "QM_SCHOLAR_GATEWAY_MCP_URL",
    "https://connector.scholargateway.ai/mcp",
)
# The server key controls the MCP tool prefix used by Claude Code.
SCHOLAR_GATEWAY_SERVER_KEY = "scholar_gateway"
SCHOLAR_GATEWAY_TOOL = "mcp__scholar_gateway__semanticSearch"
REFINER_CACHE_VERSION = "quant-model-refiner-v4-bounded-search-calls"
REFINER_TIMEOUT_SECONDS = int(os.environ.get("QM_REFINER_TIMEOUT", "300"))
REFINER_FIELD_BUDGET_USD = float(
    os.environ.get("QM_REFINER_FIELD_BUDGET_USD", "1.00")
)
REFINER_FIELD_MAX_TURNS = int(os.environ.get("QM_REFINER_FIELD_MAX_TURNS", "10"))
REFINER_API_RETRY_FRAMES = int(os.environ.get("QM_REFINER_API_RETRY_FRAMES", "4"))
REFINER_VERIFY_BUDGET_USD = float(
    os.environ.get("QM_REFINER_VERIFY_BUDGET_USD", "1.00")
)
REFINER_VERIFY_MAX_TURNS = int(os.environ.get("QM_REFINER_VERIFY_MAX_TURNS", "12"))
REFINER_MAX_FIELDS = int(os.environ.get("QM_REFINER_MAX_FIELDS", "8"))
REFINER_CONCURRENCY = max(1, int(os.environ.get("QM_REFINER_CONCURRENCY", "2")))


class FindingKind(str, Enum):
    DECLARED_GAP = "declared_gap"
    SILENT_MISSING = "silent_missing"
    CONTRADICTORY_EMPTY = "contradictory_empty"
    GAP_WITH_VALUE = "gap_with_value"
    INAPPLICABLE_WITH_VALUE = "inapplicable_with_value"
    CONFLICTING_STATE = "conflicting_state"
    UNKNOWN_GAP_FIELD = "unknown_gap_field"


@dataclass(frozen=True)
class AuditFinding:
    graph: str
    model_uri: str
    model_label: str
    field: str
    kind: str
    priority: str
    reason: str
    researchable: bool
    evidence_clues: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["evidence_clues"] = list(self.evidence_clues)
        return payload


# Every field whose absence has a graph-level representation.  Fields outside
# qma._FIELD_VALUE_SHAPES are still audited, but are not auto-written by agents.
_FIELD_PREDICATES: dict[str, URIRef] = {
    "label": RDFS.label,
    "definition": qmg.SKOS.definition,
    "sources": qmg.QF.hasSource,
    "inputs": qmg.QF.hasInput,
    "outputs": qmg.QF.hasOutput,
    "assumptions": qmg.QF.hasAssumption,
    "equations": qmg.QF.hasEquation,
    "model_family": qmg.QF.modelFamily,
    "numerical_method": qmg.QF.numericalMethod,
    "limitations": qmg.QF.hasLimitation,
    "calibration_parameters": qmg.QF.hasCalibrationParameter,
    "applies_to": qmg.QF.appliesTo,
    "requires_exercise_convention": qmg.QF.requiresExerciseConvention,
    "supports_early_exercise": qmg.QF.supportsEarlyExercise,
    "implementation": qmg.QF.implementedBy,
}

_CORE_FIELDS = frozenset({
    "label", "definition", "sources", "inputs", "outputs", "assumptions",
    "equations", "model_family", "numerical_method", "implementation",
})
_RECONCILED_FIELDS = frozenset({
    "limitations", "calibration_parameters", "requires_exercise_convention",
    "supports_early_exercise", "applies_to",
})
_AUTO_REPAIR_FIELDS = frozenset(qma._FIELD_VALUE_SHAPES)

_EVIDENCE_HINTS: dict[str, re.Pattern[str]] = {
    "calibration_parameters": re.compile(
        r"\bcalibrat(?:e|ed|es|ing|ion)\b|"
        r"\bparameters?\b.{0,45}\b(?:fit|fitted|estimate|estimated)\b|"
        r"\b(?:fit|fitted|estimate|estimated)\b.{0,45}\bparameters?\b",
        re.IGNORECASE,
    ),
    "limitations": re.compile(
        r"\blimitations?\b|\bshortcomings?\b|\bfailure modes?\b",
        re.IGNORECASE,
    ),
    "numerical_method": re.compile(
        r"\bmonte carlo\b|\bfourier\b|\bpde\b|\blattice\b|\bclosed[- ]form\b",
        re.IGNORECASE,
    ),
    "model_family": re.compile(
        r"\bmodel family\b|\bjump[- ]diffusion\b|\bstochastic volatility\b|"
        r"\bshort[- ]rate\b|\bforward[- ]rate\b|\bl[ée]vy\b",
        re.IGNORECASE,
    ),
    # Deliberately narrower than research_pipeline's _EXERCISABLE_CONTENT. That
    # regex answers "does this model price something exercisable at all"; this
    # one answers "does the graph already NAME a contract somewhere", which is
    # what separates a contradictory empty field from a merely silent one.
    # Payoff, smile and moneyness vocabulary is evidence of the former and says
    # nothing about the latter.
    "applies_to": re.compile(
        r"\b(?:vanilla|equity|index|stock|call|put)\s+options?\b|"
        r"\boptions?\s+on\b|\binterest[- ]rate\s+swaps?\b|"
        r"\bswaptions?\b|\bcaps?\s+and\s+floors?\b|"
        r"\bfinancial\s+instruments?\b|\bunderlying\s+contract\b",
        re.IGNORECASE,
    ),
}


def _has_field_value(graph: Graph, model_uri: URIRef, field: str) -> bool:
    if field == "equations":
        return bool(list(graph.objects(model_uri, qmg.QF.hasEquation))) or (
            model_uri, qmg.QF.qualitativeOnly, Literal(True)
        ) in graph
    if field == "applies_to":
        return bool(
            list(graph.objects(model_uri, qmg.QF.appliesTo))
            or list(graph.objects(model_uri, qmg.QF.appliesToText))
        )
    predicate = _FIELD_PREDICATES.get(field)
    return bool(predicate and list(graph.objects(model_uri, predicate)))


def _model_text_fragments(graph: Graph, model_uri: URIRef) -> list[str]:
    fragments: list[str] = []
    for predicate in (RDFS.label, qmg.SKOS.definition, RDFS.comment):
        fragments.extend(str(value) for value in graph.objects(model_uri, predicate))
    for predicate in (
        qmg.QF.hasInput, qmg.QF.hasOutput, qmg.QF.hasAssumption,
        qmg.QF.hasEquation, qmg.QF.hasLimitation,
    ):
        for node in graph.objects(model_uri, predicate):
            fragments.extend(str(value) for value in graph.objects(node, RDFS.label))
            fragments.extend(str(value) for value in graph.objects(node, qmg.SKOS.definition))
    for source in graph.objects(model_uri, qmg.QF.hasSource):
        fragments.extend(str(value) for value in graph.objects(source, qmg.QF.claimText))
        fragments.extend(str(value) for value in graph.objects(source, qmg.DCT.title))
    return [" ".join(fragment.split()) for fragment in fragments if fragment.strip()]


def _evidence_clues(graph: Graph, model_uri: URIRef, field: str) -> tuple[str, ...]:
    pattern = _EVIDENCE_HINTS.get(field)
    if pattern is None:
        return ()
    matches: list[str] = []
    for fragment in _model_text_fragments(graph, model_uri):
        if pattern.search(fragment):
            compact = fragment if len(fragment) <= 220 else fragment[:217] + "..."
            if compact not in matches:
                matches.append(compact)
        if len(matches) == 3:
            break
    return tuple(matches)


def _selected_models(graph: Graph, query: Optional[str]) -> list[URIRef]:
    models = sorted(set(graph.subjects(RDF.type, qmg.QF.QuantitativeModel)), key=str)
    if not query:
        return models
    hit = qmg.find_model(graph, query)
    if hit is None:
        return []
    label = str(next(graph.objects(hit, RDFS.label), ""))
    exact = query.strip() in {str(hit), str(hit).rsplit("#", 1)[-1], label}
    return [hit] if exact or qma._model_identity_matches(query, str(hit), label) else []


def _audit_one_graph(graph: Graph, graph_name: str,
                     query: Optional[str]) -> tuple[list[AuditFinding], list[dict]]:
    findings: list[AuditFinding] = []
    validations: list[dict] = []
    for model_uri in _selected_models(graph, query):
        label = str(next(graph.objects(model_uri, RDFS.label), model_uri))
        undetermined = {str(value) for value in graph.objects(
            model_uri, qmg.QF.fieldNotDetermined)}
        inapplicable = {str(value) for value in graph.objects(
            model_uri, qmg.QF.fieldNotApplicable)}

        for field in sorted(undetermined | inapplicable):
            if field not in _FIELD_PREDICATES:
                findings.append(AuditFinding(
                    graph_name, str(model_uri), label, field,
                    FindingKind.UNKNOWN_GAP_FIELD.value, "high",
                    "The graph records a state for a field the refiner schema does not know.",
                    False,
                ))
        for field in sorted(undetermined & inapplicable):
            findings.append(AuditFinding(
                graph_name, str(model_uri), label, field,
                FindingKind.CONFLICTING_STATE.value, "high",
                "The field is simultaneously not determined and not applicable.",
                False,
            ))

        for field in sorted(_FIELD_PREDICATES):
            has_value = _has_field_value(graph, model_uri, field)
            clues = _evidence_clues(graph, model_uri, field)
            writable = graph_name == "draft" and field in _AUTO_REPAIR_FIELDS

            if field in inapplicable:
                if has_value:
                    findings.append(AuditFinding(
                        graph_name, str(model_uri), label, field,
                        FindingKind.INAPPLICABLE_WITH_VALUE.value, "high",
                        "A value is asserted for a field declared not applicable.",
                        False, clues,
                    ))
                continue

            if field in undetermined:
                findings.append(AuditFinding(
                    graph_name, str(model_uri), label, field,
                    (FindingKind.GAP_WITH_VALUE.value if has_value
                     else FindingKind.DECLARED_GAP.value),
                    "high",
                    ("The field has a value, but its unresolved marker was never reconciled."
                     if has_value else
                     "The first research pass explicitly reported that this field was not established."),
                    writable, clues,
                ))
                continue

            expected = field in _CORE_FIELDS or field in _RECONCILED_FIELDS
            if has_value or not expected:
                continue
            kind = (FindingKind.CONTRADICTORY_EMPTY if clues
                    else FindingKind.SILENT_MISSING)
            reason = (
                "The field is empty even though existing graph evidence discusses it; "
                "the absence was never reconciled."
                if clues else
                "The field is empty but is marked neither not determined nor not applicable."
            )
            findings.append(AuditFinding(
                graph_name, str(model_uri), label, field, kind.value,
                "high" if clues or field in _CORE_FIELDS else "medium",
                reason, writable, clues,
            ))

        stage = "approval" if graph_name == "approved" else "draft"
        provenance = qmg.validate_provenance(model_uri, graph, stage=stage)
        if provenance:
            validations.append({
                "graph": graph_name,
                "model_uri": str(model_uri),
                "model_label": label,
                "provenance_issues": provenance,
            })
    return findings, validations


def audit_graph(*, scope: str = "all", query: Optional[str] = None) -> dict[str, Any]:
    """Audit without an LLM or network call.

    ``scope='all'`` reports both trust partitions.  Only findings in the draft
    partition are ever marked ``researchable``.
    """
    if scope not in {"all", "drafts", "approved"}:
        raise ValueError("scope must be one of: all, drafts, approved")
    findings: list[AuditFinding] = []
    validations: list[dict] = []
    models_scanned = 0
    if scope in {"all", "drafts"}:
        graph = qmg.load_drafts()
        models_scanned += len(_selected_models(graph, query))
        found, checked = _audit_one_graph(graph, "draft", query)
        findings.extend(found)
        validations.extend(checked)
    if scope in {"all", "approved"}:
        graph = qmg.load_ontology()
        models_scanned += len(_selected_models(graph, query))
        found, checked = _audit_one_graph(graph, "approved", query)
        findings.extend(found)
        validations.extend(checked)

    priority_order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda item: (
        priority_order.get(item.priority, 9), item.model_label.casefold(), item.field,
    ))
    by_kind: dict[str, int] = {}
    for finding in findings:
        by_kind[finding.kind] = by_kind.get(finding.kind, 0) + 1
    return {
        "scope": scope,
        "query": query,
        "models_scanned": models_scanned,
        "finding_count": len(findings),
        "researchable_count": sum(finding.researchable for finding in findings),
        "counts_by_kind": by_kind,
        "findings": [finding.to_dict() for finding in findings],
        "validation": validations,
    }


def _requested_fields(brief: str, role: str) -> tuple[str, ...]:
    """Read only the dispatch declaration, never JSON keys in its schema.

    The first implementation searched the whole brief for quoted field names.
    A calibration value schema contains the object keys ``"label"`` and
    ``"definition"``, so one calibration job silently became a three-field
    job and exhausted its budget repeatedly.
    """
    single = re.search(r"downstream field '([a-z_]+)'", brief)
    if single and single.group(1) in qma._FIELD_VALUE_SHAPES:
        return (single.group(1),)
    grouped = re.search(r"specific fields for the model:\s*(\[[^\]]*\])", brief)
    if grouped:
        try:
            values = ast.literal_eval(grouped.group(1))
        except (SyntaxError, ValueError):
            values = []
        named = tuple(
            str(field) for field in values
            if str(field) in qma._FIELD_VALUE_SHAPES
        )
        if named:
            return named
    return tuple(qma._ROLE_OUTPUT_FIELDS.get(role, ()))


async def _run_json_agent(prompt: str, system_prompt: str, *, budget: float,
                          max_turns: int, purpose: str) -> tuple[Optional[dict], dict]:
    """Use Scholar Gateway first and retry with WebSearch-only if MCP fails."""
    from claude_agent_sdk import (
        AssistantMessage, ClaudeAgentOptions, ResultMessage, ServerToolUseBlock,
        SystemMessage, TextBlock, ToolUseBlock, query,
    )

    attempts = (True, False)
    last_error = "agent_returned_no_json"
    for use_scholar in attempts:
        tools = ["WebSearch"]
        servers: dict[str, Any] = {}
        stderr_lines: list[str] = []
        if use_scholar:
            tools.insert(0, SCHOLAR_GATEWAY_TOOL)
            servers[SCHOLAR_GATEWAY_SERVER_KEY] = {
                "type": "http", "url": SCHOLAR_GATEWAY_MCP_URL,
            }
        options = ClaudeAgentOptions(
            model=os.environ.get("QM_REFINER_MODEL", "claude-sonnet-5"),
            tools=tools,
            allowed_tools=tools,
            mcp_servers=servers,
            strict_mcp_config=True,
            system_prompt=system_prompt,
            max_turns=max_turns,
            max_budget_usd=budget,
            stderr=stderr_lines.append,
        )
        transport = (
            WindowsPopenTransport(prompt, options)
            if os.name == "nt" and os.environ.get("QM_WINDOWS_POPEN_TRANSPORT", "1") != "0"
            else None
        )
        text_out = ""
        tool_names: list[str] = []
        metrics: dict[str, Any] = {"provider": "scholar_gateway+web" if use_scholar else "web"}
        started = time.perf_counter()

        async def collect() -> None:
            nonlocal text_out
            api_retry_frames = 0
            async for message in query(
                prompt=prompt, options=options, transport=transport,
            ):
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, TextBlock):
                            text_out += block.text
                        elif isinstance(block, (ToolUseBlock, ServerToolUseBlock)):
                            tool_names.append(block.name)
                elif isinstance(message, SystemMessage) and message.subtype == "api_retry":
                    api_retry_frames += 1
                    metrics["api_retry_frames"] = api_retry_frames
                    if api_retry_frames >= REFINER_API_RETRY_FRAMES:
                        raise RuntimeError("claude_api_retry_limit")
                elif isinstance(message, ResultMessage):
                    usage = getattr(message, "usage", None) or {}
                    if not isinstance(usage, dict):
                        usage = getattr(usage, "__dict__", {}) or {}
                    metrics.update({
                        "turns": getattr(message, "num_turns", None),
                        "cost_usd": getattr(message, "total_cost_usd", None),
                        "input_tokens": usage.get("input_tokens"),
                        "output_tokens": usage.get("output_tokens"),
                        "cache_read_tokens": usage.get("cache_read_input_tokens"),
                    })

        try:
            await asyncio.wait_for(collect(), timeout=REFINER_TIMEOUT_SECONDS)
            parsed = qma._json_from_text(text_out)
            if isinstance(parsed, dict):
                metrics["tools_used"] = tool_names
                if not tool_names:
                    last_error = "no_research_tool_used"
                    qma._log_research_pipeline(
                        "refiner_agent_attempt_failed", purpose,
                        provider=metrics["provider"], error=last_error,
                    )
                    continue
                unresolved = (
                    ("claims" in parsed and not parsed.get("claims"))
                    or str(parsed.get("verdict", "")).lower() == "uncertain"
                )
                used_web = any(
                    name.casefold() in {"websearch", "web_search"}
                    for name in tool_names
                )
                if use_scholar and unresolved and not used_web:
                    # A Wiley-only miss is not a literature-wide miss. Force
                    # the promised WebSearch fallback if the agent stopped
                    # after Scholar Gateway instead of doing it itself.
                    last_error = "scholar_only_unresolved"
                    qma._log_research_pipeline(
                        "refiner_agent_attempt_failed", purpose,
                        provider=metrics["provider"], error=last_error,
                    )
                    continue
                metrics["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
                qma._log_research_pipeline(
                    "refiner_agent_complete", purpose, **metrics,
                )
                return parsed, metrics
            last_error = "invalid_json"
        except asyncio.TimeoutError:
            detail = " | ".join(stderr_lines[-3:])
            last_error = f"timeout: {detail}" if detail else "timeout"
        except Exception as exc:  # noqa: BLE001 - WebSearch fallback is intentional
            last_error = f"{type(exc).__name__}:{str(exc)[:180]}"
        qma._log_research_pipeline(
            "refiner_agent_attempt_failed", purpose,
            provider=metrics["provider"], error=last_error,
        )
        if not use_scholar:
            break
        # Retry Web-only only when Scholar itself is unavailable. A budget or
        # turn-limit failure already consumed a complete agent attempt; doing
        # it all again was the main source of multi-minute apparent hangs.
        provider_failure = any(marker in last_error.casefold() for marker in (
            "oauth", "authenticat", "mcp", "scholar_gateway",
            "scholar gateway", "mcp server unavailable",
        ))
        if not provider_failure and last_error != "scholar_only_unresolved":
            break
    return None, {"error": last_error}


async def _run_refinement_specialist(model_name: str, role: str, brief: str,
                                     attempt: int = 1,
                                     search_override: Optional[str] = None) -> dict:
    """Field collector used only by the maintenance refiner.

    Unlike the first-pass collectors, this path has no Consensus tool at all.
    """
    fields = _requested_fields(brief, role)
    # research_model_field supplies the first pipeline's Consensus-first
    # search_override. This runner deliberately owns a different provider
    # policy, so retain the field question but never inherit that instruction.
    search = " ".join(
        qma._FIELD_QUERY_TEMPLATES[field].format(model=model_name)
        for field in fields if field in qma._FIELD_QUERY_TEMPLATES
    )
    leads = [lead for field in fields for lead in discovery_leads.matching(model_name, field)]
    lead_hint = " ".join(
        f"Discovery lead (unverified): {lead.get('statement')} Cited URLs: "
        f"{', '.join(lead.get('urls') or ([lead.get('url')] if lead.get('url') else []))}"
        for lead in leads
    )
    cache_key = {
        "version": REFINER_CACHE_VERSION,
        "model": " ".join(model_name.split()).casefold(),
        "role": role,
        "fields": fields,
        "search": search,
        "attempt": attempt,
        "provider": "wiley-scholar-gateway+authoritative-web",
        "discovery_leads": [(lead.get("id"), lead.get("statement"),
                             tuple(lead.get("urls") or ([lead.get("url")] if lead.get("url") else [])))
                            for lead in leads],
    }
    cached = qma._read_research_cache(
        "refiner_specialist", cache_key, include_legacy=False,
    )
    if cached is not None:
        return {
            **qma._sanitize_specialist_packet(dict(cached), model_name, role),
            "terminal_for_field": True,
        }

    shapes = " ".join(
        f"For field '{field}': {qma._FIELD_VALUE_SHAPES[field]}"
        for field in fields
    )
    system_prompt = (
        "You are a field-level evidence collector for quantitative-model metadata. "
        "Call Wiley Scholar Gateway semanticSearch first with one short standalone search "
        "query of roughly 8-14 words, such as 'What does the BGM LIBOR market model apply to?' "
        "Do not put instructions, source rules, or multiple questions into the search query. "
        "The corpus is Wiley-only, so a miss is NOT proof that literature does not "
        "exist. Search broadly using acronyms, alternate spellings, original authors, related "
        "model-family terms, product names, and application terminology. If it is unavailable "
        "or lacks exact-model evidence, use similarly short WebSearch queries, restricted "
        "to DOI, journal, publisher, or university pages. Exclude blogs, vendor explainers, "
        "Wikipedia, working papers, SSRN, and unverified snippets. Return only JSON. Never "
        "write RDF/Turtle and never answer from model memory. Every claim must cite exactly "
        "one returned source id. Make at most four search-tool calls in total; after the fourth "
        "call, immediately return the best supported JSON result or an empty claims array."
    )
    prompt = (
        f"Target model: {model_name}. Requested field(s): {list(fields)}. {search} {lead_hint} {brief} "
        "Do not stop at the first exact-name miss: inspect related terminology and cited-paper "
        "chains. If a discovery lead includes cited URLs, inspect those URLs as candidate "
        "sources and compare their actual content with the lead statement; never treat the "
        "AI Overview itself as scholarly evidence. It may nevertheless be returned as an "
        "explicitly labeled source_type=AIOverview, source_role=discovery, with its answer "
        "text and URL preserved. Retain claims only when the cited page or the labeled AI "
        "Overview supports the statement. "
        "or an unambiguous named formulation of it. "
        f"Mandatory value contract: {shapes} Return at most one claim per requested field and "
        "at most four sources. Return {\"role\":...,\"claims\":[{\"field\":...,"
        "\"value\":...,\"evidence_ref\":...}],\"sources\":[{\"id\":...,"
        "\"title\":...,\"creators\":...,\"year\":...,"
        "\"pages\":...,\"url\":...,\"source_type\":\"PeerReviewedPaper|AcademicBook|AIOverview\","
        "\"source_role\":\"original|foundational|extension|validation|implementation|secondary|discovery|unclassified\","
        "\"claim_text\":...}]}. If no admissible source explicitly supports the field, "
        "return an empty claims array; do not infer a value."
    )
    parsed, metrics = await _run_json_agent(
        prompt, system_prompt, budget=REFINER_FIELD_BUDGET_USD,
        max_turns=REFINER_FIELD_MAX_TURNS,
        purpose=f"{model_name}:{','.join(fields)}:collect",
    )
    if parsed is None:
        return {
            "role": role, "claims": [], "sources": [],
            "error": f"refiner_specialist_{metrics.get('error', 'failed')}",
            "retryable": False,
            "terminal_for_field": True,
        }
    parsed["role"] = role
    sanitized = qma._sanitize_specialist_packet(parsed, model_name, role)
    if not sanitized.get("error"):
        qma._write_research_cache("refiner_specialist", cache_key, sanitized)
    return {**sanitized, "terminal_for_field": True}


async def _verify_candidate(model_name: str, field: str, claim: dict,
                            source: dict) -> dict:
    compact_source = {
        key: source.get(key)
        for key in ("id", "title", "creators", "year", "pages", "url", "claim_text")
    }
    if isinstance(compact_source.get("claim_text"), str):
        compact_source["claim_text"] = compact_source["claim_text"][:1800]
    candidate = {
        "model": model_name,
        "field": field,
        "value": claim.get("value"),
        "source": compact_source,
    }
    cache_key = {
        "version": REFINER_CACHE_VERSION,
        "candidate_sha256": hashlib.sha256(
            json.dumps(candidate, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest(),
    }
    cached = qma._read_research_cache(
        "refiner_verifier", cache_key, include_legacy=False,
    )
    if cached is not None:
        return cached

    system_prompt = (
        "You independently verify one proposed quantitative-model graph field. Use Scholar "
        "Gateway to search the cited title/model first; if unavailable or outside Wiley, use "
        "WebSearch only on the DOI landing page, journal/publisher page, or an institutional "
        "copy. Check exact model identity, exact field meaning, and every structured list item. "
        "Do not repair or embellish the candidate. Return only JSON with verdict supported, "
        "unsupported, or uncertain. A snippet that merely mentions the model is insufficient."
    )
    prompt = (
        "Verify this candidate against the cited scholarly source:\n"
        + json.dumps(candidate, ensure_ascii=False, default=str)
        + "\nReturn {\"verdict\":\"supported|unsupported|uncertain\","
          "\"reason\":\"concise explanation\",\"verified_url\":\"...\"}."
    )
    parsed, metrics = await _run_json_agent(
        prompt, system_prompt, budget=REFINER_VERIFY_BUDGET_USD,
        max_turns=REFINER_VERIFY_MAX_TURNS,
        purpose=f"{model_name}:{field}:verify",
    )
    if parsed is None:
        return {"verdict": "uncertain", "reason": metrics.get("error", "verification failed")}
    verdict = str(parsed.get("verdict", "uncertain")).strip().lower()
    if verdict not in {"supported", "unsupported", "uncertain"}:
        verdict = "uncertain"
    result = {
        "verdict": verdict,
        "reason": str(parsed.get("reason", ""))[:600],
        "verified_url": str(parsed.get("verified_url", ""))[:1000],
    }
    # Only a positive verdict is durable. An "unsupported" verdict is a
    # judgement about ONE candidate claim, and the next research pass produces
    # a different candidate - caching it rejected the new claim on the old
    # claim's evidence. Derman Kani's model_family stayed broken that way and
    # resolved on the first attempt after the cache was cleared.
    if verdict == "supported":
        qma._write_research_cache("refiner_verifier", cache_key, result)
    return result


def _clone_graph(graph: Graph) -> Graph:
    clone = Graph()
    for prefix, namespace in graph.namespaces():
        clone.bind(prefix, namespace)
    for triple in graph:
        clone.add(triple)
    return clone


def _new_validation_issues(before: list[str], after: list[str]) -> list[str]:
    """Return only defects introduced by the proposed field update."""
    existing = set(before)
    return [issue for issue in after if issue not in existing]


def _attach_source(graph: Graph, model_uri: URIRef, raw_source: dict) -> Optional[URIRef]:
    source = rp.normalise_source(raw_source)
    if rp.source_issues(source, role="refiner", peer_reviewed_only=True):
        return None
    source_id = str(source.get("id", "")).strip()
    if not source_id:
        return None
    model_local = str(model_uri).rsplit("#", 1)[-1]
    evidence_uri = qmg.QF[f"{model_local}_Evidence_{qma._slug(source_id)}"]
    if (evidence_uri, RDF.type, qmg.QF.Evidence) not in graph:
        graph.add((evidence_uri, RDF.type, qmg.QF.Evidence))
        graph.add((evidence_uri, RDFS.label, Literal(source["title"], lang="en")))
        graph.add((evidence_uri, qmg.DCT.title, Literal(source["title"])))
        graph.add((evidence_uri, qmg.DCT.creator, Literal(source["creators"])))
        if source.get("year"):
            graph.add((evidence_uri, qmg.DCT.issued, Literal(str(source["year"]))))
        graph.add((evidence_uri, qmg.QF.claimText, Literal(source["claim_text"])))
        graph.add((evidence_uri, qmg.QF.retrievalDate, Literal(
            source.get("retrieval_date") or time.strftime("%Y-%m-%d"),
            datatype=XSD.date,
        )))
        if source.get("source_type"):
            graph.add((evidence_uri, qmg.QF.sourceType,
                       qmg.QF[source["source_type"]]))
        role_local = {
            "original": "OriginalSource",
            "foundational": "FoundationalSource",
            "extension": "ExtensionSource",
            "validation": "ValidationSource",
            "implementation": "ImplementationSource",
            "secondary": "SecondarySource",
            "discovery": "DiscoverySource",
            "unclassified": "UnclassifiedSource",
        }[rp.normalise_source_role(source.get("source_role"))]
        graph.add((evidence_uri, qmg.QF.sourceRole, qmg.QF[role_local]))
        if source.get("url"):
            graph.add((evidence_uri, qmg.QF.sourceURL,
                       Literal(source["url"], datatype=XSD.anyURI)))
        graph.add((evidence_uri, qmg.DCT.bibliographicCitation,
                   Literal(qma._fmt_citation(source))))
    graph.add((model_uri, qmg.QF.hasSource, evidence_uri))
    return evidence_uri


async def _call_verifier(verifier, model_name: str, field: str,
                         claim: dict, source: dict) -> dict:
    result = verifier(model_name, field, claim, source)
    if inspect.isawaitable(result):
        result = await result
    return result if isinstance(result, dict) else {
        "verdict": "uncertain", "reason": "verifier returned a non-object"
    }


def _emit_progress(callback, message: str) -> None:
    if callback is not None:
        callback(message)


async def refine_drafts(query: Optional[str] = None, *,
                        field: Optional[str] = None,
                        max_fields: Optional[int] = None,
                        specialist_runner=None,
                        verifier_runner=None,
                        dry_run: bool = False,
                        progress=None) -> dict[str, Any]:
    """Research and repair only the fields selected by the deterministic audit."""
    initial = audit_graph(scope="drafts", query=query)
    candidates_by_key: dict[tuple[str, str], dict] = {}
    for finding in initial["findings"]:
        if finding["researchable"]:
            candidates_by_key[(finding["model_uri"], finding["field"])] = finding
    candidates = sorted(
        candidates_by_key.values(),
        key=lambda item: (
            0 if item["priority"] == "high" else 1,
            item["model_label"].casefold(), item["field"],
        ),
    )
    # Without this filter the deterministic sort re-picks the SAME field every
    # run, so one field that cannot be resolved permanently starves its
    # siblings: the discrete hazard rate model's numerical_method was skipped
    # four times running while model_family ahead of it kept failing.
    if field:
        candidates = [item for item in candidates if item["field"] == field]
    limit = REFINER_MAX_FIELDS if max_fields is None else max_fields
    selected = candidates if limit <= 0 else candidates[:limit]
    deferred = candidates[len(selected):]
    _emit_progress(
        progress,
        f"audit complete: {initial['models_scanned']} model(s), "
        f"{len(candidates)} researchable field(s), {len(selected)} selected",
    )
    if dry_run:
        return {
            "status": "audit_only",
            "audit": initial,
            "selected_jobs": selected,
            "deferred_jobs": deferred,
        }

    drafts = qmg.load_drafts()
    markers_added: list[dict[str, str]] = []
    # Persist every discovered draft ambiguity, including jobs deferred by the
    # token cap. A crash or connector outage must leave an honest work queue.
    for finding in candidates:
        model_uri = URIRef(finding["model_uri"])
        marker = (model_uri, qmg.QF.fieldNotDetermined, Literal(finding["field"]))
        if marker not in drafts:
            drafts.add(marker)
            markers_added.append({
                "model_uri": str(model_uri), "field": finding["field"],
            })
    if markers_added:
        qmg._write_drafts(drafts)

    collector = specialist_runner or _run_refinement_specialist
    verifier = verifier_runner or _verify_candidate
    semaphore = asyncio.Semaphore(REFINER_CONCURRENCY)

    async def collect_one(job: dict) -> tuple[dict, dict]:
        started = time.perf_counter()
        _emit_progress(
            progress,
            f"researching {job['model_label']} -> {job['field']} "
            f"(timeout {REFINER_TIMEOUT_SECONDS}s)",
        )
        async with semaphore:
            packet = await qma.research_model_field(
                job["model_label"], job["field"], specialist_runner=collector,
            )
        _emit_progress(
            progress,
            f"research finished {job['model_label']} -> {job['field']}: "
            f"{packet.get('field_status', packet.get('error', 'unknown'))} "
            f"in {time.perf_counter() - started:.1f}s",
        )
        return job, packet

    collected = await asyncio.gather(*(collect_one(job) for job in selected))
    resolved: list[dict] = []
    unresolved: list[dict] = []

    for job, packet in collected:
        field = job["field"]
        if packet.get("field_status") != rp.FieldStatus.COMPLETE.value:
            unresolved.append({
                **job, "stage": "research", "field_status": packet.get("field_status"),
                "error": packet.get("error"),
            })
            continue
        claims = [claim for claim in packet.get("claims", []) if isinstance(claim, dict)]
        if len(claims) != 1:
            unresolved.append({
                **job, "stage": "research", "error": "expected_exactly_one_field_claim",
                "claim_count": len(claims),
            })
            continue
        claim = claims[0]
        source = next((
            source for source in packet.get("sources", [])
            if isinstance(source, dict)
            and str(source.get("id", "")) == str(claim.get("evidence_ref", ""))
        ), None)
        if source is None:
            unresolved.append({
                **job, "stage": "research", "error": "claim_source_not_returned",
            })
            continue

        _emit_progress(
            progress,
            f"verifying {job['model_label']} -> {field} against {source.get('title', 'source')}",
        )
        verification = await _call_verifier(
            verifier, job["model_label"], field, claim, source,
        )
        if verification.get("verdict") != "supported":
            unresolved.append({
                **job, "stage": "verification", "verification": verification,
            })
            continue

        model_uri = URIRef(job["model_uri"])
        before = _clone_graph(drafts)
        baseline_graph = qmg.extract_model_subgraph(before, model_uri)
        _baseline_passed, baseline_issues, _baseline_report = qma.validate_draft(
            baseline_graph, model_uri,
        )
        evidence_uri = _attach_source(drafts, model_uri, source)
        try:
            applied = evidence_uri is not None and qma._apply_enrichment(
                drafts, model_uri, field, claim.get("value"), evidence_uri,
            )
        except (TypeError, ValueError) as exc:
            applied = False
            apply_error = f"{type(exc).__name__}: {exc}"
        else:
            apply_error = "field value was rejected by the deterministic writer"
        if not applied:
            drafts = before
            unresolved.append({**job, "stage": "apply", "error": apply_error})
            continue

        drafts.remove((model_uri, qmg.QF.fieldNotDetermined, Literal(field)))
        drafts.add((model_uri, RDFS.comment, Literal(
            f"Targeted refiner resolved {field}; independently verified against "
            f"{source.get('title', source.get('id', 'scholarly evidence'))}.",
            lang="en",
        )))
        model_graph = qmg.extract_model_subgraph(drafts, model_uri)
        passed, issues, _report = qma.validate_draft(model_graph, model_uri)
        new_issues = _new_validation_issues(baseline_issues, issues)
        if not passed and new_issues:
            drafts = before
            unresolved.append({
                **job, "stage": "post_validation", "error": "graph_validation_failed",
                "issues": new_issues,
                "pre_existing_issues": baseline_issues,
            })
            continue
        resolution = {
            **job, "source_id": source.get("id"),
            "source_title": source.get("title"),
            "verification": verification,
        }
        if issues:
            resolution["pre_existing_issues"] = issues
        resolved.append(resolution)
        for lead in discovery_leads.matching(job["model_label"], field):
            discovery_leads.update(
                lead["id"], status="supported", supporting_source_id=source.get("id"),
                supporting_source_title=source.get("title"),
            )
        _emit_progress(progress, f"resolved {job['model_label']} -> {field}")

    if resolved or markers_added:
        qmg._write_drafts(drafts)
    final_audit = audit_graph(scope="drafts", query=query)
    _emit_progress(
        progress,
        f"refinement finished: {len(resolved)} resolved, {len(unresolved)} unresolved, "
        f"{len(deferred)} deferred",
    )
    qmg.append_research_log({
        "action": "refine_graph",
        "queried_model": query or "*",
        "provider_order": ["Wiley Scholar Gateway", "authoritative WebSearch"],
        "markers_added": markers_added,
        "resolved": [{"model_uri": item["model_uri"], "field": item["field"]}
                     for item in resolved],
        "unresolved": [{"model_uri": item["model_uri"], "field": item["field"],
                        "stage": item.get("stage"),
                        "error": item.get("error"),
                        "issues": item.get("issues", [])}
                       for item in unresolved],
        "approval_status": "unchanged",
    })
    return {
        "status": "complete" if not unresolved and not deferred else "incomplete",
        "models_scanned": initial["models_scanned"],
        "markers_added": markers_added,
        "jobs_attempted": len(selected),
        "resolved": resolved,
        "unresolved": unresolved,
        "deferred": deferred,
        "remaining_findings": final_audit["findings"],
    }


def _write_json(path: str, payload: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> None:
    qmg.harden_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    audit_parser = subparsers.add_parser("audit", help="deterministically list graph gaps")
    audit_parser.add_argument("query", nargs="?", help="optional exact model name")
    audit_parser.add_argument("--scope", choices=("all", "drafts", "approved"), default="all")
    audit_parser.add_argument("--output", help="optional JSON report path")

    refine_parser = subparsers.add_parser("refine", help="research and repair draft gaps")
    refine_parser.add_argument("query", nargs="?", help="optional exact model name")
    refine_parser.add_argument("--field", default=None,
                               choices=sorted(rp.CANONICAL_FIELDS),
                               help="target one field instead of the highest-priority gap")
    refine_parser.add_argument("--max-fields", type=int, default=None,
                               help="0 means all; default comes from QM_REFINER_MAX_FIELDS")
    refine_parser.add_argument("--dry-run", action="store_true")
    refine_parser.add_argument("--output", help="optional JSON report path")

    args = parser.parse_args()
    if args.command == "audit":
        result = audit_graph(scope=args.scope, query=args.query)
    else:
        result = asyncio.run(refine_drafts(
            args.query, field=args.field,
            max_fields=args.max_fields, dry_run=args.dry_run,
            progress=lambda message: print(f"[refiner] {message}", file=sys.stderr, flush=True),
        ))
    if args.output:
        _write_json(args.output, result)
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
