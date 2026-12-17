# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Mission rows, interrupts, the mission scratch table and the event log (contracts §2.3–2.5)."""

from __future__ import annotations

import threading
from typing import Any

from .db import Database
from .util import dumps, loads, new_id, now_iso

TERMINAL = ("succeeded", "failed", "cancelled")


class EventLog:
    """Ordered, stored events per mission. ``seq`` is monotonic per mission; SSE waits on ``changed``."""

    def __init__(self, db: Database):
        self.db = db
        self.changed = threading.Condition()

    def emit(self, mission_id: str, type_: str, data: dict[str, Any]) -> int:
        with self.db.tx() as c:
            row = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE mission_id=?", (mission_id,)).fetchone()
            seq = row[0]
            c.execute("INSERT INTO events(mission_id, seq, type, data, ts) VALUES (?,?,?,?,?)",
                      (mission_id, seq, type_, dumps(data), now_iso()))
        with self.changed:
            self.changed.notify_all()
        return seq

    def after(self, mission_id: str, after: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.db.all("SELECT seq, type, data, ts FROM events WHERE mission_id=? AND seq>? ORDER BY seq LIMIT ?",
                           (mission_id, after, limit))
        return [{"seq": r["seq"], "type": r["type"], "data": loads(r["data"]), "ts": r["ts"]} for r in rows]

    def wait(self, timeout: float) -> None:
        with self.changed:
            self.changed.wait(timeout)


class MissionRepo:
    def __init__(self, db: Database, events: EventLog):
        self.db = db
        self.events = events

    # --- missions ------------------------------------------------------------------------------
    def create(self, *, agent_id: str, agent_version: str, request: dict[str, Any], llm_calls_limit: int,
               wall_s_limit: float, created_by: str, idempotency_key: str | None) -> str:
        mid = new_id("msn")
        now = now_iso()
        self.db.execute(
            "INSERT INTO missions(id, agent_id, agent_version, status, request, llm_calls_limit, wall_s_limit,"
            " idempotency_key, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (mid, agent_id, agent_version, "queued", dumps(request), llm_calls_limit, wall_s_limit,
             idempotency_key, created_by, now, now),
        )
        return mid

    def by_idempotency(self, created_by: str, key: str) -> str | None:
        row = self.db.one("SELECT id, created_at FROM missions WHERE created_by=? AND idempotency_key=?",
                          (created_by, key))
        return row["id"] if row else None

    def row(self, mission_id: str) -> dict[str, Any] | None:
        r = self.db.one("SELECT * FROM missions WHERE id=?", (mission_id,))
        return dict(r) if r else None

    def list(self, *, agent: str | None, status: str | None, cursor: str | None, limit: int) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM missions WHERE 1=1", []
        if agent:
            sql += " AND agent_id=?"
            args.append(agent)
        if status:
            sql += " AND status=?"
            args.append(status)
        if cursor:
            sql += " AND id<?"
            args.append(cursor)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.db.all(sql, tuple(args))]

    def update(self, mission_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = now_iso()
        cols = ", ".join(f"{k}=?" for k in fields)
        values = [dumps(v) if isinstance(v, dict | list) else v for v in fields.values()]
        self.db.execute(f"UPDATE missions SET {cols} WHERE id=?", (*values, mission_id))

    def set_status(self, mission_id: str, status: str, phase: str | None = None) -> None:
        row = self.row(mission_id)
        if row is None or row["status"] == status and (phase is None or row["phase"] == phase):
            return
        fields: dict[str, Any] = {"status": status}
        if phase is not None:
            fields["phase"] = phase
        fields["waiting_since"] = now_iso() if status == "waiting" else None
        self.update(mission_id, **fields)
        self.events.emit(mission_id, "mission.status", {"status": status, "phase": phase or row["phase"]})

    def cancel_requested(self, mission_id: str) -> bool:
        r = self.db.one("SELECT cancel_requested FROM missions WHERE id=?", (mission_id,))
        return bool(r and r["cancel_requested"])

    def active(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.all("SELECT * FROM missions WHERE status IN ('queued','running')"
                                             " ORDER BY created_at")]

    def waiting(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.all("SELECT * FROM missions WHERE status='waiting'")]

    # --- interrupts ----------------------------------------------------------------------------
    def open_interrupt(self, mission_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        iid = new_id("itr")
        payload = {"id": iid, **payload}
        with self.db.tx() as c:
            c.execute("UPDATE interrupts SET status='superseded' WHERE mission_id=? AND status='open'", (mission_id,))
            c.execute("INSERT INTO interrupts(id, mission_id, kind, payload, status, created_at) VALUES (?,?,?,?,?,?)",
                      (iid, mission_id, payload["kind"], dumps(payload), "open", now_iso()))
        return payload

    def interrupt(self, interrupt_id: str) -> dict[str, Any] | None:
        r = self.db.one("SELECT * FROM interrupts WHERE id=?", (interrupt_id,))
        if r is None:
            return None
        d = dict(r)
        d["payload"] = loads(d["payload"])
        return d

    def close_interrupt(self, interrupt_id: str, action: str) -> bool:
        """Answer an interrupt once. False if it was already closed."""
        return self.db.execute("UPDATE interrupts SET status='resolved', action=?, resolved_at=? "
                               "WHERE id=? AND status='open'", (action, now_iso(), interrupt_id)) == 1

    def open_interrupts(self) -> list[dict[str, Any]]:
        rows = self.db.all("SELECT i.* FROM interrupts i JOIN missions m ON m.id=i.mission_id "
                           "WHERE i.status='open' AND m.status='waiting' ORDER BY i.created_at")
        return [{**dict(r), "payload": loads(r["payload"])} for r in rows]

    # --- scratch -------------------------------------------------------------------------------
    def scratch_get(self, mission_id: str, key: str) -> Any:
        r = self.db.one("SELECT value FROM mission_scratch WHERE mission_id=? AND key=?", (mission_id, key))
        return loads(r["value"]) if r else None

    def scratch_put(self, mission_id: str, key: str, kind: str, value: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO mission_scratch(mission_id, key, kind, value, created_at)"
                        " VALUES (?,?,?,?,?)", (mission_id, key, kind, dumps(value), now_iso()))

    def scratch_count(self, mission_id: str, kind: str) -> int:
        r = self.db.one("SELECT COUNT(*) FROM mission_scratch WHERE mission_id=? AND kind=?", (mission_id, kind))
        return int(r[0]) if r else 0
