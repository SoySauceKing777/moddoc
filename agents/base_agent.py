# agents/base_agent.py

from llm import ask_claude


# Base class shared by all workflow agents.
# It provides the common prompt execution path and a readable console label.
class BaseAgent:

    def __init__(self, name, model="claude-sonnet-5", effort=None, max_budget_usd=None):
        self.name = name
        self.model = model
        self.effort = effort
        self.max_budget_usd = max_budget_usd
        # Populated by invoke() after each call - {"total_cost_usd": ...,
        # "num_turns": ...} or None. Subclasses append this to
        # context.audit_trail themselves (invoke() has no context param),
        # so cost is inspectable per run instead of invisible.
        self.last_usage = None

    def invoke(self, prompt):

        print(f"\n[{self.name}] Running...")

        text, usage = ask_claude(
            prompt, model=self.model, effort=self.effort, max_budget_usd=self.max_budget_usd
        )
        self.last_usage = usage

        return text
