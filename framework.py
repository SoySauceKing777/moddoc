from agents.product_agent import ProductAgent
from agents.model_agent import ModelAgent
from agents.planner_agent import PlannerAgent
from agents.input_agent import InputAgent
from agents.market_data_agent import MarketDataAgent
from agents.assumptions_agent import AssumptionAgent
from agents.pricing_agent import PricingAgent
from agents.sensitivity_agent import SensitivityAgent
from agents.validation_agent import ValidationAgent
from agents.documentation_agent import DocumentationAgent
from agents.audit_agent import AuditAgent, build_audit_record
from agents.retrieval_agent import RetrievalAgent


from context import WorkflowContext


class ModDocFramework:
    """Coordinate the multi-agent workflow from user input to documentation.

    The pipeline pauses after the Input Agent (and the Market Data Agent's
    best-effort autonomous fetch of spot/dividend/volatility/risk-free-rate
    values) so a human can review and, if needed, override the numeric
    input values before resuming through pricing, sensitivity analysis and
    documentation.

    It can also end earlier than that pause: if the Model Agent can't match
    the product to any real, executable pricing engine (context.model ==
    "UNKNOWN"), the Planner Agent gets one chance to check whether an
    already-wired engine can be legitimately adapted to it (see
    agents/planner_agent.py and skills.md) before the run stops with
    status "unsupported" - Input/Assumption/etc. never run, rather than
    asking for numeric inputs or listing assumptions for a product that
    can never actually be priced.
    """

    def __init__(self):

        # Instantiate each specialized agent used in the pipeline.
        self.product_agent = ProductAgent()
        self.retrieval_agent = RetrievalAgent()
        self.model_agent = ModelAgent()
        self.planner_agent = PlannerAgent()
        self.input_agent = InputAgent()
        self.market_data_agent = MarketDataAgent()
        self.assumption_agent = AssumptionAgent()
        self.pricing_agent = PricingAgent()
        self.sensitivity_agent = SensitivityAgent()
        self.validation_agent = ValidationAgent()
        self.documentation_agent = DocumentationAgent()
        self.audit_agent = AuditAgent()

    def run_until_inputs(self, query, run_id=None):
        """Run the pipeline up to and including the Input Agent, then pause."""

        context = WorkflowContext(user_query=query, run_id=run_id, status="running")

        # Step 1: identify the financial product from the user's request.
        context = self.product_agent.run(context)

        # Step 2: retrieve supporting documentation for the identified product.
        context = self.retrieval_agent.run(context)

        # Step 3: choose the most relevant pricing or valuation model.
        context = self.model_agent.run(context)

        # Step 3b: if no real engine matched by name/description, give the
        # Planner Agent one chance to check whether an already-wired engine
        # can be legitimately adapted (e.g. an FX option via Black-Scholes'
        # Garman-Kohlhagen equivalence) before giving up.
        if context.model == "UNKNOWN":
            context = self.planner_agent.run(context)

        # If still nothing matches, stop here rather than asking for
        # inputs (or, later, assumptions/documentation) for a product that
        # can never actually be priced.
        if context.model == "UNKNOWN":
            context.status = "unsupported"
            return context

        # Step 4: identify the inputs required by the chosen model.
        context = self.input_agent.run(context)

        # Step 4b: attempt to autonomously fetch live market data for
        # whichever of those inputs are fetchable (spot, dividend yield,
        # volatility, risk-free rate), to pre-fill the human input step.
        context = self.market_data_agent.run(context)

        context.status = "awaiting_input"

        return context

    def resume_after_inputs(self, context, input_values):
        """Resume the pipeline once the user has supplied numeric input values."""

        context.input_values = input_values
        context.status = "running"

        # Step 5: capture any important modelling assumptions.
        context = self.assumption_agent.run(context)

        # Step 6: price the option deterministically via QuantLib.
        context = self.pricing_agent.run(context)

        # Step 7: run a sensitivity analysis over the priced option.
        context = self.sensitivity_agent.run(context)

        # Step 7b: run structured, falsifiable validation checks against
        # the pricing result. Must come after SensitivityAgent - the
        # Black-Scholes bump-vs-analytic Greeks checks read
        # context.sensitivity, which doesn't exist until that stage runs.
        context = self.validation_agent.run(context)

        # Step 8: generate the final documentation narrative.
        context = self.documentation_agent.run(context)

        context.status = "completed"

        # Step 9: persist a structured audit record for traceability.
        self.audit_agent.log(build_audit_record(context))

        return context

    def run(self, query, input_values=None):
        """Convenience wrapper for callers that already know the input values
        up front (e.g. scripted/test usage). CLI and web callers should use
        run_until_inputs/resume_after_inputs directly so a human can supply
        input_values in between.
        """

        context = self.run_until_inputs(query)

        if context.status == "unsupported":
            return context

        return self.resume_after_inputs(context, input_values or {})
