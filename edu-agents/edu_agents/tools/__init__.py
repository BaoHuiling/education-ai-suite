# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Tool contract (contracts §4): declaration, result, and the context a tool runs with."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from ..models import EvidenceRef, Material, MaterialRef

if TYPE_CHECKING:
    from ..llm import ChatRequest, ChatResult

SideEffect = Literal["read", "compute", "model", "write", "external"]


@dataclass(frozen=True)
class Cost:
    llm_calls: int = 0
    seconds: float = 1.0


@dataclass
class ToolError:
    code: str
    retryable: bool = False
    message: str = ""


@dataclass
class ToolResult:
    ok: bool
    summary: str
    observation: str
    data: dict[str, Any] = field(default_factory=dict)
    refs: list[EvidenceRef] = field(default_factory=list)
    error: ToolError | None = None
    progress: bool = True

    def public(self) -> dict[str, Any]:
        return {"ok": self.ok, "summary": self.summary, "observation": self.observation, "data": self.data,
                "refs": [r.model_dump(mode="json") for r in self.refs],
                "error": None if self.error is None else self.error.__dict__, "progress": self.progress}

    @classmethod
    def from_public(cls, d: dict[str, Any]) -> ToolResult:
        err = d.get("error")
        return cls(ok=d["ok"], summary=d["summary"], observation=d["observation"], data=d.get("data", {}),
                   refs=[EvidenceRef.model_validate(r) for r in d.get("refs", [])],
                   error=ToolError(**err) if err else None, progress=d.get("progress", True))


def failed(code: str, message: str, retryable: bool = False) -> ToolResult:
    """A tool failure the model can react to (shown as the observation)."""
    return ToolResult(ok=False, summary=f"failed: {code}", observation=f"ERROR {code}: {message}",
                      error=ToolError(code, retryable, message))


class ReadOnlyStore:
    """The material store as tools see it: read methods only. Saving is the runtime's job (save_draft)."""

    def __init__(self, store: Any):
        self._store = store

    def get(self, ref: MaterialRef | str) -> Material:
        return self._store.get(ref)

    def versions(self, material_id: str) -> list[int]:
        return self._store.versions(material_id)

    def query(self, type: str | None = None, **kw: Any) -> Any:  # noqa: A002 - mirrors the store
        return self._store.query(type, **kw)

    def find_by_source(self, kind: str, ref: str) -> Material | None:
        return self._store.find_by_source(kind, ref)

    def read_file(self, ref: MaterialRef, role: str) -> bytes:
        return self._store.read_file(ref, role)

    def read_derived(self, ref: MaterialRef, name: str) -> Any:
        return self._store.read_derived(ref, name)


class ToolContext:
    """What a tool can reach: the mission's inputs, read access to the store, and the role LLMs."""

    def __init__(self, *, mission_id: str, locale: str, params: dict[str, Any],
                 inputs: dict[str, list[MaterialRef]], store: Any, llm: Callable[[str, ChatRequest], ChatResult],
                 prompt: Callable[[str], str], capabilities: Callable[[str], Any], retrieval: Any = None):
        self.mission_id = mission_id
        self.locale = locale
        self.params = params
        self.inputs = inputs
        self.store = store
        self.retrieval = retrieval          # ReadOnlyRetrieval: search and read chunks
        self._llm = llm
        self.prompt = prompt
        self.capabilities = capabilities

    def chat(self, role: str, req: ChatRequest) -> ChatResult:
        return self._llm(role, req)

    def materials(self, type_id: str) -> list[Material]:
        out = []
        for refs in self.inputs.values():
            for ref in refs:
                m = self.store.get(ref)
                if m.type == type_id:
                    out.append(m)
        return out

    def first(self, type_id: str) -> Material | None:
        found = self.materials(type_id)
        return found[0] if found else None

    def handles(self) -> dict[str, MaterialRef]:
        """The mission's inputs by the names the model uses: ``<input>#<n>``, e.g. ``bank#2`` (from 1)."""
        return {f"{name}#{n}": ref for name, refs in self.inputs.items() for n, ref in enumerate(refs, 1)}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    version: str
    description: str
    label: dict[str, str]
    args: type[BaseModel]
    result: type[BaseModel] | None
    side_effect: SideEffect
    cost: Cost
    run: Callable[[ToolContext, Any], ToolResult]
    needs_types: tuple[str, ...] = ()
    reads_pii: bool = False
    idempotent: bool = True
    timeout_s: float = 30
    max_observation: int = 2000
    available: Callable[[ToolContext], str | None] = lambda ctx: None
    precondition: Callable[[ToolContext, Any], str | None] = lambda ctx, a: None
    display: Callable[[Any], str] = lambda a: ""

    def openai(self) -> dict[str, Any]:
        schema = self.args.model_json_schema()
        schema.pop("title", None)
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": schema}}
