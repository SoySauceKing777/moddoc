"""Edge cases an offline stress probe found, each pinned so it cannot return.

Every case here is one the pipeline mishandled: a reply the JSON scanner
could not read, a label the URI rules crashed on after the research had been
paid for, an answer of "not applicable" recorded as a step called
NotApplicable, a step order stored as "1" that made a record unreadable.
"""

from __future__ import annotations

import asyncio
import json

import pytest

import model_graph as mg
import model_research as rs
import model_retrieval as mr
import model_schema as ms
from conftest import make_record


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Reading the one JSON object out of an agent's reply.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    '{"label":"X"}\n\nNote: field_hints uses {field: note} pairs.',
    'Using the shape {label, definition}: {"label":"X"}',
    '```json\n{"label":"X"}\n```\nDone.',
    '{"label":"X","definition":"uses {curly} notation"}',
])
def test_json_is_found_around_prose_braces(text):
    """The greedy first-to-last-brace match failed every one of these, and
    the coordinator reported no_json for a model it had identified."""
    assert rs.json_from_text(text)["label"] == "X"


def test_the_later_of_two_equal_objects_wins():
    assert rs.json_from_text('{"label":"A"} {"label":"B"}')["label"] == "B"


def test_a_truncated_object_is_not_an_answer():
    assert rs.json_from_text('{"label":"X","definition":"cut off') is None
    assert rs.json_from_text("") is None
    assert rs.json_from_text(None) is None


# ---------------------------------------------------------------------------
# The coordinator: one retry, typed failures.
# ---------------------------------------------------------------------------

GOOD = {"text": json.dumps({
    "label": "Fama-French three-factor model", "definition": "An asset pricing model.",
    "sketch": "Fama & French (1993)", "field_hints": {}, "citations": ["https://x.edu/ff"]}),
    "tools": ["WebSearch"], "cost_usd": 0.05}
NO_JSON = {"text": "The Fama-French three factor model is an asset pricing model.",
           "tools": ["WebSearch"], "cost_usd": 0.05}


def _agent(*responses):
    queue = list(responses)

    async def fake(prompt, *, system_prompt, budget, tools=None):
        return queue.pop(0)
    return fake


def test_the_coordinator_retries_one_malformed_reply(monkeypatch):
    """The run in the log: "fama-french 3 factor model", $0.05, no_json. The
    coordinator gates the whole run and had no retry at all."""
    monkeypatch.setattr(rs, "_call_agent", _agent(NO_JSON, GOOD))
    result = run(rs.run_coordinator("fama-french 3 factor model"))
    assert result["label"] == "Fama-French three-factor model"
    assert result["cost_usd"] == pytest.approx(0.10)


def test_the_coordinator_does_not_retry_a_usage_limit(monkeypatch):
    calls = []

    async def limited(prompt, *, system_prompt, budget, tools=None):
        calls.append(1)
        return {"text": "", "tools": [], "error": "agent_api_error:429",
                "api_error_status": 429, "cost_usd": 0.0}

    monkeypatch.setattr(rs, "_call_agent", limited)
    result = run(rs.run_coordinator("some model"))
    assert result["label"] is None and result["error"] == "agent_api_error:429"
    assert len(calls) == 1


def test_the_inner_object_of_a_truncated_reply_is_retried_not_misread(monkeypatch):
    """A truncated outer object leaves a complete inner one behind. Read as
    the answer it would say "no label" - a finding - instead of "try again"."""
    truncated = {"text": '{"label":"Fama","field_hints":{"inputs":"see the data library"}',
                 "tools": ["WebSearch"], "cost_usd": 0.01}
    monkeypatch.setattr(rs, "_call_agent", _agent(truncated, GOOD))
    assert run(rs.run_coordinator("ff"))["label"] == "Fama-French three-factor model"


def test_sdk_result_errors_are_typed_and_the_retry_policy_reads_them():
    cut_off = rs._typed_agent_error({"subtype": "error_max_turns", "detail": "x"})
    assert cut_off["error"] == "agent_max_turns" and rs._is_transient(cut_off)
    limit = rs._typed_agent_error({"subtype": "success", "api_error_status": 429})
    assert rs._is_session_limit(limit) and not rs._is_transient(limit)
    rejected = rs._typed_agent_error({"subtype": "success", "api_error_status": 400})
    assert not rs._is_transient(rejected)
    overloaded = rs._typed_agent_error({"subtype": "success", "api_error_status": 529})
    assert rs._is_transient(overloaded)
    assert rs._typed_agent_error(None) is None


# ---------------------------------------------------------------------------
# The run: refusals that cost nothing, labels that cannot crash it.
# ---------------------------------------------------------------------------

def _coordinator_returning(label):
    async def coordinator(name, *, progress=None):
        return {"label": label, "definition": "A model.", "sketch": label,
                "field_hints": {}, "cost_usd": 0.05}
    return coordinator


async def _gap_runner(label, field, *, rounds=None, quorum=None,
                      cross_examine_value=True, anchor=None, progress=None):
    return {"requested_field": field, "claims": [], "sources": [], "cost_usd": 0.0,
            "field_status": "not_found", "error": "no_consensus:below_quorum"}


def _complete_packet(field, value):
    source_id = f"aio-{field}"
    return {"requested_field": field, "field_status": "complete",
            "claims": [{"field": field, "value": value, "evidence_ref": source_id}],
            "sources": [{"id": source_id, "title": f"Overview of {field}",
                         "url": f"https://example.test/{field}",
                         "source_type": "AIOverview", "source_role": "discovery",
                         "claim_text": "Agreed."}],
            "consensus": {"agreement": 3, "rounds_run": 3, "confidence": "high",
                          "tier": "item_quorum"},
            "cost_usd": 0.1}


async def _complete_runner(label, field, **kwargs):
    if field == "sources":
        return _complete_packet("sources", [{
            "title": "The paper", "creators": "A", "year": 1990,
            "url": "https://doi.org/10.1/paper", "source_type": "Literature",
            "source_role": "original"}])
    return _complete_packet(field, [{"local_name": ms.pascal(field) + "Item",
                                     "label": field + " item",
                                     "definition": "one sentence"}])


@pytest.mark.parametrize("name", ["", "   ", None, "{}", "-- --"])
def test_a_name_with_nothing_to_identify_never_reaches_the_coordinator(name):
    calls = []

    async def coordinator(query, *, progress=None):
        calls.append(query)
        return {"label": "X", "cost_usd": 0.05}

    result = run(rs.research_model(name, coordinator_runner=coordinator,
                                   field_runner=_gap_runner))
    assert result["status"] == "unidentified"
    assert result["cost_usd"] == 0.0 and not calls


def test_unknown_fields_are_refused_before_anything_is_spent():
    calls = []

    async def coordinator(query, *, progress=None):
        calls.append(query)
        return {"label": "X", "cost_usd": 0.05}

    result = run(rs.research_model("heston", fields=["bogus", "inputs"],
                                   coordinator_runner=coordinator,
                                   field_runner=_gap_runner))
    assert result["status"] == "invalid_fields"
    assert result["unknown_fields"] == ["bogus"] and not calls


@pytest.mark.parametrize("label", ["3-Factor Model", "赫斯顿模型"])
def test_a_label_the_uri_rules_cannot_use_still_writes_a_record(label):
    """These raised at ASSEMBLY - after every field had been researched and
    paid for - and the run died with nothing written."""
    result = run(rs.research_model("query " + label,
                                   coordinator_runner=_coordinator_returning(label),
                                   field_runner=_gap_runner))
    assert result["status"] == "researched"
    mr.reset_cache()
    assert mr.get_model(label, visibility="any")["label"] == label


def test_digit_leading_and_unusable_labels_get_stable_local_names():
    assert mg.model_local_name("3-Factor Model") == "N3FactorModel"
    hashed = mg.model_local_name("赫斯顿模型")
    assert hashed.startswith("Model") and hashed == mg.model_local_name("赫斯顿模型 ")
    with pytest.raises(ValueError):
        mg.model_local_name("   ")


def test_an_unidentified_run_is_logged_with_its_spend():
    async def coordinator(query, *, progress=None):
        return {"label": None, "error": "coordinator_returned_no_json", "cost_usd": 0.05}

    run(rs.research_model("fama-french 3 factor model", coordinator_runner=coordinator,
                          field_runner=_gap_runner))
    entry = mg.read_research_log()[-1]
    assert entry["status"] == "unidentified"
    assert entry["error"] == "coordinator_returned_no_json"
    assert entry["cost_usd"] == 0.05


def test_a_model_the_coordinator_names_is_not_researched_twice():
    """The graph check asks about the QUERY. The coordinator's label may be a
    node already, under another spelling; researching it again paid for every
    field twice and overwrote the first record."""
    mg.write_record(make_record("Fama-French three-factor model"))
    mr.reset_cache()
    spawned = []

    async def runner(label, field, **kwargs):
        spawned.append(field)
        return await _gap_runner(label, field, **kwargs)

    result = run(rs.research_model(
        "ff3 factors", coordinator_runner=_coordinator_returning("Fama-French three-factor model"),
        field_runner=runner))
    assert result["status"] == "from_graph" and not spawned
    assert result["cost_usd"] == pytest.approx(0.05)
    assert len(mg.all_models(mg.load_draft())) == 1


# ---------------------------------------------------------------------------
# "Not applicable" is a verdict, never an item.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", [
    "not applicable", "N/A", "None", ["N/A", "none"],
    [{"local_name": "NotApplicable", "label": "not applicable"}],
    {"local_name": "None", "label": "N/A"},
])
def test_null_ish_answers_never_become_list_items(value):
    """A run recorded a calibration step called NotApplicable, and three
    rounds saying N/A reached quorum on it as a fact."""
    assert ms.coerce_value("calibration_methodology", value) is None
    assert ms.nullish_value(value)
    assert rs.round_keys("calibration_methodology", value) == {}


def test_a_real_item_beside_a_null_ish_one_survives():
    keyed = rs.round_keys("inputs", ["N/A", {"local_name": "SpotPrice"}])
    assert list(keyed) == ["spotprice"]
    assert ms.coerce_value("inputs", ["N/A", "spot price"])[0]["local_name"] == "SpotPrice"


def test_blank_items_are_garbage_not_a_verdict():
    """An empty name says nothing; only the words "not applicable" do."""
    assert not ms.nullish_value([{"local_name": "", "label": ""}])
    assert not ms.nullish_value(["", "  "])
    assert not ms.nullish_value([])
    assert not ms.nullish_value(None)


def test_a_cited_not_applicable_quorum_settles_the_field(monkeypatch):
    asked = []

    async def fake(model, field, question, anchor=None):
        asked.append(question)
        return {"question": question, "value": "not applicable",
                "answer": "Sigma is the only parameter and is inverted from one quote; "
                          "there is no calibration procedure.",
                "citations": ["https://doi.org/10.1/bs"], "cost_usd": 0.01}

    monkeypatch.setattr(rs, "run_overview", fake)
    packet = run(rs.research_field("Black-Scholes model", "calibration_methodology",
                                   rounds=10, cross_examine_value=False))
    assert packet["field_status"] == "not_applicable" and packet["not_applicable"]
    assert packet["claims"] == []
    assert packet["sources"][0]["url"] == "https://doi.org/10.1/bs"
    assert "found no calibration methodology" in packet["reason"]
    # The verdict stops the tranche loop the way convergence does.
    assert len(asked) < 10


def test_a_not_applicable_minority_does_not_beat_a_value(monkeypatch):
    sigma = [{"local_name": "Volatility", "label": "volatility"}]
    values = iter(["not applicable", sigma, sigma, sigma])

    async def fake(model, field, question, anchor=None):
        return {"question": question, "answer": "Sigma.", "value": next(values),
                "citations": ["https://x.test/1"], "cost_usd": 0.01}

    monkeypatch.setattr(rs, "run_overview", fake)
    packet = run(rs.research_field("Black-Scholes model", "calibration_parameters",
                                   rounds=4, cross_examine_value=False))
    assert packet["field_status"] == "complete"
    assert [one["local_name"] for one in packet["claims"][0]["value"]] == ["Volatility"]


def test_a_not_applicable_verdict_without_a_cited_page_is_not_admitted(monkeypatch):
    async def fake(model, field, question, anchor=None):
        return {"question": question, "answer": "None.", "value": "not applicable",
                "citations": [], "cost_usd": 0.01}

    monkeypatch.setattr(rs, "run_overview", fake)
    packet = run(rs.research_field("Black-Scholes model", "calibration_methodology",
                                   rounds=3, cross_examine_value=False))
    assert packet["field_status"] != "not_applicable"
    assert packet["claims"] == []


def test_the_run_writes_the_verdict_as_the_gap_kind_that_passes_approval():
    declined = [{"question": "Q", "answer": "None exists.", "value": None,
                 "not_applicable": True, "citations": ["https://x.test/na"]}] * 3

    async def runner(label, field, **kwargs):
        if field == "calibration_methodology":
            return rs.not_applicable_packet(label, field, declined,
                                            {"rounds_run": 3, "quorum": 2}, 0.03)
        return await _complete_runner(label, field, **kwargs)

    run(rs.research_model("black scholes",
                          coordinator_runner=_coordinator_returning("Black-Scholes model"),
                          field_runner=runner))
    mr.reset_cache()
    record = mr.get_model("Black-Scholes model", visibility="any")
    assert record["not_applicable"] == ["calibration_methodology"]
    assert "calibration_methodology" not in record["not_determined"]
    provenance = record["field_provenance"]["calibration_methodology"]
    assert provenance["consensus_tier"] == "not_applicable"
    assert "found no calibration methodology" in provenance["reason"]
    assert provenance["evidence"]
    assert ms.validate_record({**record, "review_status": "NeedsReview"},
                              stage="approval") == []
    status = ms.migrate_card(record)["field_status"]["calibration_methodology"]
    assert status["status"] == "not_applicable"
    assert "found no calibration methodology" in status["reason"]
    assert "not applicable" in mr.format_model(record)


def test_a_human_settled_field_is_not_overruled_by_the_verdict():
    mg.write_record(make_record("Settled model", not_determined=["calibration_methodology"]))
    steps = [{"local_name": "InvertQuote", "label": "invert one quote", "order": 1}]
    assert mg.set_field("Settled model", "calibration_methodology", steps,
                        entered_by="reviewer")["ok"]
    mr.reset_cache()
    declined = [{"question": "Q", "answer": "None.", "value": None,
                 "not_applicable": True, "citations": ["https://x.test/na"]}] * 3

    async def runner(label, field, **kwargs):
        return rs.not_applicable_packet(label, field, declined,
                                        {"rounds_run": 3, "quorum": 2}, 0.03)

    run(rs.research_model("Settled model", fields=["calibration_methodology"],
                          coordinator_runner=_coordinator_returning("Settled model"),
                          field_runner=runner, force=True))
    mr.reset_cache()
    record = mr.get_model("Settled model", visibility="any")
    assert [one["local_name"] for one in record["calibration_methodology"]] == ["InvertQuote"]
    assert "calibration_methodology" not in record["not_applicable"]


# ---------------------------------------------------------------------------
# Answer shapes a round is too expensive to lose to.
# ---------------------------------------------------------------------------

def test_a_wrapped_list_is_still_an_answer(monkeypatch):
    async def fake(model, field, question, anchor=None):
        return {"question": question, "answer": "Spot.",
                "value": {"items": [{"local_name": "SpotPrice", "label": "spot"}]},
                "citations": ["https://x.test/1"], "cost_usd": 0.01}

    monkeypatch.setattr(rs, "run_overview", fake)
    packet = run(rs.research_field("Heston model", "inputs", rounds=3,
                                   cross_examine_value=False))
    assert [one["local_name"] for one in packet["claims"][0]["value"]] == ["SpotPrice"]
    assert ms.unwrap_value("inputs", {"inputs": [1]}) == [1]
    assert ms.unwrap_value("inputs", {"a": 1, "b": [1]}) == {"a": 1, "b": [1]}


def test_citations_in_any_shape_are_read_as_urls():
    assert rs._citation_urls("https://x.org/p") == ["https://x.org/p"]
    assert rs._citation_urls([{"url": "https://x.org/p"}, "ftp://no", None, 3,
                              "https://x.org/p"]) == ["https://x.org/p"]
    assert rs._citation_urls(None) == []


def test_object_citations_do_not_crash_a_round(monkeypatch):
    async def fake(model, field, question, anchor=None):
        return {"question": question, "answer": "Spot.",
                "value": [{"local_name": "SpotPrice", "label": "spot"}],
                "citations": [{"url": "https://x.org/p"}], "cost_usd": 0.01}

    monkeypatch.setattr(rs, "run_overview", fake)
    packet = run(rs.research_field("Heston model", "inputs", rounds=3,
                                   cross_examine_value=False))
    assert packet["sources"][0]["url"] == "https://x.org/p"


def test_a_digit_leading_item_name_is_kept_rather_than_dropped():
    item = ms.coerce_value("inputs", [{"local_name": "2YSwapRate", "label": "2Y swap rate"}])[0]
    assert item["local_name"] == "N2YSwapRate" and item["label"] == "2Y swap rate"
    assert ms.local_name(None) == ""
    assert ms.local_name(None, fallback="spot price") == "SpotPrice"


def test_step_order_is_coerced_to_a_positive_integer():
    steps = ms.coerce_value("calibration_methodology", [
        {"local_name": "Fit", "label": "fit", "order": "2"},
        {"local_name": "Collect", "label": "collect", "order": 1.0}])
    assert {one["local_name"]: one["order"] for one in steps} == {"Fit": 2, "Collect": 1}
    # A step with no usable order leaves the list position as the only order.
    steps = ms.coerce_value("methodology", [
        {"local_name": "A", "label": "a", "order": True},
        {"local_name": "B", "label": "b", "order": "second"},
        {"local_name": "C", "label": "c", "order": 7}])
    assert [one["order"] for one in steps] == [1, 2, 3]


def test_a_string_order_already_in_the_graph_does_not_break_reading():
    """One item's order stored as "1" beside another's 2 made the record
    unreadable and took the whole workbench export down with it."""
    record = make_record("Order model")
    record["calibration_methodology"] = [
        {"local_name": "Fit", "label": "fit", "definition": "x", "order": 2},
        {"local_name": "Collect", "label": "collect", "definition": "x", "order": "1"}]
    mg.write_record(record)
    back = mg.read_record(mg.load_draft(), mg.model_uri("Order model"))
    assert [one["local_name"] for one in back["calibration_methodology"]] == ["Collect", "Fit"]
    assert any(model["label"] == "Order model" for model in mg.export_view_data()["models"])


def test_consensus_tolerates_rounds_that_are_not_objects():
    result = rs.resolve_consensus(
        "inputs", [None, "x", {"value": [{"local_name": "A"}]}], quorum=2)
    assert result["value"] is None and result["reason"] == "no_item_reached_quorum"


# ---------------------------------------------------------------------------
# Graph edits and retrieval.
# ---------------------------------------------------------------------------

def test_renaming_onto_an_existing_label_is_refused():
    """The old check compared the URI with itself and never fired, so a rename
    could leave two nodes answering to one name."""
    mg.write_record(make_record("Alpha model"))
    mg.write_record(make_record("Beta model"))
    result = mg.set_field("Alpha model", "label", "beta MODEL", entered_by="reviewer")
    assert not result["ok"] and "already exists" in result["error"]
    assert mg.set_field("Alpha model", "label", "Alpha prime model",
                        entered_by="reviewer")["ok"]
    assert len(mg.all_models(mg.load_draft())) == 2


def test_flagging_no_fields_is_refused():
    mg.write_record(make_record("Gap model"))
    assert not mg.set_gap("Gap model", [])["ok"]


def test_retrieval_tolerates_odd_queries_and_bare_records():
    mg.write_record(make_record("Real model"))
    mr.reset_cache()
    assert mr.get_model(123, visibility="any") is None
    assert mr.get_model(None, visibility="any") is None
    assert "(unlabelled record)" in mr.format_model({})
