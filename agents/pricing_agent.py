# agents/pricing_agent.py

from pricing.blackscholes import is_vanilla_black_scholes, price_european_option
from pricing.irs import is_vanilla_irs, price_irs, swap_kwargs


# Deterministic pricing step - not an LLM agent. Computes an actual price
# (and Greeks/NPV) via QuantLib once the model has been identified and the
# user has supplied numeric input values. Not a BaseAgent subclass,
# matching the existing precedent set by RetrievalAgent/AuditAgent for
# non-LLM steps.
class PricingAgent:

    name = "Pricing Agent"

    def run(self, context):

        print(f"\n[{self.name}] Running...")

        if is_vanilla_irs(context.model):
            return self._run_irs(context)

        if is_vanilla_black_scholes(context.model):
            return self._run_black_scholes(context)

        context.pricing_supported = False
        context.pricing_error = (
            f"Pricing not available for model '{context.model}'. "
            "Only vanilla Black-Scholes European options and vanilla fixed-vs-SOFR "
            "Interest Rate Swaps are supported in this build."
        )

        context.audit_trail.append(
            {
                "agent": self.name,
                "status": "skipped",
                "reason": context.pricing_error,
            }
        )

        return context

    def _run_black_scholes(self, context):

        try:
            values = context.input_values

            context.pricing_result = price_european_option(
                option_type=values.get("option_type", "call"),
                spot=float(values["S"]),
                strike=float(values["K"]),
                risk_free_rate=float(values["r"]),
                dividend_yield=float(values.get("q", 0.0)),
                volatility=float(values["sigma"]),
                maturity_years=float(values["T"]),
            )

            context.pricing_supported = True

            context.audit_trail.append(
                {
                    "agent": self.name,
                    "price": context.pricing_result["price"],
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

    def _run_irs(self, context):

        try:
            values = context.input_values

            context.pricing_result = price_irs(**swap_kwargs(values))
            context.pricing_supported = True

            context.audit_trail.append(
                {
                    "agent": self.name,
                    "npv": context.pricing_result["npv"],
                    "fair_rate": context.pricing_result["fair_rate"],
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
