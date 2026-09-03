# test_planner_agent.py
#
# Deterministic tests for PlannerAgent: the adapt_<engine>/no_valid_adaptation
# tool catalog is built correctly from discover_engines(), and every
# non-adaptation outcome (no tool call, explicit no_valid_adaptation,
# internal failure) leaves context.model safely at "UNKNOWN" rather than
# forcing a match. Whether the live judgment call is actually correct (does
# it recognize a genuine FX-via-Black-Scholes equivalence) isn't unit-
# testable any more than ModelAgent's own selection judgment is - both are
# verified live, not in this suite.

import agents.planner_agent as planner_module
from agents.planner_agent import PlannerAgent
from context import WorkflowContext
from pricing.engine import discover_engines


def _make_context():
    return WorkflowContext(
        user_query="price a 6-month EUR/USD FX call option",
        product="FX Option",
        model="UNKNOWN",
        model_reason="No exact engine match.",
        retrieved_context="Some ORE context.",
    )


def test_adapt_tool_built_per_engine(monkeypatch):
    captured = {}

    def fake_ask_claude_with_tools(prompt, server_name, tools, **kwargs):
        captured["tools"] = tools
        return [], "Nothing applies.", {"total_cost_usd": 0.0, "num_turns": 1}

    monkeypatch.setattr(planner_module, "ask_claude_with_tools", fake_ask_claude_with_tools)

    PlannerAgent().run(_make_context())

    tool_names = {t.name for t in captured["tools"]}
    engines = discover_engines()

    assert "no_valid_adaptation" in tool_names
    assert "search_quantlib_api" in tool_names
    for engine_name in engines:
        assert f"adapt_{planner_module._slugify(engine_name)}" in tool_names


def test_no_tool_call_leaves_model_unknown(monkeypatch):
    def fake_ask_claude_with_tools(prompt, server_name, tools, **kwargs):
        return [], "Nothing applies here.", {"total_cost_usd": 0.0, "num_turns": 1}

    monkeypatch.setattr(planner_module, "ask_claude_with_tools", fake_ask_claude_with_tools)

    context = PlannerAgent().run(_make_context())

    assert context.model == "UNKNOWN"
    assert context.engine_adaptation_note is None
    assert "Nothing applies here." in context.model_reason


def test_no_valid_adaptation_tool_call_leaves_model_unknown(monkeypatch):
    def fake_ask_claude_with_tools(prompt, server_name, tools, **kwargs):
        return (
            [("no_valid_adaptation", {"reason": "No engine matches.", "recommended_new_engine": "AnalyticBarrierEngine"})],
            "",
            {"total_cost_usd": 0.0, "num_turns": 1},
        )

    monkeypatch.setattr(planner_module, "ask_claude_with_tools", fake_ask_claude_with_tools)

    context = PlannerAgent().run(_make_context())

    assert context.model == "UNKNOWN"
    assert context.engine_adaptation_note is None
    assert "AnalyticBarrierEngine" in context.model_reason
    assert "No engine matches." in context.model_reason


def test_valid_adaptation_sets_model_and_note(monkeypatch):
    engines = discover_engines()
    real_engine_name = next(iter(engines))
    slug = planner_module._slugify(real_engine_name)
    mapping = "S=FX spot, K=FX strike, r=domestic rate, q=foreign rate, sigma=FX vol"

    def fake_ask_claude_with_tools(prompt, server_name, tools, **kwargs):
        return [(f"adapt_{slug}", {"mapping": mapping})], "", {"total_cost_usd": 0.0, "num_turns": 1}

    monkeypatch.setattr(planner_module, "ask_claude_with_tools", fake_ask_claude_with_tools)

    context = PlannerAgent().run(_make_context())

    assert context.model == real_engine_name
    assert context.engine_adaptation_note == mapping
    assert mapping in context.model_reason


def test_hallucinated_engine_name_is_ignored(monkeypatch):
    """A tool call naming an engine that isn't in tool_by_name (shouldn't be
    possible via the real SDK, since tool names are enumerated from
    discover_engines() itself, but this is the safety net if it ever were)
    must not be able to set context.model to something unregistered."""

    def fake_ask_claude_with_tools(prompt, server_name, tools, **kwargs):
        return [("adapt_not_a_real_engine", {"mapping": "bogus"})], "", {"total_cost_usd": 0.0, "num_turns": 1}

    monkeypatch.setattr(planner_module, "ask_claude_with_tools", fake_ask_claude_with_tools)

    context = PlannerAgent().run(_make_context())

    assert context.model == "UNKNOWN"
    assert context.engine_adaptation_note is None


def test_internal_failure_leaves_model_unknown(monkeypatch):
    def fake_ask_claude_with_tools(prompt, server_name, tools, **kwargs):
        raise RuntimeError("SDK unavailable")

    monkeypatch.setattr(planner_module, "ask_claude_with_tools", fake_ask_claude_with_tools)

    context = PlannerAgent().run(_make_context())

    assert context.model == "UNKNOWN"
    assert context.engine_adaptation_note is None
    assert any(entry.get("warning") == "planner_adaptation_unavailable" for entry in context.audit_trail)
