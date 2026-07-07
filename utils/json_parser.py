import json
import re


# Utility to parse JSON returned by the LLM.
# Some models wrap the payload in markdown fences or include extra text.
def extract_json(text: str):

    # Remove common markdown code fences that may surround the JSON payload.
    text = text.replace("```json", "")
    text = text.replace("```", "")
    text = text.strip()

    try:
        # Attempt a direct parse first.
        return json.loads(text)

    except Exception:

        # Fall back to extracting the first JSON object-like block from the text.
        match = re.search(
            r"\{.*\}",
            text,
            re.DOTALL
        )

        if match:
            return json.loads(match.group())

        raise ValueError(
            f"Could not parse JSON:\n{text}"
        )