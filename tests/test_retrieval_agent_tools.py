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
        {"query": "What does Black-Scholes-Merton assume?", "max_tokens": 4000}))
    text = result["content"][0]["text"]
    assert "CONTEXT PACKET" in text
    assert "asserted" in text or "entailed" in text


def test_retrieve_context_tool_withholds_draft_content():
    result = _run(ra._retrieve_context.handler({"query": "Heston", "max_tokens": 4000}))
    text = result["content"][0]["text"]
    assert "UNAPPROVED DRAFT EXISTS" in text
    assert "NOT canonical" in text


def test_retrieve_context_tool_reports_missing_model():
    result = _run(ra._retrieve_context.handler(
        {"query": "What is the Heath-Jarrow-Morton framework?", "max_tokens": 4000}))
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


def test_get_evidence_tool_returns_a_citation():
    result = _run(ra._get_evidence.handler(
        {"evidence_uri": "http://learning.local/quantmodel#BlackScholesMerton_Evidence_BlackScholes1973",
         "max_tokens": 2000}))
    text = result["content"][0]["text"]
    assert "Journal of Political Economy" in text or "Pricing of Options" in text


def test_research_quant_model_tool_labels_draft_as_not_approved():
    result = _run(ra._research_quant_model.handler({"query": "Heston"}))
    text = result["content"][0]["text"]
    assert "NOT APPROVED" in text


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
