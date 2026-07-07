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

ASSUMPTIONS
{context.assumptions}

ORE CONTEXT
{context.retrieved_context}


SOURCES
{sources_text}

Generate:

1. Product Overview
2. Model Selection Rationale
3. Required Inputs
4. Assumptions
5. Expected Outputs
6. Limitations
7. References

Use the provided ORE context only.
Reference the supporting source in each section.
"""

        context.documentation = self.invoke(prompt)

        return context