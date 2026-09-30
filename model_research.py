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
      |        independently phrased questions in TRANCHES, widening only
      |        while the answer is still moving -> quorum over the rounds that
      |        ANSWERED -> cross-examination as a veto. None writes RDF.
      |
      +-- 3b. COMPLETION PASS .... only for fields the ATTEMPT failed on
      |        One cheap focused retry, then the field is written off. A field
      |        the evidence refused is left alone.
      |
      +-- 4. ASSEMBLY ............ deterministic Python, no LLM
               admit_packet -> record -> model_graph.write_record -> Turtle

WHY A FIELD USED TO COME BACK EMPTY, AND WHAT CHANGED
------------------------------------------------------
Three defects, all of them visible in the research log rather than deduced.

1. ROUNDS SPENT WHERE THEY COULD CHANGE NOTHING.  The stop test between the
   first six rounds and the last four asked whether EVERY key in the tally had
   reached quorum - including the one-off item a single round always throws in.
   It therefore never fired: every logged field shows `rounds_requested=10,
   rounds_completed=10`, `sources` included at ten-of-ten unanimous agreement.
   Eight fields x ten rounds x two cross-examinations is ninety-seven agent
   sessions for one model, and that is what exhausted the session budget
   mid-run.  `has_converged` replaces it with a real convergence test - the
   admitted set stopped moving, or every round already named every admitted
   item, or the set is at the schema cap - and a clean model now costs about
   forty sessions.

2. A QUORUM MEASURED AGAINST EVIDENCE THAT NEVER ARRIVED.  `needed` was a
   fixed six out of the rounds REQUESTED.  When rounds died - and 121 of them
   died on Claude session limits - the log shows fields reaching `ans=4 q=6`
   and `ans=6 q=6`, where six agreeing answers could not carry a field because
   six was arithmetically out of reach.  `required_quorum` takes the bar as a
   share of the rounds that answered, so the gate is as strict as ever at full
   length and merely possible when the run is degraded.

3. A VERIFIER DISCARDING A CONSENSUS IT HAD ONLY FAILED TO CONFIRM.  An item
   survived cross-examination only if every batch returned AGREE, so an
   UNCLEAR - the web does not settle this - deleted an item several
   web-grounded rounds had already agreed on, and deleting all of them deleted
   the field.  Cross-examination is now a VETO: it removes what credible
   contrary evidence CONTRADICTS, and nothing else.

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

WHY THERE IS A LADDER UNDER THE GATE, AND WHERE IT STOPS
---------------------------------------------------------
Agreement is still the admission gate and `build_consensus` still decides
first.  What sits under it is a declared ladder for the cases where the gate
declines for a reason that is not disagreement:

    item_quorum / majority   high    the gate proper
    plurality                medium  two independent rounds named it, short of
                                     quorum because the rest of the list split
    best_round               low     too few rounds answered to take a quorum
                                     at all - the lone survivor of a run the
                                     session limit killed

Every rung is stamped into `field_provenance` and spelled out in the claim
text, so a weaker basis is legible to the reviewer reading the record rather
than buried in a field nobody opens, and approval still needs a human.

The ladder rescues evidence lost to FAILURE.  It never overrules
DISAGREEMENT: rounds that answered and contradicted each other still leave the
field a declared gap, because breaking that tie by taking the first answer
throws away the only check this path has.  `best_round` refuses to fire
whenever two or more rounds answered, which is precisely when there was
something to disagree with.
"""

from __future__ import annotations
import copy

import argparse
import asyncio
import hashlib
import json
import os
import math
import re
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urlparse

import agent_lessons
import model_graph as mg
import model_retrieval as mr
import model_schema as ms
from model_schema import FieldStatus

try:
    from windows_popen_transport import WindowsPopenTransport
except ImportError:  # pragma: no cover - the transport is a Windows-only shim
    WindowsPopenTransport = None  # type: ignore

CACHE_VERSION = "model-research-v3-batched-cross-examination"
CACHE_DIR = mg.ROOT / "quant_model_sources" / ".research_cache"
CACHE_TTL_SECONDS = int(os.environ.get("QM_RESEARCH_CACHE_TTL", "604800"))

AIO_MODEL = os.environ.get("QM_AIO_MODEL", "claude-sonnet-5")
ROUNDS = max(1, int(os.environ.get("QM_AIO_ROUNDS", "10")))
QUORUM = max(1, int(os.environ.get("QM_AIO_QUORUM", "6")))
FIELD_BUDGET_USD = float(os.environ.get("QM_FIELD_BUDGET_USD", "2.00"))
MODEL_BUDGET_USD = float(os.environ.get("QM_MODEL_BUDGET_USD", "25.00"))
XEXAM_ROUNDS = max(1, int(os.environ.get("QM_AIO_XEXAM_ROUNDS", "1")))
INITIAL_ROUNDS = max(1, int(os.environ.get("QM_AIO_INITIAL_ROUNDS", "4")))
# Left where it was measured. Turns are the other token lever - each one
# re-sends every search result accumulated before it - but cutting them risks
# truncating an agent mid-search, and a truncated round now returns
# `overview_returned_no_json`, which `_is_transient` retries. A round that
# costs two sessions to fail is worse than the turn it saved. The measured win
# here is in the round COUNT; this stays tunable and stays at six.
MAX_TURNS = int(os.environ.get("QM_AIO_MAX_TURNS", "6"))
TIMEOUT_SECONDS = int(os.environ.get("QM_AIO_TIMEOUT", "300"))

# ROUNDS is a CEILING, not a plan. `QUORUM` is the quorum at that ceiling, and
# `QUORUM_FRACTION` is what it means as a proportion - the number the gate
# actually uses, taken against the rounds that ANSWERED.
#
# Measured against rounds REQUESTED, the gate was arithmetically unreachable
# whenever rounds died: the log shows fields reaching `ans=4 q=6` and `ans=6
# q=6` after session-limit errors killed the rest, so six answers that agreed
# perfectly still could not carry a field. A quorum has to be a share of the
# evidence that exists, not of the evidence that was ordered.
QUORUM_FRACTION = float(os.environ.get("QM_AIO_QUORUM_FRACTION",
                                       f"{QUORUM / ROUNDS:.4f}"))
MIN_QUORUM = max(2, int(os.environ.get("QM_AIO_MIN_QUORUM", "2")))

# The salvage ladder. Strict item quorum first; below it, an item two
# independent rounds both named; below that, the single best-cited round. Each
# tier is stamped into the provenance and the claim text, so a weaker basis is
# visible to a reviewer rather than dressed up as consensus. Approval still
# needs a human either way - see ms.validate_record(stage="approval").
SALVAGE = os.environ.get("QM_AIO_SALVAGE", "1") != "0"
PLURALITY_MIN = max(2, int(os.environ.get("QM_AIO_PLURALITY_MIN", "2")))

# A hard stop on sessions per model, independent of dollars. The dollar ceiling
# could not prevent exhaustion because it is charged after the fact; this is
# charged before a session starts. Crossing the reserve does not skip the
# remaining fields - it drops them into economy mode, because a field resolved
# on three rounds is worth far more to the record than a field not attempted.
SESSION_CEILING = max(8, int(os.environ.get("QM_MODEL_SESSION_CEILING", "56")))
ECONOMY_ROUNDS = max(2, int(os.environ.get("QM_AIO_ECONOMY_ROUNDS", "3")))

# The order fields are researched in, and how much of the session ceiling
# each may claim relative to the others. A record is read for its equations,
# inputs, outputs, parameters and procedure; `instruments` and `applicability`
# are context, and were costing the most because they came first.
RESEARCH_PRIORITY = (
    "equations", "inputs", "outputs", "calibration_parameters", "methodology",
    "calibration_methodology", "assumptions", "limitations",
    "validation_specification", "conventions", "applicability", "instruments",
    "sources",
)
FIELD_WEIGHT = {
    "equations": 1.5, "inputs": 1.5, "outputs": 1.25, "calibration_parameters": 1.5,
    "methodology": 1.5, "calibration_methodology": 1.0, "assumptions": 1.0,
    "limitations": 1.0, "validation_specification": 1.0, "conventions": 0.75,
    "applicability": 0.75, "instruments": 0.6, "sources": 0.75,
}

# One retry for a round that failed transiently. A timeout is not a finding.
ROUND_RETRIES = max(0, int(os.environ.get("QM_AIO_ROUND_RETRIES", "1")))

# Wall-clock guard. One logged run took 84854s - 23.6 hours - because nothing
# bounded the run as a whole once individual sessions kept just missing their
# own timeout. Past the deadline a run stops spawning and writes what it has.
MODEL_DEADLINE_SECONDS = max(
    600, int(os.environ.get("QM_MODEL_DEADLINE", "5400")))

# Bounded twice. Each field agent fans out to `ROUNDS` question agents, so
# in-flight sessions are FIELD_CONCURRENCY * ROUND_CONCURRENCY.
#
# Measured, not guessed: one overview call takes ~100s on its own. At 3x3 the
# nine sessions contended badly enough that a whole field timed out with every
# round unanswered - the Black-Scholes `assumptions` gap in the first live run,
# on a question the model answers perfectly when asked alone. Six in flight
# leaves headroom, and the timeout allows for the queueing that remains.
FIELD_CONCURRENCY = max(1, int(os.environ.get("QM_FIELD_CONCURRENCY", "1")))
ROUND_CONCURRENCY = max(1, int(os.environ.get("QM_ROUND_CONCURRENCY", "2")))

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
        {"version": CACHE_VERSION, "schema": ms.SCHEMA_VERSION,
         "field_contract": ms.FIELD_VALUE_SHAPES, "kind": kind, "key": key},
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
    if (not isinstance(payload, dict) or payload.get("error")
            or (payload.get("value") is None and not payload.get("not_applicable"))):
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
    """The one JSON object an agent was asked for, out of whatever it wrote.

    The previous match was a greedy `\\{.*\\}`: first brace to LAST brace. A
    reply that followed its JSON with a footnote containing a brace pair, or
    wrote a draft object before the final one, failed to parse as a whole,
    and the coordinator reported `no_json` for a model it had identified.
    Every top-level object is decoded on its own here. The fullest one wins,
    and between equals the later one, because an agent that writes twice
    writes its final answer last.
    """
    body = text if isinstance(text, str) else ""
    decoder = json.JSONDecoder()
    best: Optional[dict] = None
    best_key: tuple[int, int] = (0, -1)
    index = body.find("{")
    while index != -1:
        try:
            value, end = decoder.raw_decode(body, index)
        except json.JSONDecodeError:
            # Not an object from here (prose braces, or a truncated one);
            # the next brace may open a complete object nested inside it.
            index = body.find("{", index + 1)
            continue
        if isinstance(value, dict) and (end - index, index) >= best_key:
            best, best_key = value, (end - index, index)
        index = body.find("{", end)
    return best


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

for _field in ms.RESEARCH_FIELDS:
    if _field not in FIELD_QUESTIONS:
        FIELD_QUESTIONS[_field] = tuple(
            prefix + " {model}: " + ms.FIELD_GLOSS[_field]
            for prefix in ("What do primary sources establish for", "What evidence documents", "What should reviewers know about",
                "Which published details support", "What is the documented procedure for", "What constraints apply to",
                "Which methodological details define", "What information is required to reproduce", "What source-backed specification describes", "What remains uncertain about"))
        ANSWER_PROTOCOL[_field] = ms.FIELD_VALUE_SHAPES[_field]
for _field in ms.LIST_FIELDS:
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
            # "N/A" is not an item, whichever round or cache it came from.
            if field != "sources" and ms.nullish_value([item]):
                continue
            key = _item_key(item, field)
            if key and key not in keyed:
                keyed[key] = item
        return keyed
    text = str(value).strip()
    return {text.casefold(): text} if text else {}


def alias_of(key: str, existing: Iterable[str]) -> Optional[str]:
    """Use the graph's evidence-led alias rule during consensus too."""
    return mg.alias_of(key, existing)


# ---------------------------------------------------------------------------
# Item matching across rounds. Exact-name quorum was the wrong gate for
# anything an agent has to WORD rather than name: three rounds each returned
# the complete Fama-French factor-construction pipeline and the record kept
# one step, because SmallMinusBigFactorCalculation, SmallMinusBigComputation
# and ComputeSmbFactor are three spellings of one step. Roughly forty
# corroborated items were lost on that record to spelling alone.
#
# The rules below were chosen on those cached rounds, against hand-labelled
# pairs: on 43 true and 16 false pairs the combination reached recall 1.00 at
# precision 0.98. Three signals, in the order they are trusted:
#   - weighted name overlap: the words of local_name and label, weighted by
#     rarity within the field, so "factor" and "return" count for little and
#     "gibbons" or "momentum" for a lot;
#   - an anchor: a shared name word that appears in exactly one item of each
#     round - MomentumAnomalyUnexplained and MissingMomentumFactor share only
#     "momentum", and that one word settles it;
#   - definition overlap, for fields whose items are described rather than
#     named. It is NOT used for quantities: mean-reversion speed and
#     mean-reversion level have near-identical definitions and are different
#     parameters, and losing one of them is the failure the old rule avoided.
# ---------------------------------------------------------------------------

_NAME_WORD = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
_ANCHOR_MIN_LENGTH = 4
# Words too common in this domain to identify anything on their own. Within
# one field "market" and "momentum" look alike - each appears once per round -
# but "market" joined the market risk premium to the size/value test
# portfolios, and "momentum" is the whole of the momentum anomaly. Rarity
# inside a field cannot tell them apart; a list of the domain's own noise can.
_ANCHOR_STOPWORDS = frozenset({
    "market", "markets", "model", "models", "factor", "factors", "return",
    "returns", "price", "prices", "pricing", "rate", "rates", "risk", "risks",
    "value", "values", "asset", "assets", "portfolio", "portfolios", "stock",
    "stocks", "equity", "option", "options", "time", "data", "test", "tests",
    "size", "excess", "regression", "parameter", "parameters", "input",
    "inputs", "output", "outputs", "step", "steps", "process", "premium",
    "premia", "spread", "curve", "curves", "period", "periods", "weak", "poor",
    "high", "low", "large", "small", "expected", "term", "structure",
    "function", "calculation", "computation", "estimation", "determination",
    "assumption", "constraint", "condition", "specification", "definition",
    "convention", "requirement", "criterion", "criteria", "power", "effect",
    "bias", "error", "errors", "fit", "based",
})

# Fields whose items are descriptions of a step, a weakness or a check, where
# two agents describing the same thing in different words is the normal case.
DESCRIBED_FIELDS = frozenset({
    "methodology", "calibration_methodology", "limitations",
    "validation_specification", "applicability", "conventions", "assumptions",
})


# The verbs agents wrap a step's name in. SmallMinusBigFactorCalculation,
# SmallMinusBigComputation and ComputeSmbFactor are one step; the wrapping
# word is the least informative part of each and was diluting the overlap
# between the parts that matter.
_PROCEDURE_WORDS = frozenset({
    "compute", "computation", "calculate", "calculation", "determine",
    "determination", "estimate", "estimation", "assign", "assignment",
    "derive", "derivation", "perform", "form", "formation", "step", "procedure",
})


def _stem(word: str) -> str:
    # Just enough to make "portfolios" and "portfolio" one word.
    if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def name_words(item: Any) -> frozenset[str]:
    """The words of an item's name and label, lowercased, without stopwords."""
    if not isinstance(item, dict):
        return ms.tokens(item)
    # The label goes through the same camel-case split as the name: an agent
    # that writes "label": "ExpectedReturnCalculation" would otherwise add one
    # unsplittable word that matches nothing.
    words = {word.lower()
             for key in ("local_name", "label")
             for word in _NAME_WORD.findall(ms.ascii_fold(item.get(key) or ""))}
    # A digit is the whole difference between Kappa1 and Kappa2, or between
    # the 2Y and 5Y tenor, so it counts however short it is.
    return frozenset(_stem(word) for word in words
                     if (len(word) > 2 or word.isdigit())
                     and word not in ms._STOPWORDS and word not in _PROCEDURE_WORDS)


def _definition_tokens(item: Any) -> frozenset[str]:
    # tokens(None) is {"none"}, which made every pair of undefined items
    # identical. Absence of a definition is absence of evidence.
    return ms.tokens(item.get("definition") or "") if isinstance(item, dict) else frozenset()


def _symbol_key(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    symbol = str(item.get("symbol") or "").lower()
    symbol = re.sub(r"_\{?[a-z0-9,]+\}?", "", symbol)  # subscripts carry no identity
    return re.sub(r"[^a-z0-9]", "", symbol)


def _latex_key(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    return re.sub(r"\\[,;:!]|\\cdot|\\left|\\right|[\s{}]", "",
                  str(item.get("latex") or "")).lower()


class ItemMatcher:
    """Same-item judgement for one field, over the rounds it was asked in."""

    def __init__(self, field: str, rounds: list[dict]):
        self.field = field
        self.rounds = rounds
        # How many rounds' worth of items each name word appears in, for the
        # rarity weight; and per-round counts, for the anchor test.
        self.per_round: list[Counter] = []
        document_frequency: Counter = Counter()
        for keyed in rounds:
            counts: Counter = Counter()
            for item in keyed.values():
                for word in name_words(item):
                    counts[word] += 1
            self.per_round.append(counts)
            document_frequency.update(counts.keys())
        total = max(1, sum(len(keyed) for keyed in rounds))
        weights = {word: math.log(1 + total / count)
                   for word, count in document_frequency.items()}
        top = max(weights.values(), default=1.0) or 1.0
        self.weight = {word: value / top for word, value in weights.items()}

    def weighted_name_overlap(self, a: Any, b: Any) -> float:
        left, right = name_words(a), name_words(b)
        union = sum(self.weight.get(word, 1.0) for word in left | right)
        if not union:
            return 0.0
        return sum(self.weight.get(word, 1.0) for word in left & right) / union

    def anchored(self, a: Any, round_a: int, b: Any, round_b: int) -> bool:
        shared = name_words(a) & name_words(b)
        return any(len(word) >= _ANCHOR_MIN_LENGTH
                   and word not in _ANCHOR_STOPWORDS
                   and self.per_round[round_a][word] == 1
                   and self.per_round[round_b][word] == 1
                   for word in shared)

    def score(self, a: Any, round_a: int, b: Any, round_b: int) -> float:
        """Above zero when `a` and `b` are the same item; higher is surer."""
        name = self.weighted_name_overlap(a, b)
        definition = ms.jaccard(_definition_tokens(a), _definition_tokens(b))
        # The anchor is for described items only. For named quantities one
        # shared word is one shared word: "size" joined SizeFactorReturn to
        # the NYSE size breakpoints, and "reversion" joined mean-reversion
        # speed to mean-reversion level.
        described = self.field in DESCRIBED_FIELDS
        if name >= 0.5 or (described and self.anchored(a, round_a, b, round_b)):
            return 1.0 + name + definition
        if self.field == "equations":
            latex_a, latex_b = _latex_key(a), _latex_key(b)
            if latex_a and latex_a == latex_b:
                return 1.0 + definition
        symbol_a, symbol_b = _symbol_key(a), _symbol_key(b)
        if symbol_a and symbol_a == symbol_b and (name >= 0.25 or definition >= 0.25):
            return 0.9 + name + definition
        if (self.field in DESCRIBED_FIELDS or self.field == "equations") and definition >= 0.5:
            return 0.5 + definition
        return 0.0


def merge_item_aliases(rounds: list[dict], field: Optional[str] = None) -> list[dict]:
    """Fold each round's items onto the items already seen, one to one.

    Exact key first, then the graph's alias rule, then the matcher above. A
    canonical item is claimed at most once per round, best score first: two
    steps in one round that both resemble one earlier step are two steps,
    and the old fold silently kept the first and dropped the second.
    """
    canonical: list[str] = []
    origin: dict[str, tuple[int, Any]] = {}
    matcher = ItemMatcher(field, rounds) if field else None
    merged: list[dict] = []
    for index, keyed in enumerate(rounds):
        remapped: dict[str, Any] = {}
        pending: dict[str, Any] = {}
        for key, value in keyed.items():
            match = key if key in canonical else alias_of(key, canonical)
            if match is None:
                pending[key] = value
            else:
                remapped.setdefault(match, value)
        if matcher is not None and pending:
            candidates = []
            for key, value in pending.items():
                for other in canonical:
                    if other in remapped:
                        continue
                    other_round, other_value = origin[other]
                    score = matcher.score(value, index, other_value, other_round)
                    if score > 0:
                        candidates.append((score, key, other))
            candidates.sort(key=lambda one: (-one[0], one[1], one[2]))
            for score, key, other in candidates:
                if key in pending and other not in remapped:
                    remapped[other] = pending.pop(key)
        for key, value in pending.items():
            canonical.append(key)
            origin[key] = (index, value)
            remapped.setdefault(key, value)
        merged.append(remapped)
    return merged


def _fullest(items: Iterable[Any]) -> Any:
    """The first spelling of one item, completed from the others where empty.

    The first round's item is the canonical one, and it keeps its own
    definition: taking the longest definition from any round that matched
    handed a false match's wording to a true item. Only a field the first
    spelling lacks - a definition, a symbol, a unit - is filled from the
    fullest other spelling. The canonical name is kept so the keys the
    convergence test compares stay stable.
    """
    items = [one for one in items if isinstance(one, dict)] or list(items)
    first = items[0]
    if not isinstance(first, dict):
        return first
    merged = dict(first)
    for other in sorted(items[1:], key=lambda one: -len(str(one.get("definition") or ""))):
        for key, value in other.items():
            if key in ("local_name", "label"):
                continue
            if not merged.get(key) and value:
                merged[key] = value
    return merged


def _representatives(answered: list[dict]) -> dict[str, Any]:
    spellings: dict[str, list] = {}
    for keyed in answered:
        for key, value in keyed.items():
            spellings.setdefault(key, []).append(value)
    return {key: _fullest(values) for key, values in spellings.items()}


def _renumber_steps(field: str, items: list[Any], answered: list[dict],
                    keys: list[str]) -> list[Any]:
    """Order agreed steps by where the rounds placed them, then number 1..n.

    Each round numbers its own pipeline; after merging, the orders copied
    from different rounds collide or skip. The mean position across the
    rounds that named a step is the order the rounds agree on.
    """
    if field not in ms.ORDERED_FIELDS:
        return items
    positions: dict[str, list[float]] = {}
    for keyed in answered:
        for key, value in keyed.items():
            order = ms._as_order(value.get("order")) if isinstance(value, dict) else None
            if order is not None:
                positions.setdefault(key, []).append(float(order))
    ranked = sorted(zip(keys, items), key=lambda pair: (
        sum(positions.get(pair[0], [float("inf")])) / max(1, len(positions.get(pair[0], [1]))),
        keys.index(pair[0])))
    out = []
    for number, (_, item) in enumerate(ranked, start=1):
        out.append({**item, "order": number} if isinstance(item, dict) else item)
    return out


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
        keyed_rounds = merge_item_aliases(keyed_rounds, field)
    answered = [keyed for keyed in keyed_rounds if keyed]
    counts = Counter(key for keyed in answered for key in keyed)
    representative = _representatives(answered)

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
        value = _renumber_steps(field, [representative[key] for key in agreed],
                                answered, agreed)
        return {**result, "value": value,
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
# The salvage ladder, and the convergence test that decides when to stop
# asking. `build_consensus` above stays strict and unchanged - it is the top
# rung. Everything here sits underneath it.
# ---------------------------------------------------------------------------

# Which tiers count as consensus proper, and what each is worth to a reviewer.
CONSENSUS_TIERS = {
    "majority": "high",
    "item_quorum": "high",
    "cited_formula": "high",
    "plurality": "medium",
    "best_round": "low",
}


def required_quorum(answered: int, *, ceiling: int,
                    explicit: Optional[int] = None) -> int:
    """How many rounds must agree, given how many actually answered.

    An explicit quorum is honoured as an absolute, because callers and tests
    that name a number mean that number. Otherwise the bar is a SHARE of the
    answers in hand, floored at `MIN_QUORUM` and never above the ceiling.
    """
    if explicit is not None:
        return max(1, min(explicit, ceiling))
    if answered <= 0:
        return MIN_QUORUM
    scaled = int(-(-answered * QUORUM_FRACTION // 1))  # ceil, no float drift
    return max(MIN_QUORUM, min(scaled, answered, ceiling))


def admitted_keys(field: str, consensus: dict) -> frozenset[str]:
    """The canonical keys a consensus result actually admitted."""
    value = consensus.get("value")
    if value is None:
        return frozenset()
    return frozenset(round_keys(field, value))


def has_converged(field: str, consensus: dict,
                  previous: Optional[frozenset[str]]) -> bool:
    """Would more rounds still be able to change the answer?

    Two ways to be sure they would not: the admitted set has stopped moving
    between tranches, or every admitted item was named by every round that
    answered, which no further agreeing round can disturb.

    This replaces a stop test that never once fired in production. The old one
    asked whether EVERY key in the tally had reached quorum - including the
    one-off items a single round always throws in - so every field ran the full
    ten rounds, even `sources` at ten-of-ten unanimous agreement. A saving that
    never fires is just a comment.
    """
    keys = admitted_keys(field, consensus)
    if not keys:
        return False
    if previous is not None and keys == previous:
        return True
    # Already at the schema cap. Everything past this point is discarded by
    # `_cap_candidates` before anyone sees it, so the rounds that would find it
    # are rounds spent to change nothing. This is the binding stop for
    # `equations`, which admits on a cited formula rather than on agreement and
    # so has an admitted set that only ever grows.
    if len(keys) >= ms.MAX_ITEMS.get(field, 10):
        return True
    answered = consensus.get("rounds_answered") or 0
    tally = consensus.get("tally") or {}
    return answered > 0 and all(tally.get(key, 0) >= answered for key in keys)


def _salvage_plurality(field: str, keyed_rounds: list[dict], base: dict) -> Optional[dict]:
    """Items two independent rounds both named, when none reached quorum."""
    if field not in ITEM_QUORUM_FIELDS:
        return None
    answered = [keyed for keyed in keyed_rounds if keyed]
    counts = Counter(key for keyed in answered for key in keyed)
    agreed = [key for key, count in counts.items() if count >= PLURALITY_MIN]
    if not agreed:
        return None
    representative = _representatives(answered)
    order = {key: index for index, key in enumerate(answered[0])}
    agreed.sort(key=lambda key: (order.get(key, len(order)), key))
    value = _renumber_steps(field, [representative[key] for key in agreed],
                            answered, agreed)
    return {**base, "value": value,
            "agreement": min(counts[key] for key in agreed),
            "reason": "plurality", "tier": "plurality", "salvaged": True}


def _salvage_best_round(field: str, rounds: list[dict], base: dict) -> Optional[dict]:
    """The lone surviving round, when too few answered to take a quorum at all.

    Deliberately narrow. Salvage rescues evidence lost to FAILURE; it never
    overrules DISAGREEMENT. Rounds that answered and contradicted each other
    are a finding - the module's whole premise is that breaking that tie by
    taking the first answer throws away the only check this path has - so this
    rung refuses to fire whenever there was anything to disagree with.

    What it does catch is the case the log is full of: nine rounds killed by a
    session limit, one good web-grounded answer left standing, and a field
    written off as though the web had been searched and found wanting. That
    answer is admitted at "low", labelled in the provenance and spelled out in
    the claim text, because one cited answer a reviewer can correct beats an
    empty field they cannot.
    """
    if sum(1 for entry in rounds if not entry.get("error")) >= PLURALITY_MIN:
        return None
    def shown(entry: dict) -> dict:
        """An equation still has to carry a formula a page actually showed."""
        keyed = round_keys(field, entry.get("value"))
        if field not in EVIDENCE_ITEM_FIELDS:
            return keyed
        return {key: item for key, item in keyed.items()
                if str((item or {}).get("latex") or "").strip()}

    usable = [entry for entry in rounds
              if not entry.get("error") and entry.get("citations") and shown(entry)]
    if not usable:
        return None
    best = max(usable, key=lambda entry: (len(entry.get("citations") or []),
                                          len(shown(entry))))
    return {**base, "value": list(shown(best).values()), "agreement": 1,
            "reason": "best_round", "tier": "best_round", "salvaged": True}


def resolve_consensus(field: str, rounds: list[dict], *, quorum: int,
                      salvage: bool = SALVAGE) -> dict:
    """Strict consensus, then the ladder beneath it.

    The module's premise is that agreement is the admission gate, and that has
    not changed: `build_consensus` still decides first and its verdict still
    wins. What changed is what happens when it declines. Returning nothing was
    defensible when the alternative was inventing a value, but it also threw
    away six web-grounded answers that genuinely agreed on three of five items
    because the other two split - and an empty field is not a more honest
    record than a field marked "plurality, medium confidence".
    """
    rounds = [entry for entry in rounds if isinstance(entry, dict)]
    values = [entry.get("value") for entry in rounds]
    consensus = build_consensus(field, values, quorum=quorum)
    if consensus.get("value") is not None:
        consensus["tier"] = consensus["reason"]
        consensus["confidence"] = CONSENSUS_TIERS.get(consensus["reason"], "high")
        consensus["salvaged"] = False
        return consensus
    if not salvage:
        return consensus

    base = {key: consensus[key] for key in
            ("field", "rounds_run", "rounds_answered", "quorum", "tally")}
    base["strict_reason"] = consensus["reason"]
    keyed_rounds = [round_keys(field, value) for value in values]
    if field in ITEM_QUORUM_FIELDS or field in EVIDENCE_ITEM_FIELDS:
        keyed_rounds = merge_item_aliases(keyed_rounds, field)

    for candidate in (_salvage_plurality(field, keyed_rounds, base),
                      _salvage_best_round(field, rounds, base)):
        if candidate is not None:
            candidate["confidence"] = CONSENSUS_TIERS.get(candidate["tier"], "low")
            return candidate
    return consensus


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
    "If the pages establish that the model has no such thing at all - nothing to calibrate, "
    "so no calibration steps - set \"value\" to the string \"not applicable\" and cite the "
    "page that shows it; that is a finding, and different from null. "
    "Never write RDF or Turtle. Return only one JSON object and nothing else."
)


def _typed_agent_error(info: Optional[dict]) -> Optional[dict]:
    """Name what the SDK reported, so the retry policy can read it.

    `agent_failed:ResultError` said only that the CLI exited non-zero. The
    result message before it says WHY - max turns, budget, an API status -
    and those are different decisions: a search truncated at the turn limit
    is worth one more try, a 429 is the usage limit and must not be retried,
    and a bad request never will succeed.
    """
    if not info:
        return None
    subtype = str(info.get("subtype") or "")
    status = info.get("api_error_status")
    reason = str(info.get("terminal_reason") or "")
    if subtype == "error_max_turns" or reason == "max_turns":
        error = "agent_max_turns"
    elif subtype == "error_max_budget_usd":
        error = "agent_max_budget"
    elif isinstance(status, int) and not isinstance(status, bool):
        error = f"agent_api_error:{status}"
    elif reason == "api_error":
        error = "agent_api_error:unknown"
    else:
        error = f"agent_error:{subtype or 'unknown'}"
    return {"error": error, "detail": (info.get("detail") or "")[:300] or None,
            "api_error_status": status}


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
    # Every research call - coordinator and field rounds alike - carries the
    # research agent's approved lessons, read now, so an approval reaches the
    # next question without a restart. Cached findings are not re-asked: a
    # lesson changes how new questions are answered, not what was established.
    system_prompt, _ = agent_lessons.system_prompt("research", system_prompt)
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
                subtype = getattr(message, "subtype", None) or "success"
                if getattr(message, "is_error", False) or subtype != "success":
                    # The CLI reports the terminal error here and then exits
                    # non-zero; the exception that follows carries less than
                    # this message does, so it is kept for the handler below.
                    reported = [str(one) for one in (getattr(message, "errors", None) or [])]
                    reported.append(str(getattr(message, "result", None) or ""))
                    metrics["result_error"] = {
                        "subtype": subtype,
                        "terminal_reason": getattr(message, "terminal_reason", None),
                        "api_error_status": getattr(message, "api_error_status", None),
                        "detail": " | ".join(one for one in reported if one),
                    }

    try:
        await asyncio.wait_for(collect(), timeout=TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return {"text": "", "tools": tool_names, "error": "agent_timeout", **metrics}
    except Exception as exc:  # noqa: BLE001 - one agent must not kill the run
        typed = _typed_agent_error(metrics.pop("result_error", None))
        if typed:
            return {"text": text_out, "tools": tool_names, **typed, **metrics}
        return {"text": "", "tools": tool_names,
                "error": f"agent_failed:{type(exc).__name__}",
                "detail": str(exc)[:300], **metrics}
    typed = _typed_agent_error(metrics.pop("result_error", None))
    if typed:
        return {"text": text_out, "tools": tool_names, **typed, **metrics}
    return {"text": text_out, "tools": tool_names,
            "elapsed_s": round(time.perf_counter() - started, 1), **metrics}


def _citation_urls(raw: Any) -> list[str]:
    """Absolute http(s) URLs out of whatever shape the agent listed them in.

    One URL as a bare string iterated as characters and cited nothing; a
    list of {"url": ...} objects cited nothing either. Both are how agents
    actually write citations, and a round is too expensive to lose to either.
    """
    if isinstance(raw, (str, dict)):
        raw = [raw]
    urls: list[str] = []
    for one in raw if isinstance(raw, (list, tuple)) else ():
        if isinstance(one, dict):
            one = one.get("url") or one.get("href") or one.get("link") or ""
        text = str(one or "").strip()
        if re.match(r"^https?://", text, re.IGNORECASE):
            urls.append(text)
    return list(dict.fromkeys(urls))[:6]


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
        return {**base, "error": outcome["error"], "detail": outcome.get("detail"),
                "api_error_status": outcome.get("api_error_status")}

    parsed = json_from_text(outcome["text"])
    # An object carrying neither key is not the reply that was asked for -
    # usually the inner object of a truncated one - and is retried as no JSON
    # rather than read as an empty answer.
    if parsed is None or not ({"answer", "value"} & set(parsed)):
        return {**base, "error": "overview_returned_no_json"}
    # An answer produced without a single search is the model's memory wearing
    # an overview's clothes. Refusing it is why this path can be trusted.
    if not outcome["tools"]:
        return {**base, "error": "overview_did_not_search"}

    citations = _citation_urls(parsed.get("citations"))
    answer = parsed.get("answer")
    result = {
        **base,
        "answer": ("" if answer is None else str(answer)).strip()[:2000],
        "value": ms.unwrap_value(field, parsed.get("value")),
        "confidence": str(parsed.get("confidence") or "").strip().lower(),
        "citations": citations,
        "searches": len(outcome["tools"]),
        "elapsed_s": outcome.get("elapsed_s"),
    }
    # "Not applicable", said outright or as a list of nothing but N/A, is a
    # verdict the rounds vote on. It is never a value and never an item: a
    # run once recorded a calibration step called NotApplicable.
    if ms.nullish_value(result["value"]):
        result["value"] = None
        result["not_applicable"] = True
    if not result["answer"]:
        return {**result, "value": None, "not_applicable": False,
                "error": "overview_returned_no_answer"}
    if not citations:
        # No cited page means nothing a reviewer could ever check.
        return {**result, "value": None, "not_applicable": False,
                "error": "overview_cited_nothing"}
    write_cache("overview", cache_key, result)
    return result


def _is_session_limit(result: Any) -> bool:
    """Recognise Claude usage exhaustion without depending on one SDK error."""
    if isinstance(result, dict):
        if result.get("session_limit_reached") or result.get("api_error_status") == 429:
            return True
        text = " ".join(str(result.get(key) or "")
                        for key in ("error", "detail", "reason"))
    else:
        text = str(result or "")
    lowered = text.casefold()
    return any(marker in lowered for marker in (
        "session limit", "usage limit", "rate limit", "quota exceeded",
        "credit balance", "too many requests", "api_error:429",
    ))


# The coordinator's own two attempt-level failures are here because it now
# retries on the same policy as a round: one malformed reply used to end the
# run for a model the agent had, in prose, correctly identified.
_TRANSIENT_ERRORS = ("agent_timeout", "agent_max_turns", "agent_error:",
                     "overview_returned_no_json", "overview_returned_no_answer",
                     "overview_did_not_search", "coordinator_returned_no_json",
                     "coordinator_did_not_search", "agent_failed:")


def _is_transient(result: Any) -> bool:
    """Is this failure a finding, or just bad luck worth one more try?

    A timeout or a malformed reply says nothing about the model being
    researched. Burning the round on it is how a field arrived at `ans=4` with
    a quorum of six and no possible way to reach it. A session limit is
    explicitly NOT transient - retrying that is what exhausts the run.
    """
    if not isinstance(result, dict):
        return False
    error = str(result.get("error") or "")
    if not error or _is_session_limit(result):
        return False
    if error.startswith("agent_api_error:"):
        # A server-side failure may clear; a request the API rejected will
        # be rejected again.
        code = error.rsplit(":", 1)[-1]
        return not code.isdigit() or int(code) >= 500 or int(code) == 408
    return any(error.startswith(marker) for marker in _TRANSIENT_ERRORS)


def _normalise_round(field: str, result: Any) -> dict:
    """One round's reply in the shape consensus counts on, wherever it came from.

    `run_overview` normalises what it parses, but a round also arrives from
    the cache written before it did, or from an injected runner. Consensus
    must never count a wrapped list as no answer, crash on a citation written
    as an object, or count "not applicable" as an item named NotApplicable.
    """
    if not isinstance(result, dict):
        return {"question": "", "value": None, "error": "round_not_an_object"}
    result = dict(result)
    if result.get("error"):
        return result
    result["value"] = ms.unwrap_value(field, result.get("value"))
    if result["value"] is not None and ms.nullish_value(result["value"]):
        result["value"] = None
        result["not_applicable"] = True
    result["citations"] = _citation_urls(result.get("citations"))
    return result


def _cap_candidates(field: str, value: Any) -> Any:
    """Apply the schema limit before paid verification, not afterwards."""
    if not isinstance(value, list):
        return value
    return value[:ms.MAX_ITEMS.get(field, 10)]


def _batch_check_rows(result: dict, item_count: int) -> dict[int, dict]:
    """Normalise a batched verifier response into one check per item index."""
    rows = result.get("value")
    if isinstance(rows, dict):
        rows = rows.get("items") or rows.get("results")
    if not isinstance(rows, list):
        rows = []
    citations = result.get("citations") or []
    normalised: dict[int, dict] = {}
    for fallback, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        try:
            index = int(row.get("index", fallback))
        except (TypeError, ValueError):
            continue
        if not 0 <= index < item_count:
            continue
        raw = str(row.get("verdict") or row.get("status") or "").upper()
        verdict = ("supported" if raw.startswith("AGREE") else
                   "unsupported" if raw.startswith("DISAGREE") else "uncertain")
        row_citations = row.get("citations")
        if not isinstance(row_citations, list):
            row_citations = citations
        normalised[index] = {
            "verdict": verdict,
            "reason": str(row.get("reason") or result.get("answer") or
                          result.get("error") or "")[:600],
            "verified_url": (row_citations or [""])[0],
            "citations": row_citations or [],
            "value": verdict,
        }
    return normalised


async def cross_examine_batch(model_name: str, field: str, items: list[Any], *,
                              challenge: str, mode: str,
                              anchor: Optional[dict] = None,
                              abort_event: Optional[asyncio.Event] = None) -> dict:
    """Verify all capped candidates in one web-grounded agent session."""
    if abort_event and abort_event.is_set():
        return {"checks": {}, "cost_usd": 0.0,
                "error": "session_limit_aborted"}
    rendered = json.dumps(
        [{"index": index, "claim": item} for index, item in enumerate(items)],
        ensure_ascii=False, default=str,
    )
    gloss = ms.FIELD_GLOSS.get(field, "")
    question = (
        f"{challenge}\nEvaluate every numbered claim independently for the "
        f"{model_name}. The field means: {gloss}\nClaims: {rendered}\n"
        "Return a JSON array in value with exactly one object per index: "
        '{"index":0,"verdict":"AGREE|DISAGREE|UNCLEAR",'
        '"reason":"one evidence-based sentence","citations":["https://..."]}. '
        "AGREE means the claim remains accurate, DISAGREE means credible evidence "
        "contradicts it, and UNCLEAR means the web evidence does not settle it. "
        "Evidence about a different proposition is not a contradiction."
    )
    key = {
        "purpose": "cross_examine_batch", "mode": mode,
        "model": " ".join(model_name.split()).casefold(), "field": field,
        "items": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
        "gloss": hashlib.sha256(gloss.encode("utf-8")).hexdigest()[:16],
    }
    cached = read_cache("crossexam", key)
    if cached is not None:
        return {**cached, "cached": True, "cost_usd": 0.0}
    result = await run_overview(model_name, f"{field}__crossexam_{mode}",
                                question, anchor)
    if abort_event and _is_session_limit(result):
        abort_event.set()
    payload = {
        "checks": _batch_check_rows(result, len(items)),
        "cost_usd": result.get("cost_usd") or 0.0,
        "error": result.get("error"),
        "detail": result.get("detail"),
    }
    if not payload["error"] and payload["checks"]:
        write_cache("crossexam", key, {**payload, "cost_usd": 0.0})
    return payload


async def cross_examine(model_name: str, field: str, value: Any,
                        anchor: Optional[dict] = None,
                        rounds: Optional[int] = None,
                        abort_event: Optional[asyncio.Event] = None) -> dict:
    """Cross-examine a field item-by-item using at most two batched searches."""
    items = value if isinstance(value, list) else [value]
    # Contradiction first, and by default alone. The support pass asks whether
    # the web agrees with something several web-grounded rounds already said,
    # which is close to asking the same question twice; the contradiction pass
    # is the one that can actually overturn a consensus, so it is the one worth
    # paying for. Raise QM_AIO_XEXAM_ROUNDS to 2 to run both.
    challenges = (
        ("contradiction", "Actively search for credible contrary evidence for each claim."),
        ("support", "Search for authoritative evidence supporting each claim."),
    )
    count = min(2, XEXAM_ROUNDS if rounds is None else max(1, rounds))
    batches = []
    for mode, challenge in challenges[:count]:
        batch = await cross_examine_batch(
            model_name, field, items, challenge=challenge, mode=mode,
            anchor=anchor, abort_event=abort_event)
        batches.append(batch)
        if abort_event and abort_event.is_set():
            break

    reviewed = []
    for index, item in enumerate(items):
        checks = [batch["checks"].get(index, {
            "verdict": "uncertain", "reason": batch.get("detail") or
            batch.get("error") or "No item-level verdict returned.",
            "verified_url": "", "citations": [], "value": "uncertain",
        }) for batch in batches]
        labels = [one["verdict"] for one in checks]
        status = ("disputed" if "unsupported" in labels else
                  "supported" if labels and all(label == "supported" for label in labels)
                  else "uncertain")
        reviewed.append({"item": item, "status": status, "checks": checks})
    return {
        "status": "aborted" if abort_event and abort_event.is_set() else "complete",
        "items": reviewed,
        "cost_usd": sum(batch.get("cost_usd") or 0.0 for batch in batches),
        "calls_requested": count,
        "calls_completed": len(batches),
        "session_limit_reached": bool(abort_event and abort_event.is_set()),
    }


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
    # A salvaged value says so here, in the text a reviewer reads, and not only
    # in a provenance field they may never open. "Three of six agreed" and "one
    # round, best cited" are different claims and must not read alike.
    basis = {
        "plurality": (f"{consensus['agreement']} of {consensus['rounds_run']} "
                      "independently phrased questions named this, short of the "
                      f"{consensus.get('quorum')} needed for quorum"),
        "best_round": ("a single best-cited round; the questions did not "
                       "converge, so this is one grounded answer rather than "
                       "agreement between several"),
    }.get(consensus.get("tier"),
          f"{consensus['agreement']} of {consensus['rounds_run']} "
          "independently phrased questions agreed")
    claim_text = (
        f"{dedupe_sentences(best['answer'])} "
        f"[AI Overview consensus ({consensus.get('confidence', 'high')} "
        f"confidence): {basis}; "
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


def _not_applicable_rounds(rounds: list[dict]) -> list[dict]:
    # A verdict counts only with a page behind it: "not applicable" from
    # memory is a guess wearing a finding's clothes, like any uncited answer.
    return [one for one in rounds
            if not one.get("error") and one.get("not_applicable") and one.get("citations")]


def _valued_rounds(field: str, rounds: list[dict]) -> list[dict]:
    return [one for one in rounds
            if not one.get("error") and round_keys(field, one.get("value"))]


def not_applicable_settled(field: str, live: list[dict], needed: int) -> bool:
    """Have enough cited rounds said there is nothing to list?

    The verdict is admitted on the same terms as a value: a quorum of the
    rounds that answered at all, and more of them than proposed any item. A
    verdict that clears that bar is a finding, and more rounds could not
    change it, so the tranche loop stops on it as it stops on convergence.
    """
    declined = _not_applicable_rounds(live)
    return (bool(declined) and len(declined) >= needed
            and len(declined) > len(_valued_rounds(field, live)))


def not_applicable_packet(model_name: str, field: str, live: list[dict],
                          consensus: dict, cost: float) -> dict:
    """The packet for a field the rounds agreed does not exist for this model.

    The module docstring has always said a field is marked not-applicable
    only when a field agent returns that verdict with a citation behind it.
    Until now no agent could: "not applicable" was either coerced into a list
    item called NotApplicable or counted as no answer at all, so Black-Scholes
    ended every run with its calibration methodology "not determined" and
    bought the same absence again on the next one.
    """
    declined = _not_applicable_rounds(live)
    citations = list(dict.fromkeys(
        url for one in declined for url in one.get("citations") or []))
    best = max(declined, key=lambda one: len(str(one.get("answer") or "")))
    name = field.replace("_", " ")
    reason = (f"The AI research agent found no {name} for this model: "
              f"{len(declined)} of {len(live)} independent web-grounded rounds "
              "returned a cited not-applicable verdict.")
    claim_text = (
        f"{dedupe_sentences(best.get('answer'))} [AI Overview consensus: "
        f"{len(declined)} of {len(live)} independently phrased questions found "
        f"no {name} for this model; pages cited: {', '.join(citations[:4])}]"
    )[:4000]
    source_id = "aio-" + hashlib.sha256(json.dumps(
        [" ".join(model_name.split()).casefold(), field, "not_applicable", citations[:1]],
        sort_keys=True, ensure_ascii=False, default=str,
    ).encode("utf-8")).hexdigest()[:12]
    source = {
        "id": source_id,
        "title": f"AI Overview consensus: {name} of the {model_name} (not applicable)",
        "creators": AIO_CREATOR,
        "year": None,
        "url": preferred_citation(citations) if citations else "",
        "source_type": "AIOverview",
        "source_role": "discovery",
        "claim_text": claim_text,
        "cited_urls": citations,
        "retrieval_date": date.today().isoformat(),
        "overview_questions": [str(one.get("question", "")) for one in declined],
        "citation_domains": sorted({
            parsed.netloc.casefold()
            for parsed in (urlparse(url) for url in citations)
            if parsed.netloc
        }),
    }
    return {
        "requested_field": field,
        "field_status": FieldStatus.NOT_APPLICABLE.value,
        "not_applicable": True,
        "reason": reason,
        "claims": [],
        "sources": [source],
        "cost_usd": cost,
        "consensus": {**consensus, "value": None, "reason": "not_applicable",
                      "tier": "not_applicable", "salvaged": False,
                      "agreement": len(declined), "rounds_answered": len(live),
                      "confidence": "high" if len(declined) == len(live) else "medium"},
        "rounds": [{key: entry.get(key) for key in
                    ("question", "answer", "value", "confidence", "citations", "error")}
                   for entry in live],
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
                         progress: Optional[Callable] = None,
                         abort_event: Optional[asyncio.Event] = None,
                         economy: bool = False,
                         salvage: Optional[bool] = None,
                         session_ledger: Optional[dict] = None) -> dict:
    """Resolve one field by repeated, independently-phrased questioning.

    Rounds are asked in TRANCHES and stop as soon as more of them could not
    change the answer - see `has_converged`. The old fixed plan asked six, then
    ten, and the stop test between them never once fired in production: every
    logged field shows `rounds_requested=10, rounds_completed=10`, including a
    `sources` field that was unanimous at ten of ten. Ten sessions per field
    across eight fields is what exhausted the session budget mid-run, and the
    rounds lost to that exhaustion are what emptied the fields.
    """
    def emit(**event):
        if progress:
            progress({"field": field, **event})

    if field not in FIELD_QUESTIONS:
        return {"requested_field": field, "claims": [], "sources": [],
                "field_status": FieldStatus.NOT_APPLICABLE.value,
                "error": f"unsupported_research_field:{field}"}

    ceiling = ROUNDS if rounds is None else max(1, rounds)
    if economy:
        ceiling = min(ceiling, ECONOMY_ROUNDS)
    phrasings = FIELD_QUESTIONS[field]
    questions = [phrasings[index % len(phrasings)].format(model=model_name)
                 for index in range(ceiling)]
    allow_salvage = SALVAGE if salvage is None else salvage

    def take_session(count: int = 1) -> bool:
        """Charge `count` agent sessions against the run's ledger, all or none.

        Cross-examination spends one session per challenge, so it has to be
        charged for what it will actually run. A ledger that undercounts is the
        same unenforceable ceiling the dollar budget already was.
        """
        if session_ledger is None:
            return True
        spawned = session_ledger.get("spawned", 0)
        if spawned + count > session_ledger.get("ceiling", 10 ** 9):
            return False
        session_ledger["spawned"] = spawned + count
        return True

    emit(kind="field", status="running", detail=f"0 of {ceiling} planned")
    semaphore = asyncio.Semaphore(ROUND_CONCURRENCY)
    results: list[dict] = []
    answered = 0
    launched = 0
    ledger_exhausted = False

    async def ask(question: str) -> dict:
        """One round, with one retry for a failure that is not a finding."""
        nonlocal answered, launched, ledger_exhausted
        attempt = 0
        result: dict = {"question": question, "value": None,
                        "error": "round_not_attempted", "cost_usd": 0.0}
        while attempt <= ROUND_RETRIES:
            async with semaphore:
                if abort_event and abort_event.is_set():
                    return {"question": question, "value": None,
                            "error": "session_limit_aborted", "cost_usd": 0.0}
                if not take_session():
                    ledger_exhausted = True
                    return {"question": question, "value": None,
                            "error": "session_ceiling_reached", "cost_usd": 0.0}
                launched += 1
                result = _normalise_round(
                    field, await run_overview(model_name, field, question, anchor))
                if abort_event and _is_session_limit(result):
                    abort_event.set()
                    return result
            if not _is_transient(result):
                break
            attempt += 1
            emit(kind="round", status="retry", detail=result.get("error"))
        answered += 1
        emit(kind="round", status="done",
             detail=f"{answered} of {ceiling} asked",
             error=result.get("error"), cached=result.get("cached", False))
        return result

    # Ask a first tranche, then widen only while the answer is still moving.
    previous: Optional[frozenset[str]] = None
    index = 0
    while index < ceiling:
        size = (min(INITIAL_ROUNDS, ceiling) if index == 0
                else min(ROUND_CONCURRENCY, ceiling - index))
        tranche = questions[index:index + size]
        results.extend(await asyncio.gather(*(ask(one) for one in tranche)))
        index += len(tranche)
        if (abort_event and abort_event.is_set()) or ledger_exhausted:
            break
        live = [one for one in results if not one.get("error")]
        needed = required_quorum(len(live), ceiling=ceiling, explicit=quorum)
        interim = resolve_consensus(field, results, quorum=needed, salvage=False)
        if has_converged(field, interim, previous):
            break
        if not_applicable_settled(field, live, needed):
            break
        previous = admitted_keys(field, interim)

    live = [one for one in results if not one.get("error")]
    needed = required_quorum(len(live), ceiling=ceiling, explicit=quorum)
    cost = sum(one.get("cost_usd") or 0.0 for one in results)
    consensus = resolve_consensus(field, results, quorum=needed,
                                  salvage=allow_salvage)
    consensus["rounds_requested"] = ceiling
    consensus["rounds_completed"] = launched
    emit(kind="consensus", status=consensus["reason"],
         detail=f"{consensus['agreement']} of {consensus['rounds_run']} agreed"
                f" ({consensus.get('confidence', 'high')})",
         cost=cost)

    if consensus.get("value") is None and not_applicable_settled(field, live, needed):
        packet = not_applicable_packet(model_name, field, live, consensus, cost)
        emit(kind="field", status="not_applicable", detail=packet["reason"], cost=cost)
        return packet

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
            "session_limit_reached": any(_is_session_limit(one) for one in errors),
        }

    consensus["value"] = _cap_candidates(field, consensus["value"])
    packet = build_packet(model_name, field, consensus, results)
    if packet.get("error"):
        emit(kind="field", status="gap", detail=packet["error"], cost=cost)
        return {**packet, "cost_usd": cost}

    xexam_batches = min(2, XEXAM_ROUNDS if cross_examine_rounds is None
                        else max(1, cross_examine_rounds))
    if cross_examine_value and not economy and take_session(xexam_batches):
        emit(kind="crossexam", status="running")
        if cross_examine_rounds is None:
            if abort_event is None:
                verdict = await cross_examine(model_name, field, consensus["value"], anchor)
            else:
                verdict = await cross_examine(
                    model_name, field, consensus["value"], anchor,
                    abort_event=abort_event)
        else:
            kwargs = {"rounds": cross_examine_rounds}
            if abort_event is not None:
                kwargs["abort_event"] = abort_event
            verdict = await cross_examine(
                model_name, field, consensus["value"], anchor, **kwargs)
        cost += verdict.get("cost_usd") or 0.0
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
            # A VETO, not a second admission gate. Cross-examination removes an
            # item credible contrary evidence contradicts; it does not remove
            # one it merely failed to confirm. Those are different findings, and
            # conflating them produced three logged
            # `cross_examination_no_supported_items` gaps - fields where several
            # web-grounded rounds had already agreed, and a verifier's "UNCLEAR"
            # discarded every item and the whole consensus behind it.
            disputed = [review["item"] for review in item_reviews
                        if review.get("status") == "disputed"]
            kept = [review["item"] for review in item_reviews
                    if review.get("status") != "disputed"]
            confirmed = [review["item"] for review in item_reviews
                         if review.get("status") == "supported"]
            packet["item_reviews"] = item_reviews
            packet["cross_examination_status"] = (
                "supported" if confirmed and len(confirmed) == len(item_reviews)
                else "partial" if kept else "rejected"
            )
            emit(kind="crossexam", status=packet["cross_examination_status"])
            if not kept:
                emit(kind="field", status="gap",
                     detail="cross_examination_no_supported_items", cost=cost)
                return {**packet, "claims": [], "sources": [], "cost_usd": cost,
                        "field_status": FieldStatus.INVALID_EVIDENCE.value,
                        "error": "cross_examination_no_supported_items"}
            if disputed:
                # Contradicted items drop the whole field a confidence rung:
                # the set a reviewer is shown is no longer the set the rounds
                # agreed on.
                consensus["confidence"] = ("medium"
                                           if consensus.get("confidence") == "high"
                                           else "low")
            packet["claims"][0]["value"] = kept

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
         detail=f"{consensus['agreement']} of {consensus['rounds_run']}"
                f" ({consensus.get('confidence', 'high')})", cost=cost)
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
    # The same one retry a round gets. The coordinator gates the whole run,
    # and it had none: a single malformed reply ended a run - "fama-french 3
    # factor model", $0.05, no_json - for a model the agent had identified.
    cost = 0.0
    parsed: dict = {}
    failure: dict = {}
    for attempt in range(1 + ROUND_RETRIES):
        outcome = await _call_agent(prompt, system_prompt=COORDINATOR_SYSTEM_PROMPT,
                                    budget=FIELD_BUDGET_USD)
        cost += outcome.get("cost_usd") or 0.0
        if outcome.get("error"):
            failure = {"error": outcome["error"], "detail": outcome.get("detail"),
                       "api_error_status": outcome.get("api_error_status")}
        else:
            parsed = json_from_text(outcome["text"]) or {}
            # An object without a "label" key is not the reply asked for
            # (usually the inner object of a truncated one); a null label is.
            if "label" not in parsed:
                failure = {"error": "coordinator_returned_no_json"}
            elif not outcome["tools"]:
                failure = {"error": "coordinator_did_not_search"}
            else:
                failure = {}
                break
        if attempt == ROUND_RETRIES or not _is_transient(failure):
            break
        emit(kind="coordinator", status="retry", detail=failure["error"], cost=cost)
    if failure:
        emit(kind="coordinator", status="failed", detail=failure["error"], cost=cost)
        return {"label": None, **failure, "cost_usd": cost}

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
        "citations": _citation_urls(parsed.get("citations")),
        "cost_usd": cost,
        "value": label,  # so write_cache accepts it as a finding
    }
    write_cache("coordinator", cache_key, result)
    emit(kind="coordinator", status="done", detail=label, cost=cost)
    return result


# Which empty-field outcomes the completion pass is allowed to retry. Every
# one of them says the ATTEMPT fell short, not that the web has no answer. A
# field the cross-examiner contradicted, or one the schema refused, is a
# finding and stays a gap - asking again would only spend money to be told the
# same thing.
RETRYABLE_FIELD_ERRORS = frozenset({
    "no_consensus:no_round_answered",
    "no_consensus:no_item_reached_quorum",
    "no_consensus:below_quorum",
    "no_consensus:tied_answers",
    "no_consensus:no_item_showed_a_formula",
    "no_admissible_overview_round",
    "no_cited_page",
})


def _resolve_name(ref: str, candidates: list[dict]) -> Optional[str]:
    """The admitted local_name a step's reference means, or None."""
    names = [str(one.get("local_name") or "") for one in candidates]
    wanted = ref.casefold()
    for name in names:
        if name.casefold() == wanted:
            return name
    alias = alias_of(wanted, [name.casefold() for name in names])
    if alias:
        return next(name for name in names if name.casefold() == alias)
    wanted_words = name_words({"local_name": ref})
    scored = [(ms.jaccard(wanted_words, name_words(one)), name)
              for one, name in zip(candidates, names)]
    best = max(scored, default=(0.0, None))
    return best[1] if best[0] >= 0.5 else None


def resolve_references(record: dict) -> None:
    """Point every cross-reference at something the record actually carries.

    A step names the inputs, equations and outputs it uses as its own round
    spelled them; the admitted items were spelled by other rounds. A
    reference that matches nothing after exact, alias and name-overlap
    matching is dropped, and an evidence URL no source cites goes with it:
    both blocked approval on the Fama-French record while pointing at
    nothing a reviewer could open.
    """
    targets = {"input_refs": "inputs", "equation_refs": "equations",
               "output_refs": "outputs"}
    for field in ms.ORDERED_FIELDS:
        for item in record.get(field) or []:
            for ref_key, target in targets.items():
                if not isinstance(item.get(ref_key), list):
                    continue
                resolved: list[str] = []
                for ref in item[ref_key]:
                    match = _resolve_name(str(ref), record.get(target) or [])
                    if match and match not in resolved:
                        resolved.append(match)
                item[ref_key] = resolved
    known: set[str] = set()
    for source in record.get("sources") or []:
        known.update(str(value) for value in
                     (source.get("id"), source.get("url"), source.get("uri")) if value)
        known.update(str(url) for url in source.get("cited_urls") or [])
    for field in ms.LIST_FIELDS:
        for item in record.get(field) or []:
            refs = item.get("evidence_refs")
            if isinstance(refs, list):
                kept = [ref for ref in refs if str(ref) in known]
                if kept:
                    item["evidence_refs"] = kept
                else:
                    item.pop("evidence_refs", None)


def gap_reason(field: str, packet: dict) -> str:
    """The sentence a reader sees beside a field research left empty.

    "Not determined" alone cannot tell a reader whether the agent never got to
    the question or asked it repeatedly and found nothing. Those are opposite
    findings - one is a task, the other is evidence of absence - so the record
    says which one it is.
    """
    name = field.replace("_", " ")
    consensus = packet.get("consensus") or {}
    run = consensus.get("rounds_run") or 0
    answered = consensus.get("rounds_answered") or 0
    if packet.get("field_status") == FieldStatus.TEMPORARY_FAILURE.value:
        return (f"Automated research did not complete for the {name}: every "
                f"round failed ({packet.get('failure_reason') or packet.get('error')}). "
                "The field is unresearched, not known to be absent.")
    if consensus and not answered:
        return (f"The AI research agent found no known {name} for this model: "
                f"none of {run} independent web-grounded rounds returned one.")
    if consensus:
        return (f"The AI research agent found no corroborated {name} for this "
                f"model: {answered} of {run} web-grounded rounds proposed one, but "
                "no item was named by enough rounds to be admitted.")
    return (f"The AI research agent did not establish the {name}: "
            f"{packet.get('error') or 'no admissible value was returned'}.")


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
    completion_pass: bool = True,
    session_ceiling: Optional[int] = None,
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
    session_ceiling = (SESSION_CEILING if session_ceiling is None
                       else max(len(ms.RESEARCH_FIELDS), session_ceiling))
    coordinate = coordinator_runner or run_coordinator
    research_one = field_runner or research_field

    # 0. REFUSALS THAT COST NOTHING. A name with no letter or digit in it
    # cannot identify anything, and a field the schema does not know cannot
    # be researched; both used to reach the coordinator and pay for the
    # answer before being ignored.
    query = " ".join(str(model_name or "").split())
    if not any(ch.isalnum() for ch in query):
        emit(kind="run", status="unidentified", detail="empty_model_name")
        return {"status": "unidentified", "model": model_name,
                "error": "empty_model_name", "cost_usd": 0.0}
    if fields is not None:
        unknown = sorted(set(str(one) for one in fields) - set(ms.RESEARCH_FIELDS))
        if unknown:
            emit(kind="run", status="invalid_fields", detail=", ".join(unknown))
            return {"status": "invalid_fields", "model": model_name,
                    "error": "unknown_fields:" + ",".join(unknown),
                    "unknown_fields": unknown, "cost_usd": 0.0}

    # 1. GRAPH CHECK. The whole point of the graph: you pay for a model once.
    mr.reset_cache()
    # require_identity: a fuzzy card match must never suppress research. The
    # graph check asks "is this exact model already here?", not "is anything in
    # here vaguely like it?".
    existing = mr.get_model(model_name, visibility="any", require_identity=True)
    coordinator: dict = {}
    # A placeholder an upload minted for its pricer has a definition that says
    # only that it is provisional. Filling it in place is right - the pricer
    # resolves to this node by name - but that sentence is a worthless anchor
    # for the field agents and must not survive the research, so the
    # coordinator runs for it too and its definition replaces the sentinel.
    from model_cards import provisional_definition
    provisional = existing is not None and provisional_definition(existing)
    replace_definition = False
    if existing is None or force or provisional:
        # 2. COORDINATOR. Identity only.
        coordinator = await coordinate(model_name, progress=progress)
        if not coordinator.get("label") and provisional:
            # The registered name was not enough for the coordinator. The
            # placeholder is still researched in place, on its old anchor,
            # rather than the run ending with nothing written.
            emit(kind="run", status="coordinator_unidentified",
                 detail=coordinator.get("error") or "model_not_identified")
            coordinator = {"cost_usd": coordinator.get("cost_usd") or 0.0}
        elif not coordinator.get("label"):
            error = coordinator.get("error") or "model_not_identified"
            emit(kind="run", status="unidentified", detail=error)
            # The spend is real even when nothing was written; the audit
            # trail used to lose it.
            mg.append_research_log({
                "action": "research", "queried_model": model_name,
                "status": "unidentified", "error": error,
                "lessons_version": agent_lessons.lessons_version("research"),
                "cost_usd": round(coordinator.get("cost_usd") or 0.0, 4)})
            return {"status": "unidentified", "model": model_name,
                    "error": error,
                    "cost_usd": coordinator.get("cost_usd") or 0.0}
        if not force and not provisional:
            # The graph check above asked about the QUERY. The coordinator has
            # now named the model, and that name may already be in the graph
            # under another spelling - "fama french 3 factor" and "Fama-French
            # three-factor model" are one node. Researching it again paid for
            # every field twice and then overwrote the first record.
            # (A placeholder is researched under its own name on purpose: the
            # coordinator's spelling of the model never redirects the run.)
            existing = mr.get_model(coordinator["label"], visibility="any",
                                    require_identity=True)
            if existing:
                emit(kind="run", status="identified_in_graph", detail=existing["label"])
    if existing and not force:
        open_gaps = [f for f in (existing.get("not_determined") or [])
                     if f in ms.RESEARCH_FIELDS]
        open_gaps += [f for f in ms.RESEARCH_FIELDS if not existing.get(f)
                      and f not in existing.get("not_applicable", [])]
        open_gaps += [f for f, meta in existing.get("field_status", {}).items()
                      if meta.get("status") in ("partial", "conflicted") and f in ms.RESEARCH_FIELDS]
        worklist = sorted(set(fields) & set(ms.RESEARCH_FIELDS)) if fields else sorted(set(open_gaps))
        replace_definition = provisional and bool(coordinator.get("definition"))
        if not worklist and not replace_definition:
            emit(kind="run", status="from_graph", detail=existing["label"])
            # The guarantee, made checkable: a complete node costs nothing
            # and spawns nothing on every subsequent query.
            return {"status": "from_graph", "model": existing["label"],
                    "model_uri": existing["uri"], "fields_researched": [],
                    "cost_usd": coordinator.get("cost_usd") or 0.0,
                    "agents_spawned": 0, "record": existing}
        label = existing["label"]
        if replace_definition:
            # The node keeps its name and identity; only the sentence that
            # said it was provisional goes, and the field agents get the
            # coordinator's sketch to anchor on instead of that sentence.
            definition = coordinator["definition"]
            anchor = {"sketch": coordinator.get("sketch") or f"{label} - {definition}",
                      "hints": coordinator.get("field_hints") or {}}
            emit(kind="run", status="definition_replaced", detail=label)
        else:
            definition = existing.get("definition")
            anchor = {"sketch": f"{label} - {definition or ''}"}
        coordinator = {"label": label, "definition": definition,
                       "cost_usd": coordinator.get("cost_usd") or 0.0, "reused": not replace_definition}
    else:
        label = coordinator["label"]
        definition = coordinator.get("definition")
        anchor = {"sketch": coordinator.get("sketch") or label,
                  "hints": coordinator.get("field_hints") or {}}
        worklist = (sorted(set(fields) & set(ms.RESEARCH_FIELDS)) if fields
                    else list(ms.RESEARCH_FIELDS))

    # Schema order put `instruments` first; research order puts the fields a
    # record is read for first, so they are the ones that get the surplus.
    # `sources` stays last: the assembly merges every field's citations into
    # it and relies on running it after the rest.
    worklist = ([name for name in RESEARCH_PRIORITY if name in worklist]
                + [name for name in worklist if name not in RESEARCH_PRIORITY])

    spent = coordinator.get("cost_usd") or 0.0

    # 3. FIELD AGENTS. Run one field at a time by default. A usage-limit error
    # opens the circuit immediately so queued fields never start new sessions.
    emit(kind="run", status="fan_out", detail=f"{len(worklist)} field agents",
         fields=list(worklist))
    budget_exhausted: list[str] = []
    session_limit_aborted: list[str] = []
    deadline_exceeded: list[str] = []
    economised: list[str] = []
    abort_event = asyncio.Event()
    agents_spawned = 0

    # The ledger is what makes "always complete" enforceable rather than
    # aspirational. Dollars are charged after a session runs, so the dollar
    # ceiling could never prevent the exhaustion in the log; sessions are
    # charged before one starts. Fields run at full strength until the reserve
    # is reached and in economy mode after it - fewer rounds, no
    # cross-examination - because a field resolved on three rounds is worth
    # incomparably more to the record than an eighth field never attempted.
    ledger = {"spawned": 0, "ceiling": session_ceiling}
    deadline = started + MODEL_DEADLINE_SECONDS

    # Every field in the worklist is guaranteed an economy allocation. A field
    # may spend more than that only out of the surplus left once that guarantee
    # is reserved for every field behind it, so the field count can grow
    # without the last fields going unattempted. A fixed reserve could not do
    # this: at thirteen fields it let the first six spend the whole ceiling,
    # and `limitations`, `validation_specification` and `sources` were never
    # asked about at all.
    positions = {name: index for index, name in enumerate(worklist)}

    # A weighted fair share, with rollover. The guarantee alone let the first
    # field spend everything above the others' economy floor: `instruments`
    # and `applicability` - first in schema order and the least valuable
    # fields for most models - took ten rounds and a cross-examination each on
    # the Fama-French run, and the eleven fields behind them ran in economy
    # mode, un-cross-examined. Each field now owns a slice of the ceiling in
    # proportion to its weight, plus whatever the fields before it left unspent.
    total_weight = sum(FIELD_WEIGHT.get(name, 1.0) for name in worklist) or 1.0
    cumulative: dict[str, float] = {}
    running = 0.0
    for name in worklist:
        running += FIELD_WEIGHT.get(name, 1.0)
        cumulative[name] = running / total_weight

    def allowance(field: str) -> int:
        unstarted_behind = len(worklist) - positions[field] - 1
        by_guarantee = (session_ceiling - ECONOMY_ROUNDS * unstarted_behind
                        - ledger["spawned"])
        by_share = int(session_ceiling * cumulative[field]) - ledger["spawned"]
        return min(by_guarantee, max(by_share, ECONOMY_ROUNDS))

    async def one_field(field: str) -> tuple[str, dict]:
        nonlocal spent, agents_spawned
        if abort_event.is_set():
            session_limit_aborted.append(field)
            if progress:
                progress({"field": field, "kind": "field", "status": "skipped",
                          "detail": "Claude session limit reached"})
            return field, {"claims": [], "sources": [], "cost_usd": 0.0,
                           "field_status": FieldStatus.TEMPORARY_FAILURE.value,
                           "error": "session_limit_aborted"}
        if time.perf_counter() >= deadline:
            deadline_exceeded.append(field)
            if progress:
                progress({"field": field, "kind": "field", "status": "skipped",
                          "detail": "run deadline reached"})
            return field, {"claims": [], "sources": [], "cost_usd": 0.0,
                           "field_status": FieldStatus.TEMPORARY_FAILURE.value,
                           "error": "run_deadline_exceeded"}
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
        budget = allowance(field)
        # Cap this field at its allowance rather than at the run ceiling:
        # `take_session` is the only thing that can stop a field mid-flight,
        # and it reads the ledger.
        ledger["ceiling"] = ledger["spawned"] + max(1, budget)
        thrifty = budget <= ECONOMY_ROUNDS
        if thrifty:
            economised.append(field)
            if progress:
                progress({"field": field, "kind": "field", "status": "running",
                          "detail": "economy mode - session reserve reached"})
        # The allowance has to cover the cross-examination too, or the rounds
        # consume it and the verification that makes them worth anything is
        # refused at the ledger. One session is held back for it.
        reserve = 0 if thrifty or not cross_examine_value else 1
        field_rounds = rounds if rounds is not None else (
            ECONOMY_ROUNDS if thrifty
            else max(ECONOMY_ROUNDS, min(ROUNDS, budget - reserve)))
        try:
            field_kwargs = {
                "rounds": field_rounds, "quorum": quorum,
                "cross_examine_value": cross_examine_value,
                "anchor": anchor, "progress": progress,
            }
            if field_runner is None:
                field_kwargs["abort_event"] = abort_event
                field_kwargs["economy"] = thrifty
                field_kwargs["session_ledger"] = ledger
            if cross_examine_rounds is not None:
                field_kwargs["cross_examine_rounds"] = cross_examine_rounds
            agents_spawned += 1
            packet = await research_one(label, field, **field_kwargs)
        except Exception as exc:  # noqa: BLE001 - isolation is the point
            if progress:
                progress({"field": field, "kind": "field", "status": "error",
                          "detail": type(exc).__name__})
            packet = {"claims": [], "sources": [], "cost_usd": 0.0,
                      "field_status": FieldStatus.TEMPORARY_FAILURE.value,
                      "error": f"field_agent_failed:{type(exc).__name__}",
                      "detail": str(exc)[:600]}
        finally:
            # The per-field cap is lifted again so the completion pass sees
            # the run ceiling it was written against, not one field's share.
            ledger["ceiling"] = session_ceiling
        if _is_session_limit(packet) or (packet.get("cross_examination") or {}).get(
                "session_limit_reached"):
            abort_event.set()
        spent += packet.get("cost_usd") or 0.0
        return field, packet

    packets = {}
    for field in worklist:
        name, packet = await one_field(field)
        packets[name] = packet

    # 3b. THE COMPLETION PASS. A field that ended empty for a reason the run
    # might survive - a transient agent failure, a quorum the rounds just
    # missed - gets one cheap, focused retry before it is written off. This is
    # the difference between "the web does not settle this" and "our first
    # attempt did not settle this", and only the first deserves to reach a
    # reviewer as a gap. Fields the run itself refused - budget, deadline,
    # session limit - are left alone: retrying inside a run that has already
    # run out is theatre, and `refine` exists to pick them up later.
    if field_runner is None and completion_pass:
        for field in worklist:
            packet = packets[field]
            if packet.get("claims") or not packet.get("error"):
                continue
            error = str(packet.get("error") or "")
            if not (error in RETRYABLE_FIELD_ERRORS
                    or error.startswith("field_agent_failed:")):
                continue
            if (abort_event.is_set() or spent >= ceiling
                    or time.perf_counter() >= deadline
                    or ledger["spawned"] >= session_ceiling):
                continue
            emit(kind="field", field=field, status="running",
                 detail="completion pass")
            agents_spawned += 1
            try:
                retry = await research_field(
                    label, field, rounds=ECONOMY_ROUNDS, anchor=anchor,
                    progress=progress, abort_event=abort_event,
                    cross_examine_value=False, salvage=True,
                    session_ledger=ledger)
            except Exception:  # noqa: BLE001 - a retry may not kill the run
                continue
            spent += retry.get("cost_usd") or 0.0
            if retry.get("claims"):
                retry["completion_pass"] = True
                packets[field] = retry

    # 4. ASSEMBLY. Deterministic. No LLM past this line.
    record: dict[str, Any] = {"label": label, "definition": definition,
                              "drafted_by": f"model_research/{AIO_MODEL}"}
    if existing:
        # pricing_links: a refine rewrites the card, and must not silently
        # sever the reviewer's link between this model and its pricer.
        for key in ("card_id", "model_uri", "schema_version", "revision", "field_status", "proposals",
                    "pricing_links"):
            if key in existing: record[key] = copy.deepcopy(existing[key])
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

    resolved, gaps = [], []
    for field in worklist:
        packet = packets[field]
        if (packet.get("not_applicable")
                and packet.get("field_status") == FieldStatus.NOT_APPLICABLE.value):
            # A cited verdict that the field does not exist for this model.
            # It is written as the gap kind that passes approval, with the
            # evidence and the reason beside it - never as a value, and never
            # over a field a human has already settled.
            human = (existing or {}).get("field_provenance", {}).get(field, {})
            if human.get("method") == "human":
                # Under `force` the record starts empty, so the human value
                # and its stamp are put back rather than merely left alone.
                record[field] = existing.get(field) or []
                record["field_provenance"][field] = dict(human)
                if field in (existing.get("not_applicable") or ()):
                    record["not_applicable"] = sorted(set(record["not_applicable"]) | {field})
                continue
            consensus = packet.get("consensus") or {}
            _merge_sources(packet.get("sources") or [])
            record[field] = []
            record["not_applicable"] = sorted(set(record["not_applicable"]) | {field})
            record["not_determined"] = [f for f in record["not_determined"] if f != field]
            record["field_provenance"][field] = {
                "method": "agent",
                "reason": packet.get("reason") or gap_reason(field, packet),
                "agreement": consensus.get("agreement"),
                "rounds_run": consensus.get("rounds_run"),
                "confidence": consensus.get("confidence", "high"),
                "consensus_tier": "not_applicable",
                "salvaged": False,
                "evidence_refs": [
                    source.get("id") or source.get("url")
                    for source in packet.get("sources") or []
                    if source.get("id") or source.get("url")
                ],
                "diagnostics": {
                    "rounds_requested": consensus.get("rounds_requested"),
                    "rounds_completed": consensus.get("rounds_completed"),
                    "rounds_answered": consensus.get("rounds_answered"),
                    "quorum": consensus.get("quorum"),
                    "agreement": consensus.get("agreement"),
                    "consensus_tier": "not_applicable",
                },
            }
            if "field_status" in record:
                record["field_status"][field] = {
                    "status": "not_applicable",
                    "reason": record["field_provenance"][field]["reason"]}
            resolved.append(field)
            continue
        admitted = ms.admit_packet(packet, field)
        if not admitted["ok"]:
            gaps.append(field)
            continue
        if (existing and existing.get(field)
                and existing.get("field_provenance", {}).get(field, {}).get("method") == "human"):
            if admitted["value"] != existing.get(field):
                record.setdefault("proposals", []).append({"field": field, "value": admitted["value"],
                    "sources": admitted["sources"], "reason": "Conflicts with human-maintained field; review required"})
            record[field] = existing[field]
            # The stamp travels with the value: under `force` the provenance
            # started empty, and a field kept without its "human" method is
            # a field the next run may overwrite.
            record["field_provenance"][field] = dict(existing["field_provenance"][field])
            continue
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
            # How strongly this value is held, and on what basis. A salvaged
            # value is admitted, but it is never recorded as if the rounds had
            # agreed on it: a reviewer sorting by confidence must be able to
            # find every value the ladder caught on the way down.
            "confidence": consensus.get("confidence", "high"),
            "consensus_tier": consensus.get("tier", consensus.get("reason")),
            "salvaged": bool(consensus.get("salvaged")),
            "strict_reason": consensus.get("strict_reason"),
            "completion_pass": bool(packet.get("completion_pass")),
            "verdict": (packet.get("cross_examination") or {}).get("verdict"),
            "cross_examination_status": packet.get("cross_examination_status"),
            "items": packet.get("item_reviews") or [],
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
                "rounds_requested": consensus.get("rounds_requested",
                                                   consensus.get("rounds_run")),
                "rounds_completed": consensus.get("rounds_completed",
                                                   consensus.get("rounds_run")),
                "rounds_answered": consensus.get("rounds_answered"),
                "quorum": consensus.get("quorum"),
                "agreement": consensus.get("agreement"),
                "confidence": consensus.get("confidence", "high"),
                "consensus_tier": consensus.get("tier", consensus.get("reason")),
                "salvaged": bool(consensus.get("salvaged")),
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
                "item_evidence": packet.get("item_reviews") or [],
                "cross_examination_status": packet.get(
                    "cross_examination_status"),
                "cross_examination_calls": (packet.get("cross_examination") or {}).get(
                    "calls_completed"),
                "cross_examination_cost_usd": (packet.get("cross_examination") or {}).get(
                    "cost_usd", 0.0),
                "error": packet.get("error"),
            },
        }
        resolved.append(field)
        if "field_status" in record:
            record["field_status"][field] = {"status": "complete", "reason": ""}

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
    for field in record["not_determined"]:
        if field in packets and (record["field_provenance"].get(field) or {}).get("method") != "human":
            consensus = packets[field].get("consensus") or {}
            record["field_provenance"][field] = {
                "method": "agent", "reason": gap_reason(field, packets[field]),
                "agreement": consensus.get("agreement"),
                "rounds_run": consensus.get("rounds_run")}

    resolve_references(record)
    written = mg.write_record(record)
    mr.reset_cache()
    mg.append_research_log({
        "action": "research", "queried_model": model_name, "model": label,
        "model_uri": written["model_uri"], "review_status": written["review_status"],
        "fields_researched": resolved, "gaps": record["not_determined"],
        "definition_replaced": replace_definition,
        "budget_exhausted": budget_exhausted,
        "session_limit_aborted": session_limit_aborted,
        "deadline_exceeded": deadline_exceeded,
        "economised": economised,
        "sessions_used": ledger["spawned"], "session_ceiling": session_ceiling,
        "confidence": {
            field: record["field_provenance"].get(field, {}).get("confidence")
            for field in resolved
        },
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
        "lessons_version": agent_lessons.lessons_version("research"),
    })
    emit(kind="run", status="written", detail=written["review_status"],
         cost=spent, fields=resolved, gaps=record["not_determined"])
    return {
        "status": "researched", "model": label, "model_uri": written["model_uri"],
        "review_status": written["review_status"], "fields_researched": resolved,
        "definition_replaced": replace_definition,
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
        "session_limit_aborted": session_limit_aborted,
        "deadline_exceeded": deadline_exceeded,
        "economised": economised,
        "agents_spawned": agents_spawned,
        "sessions_used": ledger["spawned"], "session_ceiling": session_ceiling,
        "confidence": {
            field: record["field_provenance"].get(field, {}).get("confidence")
            for field in resolved
        },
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
                "unsupported": "GAP", "uncertain": "??", "partial": "ok?",
                "rejected": "GAP", "retry": "rty"}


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
    research.add_argument("--session-ceiling", type=int, default=None,
                          help="hard cap on agent sessions for this model; "
                               "fields past the reserve run in economy mode "
                               "rather than being skipped")
    research.add_argument("--no-completion-pass", action="store_true",
                          help="do not retry fields whose first attempt failed")
    research.add_argument("--progress-json", action="store_true")

    refine_cmd = sub.add_parser("refine", help="repair declared gaps")
    refine_cmd.add_argument("model")
    refine_cmd.add_argument("--field", default=None)
    refine_cmd.add_argument("--rounds", type=int, default=None)
    refine_cmd.add_argument("--quorum", type=int, default=None)
    refine_cmd.add_argument("--cross-exam-rounds", type=int, default=None)
    refine_cmd.add_argument("--budget", type=float, default=None)
    refine_cmd.add_argument("--session-ceiling", type=int, default=None)
    refine_cmd.add_argument("--no-completion-pass", action="store_true")
    refine_cmd.add_argument("--progress-json", action="store_true")

    batch_cmd = sub.add_parser("batch", help="research several models in order")
    batch_cmd.add_argument("--models", type=Path, required=True,
                           help="file with one model name per line")
    batch_cmd.add_argument("--budget", type=float, default=None,
                           help="per-model ceiling in USD")
    batch_cmd.add_argument("--session-ceiling", type=int, default=None,
                           help="per-model ceiling on agent sessions")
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
                                    session_ceiling=args.session_ceiling,
                                    progress=report))
        print(json.dumps(results, indent=2, default=str))
        raise SystemExit(0 if all(r.get("status") == "researched" for r in results) else 1)

    if args.command == "refine":
        result = asyncio.run(refine(
            args.model, field=args.field, rounds=args.rounds,
            quorum=args.quorum, cross_examine_rounds=args.cross_exam_rounds,
            budget=args.budget, session_ceiling=args.session_ceiling,
            completion_pass=not args.no_completion_pass, progress=report))
    else:
        result = asyncio.run(research_model(
            args.model, fields=args.fields, rounds=args.rounds, quorum=args.quorum,
            cross_examine_rounds=args.cross_exam_rounds,
            budget=args.budget, force=args.force,
            cross_examine_value=not args.no_cross_examine,
            session_ceiling=args.session_ceiling,
            completion_pass=not args.no_completion_pass,
            progress=report))

    print(json.dumps(result, indent=2, default=str))
    raise SystemExit(0 if result.get("status") in ("researched", "from_graph") else 1)


if __name__ == "__main__":
    main()
