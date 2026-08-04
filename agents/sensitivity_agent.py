# agents/sensitivity_agent.py

from pricing.blackscholes import compute_greeks_table, compute_price_vs_spot_curve


# Deterministic sensitivity analysis, run only after PricingAgent has
# successfully priced the option. Kept as its own step (rather than folded
# into PricingAgent) so it shows up as a distinct stage in the web UI.
class SensitivityAgent:

    name = "Sensitivity Agent"

    def run(self, context):

        print(f"\n[{self.name}] Running...")

        if not context.pricing_supported:
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "status": "skipped",
                    "reason": "No pricing result available to analyze.",
                }
            )

            return context

        context.sensitivity = {
            "spot_curve": compute_price_vs_spot_curve(context.input_values),
            "greeks_table": compute_greeks_table(context.input_values),
        }

        context.audit_trail.append(
            {
                "agent": self.name,
                "points": len(context.sensitivity["spot_curve"]["spots"]),
            }
        )

        return context
