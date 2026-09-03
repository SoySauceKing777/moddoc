from utils.json_parser import extract_json

from .base_agent import BaseAgent


# Identifies the financial product and, where possible, the underlying asset.
class ProductAgent(BaseAgent):

    def __init__(self):
        # Small prompt (user_query only), simple classification - a cheap
        # model at low effort is sufficient.
        super().__init__("Product Agent", model="claude-haiku-4-5", effort="low", max_budget_usd=0.05)

    def run(self, context):

        # Build a prompt that asks the model to infer the product from the user's request.
        prompt = f"""
Identify the financial product from:

{context.user_query}

Respond only as JSON.

Example:

{{
    "product":"European Put Option",
    "underlying":"Apple Inc (AAPL)"
}}
"""

        response = self.invoke(prompt)

        print("\nRAW RESPONSE:")
        print(response)
        print("\n")

        # Parse the model response into structured data.
        data = extract_json(response)

        # Store the extracted product and underlying asset on the workflow context.
        context.product = data.get("product")
        context.underlying = data.get("underlying")

        # Record the agent's result in the audit trail.
        context.audit_trail.append(
            {
                "agent": self.name,
                "product": context.product,
            }
        )

        context.audit_trail.append({"agent": self.name, "usage": self.last_usage})

        return context