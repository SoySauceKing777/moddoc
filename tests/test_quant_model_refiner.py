"""Offline checks for the separate graph-refinement maintenance path."""

from __future__ import annotations

import asyncio

import pytest
from rdflib import Graph, Literal, RDF, RDFS

import quant_model_agent as qma
import quant_model_graph as qmg
import quant_model_refiner as refiner
import claude_agent_sdk
from claude_agent_sdk import ClaudeAgentOptions, SystemMessage
from windows_popen_transport import WindowsPopenTransport


WISHART = qmg.QF.WishartMultiFactorStochasticVolatilityModel


_ALL_FIELD_VALUES = {
    "label": "Contract Test Model",
    "definition": "A sourced quantitative-model definition.",
    "inputs": [{"local_name": "SpotPrice", "label": "spot price",
                "definition": "Current underlying price."}],
    "outputs": [{"local_name": "OptionValue", "label": "option value",
                 "definition": "Calculated option value."}],
    "assumptions": [{"local_name": "NoArbitrage", "label": "no arbitrage",
                     "definition": "Markets admit no arbitrage."}],
    "equations": [{"local_name": "Dynamics", "label": "model dynamics",
                   "description": "Authoritative model dynamics.",
                   "qualitative_only": True}],
    "calibration_parameters": [{"local_name": "Sigma", "label": "volatility",
                                "definition": "Volatility parameter."}],
    "requires_exercise_convention":
        "fibo-sec-dbt-ex:EuropeanExerciseConvention",
    "supports_early_exercise": False,
    "model_family": "StochasticVolatilityModel",
    "numerical_method": "FourierInversion",
    "limitations": [{"local_name": "ParameterSensitivity",
                     "label": "parameter sensitivity",
                     "definition": "Results are sensitive to fitted parameters."}],
    "applies_to": ["fibo-der-drc-opt:VanillaOption", "barrier options"],
}


@pytest.mark.parametrize("field,value", _ALL_FIELD_VALUES.items())
def test_every_refinable_field_contract_can_reach_the_graph(field, value):
    """Exercise every field value contract through the deterministic writer."""
    graph = Graph()
    model = qmg.QF.ContractTestModel
    evidence = qmg.QF.ContractTestModel_Evidence_Test
    graph.add((model, RDF.type, qmg.QF.QuantitativeModel))
    graph.add((evidence, RDF.type, qmg.QF.Evidence))

    assert set(refiner._AUTO_REPAIR_FIELDS) == set(qma._FIELD_VALUE_SHAPES)
    assert qma._claim_value_shape_valid(field, value)
    assert qma._apply_enrichment(graph, model, field, value, evidence)
    assert refiner._has_field_value(graph, model, field)


def _wishart_packet(role: str) -> dict:
    return {
        "role": role,
        "claims": [{
            "field": "calibration_parameters",
            "evidence_ref": "wishart-calibration-2012",
            "value": [
                {"local_name": "Sigma0", "label": "initial covariance matrix (Sigma0)",
                 "definition": "Initial instantaneous variance-covariance matrix."},
                {"local_name": "OmegaBeta", "label": "long-run level (Omega or beta)",
                 "definition": "Long-run covariance-level parameterization."},
                {"local_name": "M", "label": "mean-reversion matrix (M)",
                 "definition": "Matrix controlling covariance mean reversion."},
                {"local_name": "Q", "label": "volatility-of-volatility matrix (Q)",
                 "definition": "Matrix controlling covariance-process shocks."},
                {"local_name": "R", "label": "correlation matrix (R)",
                 "definition": "Matrix controlling asset/covariance shock dependence."},
            ],
        }],
        "sources": [{
            "id": "wishart-calibration-2012",
            "title": "Calibration of the Wishart stochastic volatility model",
            "creators": "A. Author and B. Author",
            "year": "2012",
            "venue": "Journal of Computational Finance",
            "pages": "1-20",
            "url": "https://doi.org/10.1000/wishart-calibration-test",
            "source_type": "PeerReviewedPaper",
            "source_role": "validation",
            "claim_text": (
                "The Wishart stochastic volatility model is calibrated through "
                "Sigma0, Omega/beta, M, Q, and R."
            ),
        }],
    }


def _isolated_real_drafts(tmp_path, monkeypatch):
    target = tmp_path / "quant_model_drafts.ttl"
    header = (qmg.DRAFTS_HEADER_PATH.read_text(encoding="utf-8")
              if qmg.DRAFTS_HEADER_PATH.exists() else "")
    target.write_text(
        header + "\n" + qmg.load_drafts().serialize(format="turtle"),
        encoding="utf-8",
    )
    monkeypatch.setattr(qmg, "DRAFTS_PATH", target)
    return target


def _isolated_wishart_gap(tmp_path, monkeypatch):
    """One open field on Wishart, so a one-job run is deterministic.

    The tests below assert which single job a max_fields=1 run selects, so the
    fixture has to leave exactly one gap. Wishart's instrument link is asserted
    here rather than left empty: the paper calibrates to vanilla options on
    equity indexes, and an unasserted applies_to is now an audit finding that
    sorts ahead of calibration_parameters alphabetically.
    """
    target = _isolated_real_drafts(tmp_path, monkeypatch)
    graph = qmg.load_drafts()
    graph.remove((WISHART, qmg.QF.hasCalibrationParameter, None))
    graph.remove((
        WISHART,
        qmg.QF.fieldNotDetermined,
        Literal("calibration_parameters"),
    ))
    graph.add((
        WISHART,
        qmg.QF.appliesTo,
        qma._resolve_curie("fibo-der-drc-opt:VanillaOption"),
    ))
    graph.remove((
        WISHART,
        qmg.QF.fieldNotDetermined,
        Literal("applies_to"),
    ))
    qmg._write_drafts(graph)
    return target


def test_audit_detects_wishart_calibration_as_contradictory_empty(
        tmp_path, monkeypatch):
    _isolated_wishart_gap(tmp_path, monkeypatch)
    report = refiner.audit_graph(
        scope="drafts", query="Wishart Multi-Factor Stochastic Volatility Model",
    )
    assert report["models_scanned"] == 1
    finding = next(
        item for item in report["findings"]
        if item["field"] == "calibration_parameters"
    )
    assert finding["kind"] == "contradictory_empty"
    assert finding["priority"] == "high"
    assert finding["researchable"]
    assert finding["evidence_clues"]


def test_first_pass_contract_marks_empty_calibration_as_not_determined():
    item = {"local_name": "X", "label": "x", "definition": "x"}
    record = {
        "uri_local_name": "ContractFixtureModel",
        "label": "Contract Fixture Model",
        "definition": "A fixture.",
        "sources": [{"id": "s1"}],
        "inputs": [item],
        "outputs": [item],
        "assumptions": [item],
        "equations": [{"local_name": "Eq", "label": "equation",
                       "description": "fixture equation", "qualitative_only": True}],
        "model_family": "FixtureFamily",
        "numerical_method": "FixtureMethod",
        "limitations": [item],
        "requires_exercise_convention": "fibo-sec-dbt-ex:EuropeanExerciseConvention",
        "supports_early_exercise": False,
        "calibration_parameters": [],
        "implementation": {"available": False},
        "not_determined": [],
        "not_applicable": [],
    }
    qma._research_record_issues(record)
    assert "calibration_parameters" in record["not_determined"]


def test_refiner_repairs_only_verified_wishart_field(tmp_path, monkeypatch):
    _isolated_wishart_gap(tmp_path, monkeypatch)
    calls: list[tuple[str, str]] = []

    async def collector(model, role, brief, attempt=1, search_override=None):
        calls.append((model, role))
        return _wishart_packet(role)

    async def verifier(model, field, claim, source):
        assert field == "calibration_parameters"
        assert source["id"] == claim["evidence_ref"]
        return {"verdict": "supported", "reason": "parameter list verified"}

    result = asyncio.run(refiner.refine_drafts(
        "Wishart Multi-Factor Stochastic Volatility Model",
        max_fields=1,
        specialist_runner=collector,
        verifier_runner=verifier,
    ))

    assert calls == [("Wishart Multi-Factor Stochastic Volatility Model", "calibration")]
    assert [item["field"] for item in result["resolved"]] == ["calibration_parameters"]
    assert result["unresolved"] == []

    graph = qmg.load_drafts()
    parameters = list(graph.objects(WISHART, qmg.QF.hasCalibrationParameter))
    assert len(parameters) == 5
    assert not list(graph.objects(WISHART, qmg.QF.fieldNotDetermined))
    assert all(list(graph.objects(parameter, qmg.QF.sourceEvidence))
               for parameter in parameters)


def test_refiner_keeps_gap_when_independent_verifier_rejects(tmp_path, monkeypatch):
    _isolated_wishart_gap(tmp_path, monkeypatch)

    async def collector(model, role, brief, attempt=1, search_override=None):
        return _wishart_packet(role)

    async def verifier(model, field, claim, source):
        return {"verdict": "unsupported", "reason": "source did not support every item"}

    result = asyncio.run(refiner.refine_drafts(
        "Wishart Multi-Factor Stochastic Volatility Model",
        max_fields=1,
        specialist_runner=collector,
        verifier_runner=verifier,
    ))

    assert result["resolved"] == []
    assert result["unresolved"][0]["stage"] == "verification"
    graph = qmg.load_drafts()
    assert not list(graph.objects(WISHART, qmg.QF.hasCalibrationParameter))
    assert Literal("calibration_parameters") in set(
        graph.objects(WISHART, qmg.QF.fieldNotDetermined)
    )


def test_post_validation_compares_with_pre_existing_issues():
    existing_issue = "pre-existing unrelated inconsistency"
    introduced_issue = "new defect caused by proposed field"

    assert refiner._new_validation_issues(
        [existing_issue], [existing_issue],
    ) == []
    assert refiner._new_validation_issues(
        [existing_issue], [existing_issue, introduced_issue],
    ) == [introduced_issue]


def test_windows_popen_transport_starts_without_asyncio_named_pipes():
    async def check_transport():
        options = ClaudeAgentOptions(max_turns=1, max_budget_usd=0.01)
        transport = WindowsPopenTransport("Return JSON.", options)
        await transport.connect()
        assert transport.is_ready()
        await transport.close()

    asyncio.run(check_transport())


def test_refiner_bounds_claude_api_retry_frames(monkeypatch):
    calls = 0

    async def retrying_query(**kwargs):
        nonlocal calls
        calls += 1
        for _ in range(refiner.REFINER_API_RETRY_FRAMES):
            yield SystemMessage(subtype="api_retry", data={})

    monkeypatch.setattr(claude_agent_sdk, "query", retrying_query)
    parsed, metrics = asyncio.run(refiner._run_json_agent(
        "fixture prompt", "fixture system prompt",
        budget=0.01, max_turns=2, purpose="retry-fixture",
    ))

    assert parsed is None
    assert metrics["error"] == "RuntimeError:claude_api_retry_limit"
    assert calls == 1, "Claude API failures must not trigger a redundant Web-only run"


def test_approved_findings_are_report_only(tmp_path, monkeypatch):
    graph = Graph()
    uri = qmg.QF.ApprovedIncompleteFixture
    graph.add((uri, RDF.type, qmg.QF.QuantitativeModel))
    graph.add((uri, RDFS.label, Literal("Approved Incomplete Fixture", lang="en")))
    graph.add((uri, qmg.QF.reviewStatus, qmg.QF.Approved))
    target = tmp_path / "ontology.ttl"
    target.write_text(graph.serialize(format="turtle"), encoding="utf-8")
    monkeypatch.setattr(qmg, "ONTOLOGY_PATH", target)

    report = refiner.audit_graph(scope="approved", query="Approved Incomplete Fixture")
    assert report["finding_count"]
    assert not any(item["researchable"] for item in report["findings"])


def test_refiner_source_stack_excludes_consensus():
    assert refiner.SCHOLAR_GATEWAY_TOOL == "mcp__scholar_gateway__semanticSearch"
    assert "consensus" not in refiner.SCHOLAR_GATEWAY_TOOL.casefold()


def test_single_field_dispatch_does_not_read_json_shape_keys_as_fields():
    brief = (
        "Research ONLY the downstream field 'calibration_parameters'. "
        + qma._FIELD_VALUE_SHAPES["calibration_parameters"]
    )

    assert refiner._requested_fields(brief, "calibration") == (
        "calibration_parameters",
    )


def test_terminal_refiner_failure_is_not_retried_or_sent_to_fallback_roles():
    calls: list[tuple[str, int]] = []

    async def terminal_collector(model, role, brief, attempt=1, search_override=None):
        calls.append((role, attempt))
        return {
            "role": role,
            "claims": [],
            "sources": [],
            "error": "refiner_specialist_budget_exhausted",
            "retryable": False,
            "terminal_for_field": True,
        }

    packet = asyncio.run(qma.research_model_field(
        "Wishart Multi-Factor Stochastic Volatility Model",
        "calibration_parameters",
        specialist_runner=terminal_collector,
    ))

    assert calls == [("calibration", 1)]
    assert packet["field_status"] == "temporary_failure"


def test_refiner_builds_its_own_search_policy(monkeypatch):
    prompts: list[str] = []

    async def fake_json_agent(prompt, system_prompt, **kwargs):
        prompts.append(prompt)
        return _wishart_packet("calibration"), {"provider": "fixture"}

    monkeypatch.setattr(refiner, "_run_json_agent", fake_json_agent)
    monkeypatch.setattr(qma, "_read_research_cache", lambda *args, **kwargs: None)
    monkeypatch.setattr(qma, "_write_research_cache", lambda *args, **kwargs: None)
    packet = asyncio.run(refiner._run_refinement_specialist(
        "Wishart Multi-Factor Stochastic Volatility Model",
        "calibration",
        (
            "Research ONLY the downstream field 'calibration_parameters'. "
            + qma._FIELD_VALUE_SHAPES["calibration_parameters"]
        ),
        search_override="Use Consensus first and repeat the query.",
    ))

    assert len(prompts) == 1
    assert "Consensus first" not in prompts[0]
    assert "Requested field(s): ['calibration_parameters']" in prompts[0]
    assert packet["terminal_for_field"] is True


def test_dry_run_reports_progress_without_researching():
    progress: list[str] = []

    result = asyncio.run(refiner.refine_drafts(
        "Wishart Multi-Factor Stochastic Volatility Model",
        max_fields=1,
        dry_run=True,
        progress=progress.append,
    ))

    assert result["status"] == "audit_only"
    assert progress and progress[0].startswith("audit complete:")


def test_field_targeting_reaches_a_starved_gap(monkeypatch):
    """A model with two gaps whose first one always fails never reaches the
    second, because selection is a deterministic sort sliced to max_fields.
    Observed live: the discrete hazard rate model's numerical_method was
    skipped on four consecutive runs while model_family ahead of it kept
    failing verification.
    """
    audit = {
        "models_scanned": 1,
        "findings": [
            {"model_uri": "http://x#M", "model_label": "M", "field": "model_family",
             "kind": "declared_gap", "priority": "high", "researchable": True},
            {"model_uri": "http://x#M", "model_label": "M", "field": "numerical_method",
             "kind": "declared_gap", "priority": "high", "researchable": True},
        ],
    }
    monkeypatch.setattr(refiner, "audit_graph", lambda **kwargs: audit)

    untargeted = asyncio.run(refiner.refine_drafts(max_fields=1, dry_run=True))
    targeted = asyncio.run(refiner.refine_drafts(
        field="numerical_method", max_fields=1, dry_run=True,
    ))

    # Without targeting the first gap wins every time - that is the starvation.
    assert [job["field"] for job in untargeted["selected_jobs"]] == ["model_family"]
    assert [job["field"] for job in untargeted["deferred_jobs"]] == ["numerical_method"]
    # Targeting narrows the queue rather than deferring the unrelated field.
    assert [job["field"] for job in targeted["selected_jobs"]] == ["numerical_method"]
    assert targeted["deferred_jobs"] == []
