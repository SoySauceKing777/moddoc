"""Research: an unknown model name in, a reviewable node out.

THE SHAPE OF A RUN
------------------
    research_model("Derman-Kani implied binomial tree")
      |
      +-- 1. GRAPH CHECK ......... deterministic, no LLM, no network
      |        A resolved, complete node returns here. Zero web calls. This is
      |        the guarantee: you pay for a model once.
      |
      +-- 2. COORDINATOR AGENT ... one session, WebSearch
      |        Establishes identity ONLY - label, definition, and a one-line
      |        sketch that anchors every field agent below it.
      |
      +-- 3. FIELD AGENTS ........ eight sessions, bounded parallel
      |        instruments - equations - inputs - outputs
      |        calibration_parameters - assumptions - limitations - sources
      |        Each owns one field and runs the consensus loop for it:
      |        three independently phrased questions -> quorum -> cross-examine.
      |        None of them writes RDF.
      |
      +-- 4. ASSEMBLY ............ deterministic Python, no LLM
               admit_packet -> record -> model_graph.write_record -> Turtle

WHY THE COORDINATOR MAY NOT WRITE A FIELD VALUE
------------------------------------------------
It anchors identity and stops.  Its ``field_hints`` are advisory: they may
reorder work, and they may never produce a value or a ``not_applicable``
marker.  This is the direct guard against a failure that already happened once
- a specialist died, the coordinator filled the field from its own priors, and
the record passed validation looking fully researched.  A field is marked
not-applicable only when a FIELD AGENT returns that verdict with a citation
behind it.

WHY AGREEMENT IS THE ADMISSION GATE
------------------------------------
An AI Overview is not scholarship.  One overview is a guess; three
independently phrased overviews that agree, each grounded in a live web search
and each citing pages, plus a contrary question that fails to overturn the
answer, is real evidence - weaker than a cited paper, far stronger than an
unsourced assertion.  Disagreement returns no value at all, because breaking a
tie by taking the first answer throws away the only check this path has.

An overview that cites no page is refused, and an agent turn that never called
WebSearch is refused: both are indistinguishable from the model answering out
of memory, which is the one failure mode worse than an unresolved field.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urlparse

import model_graph as mg
import model_retrieval as mr
import model_schema as ms
from model_schema import FieldStatus

try:
    from windows_popen_transport import WindowsPopenTransport
except ImportError:  # pragma: no cover - the transport is a Windows-only shim
    WindowsPopenTransport = None  # type: ignore

CACHE_VERSION = "model-research-v2-high-confidence"
CACHE_DIR = mg.ROOT / "quant_model_sources" / ".research_cache"
CACHE_TTL_SECONDS = int(os.environ.get("QM_RESEARCH_CACHE_TTL", "604800"))

AIO_MODEL = os.environ.get("QM_AIO_MODEL", "claude-sonnet-5")
ROUNDS = max(1, int(os.environ.get("QM_AIO_ROUNDS", "10")))
QUORUM = max(1, int(os.environ.get("QM_AIO_QUORUM", "6")))
FIELD_BUDGET_USD = float(os.environ.get("QM_FIELD_BUDGET_USD", "2.00"))
MODEL_BUDGET_USD = float(os.environ.get("QM_MODEL_BUDGET_USD", "250.00"))
XEXAM_ROUNDS = max(1, int(os.environ.get("QM_AIO_XEXAM_ROUNDS", "2")))
MAX_TURNS = int(os.environ.get("QM_AIO_MAX_TURNS", "6"))
TIMEOUT_SECONDS = int(os.environ.get("QM_AIO_TIMEOUT", "300"))

# Bounded twice. Each field agent fans out to `ROUNDS` question agents, so
# in-flight sessions are FIELD_CONCURRENCY * ROUND_CONCURRENCY.
#
# Measured, not guessed: one overview call takes ~100s on its own. At 3x3 the
# nine sessions contended badly enough that a whole field timed out with every
# round unanswered - the Black-Scholes `assumptions` gap in the first live run,
# on a question the model answers perfectly when asked alone. Six in flight
# leaves headroom, and the timeout allows for the queueing that remains.
FIELD_CONCURRENCY = max(1, int(os.environ.get("QM_FIELD_CONCURRENCY", "2")))
ROUND_CONCURRENCY = max(1, int(os.environ.get("QM_ROUND_CONCURRENCY", "3")))

# The engine whose synthesis this is. Recorded as the source's creator because
# the honest answer to "who wrote this text" is neither a person nor a journal.
AIO_CREATOR = "Search AI Overview (web-grounded synthesis)"

# Optional, and a bonus rather than a requirement. The scholarly connector is
# not authenticated in every environment, so this path must degrade silently
# and must never fail a field.
SCHOLAR_BONUS = os.environ.get("QM_SCHOLAR_BONUS", "0") == "1"
SCHOLAR_TOOL = "mcp__scholar_gateway__semanticSearch"
SCHOLAR_MCP_URL = "https://connector.scholargateway.ai/mcp"


# ---------------------------------------------------------------------------
# Cache. Only successful findings are stored, and only for the exact question
# that was asked.
# ---------------------------------------------------------------------------

def _cache_path(kind: str, key: dict) -> Path:
    digest = hashlib.sha256(json.dumps(
        {"version": CACHE_VERSION, "kind": kind, "key": key},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str,
    ).encode("utf-8")).hexdigest()
    return CACHE_DIR / kind / f"{digest}.json"


def read_cache(kind: str, key: dict) -> Optional[dict]:
    try:
        envelope = json.loads(_cache_path(kind, key).read_text(encoding="utf-8"))
        if envelope.get("version") != CACHE_VERSION:
            return None
        if time.time() - float(envelope["cached_at"]) >= CACHE_TTL_SECONDS:
            return None
        payload = envelope["payload"]
        return payload if isinstance(payload, dict) else None
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def write_cache(kind: str, key: dict, payload: dict) -> None:
    """Persist a finding. Never persists a failure.

    "We found nothing" is not a finding, and caching it for the full TTL is
    what froze the backlog once before: a field that failed came back not_found
    in 1.6s for a week, so no gate fix, prompt change or retry could reach it.
    An empty result is also the cheapest kind to recompute.
    """
    if not isinstance(payload, dict) or payload.get("error") or payload.get("value") is None:
        return
    path = _cache_path(kind, key)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(
            {"version": CACHE_VERSION, "cached_at": time.time(), "payload": payload},
            ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def json_from_text(text: str) -> Optional[dict]:
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def dedupe_sentences(text: Any) -> str:
    """Drop sentences an already-kept sentence subsumes, keeping the longer.

    An overview asked the same thing three ways answers with the protocol's
    opening token and then restates it, so claim text arrives full of
    near-duplicates.
    """
    body = " ".join(str(text or "").split())
    kept: list[str] = []
    for sentence in (part.strip() for part in _SENTENCE_SPLIT.split(body)):
        if not sentence:
            continue
        current = ms.tokens(sentence)
        match = next(
            (index for index, existing in enumerate(kept)
             if current and ms.jaccard(current, ms.tokens(existing)) >= 0.8),
            None,
        )
        if match is None:
            kept.append(sentence)
        elif len(sentence) > len(kept[match]):
            kept[match] = sentence
    return " ".join(kept)


# ---------------------------------------------------------------------------
# What to ask. Three genuinely different phrasings per field, not one string
# repeated: agreement between paraphrases is the only thing separating a stable
# fact from a sampling artefact.
# ---------------------------------------------------------------------------

FIELD_QUESTIONS: dict[str, tuple[str, ...]] = {
    "instruments": (
        "Which instruments is the {model} used to price?",
        "What products and contracts does the {model} apply to?",
        "In which markets and on which contracts is the {model} used in practice?",
        "Which traded payoffs are explicitly priced with the {model}?",
        "What contract types appear in the literature on the {model}?",
        "For which underlyings and derivative products is the {model} used?",
        "What are the canonical applications of the {model}?",
        "Which instruments should a practitioner associate with the {model}?",
        "What securities can be valued using the {model}, according to cited sources?",
        "What is the narrowest defensible list of instruments for the {model}?",
    ),
    "equations": (
        "What is the governing equation of the {model}?",
        "Which dynamics or formula define the {model}?",
        "Write the main equation of the {model}.",
        "What stochastic dynamics does the {model} assume?",
        "Which mathematical relations must be implemented for the {model}?",
        "What formula is the {model} built around?",
        "What equations do primary or technical references give for the {model}?",
        "What is the model-defining system of equations for the {model}?",
        "Which equations distinguish the {model} from related models?",
        "What mathematical expressions should be recorded for the {model}?",
    ),
    "inputs": (
        "What inputs does the {model} need?",
        "Which market data, curves and contract terms go into the {model}?",
        "To run the {model}, what do you have to supply?",
        "Which quantities must a practitioner provide before evaluating the {model}?",
        "What observed data and contractual terms enter the {model}?",
        "Which inputs are required by the pricing implementation of the {model}?",
        "What market observables are consumed by the {model}?",
        "Which variables are supplied rather than estimated when running the {model}?",
        "What data does the {model} take at a valuation date?",
        "What is the smallest defensible input list for the {model}?",
    ),
    "outputs": (
        "What does the {model} produce?",
        "Which quantities does the {model} compute or price?",
        "What is the output of the {model}?",
        "Which prices, probabilities, or state variables does the {model} return?",
        "What can be calculated from the {model}?",
        "What are the direct numerical outputs of the {model}?",
        "Which risk or pricing quantities does the {model} generate?",
        "What does a production implementation of the {model} deliver?",
        "Which intermediate and final quantities are produced by the {model}?",
        "What outputs are explicitly documented for the {model}?",
    ),
    "calibration_parameters": (
        "Which parameters of the {model} are calibrated to market data?",
        "What are the free parameters of the {model}, and what does each control?",
        "To fit the {model} to observed prices, which quantities must be estimated?",
        "Which constants are fitted when calibrating the {model} to a market surface?",
        "What parameter vector is optimized for the {model}?",
        "Which {model} parameters are inferred rather than directly observed?",
        "What quantities are adjusted to make {model} prices match quoted prices?",
        "Which parameters control the {model}'s smile, skew, and term structure?",
        "What must be estimated jointly to calibrate the {model}?",
        "Which parameters are conventionally calibrated in implementations of the {model}?",
    ),
    "assumptions": (
        "What assumptions does the {model} make?",
        "Which mathematical and market assumptions underpin the {model}?",
        "What must be true for the {model} to be valid?",
        "Which idealisations are required by the derivation of the {model}?",
        "What market conditions does the {model} assume?",
        "Which process assumptions define the {model}?",
        "What restrictions does the {model} impose on rates, volatility, or trading?",
        "Which assumptions should be documented before using the {model}?",
        "What does the {model} assume that real markets may violate?",
        "Which conditions are necessary for the {model}'s pricing argument?",
    ),
    "limitations": (
        "What are the known limitations of the {model}?",
        "Where does the {model} break down or perform badly?",
        "What are the main criticisms of the {model}?",
        "Which empirical behaviours does the {model} fail to reproduce?",
        "What weaknesses are reported for the {model} in the literature?",
        "Where is the {model} known to be numerically unstable?",
        "Which products or market regimes expose weaknesses in the {model}?",
        "What documented caveats should accompany the {model}?",
        "What does the {model} systematically misprice or underfit?",
        "Which limitations are specific to the {model}, rather than generic model risk?",
    ),
    "sources": (
        "Which paper originally introduced the {model}, and who wrote it?",
        "What is the canonical reference for the {model}?",
        "Which publications established the {model}?",
        "Which primary source should a reviewer cite for the {model}?",
        "What original article contains the definition of the {model}?",
        "Which academic publication is foundational for the {model}?",
        "What are the earliest authoritative sources for the {model}?",
        "Which journal or publisher page documents the {model}?",
        "What literature should be attached to the {model}'s graph node?",
        "Which sources establish the {model}'s equations and applications?",
    ),
}

# How to answer. The question is open, so the REPLY has to be constrained.
# Each protocol pins the shape and names the exact machine value expected
# alongside the human answer.
ANSWER_PROTOCOL: dict[str, str] = {
    "instruments": (
        'Start "answer" with the instruments as a comma-separated list, most '
        'specific first, worded as the cited pages word them. Do not generalise '
        'to a broader product class the pages do not name: if the pages say '
        '"caplets and caps", do not write "interest rate derivatives".'
    ),
    "equations": (
        'Start "answer" with the equation in words, then give it. Never invent '
        'notation: if the search results do not show the formula, describe it '
        'qualitatively and omit "latex" rather than reconstructing it.'
    ),
    "inputs": (
        'Start "answer" with the inputs as a comma-separated list. These are '
        'quantities SUPPLIED to the model, not parameters fitted to market data.'
    ),
    "outputs": (
        'Start "answer" with the outputs as a comma-separated list.'
    ),
    "calibration_parameters": (
        'Start "answer" with the parameter names as a comma-separated list, then '
        'one sentence each on what they control. Only parameters FITTED to '
        'market data belong here - not directly observed inputs (spot, strike, '
        'maturity) and not outputs. If the model calibrates nothing, say so '
        'plainly and set "value" to null.'
    ),
    "assumptions": (
        'Start "answer" with the assumptions as a short list. Each must be a '
        'precondition the derivation relies on.'
    ),
    "limitations": (
        'Start "answer" with the limitations as a short list. Each must be a '
        'documented weakness of the {model} specifically, not a generic caveat '
        'that would apply to any model.'
    ),
    "sources": (
        'Start "answer" with the canonical reference in one line: authors, year, '
        'title, venue. Only works you can cite a live page for - a DOI or '
        'publisher page is better than a preprint mirror. Never invent a DOI.'
    ),
}

for _field in ("instruments", "equations", "inputs", "outputs",
               "calibration_parameters", "assumptions", "limitations"):
    ANSWER_PROTOCOL[_field] += ms.LOCAL_NAME_RULE
del _field

# Fields whose consensus is taken item by item rather than whole-value: three
# overviews rarely return the identical list, but the items that matter appear
# in all three. Intersecting at quorum is what makes repetition useful rather
# than merely expensive.
ITEM_QUORUM_FIELDS = (frozenset(ms.LIST_FIELDS) | {"sources"}) - {"equations"}
FUZZY_FIELDS = frozenset({"label", "definition"})

# Equations are the exception, and the reason is evidential rather than
# convenient. For inputs or calibration parameters the LIST is the claim -
# "these are the inputs" - so two overviews naming the same item is what makes
# the item credible. For equations each item is its own claim and the list is a
# SELECTION: asked three ways, Black-Scholes came back as the GBM SDE, then the
# pricing PDE, then the closed-form call formula. All three are right, none
# reached a 2-of-3 quorum, and the field a user asked for first came back empty.
#
# So an equation is admitted on the strength of a cited page that shows the
# formula, not on three paraphrases happening to pick the same one. The gate
# does not disappear: the item must carry LaTeX (a formula an overview actually
# saw), the round must cite pages like any other, and the assembled set still
# goes through cross-examination.
EVIDENCE_ITEM_FIELDS = frozenset({"equations"})


# ---------------------------------------------------------------------------
# Consensus.
# ---------------------------------------------------------------------------

def _item_key(item: Any, field: str) -> str:
    if isinstance(item, dict):
        raw = (item.get("url") if field == "sources" else None) or \
              item.get("local_name") or item.get("title") or item.get("label") or ""
    else:
        raw = item
    if field == "sources" and isinstance(raw, str) and raw.startswith("http"):
        return raw.casefold().rstrip("/")
    return ms.pascal(str(raw)).casefold()


def round_keys(field: str, value: Any) -> dict[str, Any]:
    """Map one round's answer onto countable canonical keys.

    List fields produce one key per item so the quorum can be taken item by
    item. An empty result means the round contributed nothing countable, which
    is different from disagreeing.
    """
    if value is None:
        return {}
    if field in ITEM_QUORUM_FIELDS or field in EVIDENCE_ITEM_FIELDS:
        items = value if isinstance(value, list) else [value]
        keyed: dict[str, Any] = {}
        for item in items:
            key = _item_key(item, field)
            if key and key not in keyed:
                keyed[key] = item
        return keyed
    text = str(value).strip()
    return {text.casefold(): text} if text else {}


def alias_of(key: str, existing: Iterable[str]) -> Optional[str]:
    """Use the graph's evidence-led alias rule during consensus too."""
    return mg.alias_of(key, existing)


def merge_item_aliases(rounds: list[dict]) -> list[dict]:
    """Fold qualifier-prefixed item names onto the name seen first."""
    canonical: list[str] = []
    merged: list[dict] = []
    for keyed in rounds:
        remapped: dict[str, Any] = {}
        for key, value in keyed.items():
            match = key if key in canonical else alias_of(key, canonical)
            if match is None:
                canonical.append(key)
                match = key
            remapped.setdefault(match, value)
        merged.append(remapped)
    return merged


def fuzzy_collapse(rounds: list[dict]) -> list[dict]:
    """Merge near-identical free text onto one key before counting.

    Two overviews will never define a model in the same words, so exact-key
    counting would report unanimous disagreement on every definition.
    """
    canonical: list[tuple[frozenset, str]] = []
    collapsed: list[dict] = []
    for keyed in rounds:
        remapped: dict[str, Any] = {}
        for key, value in keyed.items():
            current = ms.tokens(str(value))
            match = next((name for seen, name in canonical
                          if ms.jaccard(seen, current) >= 0.5), None)
            if match is None:
                canonical.append((current, key))
                match = key
            # Keep the fullest phrasing of an agreed answer, not the first.
            if match not in remapped or len(str(value)) > len(str(remapped[match])):
                remapped[match] = value
        collapsed.append(remapped)
    return collapsed


def build_consensus(field: str, round_values: list[Any], *,
                    quorum: int = QUORUM) -> dict:
    """Reduce repeated answers to one admissible value, or to no value.

    ``value`` is None whenever the rounds failed to agree. Disagreement is a
    real finding and must leave the field a declared gap.
    """
    keyed_rounds = [round_keys(field, value) for value in round_values]
    if field in FUZZY_FIELDS:
        keyed_rounds = fuzzy_collapse(keyed_rounds)
    elif field in ITEM_QUORUM_FIELDS or field in EVIDENCE_ITEM_FIELDS:
        keyed_rounds = merge_item_aliases(keyed_rounds)
    answered = [keyed for keyed in keyed_rounds if keyed]
    counts = Counter(key for keyed in answered for key in keyed)
    representative: dict[str, Any] = {}
    for keyed in answered:
        for key, value in keyed.items():
            representative.setdefault(key, value)

    result = {"field": field, "rounds_run": len(round_values),
              "rounds_answered": len(answered), "quorum": quorum,
              "tally": dict(counts)}
    if not answered:
        return {**result, "value": None, "agreement": 0, "reason": "no_round_answered"}

    if field in EVIDENCE_ITEM_FIELDS:
        # Admitted on the cited formula, not on three paraphrases picking the
        # same equation. See EVIDENCE_ITEM_FIELDS for why this one differs.
        shown = [key for key in counts
                 if str((representative[key] or {}).get("latex") or "").strip()]
        if not shown:
            return {**result, "value": None, "agreement": max(counts.values()),
                    "reason": "no_item_showed_a_formula"}
        order = {key: index for index, key in enumerate(answered[0])}
        shown.sort(key=lambda key: (order.get(key, len(order)), key))
        return {**result, "value": [representative[key] for key in shown],
                "agreement": max(counts[key] for key in shown),
                "reason": "cited_formula"}

    if field in ITEM_QUORUM_FIELDS:
        agreed = [key for key, count in counts.items() if count >= quorum]
        if not agreed:
            return {**result, "value": None, "agreement": max(counts.values()),
                    "reason": "no_item_reached_quorum"}
        # Preserve the first answering round's order: a parameter list whose
        # order is scrambled every run reads as a different answer.
        order = {key: index for index, key in enumerate(answered[0])}
        agreed.sort(key=lambda key: (order.get(key, len(order)), key))
        return {**result, "value": [representative[key] for key in agreed],
                "agreement": min(counts[key] for key in agreed),
                "reason": "item_quorum"}

    key, count = counts.most_common(1)[0]
    tied = [name for name, other in counts.items() if other == count and name != key]
    if count < quorum:
        return {**result, "value": None, "agreement": count, "reason": "below_quorum"}
    if tied:
        return {**result, "value": None, "agreement": count, "reason": "tied_answers"}
    return {**result, "value": representative[key], "agreement": count,
            "reason": "majority"}


# ---------------------------------------------------------------------------
# One agent call.
# ---------------------------------------------------------------------------

OVERVIEW_SYSTEM_PROMPT = (
    "You write the AI Overview panel that sits above web search results. You answer the "
    "question that was asked, directly, in the first sentence - no preamble, no 'it "
    "depends', no restating the question. "
    "You MUST call WebSearch at least once, and every statement you make must be supported "
    "by a page those results returned; you are summarising the live web, not recalling what "
    "you already know. "
    "List the pages you actually used in \"citations\" as absolute http(s) URLs. "
    "Prefer university pages, journal and publisher pages, textbook excerpts, standards "
    "bodies and established practitioner references over blogs and vendor marketing. "
    "If the results do not settle the question, say so and return a null value - an honest "
    "'not established' is a useful answer here and a confident guess is not. "
    "Never write RDF or Turtle. Return only one JSON object and nothing else."
)


async def _call_agent(prompt: str, *, system_prompt: str, budget: float,
                      tools: Optional[list[str]] = None) -> dict:
    """Run one agent turn and report what it did, never raising.

    Returns {"text", "tools", "cost_usd", "turns", "error"}. A failure here
    must cost one round, never the run.
    """
    from claude_agent_sdk import (
        AssistantMessage, ClaudeAgentOptions, ResultMessage, ServerToolUseBlock,
        TextBlock, ToolUseBlock, query,
    )

    tool_list = tools or ["WebSearch"]
    options = ClaudeAgentOptions(
        model=AIO_MODEL,
        tools=tool_list,
        allowed_tools=tool_list,
        mcp_servers={},
        strict_mcp_config=True,
        system_prompt=system_prompt,
        max_turns=MAX_TURNS,
        max_budget_usd=budget,
    )
    transport = None
    if (WindowsPopenTransport is not None and os.name == "nt"
            and os.environ.get("QM_WINDOWS_POPEN_TRANSPORT", "1") != "0"):
        transport = WindowsPopenTransport(prompt, options)

    text_out = ""
    tool_names: list[str] = []
    metrics: dict[str, Any] = {}
    started = time.perf_counter()

    async def collect() -> None:
        nonlocal text_out
        async for message in query(prompt=prompt, options=options, transport=transport):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        text_out += block.text
                    elif isinstance(block, (ToolUseBlock, ServerToolUseBlock)):
                        tool_names.append(block.name)
            elif isinstance(message, ResultMessage):
                metrics["cost_usd"] = getattr(message, "total_cost_usd", None)
                metrics["turns"] = getattr(message, "num_turns", None)

    try:
        await asyncio.wait_for(collect(), timeout=TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return {"text": "", "tools": tool_names, "error": "agent_timeout", **metrics}
    except Exception as exc:  # noqa: BLE001 - one agent must not kill the run
        return {"text": "", "tools": tool_names,
                "error": f"agent_failed:{type(exc).__name__}",
                "detail": str(exc)[:300], **metrics}
    return {"text": text_out, "tools": tool_names,
            "elapsed_s": round(time.perf_counter() - started, 1), **metrics}


def _overview_prompt(model_name: str, field: str, question: str,
                     anchor: Optional[dict]) -> str:
    protocol = ANSWER_PROTOCOL.get(
        field, 'Set "value" to the answer in the simplest JSON form that carries it.'
    ).replace("{model}", model_name)
    anchor_text = ""
    if anchor and anchor.get("sketch"):
        # The anchor is the guard against drifting onto a neighbouring model
        # halfway through three questions. "Merton" alone names two unrelated
        # models; the sketch says which one is being asked about.
        anchor_text = (
            f"The subject is specifically: {anchor['sketch']}\n"
            "If the pages you find are about a DIFFERENT model that shares a name "
            "or an author with this one, say so and return a null value.\n"
        )
    return (
        f"Question: {question}\n"
        f"Subject: the {model_name}, as used in quantitative finance.\n"
        f"{anchor_text}"
        f"What the answer must be about: {ms.FIELD_GLOSS.get(field, '')}\n"
        f"Answer protocol: {protocol}\n"
        f"Machine value contract: {ms.FIELD_VALUE_SHAPES.get(field, '')}\n"
        'Return {"answer":"<the overview text, protocol-compliant>",'
        '"value":<the machine value, or null if not established>,'
        '"confidence":"high|medium|low",'
        '"citations":["https://...","https://..."]}'
    )


async def run_overview(model_name: str, field: str, question: str,
                       anchor: Optional[dict] = None) -> dict:
    """Ask one question once. WebSearch only."""
    cache_key = {
        "model": " ".join(model_name.split()).casefold(),
        "field": field,
        "question": question,
        "protocol": hashlib.sha256(
            ANSWER_PROTOCOL.get(field, "").encode("utf-8")).hexdigest()[:16],
        "gloss": hashlib.sha256(
            ms.FIELD_GLOSS.get(field, "").encode("utf-8")).hexdigest()[:16],
        "anchor": (anchor or {}).get("sketch", ""),
    }
    cached = read_cache("overview", cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    outcome = await _call_agent(
        _overview_prompt(model_name, field, question, anchor),
        system_prompt=OVERVIEW_SYSTEM_PROMPT, budget=FIELD_BUDGET_USD,
    )
    base = {"question": question, "value": None,
            "cost_usd": outcome.get("cost_usd"), "turns": outcome.get("turns")}
    if outcome.get("error"):
        return {**base, "error": outcome["error"], "detail": outcome.get("detail")}

    parsed = json_from_text(outcome["text"])
    if parsed is None:
        return {**base, "error": "overview_returned_no_json"}
    # An answer produced without a single search is the model's memory wearing
    # an overview's clothes. Refusing it is why this path can be trusted.
    if not outcome["tools"]:
        return {**base, "error": "overview_did_not_search"}

    citations = list(dict.fromkeys(
        url for url in (str(one).strip() for one in (parsed.get("citations") or []))
        if re.match(r"^https?://", url, re.IGNORECASE)
    ))[:6]
    result = {
        **base,
        "answer": str(parsed.get("answer", "")).strip()[:2000],
        "value": parsed.get("value"),
        "confidence": str(parsed.get("confidence", "")).strip().lower(),
        "citations": citations,
        "searches": len(outcome["tools"]),
        "elapsed_s": outcome.get("elapsed_s"),
    }
    if not result["answer"]:
        return {**result, "value": None, "error": "overview_returned_no_answer"}
    if not citations:
        # No cited page means nothing a reviewer could ever check.
        return {**result, "value": None, "error": "overview_cited_nothing"}
    write_cache("overview", cache_key, result)
    return result


async def cross_examine_item(model_name: str, field: str, item: Any, *,
                             challenge: str,
                             anchor: Optional[dict] = None) -> dict:
    """Challenge one candidate item, keeping disputes local to that item."""
    rendered = json.dumps(item, ensure_ascii=False, default=str)[:1500]
    gloss = ms.FIELD_GLOSS.get(field, "")
    question = (
        f"{challenge} Is it accurate to say that, for the {model_name}, "
        f"this {field.replace('_', ' ')} claim is {rendered}? "
        f"Read the claim under this definition, the one the value was collected "
        f"under: {gloss} "
        "Answer AGREE, DISAGREE, or UNCLEAR as the very first word, then one "
        "sentence saying why. Disagree if the search results contradict the claim "
        "AS DEFINED above; evidence about a different proposition is not a "
        "contradiction."
    )
    cache_key = {
        "purpose": "cross_examine",
        "model": " ".join(model_name.split()).casefold(),
        "field": field,
        "item": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
        "challenge": challenge,
        "gloss": hashlib.sha256(gloss.encode("utf-8")).hexdigest()[:16],
    }
    cached = read_cache("crossexam", cache_key)
    if cached is not None:
        return cached

    result = await run_overview(model_name, f"{field}__crossexam", question, anchor)
    text = str(result.get("answer", ""))
    first = text.strip().split(" ", 1)[0].strip(".,:;!*").upper() if text.strip() else ""
    if result.get("error"):
        verdict = "uncertain"
    elif first.startswith("AGREE"):
        verdict = "supported"
    elif first.startswith("DISAGREE"):
        verdict = "unsupported"
    else:
        verdict = "uncertain"
    verified = {"verdict": verdict,
                "reason": text[:600] or str(result.get("error", "")),
                "verified_url": (result.get("citations") or [""])[0],
                "citations": result.get("citations") or [],
                "value": verdict}
    # Only a positive verdict is durable: the next run proposes a different
    # candidate, and a cached rejection would judge it on the old one.
    if verdict == "supported":
        write_cache("crossexam", cache_key, verified)
    return verified


async def cross_examine(model_name: str, field: str, value: Any,
                        anchor: Optional[dict] = None,
                        rounds: Optional[int] = None) -> dict:
    """Cross-examine every item with support and contradiction prompts."""
    items = value if isinstance(value, list) else [value]

    async def check(item: Any) -> dict:
        challenges = (
            "Search for evidence supporting this claim.",
            "Actively search for credible evidence that contradicts this claim.",
        )
        count = XEXAM_ROUNDS if rounds is None else max(1, rounds)
        verdicts = await asyncio.gather(*(
            cross_examine_item(model_name, field, item,
                               challenge=challenge, anchor=anchor)
            for challenge in (challenges * count)[:count]
        ))
        labels = [one["verdict"] for one in verdicts]
        status = ("disputed" if "unsupported" in labels else
                  "supported" if labels and all(label == "supported" for label in labels)
                  else "uncertain")
        return {"item": item, "status": status, "checks": verdicts}

    reviewed = await asyncio.gather(*(check(item) for item in items))
    return {"status": "complete", "items": list(reviewed)}


# ---------------------------------------------------------------------------
# Packet assembly.
# ---------------------------------------------------------------------------

# Ranked best-first. The overview's own ordering is arbitrary, and whichever
# page is listed first becomes the record's canonical URL - the one a reviewer
# opens. A DOI or publisher page is a better landing place than a preprint
# mirror of the same work, even though both were genuinely consulted.
_CITATION_PREFERENCE = (
    r"doi\.org/",
    r"(?:springer|wiley|onlinelibrary|sciencedirect|tandfonline|jstor|"
    r"cambridge|oup\.com|academic\.oup|informs|risk\.net|worldscientific)",
    r"\.edu/|\.ac\.[a-z]{2}/|\.edu$",
)


def preferred_citation(citations: list[str]) -> str:
    for pattern in _CITATION_PREFERENCE:
        match = next((url for url in citations
                      if re.search(pattern, url, re.IGNORECASE)), None)
        if match:
            return match
    return citations[0]


def build_packet(model_name: str, field: str, consensus: dict,
                 rounds: list[dict]) -> dict:
    """Assemble the evidence packet the assembler consumes.

    ONE source, not one per round: the rounds are re-askings of a single kind
    of source, and inflating them into three citations would overstate the
    evidence exactly where it is weakest.
    """
    agreeing = [entry for entry in rounds
                if not entry.get("error") and round_keys(field, entry.get("value"))
                and entry.get("answer")]
    if not agreeing:
        return {"requested_field": field, "claims": [], "sources": [],
                "field_status": FieldStatus.NOT_FOUND.value,
                "error": "no_admissible_overview_round"}
    citations = list(dict.fromkeys(
        url for entry in agreeing for url in entry.get("citations", [])))
    if not citations:
        return {"requested_field": field, "claims": [], "sources": [],
                "field_status": FieldStatus.NOT_FOUND.value, "error": "no_cited_page"}

    # The fullest agreeing answer carries the most checkable wording.
    best = max(agreeing, key=lambda entry: len(str(entry.get("answer", ""))))
    primary_url = preferred_citation(citations)
    # The QUESTIONS stay out of title and claim_text. They are recorded on the
    # source instead, where nothing can mistake a question for an answer - a
    # field must not pass its own check on the strength of having been asked.
    claim_text = (
        f"{dedupe_sentences(best['answer'])} "
        f"[AI Overview consensus: {consensus['agreement']} of "
        f"{consensus['rounds_run']} independently phrased questions agreed; "
        f"pages cited: {', '.join(citations[:4])}]"
    )[:4000]
    source_id = "aio-" + hashlib.sha256(json.dumps(
        [" ".join(model_name.split()).casefold(), field,
         consensus.get("value"), primary_url],
        sort_keys=True, ensure_ascii=False, default=str,
    ).encode("utf-8")).hexdigest()[:12]

    source = {
        "id": source_id,
        "title": f"AI Overview consensus: {field} of the {model_name}",
        "creators": AIO_CREATOR,
        "year": None,
        "url": primary_url,
        "source_type": "AIOverview",
        "source_role": "discovery",
        "claim_text": claim_text,
        "cited_urls": citations,
        "retrieval_date": date.today().isoformat(),
        "overview_questions": [str(one.get("question", "")) for one in agreeing],
        "citation_domains": sorted({
            parsed.netloc.casefold()
            for parsed in (urlparse(url) for url in citations)
            if parsed.netloc
        }),
    }
    return {
        "requested_field": field,
        "field_status": FieldStatus.COMPLETE.value,
        "claims": [{"field": field, "value": consensus["value"],
                    "evidence_ref": source_id}],
        "sources": [source],
        "consensus": consensus,
        "rounds": [{key: entry.get(key) for key in
                    ("question", "answer", "value", "confidence", "citations", "error")}
                   for entry in rounds],
    }


def _sources_packet_to_record(packet: dict) -> dict:
    """The `sources` field is special: its VALUE is itself a list of sources.

    Everything else produces a claim plus one AI-Overview source vouching for
    it. Here the agent's job was to find the literature, so the agreed items
    become real source records and the overview vouches for the list.
    """
    claim = (packet.get("claims") or [{}])[0]
    literature = ms.coerce_value("sources", claim.get("value")) or []
    overview = packet.get("sources") or []
    for index, source in enumerate(literature):
        if not source.get("id"):
            source["id"] = "lit-" + hashlib.sha256(
                source["url"].encode("utf-8")).hexdigest()[:12]
        source.setdefault("source_role", "original" if index == 0 else "foundational")
        source["source_type"] = "Literature"
        source.setdefault("retrieval_date", date.today().isoformat())
    return {**packet, "claims": [{"field": "sources", "value": literature + overview}],
            "sources": literature + overview}


# ---------------------------------------------------------------------------
# THE FIELD AGENT. One field, N rounds, consensus, cross-examination.
# ---------------------------------------------------------------------------

async def research_field(model_name: str, field: str, *,
                         rounds: Optional[int] = None,
                         quorum: Optional[int] = None,
                         cross_examine_rounds: Optional[int] = None,
                         cross_examine_value: bool = True,
                         anchor: Optional[dict] = None,
                         progress: Optional[Callable] = None) -> dict:
    """Resolve one field by repeated, independently-phrased questioning."""
    def emit(**event):
        if progress:
            progress({"field": field, **event})

    if field not in FIELD_QUESTIONS:
        return {"requested_field": field, "claims": [], "sources": [],
                "field_status": FieldStatus.NOT_APPLICABLE.value,
                "error": f"unsupported_research_field:{field}"}

    round_count = ROUNDS if rounds is None else max(1, rounds)
    needed = min(QUORUM if quorum is None else max(1, quorum), round_count)
    phrasings = FIELD_QUESTIONS[field]
    questions = [phrasings[index % len(phrasings)].format(model=model_name)
                 for index in range(round_count)]

    emit(kind="field", status="running", detail=f"0 of {round_count} answered")
    semaphore = asyncio.Semaphore(ROUND_CONCURRENCY)
    answered = 0

    async def ask(question: str) -> dict:
        nonlocal answered
        async with semaphore:
            result = await run_overview(model_name, field, question, anchor)
        answered += 1
        emit(kind="round", status="done",
             detail=f"{answered} of {round_count} answered",
             error=result.get("error"), cached=result.get("cached", False))
        return result

    results = list(await asyncio.gather(*(ask(question) for question in questions)))
    cost = sum(one.get("cost_usd") or 0.0 for one in results)
    consensus = build_consensus(field, [one.get("value") for one in results],
                                quorum=needed)
    emit(kind="consensus", status=consensus["reason"],
         detail=f"{consensus['agreement']} of {consensus['rounds_run']} agreed",
         cost=cost)

    if consensus.get("value") is None:
        errors = [
            {"error": one.get("error"), "detail": one.get("detail")}
            for one in results if one.get("error")
        ]
        failure_reason = ((errors[0].get("detail") or errors[0].get("error"))
                          if errors else consensus["reason"])
        emit(kind="field", status="gap", detail=failure_reason, cost=cost)
        return {
            "requested_field": field, "claims": [], "sources": [], "cost_usd": cost,
            # Every round failing is a transient problem worth retrying; rounds
            # that answered and disagreed is a finding, and retrying it just
            # spends money to reach the same honest gap.
            "field_status": (FieldStatus.TEMPORARY_FAILURE.value
                             if errors and len(errors) == len(results)
                             else FieldStatus.NOT_FOUND.value),
            "error": f"no_consensus:{consensus['reason']}",
            "failure_reason": failure_reason,
            "consensus": consensus, "round_errors": errors,
        }

    packet = build_packet(model_name, field, consensus, results)
    if packet.get("error"):
        emit(kind="field", status="gap", detail=packet["error"], cost=cost)
        return {**packet, "cost_usd": cost}

    if cross_examine_value:
        emit(kind="crossexam", status="running")
        if cross_examine_rounds is None:
            verdict = await cross_examine(model_name, field, consensus["value"], anchor)
        else:
            verdict = await cross_examine(model_name, field, consensus["value"], anchor,
                                          rounds=cross_examine_rounds)
        packet["cross_examination"] = verdict
        # Keep compatibility with test/integration callers that supplied the
        # old whole-field verifier while production uses item-level results.
        if "verdict" in verdict:
            emit(kind="crossexam", status=verdict["verdict"])
            if verdict["verdict"] == "unsupported":
                emit(kind="field", status="gap",
                     detail="cross_examination_disagreed", cost=cost)
                return {**packet, "claims": [], "sources": [], "cost_usd": cost,
                        "field_status": FieldStatus.INVALID_EVIDENCE.value,
                        "error": "cross_examination_disagreed"}
        else:
            item_reviews = verdict.get("items") or []
            supported = [review["item"] for review in item_reviews
                         if review.get("status") == "supported"]
            packet["item_reviews"] = item_reviews
            packet["cross_examination_status"] = (
                "supported" if supported and len(supported) == len(item_reviews)
                else "partial" if supported else "rejected"
            )
            emit(kind="crossexam", status=packet["cross_examination_status"])
            if not supported:
                emit(kind="field", status="gap",
                     detail="cross_examination_no_supported_items", cost=cost)
                return {**packet, "claims": [], "sources": [], "cost_usd": cost,
                        "field_status": FieldStatus.INVALID_EVIDENCE.value,
                        "error": "cross_examination_no_supported_items"}
            packet["claims"][0]["value"] = supported

    if field == "sources":
        packet = _sources_packet_to_record(packet)

    admitted = ms.admit_packet(packet, field)
    if not admitted["ok"]:
        emit(kind="field", status="gap",
             detail=",".join(admitted["issues"]), cost=cost)
        return {**packet, "claims": [], "sources": [], "cost_usd": cost,
                "field_status": FieldStatus.INVALID_EVIDENCE.value,
                "error": ";".join(admitted["issues"])}

    emit(kind="field", status="complete",
         detail=f"{consensus['agreement']} of {consensus['rounds_run']}", cost=cost)
    return {**packet, "cost_usd": cost,
            "claims": [{"field": field, "value": admitted["value"],
                        "evidence_ref": (packet.get("sources") or [{}])[0].get("id")}],
            "sources": admitted["sources"]}


# ---------------------------------------------------------------------------
# THE COORDINATOR. Identity only.
# ---------------------------------------------------------------------------

COORDINATOR_SYSTEM_PROMPT = (
    "You identify quantitative finance models. Given a name, you establish WHICH model is "
    "meant and nothing else. "
    "You MUST call WebSearch at least once; you are identifying a model from the live web, "
    "not from memory. "
    "Many models share a surname - Merton published both the Black-Scholes-Merton option "
    "model and a 1974 structural credit model, and they are unrelated. Your sketch must make "
    "clear which one this is, so that later questions cannot drift onto the other. "
    "You do NOT research the model's inputs, outputs, equations, parameters, assumptions or "
    "limitations. Other agents do that. Never write RDF or Turtle. "
    "Return only one JSON object and nothing else."
)


async def run_coordinator(model_name: str, *,
                          progress: Optional[Callable] = None) -> dict:
    """Establish identity, and only identity.

    Returns {label, definition, sketch, field_hints, citations, cost_usd}.
    ``field_hints`` are ADVISORY. Nothing here may become a field value or a
    gap marker - see the module docstring for the failure that rule prevents.
    """
    def emit(**event):
        if progress:
            progress({"field": "identity", **event})

    cache_key = {"purpose": "coordinator",
                 "model": " ".join(model_name.split()).casefold()}
    cached = read_cache("coordinator", cache_key)
    if cached is not None:
        emit(kind="coordinator", status="cached", detail=cached.get("label"))
        return {**cached, "cached": True}

    emit(kind="coordinator", status="running")
    prompt = (
        f"Identify the quantitative finance model known as: {model_name}\n\n"
        'Return {"label":"<canonical name>",'
        '"definition":"<one or two sentences saying what it is and what it does, '
        'distinguishing it from the wider family it belongs to>",'
        '"sketch":"<one line naming the model, its author(s) and year, and the one '
        'thing that distinguishes it from models with similar names>",'
        '"field_hints":{"<field>":"<a short note on where to look, or why this field '
        'may be hard for this model>"},'
        '"citations":["https://..."]}\n\n'
        f"Valid field names for field_hints: {', '.join(ms.RESEARCH_FIELDS)}. "
        "field_hints are notes for other researchers, NOT answers - never put a "
        "value in one, and never state that a field is not applicable. "
        "If you cannot identify the model at all, set label to null."
    )
    outcome = await _call_agent(prompt, system_prompt=COORDINATOR_SYSTEM_PROMPT,
                                budget=FIELD_BUDGET_USD)
    cost = outcome.get("cost_usd") or 0.0
    if outcome.get("error"):
        emit(kind="coordinator", status="failed", detail=outcome["error"], cost=cost)
        return {"label": None, "error": outcome["error"], "cost_usd": cost}

    parsed = json_from_text(outcome["text"])
    if not parsed:
        emit(kind="coordinator", status="failed", detail="no_json", cost=cost)
        return {"label": None, "error": "coordinator_returned_no_json", "cost_usd": cost}
    if not outcome["tools"]:
        emit(kind="coordinator", status="failed", detail="did_not_search", cost=cost)
        return {"label": None, "error": "coordinator_did_not_search", "cost_usd": cost}

    label = ms.coerce_value("label", parsed.get("label"))
    definition = ms.coerce_value("definition", parsed.get("definition"))
    if not label:
        emit(kind="coordinator", status="failed", detail="unidentified", cost=cost)
        return {"label": None, "error": "model_not_identified", "cost_usd": cost}

    # Hints are notes. Anything that looks like an answer is dropped here rather
    # than trusted downstream: a coordinator that can assert a value is a
    # coordinator that can fabricate one.
    hints = {
        field: " ".join(str(note).split())[:300]
        for field, note in (parsed.get("field_hints") or {}).items()
        if field in ms.RESEARCH_FIELDS and isinstance(note, str)
    }
    result = {
        "label": label,
        "definition": definition,
        "sketch": " ".join(str(parsed.get("sketch") or label).split())[:400],
        "field_hints": hints,
        "citations": [url for url in (str(one).strip()
                                      for one in (parsed.get("citations") or []))
                      if re.match(r"^https?://", url, re.IGNORECASE)][:6],
        "cost_usd": cost,
        "value": label,  # so write_cache accepts it as a finding
    }
    write_cache("coordinator", cache_key, result)
    emit(kind="coordinator", status="done", detail=label, cost=cost)
    return result


# ---------------------------------------------------------------------------
# THE RUN. Graph check -> coordinator -> field agents -> assembly.
# ---------------------------------------------------------------------------

async def research_model(
    model_name: str, *,
    fields: Optional[Iterable[str]] = None,
    rounds: Optional[int] = None,
    quorum: Optional[int] = None,
    cross_examine_rounds: Optional[int] = None,
    budget: Optional[float] = None,
    force: bool = False,
    cross_examine_value: bool = True,
    coordinator_runner: Optional[Callable] = None,
    field_runner: Optional[Callable] = None,
    progress: Optional[Callable] = None,
) -> dict:
    """Build or complete one model's node.

    `fields` restricts the worklist - which is all `refine` is: the same
    coordinator, the same field agents, over the gaps instead of everything.

    `coordinator_runner` / `field_runner` let tests drive the whole topology
    offline without a network call.
    """
    def emit(**event):
        if progress:
            progress(event)

    started = time.perf_counter()
    ceiling = MODEL_BUDGET_USD if budget is None else budget
    coordinate = coordinator_runner or run_coordinator
    research_one = field_runner or research_field

    # 1. GRAPH CHECK. The whole point of the graph: you pay for a model once.
    mr.reset_cache()
    # require_identity: a fuzzy card match must never suppress research. The
    # graph check asks "is this exact model already here?", not "is anything in
    # here vaguely like it?".
    existing = mr.get_model(model_name, visibility="any", require_identity=True)
    if existing and not force:
        open_gaps = [f for f in (existing.get("not_determined") or [])
                     if f in ms.RESEARCH_FIELDS]
        worklist = sorted(set(fields) & set(ms.RESEARCH_FIELDS)) if fields else open_gaps
        if not worklist:
            emit(kind="run", status="from_graph", detail=existing["label"])
            # The guarantee, made checkable: a complete node costs nothing
            # and spawns nothing on every subsequent query.
            return {"status": "from_graph", "model": existing["label"],
                    "model_uri": existing["uri"], "fields_researched": [],
                    "cost_usd": 0.0, "agents_spawned": 0, "record": existing}
        anchor = {"sketch": f"{existing['label']} - {existing.get('definition') or ''}"}
        label, definition = existing["label"], existing.get("definition")
        coordinator: dict = {"label": label, "definition": definition,
                             "cost_usd": 0.0, "reused": True}
    else:
        # 2. COORDINATOR. Identity only.
        coordinator = await coordinate(model_name, progress=progress)
        if not coordinator.get("label"):
            emit(kind="run", status="unidentified",
                 detail=coordinator.get("error") or "model_not_identified")
            return {"status": "unidentified", "model": model_name,
                    "error": coordinator.get("error") or "model_not_identified",
                    "cost_usd": coordinator.get("cost_usd") or 0.0}
        label = coordinator["label"]
        definition = coordinator.get("definition")
        anchor = {"sketch": coordinator.get("sketch") or label,
                  "hints": coordinator.get("field_hints") or {}}
        worklist = (sorted(set(fields) & set(ms.RESEARCH_FIELDS)) if fields
                    else list(ms.RESEARCH_FIELDS))

    spent = coordinator.get("cost_usd") or 0.0

    # 3. FIELD AGENTS. One per field, isolated, bounded.
    emit(kind="run", status="fan_out", detail=f"{len(worklist)} field agents",
         fields=list(worklist))
    semaphore = asyncio.Semaphore(FIELD_CONCURRENCY)
    budget_exhausted: list[str] = []

    async def one_field(field: str) -> tuple[str, dict]:
        nonlocal spent
        async with semaphore:
            if spent >= ceiling:
                # Stop spawning rather than overrunning, and say so: an
                # unreached field is a declared gap, never a silent omission.
                budget_exhausted.append(field)
                if progress:
                    progress({"field": field, "kind": "field", "status": "skipped",
                              "detail": "model budget exhausted"})
                return field, {"claims": [], "sources": [], "cost_usd": 0.0,
                               "field_status": FieldStatus.TEMPORARY_FAILURE.value,
                               "error": "model_budget_exhausted"}
            try:
                field_kwargs = {
                    "rounds": rounds, "quorum": quorum,
                    "cross_examine_value": cross_examine_value,
                    "anchor": anchor, "progress": progress,
                }
                if cross_examine_rounds is not None:
                    field_kwargs["cross_examine_rounds"] = cross_examine_rounds
                packet = await research_one(label, field, **field_kwargs)
            except Exception as exc:  # noqa: BLE001 - isolation is the point
                if progress:
                    progress({"field": field, "kind": "field", "status": "error",
                              "detail": type(exc).__name__})
                packet = {"claims": [], "sources": [], "cost_usd": 0.0,
                          "field_status": FieldStatus.TEMPORARY_FAILURE.value,
                          "error": f"field_agent_failed:{type(exc).__name__}",
                          "detail": str(exc)[:600]}
        spent += packet.get("cost_usd") or 0.0
        return field, packet

    packets = dict(await asyncio.gather(*(one_field(f) for f in worklist)))

    # 4. ASSEMBLY. Deterministic. No LLM past this line.
    record: dict[str, Any] = {"label": label, "definition": definition,
                              "drafted_by": f"model_research/{AIO_MODEL}"}
    if existing and not force:
        for field in ms.LIST_FIELDS:
            record[field] = existing.get(field) or []
        record["sources"] = [
            {k: v for k, v in source.items() if k != "uri"}
            for source in existing.get("sources") or []
        ]
        record["field_provenance"] = dict(existing.get("field_provenance") or {})
        keep = set(existing.get("not_applicable") or ())
        record["not_applicable"] = sorted(keep)
        record["not_determined"] = sorted(
            set(existing.get("not_determined") or ()) - set(worklist))
    else:
        for field in ms.LIST_FIELDS:
            record.setdefault(field, [])
        record.setdefault("sources", [])
        record["field_provenance"] = {}
        record["not_determined"] = []
        record["not_applicable"] = []

    resolved, gaps = [], []
    for field in worklist:
        packet = packets[field]
        admitted = ms.admit_packet(packet, field)
        if not admitted["ok"]:
            gaps.append(field)
            continue
        # Every field contributes sources, and `sources` is the field whose
        # VALUE is sources. Both merge into one list keyed by URL - assigning
        # instead of merging let whichever ran last erase the others, and
        # `sources` runs last.
        def _merge_sources(incoming):
            # Each overview packet is evidence for one field. Two fields can
            # cite the same paper while carrying different claims, so a URL-
            # only key erases valid audit records. Packet ids include the
            # field; bibliography entries without one still fall back to URL.
            def key(source):
                return source.get("id") or source.get("url")

            seen = {key(one) for one in record["sources"]}
            for source in incoming:
                source_key = key(source)
                if source_key and source_key not in seen:
                    record["sources"].append(source)
                    seen.add(source_key)

        if field == "sources":
            _merge_sources(admitted["value"])
            _merge_sources(admitted["sources"])
        else:
            record[field] = admitted["value"]
            # Attach this field's evidence so a reviewer can see which source
            # backs which fact, not just that the record cites things.
            _merge_sources(admitted["sources"])
            ref = (packet.get("sources") or [{}])[0].get("id")
            if ref:
                for item in record[field]:
                    item["evidence_ref"] = ref
        consensus = packet.get("consensus") or {}
        record["field_provenance"][field] = {
            "method": "agent",
            "agreement": consensus.get("agreement"),
            "rounds_run": consensus.get("rounds_run"),
            "verdict": (packet.get("cross_examination") or {}).get("verdict"),
            "cross_examination_status": packet.get("cross_examination_status"),
            # Field-level evidence is necessary even when the values are
            # shared nodes (instruments) or the field value is itself a source
            # list.  Those shapes have nowhere safe to put model-specific
            # evidence on the value node.
            "evidence_refs": [
                source.get("id") or source.get("url")
                for source in admitted["sources"]
                if source.get("id") or source.get("url")
            ],
            "diagnostics": {
                "rounds_requested": consensus.get("rounds_run"),
                "rounds_answered": consensus.get("rounds_answered"),
                "quorum": consensus.get("quorum"),
                "agreement": consensus.get("agreement"),
                "citation_domains": sorted({
                    domain
                    for source in admitted["sources"]
                    for domain in source.get("citation_domains") or ()
                }),
                "item_statuses": {
                    status: sum(1 for review in (packet.get("item_reviews") or ())
                                if review.get("status") == status)
                    for status in {review.get("status")
                                   for review in (packet.get("item_reviews") or ())}
                    if status
                },
                "cross_examination_status": packet.get(
                    "cross_examination_status"),
                "error": packet.get("error"),
            },
        }
        resolved.append(field)

    # A gap is a field that ended up EMPTY, not merely one whose agent failed.
    # The `sources` agent looks for the canonical literature; when it fails but
    # the other seven fields have each contributed their own cited evidence, the
    # record does cite sources. Declaring a gap anyway produced a record that
    # carried a value and a gap marker on the same field, which the validator
    # correctly refuses - so the run wrote a draft it had itself invalidated.
    record["not_determined"] = sorted(
        field for field in (set(record["not_determined"]) | set(gaps))
        if field not in resolved
        and field not in record["not_applicable"]
        and not record.get(field)
    )

    written = mg.write_record(record)
    mr.reset_cache()
    mg.append_research_log({
        "action": "research", "queried_model": model_name, "model": label,
        "model_uri": written["model_uri"], "review_status": written["review_status"],
        "fields_researched": resolved, "gaps": record["not_determined"],
        "budget_exhausted": budget_exhausted,
        "cost_usd": round(spent, 4), "elapsed_s": round(time.perf_counter() - started, 1),
        "diagnostics": {
            field: record["field_provenance"].get(field, {}).get("diagnostics", {})
            for field in resolved
        },
        "field_errors": {
            field: {key: packets[field].get(key) for key in ("error", "detail", "round_errors")
                    if packets[field].get(key)}
            for field in worklist if packets[field].get("error")
        },
        "provider": "ai-overview", "evidence_class": "discovery",
    })
    emit(kind="run", status="written", detail=written["review_status"],
         cost=spent, fields=resolved, gaps=record["not_determined"])
    return {
        "status": "researched", "model": label, "model_uri": written["model_uri"],
        "review_status": written["review_status"], "fields_researched": resolved,
        "gaps": record["not_determined"], "budget_exhausted": budget_exhausted,
        "diagnostics": {
            field: record["field_provenance"].get(field, {}).get("diagnostics", {})
            for field in resolved
        },
        "field_errors": {
            field: {key: packets[field].get(key) for key in ("error", "detail", "round_errors")
                    if packets[field].get(key)}
            for field in worklist if packets[field].get("error")
        },
        "agents_spawned": len(worklist),
        "issues": written["issues"], "cost_usd": round(spent, 4),
        "elapsed_s": round(time.perf_counter() - started, 1),
    }


async def refine(model_name: str, *, field: Optional[str] = None, **kwargs) -> dict:
    """Repair declared gaps. The same path, over a restricted worklist.

    Keeping this as a thin call rather than a second stack is deliberate: the
    old code had two research pipelines that drifted apart, so a gap repaired
    by hand was not the same operation as a gap repaired in bulk.
    """
    return await research_model(model_name, fields=[field] if field else None, **kwargs)


async def batch(names: Iterable[str], *, progress: Optional[Callable] = None,
                **kwargs) -> list[dict]:
    """Research several models one at a time, writing each as it lands.

    Sequential on purpose. Each model already fans out to several agents, and a
    crash must leave every completed model on disk.
    """
    results = []
    for name in names:
        try:
            results.append(await research_model(name, progress=progress, **kwargs))
        except Exception as exc:  # noqa: BLE001 - one model must not kill the batch
            results.append({"status": "error", "model": name,
                            "error": f"{type(exc).__name__}: {exc}"})
    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

_STATUS_MARK = {"complete": "ok", "gap": "GAP", "skipped": "--", "error": "ERR",
                "running": "..", "done": "..", "supported": "ok",
                "unsupported": "GAP", "uncertain": "??"}


def _print_progress(event: dict) -> None:
    field = event.get("field", "")
    kind = event.get("kind", "")
    status = event.get("status", "")
    detail = event.get("detail") or event.get("error") or ""
    cost = event.get("cost")
    money = f"  ${cost:.2f}" if isinstance(cost, (int, float)) and cost else ""
    if kind in ("field", "coordinator", "run", "crossexam"):
        mark = _STATUS_MARK.get(status, status)
        print(f"  {mark:<4} {field or kind:<24} {detail}{money}", flush=True)


def _emit_progress_json(event: dict) -> None:
    """One JSON object per line.

    The workbench reads these to render eight agents working. Parsing the
    human-readable lines back out of stdout would couple the UI to a print
    format nobody thinks of as an interface.
    """
    print("@@PROGRESS@@ " + json.dumps(event, default=str), flush=True)


def build_parser() -> argparse.ArgumentParser:
    """The CLI contract, built separately so it can be parsed without running.

    workbench_server builds command lines against this; a test parses them with
    this. When the two were only connected at runtime, a flag declared on the
    wrong parser made every browser-started run exit immediately and nothing
    caught it.
    """
    parser = argparse.ArgumentParser(
        description="Research a quantitative model into the knowledge graph.")
    sub = parser.add_subparsers(dest="command", required=True)

    research = sub.add_parser("research", help="build or complete one model's node")
    research.add_argument("model")
    research.add_argument("--field", action="append", dest="fields", default=None)
    research.add_argument("--rounds", type=int, default=None)
    research.add_argument("--quorum", type=int, default=None)
    research.add_argument("--cross-exam-rounds", type=int, default=None)
    research.add_argument("--budget", type=float, default=None)
    research.add_argument("--force", action="store_true",
                          help="re-research even if the node is already complete")
    research.add_argument("--no-cross-examine", action="store_true")
    research.add_argument("--progress-json", action="store_true")

    refine_cmd = sub.add_parser("refine", help="repair declared gaps")
    refine_cmd.add_argument("model")
    refine_cmd.add_argument("--field", default=None)
    refine_cmd.add_argument("--rounds", type=int, default=None)
    refine_cmd.add_argument("--quorum", type=int, default=None)
    refine_cmd.add_argument("--cross-exam-rounds", type=int, default=None)
    refine_cmd.add_argument("--budget", type=float, default=None)
    refine_cmd.add_argument("--progress-json", action="store_true")

    batch_cmd = sub.add_parser("batch", help="research several models in order")
    batch_cmd.add_argument("--models", type=Path, required=True,
                           help="file with one model name per line")
    batch_cmd.add_argument("--budget", type=float, default=None,
                           help="per-model ceiling in USD")
    batch_cmd.add_argument("--progress-json", action="store_true")
    return parser


def main() -> None:
    mg.harden_stdio()
    args = build_parser().parse_args()
    report = _emit_progress_json if args.progress_json else _print_progress

    if args.command == "batch":
        names = [line.strip() for line in
                 args.models.read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.startswith("#")]
        print(f"researching {len(names)} models, ${args.budget or MODEL_BUDGET_USD:.2f} each")
        results = asyncio.run(batch(names, budget=args.budget,
                                    progress=report))
        print(json.dumps(results, indent=2, default=str))
        raise SystemExit(0 if all(r.get("status") == "researched" for r in results) else 1)

    if args.command == "refine":
        result = asyncio.run(refine(
            args.model, field=args.field, rounds=args.rounds,
            quorum=args.quorum, cross_examine_rounds=args.cross_exam_rounds,
            budget=args.budget, progress=report))
    else:
        result = asyncio.run(research_model(
            args.model, fields=args.fields, rounds=args.rounds, quorum=args.quorum,
            cross_examine_rounds=args.cross_exam_rounds,
            budget=args.budget, force=args.force,
            cross_examine_value=not args.no_cross_examine,
            progress=report))

    print(json.dumps(result, indent=2, default=str))
    raise SystemExit(0 if result.get("status") in ("researched", "from_graph") else 1)


if __name__ == "__main__":
    main()
