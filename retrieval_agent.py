"""Ask about a quantitative model in plain language.

A thin agent over four tools. The tools do the work and return finished,
authority-labelled text; the agent's job is to pick one and pass the answer
through, not to re-summarise it.

    get_model        the complete record for one model. Start here.
    find_models      browse, when the name is not known exactly.
    neighbours       what this model shares with the rest of the graph.
    research_model   build a node for a model the graph does not have yet.

THE ONE RULE
------------
``get_model`` is approved-only by default. A draft can be returned, but only
through ``include_drafts`` and only ever labelled UNAPPROVED DRAFT. The model
driving this agent cannot change that: the tool decides, not the prompt.
"""

from __future__ import annotations

import json
import sys

import anyio
from claude_agent_sdk import (
    AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock, ToolUseBlock,
    create_sdk_mcp_server, query, tool,
)

import model_graph as mg
import model_research as rs
import model_retrieval as mr
from quant_model_impl.black_scholes import black_scholes_price

MODEL = "claude-sonnet-5"
MAX_TURNS = 6
BUDGET_USD = 0.25

SYSTEM_PROMPT = """You answer questions about quantitative finance models using a local
knowledge graph.

HOW TO ANSWER
1. Call get_model first. It returns the COMPLETE record for one model - definition,
   instruments, equations, inputs, outputs, calibration parameters, assumptions,
   limitations and sources - in a single call. You do not need to gather it piece
   by piece.
2. If get_model finds nothing, call find_models to see what is there, or
   research_model to build the record from the web. research_model takes minutes
   and costs money: call it only when the user asked about a model the graph does
   not have.
3. Call neighbours when the question is comparative - which other models price
   this instrument, which share this parameter.

RULES
- The tools return finished, labelled text. Pass it through. Do not re-summarise a
  record into your own words, and never add facts the record does not contain.
- Authority is not yours to assign. If a record says UNAPPROVED DRAFT, say so.
- A declared gap is an answer. "Research could not establish the limitations" is
  correct and useful; inventing plausible limitations is not.
- The qf: vocabulary is local to this repository. It is not any published
  standard, and must never be described as one.
"""


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@tool(
    "get_model",
    "PRIMARY TOOL. The complete record for one model - every field plus its "
    "sources and declared gaps - from one node, in one call. Approved records "
    "only unless include_drafts is true.",
    {"query": str, "include_drafts": bool},
)
async def _get_model(args):
    visibility = "any" if args.get("include_drafts") else "approved_only"
    record = mr.get_model(args["query"], visibility=visibility)
    if record is None:
        hint = ("" if visibility == "any" else
                " (searched APPROVED records only; retry with include_drafts=true "
                "to include unapproved drafts)")
        return {"content": [{"type": "text",
                             "text": f"No model matched {args['query']!r}{hint}."}]}
    return {"content": [{"type": "text", "text": mr.format_model(record)}]}


@tool(
    "find_models",
    "List models whose record matches a description. Use when the exact name is "
    "not known. Returns names and review status, not full records.",
    {"query": str, "include_drafts": bool},
)
async def _find_models(args):
    visibility = "any" if args.get("include_drafts") else "approved_only"
    rows = mr.find_models(args.get("query", ""), visibility=visibility)
    if not rows:
        return {"content": [{"type": "text", "text": "No models matched."}]}
    listing = "\n".join(
        f"  {row['label']}  [{row['partition']}/{row['review_status']}]"
        f"  match {row['score']}" for row in rows[:20])
    return {"content": [{"type": "text", "text": f"Models:\n{listing}"}]}


@tool(
    "neighbours",
    "What one model shares with the rest of the graph: which other models price "
    "the same instruments, and which share the same parameters or quantities.",
    {"query": str},
)
async def _neighbours(args):
    result = mr.neighbors(args["query"], visibility="any")
    if result is None:
        return {"content": [{"type": "text",
                             "text": f"No model matched {args['query']!r}."}]}
    lines = [f"{result['label']} shares:"]
    for node in result["shared_nodes"]:
        others = ", ".join(one["label"] for one in node["also_used_by"])
        lines.append(f"  {node['kind']:<10} {node['label']}"
                     f" -> {others or '(no other model)'}")
    return {"content": [{"type": "text", "text": "\n".join(lines)}]}


@tool(
    "research_model",
    "Build a record for a model the graph does not have, by researching it on "
    "the web. SLOW (minutes) and COSTS MONEY - call only for a model get_model "
    "and find_models could not find. The result is an UNAPPROVED DRAFT.",
    {"query": str},
)
async def _research_model(args):
    result = await rs.research_model(args["query"])
    if result["status"] == "unidentified":
        return {"content": [{"type": "text", "text":
                             f"Could not identify {args['query']!r} as a "
                             f"quantitative model ({result.get('error')})."}]}
    if result["status"] == "from_graph":
        return {"content": [{"type": "text",
                             "text": mr.format_model(result["record"])}]}
    record = mr.get_model(result["model"], visibility="any")
    gaps = (f"\n\nResearch could not establish: {', '.join(result['gaps'])}."
            if result["gaps"] else "")
    return {"content": [{"type": "text", "text":
                         mr.format_model(record) + gaps}]}


@tool(
    "price_black_scholes_option",
    "Compute a European option price with the Black-Scholes formula. This is "
    "real arithmetic in Python, not a value read out of the graph.",
    {"spot": float, "strike": float, "rate": float, "volatility": float,
     "time_to_expiry": float, "option_type": str},
)
async def _price_black_scholes_option(args):
    try:
        price = black_scholes_price(
            spot=args["spot"], strike=args["strike"], rate=args["rate"],
            volatility=args["volatility"], time_to_expiry=args["time_to_expiry"],
            option_type=args.get("option_type", "call"))
    except (ValueError, KeyError, TypeError) as exc:
        return {"content": [{"type": "text", "text": f"Cannot price: {exc}"}]}
    return {"content": [{"type": "text", "text":
                         f"Black-Scholes {args.get('option_type', 'call')} price: "
                         f"{price:.6f}"}]}


MODEL_MCP_SERVER = create_sdk_mcp_server(
    name="models", version="2.0.0",
    tools=[_get_model, _find_models, _neighbours, _research_model,
           _price_black_scholes_option],
)

ALLOWED_TOOLS = [
    "mcp__models__get_model",
    "mcp__models__find_models",
    "mcp__models__neighbours",
    "mcp__models__research_model",
    "mcp__models__price_black_scholes_option",
]


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

async def ask(question: str) -> int:
    options = ClaudeAgentOptions(
        model=MODEL,
        system_prompt=SYSTEM_PROMPT,
        tools=[],
        mcp_servers={"models": MODEL_MCP_SERVER},
        allowed_tools=ALLOWED_TOOLS,
        strict_mcp_config=True,
        max_turns=MAX_TURNS,
        max_budget_usd=BUDGET_USD,
    )
    transport = None
    if rs.WindowsPopenTransport is not None and sys.platform == "win32":
        transport = rs.WindowsPopenTransport(question, options)

    used: list[str] = []
    async for message in query(prompt=question, options=options, transport=transport):
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, TextBlock):
                    print(block.text, end="", flush=True)
                elif isinstance(block, ToolUseBlock):
                    used.append(block.name)
        elif isinstance(message, ResultMessage):
            cost = getattr(message, "total_cost_usd", None)
            print(f"\n\n[tools: {', '.join(used) or 'none'}"
                  + (f" | ${cost:.3f}" if cost else "") + "]")
    return 0


def main() -> None:
    mg.harden_stdio()
    if len(sys.argv) < 2:
        print("usage: python retrieval_agent.py \"<question>\"", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(anyio.run(ask, " ".join(sys.argv[1:])))


if __name__ == "__main__":
    main()
