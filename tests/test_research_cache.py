"""Deterministic tests for research checkpoints and source normalization."""

from __future__ import annotations

import asyncio
import json

from rdflib import RDF

import quant_model_agent as qma
import quant_model_graph as qmg
import quant_model_refiner as refiner


def _source(**overrides):
    source = {
        "id": "paper-1",
        "title": "A Model Paper",
        "creators": "A. Author",
        "year": 2000,
        "venue": "Journal",
        "pages": "1-10",
        "url": "https://example.test/paper",
        "source_type": "PeerReviewedPaper",
        "retrieval_date": "2026-09-10",
        "claim_text": "Defines the model.",
    }
    source.update(overrides)
    return source


def _complete_record():
    return {
        "model_key": "cache-test-model",
        "uri_local_name": "CacheTestModel",
        "label": "Cache test model",
        "definition": "A test model.",
        "rdf_types": ["PricingModel"],
        "model_family": "TestModelFamily",
        "numerical_method": "TestNumericalMethod",
        "requires_exercise_convention": "fibo-sec-dbt-ex:EuropeanExerciseConvention",
        "supports_early_exercise": False,
        "inputs": [{"local_name": "Input", "label": "input", "definition": "An input."}],
        "outputs": [{"local_name": "Output", "label": "output", "definition": "An output."}],
        "assumptions": [{"local_name": "Assumption", "label": "assumption",
                         "definition": "An assumption.", "evidence_ref": "paper-1"}],
        "limitations": [{"local_name": "Limitation", "label": "limitation",
                         "definition": "A limitation.", "evidence_ref": "paper-1"}],
        "equations": [{"local_name": "Equation", "label": "equation",
                       "qualitative_only": True, "evidence_ref": "paper-1"}],
        "calibration_parameters": [],
        "implementation": {"available": False},
        "sources": [_source(title="Cache Test Model Paper",
                            claim_text="Defines the Cache test model.")],
        "not_determined": [],
    }


def test_compiler_cache_record_rejects_an_unproven_early_exercise_boolean():
    record = _complete_record()
    record["drafted_by"] = "deterministic-research-compiler"

    assert (
        "unsupported_semantics:supports_early_exercise"
        in qma._research_record_issues(record)
    )


def test_research_cache_round_trip_and_expiry(tmp_path, monkeypatch):
    monkeypatch.setattr(qma, "RESEARCH_CACHE_DIR", tmp_path)
    monkeypatch.setattr(qma, "RESEARCH_CACHE_TTL_SECONDS", 10)
    clock = {"now": 1000.0}
    monkeypatch.setattr(qma.time, "time", lambda: clock["now"])

    key = {"model": "test", "role": "identity"}
    # A payload carrying a real claim: an empty one is deliberately not cached
    # at all, which test_an_empty_result_is_never_cached covers. This test is
    # about the round trip and the TTL.
    packet = {"claims": [{"field": "label", "value": "Test"}], "sources": []}
    qma._write_research_cache("specialist", key, packet)
    assert qma._read_research_cache("specialist", key) == packet

    clock["now"] = 1011.0
    assert qma._read_research_cache("specialist", key) is None


def test_specialist_cache_hit_skips_agent_process(tmp_path, monkeypatch):
    """The name is now enforced rather than implied.

    On a cache MISS _run_research_specialist falls through to a live
    claude_agent_sdk query with WebSearch and the Consensus MCP server - billed
    and networked. Without this guard a change to the cache-key shape would not
    fail the test, it would silently turn it into a live call whose assertions
    then pass or hang depending on what the model returned.
    """
    import claude_agent_sdk

    # Recorded, not raised. _run_research_specialist wraps its whole agent
    # section in a blanket `except Exception`, so a guard that raises is caught
    # and returned as {"error": "specialist_exception:AssertionError"} - the
    # test would go green on a miss. A list the stub appends to survives that.
    live_calls: list[str] = []

    def _record_live_call(*_args, **kwargs):
        live_calls.append(str(kwargs.get("prompt", ""))[:80])
        raise AssertionError("live call blocked")   # stops before any network I/O

    monkeypatch.setattr(claude_agent_sdk, "query", _record_live_call)

    monkeypatch.setattr(qma, "RESEARCH_CACHE_DIR", tmp_path)
    role = "identity"
    brief = qma._SPECIALIST_BRIEFS[role]
    instruction = qma._ROLE_QUERY_TEMPLATES[role].format(
        model="Cached model", role=role
    )
    key = qma._specialist_cache_key("Cached model", role, brief, instruction)
    qma._write_research_cache("specialist", key, {
        "role": role,
        "claims": [{"field": "label", "value": "Cached model", "evidence_ref": "paper-1"}],
        "sources": [_source(
            title="Cached Model Paper",
            creators=["A. Author", "B. Author"],
            retrieval_date="",
            claim_text="Defines the Cached model.",
        )],
    })

    result = asyncio.run(qma._run_research_specialist("Cached model", role, brief))
    assert result["claims"][0]["value"] == "Cached model"
    assert result["sources"][0]["creators"] == "A. Author, B. Author"
    assert result["sources"][0]["retrieval_date"]
    assert live_calls == [], (
        "cache hit still reached claude_agent_sdk.query - the specialist cache "
        "key no longer matches what _run_research_specialist computes"
    )


def test_coordinator_cache_resumes_before_specialists(tmp_path, monkeypatch):
    monkeypatch.setattr(qma, "RESEARCH_CACHE_DIR", tmp_path)
    record = _complete_record()
    key = qma._coordinator_cache_key("Cache test model")
    qma._write_research_cache("coordinator", key, record)

    result = asyncio.run(qma._research_via_specialists("Cache test model"))
    assert result.ok
    assert result.stage == "record_cache"
    assert result.record["uri_local_name"] == "CacheTestModel"
    assert qma._research_record_issues(result.record) == []


def test_builder_normalizes_source_shape():
    record = _complete_record()
    record["sources"] = [_source(creators=["A. Author", "B. Author"],
                                 pages=[1, 10], retrieval_date="")]
    graph, model_uri = qma.build_draft_graph(record)
    evidence = next(graph.objects(model_uri, qmg.QF.hasSource))

    assert str(next(graph.objects(evidence, qmg.DCT.creator))) == "A. Author, B. Author"
    assert str(next(graph.objects(evidence, qmg.QF.retrievalDate)))
    assert (evidence, RDF.type, qmg.QF.Evidence) in graph


def test_redraft_replaces_query_alias_and_stale_owned_nodes(tmp_path, monkeypatch):
    draft_path = tmp_path / "drafts.ttl"
    draft_path.write_text(
        qmg.DRAFTS_HEADER_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setattr(qmg, "DRAFTS_PATH", draft_path)
    monkeypatch.setattr(qmg, "RESEARCH_LOG_PATH", tmp_path / "research.jsonl")

    def record(label: str, uri: str, parameter: str) -> dict:
        value = json.loads(json.dumps(_complete_record()))
        value.update({
            "model_key": "alias-test-model-long",
            "label": label,
            "uri_local_name": uri,
            "calibration_parameters": [{
                "local_name": parameter,
                "label": parameter.lower(),
                "definition": f"The {parameter} parameter.",
                "evidence_ref": "paper-1",
            }],
        })
        return value

    qma.draft_from_evidence(
        record("Alias test model long", "AliasTestMODELLong", "OldParameter"),
        persist=True,
    )
    qma.draft_from_evidence(
        record("Alias test model", "AliasTestModel", "IntermediateParameter"),
        persist=True,
    )
    qma.draft_from_evidence(
        record("Alias test model", "AliasTestModel", "FinalParameter"),
        persist=True,
    )

    drafts = qmg.load_drafts()
    assert not list(drafts.triples((qmg.QF.AliasTestMODELLong, None, None)))
    parameters = list(drafts.objects(
        qmg.QF.AliasTestModel, qmg.QF.hasCalibrationParameter,
    ))
    assert parameters == [qmg.QF.AliasTestModel_FinalParameter]
    assert not list(drafts.triples((qmg.QF.AliasTestModel_IntermediateParameter, None, None)))


def test_compaction_scopes_duplicate_source_ids_by_role():
    packets = [
        {
            "role": "identity",
            "claims": [{"field": "label", "value": "Model", "evidence_ref": "s1"}],
            "sources": [_source(id="s1", title="Test Model Identity Paper",
                                claim_text="Identifies the Test model.",
                                url="https://example.test/identity")],
        },
        {
            "role": "mechanics",
            "claims": [{"field": "equations", "value": "Dynamics", "evidence_ref": "s1"}],
            "sources": [_source(id="s1", title="Test Model Mechanics Paper",
                                claim_text="Defines Test model dynamics.",
                                url="https://example.test/mechanics")],
        },
    ]

    compacted = qma._compact_packets(packets, "Test model")
    sources = [source for packet in compacted for source in packet["sources"]]
    ids = {source["id"] for source in sources}
    refs = {claim["evidence_ref"] for packet in compacted for claim in packet["claims"]}

    assert len(ids) == 2
    assert refs == ids


def test_compaction_drops_claim_when_its_source_is_capped(monkeypatch):
    monkeypatch.setattr(qma, "_MAX_SOURCES", 1)
    packets = [
        {
            "role": "identity",
            "claims": [{"field": "label", "value": "Model", "evidence_ref": "s1"}],
            "sources": [_source(id="s1", title="Test Model Primary Paper",
                                claim_text="Identifies the Test model.",
                                url="https://example.test/primary")],
        },
        {
            "role": "limitations",
            "claims": [{"field": "limitations", "value": "Limit", "evidence_ref": "s1"}],
            "sources": [_source(id="s1", title="Test Model Limitation Paper",
                                claim_text="Documents a Test model limitation.",
                                url="https://example.test/dropped")],
        },
    ]

    compacted = qma._compact_packets(packets, "Test model")
    claims = [claim for packet in compacted for claim in packet["claims"]]
    sources = [source for packet in compacted for source in packet["sources"]]

    assert [claim["field"] for claim in claims] == ["label"]
    assert {claim["evidence_ref"] for claim in claims} == {sources[0]["id"]}


def test_consensus_retries_transient_failure_then_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(qma, "CONSENSUS_CACHE_DIR", tmp_path)
    monkeypatch.setattr(qma, "CONSENSUS_HTTP_ATTEMPTS", 2)
    monkeypatch.setattr(qma, "CONSENSUS_MIN_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(qma, "_consensus_api_key", lambda: "not-a-real-key")
    monkeypatch.setattr(qma.time, "sleep", lambda _seconds: None)
    calls = {"count": 0}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps({"results": [{"title": "Paper"}]}).encode("utf-8")

    def urlopen(_request, timeout):
        assert timeout == 15
        calls["count"] += 1
        if calls["count"] == 1:
            raise TimeoutError("temporary")
        return Response()

    monkeypatch.setattr(qma.urllib.request, "urlopen", urlopen)

    first = qma._consensus_request("retry test")
    second = qma._consensus_request("retry test")

    assert calls["count"] == 2
    assert first.get("error") is None
    assert second["cache_hit"] is True


def test_an_empty_result_is_never_cached(tmp_path, monkeypatch):
    """Caching "we found nothing" for the full TTL froze the whole backlog.

    Measured live: a field that failed once came back not_found in 1.6s for the
    next seven days, so no gate fix, prompt change or retry could reach it -
    and because the cached miss cost nothing, nothing revealed the freeze.
    """
    monkeypatch.setattr(qma, "RESEARCH_CACHE_DIR", tmp_path)
    key = {"model": "Fixture", "role": "method"}

    qma._write_research_cache("specialist", key, {"role": "method", "claims": [], "sources": []})
    assert qma._read_research_cache("specialist", key) is None

    # A real finding still caches, and a payload with no claims key is unaffected.
    packet = {"role": "method", "claims": [{"field": "applies_to"}], "sources": []}
    qma._write_research_cache("specialist", key, packet)
    assert qma._read_research_cache("specialist", key) == packet

    other = {"model": "Fixture", "role": "record"}
    qma._write_research_cache("record", other, {"status": "complete"})
    assert qma._read_research_cache("record", other) == {"status": "complete"}


def test_only_a_supported_verdict_is_cached(tmp_path, monkeypatch):
    """An "unsupported" verdict judges ONE candidate claim. The next research
    pass proposes a DIFFERENT candidate, so a cached rejection was being
    applied to evidence it had never seen - Derman Kani's model_family stayed
    broken that way and resolved on the first attempt after a cache clear.
    """
    monkeypatch.setattr(qma, "RESEARCH_CACHE_DIR", tmp_path)
    verdicts = iter(["unsupported", "supported"])

    async def fake_agent(prompt, system_prompt, **kwargs):
        return {"verdict": next(verdicts), "reason": "r", "verified_url": "u"}, {}

    monkeypatch.setattr(refiner, "_run_json_agent", fake_agent)
    claim = {"value": ["a value"]}
    source = {"id": "s1", "title": "T", "claim_text": "c"}

    first = asyncio.run(refiner._verify_candidate("M", "model_family", claim, source))
    assert first["verdict"] == "unsupported"

    # Same candidate again: a cached rejection would short-circuit and return
    # "unsupported" without consulting the verifier a second time.
    second = asyncio.run(refiner._verify_candidate("M", "model_family", claim, source))
    assert second["verdict"] == "supported"

    # The positive verdict IS durable - it does not re-run the verifier.
    third = asyncio.run(refiner._verify_candidate("M", "model_family", claim, source))
    assert third["verdict"] == "supported"
