# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""``data_root/db/edu-agents.sqlite``: materials, imports, missions, interrupts, events, scratch, exports,
and the keyword index (``chunks``, ``chunks_fts``) with each version's indexing state.

One connection guarded by a re-entrant lock. Writers are short; the runner, the API and the store share it.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS materials (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    latest_version INTEGER NOT NULL,
    status TEXT NOT NULL,
    owner TEXT NOT NULL,
    school TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_ref TEXT,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS materials_type ON materials(type, status);
CREATE INDEX IF NOT EXISTS materials_source ON materials(source_kind, source_ref);
CREATE TABLE IF NOT EXISTS material_versions (
    material_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    content_sha256 TEXT NOT NULL,
    record TEXT NOT NULL,
    PRIMARY KEY (material_id, version)
);
CREATE TABLE IF NOT EXISTS blobs (
    sha256 TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS imports (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    steps TEXT NOT NULL,
    material_id TEXT,
    version INTEGER,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS missions (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    agent_version TEXT NOT NULL,
    status TEXT NOT NULL,
    phase TEXT,
    request TEXT NOT NULL,
    inputs TEXT,
    plan_source TEXT,
    round INTEGER NOT NULL DEFAULT 0,
    llm_calls_limit INTEGER NOT NULL,
    wall_s_limit REAL NOT NULL,
    wall_s_used REAL NOT NULL DEFAULT 0,
    wall_s_total REAL NOT NULL DEFAULT 0,
    outputs TEXT NOT NULL DEFAULT '[]',
    outcome TEXT,
    interrupt_id TEXT,
    pending_resume TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    has_checkpoint INTEGER NOT NULL DEFAULT 0,
    idempotency_key TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    waiting_since TEXT
);
CREATE INDEX IF NOT EXISTS missions_status ON missions(status);
CREATE UNIQUE INDEX IF NOT EXISTS missions_idem ON missions(created_by, idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS interrupts (
    id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL,
    action TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS interrupts_open ON interrupts(status, mission_id);
CREATE TABLE IF NOT EXISTS events (
    mission_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    type TEXT NOT NULL,
    data TEXT NOT NULL,
    ts TEXT NOT NULL,
    PRIMARY KEY (mission_id, seq)
);
CREATE TABLE IF NOT EXISTS mission_scratch (
    mission_id TEXT NOT NULL,
    key TEXT NOT NULL,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (mission_id, key)
);
CREATE TABLE IF NOT EXISTS chunks (
    material_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    chunk_id TEXT NOT NULL,
    type TEXT NOT NULL,
    school TEXT NOT NULL,
    text TEXT NOT NULL,
    locator TEXT NOT NULL,
    PRIMARY KEY (material_id, version, chunk_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(terms, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS index_state (
    material_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    chunks INTEGER NOT NULL,
    semantic TEXT NOT NULL,
    remote TEXT NOT NULL DEFAULT '{}',
    attempts INTEGER NOT NULL DEFAULT 0,
    retry_at REAL NOT NULL DEFAULT 0,
    error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (material_id, version)
);
CREATE INDEX IF NOT EXISTS index_state_semantic ON index_state(semantic);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS upload_keys (
    key TEXT PRIMARY KEY,
    material_id TEXT NOT NULL,
    version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS exports (
    id TEXT PRIMARY KEY,
    artifact_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    format TEXT NOT NULL,
    status TEXT NOT NULL,
    path TEXT,
    error TEXT,
    created_at TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """A write transaction. Nested use re-enters the lock and joins the outer transaction."""
        with self._lock:
            outer = self._conn.in_transaction
            if not outer:
                self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                if not outer:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                if not outer:
                    self._conn.execute("COMMIT")

    def one(self, sql: str, args: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, args).fetchone()

    def all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def execute(self, sql: str, args: tuple[Any, ...] = ()) -> int:
        with self.tx() as c:
            return c.execute(sql, args).rowcount

    def close(self) -> None:
        with self._lock:
            self._conn.close()
