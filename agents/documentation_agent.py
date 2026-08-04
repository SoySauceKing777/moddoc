# agents/documentation_agent.py

from .base_agent import BaseAgent


# Produces a structured, auditable documentation narrative from the collected workflow data.
class DocumentationAgent(BaseAgent):

    def __init__(self):
        super().__init__("Documentation Agent")

    def run(self, context):

        # Format the retrieved source references into a readable string.
        sources_text = "\n".join(
            [
                f"{source['source']} Page {source['page']}"
                for source in context.sources
            ]
        )

        print("\nRETRIEVED CONTEXT:")
        print(context.retrieved_context)
        print("\nEND CONTEXT\n")

        pricing_text = format_pricing(context)
        sensitivity_text = format_sensitivity(context)

        # Prompt the LLM to generate documentation using all gathered context.
        prompt = f"""
You are a quantitative finance
documentation specialist.

Generate auditable documentation.

USER QUERY
{context.user_query}

PRODUCT
{context.product}

UNDERLYING
{context.underlying}

MODEL
{context.model}

INPUTS
{context.inputs}

INPUT VALUES SUBMITTED BY USER
{context.input_values}

ASSUMPTIONS
{context.assumptions}

PRICING RESULT (computed deterministically via QuantLib, not by you)
{pricing_text}

SENSITIVITY ANALYSIS (computed deterministically via QuantLib, not by you)
{sensitivity_text}

ORE CONTEXT
{context.retrieved_context}


SOURCES
{sources_text}

Generate:

1. Product Overview
2. Model Selection Rationale
3. Required Inputs
4. Assumptions
5. Expected Outputs - present the computed price and Greeks from the
   PRICING RESULT section above. Do not recompute or alter these numbers.
6. Limitations and Weaknesses - ground this section in the SENSITIVITY
   ANALYSIS above (e.g. how much the price moves for a given volatility
   shock, how the price behaves away from the money), in addition to the
   standard Black-Scholes assumptions (constant volatility, constant
   risk-free rate, frictionless markets, lognormal returns, European
   exercise only).
7. References

Use the provided ORE context only.
Reference the supporting source in each section.

Where you present formulas (e.g. the Black-Scholes formula or Greeks
definitions), write them as LaTeX using \\( ... \\) for inline math and
\\[ ... \\] for display math, so they can be rendered with MathJax.
"""

        context.documentation = self.invoke(prompt)

        return context


def format_pricing(context):
    if not context.pricing_supported:
        return context.pricing_error or "Not computed."

    result = context.pricing_result

    return (
        f"Price: {result['price']}\n"
        f"Greeks: {result['greeks']}\n"
        f"Engine: {result['engine']}\n"
        f"Calculation date: {result['calculation_date']}, Maturity date: {result['maturity_date']}"
    )


def format_sensitivity(context):
    if not context.sensitivity:
        return "Not computed."

    return (
        f"Price vs spot curve (spot -> price pairs): "
        f"{list(zip(context.sensitivity['spot_curve']['spots'], context.sensitivity['spot_curve']['prices']))}\n"
        f"Volatility scenarios: {context.sensitivity['greeks_table']['vol_scenarios']}"
    )
