# agents/base_agent.py

from llm import ask_llm


# Base class shared by all workflow agents.
# It provides the common prompt execution path and a readable console label.
class BaseAgent:

    def __init__(self, name):
        self.name = name

    def invoke(self, prompt):

        print(f"\n[{self.name}] Running...")

        return ask_llm(prompt)