from llm import ask_llm

def identify_product(user_query):

    prompt = f"""
You are a quantitative finance expert.

Identify the financial product mentioned.

User Query:
{user_query}

Respond ONLY in JSON.

Example:

{{
    "product": "European Call Option"
}}
"""

    return ask_llm(prompt)