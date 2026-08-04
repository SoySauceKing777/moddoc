import json


# Utility to parse JSON returned by the LLM.
# Some models wrap the payload in markdown fences or include extra text
# before/after the JSON object.
def extract_json(text: str, required_keys: list = None):

    # Remove common markdown code fences that may surround the JSON payload.
    text = text.replace("```json", "")
    text = text.replace("```", "")
    text = text.strip()

    try:
        data = json.loads(text)

    except Exception:

        # Fall back to decoding just the first well-formed JSON object,
        # ignoring any preamble/trailing text. Using raw_decode (rather than
        # a greedy `\{.*\}` regex) avoids spanning across unrelated
        # brace-containing fragments in the surrounding text.
        start = text.find("{")

        if start == -1:
            raise ValueError(f"Could not parse JSON:\n{text}")

        try:
            data, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError:
            raise ValueError(f"Could not parse JSON:\n{text}")

    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object but got {type(data).__name__}:\n{text}")

    if required_keys:
        missing = [key for key in required_keys if key not in data]

        if missing:
            raise ValueError(f"JSON response missing required keys {missing}:\n{text}")

    return data
