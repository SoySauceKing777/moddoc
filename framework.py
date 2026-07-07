from agents.product_agent import ProductAgent
from agents.model_agent import ModelAgent
from agents.input_agent import InputAgent
from agents.assumptions_agent import AssumptionAgent
from agents.documentation_agent import DocumentationAgent
from agents.audit_agent import AuditAgent
from agents.retrieval_agent import RetrievalAgent


from context import WorkflowContext


class ModDocFramework:
    """Coordinate the multi-agent workflow from user input to documentation."""

    def __init__(self):

        # Instantiate each specialized agent used in the pipeline.
        self.product_agent = ProductAgent()
        self.retrieval_agent = RetrievalAgent()
        self.model_agent = ModelAgent()
        self.input_agent = InputAgent()
        self.assumption_agent = AssumptionAgent()
        self.documentation_agent = DocumentationAgent()
        self.audit_agent = AuditAgent()

    def run(self, query):

        # Start with a fresh context object for this request.
        context = WorkflowContext(user_query=query)

        # Step 1: identify the financial product from the user's request.
        context = self.product_agent.run(context)

        # Step 2: retrieve supporting documentation for the identified product.
        context = self.retrieval_agent.run(context)

        # Step 3: choose the most relevant pricing or valuation model.
        context = self.model_agent.run(context)

        # Step 4: identify the inputs required by the chosen model.
        context = self.input_agent.run(context)

        # Step 5: capture any important modelling assumptions.
        context = self.assumption_agent.run(context)

        # Step 6: generate the final documentation narrative.
        context = self.documentation_agent.run(context)

        # Step 7: persist a structured audit record for traceability.
        self.audit_agent.log(
            {
                "query": context.user_query,
                "product": context.product,
                "model": context.model,
                "inputs": context.inputs,
                "assumptions": context.assumptions,
                "audit_trail": context.audit_trail,
            }
        )

        return context