# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Runner (runtime §8): queues missions, runs graph steps in N slots, records interrupts and outcomes.

A mission holds a slot only while graph steps execute. At an interrupt the graph returns, the slot
is freed and the mission is ``waiting``; on resume it is queued again. Missions left ``running``
or ``queued`` by a crash are queued again at startup and continue from their last checkpoint.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from ..errors import InfrastructureError
from ..missions import TERMINAL
from ..util import dumps, loads
from .context import MissionDeps, WallClock
from .graph import initial_state
from .state import outcome
from .types import MissionRequest

if TYPE_CHECKING:
    from ..services import Services

log = logging.getLogger(__name__)


class Runner:
    def __init__(self, services: Services):
        self.s = services
        self.q: queue.Queue[tuple[str, str]] = queue.Queue()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._idle = threading.Condition()
        self._busy = 0

    # --- lifecycle -----------------------------------------------------------------------------
    def start(self) -> None:
        for i in range(self.s.settings.runner_slots):
            t = threading.Thread(target=self._loop, name=f"mission-slot-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        self.recover()

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=10)

    def recover(self) -> None:
        for row in self.s.missions.active():
            kind = "resume" if row["pending_resume"] else ("continue" if row["has_checkpoint"] else "start")
            log.info("recovering mission %s (%s)", row["id"], kind)
            self.q.put((row["id"], kind))

    def submit(self, mission_id: str, kind: str) -> None:
        self.s.missions.set_status(mission_id, "queued")
        self.q.put((mission_id, kind))

    def wait_idle(self, timeout: float = 30) -> bool:
        """Tests: wait until the queue is empty and no slot is busy."""
        deadline = datetime.now(UTC) + timedelta(seconds=timeout)
        with self._idle:
            while self._busy or not self.q.empty():
                left = (deadline - datetime.now(UTC)).total_seconds()
                if left <= 0:
                    return False
                self._idle.wait(min(left, 0.2))
        return True

    def _loop(self) -> None:
        last_expiry = 0.0
        while not self._stop.is_set():
            now = datetime.now(UTC).timestamp()
            if now - last_expiry > 30:
                last_expiry = now
                self.expire_waiting()
            try:
                mission_id, kind = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            with self._idle:
                self._busy += 1
            try:
                self._run(mission_id, kind)
            except Exception:  # noqa: BLE001 - a runner bug must not kill the slot
                log.exception("runner failed on mission %s", mission_id)
                self.finish(mission_id, outcome("infrastructure", "internal error", retryable=False))
            finally:
                with self._idle:
                    self._busy -= 1
                    self._idle.notify_all()

    # --- one run -------------------------------------------------------------------------------
    def _run(self, mission_id: str, kind: str) -> None:
        missions = self.s.missions
        row = missions.row(mission_id)
        if row is None or row["status"] in TERMINAL or row["status"] == "waiting":
            return
        pack = self.s.packs.packs.get(row["agent_id"])
        if pack is None or not pack.valid or pack.manifest.version != row["agent_version"]:
            # a changed graph cannot safely resume an old checkpoint (runtime §12 q6)
            self.finish(mission_id, outcome("infrastructure", "the agent was removed or upgraded", retryable=False))
            return
        graph = self.s.graph(pack)
        wall = WallClock(row["wall_s_used"], row["wall_s_limit"])
        deps = MissionDeps(mission_id=mission_id, pack=pack, services=self.s, wall=wall)
        config: dict[str, Any] = {"configurable": {"thread_id": mission_id},
                                  "recursion_limit": pack.manifest.limits.recursion_limit}
        if kind == "start":
            req = MissionRequest.model_validate(loads(row["request"]))
            inp: Any = initial_state(mission_id, pack, req, req.locale or self.s.profile.default_locale or "zh-CN")
        elif kind == "resume":
            inp = Command(resume=loads(row["pending_resume"]))
        else:
            inp = None
            if kind == "retry":
                config = self._retry_point(graph, config)
        missions.update(mission_id, has_checkpoint=1)
        missions.set_status(mission_id, "running")
        error: dict[str, Any] | None = None
        try:
            for chunk in graph.stream(inp, config, context=deps, stream_mode="updates"):
                if kind == "resume" and row["pending_resume"]:
                    missions.update(mission_id, pending_resume=None)   # the resume value is consumed
                    row["pending_resume"] = None
                names = [n for n in chunk if not n.startswith("__")]
                if names:
                    missions.update(mission_id, phase=names[-1], wall_s_used=wall.used(), wall_s_limit=wall.limit)
        except InfrastructureError as exc:
            log.warning("mission %s: infrastructure error: %s", mission_id, exc)
            error = outcome("infrastructure", "a service was unavailable; the mission can be retried", retryable=True)
        except GraphRecursionError:
            error = outcome("infrastructure", "step limit reached", retryable=False)
        finally:
            missions.update(mission_id, wall_s_used=wall.used(), wall_s_limit=wall.limit)

        cfg = {"configurable": {"thread_id": mission_id}}
        st = graph.get_state(cfg)
        self._sync(mission_id, st.values)
        if error is not None:
            self.finish(mission_id, error)
            return
        if st.interrupts:
            payload = dict(st.interrupts[0].value)
            itr = missions.open_interrupt(mission_id, payload)
            missions.update(mission_id, interrupt_id=itr["id"])
            missions.set_status(mission_id, "waiting", phase=st.next[0] if st.next else None)
            self.s.events.emit(mission_id, "interrupt.opened",
                               {"interrupt": itr, "phase": st.next[0] if st.next else None})
            return
        if not st.next:
            self.finish(mission_id, st.values.get("outcome") or outcome("infrastructure", "the mission ended without an outcome"))
            return
        log.error("mission %s paused without an interrupt at %s", mission_id, st.next)
        self.finish(mission_id, outcome("infrastructure", "the mission paused unexpectedly", retryable=True))

    def _retry_point(self, graph: Any, config: dict[str, Any]) -> dict[str, Any]:
        """Retry: continue a run that raised, or fork from the last checkpoint before a retryable stop."""
        st = graph.get_state({"configurable": config["configurable"]})
        if st.next and not st.values.get("outcome"):
            return config
        for snap in graph.get_state_history({"configurable": config["configurable"]}):
            if snap.next and not snap.values.get("outcome") and snap.next[0] != "stop":
                return {**config, "configurable": dict(snap.config["configurable"])}
        return config

    def _sync(self, mission_id: str, values: dict[str, Any]) -> None:
        if not values:
            return
        art = values.get("artifact")
        budget = values.get("budget") or {}
        fields: dict[str, Any] = {
            "plan_source": values.get("plan_source"),
            "round": int(budget.get("round", 0)),
            "outputs": [{"artifact_id": art["artifact_id"], "version": art["version"]}] if art else [],
            "inputs": values.get("inputs") or {},
        }
        if budget.get("llm_calls_limit"):
            fields["llm_calls_limit"] = int(budget["llm_calls_limit"])
        self.s.missions.update(mission_id, **fields)

    def finish(self, mission_id: str, result: dict[str, Any]) -> None:
        missions = self.s.missions
        row = missions.row(mission_id)
        if row is None or row["status"] in TERMINAL:
            return
        if row["interrupt_id"]:
            missions.close_interrupt(row["interrupt_id"], "closed")
        missions.update(mission_id, outcome=result, interrupt_id=None, pending_resume=None)
        used = missions.scratch_count(mission_id, "llm")
        self.s.events.emit(mission_id, "budget", {"llm_calls": {"used": used, "limit": row["llm_calls_limit"]},
                                                  "wall_s": {"used": round(row["wall_s_used"], 1),
                                                             "limit": row["wall_s_limit"]}})
        missions.set_status(mission_id, result["status"])

    # --- teacher-side transitions --------------------------------------------------------------
    def resume(self, mission_id: str, value: dict[str, Any]) -> None:
        self.s.missions.update(mission_id, pending_resume=dumps(value), interrupt_id=None)
        self.submit(mission_id, "resume")

    def cancel(self, mission_id: str) -> None:
        row = self.s.missions.row(mission_id)
        if row is None or row["status"] in TERMINAL:
            return
        if row["status"] == "running":
            self.s.missions.update(mission_id, cancel_requested=1)   # checked by the node wrapper
            return
        self.s.missions.update(mission_id, cancel_requested=1)
        self.finish(mission_id, outcome("cancelled", "cancelled by the teacher"))

    def expire_waiting(self) -> None:
        after = self.s.profile.missions.waiting_expires_after
        if not after:
            return
        limit = parse_duration(after)
        now = datetime.now(UTC)
        for row in self.s.missions.waiting():
            since = row["waiting_since"]
            if since and now - datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) > limit:
                self.finish(row["id"], outcome("expired", "the mission waited too long for the teacher"))


_DUR = re.compile(r"^P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def parse_duration(text: str) -> timedelta:
    """ISO 8601 durations with weeks, days, hours, minutes and seconds (years and months are not used)."""
    m = _DUR.match(text)
    if not m:
        raise ValueError(f"unsupported duration {text}")
    w, d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)
