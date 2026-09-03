from utils.json_parser import extract_json

from .base_agent import BaseAgent


# Captures the key assumptions associated with the chosen model.
class AssumptionAgent(BaseAgent):

    def __init__(self):
        # Small prompt (model name only), simple listing - a cheap model at
        # low effort is sufficient.
        super().__init__("Assumption Agent", model="claude-haiku-4-5", effort="low", max_budget_usd=0.05)

    def run(self, context):

        # Ask the model to surface the main assumptions behind the selected model.
        prompt = f"""
Model:

{context.model}

List assumptions.

Respond only as JSON.

{{
   "assumptions":[]
}}
"""

        response = self.invoke(prompt)

        data = extract_json(response)

        # Save the assumptions to the shared workflow context.
        context.assumptions = data.get("assumptions", [])

        context.audit_trail.append(
            {
                "agent": self.name,
                "assumptions": context.assumptions,
            }
        )

        context.audit_trail.append({"agent": self.name, "usage": self.last_usage})

        return context