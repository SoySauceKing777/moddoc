# agents/planner_agent.py

from claude_agent_sdk import tool

from llm import ask_claude_with_tools
from pricing.engine import discover_engines

from .base_agent import BaseAgent
from .model_agent import _search_engine_ontology, _search_quantlib_api, _slugify


@tool(
    "no_valid_adaptation",
    "Call this if none of the available engines can be legitimately adapted to this "
    "product - i.e. no engine's underlying process/payoff is a textbook-exact "
    "equivalence once inputs are relabeled. Do not call this alongside an "
    "adapt_<engine> tool - pick one.",
    {"reason": str, "recommended_new_engine": str},
)
async def _no_valid_adaptation(args):
    return {"content": [{"type": "text", "text": "No valid adaptation."}]}


# Second-pass check, run only when ModelAgent reports UNKNOWN: whether any
# already-wired engine (pricing/engine.py's discover_engines()) can be
# legitimately adapted to the product via a standard, textbook-exact
# financial equivalence (e.g. an FX option priced via Black-Scholes using
# the Garman-Kohlhagen reinterpretation) rather than requiring a fresh,
# unwired engine. Mirrors ModelAgent's own "choosing IS calling a tool"
# design exactly - an adaptation can only ever point at a real,
# already-registered engine name, never a hallucinated one - and the safe
# default on any doubt or internal failure is to leave context.model as
# UNKNOWN, never to force a match. See ontology/vocab.ttl for what counts
# as a legitimate adaptation (EQUIVALENCE) versus a hard boundary
# (BOUNDARY).
class PlannerAgent(BaseAgent):

    def __init__(self):
        super().__init__("Planner Agent", max_budget_usd=0.35)

    def run(self, context):

        print(f"\n[{self.name}] Running...")

        engines = discover_engines()

        try:
            return self._run_via_tools(context, engines)
        except Exception as error:
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "warning": "planner_adaptation_unavailable",
                    "reason": str(error),
                }
            )
            return context

    def _run_via_tools(self, context, engines):

        tool_by_name = {}
        tools = [_search_quantlib_api, _search_engine_ontology, _no_valid_adaptation]

        for engine_name, engine in engines.items():
            tool_id = f"adapt_{_slugify(engine_name)}"

            def _make_handler(engine_name=engine_name):
                async def _handler(args):
                    return {"content": [{"type": "text", "text": f"Adapted {engine_name}."}]}

                return _handler

            decorated = tool(
                tool_id,
                f"Adapt this engine to the product IF its underlying process/payoff is a "
                f"textbook-exact equivalence once inputs are relabeled (see ENGINE "
                f"SELECTION SKILLS below) - never a rough approximation: {engine.description}",
                {"mapping": str},
            )(_make_handler())

            tool_by_name[decorated.name] = engine_name
            tools.append(decorated)

        prompt = f"""
Product:
{context.product}

MODEL AGENT COULD NOT FIND AN EXACT MATCH:
{context.model_reason}

ORE CONTEXT:
{context.retrieved_context}

None of the available engines matched this product by name/description. Before
giving up, check whether any of them can be legitimately ADAPTED to this product -
a textbook-exact financial equivalence where the same underlying process/payoff
applies once inputs are relabeled. Call search_engine_ontology to check whether
this product is a known equivalence or boundary, and search_quantlib_api to
confirm a piece of QuantLib's actual API, before deciding.

If a genuine equivalence exists, call that engine's adapt_<engine> tool, passing
the exact input relabeling as `mapping` (e.g. "S=FX spot, K=FX strike, r=domestic
rate, q=foreign rate, sigma=FX vol - Garman-Kohlhagen via Black-Scholes-Merton").

If no genuine equivalence exists - do not force one - call no_valid_adaptation,
passing your reasoning and, if you can identify one, the real QuantLib engine
this product would actually need.
"""

        tool_calls, text, usage = ask_claude_with_tools(
            prompt, "moddoc_planner", tools, max_budget_usd=self.max_budget_usd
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

        adapted_engine = None
        mapping = None
        no_adaptation_input = None

        for name, tool_input in reversed(tool_calls):
            if name.endswith("no_valid_adaptation"):
                no_adaptation_input = tool_input
                break

            short_name = name.rsplit("__", 1)[-1]
            match = tool_by_name.get(name) or tool_by_name.get(short_name)

            if match:
                adapted_engine = match
                mapping = tool_input.get("mapping")
                break

        if adapted_engine and adapted_engine in engines:
            context.model = adapted_engine
            context.engine_adaptation_note = mapping
            context.model_reason = (
                f"{context.model_reason} PlannerAgent found this product can be adapted to "
                f"the '{adapted_engine}' engine: {mapping}"
            )
            context.audit_trail.append(
                {"agent": self.name, "adapted_engine": adapted_engine, "mapping": mapping}
            )
            return context

        reason = (no_adaptation_input or {}).get("reason") or text
        recommended = (no_adaptation_input or {}).get("recommended_new_engine")

        context.model_reason = (
            f"{context.model_reason} PlannerAgent checked whether an existing engine could "
            f"be adapted and found none: {reason}"
            + (f" Recommended new engine: {recommended}." if recommended else "")
        )
        context.audit_trail.append(
            {
                "agent": self.name,
                "adapted_engine": None,
                "reason": reason,
                "recommended_new_engine": recommended,
            }
        )

        return context
