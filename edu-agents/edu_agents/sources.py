# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""SessionSource (contracts §6) and the SC session import (§6.3).

Two sources: ``sc_http`` reads SC's sessions API, on this machine or elsewhere, and is the default;
``sc_local_dir`` reads a folder of sessions laid out like SC's, given by hand (test fixtures, the mock
setup). ``sc_http`` needs an SC that serves the timestamped transcript
(``artifacts/transcribe?timestamps=true``, SC after 2026.3.0); Linux SC does not have the artifacts API
yet. Both produce identical ``sc.session`` versions for the same session: the importer normalizes line
endings, because SC's API reads text files in text mode.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx

from .errors import ImportFailed
from .llm.sc_openai import HEALTH_CONNECT_S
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
    label: str | None = None                  # what the teacher recorded, e.g. the audio file name


@dataclass
class ScSessionManifest:
    session_id: str
    state: str
    roles: dict[str, int]                 # role -> size in bytes (-1 when the source does not know it)
    reason: str | None = None             # why the session can't be imported, when state != "finalized"


class SessionSource(Protocol):
    name: str
    def health(self) -> str | None: ...
    def list_sessions(self, since: datetime | None = None) -> list[ScSessionRef]: ...
    def describe(self, session_id: str) -> ScSessionManifest: ...
    def fetch(self, session_id: str, roles: list[str]) -> dict[str, bytes]: ...
    def source_ref(self, session_id: str) -> str: ...


class ScLocalDir:
    """Reads ``<root>/<session_id>/`` laid out like SC's session folders. ``root`` is set by hand."""

    def __init__(self, name: str, root: Path, sc_url: str):
        self.name = name
        self.root = root
        self.sc_url = sc_url.rstrip("/")

    def health(self) -> str | None:
        return None if self.root.is_dir() else f"session folder not found: {self.root}"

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
        for d in sorted(p for p in self.root.iterdir() if p.is_dir() and SAFE_ID.match(p.name) and _is_session(p)):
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


class ScHttp:
    """Reads sessions through SC's sessions API (Windows SC today; Linux SC once it has the artifacts API).

    ``list`` = ``GET /api/v1/sessions``; ``describe`` = ``GET /api/v1/sessions/{id}/artifacts``;
    ``fetch`` = ``GET /api/v1/sessions/{id}/artifacts/{stage}`` (``?timestamps=true`` for
    ``transcript_ts``). The system proxy is ignored, like for SC's LLM endpoint.
    """

    API = "/api/v1/sessions"

    def __init__(self, name: str, sc_url: str, *, timeout_s: float = 30.0,
                 transport: httpx.BaseTransport | None = None):
        self.name = name
        self.sc_url = sc_url.rstrip("/")
        self._client = httpx.Client(base_url=self.sc_url, transport=transport, trust_env=False,
                                    timeout=httpx.Timeout(timeout_s, connect=5.0))

    def _get(self, path: str, **params: Any) -> Any:
        try:
            resp = self._client.get(path, params=params or None)
        except httpx.HTTPError as exc:
            raise ImportFailed(f"Smart Classroom is not reachable at {self.sc_url}", retryable=True) from exc
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise ImportFailed(f"Smart Classroom answered {resp.status_code} for {path}", retryable=resp.status_code >= 500)
        return resp.json()

    def health(self) -> str | None:
        try:
            # short connect timeout: a refused connection to a local SC that is down takes ~2 s on Windows
            resp = self._client.get(self.API, params={"limit": 1}, timeout=httpx.Timeout(3.0, connect=HEALTH_CONNECT_S))
        except httpx.HTTPError:
            return f"Smart Classroom is not reachable at {self.sc_url}"
        if resp.status_code == 404:
            return "this Smart Classroom has no sessions API"
        return None if resp.status_code < 400 else f"Smart Classroom sessions API answered {resp.status_code}"

    def _session_path(self, session_id: str) -> str:
        if not SAFE_ID.match(session_id) or ".." in session_id:
            raise ImportFailed("invalid session id")
        return f"{self.API}/{session_id}"

    def _stages(self, session_id: str) -> dict[str, str]:
        """role -> SC stage, from the artifact list (matched by file name, as SC writes them)."""
        listed = self._get(f"{self._session_path(session_id)}/artifacts")
        if listed is None:
            raise ImportFailed("session not found")
        by_name = {name: role for role, (_, _, name) in ROLE_FILES.items()}
        out = {by_name[a["filename"]]: a["stage"] for a in listed.get("artifacts", []) if a.get("filename") in by_name}
        if "transcript" in out:
            out["transcript_ts"] = out["transcript"]   # same stage, asked for with timestamps
        return out

    def list_sessions(self, since: datetime | None = None) -> list[ScSessionRef]:
        out = []
        for s in (self._get(self.API) or {}).get("sessions", []):
            sid, started = s.get("session_id"), s.get("started_at")
            if not sid or not SAFE_ID.match(sid):
                continue
            if since and started and datetime.fromisoformat(started.replace("Z", "+00:00")) < since:
                continue
            stages = sorted(k for k, v in (s.get("stages") or {}).items() if v in ("completed", "done", True))
            out.append(ScSessionRef(self.name, sid, started, s.get("state") or "unknown", stages, _label(s.get("sources"))))
        return out

    def describe(self, session_id: str) -> ScSessionManifest:
        stages = self._stages(session_id)
        roles = {r: -1 for r in stages}
        status = self._get(f"{self._session_path(session_id)}/status") or {}
        if status.get("state") in ("running", "queued", "pending"):
            return ScSessionManifest(session_id, "incomplete", roles, "the session is still being processed")
        if "transcript" not in stages:
            return ScSessionManifest(session_id, "incomplete", roles, "the session has no transcript yet")
        probe = self._get(f"{self._session_path(session_id)}/artifacts/{stages['transcript']}", timestamps="true")
        if probe is None or probe.get("filename") != ROLE_FILES["transcript_ts"][2]:
            roles.pop("transcript_ts", None)
            return ScSessionManifest(session_id, "incomplete", roles, "this Smart Classroom does not serve the "
                                     "timestamped transcript (needs artifacts/transcribe?timestamps=true)")
        roles["transcript_ts"] = probe.get("size_bytes", -1)
        return ScSessionManifest(session_id, "finalized", roles)

    def fetch(self, session_id: str, roles: list[str]) -> dict[str, bytes]:
        stages = self._stages(session_id)
        out = {}
        for role in roles:
            if role not in stages:
                continue
            extra = {"timestamps": "true"} if role == "transcript_ts" else {}
            body = self._get(f"{self._session_path(session_id)}/artifacts/{stages[role]}", **extra)
            if body is None:
                continue
            if body.get("truncated"):
                raise ImportFailed(f"Smart Classroom cut the {role} file short (larger than its preview limit)")
            out[role] = str(body.get("content", "")).encode("utf-8")
        return out

    def source_ref(self, session_id: str) -> str:
        host = re.sub(r"^https?://", "", self.sc_url)
        return f"sc://{host}/sessions/{session_id}"


def _is_session(d: Path) -> bool:
    """A session folder has SC's ``raw/`` or ``result/``. SC keeps other folders next to the sessions
    (``audio/`` for uploaded recordings), which are not classes."""
    return (d / "raw").is_dir() or (d / "result").is_dir()


def _label(sources: Any) -> str | None:
    """SC's ``sources`` ({"audio": "x.m4a"} or {"video": {"front": "y.mp4"}}) as one short line."""
    if not isinstance(sources, dict):
        return None
    names = [v if isinstance(v, str) else ", ".join(str(x) for x in v.values()) if isinstance(v, dict) else ""
             for v in sources.values()]
    return "; ".join(n for n in names if n)[:120] or None


TEXT_MIMES = ("text/", "application/json")


def _same_text(files: dict[str, bytes]) -> dict[str, bytes]:
    """CRLF -> LF for text roles: SC's API reads files in text mode, the directory gives raw bytes.
    Without this the same session would hash differently depending on the source."""
    return {r: b.replace(b"\r\n", b"\n") if ROLE_FILES.get(r, ("", "", ""))[1].startswith(TEXT_MIMES) else b
            for r, b in files.items()}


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
                raise ImportFailed(f"the session can't be imported: {manifest.reason or 'no timestamped transcript'}")
            mtype = self.types.get(SESSION_TYPE)
            roles = [r for r in mtype.manifest.file_roles if r in manifest.roles]
            files = _same_text(src.fetch(session_id, roles))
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
