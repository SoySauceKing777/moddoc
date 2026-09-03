# agents/validation_agent.py

from pricing.validation import ValidationCheck, run_validation


# Deterministic validation step - not an LLM agent, matching
# PricingAgent/SensitivityAgent's precedent for non-LLM steps. Runs after
# SensitivityAgent (see framework.py) because the Black-Scholes
# bump-vs-analytic Greeks checks read context.sensitivity, which doesn't
# exist until that stage has run - a functional dependency, not just
# ordering preference.
#
# Validation is diagnostic, not a pipeline gate: a bug in this layer must
# never crash a run that already priced and analyzed sensitivity
# successfully, so run_validation() is wrapped in a blanket exception
# handler rather than letting an unanticipated failure propagate up through
# the framework's stage runner.
class ValidationAgent:

    name = "Validation Agent"

    def run(self, context):

        print(f"\n[{self.name}] Running...")

        try:
            context.validation_results = run_validation(context)
        except Exception as error:
            context.validation_results = [
                ValidationCheck(
                    name="validation_internal_error",
                    category="invariant",
                    status="error",
                    detail=f"Validation layer raised an unexpected error: {error}",
                )
            ]

            context.audit_trail.append(
                {
                    "agent": self.name,
                    "status": "error",
                    "reason": str(error),
                }
            )

            return context

        if not context.validation_results:
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "status": "skipped",
                    "reason": "No pricing result available to validate, or no validation checks are defined for this model.",
                }
            )

            return context

        # "info" checks report a materiality figure, not a pass/fail claim,
        # so they're excluded from the gating tally - an info check was
        # never claiming to pass.
        gating = [check for check in context.validation_results if check.status in ("pass", "fail", "error")]
        passed = sum(1 for check in gating if check.status == "pass")
        failed = [check for check in gating if check.status != "pass"]

        context.audit_trail.append(
            {
                "agent": self.name,
                "total": len(gating),
                "passed": passed,
                "failed_or_errored": len(failed),
            }
        )

        if failed:
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "warning": f"{len(failed)} of {len(gating)} validation checks did not pass",
                    "reason": ", ".join(f"{check.name} ({check.status})" for check in failed),
                }
            )

        return context
