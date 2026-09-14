"""
retrieval_agent.py - Lesson 1: your first Claude agent. Lesson 2: give it
a domain-specific tool backed by a real ontology.

A "Claude agent" here means a Python program that hands a prompt to Claude
through the Claude Agent SDK, lets Claude optionally call tools while it
reasons, and gets back a live stream of typed messages describing exactly
what happened - not just a final string. Lesson 1 built the simplest
useful version: a retrieval agent that can search the web. It prints
every message as it arrives so you can watch the mechanics instead of
only seeing the answer.

Lesson 2 adds a second tool, query_fibo_ontology, backed by
fibo_ontology.py - a trimmed, MIT-licensed TEACHING PROFILE excerpt of the
real FIBO (Financial Industry Business Ontology,
github.com/edmcouncil/fibo, tag master_2026Q2) covering interest rate
swaps and option exercise conventions, reasoned over with rdflib + owlrl
(real OWL-RL entailment, not string matching or a hand-coded lookup
table). This is a teaching profile, not a production canonical graph - it
intentionally omits real FIBO superclass relationships, external Commons
dependencies, and parts of the original class definitions; see
fibo_ontology.ttl's header for exactly what and why.

It answers two kinds of question straight from FIBO's own class
definitions, and shows its work - an explicit Asserted:/Entailed:/Reason:
breakdown, not just a final answer:

  - swap classification: given a swap's legs, FIBO's own
    owl:equivalentClass definition of FixedFloatInterestRateSwap decides
    whether it's a fixed-float interest rate swap.
  - option exercise style: is this a European or American option, per
    FIBO's real ExerciseConvention individuals - including a real modeling
    trap: FIBO's EquityOption class forces American exercise via a hard
    owl:hasValue restriction, so an equity call option typed only as
    EquityOption (no exercise style stated at all) still comes back
    American, entailed rather than asserted.

FIBO does not model Black-Scholes as an executable technique anywhere.
Its one mention of "Black-Scholes" in the entire ontology is a
plain-English explanatoryNote - descriptive, not executable, no formula,
no typed inputs - on MD/DerivativesTemporal/ETOptionsTemporal.rdf's
OptionTheoreticalValue class: "The pricing model, such as the
Black-Scholes model, takes into account current values such as implied
volatility, the price of the underlying, the strike price, and time to
expiration..." The tool's European->Black-Scholes-Merton /
American->binomial-tree mapping is a small, explicitly-labeled LOCAL
TEACHING POLICY (qf: namespace) layered on top of FIBO's real (but
otherwise unpopulated) PricingModel class - European exercise is a
necessary prerequisite for Black-Scholes-Merton, not a sufficient one by
itself, and this mapping is not something FIBO itself asserts. The tool's
output keeps FIBO's real classification and this added policy in visibly
separate sections so the boundary is never blurred.

Lesson 3 adds a companion, deliberately SEPARATE knowledge graph -
quant_model_ontology.ttl/quant_model_drafts.ttl, built and queried by
quant_model_graph.py/quant_model_agent.py - describing pricing/risk
MODELS themselves (Black-Scholes-Merton, the binomial tree, Heston, SABR,
Monte Carlo option pricing): their equations, assumptions, inputs,
outputs, calibration parameters, sources, and Python implementation
links. This is a project-specific ontology, not an industry standard,
and it is not FIBO - see quant_model_ontology.ttl's header for the full
boundary explanation. Three more tools:

  - query_quant_model: looks up the APPROVED quant-model graph only
    (currently just Black-Scholes-Merton - see quant_model_ontology.ttl's
    header for why the other four are deliberately still drafts).
  - research_quant_model: the "background research trigger" - if
    query_quant_model finds nothing, this checks quant_model_drafts.ttl
    for an existing NeedsReview record, or drafts and validates a new one
    from a reviewed evidence file (never a live web search result treated
    as ground truth without going through the same SHACL/provenance
    validation gate), and answers from that - always labeled NOT
    approved. See quant_model_agent.py's module docstring.
  - Numerical pricing is intentionally NOT exposed as an agent tool yet.
    quant_model_impl/black_scholes.py is retained as a future implementation
    boundary, but this phase is context retrieval only: no price is computed
    by the retrieval agent.

The system prompt below tells Claude which tool answers which kind of
question, and requires every claim in its final answer to be labeled as
one of: FIBO fact, Quant-model metadata, Source-backed claim, OWL-RL
entailment, or Local teaching policy - so the five kinds of "why should I believe this" never blur together the way a
plain chatbot answer would.

Run it:
    python retrieval_agent.py "Is a swap with one fixed leg and one floating leg a fixed-float interest rate swap?"
    python retrieval_agent.py "What exercise style does our Acme equity call option have, even though I never said, and how does that affect pricing?"
    python retrieval_agent.py "What assumptions does Black-Scholes-Merton make, and does it support American early exercise?"
    python retrieval_agent.py "What is the Heston model and how does it relate to Black-Scholes?"
    python retrieval_agent.py "What assumptions does Black-Scholes-Merton make?"
or with no argument, and it will ask you interactively:
    python retrieval_agent.py

Requires the Claude Agent SDK to be authenticated on this machine - the
same login Claude Code itself uses. There is no separate API key to
configure.
"""

import os
import re
import sys

# Windows' default console codepage (cp1252) can't display every character
# Claude might write - e.g. an em dash. Without this, printing that
# character crashes or (as you may have just seen) silently mangles into a
# "�" placeholder. This is a console-display quirk, not a bug in the
# text itself - reconfigure stdout to UTF-8 so it renders correctly.
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _configure_utf8_stdio() -> None:
    """Keep Windows' console code page and Python's three streams aligned."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleCP(65001)
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except (AttributeError, OSError):
            pass
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _repair_common_utf8_mojibake(text: str) -> str:
    """Repair one or two UTF-8-as-cp1252 passes; leave clean text unchanged."""
    repaired = text
    for _ in range(2):
        if not any(marker in repaired for marker in
                   ("Ã", "Â", "â€", "âˆ", "Ï", "ï¿½")):
            break
        try:
            decoded = repaired.encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            break
        if decoded == repaired:
            break
        repaired = decoded
    return repaired


_AUTHORITY_TAGS = (
    "[FIBO fact]",
    "[Quant-model metadata]",
    "[Source-backed claim]",
    "[OWL-RL entailment]",
    "[Local teaching policy]",
)


def _polish_answer_text(text: str) -> str:
    """Apply presentation-only provenance rules to a completed answer.

    Claude sometimes emits one authority tag on a line above a Markdown list
    even when asked to put it on each bullet, and twice ignored an explicit
    instruction by appending an untagged, repetitive ``Note``.  This function
    does not infer or rewrite claims: it only propagates an already emitted tag
    to the immediately governed list/sentence and removes those forbidden
    untagged trailing notes. That keeps the authority label deterministic
    without paying for another model correction turn.
    """
    repaired = _repair_common_utf8_mojibake(text)
    if not any(tag in repaired for tag in _AUTHORITY_TAGS):
        return repaired

    tag_only = re.compile(
        r"^\s*(" + "|".join(re.escape(tag) for tag in _AUTHORITY_TAGS) + r")\s*$"
    )
    listed = re.compile(r"^(\s*)([-*]|\d+\.)(\s+)(.*)$")
    note = re.compile(r"^\s*(?:\*\s*)?\(?note(?:\s+on\b|\s*:)", re.IGNORECASE)

    output: list[str] = []
    inherited_tag: str | None = None
    skipping_note = False
    for line in repaired.splitlines():
        stripped = line.strip()

        if skipping_note:
            if not stripped:
                skipping_note = False
            continue
        if note.match(stripped) and not any(tag in stripped for tag in _AUTHORITY_TAGS):
            skipping_note = True
            continue

        only = tag_only.match(line)
        if only:
            inherited_tag = only.group(1)
            continue

        if stripped.startswith("#"):
            inherited_tag = None
            output.append(line)
            continue

        explicit = next((tag for tag in _AUTHORITY_TAGS if tag in line), None)
        if explicit:
            inherited_tag = explicit
            output.append(line)
            continue

        item = listed.match(line)
        if item and inherited_tag:
            indent, marker, spacing, body = item.groups()
            output.append(f"{indent}{marker}{spacing}{inherited_tag} {body}")
            continue

        # A short prose lead-in such as "The PDE form:" is a substantive
        # continuation of the preceding tagged claim. Markdown equations and
        # bold subsection labels remain structural continuations.
        if (stripped and inherited_tag and not stripped.startswith(("$$", "```", "**"))):
            output.append(f"{inherited_tag} {line}")
            continue

        output.append(line)

    return "\n".join(output).strip()


_configure_utf8_stdio()

import anyio
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    HookMatcher,
    ResultMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    create_sdk_mcp_server,
    query,
    tool,
)

import context_metrics
import context_answer
import context_retriever
import fibo_ontology
import quant_model_agent
import quant_model_graph
from quant_model_impl.black_scholes import black_scholes_price

# claude_agent_sdk wraps the same engine Claude Code itself runs on, so
# WITHOUT this line an agent built with it can reach for every built-in
# tool Claude Code has - Read, Write, Edit, Bash, Glob, Grep, WebSearch,
# WebFetch. That is almost never what you want in a script running
# unattended, since nobody is watching to approve a Bash command or a file
# edit. Naming exactly the tools you want is what turns "an agent that can
# do anything" into "a retrieval agent". This controls the BUILT-IN tool
# menu only - our custom MCP tool below is a separate channel (wired via
# mcp_servers) and isn't restricted by this list.
BUILT_IN_TOOLS = ["WebSearch"]


@tool(
    "retrieve_context",
    "PRIMARY retrieval tool - start here for almost any question. Searches BOTH the FIBO "
    "product/convention graph and the APPROVED quant-model graph together (hybrid lexical + "
    "semantic search over node cards, fused by reciprocal-rank fusion), then expands one hop "
    "over an allow-listed set of predicates and returns a TOKEN-BUDGETED context packet. Each "
    "line exposes a stable fact_id; its typed provenance, scope and source role remain bound in "
    "the Python grounding ledger. Required child details such as an equation and its form share "
    "a bundle. It returns APPROVED content only - an "
    "unapproved draft is never included, though the "
    "packet will tell you a draft exists. If it reports NO CANONICAL CONTEXT, call "
    "research_quant_model. The packet is sized automatically from the question class - there is "
    "no budget argument to set, and one call returns the whole record. Query with the "
    "subject/model name, not "
    "a copied checklist of field names. Never invent a URI: only use URIs this tool printed.",
    # No max_tokens. The SDK marks every key of a dict-style schema REQUIRED,
    # so an optional-looking budget argument is not optional: a live run that
    # omitted it had the call rejected, retried with max_tokens=4000, and
    # truncated a packet that fits the profile budget with room to spare.
    # context_budget.profile_for() already sizes the packet from the query
    # class, which is a better signal than a guess made before seeing it.
    {"query": str},
)
async def _retrieve_context(args):
    packet = context_retriever.retrieve_context(args["query"])
    context_metrics.append_metrics(packet.metrics)
    context_answer.ANSWER_LEDGER.add_packet(packet)
    return {"content": [{"type": "text", "text": packet.text}]}


@tool(
    "expand_node",
    "Drill into ONE node by URI, after retrieve_context has shown it to you. Pass the exact URI "
    "from a packet's `uri=` or `target_uri=` field. Optionally pass `predicates` as a comma-separated list "
    "using canonical names such as 'hasAssumption,hasLimitation,hasEquation,implementedBy'. "
    "Do not use isDefinedByEquation or isImplementedBy. Pass mode='explain' only when the user "
    "explicitly asks why an inferred classification holds; merely labelling an entailment does "
    "not require expansion. Mode='explain' returns the asserted-versus-entailed type breakdown "
    "together with the specific OWL-RL axiom responsible, which ordinary "
    "traversal deliberately hides. For an implementation target, omit predicates to receive its "
    "type and pythonPath; there is no implementationStatus predicate. Costs budget: only expand "
    "what you actually need.",
    # Spelled out as JSON Schema rather than the dict shorthand: the shorthand
    # marks EVERY key required, which silently contradicted this tool's own
    # "omit predicates" instruction and the same line in SYSTEM_PROMPT.
    {
        "type": "object",
        "properties": {
            "uri": {
                "type": "string",
                "description": "Exact uri= or target_uri= value copied from a packet.",
            },
            "predicates": {
                "type": "string",
                "description": "Optional comma-separated canonical predicate names. "
                               "Omit to receive the node's own values.",
            },
            "max_tokens": {
                "type": "integer", "minimum": 200, "maximum": 8000,
                "description": "Optional budget for this expansion. Omit for the default.",
            },
            "mode": {
                "type": "string", "enum": ["expand", "explain"],
                "description": "Omit, or 'explain' for the OWL-RL axiom behind an entailment.",
            },
        },
        "required": ["uri"],
        "additionalProperties": False,
    },
)
async def _expand_node(args):
    predicates = [p for p in (args.get("predicates") or "").split(",") if p.strip()]
    packet = context_retriever.expand_node(
        args["uri"], predicates or None,
        max_tokens=int(args.get("max_tokens") or 2000),
        mode=(args.get("mode") or "expand"))
    context_metrics.append_metrics(packet.metrics)
    context_answer.ANSWER_LEDGER.add_packet(packet)
    return {"content": [{"type": "text", "text": packet.text}]}


@tool(
    "get_evidence",
    "Fetch citations behind claims in ONE BATCH. Pass up to six exact URIs copied from facts' "
    "`evidence=` fields in `evidence_uris`; never invent a URI and never call this tool once per "
    "paper. Returns each source's full bibliographic citation and exact supported claim first, "
    "then selectable source metadata whose canonical URL remains bound in the grounding ledger. Use it when the user asks who said "
    "something, where claims come from, or for original/cited papers.",
    {
        "type": "object",
        "properties": {
            "evidence_uris": {
                "type": "array", "items": {"type": "string"},
                "minItems": 1, "maxItems": 6,
                "description": "Exact evidence= URIs copied from retrieve_context.",
            },
            "max_tokens": {
                "type": "integer", "minimum": 200, "maximum": 8000,
                "description": "One shared token budget for the complete evidence batch.",
            },
        },
        "required": ["evidence_uris"],
        "additionalProperties": False,
    },
)
async def _get_evidence(args):
    # Keep the old singular key as a handler-level compatibility path for
    # direct callers; the MCP schema advertises only the efficient batch form.
    evidence_uris = args.get("evidence_uris")
    if not evidence_uris and args.get("evidence_uri"):
        evidence_uris = [args["evidence_uri"]]
    packet = context_retriever.get_evidence(
        evidence_uris or [], max_tokens=int(args.get("max_tokens") or 3000))
    context_metrics.append_metrics(packet.metrics)
    context_answer.ANSWER_LEDGER.add_packet(packet)
    return {"content": [{"type": "text", "text": packet.text}]}


@tool(
    "query_quant_model",
    "Look up quantitative pricing/risk model metadata (definition, model family, inputs, outputs, "
    "equations, assumptions, known limitations, calibration parameters, and authoritative sources) "
    "from the APPROVED quant-model graph ONLY - a project-specific ontology (quant_model_ontology.ttl), "
    "NOT an industry standard and NOT FIBO. Use it for questions about what a pricing/risk model "
    "assumes, what it does or does not support (e.g. early exercise), what its defining equation is, "
    "or which sources document it. It returns nothing (None) for a model that exists only as an "
    "unapproved draft or does not exist yet at all - if that happens, call research_quant_model "
    "instead of saying the model is undocumented. It never computes a number - for an actual price, "
    "use only the context and research tools exposed by this agent.",
    {"query": str},
)
async def _query_quant_model(args):
    desc = quant_model_graph.query_model(args["query"])
    if desc is None:
        return {"content": [{"type": "text", "text": (
            f"No APPROVED quant-model record matches {args['query']!r}. This does not necessarily mean "
            "it is undocumented - it may exist only as an unapproved draft, or not have been researched "
            "yet. Call research_quant_model with the same query before telling the user it doesn't exist."
        )}]}
    return {"content": [{"type": "text", "text": quant_model_graph.format_model_answer(desc)}]}


@tool(
    "research_quant_model",
    "The background-research trigger for a quantitative model NOT found by query_quant_model. First "
    "checks whether the model already exists as an unapproved draft (quant_model_drafts.ttl); if not, "
    "drafts a new evidence-backed record from a reviewed source file and validates it (SHACL + "
    "provenance checks) before answering. ALWAYS labels its answer as NOT an approved canonical fact "
    "(NeedsReview/Draft) unless query_quant_model would already have found it approved - never present "
    "a freshly-researched or drafted model as equivalent in authority to an approved one. If no "
    "sufficiently authoritative source can be found, it says the model is not yet documented rather "
    "than inventing equations, assumptions, or citations. Pass the model name or a short research "
    "question in `query`.",
    {"query": str},
)
async def _research_quant_model(args):
    result = await quant_model_agent.research_quant_model(args["query"])
    return {"content": [{"type": "text", "text": quant_model_agent.format_research_answer(result)}]}


@tool(
    "price_black_scholes_option",
    "Deferred numerical capability. This tool is intentionally not exposed by the current context-only agent.",
    {
        "spot": float, "strike": float, "risk_free_rate": float, "volatility": float,
        "time_to_maturity": float, "option_type": str, "dividend_yield": float,
    },
)
async def _price_black_scholes_option(args):
    """Deferred numerical capability; intentionally not registered below."""
    try:
        price = black_scholes_price(
            spot=args["spot"], strike=args["strike"], risk_free_rate=args["risk_free_rate"],
            volatility=args["volatility"], time_to_maturity=args["time_to_maturity"],
            dividend_yield=args.get("dividend_yield", 0.0), option_type=args.get("option_type", "call"),
        )
    except ValueError as exc:
        return {"content": [{"type": "text", "text": f"Could not price this option: {exc}"}]}
    return {"content": [{"type": "text", "text": (
        f"EXECUTED NUMERICAL RESULT (quant_model_impl.black_scholes.black_scholes_price, "
        f"closed-form Black-Scholes-Merton, European exercise only): {price:.6f}"
    )}]}


@tool(
    "query_fibo_ontology",
    "Look up authoritative financial-product definitions in a trimmed TEACHING PROFILE "
    "excerpt of the real FIBO (Financial Industry Business Ontology) covering interest "
    "rate swaps and option exercise conventions, reasoned over with an OWL-RL engine - "
    "not a lookup table. Use it to: (1) classify a swap as a fixed-float interest rate "
    "swap from its legs, per FIBO's own class definitions; (2) determine whether an "
    "option's exercise style is European or American per FIBO's ExerciseConvention - "
    "including equity options, which FIBO's own axioms force to American exercise even "
    "if you don't say so - plus a clearly-separate added note on which pricing method "
    "that implies (Black-Scholes-Merton for European, a binomial tree for American) - "
    "that pricing-method note is a local teaching policy layered on top, NOT something "
    "FIBO itself states or a universal fact; FIBO has no executable notion of "
    "Black-Scholes at all. Every answer shows whether the key fact was asserted directly "
    "or entailed by the reasoner, with which axiom is responsible when entailed. Pass a "
    "short free-text description of the swap or option in `query`.",
    {"query": str},
)
async def _query_fibo_ontology(args):
    result = fibo_ontology.answer(args["query"])
    return {"content": [{"type": "text", "text": fibo_ontology.format_answer(result)}]}


FIBO_MCP_SERVER = create_sdk_mcp_server(
    name="fibo",
    version="1.0.0",
    tools=[_query_fibo_ontology],
)

# Lesson 3's server - deliberately a SEPARATE MCP server from "fibo",
# mirroring the fact that quant_model_ontology.ttl is a deliberately
# separate graph from fibo_ontology.ttl (see that file's header). Nothing
# stops one process from registering two MCP servers; it keeps the two
# domains' tool names/qualification visibly distinct
# (mcp__quant_model__... vs mcp__fibo__...).
QUANT_MODEL_MCP_SERVER = create_sdk_mcp_server(
    name="quant_model",
    version="1.1.0",
    tools=[_research_quant_model],
)

# Lesson 4's server: progressive, token-budgeted retrieval over BOTH graphs.
#
# retrieve_context supersedes query_fibo_ontology and query_quant_model, which
# are still DEFINED above (Lesson 2 walks through query_fibo_ontology's code,
# and context_eval.py's shadow mode compares against that path) but are no
# longer REGISTERED - two overlapping ways to answer the same question just
# makes the routing decision harder for no benefit.
#
# The replacement was gated on measurement, not preference. `python
# context_eval.py shadow` over 53 labelled questions: the old path scored
# recall@5 0.23 with 16/53 passing and a 254ms p95; the new path scores 0.98
# with 52/53 passing and a 17ms p95, and it is the only one of the two that
# emits draft pointers (4/4 versus 0/4).
CONTEXT_MCP_SERVER = create_sdk_mcp_server(
    name="context",
    version="1.2.0",
    tools=[_retrieve_context, _expand_node, _get_evidence],
)

# allowed_tools pre-approves the built-in tool and every custom MCP tool
# so the SDK never pauses mid-run waiting for a human to click "allow" -
# there is no human in this loop. An MCP tool's qualified name is
# mcp__<mcp_servers key>__<tool name>.
ALLOWED_TOOLS = BUILT_IN_TOOLS + [
    "mcp__context__retrieve_context",
    "mcp__context__expand_node",
    "mcp__context__get_evidence",
    "mcp__quant_model__research_quant_model",
]

# Routing + labeling instructions. Which TOOL to call is a judgment the
# model itself makes at runtime from free text - this system prompt is
# what steers that judgment (see retrieval_agent.py's module docstring
# and tests/test_quant_models.py's module docstring for why this specific
# decision is not something a unit test can pin down deterministically).
SYSTEM_PROMPT = """You are a context-engineering retrieval agent. Retrieval is PROGRESSIVE and \
evidence-closed: use only text returned by tools during this run, never remembered facts about a model or \
paper. Route like this:
  - ALWAYS start with retrieve_context. It searches the FIBO product/convention graph and the APPROVED \
quant-model graph together. Every fact line has a stable id; its authority, provenance, scope, predicate, \
and source role remain bound to the typed Python record rather than being repeated in prompt text. Copy a \
fact's id into the final structured response when using it; Python renders the bound record. Search \
with the subject/model name rather than appending the user's \
field checklist. The tool chooses its own budget. Fields named `uri=`, \
`target_uri=`, and `evidence=` are internal tool handles, not answer content; never print them unless the user \
explicitly asks for graph identifiers.
  - If the packet says PACKET STATUS: COMPLETE, answer directly from it. Do not expand a field already \
present. A returned equation name does NOT satisfy a request for its governing equation unless an explicit \
form is also returned: expand the equation's exact target_uri in that case. Otherwise call expand_node only \
when an explicitly requested detail is absent or the user explicitly asks why an inference holds. Use the \
exact URI printed in a `uri=` or `target_uri=` field and canonical predicates such as \
hasEquation or implementedBy. When expanding an implementation target, omit predicates; do not guess a \
status predicate. For a generic implementation-status question, an asserted implementedBy relation plus \
review status is complete; expand only if the user asks for the callable path or implementation-node details. Never \
invent a URI. Merely separating an entailment does not require \
mode='explain'.
  - When bibliographic details are requested, or when you intend to include any source/publication section, \
make at most ONE get_evidence call and put every needed exact \
`evidence=` URI into its evidence_uris array. Never fetch the same evidence URI twice. A citation gives no \
permission to add remembered facts: use only its returned citation and supported-claim lines.
  - If retrieve_context reports NO CANONICAL CONTEXT, or reports only that an unapproved draft exists, \
call research_quant_model at most once for that model in this run. After research_quant_model returns, \
do not call Consensus, WebSearch, or expand_node for the same model. If it returns Draft, NeedsReview, \
or DraftIncomplete, summarize the result as unapproved and stop; do not retry the research call. If it \
says the term may simply be unrelated, say so rather than researching.
  - A request for an actual numeric price is OUT OF SCOPE in this phase. Do not calculate, estimate, or \
call a pricing implementation. Explain that this agent currently provides model/product context only.
  - Anything else current-events/general -> WebSearch.

Authority-label contract:
  - Do not write or infer authority tags. Select fact_ids only. The deterministic renderer reads each \
fact's internal status and graph source and applies exactly one of [FIBO fact], [Quant-model metadata], \
[OWL-RL entailment], [Source-backed claim], or [Local teaching policy].

Final-response contract:
  - Return the configured JSON object, never Markdown or prose: `sections` contains objects with a short \
`title` and an ordered `fact_ids` array. Use only exact id= values returned during this run. The renderer \
copies canonical fact statements, expands every selected bundle, adds scope qualifications and \
machine-detected conflict clarifications, and groups complete Evidence records by its bound source role.
  - For a normal grounded answer set status to {"kind":"none","text":"","source_urls":[]}. Use \
`no_context` only for an unrelated/no-match result, `out_of_scope` for a numerical pricing request, and \
`web` only after WebSearch. Do not put invitations, recaps, notes, or disclaimers in status.text.
  - Do not select hasSource/sourceEvidence facts for presentation unless get_evidence returned that source's \
citation and supported claim. Source-role grouping is deterministic: never encode "original" in a section \
title as a substitute for an evidence record's declared role.

For structural metadata (family, inputs, outputs, calibration parameters, method, exercise convention, \
status), copy the returned labels and values without adding definitions, interpretations, or parenthetical \
glosses. Elaborate only when an exact returned evidence claim supplies that elaboration.

Do not call every qf:hasSource target an "original paper." Use "original" or "introduced" only when the \
returned supported-claim text says the source presents, derives, or introduces the model; list later papers \
in a separate Supporting Evidence section, never inside Original Sources. Cite and summarize each source \
once only; do not repeat the same supported claim in both a field section and the bibliography. If returned \
metadata appears contradictory, select both facts only when the packet's CONSISTENCY CHECK marks them \
`resolution=scoped`; the renderer will qualify each scope. For `resolution=unresolved`, retain both and let \
the renderer state the unresolved tension. Do not add a standalone Note, recap, evidentiary \
summary, or generic capability disclaimer after the last requested section.
Be compact and normally stay below 1,800 output \
tokens unless the user requests more detail.
Do not claim to have executed a numerical model or produced a price. This agent currently returns context, \
metadata, source-backed claims, and OWL-RL classifications only.
If research_quant_model returns a draft/NeedsReview record, or a packet reports that an unapproved draft \
exists, make it unmistakable that it is NOT an approved canonical fact. The research_quant_model tool's \
rendered block is governed output: after it returns, do not paraphrase, supplement, or restate it from your \
own knowledge. End the run without another prose answer."""

ALL_TOOL_INSTANCES = {
    "quant_model": QUANT_MODEL_MCP_SERVER,
    "context": CONTEXT_MCP_SERVER,
}


_RESEARCH_TOOL_NAME = "mcp__quant_model__research_quant_model"

# The structured-output call IS the answer: context_answer renders the final
# Markdown from the fact ids it carries, and any prose Claude writes afterwards
# is discarded unread by the ResultMessage branch below. Left to run, that
# discarded turn was the single largest line item in an approved-record lookup.
_STRUCTURED_OUTPUT_TOOL_NAME = "StructuredOutput"


def _tool_result_text(content) -> str:
    """Extract text from the SDK's string or MCP content-block representation."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if content.get("type") == "text" and content.get("text"):
            return str(content["text"])
        for key in ("content", "result", "tool_response"):
            if key in content:
                rendered = _tool_result_text(content[key])
                if rendered:
                    return rendered
        return ""
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
            parts.append(str(item["text"]))
        elif isinstance(item, TextBlock):
            parts.append(item.text)
    return "\n".join(parts)


def _make_governed_stop_hook(result_holder: dict[str, str]):
    """Stop before Claude generates a redundant restatement of governed output."""
    async def stop_after_research(hook_input, _tool_use_id, _context):
        if hook_input.get("tool_name") != _RESEARCH_TOOL_NAME:
            return {}
        rendered = _tool_result_text(hook_input.get("tool_response"))
        if rendered:
            result_holder["text"] = rendered
        return {
            "continue_": False,
            "stopReason": "The governed research block is the final response.",
        }

    return stop_after_research


def _make_structured_output_stop_hook(payload_holder: dict[str, object]):
    """Stop once the grounded answer has been selected.

    The payload is captured from the tool INPUT - that is where the sections
    and fact ids live - so the console can still render even if ending the run
    early means the SDK does not attach structured_output to the
    ResultMessage. Whichever arrives, render_structured_answer() is the only
    thing that turns it into prose.
    """
    async def stop_after_structured_output(hook_input, _tool_use_id, _context):
        if hook_input.get("tool_name") != _STRUCTURED_OUTPUT_TOOL_NAME:
            return {}
        payload = hook_input.get("tool_input")
        if payload:
            payload_holder["payload"] = payload
        return {
            "continue_": False,
            "stopReason": "The selected facts are the final response.",
        }

    return stop_after_structured_output


async def run_retrieval(question: str) -> None:
    governed_hook_result: dict[str, str] = {}
    structured_hook_result: dict[str, object] = {}
    options = ClaudeAgentOptions(
        model="claude-sonnet-5",
        system_prompt=SYSTEM_PROMPT,
        # Only WebSearch is loaded from the built-in menu...
        tools=BUILT_IN_TOOLS,
        # ...our custom tools are wired in here...
        mcp_servers=ALL_TOOL_INSTANCES,
        # ...and all of them are pre-approved.
        allowed_tools=ALLOWED_TOOLS,
        # research_quant_model already returns a complete, deterministic,
        # authority-labelled answer. Stop after that tool completes so Claude
        # cannot spend thousands of output tokens generating a restatement the
        # console is required to discard.
        hooks={
            "PostToolUse": [
                HookMatcher(
                    matcher=_RESEARCH_TOOL_NAME,
                    hooks=[_make_governed_stop_hook(governed_hook_result)],
                ),
                HookMatcher(
                    matcher=_STRUCTURED_OUTPUT_TOOL_NAME,
                    hooks=[_make_structured_output_stop_hook(structured_hook_result)],
                ),
            ],
        },
        # Tool results arrive as replayed UserMessage/ToolResultBlock objects;
        # this lets the console print the governed research block verbatim and
        # suppress an unvalidated assistant restatement afterwards.
        extra_args={"replay-user-messages": None},
        # Claude selects returned fact ids and section order. Python renders
        # the prose, authority labels, complete bundles, scope qualifications,
        # and source-role headings deterministically from the run ledger.
        output_format=context_answer.ANSWER_OUTPUT_FORMAT,
        # A tool-using turn is really "Claude asks to search/look up, gets
        # results, then answers" - at least two turns, and a
        # query_quant_model miss followed by a research_quant_model call
        # followed by an answer is three. Cap it so a confused run can't
        # keep going forever.
        # Batching evidence means the longest normal path is now retrieve ->
        # one expansion -> one evidence batch -> answer. Six leaves headroom
        # for a comparison while still stopping the retry loop seen live.
        max_turns=6,
        # Stop rather than keep spending once this one run would cost more
        # than 25 cents - research_quant_model's live-agent fallback (see
        # quant_model_agent.py) can itself spend a small budget, so this
        # run's cap is higher than Lesson 1/2's.
        max_budget_usd=0.25,
    )

    print(f"\nasking Claude: {question!r}\n")

    # One run id, stamped onto every retrieval this run makes, so the per-call
    # context metrics can be joined to the run's ACTUAL token usage afterwards.
    run_id = context_metrics.new_run_id()
    context_metrics.set_run_id(run_id)
    context_answer.ANSWER_LEDGER.reset()
    tool_calls = 0
    tool_names_by_id: dict[str, str] = {}
    governed_research_printed = False
    assistant_text_fallback: list[str] = []

    # query() is an async generator: it does not return one answer, it
    # YIELDS a live sequence of messages as Claude reasons. This loop is the
    # entire mechanism - everything else in the SDK is convenience wrapped
    # around this one primitive.
    async for message in query(prompt=question, options=options):

        if isinstance(message, AssistantMessage):
            # One AssistantMessage can hold several content blocks - e.g.
            # "let me look that up" (TextBlock) followed immediately by
            # the actual tool call (ToolUseBlock) in the same message.
            for block in message.content:
                if isinstance(block, TextBlock):
                    if not governed_research_printed:
                        assistant_text_fallback.append(block.text)
                elif isinstance(block, ToolUseBlock):
                    # Any text before a tool call is a routing preamble, not the
                    # final response. Keep only post-tool text as a fallback for
                    # SDK versions that do not return structured_output.
                    assistant_text_fallback.clear()
                    tool_calls += 1
                    tool_names_by_id[block.id] = block.name
                    rendered_input = _repair_common_utf8_mojibake(str(block.input))
                    print(f"[claude calls a tool] {block.name}({rendered_input})\n")

        elif isinstance(message, UserMessage):
            blocks = message.content if isinstance(message.content, list) else []
            for block in blocks:
                if not isinstance(block, ToolResultBlock):
                    continue
                if tool_names_by_id.get(block.tool_use_id) != _RESEARCH_TOOL_NAME:
                    continue
                rendered = _tool_result_text(block.content)
                if rendered:
                    rendered = _repair_common_utf8_mojibake(rendered)
                    print(f"[governed research result]\n{rendered}\n")
                    governed_research_printed = True

        elif isinstance(message, ResultMessage):
            if not governed_research_printed and governed_hook_result.get("text"):
                rendered = _repair_common_utf8_mojibake(governed_hook_result["text"])
                print(f"[governed research result]\n{rendered}\n")
                governed_research_printed = True
            if not governed_research_printed:
                structured = getattr(message, "structured_output", None)
                if structured is None:
                    structured = structured_hook_result.get("payload")
                if structured is not None:
                    rendered_answer = context_answer.render_structured_answer(structured)
                    print(f"[claude says]\n{rendered_answer.text}\n")
                    if rendered_answer.errors:
                        print("[answer validation] " + ", ".join(rendered_answer.errors))
                else:
                    fallback = (
                        getattr(message, "result", None)
                        or (assistant_text_fallback[-1] if assistant_text_fallback else "")
                    )
                    if fallback:
                        print(f"[claude says]\n{_polish_answer_text(fallback)}\n")
            # The last item on the stream - not part of the conversation,
            # just metadata about the run that just finished.
            print(
                f"[run finished] {message.num_turns} turn(s), "
                f"${message.total_cost_usd:.4f}"
            )

            # Retrieval accounting. Every packet this run built printed itself
            # into context_metrics.jsonl as it went; replay this run's rows so
            # the budget picture is visible without opening the file.
            for row in context_metrics.read_metrics():
                if row.get("kind") == "retrieval" and row.get("run_id") == run_id:
                    print("[context] "
                          f"{row['tool']} q={row.get('query_class')} "
                          f"cand={row.get('candidates_after_gate')}/{row.get('candidate_count')} "
                          f"seeds={row.get('seeds_expanded')} hops={row.get('hops_used')} "
                          f"facts={row.get('facts_selected')}/{row.get('facts_considered')} "
                          f"ctx={row.get('retrieval_tokens'):,}/{row.get('max_tokens'):,} tok "
                          f"({row.get('utilization', 0):.0%}) "
                          f"drafts={row.get('drafts_referenced')} "
                          f"trunc={row.get('truncation_reason') or 'none'} "
                          f"{row.get('elapsed_ms', 0):.0f}ms")

            # The run's EXACT token usage - the only exact numbers in this
            # system, since nothing offline can tokenize the way Claude does.
            usage = getattr(message, "usage", None) or {}
            if not isinstance(usage, dict):
                usage = getattr(usage, "__dict__", {}) or {}
            inp = usage.get("input_tokens") or usage.get("inputTokens")
            out = usage.get("output_tokens") or usage.get("outputTokens")
            cache = usage.get("cache_read_input_tokens") or usage.get("cacheReadInputTokens")
            print(context_metrics.format_run_line(
                input_tokens=inp, output_tokens=out, cache_read_tokens=cache,
                tool_calls=tool_calls, num_turns=message.num_turns,
                total_cost_usd=message.total_cost_usd))
            context_metrics.append_run(
                run_id, input_tokens=inp, output_tokens=out, cache_read_tokens=cache,
                tool_calls=tool_calls, num_turns=message.num_turns,
                total_cost_usd=message.total_cost_usd, question=question)


def main() -> None:
    question = " ".join(sys.argv[1:]) or input(
        "Ask something (I can search the web or query the FIBO ontology): "
    )
    question = _repair_common_utf8_mojibake(question)
    anyio.run(run_retrieval, question)


if __name__ == "__main__":
    main()
