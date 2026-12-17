# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""SessionSource (contracts §6) and the SC session import (§6.3).

This build has ``sc_local_dir`` only. ``sc_http`` (preferred on both platforms once SC's Linux
sessions API matches Windows) comes next; both must produce identical ``sc.session`` versions for
the same session.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import yaml

from .errors import ImportFailed
from .models import Material, MaterialDraft, NewFile, Source
from .store import SqliteMaterialStore
from .types_registry import TypeRegistry
from .util import dumps, new_id, now_iso

SESSION_TYPE = "sc.session"
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

# SC stage file -> sc.session file role (contracts §6.2). Names are those SC writes today.
ROLE_FILES: dict[str, tuple[str, str, str]] = {
    "transcript_ts": ("raw/transcription_ts.txt", "text/plain", "transcription_ts.txt"),
    "transcript": ("raw/transcription.txt", "text/plain", "transcription.txt"),
    "summary": ("result/summary.md", "text/markdown", "summary.md"),
    "topics": ("result/topics.json", "application/json", "topics.json"),
    "mindmap": ("result/mindmap.mmd", "text/plain", "mindmap.mmd"),
    "stats": ("raw/va/class_statistics.json", "application/json", "class_statistics.json"),
}


@dataclass
class ScSessionRef:
    source: str
    session_id: str
    started_at: str | None
    state: str
    stages: list[str] = field(default_factory=list)


@dataclass
class ScSessionManifest:
    session_id: str
    state: str
    roles: dict[str, int]                 # role -> size in bytes


class SessionSource(Protocol):
    name: str
    def health(self) -> str | None: ...
    def list_sessions(self, since: datetime | None = None) -> list[ScSessionRef]: ...
    def describe(self, session_id: str) -> ScSessionManifest: ...
    def fetch(self, session_id: str, roles: list[str]) -> dict[str, bytes]: ...
    def source_ref(self, session_id: str) -> str: ...


SC_DEFAULT_PROJECT = ("./storage", "smart-classroom")


def _sc_project(sc_home: Path) -> tuple[str, str]:
    """``Project.location`` and ``Project.name`` from SC's ``runtime_config.yaml`` (SC's defaults if absent)."""
    try:
        data = yaml.safe_load((sc_home / "runtime_config.yaml").read_text(encoding="utf-8")) or {}
        proj = data.get("Project") or {}
        return str(proj.get("location") or SC_DEFAULT_PROJECT[0]), str(proj.get("name") or SC_DEFAULT_PROJECT[1])
    except (OSError, yaml.YAMLError, AttributeError):
        return SC_DEFAULT_PROJECT


def sc_session_dir_candidates(sc_home: Path | None, suite_root: Path) -> list[tuple[Path, str]]:
    """Where SC keeps its sessions, by SC's own rule (``utils/session_paths.py``), most specific first:

    1. ``sc_home`` from the settings or ``EDU_AGENTS_SC_HOME``: ``<sc_home>/<Project.location>/<Project.name>``;
    2. ``SMART_CLASSROOM_USERDATA`` (set by SC's desktop app): ``<it>/storage/<Project.name>``;
    3. the installed desktop app: ``%LOCALAPPDATA%/SmartClassroom/storage/<Project.name>``;
    4. SC in the same suite checkout: ``<suite>/smart-classroom/Windows/<Project.location>/<Project.name>``.
    """
    out: list[tuple[Path, str]] = []
    if sc_home is not None:
        loc, name = _sc_project(sc_home)
        out.append((sc_home / loc / name, f"sc_home {sc_home}"))
    name = SC_DEFAULT_PROJECT[1]
    if os.environ.get("SMART_CLASSROOM_USERDATA", "").strip():
        out.append((Path(os.environ["SMART_CLASSROOM_USERDATA"]) / "storage" / name, "SMART_CLASSROOM_USERDATA"))
    if os.environ.get("LOCALAPPDATA"):
        out.append((Path(os.environ["LOCALAPPDATA"]) / "SmartClassroom" / "storage" / name, "installed SC desktop app"))
    sibling = suite_root / "smart-classroom" / "Windows"
    if sibling.is_dir():
        loc, name = _sc_project(sibling)
        out.append((sibling / loc / name, f"SC source checkout {sibling}"))
    return out


class ScLocalDir:
    """Reads ``<project.location>/<project.name>/<session_id>/``. Same machine, not containerized.

    ``root`` may be left out: the directory is then found the way SC finds it (see
    :func:`sc_session_dir_candidates`), so nothing has to be configured by hand.
    """

    def __init__(self, name: str, root: Path | None, sc_url: str, *, sc_home: Path | None = None,
                 suite_root: Path | None = None):
        self.name = name
        self.sc_url = sc_url.rstrip("/")
        self.found_by = "configured root"
        self.tried: list[str] = []
        if root is None:
            root, self.found_by = None, "not found"
            suite = suite_root or Path(__file__).resolve().parents[2]     # education-ai-suite/
            for path, how in sc_session_dir_candidates(sc_home, suite):
                self.tried.append(str(path))
                if path.is_dir():
                    root, self.found_by = path, how
                    break
        self.root = root if root is not None else Path(self.tried[0] if self.tried else ".missing-sc-sessions")

    def health(self) -> str | None:
        if self.root.is_dir():
            return None
        return "SC session directory not found" + (f" (tried: {'; '.join(self.tried)})" if self.tried else "")

    def _dir(self, session_id: str) -> Path:
        if not SAFE_ID.match(session_id) or ".." in session_id:
            raise ImportFailed("invalid session id")
        d = self.root / session_id
        if not d.is_dir():
            raise ImportFailed("session not found")
        return d

    def list_sessions(self, since: datetime | None = None) -> list[ScSessionRef]:
        out = []
        if not self.root.is_dir():
            return out
        for d in sorted(p for p in self.root.iterdir() if p.is_dir() and SAFE_ID.match(p.name)):
            started = datetime.fromtimestamp(d.stat().st_mtime, UTC)
            if since and started < since:
                continue
            m = self.describe(d.name)
            out.append(ScSessionRef(self.name, d.name, started.strftime("%Y-%m-%dT%H:%M:%SZ"), m.state, sorted(m.roles)))
        return out

    def describe(self, session_id: str) -> ScSessionManifest:
        d = self._dir(session_id)
        roles = {role: (d / rel).stat().st_size for role, (rel, _, _) in ROLE_FILES.items() if (d / rel).is_file()}
        return ScSessionManifest(session_id, "finalized" if "transcript_ts" in roles else "incomplete", roles)

    def fetch(self, session_id: str, roles: list[str]) -> dict[str, bytes]:
        d = self._dir(session_id)
        return {r: (d / ROLE_FILES[r][0]).read_bytes() for r in roles if r in ROLE_FILES and (d / ROLE_FILES[r][0]).is_file()}

    def source_ref(self, session_id: str) -> str:
        host = re.sub(r"^https?://", "", self.sc_url)
        return f"sc://{host}/sessions/{session_id}"


class SessionImporter:
    """``describe → fetch → hash → store blobs → extract → register → index`` (contracts §6.3)."""

    def __init__(self, sources: list[SessionSource], store: SqliteMaterialStore, types: TypeRegistry, db: Any):
        self.sources = {s.name: s for s in sources}
        self.store = store
        self.types = types
        self.db = db

    def source(self, name: str | None) -> SessionSource:
        if not self.sources:
            raise ImportFailed("no SC session source is configured")
        if name is None:
            return next(iter(self.sources.values()))
        if name not in self.sources:
            raise ImportFailed(f"unknown session source {name}")
        return self.sources[name]

    def import_session(self, session_id: str, source: str | None = None) -> Material:
        record = self._start()
        try:
            src = self.source(source)
            if (why := src.health()) is not None:
                raise ImportFailed(why, retryable=True)
            self._step(record, "validate")
            manifest = src.describe(session_id)
            if manifest.state != "finalized":
                raise ImportFailed("the session is not finalized (no timestamped transcript)")
            mtype = self.types.get(SESSION_TYPE)
            roles = [r for r in mtype.manifest.file_roles if r in manifest.roles]
            files = src.fetch(session_id, roles)
            self._step(record, "extract")
            extracted = mtype.extractor(files, {"sc_session_id": session_id}) if mtype.extractor else None
            fields = {"sc_session_id": session_id, **(extracted.fields if extracted else {})}
            ref = src.source_ref(session_id)
            existing = self.store.find_by_source("sc_import", ref)
            self._step(record, "register")
            mat = self.store.put(MaterialDraft(
                type=SESSION_TYPE, material_id=existing.id if existing else None,
                title=f"SC session {session_id}", source=Source(kind="sc_import", ref=ref, imported_at=now_iso()),
                fields=fields,
                files=[NewFile(role=r, name=ROLE_FILES[r][2], mime=ROLE_FILES[r][1], data=b) for r, b in files.items()],
                derived=extracted.derived if extracted else {},
            ))
            self._step(record, "index", status="skipped")   # retrieval provider: next build
            self._finish(record, "done", mat)
            return mat
        except ImportFailed as exc:
            self._finish(record, "failed", None, str(exc))
            raise
        except Exception as exc:
            self._finish(record, "failed", None, type(exc).__name__)
            raise ImportFailed(f"import failed: {type(exc).__name__}") from exc

    # --- import records ------------------------------------------------------------------------
    def _start(self) -> dict[str, Any]:
        rec = {"id": new_id("imp"), "steps": []}
        self.db.execute("INSERT INTO imports(id, kind, status, steps, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                        (rec["id"], "sc_session", "running", "[]", now_iso(), now_iso()))
        return rec

    def _step(self, rec: dict[str, Any], name: str, status: str = "done") -> None:
        rec["steps"].append({"step": name, "status": status, "at": now_iso()})
        self.db.execute("UPDATE imports SET steps=?, updated_at=? WHERE id=?", (dumps(rec["steps"]), now_iso(), rec["id"]))

    def _finish(self, rec: dict[str, Any], status: str, mat: Material | None, error: str | None = None) -> None:
        self.db.execute("UPDATE imports SET status=?, material_id=?, version=?, error=?, updated_at=? WHERE id=?",
                        (status, mat.id if mat else None, mat.version if mat else None, error, now_iso(), rec["id"]))
        rec["status"] = status
        rec["material_id"] = mat.id if mat else None

    def last_import_id(self) -> str | None:
        r = self.db.one("SELECT id FROM imports ORDER BY created_at DESC, id DESC LIMIT 1")
        return r["id"] if r else None
