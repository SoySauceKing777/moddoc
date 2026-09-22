"""The schema contract: what a record must be, and what may never reach one.

The validator is the whole review gate. If it can be satisfied by a record that
looks complete and is not, the NeedsReview status means nothing.
"""

from __future__ import annotations

import pytest

import model_schema as ms
from conftest import make_record


# ---------------------------------------------------------------------------
# The field list itself.
# ---------------------------------------------------------------------------

def test_the_schema_is_the_nine_fields_and_nothing_else():
    assert ms.CORE_FIELDS == (
        "label", "definition", "instruments", "applicability", "equations", "methodology", "inputs", "outputs", "conventions",
        "calibration_parameters", "calibration_methodology", "assumptions", "limitations", "validation_specification", "sources",
    )


@pytest.mark.parametrize("dead_field", [
    "model_family", "numerical_method", "requires_exercise_convention",
    "supports_early_exercise", "applies_to", "appliesToText", "generalizes",
    "alternativeTo", "implementedBy", "qualitativeOnly",
])
def test_the_deleted_fields_are_gone_from_every_table(dead_field):
    """A field removed from CORE_FIELDS but left in a prompt table would be
    researched, cost money, and be silently discarded at admission."""
    for table in (ms.FIELD_PREDICATES, ms.FIELD_VALUE_SHAPES, ms.FIELD_GLOSS,
                  ms.CHILD_CLASSES, ms.CHILD_INFIX, ms.MAX_ITEMS):
        assert dead_field not in table


def test_every_field_has_a_predicate_a_shape_and_a_gloss():
    for field in ms.CORE_FIELDS:
        assert field in ms.FIELD_PREDICATES
        assert field in ms.FIELD_GLOSS and ms.FIELD_GLOSS[field].strip()
        assert field in ms.FIELD_VALUE_SHAPES and ms.FIELD_VALUE_SHAPES[field].strip()


def test_research_fields_are_the_core_fields_minus_identity():
    """The coordinator establishes identity; the field agents do the rest.
    A field in neither set would never be researched by anything."""
    assert set(ms.RESEARCH_FIELDS) | set(ms.IDENTITY_FIELDS) == set(ms.CORE_FIELDS)
    assert not set(ms.RESEARCH_FIELDS) & set(ms.IDENTITY_FIELDS)


def test_list_fields_carry_the_local_name_rule_and_identity_fields_do_not():
    """Item-level quorum counts by local_name, so the convention has to be in
    the prompt for the list fields and must not clutter the scalar ones."""
    for field in ms.LIST_FIELDS:
        assert field in ms.CHILD_CLASSES
    assert "PascalCase" in ms.LOCAL_NAME_RULE


# ---------------------------------------------------------------------------
# Coercion: what an agent said -> what the graph may store.
# ---------------------------------------------------------------------------

def test_prose_is_never_parsed_into_a_list():
    """Splitting a sentence into items would be inventing structure."""
    sentence = ("The model requires the spot price, the strike, the risk free "
                "rate and the time to maturity, all of which must be observed.")
    assert ms.coerce_value("inputs", sentence) is None


def test_a_bare_string_list_is_accepted_because_agents_return_it():
    value = ms.coerce_value("inputs", ["spot price", "strike"])
    assert [item["local_name"] for item in value] == ["SpotPrice", "Strike"]


def test_pascal_case_already_in_a_name_is_preserved():
    """str.title() wrote qf:..._Volatilityfunctionparameters into the graph for
    a correctly-cased answer."""
    assert ms.pascal("VolatilityFunctionParameters") == "VolatilityFunctionParameters"
    assert ms.pascal("volatility function parameters") == "VolatilityFunctionParameters"


def test_accents_fold_so_levy_is_one_identifier_not_two():
    assert ms.pascal("Lévy process") == ms.pascal("Levy process")


def test_a_latex_string_with_no_notation_in_it_is_dropped():
    """An agent that could not find the formula sometimes echoes the label. A
    'formula' containing no operator is that, and storing it would show a
    reviewer an equation that is not one."""
    value = ms.coerce_value("equations", [
        {"local_name": "Dynamics", "label": "dynamics", "latex": "the model dynamics"}])
    assert value[0]["latex"] == ""

    real = ms.coerce_value("equations", [
        {"local_name": "Dynamics", "label": "dynamics", "latex": "dS_t = \\mu S_t dt"}])
    assert real[0]["latex"] == "dS_t = \\mu S_t dt"


def test_a_source_with_no_url_is_refused():
    """The point of the review gate is that a human can go and check. A
    citation nobody can open is indistinguishable from one that does not
    exist."""
    assert ms.coerce_value("sources", [{"title": "A Real Paper", "year": 1973}]) is None
    assert ms.coerce_value("sources", [
        {"title": "A Real Paper", "url": "not-a-url"}]) is None


def test_duplicate_items_collapse_by_identity():
    value = ms.coerce_value("inputs", [
        {"local_name": "SpotPrice", "label": "spot"},
        {"local_name": "SpotPrice", "label": "spot price"},
    ])
    assert len(value) == 1


def test_item_counts_are_capped_so_one_runaway_answer_cannot_flood_a_record():
    with pytest.raises(ValueError, match="nothing was saved"):
        ms.coerce_value("instruments", [
            {"local_name": f"Instrument{index}", "label": f"instrument {index}"}
            for index in range(50)])


def test_sources_hold_a_foundation_plus_one_evidence_page_per_field():
    sources = [{
        "id": f"source-{index}", "title": f"Source {index}",
        "url": f"https://example.test/{index}", "year": 2020,
    } for index in range(10)]
    assert len(ms.coerce_value("sources", sources)) == 10


# ---------------------------------------------------------------------------
# Admission.
# ---------------------------------------------------------------------------

def _packet(field, value, *, url="https://doi.org/10.1/x"):
    return {"claims": [{"field": field, "value": value}],
            "sources": [{"id": "s1", "title": "T", "url": url,
                         "source_type": "AIOverview", "source_role": "discovery"}]}


def test_a_packet_citing_nothing_is_refused():
    packet = _packet("inputs", [{"local_name": "SpotPrice", "label": "spot"}])
    packet["sources"] = []
    result = ms.admit_packet(packet, "inputs")
    assert not result["ok"] and "no_citable_source" in result["issues"]


def test_a_packet_whose_value_fails_its_shape_is_refused():
    result = ms.admit_packet(_packet("inputs", "a sentence, not a list"), "inputs")
    assert not result["ok"] and any("value_failed_shape" in one for one in result["issues"])


def test_a_well_formed_packet_is_admitted_without_peer_review():
    """AI Overview consensus is the primary evidence path now, not a fallback.
    Admission checks legibility; a reviewer decides authority."""
    result = ms.admit_packet(
        _packet("inputs", [{"local_name": "SpotPrice", "label": "spot price"}]), "inputs")
    assert result["ok"]
    assert result["sources"][0]["source_type"] == "AIOverview"


# ---------------------------------------------------------------------------
# Validation. The two-stage gate.
# ---------------------------------------------------------------------------

def test_a_complete_record_passes_both_stages():
    rec = {**make_record("Heston model"), "review_status": "NeedsReview"}
    assert ms.validate_record(rec, stage="draft") == []
    assert ms.validate_record(rec, stage="approval") == []


def test_an_undeclared_gap_fails_even_at_draft_stage():
    """A draft is allowed to be incomplete. It is not allowed to look
    complete: silence is the one state the validator refuses."""
    rec = {**make_record("Heston model"), "review_status": "Draft"}
    rec["limitations"] = []
    issues = ms.validate_record(rec, stage="draft")
    assert any("missing and undeclared" in one for one in issues)


def test_a_declared_gap_passes_draft_and_blocks_approval():
    rec = {**make_record("Heston model", not_determined=["limitations"]),
           "review_status": "NeedsReview"}
    assert ms.validate_record(rec, stage="draft") == []
    assert any("could not establish" in one
               for one in ms.validate_record(rec, stage="approval"))


def test_not_applicable_passes_both_stages():
    """Some models price no contract and calibrate nothing. Demanding a value
    there asks for a fact that does not exist, which is how records used to
    acquire invented ones."""
    rec = {**make_record("Vanilla interest rate swap",
                         not_applicable=["calibration_parameters"]),
           "review_status": "NeedsReview"}
    assert ms.validate_record(rec, stage="draft") == []
    assert ms.validate_record(rec, stage="approval") == []


def test_a_field_cannot_be_both_not_determined_and_not_applicable():
    rec = {**make_record("Heston model", not_determined=["limitations"]),
           "review_status": "Draft"}
    rec["not_applicable"] = ["limitations"]
    assert any("cannot both be true" in one
               for one in ms.validate_record(rec, stage="draft"))


def test_a_field_cannot_carry_a_value_and_a_gap_marker():
    rec = {**make_record("Heston model"), "review_status": "Draft"}
    rec["not_determined"] = ["limitations"]  # but limitations is populated
    assert any("carries a value AND is declared a gap" in one
               for one in ms.validate_record(rec, stage="draft"))


def test_evidence_can_coexist_with_an_unresolved_foundational_sources_field():
    """Every successful field contributes evidence to ``sources``.  If the
    dedicated sources specialist fails, retaining both that evidence and an
    honest gap is the only representation that does not discard or overclaim
    what the run established."""
    rec = {**make_record("Heston model"), "review_status": "Draft"}
    rec["not_determined"] = ["sources"]
    assert ms.validate_record(rec, stage="draft") == []
    assert any("foundational literature" in one
               for one in ms.validate_record(rec, stage="approval"))


@pytest.mark.parametrize("field", ["label", "definition"])
def test_identity_can_never_be_declared_a_gap(field):
    """A record with no name is not an incomplete record, it is not a record."""
    rec = {**make_record("Heston model"), "review_status": "Draft"}
    rec[field] = ""
    rec["not_determined"] = [field]
    assert any("cannot be a declared gap" in one
               for one in ms.validate_record(rec, stage="draft"))


def test_a_record_citing_nothing_never_reaches_needs_review():
    """A record with no source cannot be reviewed at all."""
    rec = {**make_record("Heston model"), "review_status": "Draft"}
    rec["sources"] = []
    for stage in ("draft", "approval"):
        assert any("at least one source" in one
                   for one in ms.validate_record(rec, stage=stage))


def test_an_unknown_review_status_is_refused():
    rec = {**make_record("Heston model"), "review_status": "LooksFine"}
    assert any("review_status must be one of" in one
               for one in ms.validate_record(rec, stage="draft"))


def test_a_gap_declared_on_a_field_that_does_not_exist_is_refused():
    """Otherwise a typo'd gap silently protects nothing."""
    rec = {**make_record("Heston model"), "review_status": "Draft"}
    rec["not_determined"] = ["model_family"]
    assert any("unknown field" in one for one in ms.validate_record(rec, stage="draft"))


def test_an_unknown_stage_is_a_programming_error_not_a_lenient_default():
    with pytest.raises(ValueError):
        ms.validate_record(make_record("Heston model"), stage="maybe")


# ---------------------------------------------------------------------------
# Notation belongs in its own key.
# ---------------------------------------------------------------------------

def test_a_symbol_is_kept_separately_from_the_name():
    value = ms.coerce_value("inputs", [
        {"local_name": "SpotPrice", "label": "spot price", "symbol": "S"}])
    assert value[0]["label"] == "spot price" and value[0]["symbol"] == "S"


def test_a_bare_symbol_in_the_label_is_promoted_and_the_name_restored():
    """A live run wrote inputs whose labels were the single characters S, K, T,
    r, q and a Greek sigma - correct, and unreadable in any listing."""
    value = ms.coerce_value("inputs", [
        {"local_name": "SpotPrice", "label": "S", "definition": "the price"}])
    assert value[0]["symbol"] == "S"
    assert value[0]["label"] == "spot price"


def test_the_naming_rule_tells_the_agent_where_notation_goes():
    assert '"symbol"' in ms.LOCAL_NAME_RULE
