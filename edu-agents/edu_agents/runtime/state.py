# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Mission state (runtime §4). References and small summaries only; full tool output lives in the
mission scratch table."""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

RESET = "__reset__"


def merge_by_key(old: dict[str, Any] | None, new: dict[str, Any] | None) -> dict[str, Any]:
    """Parallel ``write`` branches each add their targets. ``{"__reset__": True}`` clears first."""
    new = new or {}
    out = {} if new.get(RESET) else dict(old or {})
    out.update({k: v for k, v in new.items() if k != RESET})
    return out


def merge_unique(old: list[dict[str, Any]] | None, new: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Evidence refs, deduplicated by (material_id, version, locator)."""
    out = list(old or [])
    seen = {_ref_key(r) for r in out}
    for r in new or []:
        k = _ref_key(r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _ref_key(r: dict[str, Any]) -> tuple[Any, ...]:
    loc = r.get("locator", {})
    return (r.get("material_id"), r.get("version"), tuple(sorted((k, str(v)) for k, v in loc.items())))


def first_outcome(old: dict[str, Any] | None, new: dict[str, Any] | None) -> dict[str, Any] | None:
    """The first stop reason wins; parallel branches may report one at the same time."""
    return old if old else new


class MissionState(TypedDict, total=False):
    # --- fixed by admit ------------------------------------------------------------------------
    mission_id: str
    agent: dict[str, str]                    # id, version
    locale: str
    params: dict[str, Any]
    goal: str | None
    request_inputs: dict[str, Any]           # as sent; admit resolves them
    inputs: dict[str, list[dict[str, Any]]]  # slot -> frozen refs (material_id, version, sha256)
    limits: dict[str, Any]
    review_plan: bool

    # --- pack-owned ----------------------------------------------------------------------------
    work: dict[str, Any]

    # --- prepare -------------------------------------------------------------------------------
    needs: list[dict[str, Any]]
    answers: dict[str, Any]

    # --- plan loop -----------------------------------------------------------------------------
    turns: list[dict[str, Any]]              # planner turns; observations are scratch keys
    pending_calls: list[dict[str, Any]]
    decision: dict[str, Any] | None
    observations: Annotated[list[str], operator.add]
    evidence_pool: Annotated[list[dict[str, Any]], merge_unique]
    plan: dict[str, Any] | None
    plan_version: int
    plan_problems: list[str]
    edit_problems: list[str]                 # why the teacher's last edit of the draft was not accepted
    plan_source: str | None                  # llm | scripted | scripted_fallback
    fallback: str | None                     # why the LLM planner was abandoned

    # --- write and check -----------------------------------------------------------------------
    work_request: dict[str, Any] | None
    work_items: list[dict[str, Any]]
    results: Annotated[dict[str, Any], merge_by_key]
    write_problems: Annotated[dict[str, Any], merge_by_key]
    candidate: dict[str, Any] | None
    critique: dict[str, Any] | None
    warnings: list[str]
    step_msgs: Annotated[dict[str, Any], merge_by_key]   # text -> {code, values}: warnings and problems shown later

    # --- review --------------------------------------------------------------------------------
    artifact: dict[str, Any] | None          # artifact_id, version, sha256
    review: dict[str, Any] | None            # last teacher action

    # --- control -------------------------------------------------------------------------------
    counters: dict[str, int]
    budget: dict[str, Any]                   # llm_calls_limit, round
    route: str | None                        # the node's routing decision; routers read it
    degraded: bool                           # limits hit after a candidate exists: go to save_draft
    outcome: Annotated[dict[str, Any] | None, first_outcome]


COUNTERS = ("planner_turns", "invalid_outputs", "no_progress", "forced_finish", "questions", "replans",
            "rewrites", "teacher_rounds")


def initial_counters() -> dict[str, int]:
    return dict.fromkeys(COUNTERS, 0)


# outcome.code -> mission status (contracts §2.3)
OUTCOME_STATUS = {
    "completed": "succeeded",
    "import_failed": "failed", "input_missing": "failed", "abstained": "failed", "planner_exhausted": "failed",
    "planner_invalid_output": "failed", "planner_no_progress": "failed", "plan_invalid": "failed",
    "budget_exhausted": "failed", "timeout": "failed", "infrastructure": "failed",
    "rejected": "cancelled", "cancelled": "cancelled", "expired": "cancelled",
}


def outcome(code: str, message: str = "", retryable: bool = False) -> dict[str, Any]:
    return {"status": OUTCOME_STATUS[code], "code": code, "message": message, "retryable": retryable}
