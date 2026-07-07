from utils.json_parser import extract_json

from .base_agent import BaseAgent


class ModelAgent(BaseAgent):

    def __init__(self):
        super().__init__("Model Agent")


    def run(self, context):

        prompt = f"""
Product:
{context.product}

ORE CONTEXT:

{context.retrieved_context}

Using ONLY the supplied ORE context,
select the pricing model.

If no model is mentioned,
return UNKNOWN.

Respond only as JSON.

{{
    "model":"Black-Scholes",
    "reason":"..."
}}
"""

        response = self.invoke(prompt)

        data = extract_json(response)

        context.model = data.get("model")

        context.model_reason = data.get(
            "reason"
        )

        context.audit_trail.append(
            {
                "agent": self.name,
                "model": context.model
            }
        )

        return context