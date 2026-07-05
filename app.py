# app.py

import json

from product_agent import identify_product
from model_agent import select_model
from input_agent import identify_inputs
from assumptions_agent import identify_assumptions
from documentation_agent import generate_documentation
from audit_agent import audit


def extract_json(response_text):
    """
    Attempts to parse JSON returned by the LLM.
    Falls back to returning raw text if parsing fails.
    """

    try:
        start = response_text.find("{")
        end = response_text.rfind("}") + 1

        json_text = response_text[start:end]

        return json.loads(json_text)

    except Exception:
        return {"raw_response": response_text}


def main():

    print("=" * 60)
    print("AI Financial Modelling Assistant")
    print("=" * 60)

    user_query = input("\nEnter your query:\n> ")

    print("\n[Agent 1] Identifying Product...")

    product_response = identify_product(user_query)
    product_data = extract_json(product_response)

    product = product_data.get("product")

    print(f"Product Identified: {product}")

    print("\n[Agent 2] Selecting Pricing Model...")

    model_response = select_model(product)
    model_data = extract_json(model_response)

    model = model_data.get("model")
    model_reason = model_data.get("reason")

    print(f"Selected Model: {model}")
    print(f"Reason: {model_reason}")

    print("\n[Agent 3] Identifying Required Inputs...")

    inputs_response = identify_inputs(
        product,
        model
    )

    inputs_data = extract_json(inputs_response)

    inputs = inputs_data.get("inputs")

    print("Required Inputs:")

    if inputs:
        for item in inputs:
            print(f" - {item}")

    print("\n[Agent 4] Identifying Model Assumptions...")

    assumptions_response = identify_assumptions(
        model
    )

    assumptions_data = extract_json(
        assumptions_response
    )

    assumptions = assumptions_data.get(
        "assumptions"
    )

    print("Model Assumptions:")

    if assumptions:
        for assumption in assumptions:
            print(f" - {assumption}")

    print("\n[Agent 5] Generating Documentation...\n")

    documentation = generate_documentation(
        product=product,
        model=model,
        inputs=inputs,
        assumptions=assumptions
    )

    print(documentation)

    print("\n[Agent 6] Creating Audit Trail...")

    audit_record = {
        "query": user_query,
        "product": product,
        "model": model,
        "model_reason": model_reason,
        "inputs": inputs,
        "assumptions": assumptions
    }

    audit(audit_record)

    print("Audit record saved.")

    print("\nCompleted Successfully.")


if __name__ == "__main__":
    main()