from utils.json_parser import extract_json

from .base_agent import BaseAgent


class ProductAgent(BaseAgent):

    def __init__(self):
        super().__init__("Product Agent")


    def run(self, context):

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


        data = extract_json(response)

        context.product = data.get("product")

        context.underlying = data.get(
            "underlying"
        )

        context.audit_trail.append(
            {
                "agent": self.name,
                "product": context.product
            }
        )

        return context