from utils.json_parser import extract_json

from .base_agent import BaseAgent


class AssumptionAgent(BaseAgent):

    def __init__(self):
        super().__init__(
            "Assumption Agent"
        )


    def run(self, context):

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

        context.assumptions = data.get(
            "assumptions",
            []
        )

        return context