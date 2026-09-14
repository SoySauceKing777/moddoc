"""Fault-injection tests for the governed research architecture."""

from __future__ import annotations

import inspect

from rdflib import RDF

import asyncio

import pytest

import quant_model_agent as qma
import quant_model_graph as qmg
import research_pipeline as rp
import retrieval_agent as ra


MODEL = "Adaptive LIBOR Market Model"


def _source(source_id: str = "paper", **overrides) -> dict:
    value = {
        "id": source_id,
        "title": "Adaptive LIBOR Market Model",
        "creators": "A. Researcher and B. Researcher",
        "year": "2020",
        "venue": "Journal of Financial Engineering",
        "pages": "1-20",
        "doi": "10.1000/adaptive-lmm",
        "url": "https://doi.org/10.1000/adaptive-lmm",
        "source_type": "PeerReviewedPaper",
        "claim_text": "Defines and evaluates the Adaptive LIBOR Market Model.",
    }
    value.update(overrides)
    return value


def _packet(role: str) -> dict:
    claims = {
        "identity": [
            {"field": "model_name", "value": MODEL, "evidence_ref": "paper"},
            {"field": "model_family", "value": "LiborMarketModelFamily", "evidence_ref": "paper"},
        ],
        "mechanics": [
            {"field": "definition", "value": "A forward-rate model under a terminal measure.", "evidence_ref": "paper"},
            {"field": "inputs", "value": [{"local_name": "ForwardCurve", "label": "forward curve", "definition": "Initial forward rates."}], "evidence_ref": "paper"},
            {"field": "outputs", "value": [{"local_name": "DerivativeValue", "label": "derivative value", "definition": "A discounted payoff value."}], "evidence_ref": "paper"},
            {"field": "assumptions", "value": [{"local_name": "NoArbitrage", "label": "no arbitrage", "definition": "Drifts satisfy no-arbitrage restrictions."}], "evidence_ref": "paper"},
            {"field": "governing_equation", "value": [{"local_name": "ForwardDynamics", "label": "forward dynamics", "description": "Forward-rate stochastic dynamics.", "qualitative_only": True}], "evidence_ref": "paper"},
        ],
        "method": [
            {"field": "numerical_method", "value": "MonteCarloSimulation", "evidence_ref": "paper"},
            {"field": "requires_exercise_convention", "value": "fibo-sec-dbt-ex:EuropeanExerciseConvention", "evidence_ref": "paper"},
            {"field": "supports_early_exercise", "value": False, "evidence_ref": "paper"},
        ],
        "calibration": [
            {"field": "calibrated_parameter", "value": [{"local_name": "Volatility", "label": "volatility", "definition": "Forward-rate volatility."}], "evidence_ref": "paper"},
        ],
        "limitations": [
            {"field": "dimensionality", "value": [{"local_name": "HighDimensionality", "label": "high dimensionality", "definition": "Many forward rates increase computational cost."}], "evidence_ref": "paper"},
        ],
    }
    source = _source()
    if role == "method":
        source["claim_text"] = (
            "Defines and evaluates the Adaptive LIBOR Market Model. The base "
            "method cannot value American or early-exercise options."
        )
    return {"role": role, "claims": claims[role], "sources": [source]}


def test_source_role_normalization_never_guesses_original_from_bibliography() -> None:
    missing = rp.normalise_source(_source())
    explicit = rp.normalise_source(_source(source_role="original publication"))

    assert missing["source_role"] == "unclassified"
    assert explicit["source_role"] == "original"


def test_source_admission_allows_missing_venue_and_keeps_dependent_claim() -> None:
    packet = {
        "role": "mechanics",
        "claims": [
            {"field": "definition", "value": "badly sourced", "evidence_ref": "bad"},
            {"field": "inputs", "value": "validly sourced", "evidence_ref": "good"},
        ],
        "sources": [
            _source("bad", venue="", doi="10.1000/bad", url="https://doi.org/10.1000/bad"),
            _source("good", doi="10.1000/good", url="https://doi.org/10.1000/good"),
        ],
    }

    admitted = rp.admit_evidence_packets([packet])

    assert not any(issue.source_id == "bad" and issue.field == "venue"
                   for issue in admitted.source_issues)
    claims = admitted.packets[0]["claims"]
    assert [claim["field"] for claim in claims] == ["definition", "inputs"]
    assert any(source["id"] == "mechanics-bad" for source in admitted.sources)


def test_source_registry_deduplicates_the_same_doi_across_roles() -> None:
    mechanics = _packet("mechanics")
    mechanics["sources"][0]["doi"] = ""
    mechanics["sources"][0]["url"] = (
        "https://publisher.example/doi/abs/10.1000/adaptive-lmm"
    )
    admitted = rp.admit_evidence_packets([_packet("identity"), mechanics])

    assert len(admitted.sources) == 1
    refs = {
        claim["evidence_ref"]
        for packet in admitted.packets
        for claim in packet["claims"]
    }
    assert refs == {admitted.sources[0]["id"]}


def test_source_registry_deduplicates_doi_and_provider_urls_by_title() -> None:
    identity = _packet("identity")
    mechanics = _packet("mechanics")
    mechanics["sources"][0].update({
        "doi": "",
        "url": "https://consensus.example/papers/adaptive-lmm/provider-id",
        # Online-first and print metadata often disagree by one year. Exact
        # long-title identity must still collapse these into one publication.
        "year": "2021",
    })

    admitted = rp.admit_evidence_packets([identity, mechanics])

    assert len(admitted.sources) == 1
    refs = {
        claim["evidence_ref"]
        for packet in admitted.packets
        for claim in packet["claims"]
    }
    assert refs == {admitted.sources[0]["id"]}


def test_specialist_rejects_prose_where_calibration_array_is_required() -> None:
    packet = {
        "role": "calibration",
        "claims": [{
            "field": "calibration_parameters",
            "value": "The model has three fitted parameters.",
            "evidence_ref": "paper",
        }],
        "sources": [_source()],
    }

    sanitized = qma._sanitize_specialist_packet(packet, MODEL, "calibration")

    assert sanitized["error"] == "invalid_specialist_shape"
    assert sanitized["retryable"] is True
    assert sanitized["invalid_fields"] == ["calibration_parameters"]


def test_early_exercise_false_requires_explicit_inability_evidence() -> None:
    packet = {
        "role": "method",
        "claims": [
            {"field": "numerical_method", "value": "MonteCarloSimulation",
             "evidence_ref": "paper"},
            {"field": "supports_early_exercise", "value": False,
             "evidence_ref": "paper"},
        ],
        "sources": [_source(claim_text=(
            "The model is simulated for European options; American exercise "
            "is not considered in this paper."
        ))],
    }

    sanitized = qma._sanitize_specialist_packet(packet, MODEL, "method")

    assert not sanitized.get("error")
    assert {claim["field"] for claim in sanitized["claims"]} == {
        "numerical_method",
    }
    assert sanitized["invalid_fields"] == ["supports_early_exercise"]


def test_compiler_rejects_an_ambiguous_early_exercise_boolean() -> None:
    source = _source(claim_text=(
        "Defines the Adaptive LIBOR Market Model and applies it to European "
        "options; early exercise is not considered."
    ))
    packet = {
        "role": "method",
        "claims": [{"field": "supports_early_exercise", "value": False,
                    "evidence_ref": "paper"}],
        "sources": [source],
    }
    coverage = {"fields": {"supports_early_exercise": "populated"},
                "not_determined": [], "complete": True}

    compiled = rp.compile_record(MODEL, [packet], coverage)

    assert compiled.record is None  # core fields were deliberately omitted
    assert any(
        warning.get("reason") == "boolean_not_explicitly_supported_by_source"
        for warning in compiled.warnings
    )


def test_structured_item_dedup_handles_equivalent_cross_role_labels() -> None:
    claims = [
        {"field": "assumptions", "value": [{
            "local_name": "ConditionalLogNormalVariance",
            "label": "conditional log-normality of variance",
            "definition": "Variance is conditionally log-normal.",
        }]},
        {"field": "assumptions", "value": [{
            "local_name": "ConditionalLogNormalVarianceFromMechanics",
            "label": "conditionally log-normal stochastic volatility",
            "definition": "The stochastic-volatility process is conditionally log-normal.",
        }]},
    ]

    expanded = rp._expand_item_claims(claims, "assumptions")

    assert len(expanded) == 1

    outputs = [
        {"field": "outputs", "value": [{
            "local_name": "VIXDerivativePrices",
            "label": "VIX futures and options prices",
            "definition": "Prices for VIX derivatives.",
        }]},
        {"field": "outputs", "value": [{
            "local_name": "VIXFuturesAndOptionPrices",
            "label": "VIX futures and option prices",
            "definition": "Prices for VIX futures and options.",
        }]},
    ]
    assert len(rp._expand_item_claims(outputs, "outputs")) == 1


def test_specialist_selects_one_admissible_source_from_multi_reference() -> None:
    packet = {
        "role": "calibration",
        "claims": [{
            "field": "calibration_parameters",
            "value": [{
                "local_name": "Volatility",
                "label": "volatility",
                "definition": "A fitted volatility parameter.",
            }],
            "evidence_ref": "preprint, journal",
        }],
        "sources": [
            _source(
                "preprint", source_type="Preprint", venue="arXiv",
                doi="", url="https://arxiv.org/abs/1234.5678",
            ),
            _source(
                "journal", doi="10.1000/journal",
                url="https://doi.org/10.1000/journal",
            ),
        ],
    }

    sanitized = qma._sanitize_specialist_packet(packet, MODEL, "calibration")

    assert "error" not in sanitized
    assert sanitized["claims"][0]["evidence_ref"] == "calibration-journal"
    assert {source["id"] for source in sanitized["sources"]} == {"calibration-journal"}


def test_compiler_deduplicates_structured_items_by_local_name() -> None:
    claims = [
        {
            "field": "calibration_parameters",
            "value": [
                {"local_name": "H", "label": "H", "definition": "roughness"},
                {"local_name": "Eta", "label": "eta", "definition": "vol-of-vol"},
            ],
            "evidence_ref": "original",
        },
        {
            "field": "calibration_parameters",
            "value": [
                {"local_name": "eta", "label": "eta", "definition": "duplicate"},
                {"local_name": "Rho", "label": "rho", "definition": "correlation"},
            ],
            "evidence_ref": "follow-up",
        },
    ]

    expanded = rp._expand_item_claims(claims, "calibration_parameters")

    assert [item["value"]["local_name"] for item in expanded] == ["H", "Eta", "Rho"]
    assert expanded[1]["evidence_ref"] == "original"


def test_a_disguised_chapter_is_retyped_rather_than_passed_off_as_a_paper() -> None:
    """Academic books are admissible; being mislabelled a journal article is not.

    Book chapters used to be refused outright, which made whole classes of
    model unresearchable - a leveraged buyout run found fifteen sources and
    every one was a chapter. They are admitted now, but the bibliographic
    shape decides the type, so a chapter cannot enter the graph claiming to be
    peer-reviewed. The gate previously rewarded the agents that mislabelled.
    """
    packet = {
        "role": "method",
        "claims": [{
            "field": "numerical_method",
            "value": "FiniteDifferenceMethod",
            "evidence_ref": "chapter",
        }],
        "sources": [_source(
            "chapter",
            title="Numerical Valuation (Chapter 12, in Advanced Models)",
            venue="Wiley book: Advanced Models",
        )],
    }

    admitted = rp.admit_evidence_packets([packet])

    assert admitted.sources, "an academic chapter must now be admissible"
    assert admitted.sources[0]["source_type"] == "AcademicBook"
    assert admitted.packets[0]["claims"]
    assert not admitted.source_issues


def test_source_admission_still_rejects_preprints_and_conference_series() -> None:
    """Widening to books did not open the gate to everything.

    A preprint has had no editorial review at all, and a conference-series
    proceeding is not the peer-reviewed publication it resembles.
    """
    for source_id, title, venue, marker in (
        (
            "proceeding",
            "A numerical method for the model",
            "Journal of Physics: Conference Series",
            "conference series",
        ),
        (
            "preprint",
            "A numerical method for the model",
            "arXiv preprint",
            "arxiv",
        ),
    ):
        packet = {
            "role": "method",
            "claims": [{
                "field": "numerical_method",
                "value": "FiniteDifferenceMethod",
                "evidence_ref": source_id,
            }],
            "sources": [_source(source_id, title=title, venue=venue)],
        }

        admitted = rp.admit_evidence_packets([packet])

        assert not admitted.sources
        assert not admitted.packets[0]["claims"]
        assert any(
            issue.reason == f"excluded_publication:{marker}"
            for issue in admitted.source_issues
        )

def test_source_admission_rejects_a_related_model_source() -> None:
    packet = {
        "role": "mechanics",
        "claims": [{"field": "definition", "value": "A different model.",
                    "evidence_ref": "heston"}],
        "sources": [_source(
            "heston", title="A Closed-Form Solution for Options with Stochastic Volatility",
            creators="S. Heston", doi="10.1000/heston",
            url="https://doi.org/10.1000/heston",
            claim_text="Defines the Heston stochastic-volatility model.",
        )],
    }

    admitted = rp.admit_evidence_packets([packet], target_name=MODEL)

    assert not admitted.sources
    assert not admitted.packets[0]["claims"]
    assert any(issue.field == "target" for issue in admitted.source_issues)


def test_source_cap_preserves_field_coverage_instead_of_first_n_sources() -> None:
    identity = {
        "role": "identity",
        "claims": [{"field": "label", "value": MODEL, "evidence_ref": "identity"}],
        "sources": [
            _source("noise-1", doi="10.1000/noise1", url="https://doi.org/10.1000/noise1"),
            _source("noise-2", doi="10.1000/noise2", url="https://doi.org/10.1000/noise2"),
            _source("identity", doi="10.1000/identity", url="https://doi.org/10.1000/identity"),
        ],
    }
    mechanics = {
        "role": "mechanics",
        "claims": [{"field": "definition", "value": "A definition.", "evidence_ref": "definition"}],
        "sources": [_source("definition", doi="10.1000/definition", url="https://doi.org/10.1000/definition")],
    }
    limitations = {
        "role": "limitations",
        "claims": [{"field": "scope", "value": "A limitation.", "evidence_ref": "limitation"}],
        "sources": [_source("limitation", doi="10.1000/limitation", url="https://doi.org/10.1000/limitation")],
    }

    admitted = rp.admit_evidence_packets(
        [identity, mechanics, limitations], max_sources=3,
    )

    kept_fields = {
        claim["field"] for packet in admitted.packets for claim in packet["claims"]
    }
    assert kept_fields == {"label", "definition", "limitations"}


def test_source_registry_prunes_sources_for_claims_dropped_by_field_cap() -> None:
    packet = {
        "role": "limitations",
        "claims": [
            {"field": f"limitation_{index}", "value": f"Limitation {index}",
             "evidence_ref": f"paper-{index}"}
            for index in range(3)
        ],
        "sources": [
            _source(
                f"paper-{index}",
                doi=f"10.1000/limit-{index}",
                url=f"https://doi.org/10.1000/limit-{index}",
            )
            for index in range(3)
        ],
    }

    admitted = rp.admit_evidence_packets(
        [packet], max_claims_per_field=1,
    )

    retained_refs = {
        claim["evidence_ref"]
        for claim in admitted.packets[0]["claims"]
    }
    assert len(retained_refs) == 1
    assert {source["id"] for source in admitted.sources} == retained_refs


def test_quadratic_approximation_outranks_a_finite_difference_benchmark() -> None:
    method = rp._method_identifier([
        "The model is a semi-analytic quadratic approximation, contrasted with "
        "and cheaper than finite-difference benchmark methods."
    ])

    assert method == "QuadraticApproximationMethod"


def test_record_contract_allows_missing_venue() -> None:
    record = {
        "uri_local_name": "ExactIssueModel", "label": "Exact issue model",
        "definition": "A model.", "inputs": [{}], "outputs": [{}],
        "assumptions": [{"evidence_ref": "paper"}],
        "equations": [{"evidence_ref": "paper"}],
        "limitations": [], "implementation": {"available": False},
        "sources": [_source(venue="")], "not_determined": [],
    }

    issues = qma._research_record_issues(record)

    assert "incomplete:source:paper:venue" not in issues
    assert "incomplete:source" not in issues


def test_pipeline_compiles_without_an_llm_coordinator(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(qma, "RESEARCH_CACHE_DIR", tmp_path)
    calls: list[str] = []

    async def runner(model, role, brief, attempt=1, search_override=None):
        assert model == MODEL
        calls.append(role)
        return _packet(role)

    outcome = asyncio.run(qma._research_via_specialists(
        MODEL, specialist_runner=runner,
    ))

    assert outcome.status is rp.ResearchStatus.RECORD_READY
    assert outcome.stage == "deterministic_compile"
    assert outcome.record is not None
    assert qma._research_record_issues(outcome.record) == []
    assert outcome.record["_field_evidence"]["supports_early_exercise"]
    assert sorted(calls) == sorted(qma._SPECIALIST_BRIEFS)
    assert len(outcome.record["sources"]) == 1

    graph, model_uri = qma.build_draft_graph(outcome.record)
    for prop in (qmg.QF.hasInput, qmg.QF.hasOutput, qmg.QF.hasCalibrationParameter):
        item = next(graph.objects(model_uri, prop))
        assert list(graph.objects(item, qmg.QF.sourceEvidence))


def test_failed_collectors_return_a_retryable_typed_outcome(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(qma, "RESEARCH_CACHE_DIR", tmp_path)

    async def runner(model, role, brief, attempt=1, search_override=None):
        return {"role": role, "claims": [], "sources": [],
                "error": "specialist_timeout", "retryable": True}

    outcome = asyncio.run(qma._research_via_specialists(
        "Unavailable Model", specialist_runner=runner,
    ))

    assert outcome.status is rp.ResearchStatus.TEMPORARILY_UNAVAILABLE
    assert outcome.retryable is True
    assert outcome.record is None
    assert {error["field"] for error in outcome.errors} >= {
        "definition", "inputs", "outputs", "assumptions", "equations", "sources",
    }


def test_field_dispatcher_keeps_only_the_requested_field() -> None:
    async def runner(model, role, brief, attempt=1, search_override=None):
        packet = _packet("mechanics")
        packet["role"] = role
        return packet

    packet = asyncio.run(qma.research_model_field(
        MODEL, "inputs", specialist_runner=runner,
    ))

    assert packet["field_status"] == rp.FieldStatus.COMPLETE.value
    assert {claim["field"] for claim in packet["claims"]} == {"inputs"}
    assert "Which state variables" in qma._FIELD_QUERY_TEMPLATES["inputs"]


def test_governed_tool_result_text_is_extracted_without_rewriting() -> None:
    rendered = ra._tool_result_text([
        {"type": "text", "text": "RESEARCH EVIDENCE REJECTED: missing venue"},
    ])
    assert rendered == "RESEARCH EVIDENCE REJECTED: missing venue"


def test_governed_stop_hook_captures_result_and_stops_generation() -> None:
    holder: dict[str, str] = {}
    hook = ra._make_governed_stop_hook(holder)

    result = asyncio.run(hook({
        "tool_name": "mcp__quant_model__research_quant_model",
        "tool_response": {"content": [{"type": "text", "text": "governed"}]},
    }, "tool-1", {"signal": None}))

    assert holder == {"text": "governed"}
    assert result["continue_"] is False


def test_common_console_mojibake_is_repaired_without_changing_clean_text() -> None:
    assert ra._repair_common_utf8_mojibake("toolsâ€”not RÃ¸mer") == "tools—not Rømer"
    assert ra._repair_common_utf8_mojibake("clean — Rømer") == "clean — Rømer"

    math_text = "tools—not; ∂V with σ²"
    once = math_text.encode("utf-8").decode("cp1252")
    assert ra._repair_common_utf8_mojibake(once) == math_text

    # Some UTF-8 byte values are deliberately undefined in Windows-1252, so
    # use a representable name to exercise the genuine two-pass case.
    name = "Rømer"
    twice = name.encode("utf-8").decode("cp1252")
    twice = twice.encode("utf-8").decode("cp1252")
    assert ra._repair_common_utf8_mojibake(twice) == name


def test_answer_polisher_propagates_explicit_tags_and_removes_untagged_notes() -> None:
    raw = """## Assumptions
[Quant-model metadata]
- Constant volatility
- No dividends in the base case

## Sources
[Source-backed claim]
1. Black and Scholes (1973)
2. Merton (1973)

Note on tension between sources: this repeats the entries above.

**Supporting evidence:**
3. Heston (1993)

*(Note: this agent does not calculate prices.)*"""

    polished = ra._polish_answer_text(raw)

    assert "[Quant-model metadata]\n" not in polished
    assert "- [Quant-model metadata] Constant volatility" in polished
    assert "- [Quant-model metadata] No dividends in the base case" in polished
    assert "1. [Source-backed claim] Black and Scholes (1973)" in polished
    assert "2. [Source-backed claim] Merton (1973)" in polished
    assert "3. [Source-backed claim] Heston (1993)" in polished
    assert "Note on tension" not in polished
    assert "does not calculate prices" not in polished


def test_unapproved_renderer_surfaces_declared_gaps_without_approved_label() -> None:
    desc = {
        "label": "Gap model", "definition": "A model with a declared gap.",
        "model_family": None, "numerical_method": None,
        "supports_early_exercise": None,
        "asserted_types": ["PricingModel"], "inferred_types": [],
        "fibo_links": {"appliesTo": [], "requiresExerciseConvention": []},
        "inputs": [{"label": "forward curve", "definition": "Initial curve."}],
        "outputs": [{"label": "option value", "definition": "Model value."}],
        "calibration_parameters": [
            {"label": "volatility", "definition": "A fitted parameter."},
        ],
        "equations": [], "assumptions": [], "limitations": [], "sources": [],
        "implementation": {"status": "unavailable"}, "generalizes": [],
        "alternative_to": [], "not_determined": ["supports_early_exercise"],
        "review_status": "NeedsReview",
    }

    text = qmg.format_model_answer(desc, authority="unapproved")

    assert "unapproved draft" in text
    assert "RESEARCH GAPS" in text
    assert "supports_early_exercise" in text
    assert "Supports early exercise: not determined" in text
    assert "INPUTS:" in text and "forward curve" in text
    assert "OUTPUTS:" in text and "option value" in text
    assert "CALIBRATION PARAMETERS:" in text and "volatility" in text
    assert "(approved, project-specific" not in text


# ---------------------------------------------------------------------
# Model identity: coverage, not contact
# ---------------------------------------------------------------------

QM = "http://learning.local/quantmodel#"
_BSM = (QM + "BlackScholesMerton", "Black-Scholes-Merton model")


def test_a_shared_surname_is_not_model_identity() -> None:
    """The defect this guard exists for, from a live run.

    A user asked about Merton's 1974 structural credit model. The guard was a
    non-empty set intersection, so the surname `merton` alone matched the
    approved Black-Scholes-Merton record, and research_quant_model returned it
    labelled APPROVED as the answer about corporate debt. One surname, two
    unrelated models. Nothing downstream could detect the substitution, because
    the record it returned was genuinely approved and genuinely correct - about
    a different question.
    """
    assert not qma._model_identity_matches(
        "Merton 1974 structural credit risk model (On the Pricing of Corporate Debt)",
        *_BSM,
    )
    # Same root cause, measured separately: the jump-diffusion model is also
    # Merton's and also absent from the graph.
    assert not qma._model_identity_matches(
        "Merton jump-diffusion option pricing model", *_BSM)
    assert not qma._model_identity_matches("Merton", *_BSM)


def test_a_shortened_identity_still_reaches_the_whole_record() -> None:
    """The other direction, which is why this cannot just demand equality."""
    assert qma._model_identity_matches("Black-Scholes", *_BSM)
    assert qma._model_identity_matches("Black-Scholes-Merton", *_BSM)
    assert qma._model_identity_matches("what does Black Scholes Merton assume", *_BSM)


def test_acronym_local_names_survive_camel_case_splitting() -> None:
    """Splitting before EVERY capital turned SABRModel into S A B R Model and
    erased the identity, so these queries silently failed to find their own
    drafts and fell through toward live research."""
    assert qma._model_identity_matches("SABR", QM + "SABRModel", "SABR model")
    assert qma._model_identity_matches(
        "CGMY", QM + "CarrGemanMadanYorCGMYPureJumpLevyModelTemperedStableProcess",
        "Carr-Geman-Madan-Yor (CGMY) pure-jump Levy model / tempered stable process")
    assert qma._model_identity_matches(
        "HJM", QM + "HeathJarrowMortonModel",
        "Heath-Jarrow-Morton (HJM) Interest Rate Model")


def test_partial_overlap_with_a_long_name_is_not_identity() -> None:
    """The relaxation that lets "Black-Scholes" match must not let two tokens
    out of ten match. Both of these name no model in the graph."""
    assert not qma._model_identity_matches(
        "Levy process", QM + "CarrGemanMadanYorCGMYPureJumpLevyModelTemperedStableProcess",
        "Carr-Geman-Madan-Yor (CGMY) pure-jump Levy model / tempered stable process")
    assert not qma._model_identity_matches(
        "Cox-Ingersoll-Ross model", QM + "BinomialTreeModel",
        "binomial tree model (Cox-Ross-Rubinstein)")
    # ...while the acronym it IS named by still resolves.
    assert qma._model_identity_matches(
        "Cox-Ross-Rubinstein", QM + "BinomialTreeModel",
        "binomial tree model (Cox-Ross-Rubinstein)")


def test_absent_model_routes_to_research_instead_of_an_approved_record(monkeypatch) -> None:
    """The routing consequence, not just the predicate.

    research_via_agent is stubbed to return nothing, as it would if the SDK
    were unauthenticated, so this stays offline while still proving the
    approved short-circuit was not taken.
    """
    async def _no_live_research(_model_name):
        return None

    monkeypatch.setattr(qma, "research_via_agent", _no_live_research)

    result = asyncio.run(qma.research_quant_model(
        "Merton 1974 structural credit risk model (On the Pricing of Corporate Debt)"))
    assert result["status"] != "approved"
    assert result.get("label") != "Black-Scholes-Merton model"

    # The approved record must still answer for its own name.
    approved = asyncio.run(qma.research_quant_model("Black-Scholes-Merton"))
    assert approved["status"] == "approved"


# ---------------------------------------------------------------------
# Exercise-convention evidence gate
# ---------------------------------------------------------------------

def test_exercise_convention_needs_a_source_that_states_it():
    """A Discounted Cash Flow draft asserted a European exercise convention.

    DCF prices no options at all, and the record's own cited source says
    valuing options requires a technique other than the DCF formula. The
    early-exercise half of the pair was gated and correctly came back
    undetermined on the same record; this half was not gated at all.
    """
    import research_pipeline as rp

    european = "fibo-sec-dbt-ex:EuropeanExerciseConvention"
    american = "fibo-sec-dbt-ex:AmericanExerciseConvention"

    supports_european = {
        "title": "The Pricing of Options and Corporate Liabilities",
        "claim_text": "Presents the no-arbitrage derivation for a European-style vanilla option.",
    }
    dcf_source = {
        "title": "Discounted Cash Flow Models",
        "claim_text": ("Valuing options requires techniques other than the DCF "
                       "formula, such as the well-known Black-Scholes model."),
    }
    supports_american = {
        "title": "Option pricing: a simplified approach",
        "claim_text": "Values American options by backward induction with an early-exercise test.",
    }

    assert rp.exercise_convention_evidence_is_explicit(european, supports_european)
    assert rp.exercise_convention_evidence_is_explicit(american, supports_american)

    # Merely discussing the model, or naming options to rule them out, is not
    # a statement that the model runs under a convention.
    assert not rp.exercise_convention_evidence_is_explicit(european, dcf_source)
    # The source must support the convention actually claimed.
    assert not rp.exercise_convention_evidence_is_explicit(american, supports_european)
    # A non-string value is never admissible.
    assert not rp.exercise_convention_evidence_is_explicit(None, supports_european)

    # The pair reads one body of evidence, so a documented inability to handle
    # early exercise supports European and must never support American.
    denies_early = {
        "title": "Adaptive LIBOR Market Model",
        "claim_text": "The base method cannot value American or early-exercise options.",
    }
    assert rp.exercise_convention_evidence_is_explicit(european, denies_early)
    assert not rp.exercise_convention_evidence_is_explicit(american, denies_early)


def test_bermudan_exercise_counts_as_early_exercise():
    """A Bermudan claim is exercisable before maturity - that IS early exercise.

    Found live: the BGM/LIBOR Market Model returned ``not_found`` for
    supports_early_exercise on four separate runs, each after the specialist
    spent five turns and four web searches. The canonical early-exercise
    application of that model is the Bermudan swaption, and neither gate could
    read the word. ``_EXERCISE_CONVENTION_MENTIONS`` even declares a "bermudan"
    category, but it is unreachable: the field contract admits only the
    European and American CURIEs, so ``key`` is never "bermudan".

    This is a vocabulary gap, not a relaxation. The evidence must still be
    explicit in the source's own words - a source that merely prices European
    options still establishes nothing.
    """
    import research_pipeline as rp

    bermudan = {
        "title": "Volatility skews and extensions of the LIBOR market model",
        "claim_text": ("The method values Bermudan swaptions by backward "
                       "induction over the discrete exercise dates."),
    }
    american = "fibo-sec-dbt-ex:AmericanExerciseConvention"

    # The pair reads one body of evidence, so both halves must see it.
    assert rp.early_exercise_evidence_is_explicit(True, bermudan)
    assert rp.exercise_convention_evidence_is_explicit(american, bermudan)

    # Symmetry: a documented inability must read as negative evidence too.
    denies = {
        "title": "A European-only forward-rate scheme",
        "claim_text": "The base method cannot value Bermudan or American claims.",
    }
    assert rp.early_exercise_evidence_is_explicit(False, denies)
    assert not rp.early_exercise_evidence_is_explicit(True, denies)

    # The gate is not loosened: naming a European option still proves nothing.
    european_only = {
        "title": "The Pricing of Options and Corporate Liabilities",
        "claim_text": "Presents the no-arbitrage derivation for a European vanilla option.",
    }
    assert not rp.early_exercise_evidence_is_explicit(True, european_only)
    assert not rp.early_exercise_evidence_is_explicit(False, european_only)


def test_both_exercise_fields_are_gated_at_evidence_admission():
    """Dropping the claim at admission is what turns it into a declared gap."""
    import quant_model_agent as agent
    import research_pipeline as rp

    assert agent._EXERCISE_EVIDENCE_GATES == {
        "supports_early_exercise": rp.early_exercise_evidence_is_explicit,
        "requires_exercise_convention": rp.exercise_convention_evidence_is_explicit,
    }


# ---------------------------------------------------------------------
# Claim-text merging
#
# Several specialists routinely cite the SAME paper for different fields, each
# paraphrasing the sentence it needed. Exact-string dedupe never fires on a
# paraphrase, so one source accumulated the same assertion three ways.
# ---------------------------------------------------------------------

_DCF_CLAIM = (
    "The DCF model assumes that the current price equals the sum of expected "
    "future cash flows discounted at a constant discount rate, and solves for "
    "the discount rate that equates that sum with the price."
)
_DCF_RESTATED = (
    "The DCF model assumes that the current price equals the sum of the "
    "security's expected future cash flows discounted at a constant discount "
    "rate, and it solves for the discount rate that equates that sum with the "
    "price; the paper cautions against absolute reliance on this assumption."
)
_DCF_DISTINCT = (
    "The chapter explicitly states that valuing options requires techniques "
    "other than the DCF formula, such as the well-known Black-Scholes model."
)


def test_a_paraphrase_of_one_claim_is_not_kept_twice():
    import research_pipeline as rp

    merged = rp.merge_claim_text(_DCF_CLAIM, _DCF_RESTATED)
    assert merged.count("current price equals the sum") == 1
    # The longer, more informative phrasing is the one that survives.
    assert "cautions against absolute reliance" in merged


def test_a_different_claim_about_the_same_paper_survives():
    import research_pipeline as rp

    merged = rp.merge_claim_text(_DCF_CLAIM, _DCF_RESTATED, _DCF_DISTINCT)
    assert "Black-Scholes" in merged
    assert merged.count("current price equals the sum") == 1
    assert len(merged) < len(_DCF_CLAIM) + len(_DCF_RESTATED) + len(_DCF_DISTINCT)


def test_merging_the_same_source_twice_is_idempotent():
    import research_pipeline as rp

    once = rp.merge_claim_text(_DCF_CLAIM, _DCF_DISTINCT)
    assert rp.merge_claim_text(once, _DCF_CLAIM) == once
    assert rp.dedupe_claim_sentences(once) == once


def test_source_merge_uses_the_deduplicating_join():
    """The defect was in _merge_source, not only in the helper."""
    import research_pipeline as rp

    merged = rp._merge_source(
        {"id": "paper", "title": "T", "claim_text": _DCF_CLAIM},
        {"id": "paper", "title": "T", "claim_text": _DCF_RESTATED},
    )
    assert merged["claim_text"].count("current price equals the sum") == 1


def test_no_stored_source_restates_one_claim():
    """Whole-graph guard: nothing shipped carries a redundant sentence."""
    from rdflib import RDF

    import quant_model_graph as graph
    import research_pipeline as rp

    drafts = graph.load_drafts()
    offenders = []
    for evidence in drafts.subjects(RDF.type, graph.QF.Evidence):
        for claim in drafts.objects(evidence, graph.QF.claimText):
            if rp.dedupe_claim_sentences(str(claim)) != str(claim):
                title = next(drafts.objects(evidence, graph.DCT.title), evidence)
                offenders.append(str(title))
    assert not offenders, f"redundant claim text still stored for: {offenders}"


# ---------------------------------------------------------------------
# qf:PricingModel must be earned, not defaulted
# ---------------------------------------------------------------------

_HAZARD_OUTPUTS = [
    {"label": "estimated interval hazard probability",
     "definition": "The fitted conditional probability of event occurrence in each interval."},
    {"label": "recaptured survival function",
     "definition": "The fitted survival probabilities across intervals."},
    {"label": "maximum-likelihood regression coefficients",
     "definition": "Estimated coefficients quantifying how each covariate shifts the hazard odds."},
]


def test_a_model_that_outputs_no_price_is_not_typed_a_pricing_model():
    """A discrete-time survival model was typed qf:PricingModel.

    The ontology defines that class as a model whose primary output is a
    theoretical value for a financial instrument. Hazard probabilities, a
    survival function and regression coefficients are none of those, and the
    type was the first line of the record a reviewer reads.
    """
    import research_pipeline as rp

    assert not rp.prices_a_financial_instrument(
        "A survival-analysis model for time-to-event data measured in discrete intervals.",
        _HAZARD_OUTPUTS,
    )


def test_a_model_that_outputs_a_price_still_earns_the_type():
    import research_pipeline as rp

    assert rp.prices_a_financial_instrument(
        "Closed-form solution for the theoretical price of a European option.",
        [{"label": "theoretical option price",
          "definition": "The model's closed-form fair value for a call or put."}],
    )
    # Read off the record's own outputs, not the model's name: a valuation
    # model that produces an intrinsic value qualifies too.
    assert rp.prices_a_financial_instrument(
        "Values a security by discounting its expected future cash flows.",
        [{"label": "intrinsic value of the firm or stock",
          "definition": "The present value estimate of the firm's equity."}],
    )


def test_prose_about_pricing_does_not_make_a_record_a_pricing_model():
    """The class turns on the OUTPUT, so that is what is read.

    A definition is prose about the model and readily says "pricing" for a
    model that prices nothing; an output that names no price is decisive.
    """
    import research_pipeline as rp

    assert not rp.prices_a_financial_instrument(
        "A survival model widely used in credit risk pricing applications.",
        _HAZARD_OUTPUTS,
    )
    # With no outputs at all there is nothing better to read than the prose.
    assert rp.prices_a_financial_instrument(
        "Computes the theoretical price of a European option.", [])


def test_no_stored_model_claims_pricing_without_a_priced_output():
    """Whole-graph guard, across approved and draft records alike."""
    from rdflib import RDF, RDFS
    from rdflib.namespace import SKOS

    import quant_model_graph as graph
    import research_pipeline as rp

    offenders = []
    for source in (graph.load_ontology(), graph.load_drafts()):
        for uri in set(source.subjects(RDF.type, graph.QF.QuantitativeModel)):
            if (uri, RDF.type, graph.QF.PricingModel) not in source:
                continue
            outputs = [
                {"label": str(next(source.objects(out, RDFS.label), "")),
                 "definition": str(next(source.objects(out, SKOS.definition), ""))}
                for out in source.objects(uri, graph.QF.hasOutput)
            ]
            definition = str(next(source.objects(uri, SKOS.definition), ""))
            if not rp.prices_a_financial_instrument(definition, outputs):
                offenders.append(str(next(source.objects(uri, RDFS.label), uri)))
    assert not offenders, f"typed qf:PricingModel without a priced output: {offenders}"


def test_exercise_is_marked_inapplicable_only_for_models_with_nothing_to_exercise():
    """Read off inputs, outputs, equations and instruments - never the prose.

    The discounted-cash-flow definition names the Black-Scholes model in order
    to say DCF cannot value options, so any check that read the definition
    concluded the opposite of what the sentence means.
    """
    import research_pipeline as rp

    option_record = {
        "inputs": [{"label": "strike price (K)",
                    "definition": "Price at which the option may be exercised."}],
        "outputs": [{"label": "theoretical option price"}],
        "equations": [],
    }
    hazard_record = {
        "inputs": [{"label": "person-period data set"}],
        "outputs": [{"label": "estimated interval hazard probability"}],
        "equations": [{"label": "logistic discrete-time hazard regression"}],
    }
    dcf_record = {
        "inputs": [{"label": "discount rate / cost of capital"}],
        "outputs": [{"label": "intrinsic value of the firm or stock"}],
        "equations": [{"label": "Gordon growth continuing value"}],
        "definition": ("Distinguished from Black-Scholes option pricing, which "
                       "must be used instead of DCF for valuing options."),
    }

    assert rp.prices_exercisable_claims(option_record)
    assert not rp.prices_exercisable_claims(hazard_record)
    assert not rp.prices_exercisable_claims(dcf_record)


def test_every_option_model_in_the_graph_is_recognised_as_exercisable():
    """Guards the discrimination this rests on, against the real records."""
    from rdflib import RDF, RDFS
    from rdflib.namespace import SKOS

    import quant_model_graph as graph
    import research_pipeline as rp

    wrong = []
    for source in (graph.load_ontology(), graph.load_drafts()):
        for uri in set(source.subjects(RDF.type, graph.QF.QuantitativeModel)):
            record = {}
            for key, predicate in (("inputs", graph.QF.hasInput),
                                   ("outputs", graph.QF.hasOutput),
                                   ("equations", graph.QF.hasEquation)):
                record[key] = [
                    {"label": str(next(source.objects(node, RDFS.label), "")),
                     "definition": str(next(source.objects(node, SKOS.definition), ""))}
                    for node in source.objects(uri, predicate)
                ]
            record["applies_to"] = [str(a) for a in source.objects(uri, graph.QF.appliesTo)]
            states_convention = bool(list(
                source.objects(uri, graph.QF.requiresExerciseConvention)))
            # A record that states a convention must be recognised as having
            # one; otherwise the pipeline would mark a real field inapplicable.
            if states_convention and not rp.prices_exercisable_claims(record):
                wrong.append(str(next(source.objects(uri, RDFS.label), uri)))
    assert not wrong, f"states an exercise convention but reads as non-exercisable: {wrong}"


# ---------------------------------------------------------------------
# Gap closing: automatic on a fresh draft, and recordable by a reviewer
# ---------------------------------------------------------------------

def test_a_fresh_draft_closes_its_own_gaps_without_being_asked(monkeypatch, tmp_path):
    """enrich_draft existed but only ever ran from the CLI.

    A reviewer had to know to run it, so every automatically drafted record
    arrived carrying gaps that a targeted second pass could have closed.
    """
    import quant_model_agent as agent

    monkeypatch.setenv("QM_AUTO_ENRICH", "1")
    assert agent._auto_enrich_enabled()
    monkeypatch.setenv("QM_AUTO_ENRICH", "0")
    assert not agent._auto_enrich_enabled()

    source = inspect.getsource(agent.research_quant_model)
    assert "enrich_draft" in source, "drafting no longer closes its own gaps"
    assert "_auto_enrich_enabled()" in source


def test_enrichment_is_never_sent_after_an_inapplicable_field():
    """The work queue is the GAP list, not every absent field.

    A survival model must never be sent looking for an exercise convention it
    cannot have, however long it searches.
    """
    import quant_model_graph as graph

    drafts = graph.load_drafts()
    model_uri = graph.find_model(drafts, "discrete hazard rate")
    gaps = {str(o) for o in drafts.objects(model_uri, graph.QF.fieldNotDetermined)}
    inapplicable = {str(o) for o in drafts.objects(model_uri, graph.QF.fieldNotApplicable)}
    assert inapplicable
    assert not (gaps & inapplicable)

    source = inspect.getsource(__import__("quant_model_agent").enrich_draft)
    assert "fieldNotDetermined" in source
    assert "fieldNotApplicable" not in source


def test_a_reviewer_can_record_what_they_resolved_not_just_that_they_did():
    """clear-gap removed the marker and wrote no value.

    An enrichable field then stayed absent, so the record failed the approval
    shapes on the next breath and nothing said why.
    """
    from rdflib import RDF

    import quant_model_graph as graph

    drafts = graph.load_drafts()
    model_uri = graph.find_model(drafts, "Discounted Cash Flow")
    families = list(drafts.objects(model_uri, graph.QF.modelFamily))
    assert families, "the reviewer-supplied family should be on the record"
    assert not list(drafts.objects(model_uri, graph.QF.fieldNotDetermined))

    # Written through the pipeline's own validated path, so it is a real
    # typed individual rather than a loose string.
    family = families[0]
    assert (family, RDF.type, graph.QF.ModelFamily) in drafts


def test_a_reviewer_cannot_clear_a_gap_with_a_value_the_pipeline_would_reject(monkeypatch, tmp_path):
    import quant_model_agent as agent
    import quant_model_graph as graph

    drafts_path = tmp_path / "drafts.ttl"
    drafts_path.write_text(
        graph.load_drafts().serialize(format="turtle"), encoding="utf-8")
    monkeypatch.setattr(graph, "DRAFTS_PATH", drafts_path)

    before = graph.load_drafts()
    hazard = graph.find_model(before, "discrete hazard rate")
    assert "model_family" in {str(o) for o in before.objects(
        hazard, graph.QF.fieldNotDetermined)}

    # Prose is not an identifier, and the same guard that rejects it from a
    # specialist must reject it from a reviewer.
    result = agent.flag_research_gap(
        "discrete hazard rate", ["model_family"], clear=True,
        values={"model_family": "a family of survival models, broadly speaking"},
        reason="attempted",
    )
    assert not result["ok"]
    after = graph.load_drafts()
    assert "model_family" in {str(o) for o in after.objects(
        hazard, graph.QF.fieldNotDetermined)}, "gap was cleared despite a bad value"


def test_a_run_refused_for_what_its_sources_ARE_is_not_retryable():
    """A leveraged buyout run was retried and cost $0.61 for the same answer.

    Fifteen sources, every one refused for being a book chapter. Nothing about
    a publication's kind changes between attempts, so inviting a retry was
    simply wrong.
    """
    import quant_model_agent as agent

    every_source_excluded = [
        {"kind": "source_rejected", "reason": "excluded_publication:book chapter"},
        {"kind": "source_rejected", "reason": "excluded_publication:thesis"},
    ]
    assert agent._categorically_excluded_sources(every_source_excluded) == {
        "book chapter", "thesis",
    }

    # One unusable source among usable ones is an ordinary run: still retryable.
    mixed = [
        {"kind": "source_rejected", "reason": "excluded_publication:arxiv"},
        {"kind": "source_rejected", "reason": "missing:claim_text"},
    ]
    assert agent._categorically_excluded_sources(mixed) == set()
    assert agent._categorically_excluded_sources([]) == set()
    assert agent._categorically_excluded_sources(
        [{"kind": "claim_dropped", "reason": "source_rejected_or_capped"}]) == set()


def test_academic_books_are_an_authoritative_source_type():
    """Whole classes of model are documented in books and nowhere else."""
    import quant_model_graph as graph
    import research_pipeline as rp

    chapter = rp.normalise_source({
        "id": "viebig2012", "title": "Assumptions in LBO models",
        "venue": "Equity Valuation: Models from Leading Investment Banks",
        "source_type": "book chapter", "creators": "Viebig", "year": "2012",
        "url": "https://doi.org/10.1002/x", "claim_text": "c",
    })
    assert chapter["source_type"] == "AcademicBook"
    assert not rp.source_issues(chapter)

    # Declared in the vocabulary, so the builder can type the Evidence node.
    ontology = graph.load_ontology()
    assert (graph.QF.AcademicBook, RDF.type, graph.QF.SourceType) in ontology


def test_a_book_is_ranked_below_a_peer_reviewed_paper():
    """Admitting books did not make them equal to journal peer review."""
    import context_retriever as cr

    assert cr.SOURCE_QUALITY["PeerReviewedPaper"] > cr.SOURCE_QUALITY["AcademicBook"]
    assert cr.SOURCE_QUALITY["AcademicBook"] > cr.SOURCE_QUALITY["InstitutionalSource"]


def test_a_quant_title_about_order_books_is_not_mistaken_for_a_book():
    """"Limit order book" is everywhere in this field's titles."""
    import research_pipeline as rp

    paper = rp.normalise_source({
        "id": "ob", "title": "Limit order book dynamics and price impact",
        "venue": "Quantitative Finance", "source_type": "PeerReviewedPaper",
        "creators": "A", "year": "2021", "url": "https://doi.org/10.1/x",
        "claim_text": "c",
    })
    assert paper["source_type"] == "PeerReviewedPaper"


def test_field_recovery_asks_the_declared_fallback_role():
    """_FIELD_OWNERS declares a fallback and recovery used to ignore it.

    It asked the owning role twice and gave up, so `assumptions` - which falls
    back from `mechanics` to `limitations` - killed three separate runs while
    a role reading the same papers was never asked.
    """
    calls = []

    async def runner(model, role, brief, attempt=1, search_override=None):
        calls.append(role)
        if role == "mechanics":
            return {"role": role, "claims": [], "sources": []}
        return {
            "role": role,
            "claims": [{"field": "assumptions",
                        "value": [{"local_name": "GoingConcern", "label": "going concern",
                                   "definition": "The firm continues operating."}],
                        "evidence_ref": "src"}],
            "sources": [_source("src")],
        }

    packet = asyncio.run(qma.research_model_field(
        MODEL, "assumptions", specialist_runner=runner))

    assert calls == ["mechanics", "limitations"]
    assert packet["role"] == "limitations"
    assert packet["field_status"] == rp.FieldStatus.COMPLETE.value
    assert packet["claims"]


def test_the_fallback_is_not_paid_for_when_the_owner_succeeds():
    calls = []

    async def runner(model, role, brief, attempt=1, search_override=None):
        calls.append(role)
        return {
            "role": role,
            "claims": [{"field": "assumptions",
                        "value": [{"local_name": "NoArbitrage", "label": "no arbitrage",
                                   "definition": "Prices admit no arbitrage."}],
                        "evidence_ref": "src"}],
            "sources": [_source("src")],
        }

    packet = asyncio.run(qma.research_model_field(
        MODEL, "assumptions", specialist_runner=runner))

    assert calls == ["mechanics"]
    assert packet["field_status"] == rp.FieldStatus.COMPLETE.value


# ---------------------------------------------------------------------
# Valuation is its own kind of model
# ---------------------------------------------------------------------

def test_an_enterprise_value_is_not_a_traded_contract_price():
    """Two models doing the same work sat in two different classes.

    Discounted cash flow was typed qf:PricingModel because "intrinsic value"
    reads as a price, and the leveraged buyout model fell through to
    qf:StatisticalModel because "equity value realized at exit" matched
    nothing. Neither estimates anything from data, and neither prices a traded
    contract.
    """
    import research_pipeline as rp

    lbo_outputs = [
        {"label": "equity value realized at exit"},
        {"label": "sponsor returns (IRR and money multiple)"},
        {"label": "projected debt balances and coverage ratios"},
    ]
    dcf_outputs = [
        {"label": "intrinsic value of the firm or stock"},
        {"label": "continuing (terminal) value"},
    ]
    option_outputs = [{"label": "theoretical option price"}]
    hazard_outputs = [
        {"label": "estimated interval hazard probability"},
        {"label": "recaptured survival function"},
    ]

    assert rp.classify_model_type("", lbo_outputs) == "ValuationModel"
    assert rp.classify_model_type("", dcf_outputs) == "ValuationModel"
    assert rp.classify_model_type("", option_outputs) == "PricingModel"
    assert rp.classify_model_type("", hazard_outputs) == "StatisticalModel"


def test_a_pricing_model_that_mentions_cost_of_capital_stays_a_pricing_model():
    """The traded-contract test runs first, deliberately."""
    import research_pipeline as rp

    assert rp.classify_model_type("", [
        {"label": "theoretical option price",
         "definition": "Discounted at the firm's cost of capital."},
    ]) == "PricingModel"


def test_every_stored_model_carries_the_class_its_outputs_earn():
    from rdflib import RDF, RDFS
    from rdflib.namespace import SKOS

    import quant_model_graph as graph
    import research_pipeline as rp

    kinds = {"PricingModel", "ValuationModel", "StatisticalModel", "RiskModel"}
    wrong = []
    for source in (graph.load_ontology(), graph.load_drafts()):
        for uri in set(source.subjects(RDF.type, graph.QF.QuantitativeModel)):
            outputs = [
                {"label": str(next(source.objects(node, RDFS.label), "")),
                 "definition": str(next(source.objects(node, SKOS.definition), ""))}
                for node in source.objects(uri, graph.QF.hasOutput)
            ]
            definition = str(next(source.objects(uri, SKOS.definition), ""))
            expected = rp.classify_model_type(definition, outputs)
            have = {str(t).rsplit("#", 1)[-1] for t in source.objects(uri, RDF.type)} & kinds
            if have != {expected}:
                wrong.append((str(next(source.objects(uri, RDFS.label), uri)), sorted(have), expected))
    assert not wrong, wrong


def test_valuation_model_is_declared_alongside_its_family():
    from rdflib import RDFS

    import quant_model_graph as graph

    ontology = graph.load_ontology()
    kinds = {str(c).rsplit("#", 1)[-1]
             for c in ontology.subjects(RDFS.subClassOf, graph.QF.QuantitativeModel)}
    assert {"PricingModel", "RiskModel", "StatisticalModel", "ValuationModel"} <= kinds

    drafts = graph.load_drafts()
    dcf = graph.find_model(drafts, "Discounted Cash Flow")
    family = next(drafts.objects(dcf, graph.QF.modelFamily))
    assert str(family).endswith("ValuationFamily")


# ---------------------------------------------------------------------
# Specialist budgets
# ---------------------------------------------------------------------

def test_every_specialist_budget_clears_its_observed_working_cost():
    """Budget exhaustion was the largest single cause of failed collection.

    Fifteen logged failures were "Reached maximum budget", and every role that
    succeeded peaked within 80-95% of its cap, so any search needing one more
    turn died.
    """
    import quant_model_agent as agent

    observed_peaks = {
        "identity": 0.1226, "mechanics": 0.1888, "method": 0.1341,
        "calibration": 0.1999, "limitations": 0.1954,
    }
    for role, peak in observed_peaks.items():
        cap = agent._SPECIALIST_BUDGET_USD[role]
        assert cap >= peak * 1.75, f"{role} cap {cap} leaves no room over {peak}"

    # A specialist given more money needs the time to spend it.
    assert agent._SPECIALIST_TIMEOUT_SECONDS >= 180


def test_the_budget_table_is_scalable_without_editing_code():
    import importlib
    import os

    import quant_model_agent as agent

    baseline = dict(agent._SPECIALIST_BUDGET_USD)
    os.environ["QM_SPECIALIST_BUDGET_SCALE"] = "0.5"
    try:
        reloaded = importlib.reload(agent)
        for role, cap in reloaded._SPECIALIST_BUDGET_USD.items():
            assert cap == pytest.approx(baseline[role] * 0.5, rel=1e-6)
    finally:
        os.environ.pop("QM_SPECIALIST_BUDGET_SCALE", None)
        importlib.reload(agent)
# ---------------------------------------------------------------------
# The instrument link (qf:appliesTo)
# ---------------------------------------------------------------------

def test_instrument_vocabulary_matches_the_fibo_teaching_profile():
    """The closed list must be exactly what the profile declares as instruments.

    rp.INSTRUMENT_CLASS_CURIES is hardcoded so a prompt can read it verbatim,
    and a hardcoded copy of an ontology's contents drifts. The resolver behind
    qf:appliesTo validates the CURIE PREFIX only, so a class that quietly fell
    out of the profile would keep resolving to a syntactically perfect URI that
    nothing can dereference.
    """
    from pathlib import Path

    from rdflib import Graph, URIRef
    from rdflib.namespace import RDFS

    profile = Graph()
    profile.parse(Path(__file__).resolve().parent.parent / "fibo_ontology.ttl",
                  format="turtle")
    root = URIRef(qma.FIBO_PREFIXES["fibo-fbc-fi-fi"] + "FinancialInstrument")

    declared = {root}
    frontier = [root]
    while frontier:
        for child in profile.subjects(RDFS.subClassOf, frontier.pop()):
            if isinstance(child, URIRef) and child not in declared:
                declared.add(child)
                frontier.append(child)

    assert {qma._resolve_curie(c) for c in rp.INSTRUMENT_CLASS_CURIES} == declared


def test_an_invented_instrument_class_never_reaches_the_graph():
    """A plausible CURIE under a real prefix is the failure mode to block.

    fibo-der-drc-opt:BarrierOption reads exactly like the real classes beside
    it and exists in neither FIBO's Options module nor this profile. With only
    a prefix check in front of it, the draft would carry a dangling reference
    that no reasoner or query could ever follow.
    """
    assert rp.normalise_instrument("fibo-der-drc-opt:BarrierOption") is None
    assert rp.normalise_instruments(["barrier option", "asian option"]) == []
    assert not qma._claim_value_shape_valid(
        "applies_to", ["fibo-der-drc-opt:BarrierOption"])

    record = {
        "uri_local_name": "InventedInstrumentModel",
        "label": "Invented instrument model",
        "definition": "A model.",
        "inputs": [{"local_name": "Spot", "label": "spot", "definition": "spot"}],
        "outputs": [{"local_name": "Price", "label": "price", "definition": "price"}],
        "assumptions": [],
        "equations": [],
        "sources": [_source()],
        "implementation": {"available": False},
        "applies_to": ["fibo-der-drc-opt:BarrierOption"],
    }
    with pytest.raises(ValueError, match="not a FIBO instrument class"):
        qma.build_draft_graph(record)


def test_instrument_prose_maps_onto_the_most_specific_declared_class():
    assert rp.normalise_instruments("vanilla options") == [
        "fibo-der-drc-opt:VanillaOption"]
    # Agents reach for the {"local_name": ...} object by habit, because every
    # other list-valued field in the schema uses it.
    assert rp.normalise_instruments([{"local_name": "EquityOption"}]) == [
        "fibo-der-drc-opt:EquityOption"]
    # Ordered by specificity, not by whatever order an agent emitted.
    assert rp.normalise_instruments(
        ["fibo-fbc-fi-fi:Option", "fibo-der-drc-opt:VanillaOption"]
    ) == ["fibo-der-drc-opt:VanillaOption", "fibo-fbc-fi-fi:Option"]


def test_the_refiner_audits_the_instrument_link():
    """It could not before: a field absent from _FIELD_PREDICATES is invisible.

    The audit loop iterates that dict, so applies_to produced no finding on any
    of the thirteen draft models that had never been given one. An empty field
    read as a decision that the model prices nothing, rather than as a field
    nobody had ever looked at.
    """
    import quant_model_refiner as refiner

    assert refiner._FIELD_PREDICATES["applies_to"] == qmg.QF.appliesTo
    assert "applies_to" in refiner._RECONCILED_FIELDS
    # _AUTO_REPAIR_FIELDS is derived from the value-shape table. An audited
    # field no writer can fill would report the same gap forever.
    assert "applies_to" in refiner._AUTO_REPAIR_FIELDS
    assert refiner._EVIDENCE_HINTS["applies_to"].search(
        "calibrated to vanilla options on major equity indexes")


def test_a_model_that_prices_no_contract_declares_the_link_inapplicable():
    """Discounted cash flow has no instrument class and never will have one.

    Leaving it not_determined would queue a research job that cannot succeed
    and would block approval permanently. A model that DOES price a contract
    the closed list cannot name - a swaption under BGM - keeps the gap, because
    closing that one means extending the profile.
    """
    dcf = {
        "inputs": [{"label": "discount rate / cost of capital"}],
        "outputs": [{"label": "intrinsic value of the firm"}],
        "equations": [{"label": "Gordon growth continuing value"}],
    }
    assert not rp.prices_exercisable_claims(dcf)

    # A CURIE's local name is CamelCase, so the instrument link only counts
    # towards this test once the name is split back into words.
    assert rp.prices_exercisable_claims(
        {**dcf, "applies_to": ["fibo-der-drc-opt:VanillaOption"]})


def test_the_instrument_link_is_researched_by_a_named_owner():
    """Nothing produced this field before - only the RDF builder consumed it.

    Six hand-authored JSON records in quant_model_sources carried applies_to;
    every model that came through the autonomous path had it empty, because no
    role listed it as an output and no owner claimed it.
    """
    assert "applies_to" in rp.CANONICAL_FIELDS
    assert "applies_to" in rp.ENRICHABLE_FIELDS
    assert "applies_to" in qma._ROLE_OUTPUT_FIELDS["method"]
    assert qma._FIELD_OWNERS["applies_to"] == (("method",), ("mechanics",))
    # A controlled-vocabulary mapping of a sourced claim, never a prior: a
    # coordinator that lost every owning role must report the gap rather than
    # guess "probably a vanilla option".
    assert "applies_to" in qma._EVIDENCE_ONLY_FIELDS
    assert rp.canonical_claim_field("method", "instruments") == "applies_to"
    assert rp.canonical_claim_field("mechanics", "applies_to") == "applies_to"
