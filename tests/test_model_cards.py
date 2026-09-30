"""Model cards: one shared definition per model, and what a revision costs.

The card is the contract every other layer reads - AI enrichment, adapter
selection, input mapping, the report. Two guarantees hold it together: a
repeated submission reuses the same card rather than minting a rival copy of
the same model, and an edit never reaches back into a report already written.
"""

from __future__ import annotations

import pytest

import model_cards as mc
import model_graph as mg
import model_schema as ms
from workbench_store import Store
from conftest import make_card


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "workflow.sqlite")


@pytest.fixture
def card():
    mg.write_record(make_card("Black-Scholes-Merton"))
    return mc.get_card("Black-Scholes-Merton")


# ---------------------------------------------------------------------------
# Identity. A card is found by any name it answers to, and keeps its id.
# ---------------------------------------------------------------------------

def test_a_card_carries_a_stable_identity_beside_its_label(card):
    assert card["card_id"] and card["model_uri"]
    assert card["schema_version"] == ms.SCHEMA_VERSION
    assert card["revision"] >= 1


@pytest.mark.parametrize("key", ["card_id", "model_uri", "label"])
def test_a_card_is_reachable_by_id_uri_or_label(card, key):
    assert mc.get_card(card[key])["card_id"] == card["card_id"]


def test_an_unknown_model_raises_rather_than_returning_a_blank_card():
    with pytest.raises(KeyError):
        mc.get_card("Not A Model")


def test_every_card_reports_what_still_blocks_draft_and_approval(card):
    assert set(card["validation"]) == {"draft", "approval"}
    assert isinstance(card["validation"]["approval"], list)


# ---------------------------------------------------------------------------
# Revisions. Editing is allowed; rewriting the past is not.
# ---------------------------------------------------------------------------

def test_saving_requires_a_named_author(card, store):
    with pytest.raises(ValueError):
        mc.save_card(card, reviewer="  ", store=store,
                     expected_revision=card["revision"])


def test_a_save_against_a_stale_revision_is_refused(card, store):
    """Two reviewers editing the same card must not silently overwrite."""
    with pytest.raises(ValueError) as caught:
        mc.save_card({**card, "definition": "Edited."}, reviewer="A Reviewer",
                     store=store, expected_revision=card["revision"] + 7)
    assert "reload" in str(caught.value)


def test_an_edit_bumps_the_revision_and_keeps_the_identity(card, store):
    saved = mc.save_card({**card, "definition": "A sharper definition of the model."},
                         reviewer="A Reviewer", store=store,
                         expected_revision=card["revision"])
    assert saved["card_id"] == card["card_id"]
    assert saved["revision"] > card["revision"]


def test_an_edit_snapshots_the_version_a_report_may_already_cite(card, store):
    mc.save_card({**card, "definition": "A sharper definition of the model."},
                 reviewer="A Reviewer", store=store, expected_revision=card["revision"])
    snapshots = store.list("card_snapshot")
    assert any(s["card"]["revision"] == card["revision"] for s in snapshots)
    frozen = next(s for s in snapshots if s["card"]["revision"] == card["revision"])
    assert frozen["card"]["definition"] == card["definition"]


def test_a_hand_edited_field_is_attributed_to_the_person_who_edited_it(card, store):
    saved = mc.save_card({**card, "definition": "A sharper definition of the model."},
                         reviewer="A Reviewer", store=store,
                         expected_revision=card["revision"])
    provenance = saved["field_provenance"]["definition"]
    assert provenance["method"] == "human"
    assert provenance["entered_by"] == "A Reviewer"


def test_an_untouched_field_keeps_the_provenance_it_already_had(card, store):
    """Editing the definition must not relabel researched fields as hand-entered."""
    before = dict(card.get("field_provenance", {}).get("equations", {}))
    saved = mc.save_card({**card, "definition": "A sharper definition of the model."},
                         reviewer="A Reviewer", store=store,
                         expected_revision=card["revision"])
    assert saved["field_provenance"].get("equations", {}) == before or \
        saved["field_provenance"]["equations"]["method"] != "human"


def test_a_card_that_fails_validation_is_not_written(card, store):
    """The graph is not a place to park a half-formed card and fix it later."""
    broken = {**card, "instruments": [{"label": "no local name"}]}
    with pytest.raises(ValueError):
        mc.save_card(broken, reviewer="A Reviewer", store=store,
                     expected_revision=card["revision"])
    assert mc.get_card(card["card_id"])["instruments"] == card["instruments"]


# ---------------------------------------------------------------------------
# Adapter cards. A registered pricer always has somewhere to point.
# ---------------------------------------------------------------------------

def test_a_registered_adapter_gets_one_provisional_card_and_then_reuses_it():
    """This is the "repeated submissions reuse the same card" guarantee: the
    second workbook of the same shape must not mint a second model."""
    first = mc.ensure_adapter_card("garman_kohlhagen")
    second = mc.ensure_adapter_card("garman_kohlhagen")
    assert first["card_id"] == second["card_id"]
    assert len([c for c in mc.list_cards()
                if c["card_id"] == first["card_id"]]) == 1


def test_a_provisional_card_states_its_gaps_instead_of_inventing_theory():
    card = mc.ensure_adapter_card("black_forward")
    assert card["review_status"] != "Approved"
    assert not card["sources"]
    assert not card["equations"]
    assert card["validation"]["approval"], "an empty card must not be approvable"


def test_a_provisional_card_is_kept_distinct_from_its_neighbouring_variant():
    """A report titled "Black Scholes" must not collapse Garman-Kohlhagen and
    Black-76 into vanilla equity Black-Scholes."""
    labels = {mc.ensure_adapter_card(a)["label"]
              for a in ("black_scholes_merton", "garman_kohlhagen", "black_forward", "crr_american_futures")}
    assert len(labels) == 4


def test_the_futures_lattice_finds_the_researched_crr_card_by_its_canonical_name():
    """The graph already holds a researched Cox-Ross-Rubinstein card; the
    adapter must land on it, not mint a provisional twin beside it."""
    import model_graph as mg
    import model_schema as ms
    from model_cards import adapter_card_names, card_for_adapter
    canonical = "Cox-Ross-Rubinstein (CRR) Binomial Options Pricing Model"
    assert canonical.casefold() in adapter_card_names("crr_american_futures")
    mg.write_record(ms.migrate_card({"label": canonical,
                                     "definition": "Recombining binomial lattice option valuation.",
                                     "review_status": "Draft"}))
    card, basis = card_for_adapter("crr_american_futures")
    assert card["label"] == canonical
    assert basis == "name_match"


# ---------------------------------------------------------------------------
# Approval.
# ---------------------------------------------------------------------------

def test_an_unresolved_card_cannot_be_approved(store):
    mc.ensure_adapter_card("black_scholes_merton")
    with pytest.raises(ValueError):
        mc.approve_card("Black-Scholes-Merton", "A Reviewer", store)


def test_approval_snapshots_the_card_that_was_approved(store):
    """Approval is a decision about a specific revision, so that revision is
    kept whatever happens to the live card afterwards."""
    mg.write_record(make_card("Vanilla interest rate swap"))
    card = mc.get_card("Vanilla interest rate swap")
    assert not card["validation"]["approval"], card["validation"]["approval"]
    approved = mc.approve_card(card["card_id"], "A Reviewer", store)
    assert approved["review_status"] == "Approved"
    assert any(s["card"]["card_id"] == card["card_id"]
               for s in store.list("card_snapshot"))


def test_listing_covers_both_partitions_without_duplicating_a_model():
    mg.write_record(make_card("Heston model"))
    mg.write_record(make_card("Black-Scholes-Merton"))
    mg.promote("Black-Scholes-Merton", "Test Reviewer")
    cards = mc.list_cards()
    assert len({c["card_id"] for c in cards}) == len(cards)
    assert {c["partition"] for c in cards} <= {"draft", "approved"}


def test_an_adapter_finds_its_card_under_the_researched_canonical_name():
    """A short adapter label and the canonical model name research resolves are
    the same theory. Matching stays exact - registered names only, never a
    substring."""
    import model_graph as mg
    import model_schema as ms
    from model_cards import adapter_card_names, ensure_adapter_card
    canonical = "Hazard-Rate (Reduced-Form Intensity) Model for CDS Pricing"
    assert canonical.casefold() in adapter_card_names("cds_hazard_rate")
    assert "hazard-rate cds" in adapter_card_names("cds_hazard_rate")
    assert "black" not in adapter_card_names("cds_hazard_rate")
    mg.write_record(ms.migrate_card({"label": canonical,
                                     "definition": "Reduced-form default intensity CDS valuation.",
                                     "review_status": "Draft"}))
    card = ensure_adapter_card("cds_hazard_rate")
    assert card["label"] == canonical


def test_a_researched_card_under_the_registered_name_wins_over_the_placeholder():
    """An upload creates the empty placeholder first; research written later
    under the same registered name must document the pricer from then on,
    whichever order the graph happens to iterate the two in. The placeholder
    is then inert, which is what makes deleting it safe."""
    placeholder = mc.ensure_adapter_card("black_scholes_merton")
    assert mc.is_placeholder(placeholder)
    mg.write_record(make_card("Black-Scholes-Merton model"))
    card, basis = mc.card_for_adapter("black_scholes_merton", create=False)
    assert basis == "name_match" and card["label"] == "Black-Scholes-Merton model"
    assert not mc.is_placeholder(card)
    # The reverse order: the researched card exists before any placeholder is minted.
    mg.write_record(make_card("Garman-Kohlhagen FX model"))
    card, basis = mc.card_for_adapter("garman_kohlhagen")
    assert basis == "name_match" and card["label"] == "Garman-Kohlhagen FX model"
    assert not any(mc.is_placeholder(c) and c["label"] == "Garman-Kohlhagen FX" for c in mc.list_cards()), \
        "no placeholder is minted when a researched card already carries the name"


def test_a_researched_card_with_a_provisional_definition_is_not_a_placeholder():
    """Research fills a placeholder's fields in place; until the coordinator
    rewrote its definition the card still carried the upload's sentence, and
    judging it by that sentence called a fifteen-field card empty."""
    from conftest import make_record
    mg.write_record(make_record("Garman-Kohlhagen FX",
                                definition=mc.PLACEHOLDER_DEFINITION + " for the registered Garman-Kohlhagen FX pricing adapter."))
    card = mc.get_card("Garman-Kohlhagen FX")
    assert mc.provisional_definition(card) and not mc.is_placeholder(card)
    assert mc.is_placeholder(mc.ensure_adapter_card("black_forward"))
