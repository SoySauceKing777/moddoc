from agents.product_agent import ProductAgent
from agents.model_agent import ModelAgent
from agents.input_agent import InputAgent
from agents.assumptions_agent import AssumptionAgent
from agents.documentation_agent import DocumentationAgent
from agents.audit_agent import AuditAgent
from agents.retrieval_agent import RetrievalAgent


from context import (
    WorkflowContext
)


class ModDocFramework:

    def __init__(self):

        self.product_agent = (
            ProductAgent()
        )

        self.retrieval_agent = (
            RetrievalAgent()
        )

        self.model_agent = (
            ModelAgent()
        )

        self.input_agent = (
            InputAgent()
        )

        self.assumption_agent = (
            AssumptionAgent()
        )

        self.documentation_agent = (
            DocumentationAgent()
        )

        self.audit_agent = (
            AuditAgent()
        )

    def run(self, query):

        context = WorkflowContext(
            user_query=query
        )

        context = (
            self.product_agent.run(
                context
            )
        )

        
        context = self.retrieval_agent.run(context)


        context = (
            self.model_agent.run(
                context
            )
        )

        context = (
            self.input_agent.run(
                context
            )
        )

        context = (
            self.assumption_agent.run(
                context
            )
        )

        context = (
            self.documentation_agent.run(
                context
            )
        )

        self.audit_agent.log(
            {
                "query":
                    context.user_query,

                "product":
                    context.product,

                "model":
                    context.model,

                "inputs":
                    context.inputs,

                "assumptions":
                    context.assumptions,

                "audit_trail":
                    context.audit_trail
            }
        )

        return context