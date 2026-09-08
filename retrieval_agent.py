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

import sys

# Windows' default console codepage (cp1252) can't display every character
# Claude might write - e.g. an em dash. Without this, printing that
# character crashes or (as you may have just seen) silently mangles into a
# "�" placeholder. This is a console-display quirk, not a bug in the
# text itself - reconfigure stdout to UTF-8 so it renders correctly.
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import anyio
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    create_sdk_mcp_server,
    query,
    tool,
)

import context_metrics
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
    "fact comes back as a readable statement tagged with: whether it was asserted or entailed by "
    "the reasoner, which graph it came from, its evidence URI where one exists, and a relevance "
    "score. It returns APPROVED content only - an unapproved draft is never included, though the "
    "packet will tell you a draft exists. If it reports NO CANONICAL CONTEXT, call "
    "research_quant_model. Never invent a URI: only use URIs this tool printed.",
    {"query": str, "max_tokens": int},
)
async def _retrieve_context(args):
    packet = context_retriever.retrieve_context(
        args["query"], max_tokens=int(args.get("max_tokens") or 4000))
    context_metrics.append_metrics(packet.metrics)
    return {"content": [{"type": "text", "text": packet.text}]}


@tool(
    "expand_node",
    "Drill into ONE node by URI, after retrieve_context has shown it to you. Pass the exact URI "
    "from a packet's `uri=` field. Optionally pass `predicates` as a comma-separated list "
    "(e.g. 'hasAssumption,hasLimitation') to restrict what is expanded. Pass mode='explain' to "
    "ask WHY a node was classified the way it was - that returns the asserted-versus-entailed "
    "type breakdown together with the specific OWL-RL axiom responsible, which ordinary "
    "traversal deliberately hides. Costs budget: only expand what you actually need.",
    {"uri": str, "predicates": str, "max_tokens": int, "mode": str},
)
async def _expand_node(args):
    predicates = [p for p in (args.get("predicates") or "").split(",") if p.strip()]
    packet = context_retriever.expand_node(
        args["uri"], predicates or None,
        max_tokens=int(args.get("max_tokens") or 2000),
        mode=(args.get("mode") or "expand"))
    context_metrics.append_metrics(packet.metrics)
    return {"content": [{"type": "text", "text": packet.text}]}


@tool(
    "get_evidence",
    "Fetch the citation behind a claim: pass the exact URI from a fact's `evidence=` field. "
    "Returns the source's title, full bibliographic citation, the specific claim it supports, "
    "its URL, and when it was retrieved. Use this whenever the user asks who said something, "
    "where a claim comes from, or how well-supported it is.",
    {"evidence_uri": str, "max_tokens": int},
)
async def _get_evidence(args):
    packet = context_retriever.get_evidence(
        args["evidence_uri"], max_tokens=int(args.get("max_tokens") or 2000))
    context_metrics.append_metrics(packet.metrics)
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
    version="1.0.0",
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
SYSTEM_PROMPT = """You are a context-engineering retrieval agent. Retrieval is PROGRESSIVE: start broad, \
then drill down only where you need to, because every call spends a token budget that is reported after \
the run. Route like this:
  - ALWAYS start with retrieve_context. It searches the FIBO product/convention graph and the APPROVED \
quant-model graph together and returns a budgeted packet of readable facts, each tagged asserted-or-entailed, \
with its graph source and evidence URI. Do not answer a product or model question from your own training \
knowledge instead - this project's graph is the auditable source of truth here, not general consensus.
  - If a fact is not detailed enough, call expand_node with the exact URI printed in its `uri=` field. \
Never invent or guess a URI. To ask WHY something was classified a given way, call expand_node with \
mode='explain'.
  - For "who published this" / "what source backs that", call get_evidence with the URI from a fact's \
`evidence=` field.
  - If retrieve_context reports NO CANONICAL CONTEXT, or reports only that an unapproved draft exists, \
call research_quant_model. If it says the term may simply be unrelated, say so rather than researching.
  - A request for an actual numeric price is OUT OF SCOPE in this phase. Do not calculate, estimate, or \
call a pricing implementation. Explain that this agent currently provides model/product context only.
  - Anything else current-events/general -> WebSearch.

In your final answer, label every substantive claim with exactly one of these five tags, inline, so the \
reader always knows why they should believe it:
  [FIBO fact] - a fact whose packet line says graph_source `fibo`, whether asserted or OWL-RL entailed.
  [Quant-model metadata] - structural facts from an APPROVED quant-model record (family, inputs, \
outputs, review status).
  [Source-backed claim] - a specific claim traceable to a cited qf:Evidence record (name the source).
  [OWL-RL entailment] - a classification derived by the reasoner, not asserted directly - say which \
axiom/fact combination produced it when the tool told you.
  [Local teaching policy] - an added, non-FIBO, non-universal mapping (e.g. exercise-style -> pricing \
model).
Do not claim to have executed a numerical model or produced a price. This agent currently returns context, \
metadata, source-backed claims, and OWL-RL classifications only.
If research_quant_model returns a draft/NeedsReview record, or a packet reports that an unapproved draft \
exists, make it unmistakable that it is NOT an approved canonical fact."""

ALL_TOOL_INSTANCES = {
    "fibo": FIBO_MCP_SERVER,
    "quant_model": QUANT_MODEL_MCP_SERVER,
    "context": CONTEXT_MCP_SERVER,
}


async def run_retrieval(question: str) -> None:
    options = ClaudeAgentOptions(
        model="claude-sonnet-5",
        system_prompt=SYSTEM_PROMPT,
        # Only WebSearch is loaded from the built-in menu...
        tools=BUILT_IN_TOOLS,
        # ...our custom tools are wired in here...
        mcp_servers=ALL_TOOL_INSTANCES,
        # ...and all of them are pre-approved.
        allowed_tools=ALLOWED_TOOLS,
        # A tool-using turn is really "Claude asks to search/look up, gets
        # results, then answers" - at least two turns, and a
        # query_quant_model miss followed by a research_quant_model call
        # followed by an answer is three. Cap it so a confused run can't
        # keep going forever.
        # retrieve -> expand/get_evidence -> possibly research -> answer is
        # 4-5 tool turns before the final message, so 6 was too tight for the
        # progressive flow.
        max_turns=8,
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
    tool_calls = 0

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
                    print(f"[claude says]\n{block.text}\n")
                elif isinstance(block, ToolUseBlock):
                    tool_calls += 1
                    print(f"[claude calls a tool] {block.name}({block.input})\n")

        elif isinstance(message, ResultMessage):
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
    anyio.run(run_retrieval, question)


if __name__ == "__main__":
    main()
