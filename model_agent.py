from llm import ask_llm

def select_model(product):

    prompt = f"""
You are a quantitative finance specialist.

Product:
{product}

Determine the most appropriate
pricing model.

Respond ONLY in JSON.

Example:

{{
   "model":"Black-Scholes",
   "reason":"Closed form solution exists."
}}
"""

    return ask_llm(prompt)