# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Backend settings and the geo profile (contracts §9).

Settings say where things are and how to reach Smart Classroom. They come from a YAML file
(``EDU_AGENTS_CONFIG``) and environment variables. The variables can also be put in ``edu-agents/.env``
(see ``.env.example``); a variable set in the environment wins over the file. The geo profile, ``data_root/profile.yaml``,
says which packs are enabled and the privacy rules. An invalid profile stops the backend: privacy
settings are never guessed.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCALES = ("zh-CN", "en-US")
_DURATION = re.compile(r"^P(?!$)(\d+Y)?(\d+M)?(\d+W)?(\d+D)?(T(?=\d)(\d+H)?(\d+M)?(\d+S)?)?$")


ENV_FILE = REPO_ROOT / ".env"


def read_env_file(path: Path | None) -> dict[str, str]:
    """``KEY=VALUE`` lines of a .env file. Blank lines and ``#`` comments are skipped; values may be quoted."""
    if path is None or not path.is_file():
        return {}
    out = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key.strip()] = value
    return out


def default_data_root() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "edu-agents" / "data"
    return Path("/var/lib/edu-agents")


class LLMProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["mock", "sc_openai"] = "sc_openai"
    base_url: str = "http://127.0.0.1:8000/v1"
    timeout_s: float = 300                    # one call: SC's queue wait + prefill + up to ~1500 tokens at ~13 tok/s
    native_tools: bool | None = None          # None: probe at startup
    structured_output: bool = False
    max_context_tokens: int = 32768
    max_concurrency: int = 1
    model: str = ""
    behaviour: dict[str, Any] = Field(default_factory=dict)   # mock provider only, for tests and demos


class SessionSourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["sc_local_dir"] = "sc_local_dir"
    name: str = "sc_local_dir"
    root: str | None = None                    # <project.location>/<project.name>; found from SC's settings if absent
    sc_home: str | None = None                 # SC's directory (where its runtime_config.yaml is), to find root
    sc_url: str = "http://127.0.0.1:8000"      # used only to build source refs


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data_root: Path = Field(default_factory=default_data_root)
    packs_dir: Path = REPO_ROOT / "packs"
    types_dir: Path = REPO_ROOT / "types"
    locales_dir: Path = REPO_ROOT / "locales"
    llm_profiles: dict[str, LLMProfile] = Field(default_factory=lambda: {"default": LLMProfile()})
    session_sources: list[SessionSourceConfig] = Field(default_factory=list)
    runner_slots: int = Field(default=1, ge=1)
    host: str = "127.0.0.1"
    port: int = 8100
    auth_token: str | None = None              # school-server mode; None = single local user

    @classmethod
    def load(cls, path: str | os.PathLike[str] | None = None, *, env_file: Path | None = ENV_FILE,
             **overrides: Any) -> Settings:
        env = {**read_env_file(env_file), **os.environ}
        data: dict[str, Any] = {}
        path = path or env.get("EDU_AGENTS_CONFIG")
        if path:
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            if "llm" in data:
                data["llm_profiles"] = data.pop("llm").get("profiles", {})
        data.setdefault("session_sources", [{"kind": "sc_local_dir"}])   # SC on this machine, found automatically
        if env.get("EDU_AGENTS_DATA_ROOT"):
            data["data_root"] = env["EDU_AGENTS_DATA_ROOT"]
        if env.get("EDU_AGENTS_TOKEN"):
            data["auth_token"] = env["EDU_AGENTS_TOKEN"]
        data.update(overrides)
        if env.get("EDU_AGENTS_SC_HOME"):   # e.g. a developer's SC source checkout; beats the automatic search
            data["session_sources"] = [
                {**s, "sc_home": env["EDU_AGENTS_SC_HOME"]}
                if isinstance(s, dict) and s.get("kind", "sc_local_dir") == "sc_local_dir"
                and not s.get("root") and not s.get("sc_home") else s
                for s in data["session_sources"]]
        return cls.model_validate(data)


# --- geo profile ---------------------------------------------------------------------------------

class Privacy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pii_types_allowed: list[str] = Field(default_factory=lambda: ["sc.session"])
    external_tools: Literal["on", "off"] = "off"
    retention_default: str | None = None

    @field_validator("external_tools", mode="before")
    @classmethod
    def _yaml_bool(cls, v: Any) -> Any:
        # YAML 1.1 reads bare on/off as booleans
        return {True: "on", False: "off"}.get(v, v) if isinstance(v, bool) else v

    @field_validator("retention_default")
    @classmethod
    def _duration(cls, v: str | None) -> str | None:
        if v is not None and not _DURATION.match(v):
            raise ValueError("must be an ISO 8601 duration such as P180D")
        return v


class Missions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    waiting_expires_after: str | None = None

    @field_validator("waiting_expires_after")
    @classmethod
    def _duration(cls, v: str | None) -> str | None:
        if v is not None and not _DURATION.match(v):
            raise ValueError("must be an ISO 8601 duration or null")
        return v


class UiOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sc_entry: bool = False


class GeoProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_version: Literal[1]
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    default_locale: Literal["zh-CN", "en-US"] | None = None
    locales: list[Literal["zh-CN", "en-US"]] = Field(default_factory=lambda: list(LOCALES))
    agents: list[str] | None = None            # None: all built-in agent packs
    type_packs: list[str] = Field(default_factory=lambda: ["core", "sc"])
    locale_packs: list[str] = Field(default_factory=list)
    privacy: Privacy = Field(default_factory=Privacy)
    missions: Missions = Field(default_factory=Missions)
    ui: UiOptions = Field(default_factory=UiOptions)

    @model_validator(mode="after")
    def _default_locale(self) -> GeoProfile:
        if not self.locales:
            raise ValueError("locales must not be empty")
        if self.default_locale is None:
            self.default_locale = self.locales[0]
        elif self.default_locale not in self.locales:
            raise ValueError("default_locale must be one of locales")
        return self


class ProfileError(Exception):
    """The profile file exists but is invalid. The backend must not start."""


def load_profile(data_root: Path) -> tuple[GeoProfile, list[str]]:
    """Return the profile and warnings. Missing file: defaults with ``id: default``."""
    path = data_root / "profile.yaml"
    if not path.exists():
        msg = f"{path} not found; using the default geo profile"
        log.warning(msg)
        return GeoProfile(api_version=1, id="default"), [msg]
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        return GeoProfile.model_validate(raw), []
    except (yaml.YAMLError, ValidationError) as exc:
        raise ProfileError(f"invalid geo profile {path}: {exc}") from exc
