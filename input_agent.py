from llm import ask_llm

def identify_inputs(product, model):

    prompt = f"""
You are a financial modelling expert.

Product:
{product}

Selected Model:
{model}

List all required pricing inputs.

Respond ONLY in JSON.

Example:

{{
  "inputs":[
      "Spot Price",
      "Strike Price",
      "Volatility",
      "Risk-Free Rate",
      "Time to Maturity"
  ]
}}
"""
    
    return ask_llm(prompt)