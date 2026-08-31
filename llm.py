# llm.py

import anyio
import requests

from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, TextBlock, query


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
                "temperature": 0,
                # Larger prompts (pricing/sensitivity data folded into the
                # Documentation Agent's prompt) can exceed Ollama's default
                # 4096-token context window, truncating the response.
                "num_ctx": 8192,
            }
        },
        timeout=600,
    )

    return response.json()["response"]


def ask_claude(prompt, model="claude-sonnet-5"):
    """Send a prompt to Claude via the Agent SDK and return its text reply.

    Single-shot, no tools - same (prompt in, text out) contract as
    ask_llm(), so callers can't tell which backend answered. Billed
    against the account's Agent SDK subscription credit, not a
    pay-as-you-go API key (see ClaudeSDKClient/query() auth resolution).
    """

    async def _run():
        options = ClaudeAgentOptions(model=model)
        text_parts = []

        async for message in query(prompt=prompt, options=options):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        text_parts.append(block.text)

        return "".join(text_parts)

    return anyio.run(_run)
