import re

from claude_agent_sdk import tool

import ontology
from llm import ask_claude_with_tools
from pricing.engine import discover_engines
from quantlib_index import answer as ql_answer, format_answer as ql_format_answer
from utils.json_parser import extract_json

from .base_agent import BaseAgent


def _slugify(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


@tool(
    "search_quantlib_api",
    "Look up the QuantLib instrument, pricing engine(s) and model(s) relevant to a "
    "product description. Returns constructor signatures, verified engine/instrument "
    "pairings, and known caveats (e.g. dual-curve discounting, normal vs lognormal "
    "vol). Use this to ground your choice in QuantLib's actual API before selecting "
    "an engine below.",
    {"query": str},
)
async def _search_quantlib_api(args):
    text = ql_format_answer(ql_answer(args["query"]))
    return {"content": [{"type": "text", "text": text}]}


@tool(
    "search_engine_ontology",
    "Look up engine-selection knowledge for a product characteristic (e.g. \"FX "
    "option\", \"Bermudan swaption\", \"corporate bond\") in the RDF/OWL engine "
    "ontology: whether it's a textbook-exact EQUIVALENCE to an already-wired "
    "engine (with the exact input relabeling), or a BOUNDARY a wired engine "
    "cannot honestly cross (with the real QuantLib engine it needs instead). "
    "Use this before concluding nothing applies.",
    {"query": str},
)
async def _search_engine_ontology(args):
    text = ontology.format_answer(ontology.answer(args["query"]))
    return {"content": [{"type": "text", "text": text}]}


# Chooses a pricing or valuation model using the retrieved ORE documentation.
#
# Primary path: Claude, via the Agent SDK, choosing by calling one of a set
# of in-process MCP-style tools (pricing/engine.py's discover_engines() -
# one select_<engine> tool per real, executable engine - plus
# search_quantlib_api for grounding). Choosing *is* calling a tool, so a
# name that doesn't correspond to a real engine can't be emitted - the
# correctness constraint lives in the affordance, not in validating the
# LLM's text output afterwards.
#
# Fallback: if that raises for any reason (network, SDK error, a
# tool-calling-path-specific failure - ModelAgent is an early,
# structurally-required pipeline stage, so this can't be a hard
# dependency), degrade to a plain prompt/JSON call against Claude (no
# tools), with the same clamp-to-known-catalog safety property. The run
# continues; only the tool-calling/retrieval grounding is lost, logged as
# a findings-table-visible warning.
class ModelAgent(BaseAgent):

    def __init__(self):
        super().__init__("Model Agent", max_budget_usd=0.5)

    def run(self, context):

        print(f"\n[{self.name}] Running...")

        engines = discover_engines()

        try:
            return self._run_via_tools(context, engines)
        except Exception as error:
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "warning": "claude_tool_selection_unavailable",
                    "reason": str(error),
                }
            )
            return self._run_via_claude_fallback(context, engines)

    def _run_via_tools(self, context, engines):

        tool_by_name = {}
        tools = [_search_quantlib_api, _search_engine_ontology]

        for engine_name, engine in engines.items():
            tool_id = f"select_{_slugify(engine_name)}"

            def _make_handler(engine_name=engine_name):
                async def _handler(args):
                    return {"content": [{"type": "text", "text": f"Selected {engine_name}."}]}

                return _handler

            decorated = tool(
                tool_id,
                f"Select this pricing engine if it applies to the product: {engine.description}",
                {"reason": str},
            )(_make_handler())

            tool_by_name[decorated.name] = engine_name
            tools.append(decorated)

        prompt = f"""
Product:
{context.product}

ORE CONTEXT:
{context.retrieved_context}

You may call search_quantlib_api to ground your reasoning in QuantLib's actual API,
and search_engine_ontology to check whether this product is a known equivalence or
boundary, before deciding. Using ONLY the supplied ORE context (and anything those
tools tell you), call the tool for whichever pricing engine applies to this
product, passing your reasoning as `reason`. If none of the available engines
apply, do not call a select tool - just say so in a sentence.
"""

        tool_calls, text, usage = ask_claude_with_tools(
            prompt, "moddoc", tools, max_budget_usd=self.max_budget_usd
        )
        context.audit_trail.append({"agent": self.name, "usage": usage})

        for name, tool_input in tool_calls:
            if name.endswith("search_quantlib_api"):
                context.audit_trail.append(
                    {"agent": self.name, "quantlib_lookup": tool_input.get("query")}
                )
            elif name.endswith("search_engine_ontology"):
                context.audit_trail.append(
                    {"agent": self.name, "ontology_lookup": tool_input.get("query")}
                )

        chosen_engine = None
        reason = None

        for name, tool_input in reversed(tool_calls):
            short_name = name.rsplit("__", 1)[-1]
            match = tool_by_name.get(name) or tool_by_name.get(short_name)

            if match:
                chosen_engine = match
                reason = tool_input.get("reason")
                break

        context.model = chosen_engine if chosen_engine in engines else "UNKNOWN"
        context.model_reason = reason or text or None

        context.audit_trail.append({"agent": self.name, "model": context.model})

        return context

    def _run_via_claude_fallback(self, context, engines):

        catalog = "\n".join(f"- {name}: {engine.description}" for name, engine in engines.items())

        # No tool access on this path (see class docstring), so the
        # ontology lookup happens here in plain Python instead of via
        # search_engine_ontology - same grounding, no tool call needed.
        ontology_hint = ontology.format_answer(ontology.answer(context.product or ""))

        prompt = f"""
Product:
{context.product}

ORE CONTEXT:

{context.retrieved_context}

AVAILABLE PRICING ENGINES:
{catalog}

ENGINE SELECTION KNOWLEDGE:
{ontology_hint}

Using ONLY the supplied ORE context, decide which of the available pricing
engines above (if any) applies to this product. Respond with that engine's
exact name as listed.

If none of the available engines apply based on the ORE context,
return UNKNOWN.

Respond only as JSON.

{{
    "model":"Black-Scholes",
    "reason":"..."
}}
"""

        response = self.invoke(prompt)

        context.audit_trail.append({"agent": self.name, "usage": self.last_usage})

        data = extract_json(response)

        chosen = data.get("model")
        context.model = chosen if chosen in engines else "UNKNOWN"
        context.model_reason = data.get("reason")

        context.audit_trail.append({"agent": self.name, "model": context.model})

        return context
