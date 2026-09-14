"""Model-agnostic tests for typed fact selection and deterministic rendering."""

from __future__ import annotations

import re

from types import SimpleNamespace

import context_answer as answer
import context_retriever as cr


def _fact(statement: str, *, predicate: str = "hasInput",
          tag: str = "[Quant-model metadata]", subject: str = "urn:test:model",
          literal: str | None = None, **kwargs):
    return SimpleNamespace(
        fact_id=kwargs.pop("fact_id", "f-" + str(abs(hash((statement, predicate))))),
        statement=statement,
        predicate_label=predicate,
        answer_tag=tag,
        subject_uri=subject,
        evidence_uri=kwargs.pop("evidence_uri", None),
        entity_kind=kwargs.pop("entity_kind", "model"),
        atomic_bundle=kwargs.pop("atomic_bundle", False),
        bundle_id=kwargs.pop("bundle_id", None),
        scope_labels=kwargs.pop("scope_labels", ()),
        source_role=kwargs.pop("source_role", None),
        literal_value=literal,
        value_url=kwargs.pop("value_url", None),
        reason=kwargs.pop("reason", None),
        **kwargs,
    )


def _packet(*facts, conflicts=()):
    return SimpleNamespace(facts=list(facts), conflicts=list(conflicts))


def _payload(*sections):
    return {
        "sections": list(sections),
        "status": {"kind": "none", "text": "", "source_urls": []},
    }


def test_context_fact_ids_are_stable_and_typed() -> None:
    kwargs = dict(
        subject_uri="urn:test:RenamedModelZX",
        predicate="http://learning.local/test#hasInput",
        object_uri="urn:test:InputA",
        statement="Renamed model takes input A.",
        status="asserted",
        graph_source="approved",
        evidence_uri=None,
        relevance=0.9,
        hop=0,
    )
    first = cr.FactRecord(**kwargs)
    second = cr.FactRecord(**kwargs)

    assert first.fact_id == second.fact_id
    assert first.predicate_label == "hasInput"
    assert first.fact_id.startswith("f-")


def test_selecting_one_fact_expands_a_complete_atomic_bundle() -> None:
    ledger = answer.GroundingLedger()
    relation = _fact(
        "Renamed model is defined by equation E.", predicate="hasEquation",
        fact_id="f-equation-link", atomic_bundle=True, bundle_id="urn:test:E",
    )
    formula = _fact(
        "Equation E has the form x = y.", predicate="latex",
        fact_id="f-equation-form", atomic_bundle=True, bundle_id="urn:test:E",
        subject="urn:test:E",
    )
    ledger.add_packet(_packet(relation, formula))

    rendered = answer.render_structured_answer(
        _payload({"title": "Equations", "fact_ids": [relation.fact_id]}), ledger,
    )

    assert "defined by equation E" in rendered.text
    assert "has the form x = y" in rendered.text
    assert rendered.text.count("[Quant-model metadata]") == 2


def test_source_heading_comes_from_role_not_agent_section_title() -> None:
    ledger = answer.GroundingLedger()
    subject = "urn:test:evidence:later-paper"
    common = dict(
        subject=subject, entity_kind="evidence", source_role="extension",
        atomic_bundle=True, bundle_id=subject,
        tag="[Source-backed claim]",
    )
    citation = _fact(
        "Evidence is cited.", predicate="bibliographicCitation",
        literal="A. Author (2001). Later extension.", fact_id="f-cite", **common,
    )
    claim = _fact(
        "Evidence supports a claim.", predicate="claimText",
        literal="Extends the earlier model.", fact_id="f-claim", **common,
    )
    role = _fact(
        "Evidence has source role later extension.", predicate="sourceRole",
        fact_id="f-role", **common,
    )
    ledger.add_packet(_packet(citation, claim, role))

    rendered = answer.render_structured_answer(
        _payload({"title": "Original Sources", "fact_ids": [citation.fact_id]}), ledger,
    )

    assert "## Later Extensions" in rendered.text
    assert "## Original Sources" not in rendered.text
    assert "Supported claim: Extends the earlier model." in rendered.text


def test_incomplete_source_handle_is_not_presented_as_a_citation() -> None:
    ledger = answer.GroundingLedger()
    relation = _fact(
        "Renamed model is documented by an unexpanded paper.",
        predicate="hasSource", fact_id="f-source-handle",
        evidence_uri="urn:test:evidence:missing",
        tag="[Source-backed claim]",
    )
    ledger.add_packet(_packet(relation))

    rendered = answer.render_structured_answer(
        _payload({"title": "Sources", "fact_ids": [relation.fact_id]}), ledger,
    )

    assert "unexpanded paper" not in rendered.text
    assert "incomplete_evidence:urn:test:evidence:missing" in rendered.errors


def test_scope_conflict_is_qualified_without_model_specific_logic() -> None:
    ledger = answer.GroundingLedger()
    left = _fact(
        "Renamed model excludes feature Z.", fact_id="f-left",
        scope_labels=("base formulation",),
    )
    right = _fact(
        "Renamed model takes feature Z as input.", fact_id="f-right",
        scope_labels=("extended formulation",),
    )
    conflict = cr.FactConflict(
        left_fact_id=left.fact_id,
        right_fact_id=right.fact_id,
        left_statement=left.statement,
        right_statement=right.statement,
        left_scopes=left.scope_labels,
        right_scopes=right.scope_labels,
        resolution="scoped",
    )
    ledger.add_packet(_packet(left, right, conflicts=[conflict]))

    rendered = answer.render_structured_answer(
        _payload({"title": "Assumptions", "fact_ids": [left.fact_id, right.fact_id]}),
        ledger,
    )

    assert "## Scope Distinctions" in rendered.text
    assert "base formulation" in rendered.text
    assert "extended formulation" in rendered.text


def test_status_renderer_ignores_agent_authored_numeric_disclaimer() -> None:
    rendered = answer.render_structured_answer({
        "sections": [],
        "status": {
            "kind": "out_of_scope",
            "text": "Invented invitation and note that must not be shown.",
            "source_urls": [],
        },
    }, answer.GroundingLedger())

    assert "Invented invitation" not in rendered.text
    assert "numerical pricing is out of scope" in rendered.text


def test_a_stray_member_does_not_drag_its_whole_set_into_another_section():
    """Completion sets are answered in one section, not wherever they are touched.

    From a live run: Claude put one dividend-yield INPUT in its Assumptions
    section (to pair it with the zero-dividend assumption). Unconfined
    expansion then pulled all six inputs and their definitions under
    "Assumptions", and left the Inputs section with nothing of its own to
    render, so it was dropped from the answer entirely.
    """
    import context_answer as ca
    import context_retriever as cr

    packet = cr.retrieve_context("Black-Scholes model")
    ca.ANSWER_LEDGER.reset()
    ca.ANSWER_LEDGER.add_packet(packet)
    ledger = ca.ANSWER_LEDGER

    def ids_for(predicate):
        return [
            fact.fact_id for fact in ledger.facts.values()
            if fact.predicate_label == predicate
        ]

    assumptions = ids_for("hasAssumption")
    inputs = ids_for("hasInput")
    assert len(assumptions) >= 3 and len(inputs) >= 3

    stray = inputs[0]
    payload = {
        "sections": [
            {"title": "Assumptions", "fact_ids": assumptions + [stray]},
            {"title": "Inputs", "fact_ids": inputs},
        ],
        "status": {"kind": "none", "text": "", "source_urls": []},
    }
    rendered = ca.render_structured_answer(payload, ledger)

    assert "## Assumptions" in rendered.text
    assert "## Inputs" in rendered.text, "the Inputs section was swallowed"

    def bullets(heading):
        """Just the list items under one heading - the trailing Scope
        Distinctions paragraph quotes fact statements too."""
        block = rendered.text.split(heading, 1)[1]
        block = block.split("\n## ", 1)[0]
## ", 1)[0]
        return [line for line in block.splitlines() if line.startswith("- ")]

    # The stray input Claude explicitly asked for stays where it asked for it.
    # Every OTHER input belongs under Inputs.
    assumption_inputs = [l for l in bullets("## Assumptions") if "takes as input" in l]
    input_inputs = [l for l in bullets("## Inputs") if "takes as input" in l]
    assert len(assumption_inputs) == 1
    assert len(input_inputs) == len(inputs) - 1

    named = [l for l in bullets("## Assumptions") if " assumes " in l]
    assert len(named) == len(assumptions)
