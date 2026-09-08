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

Run it:
    python retrieval_agent.py "Is a swap with one fixed leg and one floating leg a fixed-float interest rate swap?"
    python retrieval_agent.py "What exercise style does our Acme equity call option have, even though I never said, and how does that affect pricing?"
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

import fibo_ontology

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

# allowed_tools pre-approves both the built-in tool and our custom MCP
# tool so the SDK never pauses mid-run waiting for a human to click
# "allow" - there is no human in this loop. The MCP tool's qualified name
# is mcp__<mcp_servers key>__<tool name>, i.e. mcp__fibo__query_fibo_ontology.
ALLOWED_TOOLS = BUILT_IN_TOOLS + ["mcp__fibo__query_fibo_ontology"]


async def run_retrieval(question: str) -> None:
    options = ClaudeAgentOptions(
        model="claude-sonnet-5",
        # Only WebSearch is loaded from the built-in menu...
        tools=BUILT_IN_TOOLS,
        # ...our custom tool is wired in here...
        mcp_servers={"fibo": FIBO_MCP_SERVER},
        # ...and both are pre-approved.
        allowed_tools=ALLOWED_TOOLS,
        # A tool-using turn is really "Claude asks to search/look up, gets
        # results, then answers" - at least two turns. Cap it so a
        # confused run can't keep going forever.
        max_turns=4,
        # Stop rather than keep spending once this one run would cost more
        # than 10 cents.
        max_budget_usd=0.10,
    )

    print(f"\nasking Claude: {question!r}\n")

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
                    print(f"[claude calls a tool] {block.name}({block.input})\n")

        elif isinstance(message, ResultMessage):
            # The last item on the stream - not part of the conversation,
            # just metadata about the run that just finished.
            print(
                f"[run finished] {message.num_turns} turn(s), "
                f"${message.total_cost_usd:.4f}"
            )


def main() -> None:
    question = " ".join(sys.argv[1:]) or input(
        "Ask something (I can search the web or query the FIBO ontology): "
    )
    anyio.run(run_retrieval, question)


if __name__ == "__main__":
    main()
