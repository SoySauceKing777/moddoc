"""The graph layer: determinism, shared nodes, and the review gate.

Two properties carry the whole design. The builder must be a pure function, or
a one-field edit churns the file and no diff is readable. And promotion must
re-derive its judgement rather than inherit it, or the approval gate is just a
status field anyone can set.
"""

from __future__ import annotations

import pytest
from rdflib import RDF, RDFS, Literal

import model_graph as mg
import model_schema as ms
from model_schema import QF
from conftest import make_record


# ---------------------------------------------------------------------------
# Determinism.
# ---------------------------------------------------------------------------

def test_the_same_record_always_produces_byte_identical_turtle():
    """Not a style point. The whole file is re-serialized on every write, so a
    builder that varies produces a diff on every unrelated edit."""
    record = make_record("Heston model")
    first, _ = mg.build_model_graph(record)
    second, _ = mg.build_model_graph(record)
    assert first.serialize(format="turtle") == second.serialize(format="turtle")


def test_the_builder_touches_no_clock_and_no_network():
    """A retrieval_date defaulted to today inside the builder would make the
    same record produce different triples on different days."""
    record = make_record("Heston model")
    record["sources"][0].pop("retrieval_date", None)
    graph, uri = mg.build_model_graph(record)
    evidence = next(graph.objects(uri, QF.hasSource))
    assert not list(graph.objects(evidence, QF.retrievalDate))


def test_gap_markers_are_sorted_so_serialization_cannot_churn():
    record = make_record("Heston model", not_determined=["limitations", "assumptions"])
    graph, uri = mg.build_model_graph(record)
    written = [str(one) for one in graph.objects(uri, QF.fieldNotDetermined)]
    assert sorted(written) == ["assumptions", "limitations"]


def test_a_record_with_no_label_is_refused_rather_than_given_a_placeholder():
    with pytest.raises(ValueError):
        mg.build_model_graph({**make_record("X"), "label": ""})


# ---------------------------------------------------------------------------
# Round trip.
# ---------------------------------------------------------------------------

def test_every_field_survives_a_write_and_read():
    record = make_record("Heston model")
    graph, uri = mg.build_model_graph(record)
    back = mg.read_record(graph, uri)
    for field in ms.LIST_FIELDS:
        assert back[field], f"{field} lost in the round trip"
    assert back["label"] == record["label"]
    assert back["definition"] == record["definition"]
    assert back["sources"][0]["url"] == record["sources"][0]["url"]


def test_shared_instrument_local_names_do_not_expose_the_uri_prefix():
    graph, uri = mg.build_model_graph(make_record("Heston model"))
    assert mg.read_record(graph, uri)["instruments"][0]["local_name"] == "EquityOption"


def test_a_read_write_round_trip_does_not_grow_child_uri_prefixes():
    """Refine and set-field both read then rewrite a complete record.  Child
    local names must remain item names rather than absorbing their owning URI
    prefix on every pass."""
    original = make_record("Heston model")
    mg.write_record(original)
    uri = QF["HestonModel"]
    first = mg.read_record(mg.load_draft(), uri)

    rewritten = dict(first)
    rewritten["sources"] = [{k: v for k, v in source.items() if k != "uri"}
                            for source in first["sources"]]
    mg.write_record(rewritten)
    second = mg.read_record(mg.load_draft(), uri)

    for field in set(ms.LIST_FIELDS) - ms.SHARED_FIELDS:
        assert [item["local_name"] for item in second[field]] == [
            item["local_name"] for item in first[field]
        ]
        assert [item["uri"] for item in second[field]] == [
            item["uri"] for item in first[field]
        ]


def test_field_provenance_survives_so_a_reviewer_can_see_how_a_fact_was_made():
    record = {**make_record("Heston model"), "field_provenance": {
        "calibration_parameters": {"method": "agent", "agreement": 2,
                                   "rounds_run": 3, "verdict": "supported",
                                   "cross_examination_status": "partial",
                                   "diagnostics": {"citation_domains": ["doi.org"],
                                                   "item_statuses": {"supported": 4}},
                                   "evidence_refs": ["lit-1"]}}}
    graph, uri = mg.build_model_graph(record)
    back = mg.read_record(graph, uri)["field_provenance"]["calibration_parameters"]
    assert back["agreement"] == 2 and back["rounds_run"] == 3
    assert back["verdict"] == "supported" and back["method"] == "agent"
    assert back["cross_examination_status"] == "partial"
    assert back["diagnostics"]["item_statuses"]["supported"] == 4
    assert back["evidence"]


# ---------------------------------------------------------------------------
# Shared nodes - what makes this a graph rather than a pile of records.
# ---------------------------------------------------------------------------

def test_two_models_pricing_the_same_instrument_reach_one_node(populated_graph):
    drafts, approved = mg.load_draft(), mg.load_approved()
    combined = mg.load_all()
    node = mg.shared_uri("Instrument", "EquityOption")
    users = {str(one).rsplit("#", 1)[-1]
             for one in combined.subjects(QF.pricesInstrument, node)}
    assert {"BlackScholesMertonModel", "HestonModel"} <= users


def test_intern_concept_reuses_a_node_for_a_case_or_accent_variant():
    graph = mg.Graph()
    pool: dict = {}
    first = mg.intern_concept(graph, "Levy process", kind="Concept", known=pool)
    second = mg.intern_concept(graph, "Lévy Process", kind="Concept", known=pool)
    assert first == second


def test_mean_reversion_speed_and_level_never_merge():
    """The negative control for the alias rule. A matcher loose enough to fold
    Volatility onto FactorVolatility also folds these two, and they are
    different parameters."""
    graph = mg.Graph()
    pool: dict = {}
    speed = mg.intern_concept(graph, "MeanReversionSpeed", kind="Concept", known=pool)
    level = mg.intern_concept(graph, "MeanReversionLevel", kind="Concept", known=pool)
    assert speed != level


def test_a_qualifier_prefixed_name_does_fold_onto_the_plain_one():
    """The failure the rule exists for: HJM returned Volatility in one round
    and FactorVolatility in another, so neither reached quorum."""
    graph = mg.Graph()
    pool: dict = {}
    plain = mg.intern_concept(graph, "Volatility", kind="Concept", known=pool)
    qualified = mg.intern_concept(graph, "FactorVolatility", kind="Concept", known=pool)
    assert plain == qualified


def test_a_product_qualifier_does_not_turn_a_generic_price_into_a_put_price():
    graph = mg.Graph()
    pool: dict = {}
    put = mg.intern_concept(graph, "EuropeanPutOptionPrice", kind="Concept", known=pool)
    generic = mg.intern_concept(graph, "OptionPrice", kind="Concept", known=pool)
    assert put != generic


def test_a_short_name_is_below_the_alias_floor_and_stays_distinct():
    graph = mg.Graph()
    pool: dict = {}
    rho = mg.intern_concept(graph, "Rho", kind="Concept", known=pool)
    prime = mg.intern_concept(graph, "RhoPrime", kind="Concept", known=pool)
    assert rho != prime


def test_the_shared_vocabulary_grows_without_anything_being_predeclared():
    """The old closed instrument list could not name a swaption. Nothing is
    closed now: an instrument nobody anticipated becomes a node."""
    mg.write_record(make_record("Some new model", instruments=("BermudanSwaption",)))
    combined = mg.load_all()
    node = mg.shared_uri("Instrument", "BermudanSwaption")
    assert (node, RDF.type, QF.Instrument) in combined


def test_rewriting_a_model_prunes_shared_nodes_it_no_longer_uses():
    mg.write_record(make_record("Changing model", instruments=("OldInstrument",)))
    mg.write_record(make_record("Changing model", instruments=("NewInstrument",)))
    drafts = mg.load_draft()
    assert (mg.shared_uri("Instrument", "OldInstrument"), RDF.type, QF.Instrument) \
        not in drafts
    assert (mg.shared_uri("Instrument", "NewInstrument"), RDF.type, QF.Instrument) \
        in drafts


def test_a_shared_node_reused_from_approved_is_defined_in_the_draft_partition():
    mg.write_record(make_record("Approved model", instruments=("EquityOption",)))
    assert mg.promote("Approved model", "A Reviewer")["ok"]
    mg.write_record(make_record("New draft", instruments=("EquityOption",)))
    drafts = mg.load_draft()
    node = mg.shared_uri("Instrument", "EquityOption")
    assert (node, RDF.type, QF.Instrument) in drafts
    assert next(drafts.objects(node, RDFS.label), None) is not None


# ---------------------------------------------------------------------------
# The review gate.
# ---------------------------------------------------------------------------

def test_a_complete_record_reaches_needs_review_and_an_incomplete_one_does_not():
    complete = mg.write_record(make_record("Heston model"))
    assert complete["review_status"] == "NeedsReview"

    broken = make_record("Broken model")
    broken["limitations"] = []          # missing AND undeclared
    assert mg.write_record(broken)["review_status"] == "Draft"


def test_promotion_refuses_a_record_with_an_open_gap():
    """Approval is the claim that the record is finished."""
    mg.write_record(make_record("Heston model", not_determined=["limitations"]))
    result = mg.promote("Heston model", "A Reviewer")
    assert not result["ok"]
    assert any("could not establish" in one for one in result["issues"])


def test_promotion_re_derives_its_judgement_rather_than_trusting_the_status():
    """Forge NeedsReview onto a record that is not complete. Promotion must
    still refuse it - otherwise the gate is a field anyone can set."""
    mg.write_record(make_record("Heston model", not_determined=["limitations"]))
    drafts = mg.load_draft()
    drafts.set((QF["HestonModel"], QF.reviewStatus, QF.NeedsReview))
    mg.write_draft(drafts)
    assert not mg.promote("Heston model", "A Reviewer")["ok"]


def test_promotion_requires_a_named_approver():
    mg.write_record(make_record("Heston model"))
    assert not mg.promote("Heston model", "   ")["ok"]


def test_promotion_moves_the_model_and_records_who_approved_it(populated_graph):
    approved = mg.load_approved()
    uri = QF["BlackScholesMertonModel"]
    assert (uri, RDF.type, QF.QuantitativeModel) in approved
    assert (uri, RDF.type, QF.QuantitativeModel) not in mg.load_draft()
    assert str(next(approved.objects(uri, QF.approvedBy))) == "Test Reviewer"


def test_promotion_copies_shared_nodes_rather_than_stranding_them(populated_graph):
    """Heston still references the equity-option node. Moving it with
    Black-Scholes would leave Heston pointing at a node in another file."""
    assert mg.shared_uri("Instrument", "EquityOption") in \
        set(mg.existing_shared(mg.load_approved(), "Instrument").values())
    assert "EquityOption" in mg.existing_shared(mg.load_draft(), "Instrument")


def test_promoting_one_model_does_not_drag_in_or_orphan_another(populated_graph):
    approved = mg.load_approved()
    for uri in mg.all_models(approved):
        assert str(uri).endswith("BlackScholesMertonModel")
    heston = mg.read_record(mg.load_draft(), QF["HestonModel"])
    assert heston["equations"] and heston["sources"]


# ---------------------------------------------------------------------------
# Gap flagging - the human path.
# ---------------------------------------------------------------------------

def test_flagging_a_gap_clears_the_opposite_marker():
    """The two markers are mutually exclusive by definition; layering them
    would leave a contradiction the validator then reports as an error."""
    mg.write_record(make_record("Heston model"))
    mg.set_gap("Heston model", ["limitations"], kind="not_determined")
    mg.set_gap("Heston model", ["limitations"], kind="not_applicable")
    record = mg.read_record(mg.load_draft(), QF["HestonModel"])
    assert record["not_applicable"] == ["limitations"]
    assert record["not_determined"] == []


def test_flagging_a_populated_field_as_a_gap_removes_the_value():
    record = make_record("Heston model")
    record["field_provenance"] = {
        "limitations": {"method": "agent", "agreement": 3, "rounds_run": 3}
    }
    mg.write_record(record)
    result = mg.set_gap("Heston model", ["limitations"], kind="not_determined")
    back = mg.read_record(mg.load_draft(), QF["HestonModel"])
    assert result["ok"] and result["review_status"] == "NeedsReview"
    assert back["limitations"] == []
    assert back["not_determined"] == ["limitations"]
    assert "limitations" not in back["field_provenance"]


def test_identity_fields_cannot_be_flagged_as_gaps():
    mg.write_record(make_record("Heston model"))
    result = mg.set_gap("Heston model", ["definition"])
    assert not result["ok"] and "identity" in result["error"]


def test_sources_cannot_be_declared_not_applicable():
    mg.write_record(make_record("Heston model"))
    result = mg.set_gap("Heston model", ["sources"], kind="not_applicable")
    assert not result["ok"] and "needs evidence" in result["error"]


def test_a_gap_on_an_unknown_field_is_refused():
    mg.write_record(make_record("Heston model"))
    assert not mg.set_gap("Heston model", ["model_family"])["ok"]


def test_export_reports_both_partitions_and_the_shared_vocabulary(populated_graph):
    data = mg.export_view_data()
    labels = {one["label"] for one in data["models"]}
    assert {"Black-Scholes-Merton model", "Heston model",
            "Vanilla interest rate swap"} <= labels
    partitions = {one["label"]: one["partition"] for one in data["models"]}
    assert partitions["Black-Scholes-Merton model"] == "approved"
    assert partitions["Heston model"] == "draft"
    assert any(one["kind"] == "Instrument" for one in data["shared_nodes"])
    assert data["fields"] == list(ms.CORE_FIELDS)


def test_per_item_evidence_survives_a_rewrite():
    """set_field and every carry-forward rewrite the whole record. Reading only
    the `evidence_ref` spelling silently dropped every per-item evidence link
    the first time anyone edited a record, so a reviewer lost the answer to
    "which source backs this parameter?"."""
    record = make_record("Heston model")
    record["inputs"][0]["evidence_ref"] = record["sources"][0]["id"]
    mg.write_record(record)

    first = mg.read_record(mg.load_draft(), QF["HestonModel"])
    assert first["inputs"][0]["evidence"], "evidence not linked on the first write"

    # Round-trip it the way set_field does.
    rewritten = dict(first)
    rewritten["sources"] = [{k: v for k, v in s.items() if k != "uri"}
                            for s in first["sources"]]
    mg.write_record(rewritten)
    second = mg.read_record(mg.load_draft(), QF["HestonModel"])
    assert second["inputs"][0]["evidence"] == first["inputs"][0]["evidence"]


def test_a_hand_edit_is_stamped_and_closes_the_gap():
    mg.write_record(make_record("Heston model", not_determined=["limitations"]))
    result = mg.set_field("Heston model", "limitations",
                          [{"local_name": "SlowConvergence", "label": "slow convergence",
                            "definition": "converges slowly"}],
                          entered_by="A Reviewer")
    assert result["ok"]
    record = mg.read_record(mg.load_draft(), QF["HestonModel"])
    assert record["not_determined"] == []
    provenance = record["field_provenance"]["limitations"]
    assert provenance["method"] == "human" and provenance["entered_by"] == "A Reviewer"


def test_a_hand_edit_cannot_write_what_the_pipeline_would_reject():
    mg.write_record(make_record("Heston model"))
    result = mg.set_field("Heston model", "inputs",
                          "a sentence rather than a list", entered_by="A Reviewer")
    assert not result["ok"] and "does not fit" in result["error"]


def test_a_hand_edit_requires_a_named_reviewer():
    mg.write_record(make_record("Heston model"))
    assert not mg.set_field("Heston model", "inputs",
                            [{"local_name": "A", "label": "a"}], entered_by="  ")["ok"]


def test_editing_the_bibliography_preserves_evidence_used_by_another_field():
    old_foundation = {
        "id": "old-foundation", "title": "Old foundation", "creators": "A",
        "year": 1990, "url": "https://example.test/old", "source_role": "original",
    }
    input_evidence = {
        "id": "input-evidence", "title": "Input evidence", "creators": "B",
        "year": 2020, "url": "https://example.test/input",
        "source_role": "field_evidence", "claim_text": "Spot is an input.",
    }
    record = make_record("Heston model", sources=[old_foundation, input_evidence])
    record["inputs"][0]["evidence_ref"] = "input-evidence"
    record["field_provenance"] = {
        "inputs": {"method": "agent", "evidence_refs": ["input-evidence"]}
    }
    mg.write_record(record)

    replacement = [{
        "id": "new-foundation", "title": "New foundation", "creators": "C",
        "year": 2024, "url": "https://example.test/new", "source_role": "original",
    }]
    assert mg.set_field("Heston model", "sources", replacement,
                        entered_by="A Reviewer")["ok"]
    back = mg.read_record(mg.load_draft(), QF["HestonModel"])
    urls = {source["url"] for source in back["sources"]}
    assert urls == {"https://example.test/new", "https://example.test/input"}
    assert back["inputs"][0]["evidence"]
    assert back["field_provenance"]["inputs"]["evidence"]


def test_renaming_a_draft_does_not_leave_the_old_model_behind():
    mg.write_record(make_record("Old model name"))
    result = mg.set_field("Old model name", "label", "New model name",
                          entered_by="A Reviewer")
    assert result["ok"]
    drafts = mg.load_draft()
    # Identity is stable across renaming; labels are not primary keys.
    assert (QF["OldModelName"], RDF.type, QF.QuantitativeModel) in drafts
    assert mg.read_record(drafts, QF["OldModelName"])["label"] == "New model name"
    assert len(mg.all_models(drafts)) == 1


# ---------------------------------------------------------------------------
# The contract the workbench's graph tab navigates on.
# ---------------------------------------------------------------------------

def test_the_export_carries_what_the_graph_tab_navigates_on(populated_graph):
    """The graph tab is the only consumer of these keys, and it fails silently
    without them - an empty canvas looks identical to a graph with no edges.
    Locking the contract here is cheaper than noticing in a browser."""
    data = mg.export_view_data()
    models = {one["label"]: one for one in data["models"]}
    heston = models["Heston model"]

    # Every child a node can be drawn for needs an identity to draw it by.
    for field in ms.LIST_FIELDS:
        for item in heston[field]:
            assert item["uri"] and item["label"], f"{field} child is undrawable"

    # Instruments ARE the shared node; the graph hops straight from the item.
    instrument = heston["instruments"][0]["uri"]
    assert "Instrument_" in instrument

    # Concept-linked children carry the hop to their shared node.
    for field in ms.CONCEPT_LINKED_FIELDS:
        assert all(item.get("concept") for item in heston[field]), field

    # Shared nodes carry the back-link the cross-model edges are drawn from.
    shared = {one["uri"]: one for one in data["shared_nodes"]}
    assert shared, "no shared nodes exported"
    assert instrument in shared
    assert shared[instrument]["used_by"], "no back-link to draw an edge with"


def test_a_shared_node_names_every_model_that_reaches_it(populated_graph):
    """"Which other models price this?" is the question the graph tab answers
    by clicking a node, and it answers it from used_by alone."""
    data = mg.export_view_data()
    shared = {one["local_name"]: one for one in data["shared_nodes"]}
    reached = shared["EquityOption"]["used_by"]
    owners = {uri.rsplit("#", 1)[-1] for uri in reached}
    assert {"BlackScholesMertonModel", "HestonModel"} <= owners


# ---------------------------------------------------------------------------
# Lossless round-trips. The card is the contract every other layer reads, so
# what goes into the graph has to be what comes back out of it.
# ---------------------------------------------------------------------------

def test_every_item_in_a_field_is_linked_by_that_field_s_own_predicate(record):
    """The regression that caught this: a loop over the cross-reference
    predicates reused the name `predicate`, so after the first item of a field
    the model's own edge was overwritten with whichever predicate that loop
    ended on. A second calibration parameter arrived in the graph as an output,
    and a query for it found nothing."""
    mg.write_record(record("Heston model",
                           parameters=("VolatilityOfVolatility", "MeanReversionSpeed")))
    graph = mg.load_draft()
    uri = next(iter(mg.all_models(graph)))
    for field in ms.LIST_FIELDS:
        linked = set(graph.objects(uri, ms.FIELD_PREDICATES[field]))
        typed = set(graph.subjects(RDF.type, ms.CHILD_CLASSES[field]))
        if field in ms.SHARED_FIELDS:
            continue
        assert typed <= linked, f"{field}: a child exists that the model does not link"


def test_a_multi_item_field_survives_the_round_trip_intact(record):
    mg.write_record(record("Heston model",
                           parameters=("VolatilityOfVolatility", "MeanReversionSpeed")))
    graph = mg.load_draft()
    back = mg.read_record(graph, next(iter(mg.all_models(graph))))
    assert [item["local_name"] for item in back["calibration_parameters"]] == \
        ["MeanReversionSpeed", "VolatilityOfVolatility"]


def test_ordered_methodology_keeps_its_order_through_the_graph():
    """Methodology is steps, and a step list in the wrong order is wrong."""
    record = make_record("Heston model")
    record["methodology"] = [
        {"local_name": "Calibrate", "label": "calibrate", "definition": "fit", "order": 1},
        {"local_name": "Integrate", "label": "integrate", "definition": "price", "order": 2},
        {"local_name": "Discount", "label": "discount", "definition": "discount", "order": 3}]
    mg.write_record(record)
    graph = mg.load_draft()
    back = mg.read_record(graph, next(iter(mg.all_models(graph))))
    assert [item["local_name"] for item in back["methodology"]] == \
        ["Calibrate", "Integrate", "Discount"]
    assert [item["order"] for item in back["methodology"]] == [1, 2, 3]


def test_typed_input_detail_is_not_flattened_away_by_the_writer():
    """Units and shapes are what make a comparison alignable. Dropping them
    would turn a percentage into a number with no way to tell."""
    record = make_record("Heston model")
    record["inputs"] = [{"local_name": "SpotPrice", "label": "spot", "definition": "the spot",
                         "unit": "currency", "data_type": "number", "shape": "scalar",
                         "role": "market", "required_when": "always"}]
    mg.write_record(record)
    graph = mg.load_draft()
    back = mg.read_record(graph, next(iter(mg.all_models(graph))))["inputs"][0]
    assert back["unit"] == "currency" and back["shape"] == "scalar"
    assert back["role"] == "market" and back["required_when"] == "always"


def test_a_cross_reference_between_items_survives_as_its_own_edge():
    record = make_record("Heston model")
    record["methodology"] = [{"local_name": "Price", "label": "price", "definition": "price it",
                              "order": 1, "input_refs": ["SpotPrice"],
                              "output_refs": ["InstrumentValue"]}]
    mg.write_record(record)
    graph = mg.load_draft()
    step = mg.child_uri("HestonModel", "methodology", "Price")
    assert mg.child_uri("HestonModel", "inputs", "SpotPrice") in \
        set(graph.objects(step, QF.usesInput))
    assert mg.child_uri("HestonModel", "outputs", "InstrumentValue") in \
        set(graph.objects(step, QF.producesOutput))


# ---------------------------------------------------------------------------
# Deleting a model - the one edit the graph cannot undo on its own.
# ---------------------------------------------------------------------------

def test_deleting_a_draft_removes_it_and_leaves_the_others_whole(populated_graph):
    result = mg.delete_model("Heston model", deleted_by="A Reviewer",
                             reason="duplicate of a better record")
    assert result["ok"] and result["partitions"] == ["draft"]
    drafts = mg.load_draft()
    assert (QF["HestonModel"], RDF.type, QF.QuantitativeModel) not in drafts
    # No child node of the deleted model survives it.
    assert not [s for s in drafts.subjects() if str(s).rsplit("#", 1)[-1].startswith("HestonModel_")]
    # The swap and the approved Black-Scholes record are untouched.
    swap = mg.read_record(drafts, QF["VanillaInterestRateSwap"])
    assert swap["equations"] and swap["sources"]
    assert (QF["BlackScholesMertonModel"], RDF.type, QF.QuantitativeModel) in mg.load_approved()


def test_a_shared_node_goes_only_when_nothing_else_uses_it(populated_graph):
    """Heston's vol-of-vol concept is its own; the equity-option instrument is
    also Black-Scholes's, so it has to outlive Heston."""
    drafts = mg.load_draft()
    concepts_before = set(mg.existing_shared(drafts, "Concept"))
    assert "VolatilityOfVolatility" in concepts_before
    mg.delete_model("Heston model", deleted_by="A Reviewer")
    drafts = mg.load_draft()
    assert "VolatilityOfVolatility" not in mg.existing_shared(drafts, "Concept")
    assert "EquityOption" in mg.existing_shared(mg.load_approved(), "Instrument")


def test_deleting_a_model_removes_it_from_both_partitions(populated_graph):
    """Promoted and then re-researched, one model lives in both graphs under
    one URI. Deleting only one copy would leave the other answering to the
    same name."""
    mg.write_record(make_record("Black-Scholes-Merton model"))
    assert (QF["BlackScholesMertonModel"], RDF.type, QF.QuantitativeModel) in mg.load_draft()
    result = mg.delete_model("Black-Scholes-Merton model", deleted_by="A Reviewer")
    assert sorted(result["partitions"]) == ["approved", "draft"]
    for graph in (mg.load_draft(), mg.load_approved()):
        assert (QF["BlackScholesMertonModel"], RDF.type, QF.QuantitativeModel) not in graph
    assert mg.all_models(mg.load_approved()) == []


def test_a_deleted_model_is_archived_and_can_be_read_back(populated_graph):
    before = mg.read_record(mg.load_draft(), QF["HestonModel"])
    result = mg.delete_model("Heston model", deleted_by="A Reviewer", reason="test")
    archive = mg.SOURCES_DIR / mg.DELETED_DIR_NAME
    (path,) = archive.glob("HestonModel-*.ttl")
    assert str(path) == result["archive"]
    text = path.read_text(encoding="utf-8")
    assert "# Deleted by:    A Reviewer" in text and "# Reason:        test" in text
    restored = mg._parse(path)
    back = mg.read_record(restored, QF["HestonModel"])
    assert back["label"] == before["label"]
    assert [one["local_name"] for one in back["calibration_parameters"]] == \
        [one["local_name"] for one in before["calibration_parameters"]]
    assert len(back["sources"]) == len(before["sources"])


def test_a_deletion_is_logged_with_who_and_why(populated_graph):
    mg.delete_model("Heston model", deleted_by="A Reviewer", reason="bad research")
    entry = mg.read_research_log()[-1]
    assert entry["action"] == "delete" and entry["model"] == "Heston model"
    assert entry["deleted_by"] == "A Reviewer" and entry["reason"] == "bad research"
    assert entry["partitions"] == ["draft"] and entry["triples_removed"] > 0


def test_deletion_requires_a_reviewer_and_an_existing_model(populated_graph):
    assert not mg.delete_model("Heston model", deleted_by="  ")["ok"]
    assert not mg.delete_model("", deleted_by="A Reviewer")["ok"]
    result = mg.delete_model("heston", deleted_by="A Reviewer")
    assert not result["ok"] and "no model named" in result["error"]
    # A refused deletion touches nothing and archives nothing.
    assert (QF["HestonModel"], RDF.type, QF.QuantitativeModel) in mg.load_draft()
    assert not (mg.SOURCES_DIR / mg.DELETED_DIR_NAME).exists()
