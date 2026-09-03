# agents/pricing_agent.py

from pricing.engine import discover_engines


# Deterministic pricing step - not an LLM agent. Computes an actual price
# (and Greeks/NPV) via QuantLib once the model has been identified and the
# user has supplied numeric input values. Not a BaseAgent subclass,
# matching the existing precedent set by RetrievalAgent/AuditAgent for
# non-LLM steps.
#
# Dispatch is generic over whatever pricing/*.py exports an ENGINE
# (pricing/engine.py's discover_engines()) - adding a new pricing engine
# needs no change here, only a new pricing module.
class PricingAgent:

    name = "Pricing Agent"

    def run(self, context):

        print(f"\n[{self.name}] Running...")

        engines = discover_engines()
        engine = engines.get(context.model)

        if engine is None:
            context.pricing_supported = False
            context.pricing_error = (
                f"Pricing not available for model '{context.model}'. "
                f"Supported engines: {', '.join(engines) or 'none discovered'}."
            )

            context.audit_trail.append(
                {
                    "agent": self.name,
                    "status": "skipped",
                    "reason": context.pricing_error,
                }
            )

            return context

        try:
            context.pricing_result = engine.price_fn(**engine.kwargs_fn(context.input_values))
            context.pricing_supported = True

            context.audit_trail.append(
                {
                    "agent": self.name,
                    "engine": engine.name,
                    "result": context.pricing_result,
                }
            )

        except (KeyError, ValueError, TypeError) as error:
            context.pricing_supported = False
            context.pricing_error = f"Invalid or missing input values: {error}"

            context.audit_trail.append(
                {
                    "agent": self.name,
                    "status": "error",
                    "reason": str(error),
                }
            )

        return context
