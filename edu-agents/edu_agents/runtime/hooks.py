# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""``AgentHooks`` (contracts §5.2): the agent-specific bodies of the template's nodes.

The pack decides *what*: what a valid plan is, how to write one item. The runtime decides *what
happens next*: which edge, how many retries, when to stop. ``DefaultHooks`` implements every hook,
so a scripted pack overrides only a few.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from .types import (
    ArtifactDraft,
    Candidate,
    Critique,
    MissionRequest,
    Need,
    Start,
    WorkItem,
    WorkRequest,
    WorkResult,
)

if TYPE_CHECKING:
    from ..models import Material
    from .context import Ctx


class AgentHooks(Protocol):
    def intake(self, req: MissionRequest, ctx: Ctx) -> Start: ...
    def ensure(self, ctx: Ctx) -> list[Need]: ...
    def brief(self, ctx: Ctx) -> str: ...
    def planner_max_tokens(self, ctx: Ctx) -> int: ...
    def planner_schema(self, schema: dict[str, Any], ctx: Ctx) -> dict[str, Any]: ...
    def scripted_plan(self, ctx: Ctx) -> dict[str, Any]: ...
    def normalize_plan(self, plan: dict[str, Any], ctx: Ctx) -> tuple[dict[str, Any], list[str]]: ...
    def accept(self, plan: dict[str, Any], ctx: Ctx) -> list[str]: ...
    def cited(self, plan: dict[str, Any]) -> list[str]: ...
    def describe_plan(self, plan: dict[str, Any], ctx: Ctx) -> list[str]: ...
    def estimate_write_calls(self, plan: dict[str, Any] | None, ctx: Ctx) -> int: ...
    def work_items(self, plan: dict[str, Any], req: WorkRequest, ctx: Ctx) -> list[WorkItem]: ...
    def write(self, item: WorkItem, ctx: Ctx) -> WorkResult: ...
    def merge(self, results: dict[str, dict[str, Any]], ctx: Ctx) -> Candidate: ...
    def validate(self, cand: Candidate, ctx: Ctx) -> Critique: ...
    def critique(self, cand: Candidate, ctx: Ctx) -> Critique: ...
    def artifact(self, cand: Candidate, ctx: Ctx) -> ArtifactDraft: ...
    def edited(self, content: dict[str, Any], previous: Candidate, ctx: Ctx) -> Candidate: ...
    def finalize(self, artifact: Material, ctx: Ctx) -> None: ...


class DefaultHooks:
    """Defaults for every hook. A pack subclasses this and overrides what it needs."""

    def intake(self, req: MissionRequest, ctx: Ctx) -> Start:
        return Start(work={}, goal=req.goal)

    def ensure(self, ctx: Ctx) -> list[Need]:
        return []

    def brief(self, ctx: Ctx) -> str:
        import json
        return f"params: {json.dumps(ctx.params, ensure_ascii=False)}\ngoal: {ctx.goal or '-'}"

    def planner_max_tokens(self, ctx: Ctx) -> int:
        """The planner's reply limit for this mission: ``roles.planner.max_tokens``."""
        return ctx.manifest.role("planner").max_tokens

    def planner_schema(self, schema: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        """The plan schema offered to the planner as ``finish_plan``'s parameters: the pack's plan schema."""
        return schema

    def scripted_plan(self, ctx: Ctx) -> dict[str, Any]:
        """Run the manifest's ``scripted_steps`` with no arguments and return their data."""
        return {"steps": {step: ctx.call_tool(step, {}).data for step in ctx.scripted_steps}}

    def normalize_plan(self, plan: dict[str, Any], ctx: Ctx) -> tuple[dict[str, Any], list[str]]:
        """Fix what code can fix in a plan the model submitted, before it is checked; return the plan and one
        step-log line per change. Not applied to a teacher's own edit."""
        return plan, []

    def accept(self, plan: dict[str, Any], ctx: Ctx) -> list[str]:
        return []

    def cited(self, plan: dict[str, Any]) -> list[str]:
        """Evidence IDs the plan cites: every string under an ``evidence`` key. The runtime checks them
        against the evidence pool (runtime §3)."""
        out: list[str] = []

        def walk(v: Any) -> None:
            if isinstance(v, dict):
                for k, x in v.items():
                    if k == "evidence" and isinstance(x, list):
                        out.extend(str(e) for e in x if isinstance(e, str | int))
                    else:
                        walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)

        walk(plan)
        return out

    def describe_plan(self, plan: dict[str, Any], ctx: Ctx) -> list[str]:
        """One line per part of the plan for the step log. IDs, types and counts only: no class text and
        no text the model wrote (it can echo a student's words)."""
        slots = plan.get("slots")
        if isinstance(slots, list):
            return [f"{s.get('id')}: {s.get('type', '')} {s.get('difficulty', '')}, "
                    f"{len(s.get('evidence') or [])} citations".replace("  ", " ") for s in slots if isinstance(s, dict)]
        return [f"plan with {len(plan)} parts"]

    def estimate_write_calls(self, plan: dict[str, Any] | None, ctx: Ctx) -> int:
        return 1

    def work_items(self, plan: dict[str, Any], req: WorkRequest, ctx: Ctx) -> list[WorkItem]:
        return [WorkItem(id="w1", targets=req.targets or ["main"], payload={"feedback": req.feedback})]

    def write(self, item: WorkItem, ctx: Ctx) -> WorkResult:
        return WorkResult(item_id=item.id, outputs={t: {} for t in item.targets})

    def merge(self, results: dict[str, dict[str, Any]], ctx: Ctx) -> Candidate:
        return Candidate(content={"results": results}, targets=sorted(results))

    def validate(self, cand: Candidate, ctx: Ctx) -> Critique:
        return Critique()

    def critique(self, cand: Candidate, ctx: Ctx) -> Critique:
        return Critique()

    def artifact(self, cand: Candidate, ctx: Ctx) -> ArtifactDraft:
        output_type = ctx.output_types[0]
        return ArtifactDraft(type=output_type, title=ctx.agent_title(), content=cand.content, evidence=cand.evidence)

    def edited(self, content: dict[str, Any], previous: Candidate, ctx: Ctx) -> Candidate:
        """The teacher edited the draft's content directly. Return the new candidate, or raise
        ``InvalidEdit(problems)`` to refuse it. The default keeps the targets and the evidence."""
        return Candidate(content=content, targets=previous.targets, evidence=previous.evidence)

    def finalize(self, artifact: Material, ctx: Ctx) -> None:
        return None
