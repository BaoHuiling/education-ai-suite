# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Wires the backend together: settings, geo profile, store, retrieval, packs, providers, imports, runner."""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver

from .config import GeoProfile, Settings, load_profile
from .db import Database
from .imports import ImportLog, UploadImporter
from .llm import LLMProvider, make_provider
from .missions import EventLog, MissionRepo
from .packs import Pack, PackRegistry
from .retrieval import ContentSearch, Retrieval
from .runtime.graph import build_graph
from .sources import ScHttp, ScLocalDir, SessionImporter, SessionSource
from .store import SqliteMaterialStore
from .tools.builtin import builtin_tools
from .types_registry import TypeRegistry

log = logging.getLogger(__name__)


class Services:
    def __init__(self, settings: Settings, profile: GeoProfile | None = None):
        self.settings = settings
        root = settings.data_root
        root.mkdir(parents=True, exist_ok=True)
        warnings: list[str] = []
        if profile is None:
            profile, warnings = load_profile(root)
        self.profile = profile
        self.notices: list[str] = list(warnings)

        db_path = root / "db" / "edu-agents.sqlite"
        fresh = not db_path.exists()
        self.db = Database(db_path)
        self.types = TypeRegistry.load(settings.types_dir, enabled=profile.type_packs)
        self.notices += [f"type pack {p} is not installed" for p in profile.type_packs if p not in self.types.packs
                         and p not in self.types.errors]
        self.notices += [f"type pack {p}: {e}" for p, e in self.types.errors.items()]
        self.store = SqliteMaterialStore(self.db, root / "blobs", self.types, set(profile.privacy.pii_types_allowed))
        semantic = ContentSearch(settings.content_search_url) if settings.content_search_url else None
        # the data folder's path names this store in content_search, so it is the same after the folder is wiped
        store_id = hashlib.sha256(os.path.normcase(str(root.resolve())).encode()).hexdigest()[:12]
        self.retrieval = Retrieval(self.db, self.store, self.types, semantic, store_id=store_id, fresh=fresh)
        self.tools = builtin_tools()
        locale_roots = []
        for lp in reversed(profile.locale_packs):        # a later pack wins
            d = settings.locales_dir / lp
            if d.is_dir():
                locale_roots.append(d)
            else:
                self.notices.append(f"locale pack {lp} is not installed")
        self.packs = PackRegistry.load(settings.packs_dir, enabled=profile.agents, tools=self.tools, types=self.types,
                                       locale_roots=locale_roots)
        if profile.agents is not None:
            self.notices += [f"agent pack {a} is not installed" for a in profile.agents if a not in self.packs.packs]
        self.providers: dict[str, LLMProvider] = {n: make_provider(p) for n, p in settings.llm_profiles.items()}
        self.events = EventLog(self.db)
        self.missions = MissionRepo(self.db, self.events)
        sources: list[SessionSource] = []
        for s in settings.session_sources or []:
            url = s.sc_url or settings.sc_url
            sources.append(ScHttp(s.name, url, timeout_s=s.timeout_s) if s.kind == "sc_http"
                           else ScLocalDir(s.name, Path(s.root or ""), url))
        self.imports = ImportLog(self.db)
        self.imports.interrupted()
        self.importer = SessionImporter(sources, self.store, self.types, self.imports, self.retrieval)
        self._import_jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="import")
        self.uploads = UploadImporter(self.store, self.types, self.retrieval, self.imports, self._import_jobs)
        self._ckpt_conn = sqlite3.connect(str(root / "db" / "checkpoints.sqlite"), check_same_thread=False)
        self.saver = SqliteSaver(self._ckpt_conn)
        self._graphs: dict[str, Any] = {}
        self._graph_lock = threading.Lock()
        from .runtime.runner import Runner
        self.runner = Runner(self)

    def provider(self, profile: str) -> LLMProvider:
        try:
            return self.providers[profile]
        except KeyError:
            from .errors import InfrastructureError
            raise InfrastructureError(f"LLM profile {profile} is not configured") from None

    def graph(self, pack: Pack) -> Any:
        key = f"{pack.id}@{pack.manifest.version}"
        with self._graph_lock:
            if key not in self._graphs:
                self._graphs[key] = build_graph(pack, self.saver)
            return self._graphs[key]

    def availability(self, pack: Pack) -> str | None:
        """None if the agent can run now, else the reason shown by ``GET /agents``."""
        if not pack.valid:
            return "; ".join(pack.problems[:3])
        m = pack.manifest
        if m.mode != "mission":
            return f"mode {m.mode} is not supported yet"
        roles = (["planner"] if m.planner.kind == "llm" else []) + (["writer"] if m.writes else []) + (
            ["critic"] if m.critic == "llm" else [])
        for role in roles:
            prof = m.role(role).profile
            if prof not in self.providers:
                return f"LLM profile {prof} is not configured"
            if (why := self.providers[prof].health()) is not None:
                return why
        return None

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "profile": self.profile.id,
            "notices": self.notices,
            "providers": {n: {"status": "ok" if p.health() is None else "unavailable", "reason": p.health(),
                              "capabilities": p.capabilities().public()} for n, p in self.providers.items()},
            "session_sources": {n: _source_health(s) for n, s in self.importer.sources.items()},
            "retrieval": self.retrieval.health(),
            "agents": {pid: ("ok" if self.availability(p) is None else "unavailable")
                       for pid, p in self.packs.packs.items()},
            "runner": {"slots": self.settings.runner_slots},
        }

    def start(self) -> None:
        self.retrieval.start()
        self.runner.start()

    def close(self) -> None:
        self.runner.stop()
        self._import_jobs.shutdown(wait=True, cancel_futures=True)
        self.retrieval.stop()
        self._ckpt_conn.close()
        self.db.close()


def _source_health(s: SessionSource) -> dict[str, Any]:
    why = s.health()
    out: dict[str, Any] = {"status": "ok" if why is None else "unavailable", "reason": why}
    if isinstance(s, ScHttp):
        out.update(kind="sc_http", url=s.sc_url)
    elif isinstance(s, ScLocalDir):
        out.update(kind="sc_local_dir", root=str(s.root))
    return out
