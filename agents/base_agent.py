# agents/base_agent.py

from llm import ask_llm


class BaseAgent:

    def __init__(self, name):
        self.name = name

    def invoke(self, prompt):

        print(f"\n[{self.name}] Running...")

        return ask_llm(prompt)