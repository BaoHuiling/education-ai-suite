# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Agent packs (contracts §5): manifest, validation and discovery of the built-in packs.

M1 loads only the packs in the repository's ``packs/`` directory. A pack that fails validation is
listed with ``available: false`` and the reason; it never breaks the other packs.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import jsonschema
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import PackError
from .loading import load_package, package_name, resolve
from .runtime.hooks import DefaultHooks
from .tools import ToolSpec
from .types_registry import TypeRegistry

log = logging.getLogger(__name__)

PACK_PACKAGE_PREFIX = "edu_agents_"
CORE_PROMPTS = Path(__file__).parent / "prompts"   # defaults for core tools, e.g. item_writer
Locale = Literal["zh-CN", "en-US"]


STRICT = ConfigDict(extra="forbid", use_attribute_docstrings=True)   # field docstrings -> schema descriptions


class InputSlot(BaseModel):
    """One input the teacher gives the agent, e.g. a class session."""

    model_config = STRICT
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    """Slot name used in POST /missions "inputs", e.g. "session"."""
    type: str
    """Material type of the input, e.g. "sc.session" or "core.item". It must be installed (types/)."""
    required: bool = False
    """The mission cannot start without it."""
    multiple: bool = False
    """The slot takes a list of materials."""
    select: Literal["picker", "query", "from_geo"] = "picker"
    """How the UI fills it: the teacher picks, the agent queries the store, or the geo profile provides it."""


class PlannerCfg(BaseModel):
    """Who makes the plan."""

    model_config = STRICT
    kind: Literal["llm", "scripted"]
    """llm: the LLM planner reads tools and submits a plan (nodes planner, tools, ask_teacher).
    scripted: the pack's scripted_plan hook makes it with fixed tool calls (node scripted_plan)."""
    fallback: Literal["scripted", "none"] = "none"
    """For kind llm: "scripted" uses scripted_plan when the LLM planner fails; "none" stops the mission."""
    scripted_steps: list[str] = Field(default_factory=list)
    """Tools scripted_plan may call (an allowlist; the hook chooses the arguments). Each must be in tools."""


class RoleCfg(BaseModel):
    """Model settings for one role."""

    model_config = STRICT
    profile: str = "default"
    """LLM profile name from the backend settings (llm.profiles)."""
    temperature: float | None = None
    """Sampling temperature; empty = the provider's default."""
    enable_thinking: bool | None = None
    """Ask the model to think first, if it supports it; empty = the provider's default."""
    max_tokens: int = 1024
    """Default reply length limit for this role."""


class Budget(BaseModel):
    """What the first round of a mission may spend. Each teacher round tops the call budget up."""

    model_config = STRICT
    llm_calls: int = Field(default=16, ge=1, le=200)
    """LLM calls for the first round: planner + writes + critic."""
    wall_s: float = Field(default=600, gt=0)
    """Running time in seconds of the first round. Waiting for the teacher does not count."""


class Limits(BaseModel):
    """Runtime limits (runtime §7.2). Missing keys take these defaults."""

    model_config = STRICT
    max_turns: int = Field(default=8, ge=1, le=50)
    """LLM planner turns per plan."""
    max_invalid_outputs: int = Field(default=2, ge=1)
    """Planner replies that are not a valid decision, before the fallback."""
    max_no_progress: int = Field(default=2, ge=1)
    """Planner turns whose tool calls returned nothing new, before a forced finish."""
    max_questions: int = Field(default=1, ge=0)
    """ask_teacher questions per mission."""
    max_replans: int = Field(default=1, ge=0)
    """Times check_plan or the critic may send the plan back to the LLM planner."""
    max_rewrites: int = Field(default=2, ge=0)
    """Automatic rewrites of the items that validate or the critic flagged."""
    teacher_rounds: int = Field(default=5, ge=0)
    """revise / regenerate / redirect rounds. After them the teacher can still edit, approve or reject."""
    round_wall_s: float = Field(default=300, gt=0)
    """Running time in seconds of each teacher round."""
    recursion_limit: int = Field(default=200, ge=25)
    """LangGraph step limit per run: a safety net, not a budget."""


class ReviewCfg(BaseModel):
    """Teacher review steps."""

    model_config = STRICT
    plan_review: Literal["off", "optional", "required"] = "off"
    """Stop for the teacher to approve, edit, redirect or reject the plan. "optional": only when the
    request sets review_plan: true."""
    output_review: Literal["required"] = "required"
    """The teacher always reviews the draft: approve, edit, revise, regenerate, redirect or reject."""


class OutputCfg(BaseModel):
    """One output of the agent."""

    model_config = STRICT
    type: str
    """Material type of the draft, e.g. "core.assessment". It must be installed (types/)."""
    exports: list[str] = Field(default_factory=list)
    """Export formats. "json" is built in; others need an exporter in the pack's exporters.py."""


class Manifest(BaseModel):
    """manifest.yaml of an agent pack (contracts §5.1). Guide: docs/adding-a-agent-pack.md."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True, title="edu-agents pack manifest")
    api_version: Literal[1]
    """Version of this manifest format."""
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    """Pack id; must equal the directory name. The pack's Python package is edu_agents_<id>."""
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    """Pack version (x.y.z). Recorded on every draft the pack makes."""
    title: dict[Locale, str]
    """Name shown to teachers, per locale."""
    description: dict[Locale, str] = Field(default_factory=dict)
    """One-line description shown to teachers, per locale."""
    mode: Literal["mission", "conversation", "triggered"] = "mission"
    """Which runtime template runs the pack. Only "mission" runs in this build."""
    inputs: list[InputSlot] = Field(default_factory=list)
    """Materials the agent takes."""
    params_schema: str | None = None
    """Path in the pack of the JSON Schema for the mission params, e.g. schemas/params.json. The UI builds
    the start form from it."""
    plan_schema: str | None = None
    """Path in the pack of the JSON Schema every plan must match (checked by check_plan)."""
    tools: list[str] = Field(default_factory=list)
    """Tools the agent may use: core tools, or the pack's own from tools.py (named <id>_...)."""
    planner: PlannerCfg = Field(default_factory=lambda: PlannerCfg(kind="scripted"))
    """Who makes the plan."""
    writes: bool = True
    """true: dispatch + write run the pack's work items. false: collect builds the draft from tool results."""
    critic: Literal["llm", "code", "off"] = "code"
    """llm: validate, then the pack's critique hook (an LLM check). code: validate only. off: no check."""
    roles: dict[Literal["planner", "writer", "critic"], RoleCfg] = Field(default_factory=dict)
    """Model settings per role."""
    budget: Budget = Field(default_factory=Budget)
    """LLM calls and running time of the first round."""
    limits: Limits = Field(default_factory=Limits)
    """Loop limits; missing keys take the defaults."""
    review: ReviewCfg = Field(default_factory=ReviewCfg)
    """Teacher review steps."""
    outputs: list[OutputCfg] = Field(default_factory=list)
    """What the agent produces. A mission pack declares at least one."""
    hooks: str | None = None
    """module:Class of the pack's hooks, e.g. edu_agents_<id>.hooks:MyHooks. Empty: DefaultHooks."""
    locales: list[Locale] = Field(min_length=1)
    """Languages the pack supports; prompts/<locale>/ must exist for each."""
    prompts: str = "prompts/"
    """Directory in the pack with one folder per locale."""
    privacy: dict[str, bool] = Field(default_factory=dict)
    """Privacy declarations, e.g. reads_pii: true when the agent reads student data."""
    memory: dict[str, Any] | None = None
    """conversation mode only (validated, not run in this build)."""
    triggers: list[dict[str, Any]] | None = None
    """triggered mode only (validated, not run in this build)."""
    schedule: str | None = None
    """triggered mode only (validated, not run in this build)."""

    @model_validator(mode="after")
    def _consistent(self) -> Manifest:
        names = [i.name for i in self.inputs]
        if len(names) != len(set(names)):
            raise ValueError("input slot names must be unique")
        if self.planner.fallback == "scripted" and self.planner.kind != "llm":
            raise ValueError("planner.fallback applies only to an llm planner")
        if (self.planner.kind == "scripted" or self.planner.fallback == "scripted") and not self.planner.scripted_steps:
            raise ValueError("a scripted planner or fallback needs scripted_steps")
        unknown = [s for s in self.planner.scripted_steps if s not in self.tools]
        if unknown:
            raise ValueError(f"scripted_steps not in tools: {unknown}")
        if self.mode == "mission" and not self.outputs:
            raise ValueError("a mission pack declares at least one output")
        return self

    def role(self, name: str) -> RoleCfg:
        return self.roles.get(name, RoleCfg())  # type: ignore[call-overload]


Exporter = Callable[[dict[str, Any], dict[str, Any], str], tuple[bytes, str, str]]


@dataclass
class Pack:
    id: str
    directory: Path
    manifest: Manifest | None = None
    hooks: Any = None
    params_schema: dict[str, Any] = field(default_factory=lambda: {"type": "object"})
    plan_schema: dict[str, Any] = field(default_factory=lambda: {"type": "object"})
    exporters: dict[str, Exporter] = field(default_factory=dict)
    tools: dict[str, ToolSpec] = field(default_factory=dict)  # the pack's own tools, from tools.py
    problems: list[str] = field(default_factory=list)       # validation failures: pack unusable
    locale_dirs: list[Path] = field(default_factory=list)   # locale pack overrides, highest priority first

    @property
    def valid(self) -> bool:
        return self.manifest is not None and not self.problems

    def prompt(self, name: str, locale: str) -> str:
        """Lookup order: locale pack override, the pack's own prompt, the core default."""
        own = self.directory / (self.manifest.prompts if self.manifest else "prompts/")
        for base in [*self.locale_dirs, own, CORE_PROMPTS]:
            path = base / locale / f"{name}.md"
            if path.exists():
                # licence header comments are for the repository, not the model
                return re.sub(r"\A(?:\s*<!--.*?-->\s*)+", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
        raise PackError(f"prompt {name} for {locale} not found in pack {self.id}")

    def required_prompts(self) -> list[str]:
        m = self.manifest
        assert m is not None
        names = []
        if m.planner.kind == "llm":
            names.append("planner")
        if m.critic == "llm":
            names.append("critic")
        return names


def load_pack(directory: Path, *, tools: dict[str, ToolSpec], types: TypeRegistry,
              locale_roots: list[Path] | None = None) -> Pack:
    """Validate one pack directory. Problems are collected, not raised (contracts §12 test kit)."""
    pack = Pack(id=directory.name, directory=directory)
    path = directory / "manifest.yaml"
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        pack.manifest = Manifest.model_validate(raw)
    except FileNotFoundError:
        pack.problems.append("manifest.yaml not found")
        return pack
    except (yaml.YAMLError, ValidationError) as exc:
        if isinstance(exc, ValidationError):
            pack.problems += [f"manifest {'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:10]]
        else:
            pack.problems.append(f"manifest is not valid YAML: {exc}")
        return pack
    m = pack.manifest
    if m.id != directory.name:
        pack.problems.append(f"manifest id {m.id} differs from the directory name {directory.name}")
    pack.id = m.id
    pack.locale_dirs = [root / m.id / "prompts" for root in (locale_roots or [])]

    for slot in m.inputs:
        if not types.has(slot.type):
            pack.problems.append(f"input {slot.name}: type {slot.type} is not installed")
    for out in m.outputs:
        if not types.has(out.type):
            pack.problems.append(f"output type {out.type} is not installed")
    for attr, rel in (("params_schema", m.params_schema), ("plan_schema", m.plan_schema)):
        if rel is None:
            continue
        try:
            schema = json.loads((directory / rel).read_text(encoding="utf-8"))
            jsonschema.Draft202012Validator.check_schema(schema)
            if attr == "plan_schema" and schema.get("type") != "object":
                raise ValueError("a plan is an object: it becomes the arguments of the planner's finish_plan")
            setattr(pack, attr, schema)
        except (OSError, ValueError, jsonschema.SchemaError) as exc:
            pack.problems.append(f"{attr} {rel}: {type(exc).__name__}: {str(exc)[:200]}")
    for locale in m.locales:
        for name in pack.required_prompts():
            if not (directory / m.prompts / locale / f"{name}.md").exists():
                pack.problems.append(f"prompt {m.prompts}{locale}/{name}.md is missing")

    pkg = package_name(PACK_PACKAGE_PREFIX, m.id)
    try:
        load_package(pkg, directory)
        hooks_cls = resolve(m.hooks, pkg) if m.hooks else DefaultHooks
        if not (isinstance(hooks_cls, type) and issubclass(hooks_cls, DefaultHooks)):
            raise PackError(f"{m.hooks} must be a subclass of DefaultHooks")
        pack.hooks = hooks_cls()
        if (directory / "exporters.py").exists():
            pack.exporters = dict(resolve(f"{pkg}.exporters:EXPORTERS", pkg))
        if (directory / "tools.py").exists():
            pack.tools, problems = _pack_tools(m.id, resolve(f"{pkg}.tools:TOOLS", pkg), tools)
            pack.problems += problems
    except PackError as exc:
        pack.problems.append(str(exc))
    except Exception as exc:  # noqa: BLE001 - a broken pack must not break the others
        pack.problems.append(f"hooks: {type(exc).__name__}: {exc}")
    for name in m.tools:
        if name not in tools and name not in pack.tools:
            pack.problems.append(f"tool {name} does not exist")
    for out in m.outputs:
        for fmt in out.exports:
            if fmt not in pack.exporters and fmt != "json":
                pack.problems.append(f"export format {fmt} has no exporter")
    return pack


PACK_TOOL_SIDE_EFFECTS = ("read", "compute", "model")


def _pack_tools(pack_id: str, specs: Any, core: dict[str, ToolSpec]) -> tuple[dict[str, ToolSpec], list[str]]:
    """Check a pack's ``TOOLS`` list. A pack tool is private to its pack, is named ``<pack id>_…`` so
    it cannot shadow a core tool, and may only read, compute or call the model: anything that writes
    or leaves the device stays in the core, behind its gates."""
    out: dict[str, ToolSpec] = {}
    problems: list[str] = []
    for spec in specs if isinstance(specs, list | tuple) else []:
        if not isinstance(spec, ToolSpec):
            problems.append(f"tools.py: {spec!r} is not a ToolSpec")
        elif not spec.name.startswith(f"{pack_id}_") or spec.name in core or spec.name in out:
            problems.append(f"tool {spec.name}: a pack tool is named {pack_id}_<name> and is unique")
        elif spec.side_effect not in PACK_TOOL_SIDE_EFFECTS:
            problems.append(f"tool {spec.name}: side effect {spec.side_effect} is reserved for core tools")
        else:
            out[spec.name] = spec
    if not isinstance(specs, list | tuple):
        problems.append("tools.py: TOOLS must be a list of ToolSpec")
    return out, problems


class PackRegistry:
    def __init__(self, packs: dict[str, Pack], disabled: list[str]):
        self.packs = packs
        self.disabled = disabled          # built-in packs not enabled by the geo profile

    @classmethod
    def load(cls, root: Path, *, enabled: list[str] | None, tools: dict[str, ToolSpec], types: TypeRegistry,
             locale_roots: list[Path] | None = None) -> PackRegistry:
        packs: dict[str, Pack] = {}
        disabled: list[str] = []
        if root.is_dir():
            for d in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
                if enabled is not None and d.name not in enabled:
                    disabled.append(d.name)
                    continue
                pack = load_pack(d, tools=tools, types=types, locale_roots=locale_roots)
                if pack.problems:
                    log.warning("pack %s is not available: %s", d.name, "; ".join(pack.problems))
                packs[pack.id] = pack
        return cls(packs, disabled)

    def get(self, agent_id: str) -> Pack:
        pack = self.packs.get(agent_id)
        if pack is None:
            raise PackError(f"agent {agent_id} is not installed or not enabled")
        return pack
