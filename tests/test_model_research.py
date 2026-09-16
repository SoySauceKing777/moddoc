"""The research pipeline: consensus, and the agent topology around it.

Everything here runs offline. The coordinator and the field agents are injected
as callables, exactly the way the live ones are called, so the topology is
exercised without a network call or a cent of spend.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

import model_graph as mg
import model_research as rs
import model_retrieval as mr
import model_schema as ms
from conftest import make_record


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Prompt tables.
# ---------------------------------------------------------------------------

def test_every_research_field_has_questions_and_a_protocol():
    assert set(rs.FIELD_QUESTIONS) == set(ms.RESEARCH_FIELDS)
    assert set(rs.ANSWER_PROTOCOL) == set(ms.RESEARCH_FIELDS)


def test_each_field_is_asked_in_genuinely_different_words():
    """Agreement between paraphrases is the only thing separating a stable fact
    from a sampling artefact. The same string three times measures nothing."""
    for field, questions in rs.FIELD_QUESTIONS.items():
        assert len(set(questions)) >= 3, field
        assert all("{model}" in one for one in questions), field


def test_the_list_fields_pin_the_naming_convention():
    """Item quorum counts by local_name. Without the convention in the prompt,
    two overviews calling the same parameter H and Hurst count as two."""
    for field in ms.LIST_FIELDS:
        assert "PascalCase" in rs.ANSWER_PROTOCOL[field]


# ---------------------------------------------------------------------------
# Consensus.
# ---------------------------------------------------------------------------

def test_a_majority_is_admitted():
    result = rs.build_consensus("label", ["Heston model", "Heston model", "Other"],
                                quorum=2)
    assert result["value"] == "Heston model" and result["reason"] == "majority"


def test_below_quorum_returns_no_value():
    result = rs.build_consensus("label", ["A", "B", "C"], quorum=2)
    assert result["value"] is None and result["reason"] == "below_quorum"


def test_a_tie_is_refused_rather_than_broken():
    """Breaking a tie by taking the first answer throws away the only check
    this path has."""
    result = rs.build_consensus("label", ["A", "A", "B", "B"], quorum=2)
    assert result["value"] is None and result["reason"] == "tied_answers"


def test_no_round_answering_is_distinct_from_disagreement():
    result = rs.build_consensus("label", [None, None, None], quorum=2)
    assert result["reason"] == "no_round_answered"


def test_list_fields_take_the_quorum_item_by_item():
    """Three overviews rarely return the identical list, but the items that
    matter appear in all three. Intersecting at quorum is what makes repetition
    useful rather than merely expensive."""
    rounds = [
        [{"local_name": "Volatility"}, {"local_name": "MeanReversionSpeed"}],
        [{"local_name": "Volatility"}, {"local_name": "Correlation"}],
        [{"local_name": "Volatility"}, {"local_name": "MeanReversionSpeed"}],
    ]
    result = rs.build_consensus("calibration_parameters", rounds, quorum=2)
    names = [one["local_name"] for one in result["value"]]
    assert names == ["Volatility", "MeanReversionSpeed"]
    assert "Correlation" not in names


def test_a_qualifier_prefixed_item_merges_with_the_plain_one():
    """HJM returned Volatility and FactorVolatility for the same quantity, so
    neither reached quorum and the model lost a parameter."""
    rounds = [[{"local_name": "Volatility"}], [{"local_name": "FactorVolatility"}]]
    result = rs.build_consensus("calibration_parameters", rounds, quorum=2)
    assert result["value"] and len(result["value"]) == 1


def test_mean_reversion_speed_and_level_stay_apart():
    """The negative control. A matcher loose enough to merge the pair above
    must not merge this one - they are different parameters."""
    rounds = [[{"local_name": "MeanReversionSpeed"}],
              [{"local_name": "MeanReversionLevel"}]]
    result = rs.build_consensus("calibration_parameters", rounds, quorum=2)
    assert result["value"] is None


def test_option_price_does_not_merge_with_european_put_option_price():
    rounds = [[{"local_name": "OptionPrice"}],
              [{"local_name": "EuropeanPutOptionPrice"}]]
    result = rs.build_consensus("outputs", rounds, quorum=2)
    assert result["value"] is None


def test_accents_and_case_fold_before_counting():
    rounds = [[{"local_name": "Lévy process"}], [{"local_name": "levy Process"}]]
    result = rs.build_consensus("assumptions", rounds, quorum=2)
    assert result["value"] and len(result["value"]) == 1


def test_free_text_agreement_is_measured_by_overlap_not_equality():
    """Two overviews will never define a model in the same words, so exact-key
    counting would report unanimous disagreement on every definition."""
    result = rs.build_consensus("definition", [
        "A stochastic volatility model where variance follows a CIR process.",
        "A stochastic volatility model in which the variance follows a CIR process.",
    ], quorum=2)
    assert result["value"] is not None


def test_sources_agree_by_url_not_by_title_wording():
    rounds = [[{"title": "The Pricing of Options", "url": "https://doi.org/10.1/a"}],
              [{"title": "Pricing of Options and Corporate Liabilities",
                "url": "https://doi.org/10.1/a"}]]
    result = rs.build_consensus("sources", rounds, quorum=2)
    assert result["value"] and len(result["value"]) == 1


# ---------------------------------------------------------------------------
# Packet assembly.
# ---------------------------------------------------------------------------

def _round(value, answer="The answer.", citations=("https://doi.org/10.1/x",)):
    return {"question": "Q?", "answer": answer, "value": value,
            "citations": list(citations)}


def test_one_source_is_written_not_one_per_round():
    """The rounds are re-askings of a single kind of source. Inflating them
    into three citations would overstate the evidence exactly where it is
    weakest."""
    rounds = [_round([{"local_name": "SpotPrice"}]) for _ in range(3)]
    consensus = rs.build_consensus("inputs", [one["value"] for one in rounds], quorum=2)
    packet = rs.build_packet("Heston model", "inputs", consensus, rounds)
    assert len(packet["sources"]) == 1
    assert packet["sources"][0]["source_type"] == "AIOverview"


def test_the_consensus_count_is_legible_in_the_claim_text():
    """A reviewer must be able to tell a 3-of-3 from a bare 2-of-3."""
    rounds = [_round([{"local_name": "SpotPrice"}]) for _ in range(3)]
    consensus = rs.build_consensus("inputs", [one["value"] for one in rounds], quorum=2)
    packet = rs.build_packet("Heston model", "inputs", consensus, rounds)
    assert "3 of 3" in packet["sources"][0]["claim_text"]


def test_the_questions_stay_out_of_the_title_and_the_claim_text():
    """A field must not pass its own check on the strength of having been
    asked. The questions are recorded on the source, where nothing mistakes a
    question for an answer."""
    rounds = [_round([{"local_name": "SpotPrice"}]) for _ in range(2)]
    consensus = rs.build_consensus("inputs", [one["value"] for one in rounds], quorum=2)
    packet = rs.build_packet("Heston model", "inputs", consensus, rounds)
    source = packet["sources"][0]
    assert "Q?" not in source["title"] and "Q?" not in source["claim_text"]
    assert source["overview_questions"]


def test_a_round_citing_nothing_yields_no_packet():
    rounds = [_round([{"local_name": "SpotPrice"}], citations=[]) for _ in range(3)]
    consensus = rs.build_consensus("inputs", [one["value"] for one in rounds], quorum=2)
    packet = rs.build_packet("Heston model", "inputs", consensus, rounds)
    assert packet["error"] == "no_cited_page"


def test_a_doi_is_preferred_over_a_preprint_mirror():
    """Whichever page is listed first becomes the URL a reviewer opens."""
    assert rs.preferred_citation([
        "https://example.com/preprint", "https://doi.org/10.1/real"]) \
        == "https://doi.org/10.1/real"


# ---------------------------------------------------------------------------
# The field agent.
# ---------------------------------------------------------------------------

def _overview(value, error=None, citations=("https://doi.org/10.1/x",)):
    if error:
        return {"question": "Q?", "value": None, "error": error}
    return {"question": "Q?", "answer": "The answer.", "value": value,
            "citations": list(citations), "cost_usd": 0.06}


def test_each_phrasing_is_asked_exactly_once(monkeypatch):
    asked = []

    async def fake(model, field, question, anchor=None):
        asked.append(question)
        return _overview([{"local_name": "SpotPrice", "label": "spot"}])

    monkeypatch.setattr(rs, "run_overview", fake)
    run(rs.research_field("Heston model", "inputs", rounds=3, cross_examine_value=False))
    assert len(asked) == 3 and len(set(asked)) == 3


def test_high_confidence_defaults_use_ten_rounds_and_six_item_quorum():
    assert rs.ROUNDS == 10
    assert rs.QUORUM == 6
    assert rs.XEXAM_ROUNDS == 2
    assert len(rs.FIELD_QUESTIONS["calibration_parameters"]) == 10


def test_item_cross_examination_preserves_supported_items(monkeypatch):
    async def collect(model, field, question, anchor=None):
        return _overview([
            {"local_name": "Kappa", "label": "mean reversion speed"},
            {"local_name": "Theta", "label": "long-run variance"},
        ], citations=("https://journal.example/a", "https://university.example/b"))

    async def examine(model, field, item, *, challenge, anchor=None):
        status = "disputed" if item["local_name"] == "Theta" else "supported"
        verdict = "unsupported" if status == "disputed" else "supported"
        return {"verdict": verdict, "reason": verdict,
                "verified_url": "https://journal.example/a", "value": verdict}

    monkeypatch.setattr(rs, "run_overview", collect)
    monkeypatch.setattr(rs, "cross_examine_item", examine)
    packet = run(rs.research_field(
        "Heston model", "calibration_parameters", rounds=10, quorum=6))

    names = [one["local_name"] for one in packet["claims"][0]["value"]]
    assert names == ["Kappa"]
    assert packet["cross_examination_status"] == "partial"
    assert {one["status"] for one in packet["item_reviews"]} == {"supported", "disputed"}


def test_all_items_disputed_leave_an_invalid_evidence_gap(monkeypatch):
    async def collect(model, field, question, anchor=None):
        return _overview([{"local_name": "Theta", "label": "long-run variance"}])

    async def examine(model, field, item, *, challenge, anchor=None):
        return {"verdict": "unsupported", "reason": "contradicted",
                "verified_url": "https://journal.example/a", "value": "unsupported"}

    monkeypatch.setattr(rs, "run_overview", collect)
    monkeypatch.setattr(rs, "cross_examine_item", examine)
    packet = run(rs.research_field(
        "Heston model", "calibration_parameters", rounds=10, quorum=6))
    assert packet["claims"] == []
    assert packet["error"] == "cross_examination_no_supported_items"


def test_cache_protocol_version_rejects_old_envelopes(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "CACHE_DIR", tmp_path)
    path = rs._cache_path("overview", {"question": "old"})
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": "model-research-v1",
                                "cached_at": time.time(),
                                "payload": {"value": ["old"]}}),
                    encoding="utf-8")
    assert rs.read_cache("overview", {"question": "old"}) is None


def test_disagreement_leaves_a_gap_rather_than_a_value(monkeypatch):
    values = iter([[{"local_name": "A"}], [{"local_name": "B"}], [{"local_name": "C"}]])

    async def fake(model, field, question, anchor=None):
        return _overview(next(values))

    monkeypatch.setattr(rs, "run_overview", fake)
    packet = run(rs.research_field("Heston model", "inputs", rounds=3,
                                   cross_examine_value=False))
    assert packet["claims"] == []
    assert packet["field_status"] == ms.FieldStatus.NOT_FOUND.value


def test_every_round_erroring_is_a_temporary_failure_worth_retrying(monkeypatch):
    """Rounds that answered and disagreed is a finding; retrying it just spends
    money to reach the same honest gap. Every round failing is different."""
    async def fake(model, field, question, anchor=None):
        return _overview(None, error="overview_timeout")

    monkeypatch.setattr(rs, "run_overview", fake)
    packet = run(rs.research_field("Heston model", "inputs", rounds=3,
                                   cross_examine_value=False))
    assert packet["field_status"] == ms.FieldStatus.TEMPORARY_FAILURE.value


def test_a_successful_cross_examination_keeps_the_value(monkeypatch):
    async def fake(model, field, question, anchor=None):
        return _overview([{"local_name": "SpotPrice", "label": "spot"}])

    async def agree(model, field, value, anchor=None):
        return {"verdict": "supported", "reason": "AGREE", "verified_url": ""}

    monkeypatch.setattr(rs, "run_overview", fake)
    monkeypatch.setattr(rs, "cross_examine", agree)
    packet = run(rs.research_field("Heston model", "inputs", rounds=3))
    assert packet["claims"] and packet["cross_examination"]["verdict"] == "supported"


def test_a_contrary_question_that_succeeds_overturns_the_consensus(monkeypatch):
    """The field stays a declared gap rather than being written on a basis the
    pipeline itself just contradicted."""
    async def fake(model, field, question, anchor=None):
        return _overview([{"local_name": "SpotPrice", "label": "spot"}])

    async def disagree(model, field, value, anchor=None):
        return {"verdict": "unsupported", "reason": "DISAGREE", "verified_url": ""}

    monkeypatch.setattr(rs, "run_overview", fake)
    monkeypatch.setattr(rs, "cross_examine", disagree)
    packet = run(rs.research_field("Heston model", "inputs", rounds=3))
    assert packet["claims"] == []
    assert packet["error"] == "cross_examination_disagreed"


def test_an_unsupported_field_asks_nothing(monkeypatch):
    async def fake(model, field, question, anchor=None):
        raise AssertionError("must not be asked")

    monkeypatch.setattr(rs, "run_overview", fake)
    packet = run(rs.research_field("Heston model", "model_family"))
    assert packet["field_status"] == ms.FieldStatus.NOT_APPLICABLE.value


def test_a_value_the_admission_gate_rejects_never_reaches_the_graph(monkeypatch):
    async def fake(model, field, question, anchor=None):
        return _overview("a sentence rather than the list the contract asked for")

    monkeypatch.setattr(rs, "run_overview", fake)
    packet = run(rs.research_field("Heston model", "inputs", rounds=3,
                                   cross_examine_value=False))
    assert packet["claims"] == []


# ---------------------------------------------------------------------------
# The topology.
# ---------------------------------------------------------------------------

def _packet(field, value, *, cost=0.18, agreement=2, verdict="supported"):
    return {"requested_field": field, "field_status": "complete", "cost_usd": cost,
            "claims": [{"field": field, "value": value, "evidence_ref": f"aio-{field}"}],
            "sources": [{"id": f"aio-{field}", "title": f"AI Overview: {field}",
                         "creators": rs.AIO_CREATOR, "url": "https://doi.org/10.1/x",
                         "source_type": "AIOverview", "source_role": "discovery",
                         "claim_text": f"about {field}", "retrieval_date": "2026-09-14"}],
            "consensus": {"agreement": agreement, "rounds_run": 3},
            "cross_examination": {"verdict": verdict}}


async def _coordinator(name, *, progress=None):
    return {"label": "Derman-Kani implied binomial tree",
            "definition": "A local-volatility binomial tree fitted to option prices.",
            "sketch": "Derman & Kani (1994) implied binomial tree - local volatility",
            "field_hints": {}, "cost_usd": 0.14}


def _field_runner(spawned, *, fail=(), gap=()):
    async def runner(label, field, *, rounds=None, quorum=None,
                     cross_examine_value=True, anchor=None, progress=None):
        spawned.append(field)
        if field in fail:
            raise RuntimeError("this agent dies")
        if field in gap:
            return {"requested_field": field, "claims": [], "sources": [],
                    "cost_usd": 0.05, "field_status": "not_found",
                    "error": "no_consensus:below_quorum"}
        if field == "sources":
            return _packet("sources", [{"title": "The Volatility Smile",
                                        "creators": "Derman, Kani", "year": 1994,
                                        "url": "https://doi.org/10.1/dk",
                                        "source_type": "Literature",
                                        "source_role": "original"}])
        if field == "instruments":
            return _packet(field, [{"local_name": "EquityOption",
                                    "label": "equity option"}])
        return _packet(field, [{"local_name": ms.pascal(field) + "Item",
                                "label": field + " item",
                                "definition": "one sentence"}])
    return runner


def test_one_agent_is_spawned_per_field_exactly_once():
    spawned = []
    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=_field_runner(spawned)))
    assert sorted(spawned) == sorted(ms.RESEARCH_FIELDS)
    assert len(spawned) == len(set(spawned))


def test_a_field_agent_that_dies_costs_one_gap_and_nothing_else():
    """Isolation is the point. One field's failure must never corrupt a sibling
    or fail the model."""
    spawned = []
    result = run(rs.research_model(
        "derman kani", coordinator_runner=_coordinator,
        field_runner=_field_runner(spawned, fail=("limitations",))))
    assert result["gaps"] == ["limitations"]
    assert len(result["fields_researched"]) == len(ms.RESEARCH_FIELDS) - 1

    record = mr.get_model("Derman-Kani implied binomial tree", visibility="any")
    assert record["limitations"] == []
    assert record["assumptions"], "a sibling field was lost"


def test_the_coordinator_cannot_write_a_value_or_a_not_applicable_marker():
    """The direct guard against the failure that already happened: a specialist
    died, the coordinator filled the field from its own priors, and the record
    passed validation looking fully researched."""
    async def overreaching(name, *, progress=None):
        return {**await _coordinator(name),
                "calibration_parameters": [{"local_name": "Bogus", "label": "bogus"}],
                "field_hints": {"calibration_parameters": "not applicable"}}

    spawned = []
    run(rs.research_model("derman kani", coordinator_runner=overreaching,
                          field_runner=_field_runner(spawned)))
    record = mr.get_model("Derman-Kani implied binomial tree", visibility="any")
    assert "bogus" not in {one["label"] for one in record["calibration_parameters"]}
    assert "calibration_parameters" not in record["not_applicable"]
    # and the field was still dispatched to its own agent
    assert "calibration_parameters" in spawned


def test_the_identity_anchor_reaches_every_field_agent():
    """A field agent handed the sketch cannot drift onto a model that merely
    shares a name or an author halfway through its three questions."""
    seen = []

    async def runner(label, field, *, rounds=None, quorum=None,
                     cross_examine_value=True, anchor=None, progress=None):
        seen.append((field, (anchor or {}).get("sketch")))
        return _packet(field, [{"local_name": "Item", "label": "item"}])

    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=runner))
    assert len(seen) == len(ms.RESEARCH_FIELDS)
    assert all("Derman" in sketch for _, sketch in seen)


def test_an_unidentified_model_writes_nothing():
    async def lost(name, *, progress=None):
        return {"label": None, "error": "model_not_identified", "cost_usd": 0.05}

    spawned = []
    result = run(rs.research_model("a model that does not exist",
                                   coordinator_runner=lost,
                                   field_runner=_field_runner(spawned)))
    assert result["status"] == "unidentified"
    assert spawned == []
    assert mg.all_models(mg.load_draft()) == []


def test_the_budget_ceiling_stops_spawning_and_declares_the_rest():
    """An unreached field is a declared gap, never a silent omission."""
    spawned = []

    async def pricey(label, field, **kwargs):
        spawned.append(field)
        return _packet(field, [{"local_name": "Item", "label": "item"}], cost=1.0)

    result = run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                                   field_runner=pricey, budget=2.0))
    assert result["budget_exhausted"]

    # The invariant is that nothing is SILENTLY absent. A field the budget never
    # reached is either declared a gap or genuinely populated - never blank and
    # unmentioned.
    record = mr.get_model("Derman-Kani implied binomial tree", visibility="any")
    for field in result["budget_exhausted"]:
        assert field in result["gaps"] or record.get(field), field
    assert ms.validate_record(record, stage="draft") == []


def test_every_field_contributes_its_source_and_none_erases_another():
    """`sources` runs last and its VALUE is sources. Assigning instead of
    merging let it wipe the per-field evidence."""
    spawned = []
    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=_field_runner(spawned)))
    record = mr.get_model("Derman-Kani implied binomial tree", visibility="any")
    kinds = {one["source_type"] for one in record["sources"]}
    assert {"AIOverview", "Literature"} <= kinds


def test_provenance_records_how_each_field_was_established():
    spawned = []
    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=_field_runner(spawned)))
    record = mr.get_model("Derman-Kani implied binomial tree", visibility="any")
    provenance = record["field_provenance"]["equations"]
    assert provenance["agreement"] == 2 and provenance["rounds_run"] == 3
    assert provenance["verdict"] == "supported" and provenance["method"] == "agent"
    assert provenance["evidence"]


def test_shared_instruments_keep_model_specific_evidence_on_the_field_provenance():
    spawned = []
    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=_field_runner(spawned)))
    record = mr.get_model("Derman-Kani implied binomial tree", visibility="any")
    assert record["field_provenance"]["instruments"]["evidence"]


# ---------------------------------------------------------------------------
# The graph check - the guarantee that you pay for a model once.
# ---------------------------------------------------------------------------

def test_a_complete_node_spawns_nothing_on_a_second_query():
    spawned = []
    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=_field_runner(spawned)))
    spawned.clear()

    async def forbidden(*args, **kwargs):
        raise AssertionError("a complete node must not reach an agent")

    result = run(rs.research_model("derman kani", coordinator_runner=forbidden,
                                   field_runner=forbidden))
    assert result["status"] == "from_graph"
    assert result["agents_spawned"] == 0 and result["cost_usd"] == 0.0
    assert spawned == []


def test_a_rerun_researches_only_the_fields_still_missing():
    """Resumability falls out of the gap markers: the worklist is the gaps."""
    first = []
    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=_field_runner(first, gap=("assumptions",
                                                                 "limitations"))))
    second = []
    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=_field_runner(second)))
    assert sorted(second) == ["assumptions", "limitations"]


def test_refine_is_the_same_path_over_a_restricted_worklist():
    spawned = []
    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=_field_runner(spawned, gap=("limitations",))))
    spawned.clear()
    result = run(rs.refine("derman kani", field="limitations",
                           coordinator_runner=_coordinator,
                           field_runner=_field_runner(spawned)))
    assert spawned == ["limitations"]
    assert result["gaps"] == [] and result["review_status"] == "NeedsReview"


def test_force_re_researches_a_complete_node():
    spawned = []
    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=_field_runner(spawned)))
    spawned.clear()
    run(rs.research_model("derman kani", force=True, coordinator_runner=_coordinator,
                          field_runner=_field_runner(spawned)))
    assert sorted(spawned) == sorted(ms.RESEARCH_FIELDS)


def test_a_researched_model_lands_as_needs_review_with_its_gaps_declared():
    spawned = []
    result = run(rs.research_model(
        "derman kani", coordinator_runner=_coordinator,
        field_runner=_field_runner(spawned, gap=("limitations",))))
    assert result["review_status"] == "NeedsReview"
    assert result["gaps"] == ["limitations"]
    assert ms.validate_record(
        mr.get_model("Derman-Kani implied binomial tree", visibility="any"),
        stage="draft") == []


def test_a_batch_survives_one_model_failing():
    async def explode(name, *, progress=None):
        if "bad" in name:
            raise RuntimeError("boom")
        return await _coordinator(name)

    spawned = []
    results = run(rs.batch(["bad model", "derman kani"],
                           coordinator_runner=explode,
                           field_runner=_field_runner(spawned)))
    assert results[0]["status"] == "error"
    assert results[1]["status"] == "researched"


# ---------------------------------------------------------------------------
# Caching.
# ---------------------------------------------------------------------------

def test_only_findings_are_cached_never_failures():
    """A cached "we found nothing" froze the backlog for a week once: the field
    came back not_found in 1.6s and no prompt change could reach it."""
    key = {"model": "x", "field": "inputs"}
    rs.write_cache("overview", key, {"value": None, "error": "overview_timeout"})
    assert rs.read_cache("overview", key) is None

    rs.write_cache("overview", key, {"value": [{"local_name": "SpotPrice"}]})
    assert rs.read_cache("overview", key) is not None


def test_a_cached_answer_is_keyed_to_the_exact_question_asked():
    """An answer given under a different protocol answers a different
    question."""
    rs.write_cache("overview", {"model": "x", "field": "inputs", "question": "A"},
                   {"value": [1]})
    assert rs.read_cache("overview", {"model": "x", "field": "inputs",
                                      "question": "B"}) is None


# ---------------------------------------------------------------------------
# Equations: admitted on a cited formula, not on three paraphrases agreeing.
# ---------------------------------------------------------------------------

def test_three_different_correct_equations_are_all_kept():
    """The live failure this rule exists for. Asked three ways, Black-Scholes
    came back as the GBM SDE, the pricing PDE and the closed-form call formula.
    All three are right, none reached a 2-of-3 quorum, and the field the user
    asked for first came back empty."""
    rounds = [
        [{"local_name": "StockPriceDynamics", "label": "GBM SDE",
          "latex": r"dS = \mu S dt + \sigma S dW"}],
        [{"local_name": "BlackScholesPDE", "label": "the pricing PDE",
          "latex": r"\partial_t f + r S \partial_S f = r f"}],
        [{"local_name": "CallPriceFormula", "label": "call formula",
          "latex": "C = S N(d_1) - K e^{-rT} N(d_2)"}],
    ]
    result = rs.build_consensus("equations", rounds, quorum=2)
    assert result["reason"] == "cited_formula"
    assert len(result["value"]) == 3


def test_an_equation_with_no_formula_shown_is_still_refused():
    """The gate did not disappear: the item must carry LaTeX an overview
    actually saw on a page."""
    result = rs.build_consensus(
        "equations", [[{"local_name": "Something", "label": "some equation"}]],
        quorum=2)
    assert result["value"] is None
    assert result["reason"] == "no_item_showed_a_formula"


def test_parameters_still_require_a_real_quorum():
    """The equations exception must not leak into the fields where the LIST is
    the claim."""
    result = rs.build_consensus(
        "calibration_parameters",
        [[{"local_name": "Alpha"}], [{"local_name": "Beta"}]], quorum=2)
    assert result["value"] is None


def test_the_two_concurrency_bounds_keep_sessions_in_hand():
    """One overview call takes ~100s alone. Nine in flight contended badly
    enough that a whole field timed out with every round unanswered."""
    assert rs.FIELD_CONCURRENCY * rs.ROUND_CONCURRENCY <= 6
    assert rs.TIMEOUT_SECONDS >= 240


def test_a_vaguely_similar_record_does_not_suppress_research():
    """The graph check asks "is this exact model already here?", not "is
    anything in here vaguely like it?"."""
    spawned = []
    run(rs.research_model("derman kani", coordinator_runner=_coordinator,
                          field_runner=_field_runner(spawned)))
    spawned.clear()

    async def other(name, *, progress=None):
        return {"label": "Vanilla interest rate swap",
                "definition": "Discounted cash flow valuation of a swap.",
                "sketch": "the vanilla fixed-for-floating interest rate swap",
                "field_hints": {}, "cost_usd": 0.1}

    result = run(rs.research_model("vanilla interest rate swap valuation model",
                                   coordinator_runner=other,
                                   field_runner=_field_runner(spawned)))
    assert result["status"] == "researched"
    assert result["model"] == "Vanilla interest rate swap"
    assert len(spawned) == len(ms.RESEARCH_FIELDS)


def test_a_failed_sources_agent_does_not_contradict_the_evidence_other_fields_cited():
    """A gap is a field that ended up EMPTY, not merely one whose agent failed.
    The sources agent looks for the canonical literature; when it fails but the
    other seven fields have each contributed cited evidence, the record does
    cite sources. Declaring a gap anyway wrote a record carrying a value and a
    gap marker on the same field - one the validator correctly refuses, so the
    run persisted a draft it had itself invalidated."""
    spawned = []
    result = run(rs.research_model(
        "derman kani", coordinator_runner=_coordinator,
        field_runner=_field_runner(spawned, gap=("sources",))))

    record = mr.get_model("Derman-Kani implied binomial tree", visibility="any")
    assert record["sources"], "other fields' evidence should still be cited"
    assert "sources" not in record["not_determined"]
    assert result["issues"] == []
    assert ms.validate_record(record, stage="draft") == []


def test_a_field_that_is_genuinely_empty_is_still_declared():
    """The fix must not turn every failure into silence."""
    spawned = []
    result = run(rs.research_model(
        "derman kani", coordinator_runner=_coordinator,
        field_runner=_field_runner(spawned, gap=("limitations",))))
    assert "limitations" in result["gaps"]
