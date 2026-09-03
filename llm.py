# llm.py

import anyio
import requests

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    create_sdk_mcp_server,
    query,
)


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


def ask_claude(prompt, model="claude-sonnet-5", effort=None, max_budget_usd=None):
    """Send a prompt to Claude via the Agent SDK and return (text, usage).

    Single-shot. tools=[] disables the CLI's default built-in toolset
    (Read/Write/Edit/Bash/Glob/Grep/WebSearch/WebFetch) - without it, every
    call pays for those tool-schema tokens for what's meant to be pure
    prompt-in/text-out, and there's no human present in this pipeline to
    answer a permission prompt if Claude ever tried to use one. effort and
    max_budget_usd are optional per-call cost controls, passed straight
    through to ClaudeAgentOptions when given.

    usage is {"total_cost_usd": ..., "num_turns": ...} read off the SDK's
    ResultMessage, or None if none arrived. Billed against the account's
    Agent SDK subscription credit, not a pay-as-you-go API key (see
    ClaudeSDKClient/query() auth resolution).
    """

    async def _run():
        options = ClaudeAgentOptions(
            model=model,
            tools=[],
            effort=effort,
            max_budget_usd=max_budget_usd,
        )
        text_parts = []
        usage = None

        async for message in query(prompt=prompt, options=options):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        text_parts.append(block.text)
            elif isinstance(message, ResultMessage):
                usage = {"total_cost_usd": message.total_cost_usd, "num_turns": message.num_turns}

        return "".join(text_parts), usage

    return anyio.run(_run)


def ask_claude_with_tools(
    prompt, server_name, tools, model="claude-sonnet-5", max_turns=5, effort=None,
    max_budget_usd=None, builtin_tools=None, can_use_tool=None,
):
    """Send a prompt to Claude via the Agent SDK with a set of in-process,
    MCP-style tools (claude_agent_sdk's @tool + create_sdk_mcp_server - no
    separate server process, no separate protocol handshake) it may
    autonomously call, possibly more than once.

    Returns (tool_calls, text, usage): tool_calls is an ordered list of
    (fully_qualified_name, input) for every tool call made across the
    session; text is the concatenation of Claude's text responses; usage is
    {"total_cost_usd": ..., "num_turns": ...} from the SDK's ResultMessage,
    or None if none arrived.

    Built-in Claude Code tools are disabled by default (tools=[]); pass
    builtin_tools (e.g. ["WebSearch", "WebFetch"]) to enable specific ones.

    Custom MCP tools are pre-approved via allowed_tools (no human present
    in this pipeline to answer a permission prompt, and allowed_tools is
    documented to auto-approve without one). builtin_tools are deliberately
    left out of allowed_tools when a can_use_tool callback is given: a
    blanket allowed_tools entry shadows can_use_tool entirely, so the two
    are mutually exclusive per tool - pass can_use_tool when a builtin tool
    call needs to be inspected or constrained (e.g. restricting WebFetch to
    a domain allowlist) rather than blanket-approved.
    """

    server = create_sdk_mcp_server(name=server_name, version="1.0.0", tools=tools)
    allowed = [f"mcp__{server_name}__{t.name}" for t in tools]
    if can_use_tool is None:
        allowed += list(builtin_tools or [])

    async def _run():
        options = ClaudeAgentOptions(
            model=model,
            tools=list(builtin_tools or []),
            mcp_servers={server_name: server},
            allowed_tools=allowed,
            can_use_tool=can_use_tool,
            max_turns=max_turns,
            effort=effort,
            max_budget_usd=max_budget_usd,
        )

        tool_calls = []
        text_parts = []
        usage = None

        async for message in query(prompt=prompt, options=options):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, ToolUseBlock):
                        tool_calls.append((block.name, block.input))
                    elif isinstance(block, TextBlock):
                        text_parts.append(block.text)
            elif isinstance(message, ResultMessage):
                usage = {"total_cost_usd": message.total_cost_usd, "num_turns": message.num_turns}

        return tool_calls, "".join(text_parts), usage

    return anyio.run(_run)
