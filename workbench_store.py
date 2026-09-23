"""Additive workflow persistence. RDF owns live cards; SQLite owns snapshots."""
from __future__ import annotations
import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DATABASE = Path(__file__).parent / "output" / "murex_validation.sqlite"
KINDS = frozenset({"card_snapshot", "submission", "binding", "job", "pricing_run", "report", "benchmark", "proposal", "inference"})
IMMUTABLE = frozenset({"card_snapshot", "binding", "pricing_run", "report", "benchmark", "inference"})


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, default=str)


def digest(data):
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path=None):
        self.path = Path(path or DEFAULT_DATABASE)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            exists = db.execute("SELECT name FROM sqlite_master WHERE name='workflow_migrations'").fetchone()
            if not exists and self.path.stat().st_size:
                backup = self.path.with_name(self.path.name + ".pre-cards.bak")
                if not backup.exists():
                    with sqlite3.connect(backup) as target: db.backup(target)
            db.executescript('''
                CREATE TABLE IF NOT EXISTS workflow_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS workflow_records(
                    kind TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL,
                    sha256 TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(kind,id));
                CREATE INDEX IF NOT EXISTS workflow_kind ON workflow_records(kind,created_at);
            ''')
            db.execute("INSERT OR IGNORE INTO workflow_migrations VALUES(?,?)", (1, now()))

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def put(self, kind, payload, identifier=None):
        if kind not in KINDS: raise ValueError("Unknown record kind")
        identifier = identifier or uuid.uuid4().hex
        data = {**payload, "id": identifier}
        value, sha, timestamp = canonical(data), digest(data), now()
        with self.connect() as db:
            existing = db.execute("SELECT sha256 FROM workflow_records WHERE kind=? AND id=?", (kind, identifier)).fetchone()
            if existing and kind in IMMUTABLE and existing[0] != sha:
                raise ValueError(f"{kind} is immutable; create a new revision")
            db.execute('''INSERT INTO workflow_records VALUES(?,?,?,?,?,?)
                ON CONFLICT(kind,id) DO UPDATE SET payload=excluded.payload,sha256=excluded.sha256,updated_at=excluded.updated_at''',
                (kind, identifier, value, sha, timestamp, timestamp))
        return data

    def get(self, kind, identifier):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM workflow_records WHERE kind=? AND id=?", (kind, identifier)).fetchone()
        if row is None: raise KeyError(f"Unknown {kind}: {identifier}")
        return json.loads(row[0])

    def list(self, kind):
        with self.connect() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT payload FROM workflow_records WHERE kind=? ORDER BY created_at DESC", (kind,))]

    def snapshot(self, card):
        # A content hash also distinguishes legacy views with unchanged revision.
        return self.put("card_snapshot", {"card": card}, f"{card['card_id']}:{card['revision']}:{digest(card)[:16]}")
