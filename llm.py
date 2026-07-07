# llm.py

import requests


# Shared helper for sending prompts to the local Ollama service.
# This keeps the rest of the project independent from the low-level API details.
def ask_llm(prompt):

    response = requests.post(
        "http://localhost:11434/api/generate",
        json={
            "model": "gemma4",
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0
            }
        }
    )

    return response.json()["response"]
