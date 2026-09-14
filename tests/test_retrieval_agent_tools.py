"""
tests/test_retrieval_agent_tools.py - exercises the four MCP tool
HANDLERS wired into retrieval_agent.py directly (via the SdkMcpTool's
.handler attribute), bypassing the live Claude agent loop entirely. This
is the concrete "routing target" test: it confirms each tool, if Claude
calls it, produces correctly-labeled output from the right underlying
system - not that Claude WILL call the right one for a given free-text
question, which is a live-model decision outside a unit test's reach
(see this repository's tests/test_quant_models.py module docstring and
README.md's "Running the retrieval agent" section for a real end-to-end
example instead).

None of these tests make network calls or need Claude Agent SDK
authentication - only WebSearch's tool is live-network-shaped, and it is
never invoked here.
"""

from __future__ import annotations

import asyncio

import retrieval_agent as ra
from claude_agent_sdk import (
    AssistantMessage, ResultMessage, TextBlock, ToolResultBlock, ToolUseBlock,
    UserMessage,
)


def _run(coro):
    return asyncio.run(coro)


def test_registered_tools_are_the_progressive_set():
    """query_fibo_ontology and query_quant_model are superseded by
    retrieve_context and deliberately no longer registered - see the comment on
    CONTEXT_MCP_SERVER for the shadow-mode numbers that justified replacing
    them. Their functions remain defined for Lesson 2's walkthrough."""
    assert ra.ALLOWED_TOOLS == [
        "WebSearch",
        "mcp__context__retrieve_context",
        "mcp__context__expand_node",
        "mcp__context__get_evidence",
        "mcp__quant_model__research_quant_model",
    ]


def test_retrieve_context_tool_answers_from_the_approved_graph():
    result = _run(ra._retrieve_context.handler(
        {"query": "What does Black-Scholes-Merton assume?"}))
    text = result["content"][0]["text"]
    assert "CONTEXT PACKET" in text
    assert "approved graph only" in text
    assert "id=f-" in text


def test_retrieve_context_tool_withholds_draft_content():
    result = _run(ra._retrieve_context.handler({"query": "Heston"}))
    text = result["content"][0]["text"]
    assert "UNAPPROVED DRAFT EXISTS" in text
    assert "NOT canonical" in text


def test_retrieve_context_tool_reports_missing_model():
    result = _run(ra._retrieve_context.handler(
        {"query": "What is the Heath-Jarrow-Morton framework?"}))
    text = result["content"][0]["text"]
    assert "NO CANONICAL CONTEXT" in text
    assert "research_quant_model" in text


def test_expand_node_tool_rejects_a_denied_predicate():
    result = _run(ra._expand_node.handler(
        {"uri": "http://learning.local/quantmodel#BlackScholesMerton",
         "predicates": "domain,range", "max_tokens": 2000}))
    text = result["content"][0]["text"]
    assert "are traversable" in text          # "None of the requested predicates ... are traversable"
    assert "hasAssumption" in text            # and it lists what IS allowed


def test_get_evidence_tool_returns_citations_in_one_batch():
    result = _run(ra._get_evidence.handler(
        {"evidence_uris": [
            "http://learning.local/quantmodel#BlackScholesMerton_Evidence_BlackScholes1973",
            "http://learning.local/quantmodel#BlackScholesMerton_Evidence_Merton1973",
        ], "max_tokens": 3000}))
    text = result["content"][0]["text"]
    assert "Journal of Political Economy" in text
    assert "Bell Journal of Economics and Management Science" in text
    assert text.count("CONTEXT PACKET") == 1


def test_get_evidence_mcp_schema_requires_the_batch_field():
    schema = ra._get_evidence.input_schema
    # The batch, and only the batch. max_tokens was required here too until a
    # live run showed what a required-but-omittable argument costs; the handler
    # has always defaulted it.
    assert schema["required"] == ["evidence_uris"]
    assert "max_tokens" in schema["properties"]
    assert schema["properties"]["evidence_uris"]["type"] == "array"
    assert schema["properties"]["evidence_uris"]["maxItems"] == 6


def test_system_prompt_pins_authority_and_approved_path_call_policy():
    assert "typed Python record" in ra.SYSTEM_PROMPT
    assert "Do not write or infer authority tags" in ra.SYSTEM_PROMPT
    assert "at most ONE get_evidence call" in ra.SYSTEM_PROMPT
    assert "Never fetch the same evidence URI twice" in ra.SYSTEM_PROMPT
    assert "Do not add a standalone Note" in ra.SYSTEM_PROMPT
    assert "never inside Original Sources" in ra.SYSTEM_PROMPT
    assert "copy the returned labels and values" in ra.SYSTEM_PROMPT
    assert "internal tool handles, not answer content" in ra.SYSTEM_PROMPT
    assert "Select fact_ids only" in ra.SYSTEM_PROMPT
    assert "expands every selected bundle" in ra.SYSTEM_PROMPT
    assert "bound source role" in ra.SYSTEM_PROMPT


def test_final_answer_schema_exposes_only_fact_selection_and_typed_status():
    schema = ra.context_answer.ANSWER_OUTPUT_FORMAT["schema"]
    section = schema["properties"]["sections"]["items"]

    assert section["required"] == ["title", "fact_ids"]
    assert "text" not in section["properties"]
    assert schema["properties"]["status"]["properties"]["kind"]["enum"] == [
        "none", "no_context", "out_of_scope", "web",
    ]


def test_research_quant_model_tool_labels_draft_as_not_approved():
    result = _run(ra._research_quant_model.handler({"query": "Heston"}))
    text = result["content"][0]["text"]
    assert "NOT APPROVED" in text
    assert "(approved, project-specific" not in text


def test_research_quant_model_tool_is_honest_about_undocumented_models(monkeypatch):
    # None of the five offline evidence files matches this query, so
    # research_quant_model() would otherwise fall through to
    # research_via_agent() - a LIVE Claude-Agent-SDK + WebSearch call.
    # Forcing that to return None (as it would if the SDK were
    # unauthenticated) keeps this test deterministic and network-free
    # while still exercising the real "nothing found anywhere" path.
    import quant_model_agent as qma

    async def _no_live_research(model_name):
        return None

    monkeypatch.setattr(qma, "research_via_agent", _no_live_research)

    result = _run(ra._research_quant_model.handler({"query": "a totally fictional pricing model qwxyz123"}))
    text = result["content"][0]["text"]
    assert "not yet documented" in text.lower()
    # never fabricate: no equation/citation-shaped content for a model that doesn't exist
    assert "http" not in text


def test_research_quant_model_tool_preserves_temporary_failure(monkeypatch):
    """An unavailable collector is not misreported as absent literature."""
    import quant_model_agent as qma

    async def _temporary_failure(_model_name):
        return qma.rp.ResearchOutcome(
            status=qma.rp.ResearchStatus.TEMPORARILY_UNAVAILABLE,
            stage="evidence_collection",
            message="The evidence service timed out.",
            retryable=True,
            errors=[{"field": "definition", "reason": "collector_timeout"}],
            coverage={
                "roles_failed": {"mechanics": "collector_timeout"},
                "not_determined": ["definition"],
            },
        )

    monkeypatch.setattr(qma, "research_via_agent", _temporary_failure)

    result = _run(ra._research_quant_model.handler({
        "query": "a totally fictional pricing model qwxyz456",
    }))
    text = result["content"][0]["text"]

    assert "RESEARCH TEMPORARILY UNAVAILABLE" in text
    assert "Retryable: yes" in text
    assert "Failed stage: evidence_collection" in text
    assert "No draft was created" in text
    assert "NOT YET DOCUMENTED" not in text


def test_price_black_scholes_option_tool_executes_a_real_number():
    result = _run(ra._price_black_scholes_option.handler({
        "spot": 100.0, "strike": 105.0, "risk_free_rate": 0.03, "volatility": 0.25,
        "time_to_maturity": 0.75, "option_type": "call", "dividend_yield": 0.0,
    }))
    text = result["content"][0]["text"]
    assert "EXECUTED NUMERICAL RESULT" in text
    # the number in the tool's own output must match calling the pricer directly -
    # i.e. the tool is a thin pass-through, not a re-implementation that could drift.
    from quant_model_impl.black_scholes import black_scholes_price
    expected = black_scholes_price(100.0, 105.0, 0.03, 0.25, 0.75, 0.0, "call")
    assert f"{expected:.6f}" in text


def test_price_black_scholes_option_tool_reports_invalid_input_honestly():
    result = _run(ra._price_black_scholes_option.handler({
        "spot": -5.0, "strike": 105.0, "risk_free_rate": 0.03, "volatility": 0.25,
        "time_to_maturity": 0.75, "option_type": "call", "dividend_yield": 0.0,
    }))
    text = result["content"][0]["text"]
    assert "Could not price" in text


def test_run_prints_governed_research_result_and_suppresses_restatement(
    monkeypatch, capsys,
):
    captured_options = {}

    async def fake_query(prompt, options):
        captured_options["value"] = options
        yield AssistantMessage(
            content=[ToolUseBlock(
                id="research-1",
                name="mcp__quant_model__research_quant_model",
                input={"query": "Test model"},
            )],
            model="test",
        )
        yield UserMessage(content=[ToolResultBlock(
            tool_use_id="research-1",
            content=[{"type": "text", "text": "GOVERNED RESULT"}],
        )])
        yield AssistantMessage(
            content=[TextBlock(text="UNVALIDATED RESTATEMENT")], model="test",
        )
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1,
            is_error=False, num_turns=2, session_id="test-session",
            total_cost_usd=0.0, usage={"input_tokens": 1, "output_tokens": 1},
        )

    monkeypatch.setattr(ra, "query", fake_query)
    monkeypatch.setattr(ra.context_metrics, "new_run_id", lambda: "run-test")
    monkeypatch.setattr(ra.context_metrics, "set_run_id", lambda _run_id: None)
    monkeypatch.setattr(ra.context_metrics, "read_metrics", lambda: [])
    monkeypatch.setattr(ra.context_metrics, "append_run", lambda *_args, **_kwargs: None)

    asyncio.run(ra.run_retrieval("test question"))
    output = capsys.readouterr().out

    assert "[governed research result]\nGOVERNED RESULT" in output
    assert "UNVALIDATED RESTATEMENT" not in output
    assert captured_options["value"].extra_args == {"replay-user-messages": None}


def test_structured_output_is_the_last_thing_a_run_pays_for(monkeypatch, capsys):
    """The StructuredOutput call IS the answer, so the run stops there.

    context_answer renders the final Markdown from the fact ids that call
    carries; any prose Claude writes afterwards is discarded unread by the
    ResultMessage branch. Left to run, that discarded turn was the largest
    single line item in an approved-record lookup.
    """
    captured_options = {}

    async def fake_query(prompt, options):
        captured_options["value"] = options
        yield AssistantMessage(
            content=[ToolUseBlock(
                id="so-1", name="StructuredOutput",
                input={"sections": [], "status": {"kind": "none", "text": ""}},
            )],
            model="test",
        )
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1,
            is_error=False, num_turns=1, session_id="test-session",
            total_cost_usd=0.0, usage={"input_tokens": 1, "output_tokens": 1},
        )

    monkeypatch.setattr(ra, "query", fake_query)
    monkeypatch.setattr(ra.context_metrics, "new_run_id", lambda: "run-test")
    monkeypatch.setattr(ra.context_metrics, "set_run_id", lambda _run_id: None)
    monkeypatch.setattr(ra.context_metrics, "read_metrics", lambda: [])
    monkeypatch.setattr(ra.context_metrics, "append_run", lambda *_a, **_k: None)

    asyncio.run(ra.run_retrieval("test question"))

    matchers = {
        matcher.matcher
        for matcher in captured_options["value"].hooks["PostToolUse"]
    }
    assert matchers == {
        "mcp__quant_model__research_quant_model", "StructuredOutput",
    }


def test_the_answer_still_renders_when_stopping_drops_structured_output(
    monkeypatch, capsys,
):
    """Ending the run early must not cost us the answer.

    The payload is captured from the tool INPUT, so the console can render
    even if the SDK attaches no structured_output to a ResultMessage for a
    run that was stopped by a hook.
    """
    import context_answer

    async def fake_query(prompt, options):
        # run_retrieval resets the ledger on entry, so the packet has to be
        # built inside the run - exactly as the live tool call would.
        await ra._retrieve_context.handler({"query": "Black-Scholes model"})
        chosen = next(
            fact_id for fact_id, fact in context_answer.ANSWER_LEDGER.facts.items()
            if fact.predicate_label == "hasAssumption"
        )
        payload = {
            "sections": [{"title": "Assumptions", "fact_ids": [chosen]}],
            "status": {"kind": "none", "text": "", "source_urls": []},
        }
        hook = options.hooks["PostToolUse"][1].hooks[0]
        await hook({"tool_name": "StructuredOutput", "tool_input": payload},
                   "so-1", None)
        yield AssistantMessage(
            content=[ToolUseBlock(id="so-1", name="StructuredOutput", input=payload)],
            model="test",
        )
        # Deliberately no structured_output on the result message.
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1,
            is_error=False, num_turns=1, session_id="test-session",
            total_cost_usd=0.0, usage={"input_tokens": 1, "output_tokens": 1},
        )

    monkeypatch.setattr(ra, "query", fake_query)
    monkeypatch.setattr(ra.context_metrics, "new_run_id", lambda: "run-test")
    monkeypatch.setattr(ra.context_metrics, "set_run_id", lambda _run_id: None)
    monkeypatch.setattr(ra.context_metrics, "read_metrics", lambda: [])
    monkeypatch.setattr(ra.context_metrics, "append_run", lambda *_a, **_k: None)

    asyncio.run(ra.run_retrieval("tell me about the black scholes model"))
    output = capsys.readouterr().out

    assert "[claude says]" in output
    assert "assumes" in output


def test_no_tool_requires_a_parameter_it_tells_claude_to_omit():
    """The dict-shorthand schema marks EVERY key required.

    A live run followed retrieve_context's own instruction to omit max_tokens,
    had the call rejected, retried with max_tokens=4000, and truncated a packet
    that fits the profile budget with room to spare. expand_node carried the
    same contradiction: both its description and SYSTEM_PROMPT tell Claude to
    omit `predicates`, while the schema demanded it.
    """
    import claude_agent_sdk as sdk

    for tool_def in (ra._retrieve_context, ra._expand_node, ra._get_evidence,
                     ra._query_quant_model, ra._research_quant_model):
        schema = sdk._build_input_schema(tool_def)
        required = set(schema.get("required", []))
        haystack = (tool_def.description + " " + ra.SYSTEM_PROMPT).lower()
        for name in schema.get("properties", {}):
            if f"omit {name}" in haystack or f"optionally pass `{name}`" in haystack:
                assert name not in required, (
                    f"{tool_def.name} tells Claude to omit {name!r} but requires it"
                )


def test_retrieve_context_takes_no_budget_argument():
    """Its size comes from the query class, not from a guess made blind."""
    import claude_agent_sdk as sdk

    schema = sdk._build_input_schema(ra._retrieve_context)
    assert set(schema["properties"]) == {"query"}
    assert "max_tokens" not in ra._retrieve_context.description
