"""SQLite storage layer: one shared connection guarded by a re-entrant lock."""
from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import threading
from typing import Any, Iterator, Sequence

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    full_name     TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('admin','supervisor','technologist','viewer')),
    active        INTEGER NOT NULL DEFAULT 1,
    failed_logins INTEGER NOT NULL DEFAULT 0,
    locked_until  TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS instruments (
    id              INTEGER PRIMARY KEY,
    code            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name            TEXT NOT NULL,
    protocol        TEXT NOT NULL CHECK (protocol IN ('ASTM','HL7')),
    port            INTEGER NOT NULL UNIQUE,
    allowed_host    TEXT NOT NULL DEFAULT '',
    timezone        TEXT NOT NULL DEFAULT 'UTC',
    enabled         INTEGER NOT NULL DEFAULT 1,
    last_message_at TEXT
);

CREATE TABLE IF NOT EXISTS analytes (
    id       INTEGER PRIMARY KEY,
    code     TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name     TEXT NOT NULL,
    unit     TEXT NOT NULL DEFAULT '',
    decimals INTEGER NOT NULL DEFAULT 2
);

-- A control material lot at one level. `sample_id` is the specimen ID the
-- instrument sends when this control is run.
CREATE TABLE IF NOT EXISTS control_lots (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    lot_number TEXT NOT NULL,
    level      INTEGER NOT NULL CHECK (level BETWEEN 1 AND 9),
    sample_id  TEXT NOT NULL COLLATE NOCASE,
    expires_on TEXT,
    active     INTEGER NOT NULL DEFAULT 1
);
-- Only one ACTIVE lot may own a sample ID; retired lots keep theirs so a new lot can reuse it.
CREATE UNIQUE INDEX IF NOT EXISTS idx_lots_active_sample ON control_lots (sample_id) WHERE active = 1;

CREATE TABLE IF NOT EXISTS qc_targets (
    id            INTEGER PRIMARY KEY,
    lot_id        INTEGER NOT NULL REFERENCES control_lots(id),
    analyte_id    INTEGER NOT NULL REFERENCES analytes(id),
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    mean          REAL NOT NULL,
    sd            REAL NOT NULL CHECK (sd > 0),
    active        INTEGER NOT NULL DEFAULT 1,
    UNIQUE (lot_id, analyte_id, instrument_id)
);

CREATE TABLE IF NOT EXISTS raw_messages (
    id            INTEGER PRIMARY KEY,
    received_at   TEXT NOT NULL,
    instrument_id INTEGER REFERENCES instruments(id),
    protocol      TEXT NOT NULL,
    remote_addr   TEXT NOT NULL DEFAULT '',
    payload       TEXT NOT NULL,
    parse_ok      INTEGER NOT NULL DEFAULT 1,
    error         TEXT NOT NULL DEFAULT '',
    results_found INTEGER NOT NULL DEFAULT 0,
    qc_stored     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS qc_results (
    id               INTEGER PRIMARY KEY,
    instrument_id    INTEGER NOT NULL REFERENCES instruments(id),
    analyte_id       INTEGER NOT NULL REFERENCES analytes(id),
    lot_id           INTEGER NOT NULL REFERENCES control_lots(id),
    target_id        INTEGER REFERENCES qc_targets(id),
    raw_message_id   INTEGER REFERENCES raw_messages(id),
    source           TEXT NOT NULL DEFAULT 'instrument' CHECK (source IN ('instrument','manual')),
    sample_id        TEXT NOT NULL,
    measured_at      TEXT NOT NULL,
    received_at      TEXT NOT NULL,
    value            REAL NOT NULL,
    unit             TEXT NOT NULL DEFAULT '',
    instrument_flags TEXT NOT NULL DEFAULT '',
    z_score          REAL,
    status           TEXT NOT NULL CHECK (status IN ('accepted','warning','rejected','unmatched')),
    rules            TEXT NOT NULL DEFAULT '',
    excluded         INTEGER NOT NULL DEFAULT 0,
    excluded_reason  TEXT NOT NULL DEFAULT '',
    excluded_by      TEXT NOT NULL DEFAULT '',
    review_note      TEXT NOT NULL DEFAULT '',
    reviewed_by      TEXT NOT NULL DEFAULT '',
    reviewed_at      TEXT,
    UNIQUE (instrument_id, sample_id, analyte_id, measured_at, value)
);
CREATE INDEX IF NOT EXISTS idx_results_target_time ON qc_results (target_id, measured_at);
CREATE INDEX IF NOT EXISTS idx_results_time ON qc_results (measured_at);
CREATE INDEX IF NOT EXISTS idx_results_inst_analyte ON qc_results (instrument_id, analyte_id, measured_at);

CREATE TABLE IF NOT EXISTS alerts (
    id              INTEGER PRIMARY KEY,
    created_at      TEXT NOT NULL,
    result_id       INTEGER NOT NULL REFERENCES qc_results(id),
    rules           TEXT NOT NULL,
    message         TEXT NOT NULL,
    acknowledged_by TEXT,
    acknowledged_at TEXT,
    ack_note        TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_alerts_open ON alerts (acknowledged_at);

-- Tamper-evident log: each row hashes the previous row's hash.
CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY,
    ts        TEXT NOT NULL,
    actor     TEXT NOT NULL,
    action    TEXT NOT NULL,
    entity    TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    detail    TEXT NOT NULL DEFAULT '',
    prev_hash TEXT NOT NULL,
    hash      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._lock = threading.RLock()
        self._depth = 0
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = FULL")
        self._migrate()
        self._conn.executescript(SCHEMA)

    def _migrate(self) -> None:
        """Databases created by older versions had sample_id UNIQUE across all lots; relax it."""
        row = self._conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='control_lots'").fetchone()
        if not row or not re.search(r"sample_id\s+TEXT\s+NOT\s+NULL\s+UNIQUE", row["sql"], re.I):
            return
        self._conn.execute("PRAGMA foreign_keys = OFF")
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            self._conn.execute("""CREATE TABLE control_lots_new (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, lot_number TEXT NOT NULL,
                level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 9), sample_id TEXT NOT NULL COLLATE NOCASE,
                expires_on TEXT, active INTEGER NOT NULL DEFAULT 1)""")
            self._conn.execute("INSERT INTO control_lots_new SELECT id,name,lot_number,level,sample_id,expires_on,active FROM control_lots")
            self._conn.execute("DROP TABLE control_lots")
            self._conn.execute("ALTER TABLE control_lots_new RENAME TO control_lots")
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        finally:
            self._conn.execute("PRAGMA foreign_keys = ON")

    @contextlib.contextmanager
    def tx(self) -> Iterator[None]:
        """Transaction; nested use joins the outer transaction."""
        with self._lock:
            outermost = self._depth == 0
            if outermost:
                self._conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if outermost:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if outermost:
                    self._conn.execute("COMMIT")

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: Sequence[Any] = ()) -> dict | None:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
