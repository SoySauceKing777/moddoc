import inspect
import typing

from utils.json_parser import extract_json

from pricing.engine import CurvePoints, discover_engines

from .base_agent import BaseAgent

# The LLM sometimes names a field after its conventional Greek-letter
# notation (as academic/finance references do) instead of the pricing
# function's actual Python parameter name. Canonicalize the well-known case
# before matching against _required_symbols, or a spurious duplicate field
# gets synthesized alongside it - and the original field's submitted value
# would never reach the pricing function, since its key wouldn't match
# (bs_kwargs reads values["sigma"], not values["σ"]).
_SYMBOL_ALIASES = {"σ": "sigma"}


def _resolve_pricing_function(model_name):
    """The deterministic pricing function for the identified model, if this
    framework has one yet - the same discovered catalog agents/pricing_agent.py
    dispatches off of. None for a model without a deterministic pricer (the
    fully agnostic case).
    """

    engine = discover_engines().get(model_name)

    return engine.price_fn if engine else None


def _required_symbols(pricing_fn):
    """The pricing function's own required parameter names - no default
    means the pricing engine cannot run without it. This is the single
    source of truth for what a model needs: pricing_fn's signature *is*
    the schema, so it can't drift out of sync with a separately
    hand-maintained list the way one would.
    """

    return {
        name
        for name, param in inspect.signature(pricing_fn).parameters.items()
        if param.default is inspect.Parameter.empty
    }


def _field_type_and_options(annotation):
    """Map a pricing function's own parameter type annotation to the web
    form's control type - the same "signature is the schema" principle
    _required_symbols already applies to which fields are required,
    extended to what type each one is. Literal[...] is an enum: it always
    renders as a select with exactly those allowed values (e.g.
    option_type: Literal["call", "put"]). bool always renders as a
    true/false select. CurvePoints always renders as a repeatable
    tenor/rate "curve" control. str/float/int (or no annotation) fall back
    to a plain text/number field - see normalize_inputs for why only these
    unambiguous cases are allowed to override whatever type an
    LLM-proposed field already claimed.
    """

    if typing.get_origin(annotation) is typing.Literal:
        return "select", list(typing.get_args(annotation))

    if annotation is bool:
        return "boolean", None

    if annotation is CurvePoints:
        return "curve", None

    if annotation is str:
        return "text", None

    return "number", None


# Identifies the data inputs needed for the selected model.
class InputAgent(BaseAgent):

    def __init__(self):
        # Moderate prompt (product + model + full retrieved_context) and
        # needs real judgment to identify the right inputs - stays on the
        # default model/effort.
        super().__init__("Input Agent", max_budget_usd=0.20)

    def run(self, context):

        pricing_fn = _resolve_pricing_function(context.model)

        # When a deterministic pricer exists for this model, tell the LLM
        # its exact required parameter names up front - derived from the
        # same _required_symbols the safety net below uses, so it can't
        # drift out of sync - rather than letting it guess (e.g. a
        # conventional Greek-letter symbol like "σ" for volatility instead
        # of the pricing function's actual parameter name "sigma", which
        # would otherwise produce a duplicate field: see _SYMBOL_ALIASES).
        required_symbols_hint = ""
        if pricing_fn is not None:
            required = ", ".join(sorted(_required_symbols(pricing_fn)))
            required_symbols_hint = f"""
The pricing engine for this model requires exactly these parameter names -
use each one verbatim as the "symbol" field for the corresponding input,
not a Greek letter or a different spelling: {required}.
"""

        # When PlannerAgent adapted an existing engine to this product (e.g.
        # an FX option via Black-Scholes' Garman-Kohlhagen equivalence),
        # the pricing function's required symbols don't change, but they
        # should be labeled/described in the product's own terms, not the
        # wired engine's original ones - see context.engine_adaptation_note.
        adaptation_hint = ""
        if context.engine_adaptation_note:
            adaptation_hint = f"""
This model is an ADAPTATION of an existing engine to this product, not a
purpose-built one: {context.engine_adaptation_note}
Label and describe each input using the product's own terms (e.g. "FX Spot
Rate" for an FX option's S), even though the underlying parameter names above
are unchanged.
"""

        # Ask the model to return the set of required inputs for the chosen model,
        # in a fixed shape so the web UI can reliably build a form from it and the
        # deterministic pricing tool always receives the keys it expects.
        prompt = f"""
Product:
{context.product}

Model:
{context.model}

ORE CONTEXT:

{context.retrieved_context}
{adaptation_hint}
Based only on the ORE documentation,
identify required inputs.
{required_symbols_hint}
Respond only as JSON, with each input
described by name, symbol, type, required
and description. For a field that only accepts a fixed set of values
(e.g. option_type is "call" or "put"), set "type" to "select" and include
an "options" array of the allowed values, instead of "number" or "text".

{{
    "inputs": [
        {{"name": "Spot Price", "symbol": "S", "type": "number", "required": true, "description": "..."}}
    ]
}}
"""

        response = self.invoke(prompt)

        data = extract_json(response)

        raw_inputs = data.get("inputs", [])

        context.inputs, overridden = normalize_inputs(raw_inputs, context.model)

        context.audit_trail.append(
            {
                "agent": self.name,
                "inputs": context.inputs,
            }
        )

        context.audit_trail.append({"agent": self.name, "usage": self.last_usage})

        if overridden:
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "warning": "llm_inputs_incomplete",
                    "reason": "The agent's proposed inputs (grounded in the retrieved reference material) were missing one or more fields the identified model's pricing engine requires; those fields were added automatically.",
                }
            )

        return context


def normalize_inputs(raw_inputs, model_name):
    """Coerce the LLM's inputs list into the canonical {name,symbol,type,required,description} shape.

    Historically this shape drifted across runs (plain strings, partial
    dicts), which broke any downstream code trying to build a form or feed
    values into the pricing tool.

    Field names/descriptions/types are the agent's job, grounded in the
    retrieved reference material (see the prompt above) - trusted as-is.
    Which symbols are *required* is not: for a model this framework can
    actually price, that's dictated by the pricing function's own
    signature (_required_symbols), not a separately maintained list, so it
    can never drift out of sync with what the pricing engine needs. Any
    required symbol the agent's proposal is missing gets a minimal
    placeholder appended - just enough for the pricing step to find every
    key it needs - without discarding whatever the agent got right.

    Returns (inputs, overridden) where overridden is True if any required
    fields had to be synthesized this way.
    """

    normalized = []

    for item in raw_inputs:
        if isinstance(item, dict):
            entry = {
                "name": item.get("name") or item.get("input_name") or item.get("symbol", "Unknown"),
                "symbol": _SYMBOL_ALIASES.get(item.get("symbol", ""), item.get("symbol", "")),
                "type": item.get("type", "number"),
                "required": item.get("required", True),
                "description": item.get("description", ""),
            }
            if item.get("options"):
                entry["options"] = item["options"]
            normalized.append(entry)
        elif isinstance(item, str):
            normalized.append(
                {"name": item, "symbol": "", "type": "number", "required": True, "description": ""}
            )

    pricing_fn = _resolve_pricing_function(model_name)

    if pricing_fn is None:
        # No deterministic pricer for this model yet - fully agnostic,
        # trust the agent's proposal as-is.
        return normalized, False

    # The pricing function's own type annotation, where it makes an
    # unambiguous claim (an enum via Literal[...], a plain bool, or
    # CurvePoints), overrides whatever type the agent's proposal guessed -
    # this is what actually fixes a field like option_type or curve_points
    # even when the agent *did* propose it, just with the wrong type, not
    # only when it's missing entirely (handled below). A bare
    # str/float/no-annotation type is deliberately NOT overridden here: the
    # agent's proposal may already carry a more specific, still-correct
    # type (e.g. "date" for a date field), and downgrading that to a
    # generic text/number field would be a regression, not a fix.
    signature_params = inspect.signature(pricing_fn).parameters

    for item in normalized:
        param = signature_params.get(item["symbol"])
        if param is None or param.annotation is inspect.Parameter.empty:
            continue

        if (
            typing.get_origin(param.annotation) is typing.Literal
            or param.annotation is bool
            or param.annotation is CurvePoints
        ):
            field_type, options = _field_type_and_options(param.annotation)
            item["type"] = field_type
            if options:
                item["options"] = options

    symbols = {item["symbol"] for item in normalized if item["symbol"]}
    missing = _required_symbols(pricing_fn) - symbols

    if not missing:
        return normalized, False

    for symbol in sorted(missing):
        param = signature_params[symbol]
        field_type, options = (
            _field_type_and_options(param.annotation)
            if param.annotation is not inspect.Parameter.empty
            else ("number", None)
        )

        entry = {
            "name": symbol.replace("_", " ").title(),
            "symbol": symbol,
            "type": field_type,
            "required": True,
            "description": "",
        }
        if options:
            entry["options"] = options

        normalized.append(entry)

    return normalized, True
