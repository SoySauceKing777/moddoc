"""
tests/test_research_coverage.py - the research pipeline's gap-reporting.

These cover the failure the Variance Gamma run exposed: a specialist times out,
the field it owned comes back empty (or worse, filled from the coordinator's
priors), and the resulting draft passes SHACL looking exactly like a complete
one. Nothing here touches the network - the coverage logic operates on
specialist packets that are plain dicts.
"""

from __future__ import annotations

import pytest
from rdflib import Graph, Literal

import quant_model_agent as qma
import quant_model_graph as qmg

QF = qmg.QF


def _packet(role, claims=(), error=None):
    return {"role": role, "claims": [{"field": f, "value": "x", "evidence_ref": "s1"}
                                     for f in claims],
            "sources": [], **({"error": error} if error else {})}


# ---------------------------------------------------------------------
# The three-way distinction
# ---------------------------------------------------------------------

def test_all_specialists_succeed_means_no_gaps():
    coverage = qma._coverage_report([
        _packet("identity", ["label", "model_family"]),
        _packet("mechanics", ["definition", "inputs", "outputs", "assumptions", "equations"]),
        _packet("method", ["numerical_method", "requires_exercise_convention",
                           "supports_early_exercise"]),
        _packet("calibration", ["calibration_parameters"]),
        _packet("limitations", ["limitations"]),
    ])
    assert coverage["complete"]
    assert coverage["not_determined"] == []


def test_empty_from_a_healthy_specialist_is_a_finding_not_a_gap():
    """Monte Carlo genuinely has no calibration parameters. A specialist that
    ran and found none must NOT be reported as a gap."""
    coverage = qma._coverage_report([
        _packet("identity", ["label", "model_family"]),
        _packet("mechanics", ["definition", "inputs", "outputs", "assumptions", "equations"]),
        _packet("method", ["numerical_method", "requires_exercise_convention",
                           "supports_early_exercise"]),
        _packet("calibration", []),          # ran, found nothing
        _packet("limitations", ["limitations"]),
    ])
    assert coverage["fields"]["calibration_parameters"] == "empty_confirmed"
    assert "calibration_parameters" not in coverage["not_determined"]
    assert coverage["complete"]


def test_failed_owner_makes_the_field_not_determined():
    """The Variance Gamma case: every role that could supply calibration
    failed, so its absence says nothing about the model."""
    coverage = qma._coverage_report([
        _packet("identity", [], error="specialist_timeout"),
        _packet("mechanics", ["definition", "inputs", "outputs", "assumptions", "equations"]),
        _packet("method", [], error="specialist_timeout"),
        _packet("calibration", [], error="specialist_timeout"),
        _packet("limitations", ["limitations"]),
    ])
    assert coverage["fields"]["calibration_parameters"] == "not_determined"
    assert "calibration_parameters" in coverage["not_determined"]
    assert "requires_exercise_convention" in coverage["not_determined"]
    assert not coverage["complete"]
    assert set(coverage["roles_failed"]) == {"identity", "method", "calibration"}


def test_a_surviving_fallback_owner_rescues_the_field():
    """calibration_parameters lists three possible owners. Losing the primary
    one is not the same as losing the field - which is the point of declaring
    fallbacks after the single-owner design failed twice live."""
    coverage = qma._coverage_report([
        _packet("identity", ["label"]),
        _packet("mechanics", ["definition", "calibration_parameters"]),
        _packet("method", [], error="specialist_timeout"),
        _packet("calibration", [], error="specialist_timeout"),
        _packet("limitations", ["limitations"]),
    ])
    assert coverage["fields"]["calibration_parameters"] == "populated"


# ---------------------------------------------------------------------
# The fabrication guard
# ---------------------------------------------------------------------

def test_contract_rejects_a_value_for_a_field_nobody_researched():
    """The exact Variance Gamma defect: `method` timed out, yet the record
    asserts an exercise convention. That value cannot have come from evidence."""
    record = {
        "uri_local_name": "TestModel", "label": "test", "definition": "d",
        "model_family": "TestFamily", "numerical_method": "TestMethod",
        "sources": [{"id": "s1", "title": "t", "creators": "c", "year": 2000,
                     "venue": "v", "url": "u", "claim_text": "ct"}],
        "inputs": [{"local_name": "A"}], "outputs": [{"local_name": "B"}],
        "assumptions": [{"local_name": "C", "evidence_ref": "s1"}],
        "limitations": [{"local_name": "D", "evidence_ref": "s1"}],
        "equations": [{"local_name": "E", "evidence_ref": "s1"}],
        "requires_exercise_convention": "fibo-sec-dbt-ex:EuropeanExerciseConvention",
        "supports_early_exercise": False,
        "implementation": {"available": False},
        "not_determined": [],
        "_coverage": {"fields": {"requires_exercise_convention": "not_determined"}},
    }
    issues = qma._research_record_issues(record)
    assert "unbacked:requires_exercise_convention" in issues


def test_contract_accepts_a_declared_gap():
    """The same record is fine once the gap is DECLARED rather than filled."""
    record = {
        "uri_local_name": "TestModel", "label": "test", "definition": "d",
        "model_family": "TestFamily", "numerical_method": "TestMethod",
        "sources": [{"id": "s1", "title": "t", "creators": "c", "year": 2000,
                     "venue": "v", "url": "u", "claim_text": "ct"}],
        "inputs": [{"local_name": "A"}], "outputs": [{"local_name": "B"}],
        "assumptions": [{"local_name": "C", "evidence_ref": "s1"}],
        "limitations": [{"local_name": "D", "evidence_ref": "s1"}],
        "equations": [{"local_name": "E", "evidence_ref": "s1"}],
        "supports_early_exercise": False,
        "implementation": {"available": False},
        "not_determined": ["requires_exercise_convention"],
        "_coverage": {"fields": {"requires_exercise_convention": "not_determined"}},
    }
    issues = qma._research_record_issues(record)
    assert not any(i.startswith("missing:requires_exercise_convention") for i in issues)
    assert not any(i.startswith("unbacked:") for i in issues)


# ---------------------------------------------------------------------
# The gap reaches the graph, and blocks approval
# ---------------------------------------------------------------------

def test_not_determined_fields_are_written_into_the_graph():
    evidence = {
        "uri_local_name": "GapTestModel", "label": "gap test", "definition": "d",
        "model_family": "ClosedFormFamily", "numerical_method": "ClosedFormEvaluation",
        "rdf_types": ["PricingModel"], "sources": [], "inputs": [], "outputs": [],
        "assumptions": [], "limitations": [], "equations": [],
        "implementation": {"available": False},
        "not_determined": ["calibration_parameters", "requires_exercise_convention"],
        "_coverage": {"roles_failed": {"method": "specialist_timeout"},
                      "fields": {}, "not_determined": []},
    }
    g, model_uri = qma.build_draft_graph(evidence)
    recorded = {str(o) for o in g.objects(model_uri, QF.fieldNotDetermined)}
    assert recorded == {"calibration_parameters", "requires_exercise_convention"}
    assert any("Research coverage incomplete" in str(o)
               for o in g.objects(model_uri, qmg.RDFS.comment))


def test_a_recorded_gap_blocks_approval():
    """SHACL cannot see the difference - the graph shape is identical either
    way - so the approval gate has to."""
    g = Graph()
    for t in qmg.load_ontology():
        g.add(t)
    uri = QF.GapBlockedModel
    g.add((uri, qmg.RDF.type, QF.QuantitativeModel))
    g.add((uri, qmg.RDFS.label, Literal("gap blocked")))
    g.add((uri, QF.fieldNotDetermined, Literal("calibration_parameters")))
    issues = qmg.validate_provenance(uri, g)
    assert any("research did not establish" in i for i in issues)


def test_shipped_drafts_with_gaps_are_blocked_and_the_rest_pass():
    """End-to-end over the real drafts file: the two models whose specialists
    demonstrably failed are blocked, and no other draft is collateral damage."""
    drafts = qmg.load_drafts()
    blocked, clean = [], []
    for uri in set(drafts.subjects(qmg.RDF.type, QF.QuantitativeModel)):
        check = Graph()
        for t in qmg.load_ontology():
            check.add(t)
        for t in qmg.extract_model_subgraph(drafts, uri):
            check.add(t)
        name = str(uri).rsplit("#", 1)[-1]
        (blocked if qmg.validate_provenance(uri, check) else clean).append(name)
    # No fixed roster: which models carry gaps changes as enrichment closes
    # them, and that is the pipeline working. Exercise semantics are advisory:
    # some models do not document an exercise convention, so those two gaps do
    # not block approval. Every other undetermined field remains blocking.
    drafts_g = qmg.load_drafts()
    for name in blocked:
        gaps = {
            str(value)
            for value in drafts_g.objects(QF[name], QF.fieldNotDetermined)
        }
        assert gaps - {"requires_exercise_convention", "supports_early_exercise"}, \
            f"{name} blocked without a blocking recorded gap"
    for name in clean:
        gaps = {
            str(value)
            for value in drafts_g.objects(QF[name], QF.fieldNotDetermined)
        }
        assert not gaps - {"requires_exercise_convention", "supports_early_exercise"}, \
            f"{name} has an unresolved blocking gap but was not blocked"


# ---------------------------------------------------------------------
# Two-stage validation: a draft may be incomplete, an approval may not
# ---------------------------------------------------------------------

def _incomplete_model_graph():
    """A model missing the enrichable fields, but DECLARING them."""
    g = Graph()
    for t in qmg.load_ontology():
        g.add(t)
    uri = QF.TwoStageTestModel
    g.add((uri, qmg.RDF.type, QF.QuantitativeModel))
    g.add((uri, qmg.RDF.type, QF.PricingModel))
    g.add((uri, qmg.RDFS.label, Literal("two stage test", lang="en")))
    g.add((uri, qmg.SKOS.definition, Literal("d", lang="en")))
    g.add((uri, QF.reviewStatus, QF.Draft))
    g.add((uri, QF.implementedBy, QF.ImplementationUnavailable))
    for field in ("requires_exercise_convention", "supports_early_exercise",
                  "model_family", "numerical_method"):
        g.add((uri, QF.fieldNotDetermined, Literal(field)))
    # the core content a draft must still have
    for prop, cls, local in ((QF.hasInput, QF.ModelInput, "In"),
                             (QF.hasOutput, QF.ModelOutput, "Out"),
                             (QF.hasAssumption, QF.Assumption, "Asm"),
                             (QF.hasEquation, QF.Equation, "Eq")):
        node = QF[f"TwoStageTestModel_{local}"]
        g.add((uri, prop, node))
        g.add((node, qmg.RDF.type, cls))
        g.add((node, qmg.RDFS.label, Literal(local, lang="en")))
        g.add((node, qmg.SKOS.definition, Literal("x", lang="en")))
    g.add((QF["TwoStageTestModel_Eq"], QF.latex, Literal("x=1")))
    ev = QF.TwoStageTestModel_Evidence_S1
    g.add((uri, QF.hasSource, ev))
    g.add((ev, qmg.RDF.type, QF.Evidence))
    g.add((ev, qmg.DCT.title, Literal("t")))
    g.add((ev, QF.claimText, Literal("c")))
    g.add((ev, QF.retrievalDate, Literal("2026-01-01", datatype=qmg.XSD.date)))
    return g, uri


def test_incomplete_draft_passes_draft_stage_validation():
    """A draft is ALLOWED to be incomplete - that is what draft means. Demanding
    completeness here is what pressured the coordinator into inventing an
    exercise convention for Variance Gamma."""
    g, _uri = _incomplete_model_graph()
    conforms, report = qmg.validate_shacl(g, stage="draft")
    assert conforms, report

    # The combined draft gate must use the same stage semantics; provenance
    # must not reintroduce approval-only completeness checks.
    passed, issues, _ = qma.validate_draft(g, _uri)
    assert passed, issues


def test_declared_early_exercise_gap_with_known_convention_does_not_crash():
    """A partial method result may establish the convention before the boolean."""
    g, uri = _incomplete_model_graph()
    g.remove((uri, QF.fieldNotDetermined, Literal("requires_exercise_convention")))
    g.add((
        uri,
        QF.requiresExerciseConvention,
        qmg.FIBO_EXCONV.EuropeanExerciseConvention,
    ))

    passed, issues, _ = qma.validate_draft(g, uri)

    assert passed, issues


def test_the_same_draft_fails_approval_stage_validation():
    """...but it must not become canonical while still incomplete."""
    g, _uri = _incomplete_model_graph()
    conforms, report = qmg.validate_shacl(g, stage="approval")
    assert not conforms
    assert "modelFamily" in report or "ExerciseConvention" in report


# ---------------------------------------------------------------------
# Enrichment: the second pass
# ---------------------------------------------------------------------

GAP_MODEL = "EnrichmentFixtureModel"


@pytest.fixture
def isolated_drafts(tmp_path, monkeypatch):
    """Enrichment WRITES, so redirect the drafts file - a test must never leave
    stub evidence in the real graph.

    It also INJECTS its own model carrying known gaps rather than borrowing a
    real one. Earlier versions asserted against VarianceGamma's gaps, which
    passed until a live enrichment run legitimately closed them - a test that
    breaks because the pipeline succeeded is testing the wrong thing.
    """
    copy = tmp_path / "drafts.ttl"
    g = qmg.load_drafts()
    uri = QF[GAP_MODEL]
    g.add((uri, qmg.RDF.type, QF.QuantitativeModel))
    g.add((uri, qmg.RDFS.label, Literal("Enrichment Fixture", lang="en")))
    g.add((uri, QF.reviewStatus, QF.NeedsReview))
    for field in ("calibration_parameters", "requires_exercise_convention",
                  "supports_early_exercise"):
        g.add((uri, QF.fieldNotDetermined, Literal(field)))
    header = (qmg.DRAFTS_HEADER_PATH.read_text(encoding="utf-8")
              if qmg.DRAFTS_HEADER_PATH.exists() else "")
    copy.write_text(header + "\n" + g.serialize(format="turtle"), encoding="utf-8")
    monkeypatch.setattr(qmg, "DRAFTS_PATH", copy)
    monkeypatch.setattr(qmg, "RESEARCH_LOG_PATH", tmp_path / "log.jsonl")
    return copy


def test_enrichment_closes_only_the_gaps_it_actually_sourced(isolated_drafts):
    """The heart of the two-pass design: a targeted pass fills what it can find
    and leaves the rest DECLARED, so the draft stays resumable rather than
    silently completed."""
    import asyncio

    async def runner(model, role, brief, attempt=1, search_override=None):
        if role != "calibration":
            return {"role": role, "claims": [], "sources": [],
                    "error": "specialist_timeout"}
        return {"role": role,
                "sources": [{"id": "s1", "title": "T", "creators": "A",
                             "claim_text": "defines the parameters"}],
                "claims": [{"field": "calibration_parameters", "evidence_ref": "s1",
                            "value": [{"local_name": "Sigma", "label": "sigma",
                                       "definition": "volatility"}]}]}

    # Simulate the malformed first-pass artifact this repair is replacing.
    before = qmg.load_drafts()
    stale = QF[f"{GAP_MODEL}_CalibrationParameter1"]
    before.add((QF[GAP_MODEL], QF.hasCalibrationParameter, stale))
    before.add((stale, qmg.RDF.type, QF.CalibrationParameter))
    before.add((stale, qmg.RDFS.label, Literal("generic parameter", lang="en")))
    header = (qmg.DRAFTS_HEADER_PATH.read_text(encoding="utf-8")
              if qmg.DRAFTS_HEADER_PATH.exists() else "")
    qmg.DRAFTS_PATH.write_text(
        header + "\n" + before.serialize(format="turtle"), encoding="utf-8"
    )

    result = asyncio.run(qma.enrich_draft("Enrichment Fixture", specialist_runner=runner))
    assert result["resolved"] == ["calibration_parameters"]
    assert set(result["still_missing"]) == {"requires_exercise_convention",
                                            "supports_early_exercise"}

    g = qmg.load_drafts()
    uri = QF[GAP_MODEL]
    parameters = list(g.objects(uri, QF.hasCalibrationParameter))
    assert parameters == [QF[f"{GAP_MODEL}_Sigma"]]
    assert not list(g.triples((stale, None, None)))
    remaining = {str(o) for o in g.objects(uri, QF.fieldNotDetermined)}
    assert remaining == {"requires_exercise_convention", "supports_early_exercise"}


def test_enrichment_searches_for_the_missing_FIELD_not_the_role(isolated_drafts):
    """The second pass knows exactly which fact is missing, so its Consensus
    query must be about that fact.

    Before this, enrichment reused the role-level query - chasing a missing
    calibration parameter list by searching "how is this model evaluated",
    which is the wrong question and wastes the retry the gap exists to fund.
    """
    import asyncio
    captured: dict[str, str] = {}

    async def runner(model, role, brief, attempt=1, search_override=None):
        captured[role] = search_override or ""
        return {"role": role, "claims": [], "sources": []}

    asyncio.run(qma.enrich_draft("Enrichment Fixture", specialist_runner=runner))

    calibration_query = captured.get("calibration", "")
    assert "calibrated to market data" in calibration_query
    assert "Enrichment Fixture" in calibration_query
    # Consensus first, WebSearch as the escalation - stated in the query itself,
    # not left to the system prompt alone.
    assert "Consensus first" in calibration_query
    assert "escalate to WebSearch" in calibration_query

    method_query = captured.get("method", "")
    assert "European-exercise" in method_query or "early exercise" in method_query
    # and it must NOT be the generic role template
    assert "closed form, Fourier or characteristic-function" not in calibration_query


def test_enrichment_groups_fields_that_share_a_role(isolated_drafts):
    """exercise convention and early-exercise support are the same literature,
    so they cost one search between them, not two."""
    import asyncio
    calls: list[str] = []

    async def runner(model, role, brief, attempt=1, search_override=None):
        calls.append(role)
        return {"role": role, "claims": [], "sources": []}

    asyncio.run(qma.enrich_draft("Enrichment Fixture", specialist_runner=runner))
    assert calls.count("method") == 1, "the two method-owned gaps must share one call"


def test_enrichment_never_invents_a_value(isolated_drafts):
    """A specialist that finds nothing must leave the gap open, not close it."""
    import asyncio

    async def runner(model, role, brief, attempt=1, search_override=None):
        return {"role": role, "claims": [], "sources": []}

    before = {str(o) for o in qmg.load_drafts().objects(QF[GAP_MODEL], QF.fieldNotDetermined)}
    result = asyncio.run(qma.enrich_draft("Enrichment Fixture", specialist_runner=runner))
    after = {str(o) for o in qmg.load_drafts().objects(QF[GAP_MODEL], QF.fieldNotDetermined)}
    assert result["resolved"] == []
    assert after == before


def test_enrichment_is_a_noop_for_a_complete_draft(isolated_drafts):
    import asyncio

    async def runner(model, role, brief, attempt=1, search_override=None):  # pragma: no cover - must not run
        raise AssertionError("no specialist should run for a draft with no gaps")

    result = asyncio.run(qma.enrich_draft("Heston", specialist_runner=runner))
    assert result["gaps"] == []


# ---------------------------------------------------------------------
# Vocabulary repair
# ---------------------------------------------------------------------

def test_every_draft_vocabulary_individual_is_typed():
    """A minted qf:ModelFamily / qf:NumericalMethod that is never typed passes
    SHACL at draft time and fails at promotion time. repair_draft_vocabulary()
    fixes drafts written before the builder started typing them."""
    drafts = qmg.load_drafts()
    for prop, cls in ((QF.modelFamily, QF.ModelFamily),
                      (QF.numericalMethod, QF.NumericalMethod)):
        for obj in set(drafts.objects(None, prop)):
            assert (obj, qmg.RDF.type, cls) in drafts, f"{obj} is not typed as {cls}"


def test_subgraph_extraction_carries_vocabulary_individuals():
    """extract_model_subgraph must follow modelFamily/numericalMethod, or a
    model with a newly-minted family validates at draft time and fails at
    promotion time."""
    drafts = qmg.load_drafts()
    uri = QF.VarianceGamma
    if uri not in set(drafts.subjects()):
        pytest.skip("VarianceGamma draft not present")
    sub = qmg.extract_model_subgraph(drafts, uri)
    families = list(sub.objects(uri, QF.modelFamily))
    assert families
    assert (families[0], qmg.RDF.type, QF.ModelFamily) in sub
