from llm import ask_llm

def identify_assumptions(model):

    prompt = f"""
Model:
{model}

List the key assumptions.

Respond only in JSON.

Example:

{{
  "assumptions":[
     "Constant volatility"
  ]
}}
"""
    
    return ask_llm(prompt)