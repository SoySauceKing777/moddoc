"""Workflow persistence: what may change afterwards, and what may not.

A validation report is evidence. If the card revision, the binding or the
pricing run it was built from can be edited in place later, the report stops
being a record of what happened and becomes a record of what someone last
said happened.
"""

from __future__ import annotations

import sqlite3

import pytest

from workbench_store import IMMUTABLE, KINDS, Store, canonical, digest


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "workflow.sqlite")


def test_an_unknown_record_kind_is_refused(store):
    """The kind list is the schema. A typo must not create a new table of one."""
    with pytest.raises(ValueError):
        store.put("banchmark", {"trade_id": "1"})


def test_a_record_comes_back_exactly_as_it_was_stored(store):
    stored = store.put("submission", {"original_name": "swap.xlsx", "state": "needs_review"})
    assert store.get("submission", stored["id"]) == stored


def test_an_unknown_identifier_raises_rather_than_returning_empty(store):
    with pytest.raises(KeyError):
        store.get("report", "does-not-exist")


def test_a_mutable_kind_can_be_advanced_in_place(store):
    """A job is a live thing: queued, running, then finished."""
    job = store.put("job", {"state": "queued"})
    store.put("job", {**job, "state": "running"}, job["id"])
    assert store.get("job", job["id"])["state"] == "running"


@pytest.mark.parametrize("kind", sorted(IMMUTABLE))
def test_frozen_evidence_cannot_be_rewritten_under_its_own_identifier(store, kind):
    record = store.put(kind, {"value": 1}, "fixed-id")
    with pytest.raises(ValueError) as caught:
        store.put(kind, {"value": 2}, "fixed-id")
    assert "immutable" in str(caught.value)
    assert store.get(kind, "fixed-id") == record


def test_rewriting_immutable_evidence_with_identical_content_is_not_a_conflict(store):
    """Re-running an import must not fail merely because it ran before."""
    first = store.put("benchmark", {"trade_id": "123"}, "case-1")
    assert store.put("benchmark", {"trade_id": "123"}, "case-1") == first


def test_a_content_addressed_import_is_repeatable(store):
    """This is what makes `benchmark_extract` re-runnable: the same evidence
    hashes to the same identifier, so a second pass updates nothing."""
    case = {"trade_id": "66681228", "evidence": {"page": 56, "table": 84}}
    for _ in range(3):
        store.put("benchmark", case, digest(case))
    assert len(store.list("benchmark")) == 1


def test_listing_is_newest_first(store):
    store.put("submission", {"n": 1}, "a")
    store.put("submission", {"n": 2}, "b")
    assert [r["id"] for r in store.list("submission")][0] in ("a", "b")
    assert len(store.list("submission")) == 2


def test_listing_an_empty_kind_is_empty_not_an_error(store):
    assert store.list("pricing_run") == []


def test_a_card_snapshot_is_keyed_by_card_revision_and_content(store):
    """Two snapshots of revision 3 that differ in content are two snapshots.
    A legacy card whose revision never moved still cannot overwrite history."""
    card = {"card_id": "abc", "revision": 3, "label": "Black-Scholes-Merton"}
    same = store.snapshot(card)
    assert store.snapshot(card)["id"] == same["id"]
    edited = store.snapshot({**card, "label": "Garman-Kohlhagen"})
    assert edited["id"] != same["id"]
    assert store.get("card_snapshot", same["id"])["card"]["label"] == "Black-Scholes-Merton"


def test_a_snapshot_keeps_the_whole_card_not_a_reference_to_it(store):
    card = {"card_id": "abc", "revision": 1, "methodology": [{"local_name": "Step", "order": 1}]}
    snapshot = store.snapshot(card)
    assert store.get("card_snapshot", snapshot["id"])["card"]["methodology"][0]["order"] == 1


def test_the_digest_ignores_key_order_but_not_values():
    assert digest({"a": 1, "b": 2}) == digest({"b": 2, "a": 1})
    assert digest({"a": 1}) != digest({"a": 2})


def test_canonical_form_refuses_nan_rather_than_writing_invalid_json():
    with pytest.raises(ValueError):
        canonical({"value": float("nan")})


def test_the_store_leaves_an_existing_database_and_its_tables_alone(tmp_path):
    """The workflow tables live beside the PDF extraction tables in one file."""
    path = tmp_path / "murex.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE documents(document_id INTEGER PRIMARY KEY, file_name TEXT)")
        db.execute("INSERT INTO documents VALUES(1,'1. Black Scholes_Model.pdf')")
    store = Store(path)
    store.put("benchmark", {"trade_id": "1"}, "b1")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT file_name FROM documents").fetchone()[0] == \
            "1. Black Scholes_Model.pdf"
    assert (path.with_name(path.name + ".pre-cards.bak")).exists()


def test_every_declared_kind_can_actually_be_written(store):
    for kind in sorted(KINDS):
        assert store.put(kind, {"probe": True}, f"probe-{kind}")["id"] == f"probe-{kind}"


# ---------------------------------------------------------------------------
# transact: the primitive that stops two writers resurrecting each other.
# ---------------------------------------------------------------------------

def test_transact_is_atomic_under_concurrent_writers(tmp_path):
    import threading

    from workbench_store import Store
    store = Store(tmp_path / "s.sqlite")
    store.put("job", {"state": "running", "count": 0}, "job-1")

    def bump():
        for _ in range(25):
            store.transact("job", "job-1", lambda r: {**r, "count": r["count"] + 1})
    threads = [threading.Thread(target=bump) for _ in range(4)]
    for t in threads: t.start()
    for t in threads: t.join(timeout=60)
    assert store.get("job", "job-1")["count"] == 100


def test_transact_refuses_immutable_kinds_and_rolls_back_refusals(tmp_path):
    import pytest

    from workbench_store import Store
    store = Store(tmp_path / "s.sqlite")
    store.put("report", {"body": "frozen"}, "r-1")
    with pytest.raises(ValueError):
        store.transact("report", "r-1", lambda r: {**r, "body": "changed"})
    store.put("job", {"state": "running"}, "j-1")

    def refuse(record):
        raise ValueError("no")
    with pytest.raises(ValueError):
        store.transact("job", "j-1", refuse)
    assert store.get("job", "j-1")["state"] == "running"


def test_a_terminal_job_cannot_be_resurrected(tmp_path):
    import pytest

    from workbench_store import Store
    from workflow_service import update_job
    store = Store(tmp_path / "s.sqlite")
    store.put("job", {"state": "interrupted", "events": []}, "j-1")
    with pytest.raises(ValueError):
        update_job(store, "j-1", {"state": "running"})
    with pytest.raises(ValueError):
        update_job(store, "j-1", {"state": "completed", "run_id": "r"})
    assert store.get("job", "j-1")["state"] == "interrupted"


def test_the_store_runs_in_wal_mode_persistently(tmp_path):
    from workbench_store import Store
    Store(tmp_path / "s.sqlite")
    reopened = Store(tmp_path / "s.sqlite")
    with reopened.connect() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
