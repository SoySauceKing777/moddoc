from llm import ask_llm

def generate_documentation(
        product,
        model,
        inputs,
        assumptions):

    prompt = f"""
Create financial model documentation.

Product:
{product}

Model:
{model}

Inputs:
{inputs}

Assumptions:
{assumptions}

Generate:

1 Introduction

2 Product Description

3 Model Selection Rationale

4 Required Inputs

5 Key Assumptions

6 Expected Outputs

7 Limitations
"""

    return ask_llm(prompt)