# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Pack test kit (contracts §12). Every pack runs it on its own; the #104 team runs the same kit.

``validate_pack`` does the static checks: manifest schema, tools exist, schemas compile, prompts
exist for each declared locale, hooks import. ``DryRun`` runs real missions on a throwaway
``data_root`` with the mock LLM and fixture materials, through the real HTTP API.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any

from .config import REPO_ROOT, GeoProfile, Settings
from .packs import load_pack
from .tools.builtin import builtin_tools
from .types_registry import TypeRegistry

FIXTURE_SESSIONS = REPO_ROOT / "tests" / "fixtures" / "sc_sessions"
SETTLED = ("waiting", "succeeded", "failed", "cancelled")


def validate_pack(pack_dir: Path, types_dir: Path | None = None) -> list[str]:
    """Static checks. Returns the problems; an empty list means the pack is valid."""
    types = TypeRegistry.load(types_dir or REPO_ROOT / "types", enabled=None)
    pack = load_pack(Path(pack_dir), tools=builtin_tools(), types=types)
    problems = list(pack.problems)
    if pack.manifest is not None and pack.valid:
        for locale in pack.manifest.locales:
            for name in pack.required_prompts():
                if not pack.prompt(name, locale).strip():
                    problems.append(f"prompt {locale}/{name}.md is empty")
    return problems


class DryRun:
    """A backend with the mock LLM on a temporary data_root. Use as a context manager."""

    def __init__(self, *, behaviour: dict[str, Any] | None = None, native_tools: bool = True,
                 profile: GeoProfile | None = None, sessions_dir: Path = FIXTURE_SESSIONS,
                 data_root: Path | None = None, **settings: Any):
        self._tmp = None if data_root else tempfile.TemporaryDirectory(prefix="edu-agents-")
        self.data_root = data_root or Path(self._tmp.name)
        self.settings = Settings(
            data_root=self.data_root,
            llm_profiles={"default": {"provider": "mock", "native_tools": native_tools, "behaviour": behaviour or {}}},
            session_sources=[{"kind": "sc_local_dir", "root": str(sessions_dir)}], **settings)
        self.profile = profile or GeoProfile(api_version=1, id="test")

    def __enter__(self) -> DryRun:
        from fastapi.testclient import TestClient

        from .api import create_app
        from .services import Services
        self.services = Services(self.settings, self.profile)
        self.client = TestClient(create_app(self.services))
        self.client.__enter__()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.client.__exit__(*exc)
        if self._tmp is not None:
            self._tmp.cleanup()

    @property
    def mock(self) -> Any:
        return self.services.providers["default"].inner

    # --- API helpers ---------------------------------------------------------------------------
    def api(self, method: str, path: str, **kw: Any) -> Any:
        return self.client.request(method, f"/api/v1{path}", **kw)

    def start(self, agent: str, inputs: dict[str, Any], params: dict[str, Any] | None = None,
              locale: str = "zh-CN", **extra: Any) -> dict[str, Any]:
        r = self.api("POST", "/missions", json={"agent": agent, "inputs": inputs, "params": params or {},
                                                "locale": locale, **extra})
        assert r.status_code == 202, r.text
        return r.json()

    def wait(self, mission_id: str, timeout: float = 30) -> dict[str, Any]:
        """Wait until the mission is waiting for the teacher or has ended."""
        deadline = time.monotonic() + timeout
        while True:
            self.services.runner.wait_idle(timeout=max(0.1, deadline - time.monotonic()))
            m = self.api("GET", f"/missions/{mission_id}").json()
            if m["status"] in SETTLED:
                return m
            if time.monotonic() > deadline:
                raise TimeoutError(f"mission {mission_id} is still {m['status']}")
            time.sleep(0.05)

    def resume(self, mission: dict[str, Any], action: str, payload: dict[str, Any] | None = None,
               **extra: Any) -> Any:
        itr = mission["interrupt"]
        body = {"interrupt_id": itr["id"], "action": action, **extra}
        if payload is not None:
            body["payload"] = payload
        if action == "approve" and itr["kind"] == "output_review" and "artifact_version" not in extra:
            body["artifact_version"] = itr["artifact"]["version"]
        return self.api("POST", f"/missions/{mission['id']}/resume", json=body)

    def run_to_end(self, mission: dict[str, Any], answers: dict[str, Any] | None = None) -> dict[str, Any]:
        """Approve every review and answer input requests from ``answers``, until the mission ends."""
        m = self.wait(mission["id"])
        for _ in range(20):
            if m["status"] != "waiting":
                return m
            kind = m["interrupt"]["kind"]
            if kind == "input_request":
                r = self.resume(m, "answer", answers or {})
            else:
                r = self.resume(m, "approve")
            assert r.status_code == 202, r.text
            m = self.wait(m["id"])
        raise AssertionError("mission did not finish")
