from utils.json_parser import extract_json

from pricing.blackscholes import (
    BLACK_SCHOLES_REQUIRED_INPUTS,
    BLACK_SCHOLES_SYMBOLS,
    is_vanilla_black_scholes,
)
from pricing.irs import (
    IRS_REQUIRED_INPUTS,
    IRS_SYMBOLS,
    is_vanilla_irs,
)

from .base_agent import BaseAgent


# Identifies the data inputs needed for the selected model.
class InputAgent(BaseAgent):

    def __init__(self):
        super().__init__("Input Agent")

    def run(self, context):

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

Based only on the ORE documentation,
identify required inputs.

Respond only as JSON, with each input
described by name, symbol, type, required
and description.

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

        if overridden:
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "warning": "llm_inputs_overridden",
                    "reason": "LLM-supplied inputs did not match the canonical symbol set for the identified model; replaced with canonical inputs.",
                }
            )

        return context


def normalize_inputs(raw_inputs, model_name):
    """Coerce the LLM's inputs list into the canonical {name,symbol,type,required,description} shape.

    Historically this shape drifted across runs (plain strings, partial
    dicts), which broke any downstream code trying to build a form or feed
    values into the pricing tool. For each model this framework's pricing
    tools actually support, the canonical symbol set is deterministic (it's
    exactly what the corresponding pricing module needs), so rather than
    trusting the LLM's shape we normalize it and, if it disagrees with the
    canonical set for the identified model, fall back to the canonical list
    outright.

    Returns (inputs, overridden) where overridden is True if a canonical
    fallback was used.
    """

    normalized = []

    for item in raw_inputs:
        if isinstance(item, dict):
            normalized.append(
                {
                    "name": item.get("name") or item.get("input_name") or item.get("symbol", "Unknown"),
                    "symbol": item.get("symbol", ""),
                    "type": item.get("type", "number"),
                    "required": item.get("required", True),
                    "description": item.get("description", ""),
                }
            )
        elif isinstance(item, str):
            normalized.append(
                {"name": item, "symbol": "", "type": "number", "required": True, "description": ""}
            )

    symbols = {item["symbol"] for item in normalized if item["symbol"]}

    if is_vanilla_irs(model_name):
        if not IRS_SYMBOLS.issubset(symbols):
            return list(IRS_REQUIRED_INPUTS), True
        return normalized, False

    if is_vanilla_black_scholes(model_name):
        if not BLACK_SCHOLES_SYMBOLS.issubset(symbols):
            return list(BLACK_SCHOLES_REQUIRED_INPUTS), True
        return normalized, False

    return normalized, False
