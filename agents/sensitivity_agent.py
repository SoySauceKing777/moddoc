# agents/sensitivity_agent.py

from pricing.blackscholes import compute_greeks_table, compute_price_vs_spot_curve
from pricing.irs import compute_dv01, is_vanilla_irs


# Deterministic sensitivity analysis, run only after PricingAgent has
# successfully priced the trade. Kept as its own step (rather than folded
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

        if is_vanilla_irs(context.model):
            context.sensitivity = {"dv01": compute_dv01(context.input_values)}

            context.audit_trail.append(
                {
                    "agent": self.name,
                    "dv01": context.sensitivity["dv01"]["dv01"],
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
