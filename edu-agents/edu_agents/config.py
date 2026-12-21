# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Backend settings and the geo profile (contracts §9).

Settings say where things are and where Smart Classroom answers. They come from one YAML file,
``--config``, by default ``config/dev.yaml``; ``config/`` also has ``sc-app.yaml`` (the Smart Classroom
app starts edu-agents with it) and ``dev-mock.yaml``. Relative paths in a file start at the edu-agents
folder, wherever edu-agents is started from. The geo profile, ``data_root/profile.yaml``,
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


SC_LOCAL_URL = "http://127.0.0.1:8000"     # SC on this machine always listens here
DEFAULT_CONFIG = REPO_ROOT / "config" / "dev.yaml"


def _in_repo(value: Any) -> str:
    """A path from a settings file: ``%VAR%`` / ``$VAR`` expanded, relative to the edu-agents folder."""
    p = Path(os.path.expandvars(str(value)))
    return str(p) if p.is_absolute() else os.path.normpath(REPO_ROOT / p)


def default_data_root() -> Path:
    # Smart Classroom passes --data-root (a folder in its user data) when it starts edu-agents.
    if sys.platform == "win32":
        return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "edu-agents" / "data"
    return Path("/var/lib/edu-agents")


class LLMProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["mock", "sc_openai"] = "sc_openai"
    base_url: str | None = None               # sc_openai: None = `{sc_url}/v1`, Smart Classroom's model
    timeout_s: float = 300                    # one call: SC's queue wait + prefill + up to ~1500 tokens at ~13 tok/s
    native_tools: bool | None = None          # None: probe at startup
    structured_output: bool = False
    max_context_tokens: int = 32768
    max_concurrency: int = 1
    model: str = ""
    behaviour: dict[str, Any] = Field(default_factory=dict)   # mock provider only, for tests and demos


class SessionSourceConfig(BaseModel):
    """``sc_http`` reads SC's sessions API; ``sc_local_dir`` reads a folder of sessions laid out like
    SC's, given by hand (test fixtures, the mock setup)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["sc_http", "sc_local_dir"] = "sc_http"
    name: str = ""                             # defaults to the kind
    root: str | None = None                    # sc_local_dir: the session folder (required)
    sc_url: str | None = None                  # sc_http: SC's API; None = `sc_url`. Both: the host in source refs
    timeout_s: float = Field(default=30.0, gt=0)   # sc_http: per request

    @model_validator(mode="after")
    def _check(self) -> SessionSourceConfig:
        if (self.kind == "sc_local_dir") != bool(self.root):
            raise ValueError("root is the session folder of sc_local_dir: required there, not allowed elsewhere")
        self.name = self.name or self.kind
        return self


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data_root: Path = Field(default_factory=default_data_root)
    packs_dir: Path = REPO_ROOT / "packs"
    types_dir: Path = REPO_ROOT / "types"
    locales_dir: Path = REPO_ROOT / "locales"
    ui_dir: Path | None = REPO_ROOT / "ui" / "dist"     # the reference UI build, served at /; None = API only
    # Smart Classroom's address. Its model (/v1) writes the drafts and its sessions API gives the classes.
    sc_url: str = SC_LOCAL_URL
    llm_profiles: dict[str, LLMProfile] = Field(default_factory=lambda: {"default": LLMProfile()})
    session_sources: list[SessionSourceConfig] | None = None   # None: SC's sessions API at `sc_url`
    # SC's content_search for semantic search (Windows SC: http://127.0.0.1:9011; Linux SC: the app at
    # sc_url, which passes it on). None: keyword search only.
    content_search_url: str | None = None
    runner_slots: int = Field(default=1, ge=1)
    host: str = "127.0.0.1"
    port: int = 8100
    auth_token: str | None = None              # school-server mode; None = single local user

    @field_validator("data_root", mode="before")
    @classmethod
    def _expand(cls, v: Any) -> Any:
        """``%LOCALAPPDATA%`` / ``$HOME`` in a settings file name the user's own folders."""
        return os.path.expandvars(str(v)) if isinstance(v, (str, os.PathLike)) else v

    @model_validator(mode="after")
    def _follow_sc_url(self) -> Settings:
        """What was left out goes to the SC at ``sc_url``: the model and the sessions."""
        self.sc_url = self.sc_url.rstrip("/")
        for p in self.llm_profiles.values():
            if p.provider == "sc_openai" and p.base_url is None:
                p.base_url = f"{self.sc_url}/v1"
        if self.session_sources is None:
            self.session_sources = [SessionSourceConfig()]
        for s in self.session_sources:
            s.sc_url = s.sc_url or self.sc_url
        return self

    @classmethod
    def load(cls, path: str | os.PathLike[str] | None = None, **overrides: Any) -> Settings:
        """Settings from ``path`` (default ``config/dev.yaml``); ``overrides`` come from the command line."""
        data = yaml.safe_load(Path(path or DEFAULT_CONFIG).read_text(encoding="utf-8")) or {}
        if "llm" in data:
            data["llm_profiles"] = data.pop("llm").get("profiles", {})
        if data.get("data_root"):
            data["data_root"] = _in_repo(data["data_root"])
        for s in data.get("session_sources") or []:
            if isinstance(s, dict) and s.get("root"):
                s["root"] = _in_repo(s["root"])
        data.update(overrides)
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
