"""Retrieval: the right node, or none at all.

The failure this layer exists to prevent is not "no answer". It is a confident
wrong answer - the live run that asked about Merton's 1974 structural credit
model and got Black-Scholes-Merton back, labelled APPROVED.
"""

from __future__ import annotations

import pytest

import model_graph as mg
import model_retrieval as mr
import model_schema as ms
from conftest import make_record


# ---------------------------------------------------------------------------
# The tiers, in order.
# ---------------------------------------------------------------------------

def test_an_exact_local_name_is_not_a_search(populated_graph):
    assert mr.resolve("HestonModel", visibility="any").method == "exact"


def test_an_acronym_resolves_lexically_every_time(populated_graph):
    """An acronym that resolves by similarity resolves differently on a
    different day. This has to be a guarantee, not a ranking."""
    result = mr.resolve("bsm", visibility="any")
    assert result.method == "alias"
    assert result.label == "Black-Scholes-Merton model"


def test_a_shortened_name_reaches_the_whole_record(populated_graph):
    assert mr.resolve("Black-Scholes", visibility="any").label == \
        "Black-Scholes-Merton model"


def test_a_descriptive_query_lands_through_the_card(populated_graph):
    """The child labels ARE the card, so a query naming a parameter finds the
    model that has it without anyone indexing parameters separately."""
    assert mr.resolve("which model uses mean reversion speed",
                      visibility="any").label == "Heston model"


def test_a_short_query_matches_a_long_card(populated_graph):
    """Scored by how much of the QUERY the card accounts for. Jaccard punishes
    a one-word query against a sixty-token card and returned nothing at all."""
    assert mr.resolve("swap", visibility="any").label == "Vanilla interest rate swap"


def test_a_pascal_case_child_name_is_reachable_by_its_words(populated_graph):
    """Without splitting the card, "InterestRateSwap" is one token and the word
    "swap" appears in the card only as a syllable."""
    assert "swap" in mr.card_tokens("InterestRateSwap")


def test_plural_and_singular_are_the_same_token():
    assert mr.card_tokens("calibration parameters") == mr.card_tokens("calibration parameter")


# ---------------------------------------------------------------------------
# The guard. What must NOT resolve.
# ---------------------------------------------------------------------------

def test_one_shared_surname_does_not_name_a_model(populated_graph):
    """The regression. `merton` alone matched Black-Scholes-Merton and that
    record was returned as the answer to a question about corporate debt."""
    result = mr.resolve("Merton 1974 structural credit risk model", visibility="any")
    assert result.label != "Black-Scholes-Merton model"
    assert not result.found


def test_an_unrelated_query_resolves_to_nothing(populated_graph):
    assert not mr.resolve("quantum chromodynamics lattice gauge",
                          visibility="any").found


def test_an_empty_query_resolves_to_nothing(populated_graph):
    assert not mr.resolve("   ", visibility="any").found


def test_an_ambiguous_query_is_reported_rather_than_broken(populated_graph):
    """Two records the query covers equally well is a real state. Picking one
    would be a guess wearing a result's clothes."""
    mg.write_record(make_record("Heston model variant"))
    mr.reset_cache()
    result = mr.resolve("Heston", visibility="any")
    assert result.found or result.method == "ambiguous"


# ---------------------------------------------------------------------------
# The approved-only choke point.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("query", ["Heston model", "HestonModel", "Vanilla interest rate swap"])
def test_an_unapproved_draft_is_never_returned_as_authoritative(populated_graph, query):
    assert mr.get_model(query) is None
    found = mr.get_model(query, visibility="any")
    assert found is not None and found["authoritative"] is False


def test_an_approved_record_is_returned_and_says_so(populated_graph):
    record = mr.get_model("Black-Scholes-Merton model")
    assert record is not None and record["authoritative"] is True
    assert record["review_status"] == "Approved"


def test_visibility_must_be_one_of_the_two_states(populated_graph):
    with pytest.raises(ValueError):
        mr.resolve("Heston model", visibility="everything")


def test_the_rendered_answer_states_its_authority(populated_graph):
    draft = mr.format_model(mr.get_model("Heston model", visibility="any"))
    assert "UNAPPROVED DRAFT" in draft
    assert "not a published standard" in draft
    approved = mr.format_model(mr.get_model("Black-Scholes-Merton model"))
    assert "APPROVED" in approved and "UNAPPROVED" not in approved


# ---------------------------------------------------------------------------
# One node, everything.
# ---------------------------------------------------------------------------

def test_get_model_returns_every_field_in_one_call(populated_graph):
    record = mr.get_model("Heston model", visibility="any")
    for field in ms.CORE_FIELDS:
        assert field in record, f"{field} missing from the record"
    assert record["sources"] and record["equations"][0]["latex"]


def test_a_declared_gap_is_visible_in_the_record_not_just_absent():
    """A gap that only exists in a log file is barely better than no gap
    record: the review that has to close it happens here."""
    mg.write_record(make_record("Gappy model", not_determined=["limitations"]))
    mr.reset_cache()
    record = mr.get_model("Gappy model", visibility="any")
    assert record["not_determined"] == ["limitations"]
    assert "not determined" in mr.format_model(record)


def test_a_declared_gap_carries_its_stated_reason_to_the_card():
    """A gap marker says THAT a field is empty. The reason says whether that
    means unresearched or searched-and-absent, which is what a reader needs."""
    mg.write_record(make_record("Reasoned model"))
    stated = "The AI research agent found no known limitations for this model."
    assert not mg.set_gap("Reasoned model", ["limitations"], kind="not_applicable",
                          reason=stated)["ok"]  # a stated reason needs a reviewer
    assert mg.set_gap("Reasoned model", ["limitations"], kind="not_applicable",
                      reason=stated, entered_by="reviewer")["ok"]
    mr.reset_cache()
    record = mr.get_model("Reasoned model", visibility="any")
    assert record["field_provenance"]["limitations"]["reason"] == stated
    assert stated in mr.format_model(record)
    status = ms.migrate_card(record)["field_status"]["limitations"]
    assert status == {"status": "not_applicable", "reason": stated}


def test_an_undeclared_absence_is_called_a_defect_in_the_rendering():
    """The record should never quietly print nothing for a field nobody
    declared."""
    broken = make_record("Broken model")
    broken["limitations"] = []
    mg.write_record(broken)
    mr.reset_cache()
    assert "undeclared" in mr.format_model(mr.get_model("Broken model", visibility="any"))


# ---------------------------------------------------------------------------
# Neighbours - the payoff of shared nodes.
# ---------------------------------------------------------------------------

def test_neighbours_cross_models_through_a_shared_instrument(populated_graph):
    result = mr.neighbors("Heston model")
    instrument = next(one for one in result["shared_nodes"]
                      if one["kind"] == "Instrument")
    assert "Black-Scholes-Merton model" in {one["label"]
                                            for one in instrument["also_used_by"]}


def test_neighbours_cross_models_through_a_shared_concept(populated_graph):
    result = mr.neighbors("Heston model")
    reached = {one["label"] for node in result["shared_nodes"]
               for one in node["also_used_by"]}
    assert "Vanilla interest rate swap" in reached


def test_a_model_is_never_its_own_neighbour(populated_graph):
    result = mr.neighbors("Heston model")
    for node in result["shared_nodes"]:
        assert all(one["uri"] != result["uri"] for one in node["also_used_by"])


def test_find_models_lists_both_partitions_with_their_status(populated_graph):
    rows = {one["label"]: one for one in mr.find_models(visibility="any")}
    assert rows["Black-Scholes-Merton model"]["review_status"] == "Approved"
    assert rows["Heston model"]["review_status"] == "NeedsReview"
    assert len(mr.find_models()) == 1  # approved-only default


# ---------------------------------------------------------------------------
# A fuzzy match must not answer a question about identity.
# ---------------------------------------------------------------------------

def test_a_card_match_cannot_claim_a_named_model_exists():
    """The live failure, reproduced exactly. Asked to research the "vanilla
    interest rate swap valuation model" against a graph holding ONLY
    Black-Scholes, the card tier matched it - they share the words interest,
    rate and valuation - and the run returned Black-Scholes from the graph
    instead of researching the swap at all."""
    mg.write_record(make_record(
        "Black-Scholes-Merton model",
        definition="Closed-form valuation of European options at a constant "
                   "risk free interest rate."))
    mr.reset_cache()
    query = "vanilla interest rate swap valuation model"

    loose = mr.resolve(query, visibility="any")
    assert loose.method == "card" and loose.label == "Black-Scholes-Merton model"

    strict = mr.resolve(query, visibility="any", require_identity=True)
    assert strict.method == "none" and not strict.found
    assert mr.get_model(query, visibility="any", require_identity=True) is None


def test_require_identity_still_honours_the_exact_and_alias_tiers(populated_graph):
    assert mr.resolve("HestonModel", visibility="any",
                      require_identity=True).method == "exact"
    assert mr.resolve("bsm", visibility="any",
                      require_identity=True).method == "alias"


def test_cashflow_and_cash_flow_are_the_same_identity(record):
    mg.write_record(record(
        "Discounted Cash Flow (DCF) Model",
        definition="Values an asset from its discounted future cash flows."))
    mr.reset_cache()
    assert mr.get_model("discounted cashflow model", visibility="any",
                        require_identity=True)["label"] == \
        "Discounted Cash Flow (DCF) Model"


def test_a_descriptive_query_still_works_when_identity_is_not_required(populated_graph):
    """The card tier is not being removed - it is being kept out of one
    decision it was never fit to make."""
    assert mr.resolve("which model uses mean reversion speed",
                      visibility="any").label == "Heston model"
