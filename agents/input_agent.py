from utils.json_parser import extract_json

from .base_agent import BaseAgent


# Identifies the data inputs needed for the selected model.
class InputAgent(BaseAgent):

    def __init__(self):
        super().__init__("Input Agent")

    def run(self, context):

        # Ask the model to return the set of required inputs for the chosen model.
        prompt = f"""
Product:
{context.product}

Model:
{context.model}

ORE CONTEXT:

{context.retrieved_context}

Based only on the ORE documentation,
identify required inputs.

Respond only as JSON.

{{
    "inputs":[]
}}
"""

        response = self.invoke(prompt)

        data = extract_json(response)

        # Store the list of inputs, defaulting to an empty list if missing.
        context.inputs = data.get("inputs", [])

        context.audit_trail.append(
            {
                "agent": self.name,
                "inputs": context.inputs,
            }
        )

        return context