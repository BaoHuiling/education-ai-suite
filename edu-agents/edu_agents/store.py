# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Material store (contracts §3): SQLite records plus a content-addressed blob directory.

Validation and access checks happen here, not in each tool:

- ``fields`` are validated against the type's schema on every write;
- types with ``pii: true`` are accepted only if the geo profile allows them;
- reads check the actor's scope; a material outside it looks like a missing one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .db import Database
from .errors import ApiError, NotFound
from .models import (
    LOCAL_ACTOR,
    Actor,
    FileEntry,
    Material,
    MaterialDraft,
    MaterialRef,
    Review,
)
from .types_registry import TypeRegistry
from .util import canonical_json, new_id, now_iso, sha256_bytes


@dataclass
class Page:
    items: list[Material]
    next_cursor: str | None


class MaterialStore(Protocol):
    def get(self, ref: MaterialRef | str, *, actor: Actor = LOCAL_ACTOR) -> Material: ...
    def query(self, type: str | None = None, *, actor: Actor = LOCAL_ACTOR, filters: dict[str, Any] | None = None,
              q: str | None = None, limit: int = 50, cursor: str | None = None) -> Page: ...
    def put(self, draft: MaterialDraft, *, actor: Actor = LOCAL_ACTOR) -> Material: ...
    def read_file(self, ref: MaterialRef, role: str, *, actor: Actor = LOCAL_ACTOR) -> bytes: ...
    def read_derived(self, ref: MaterialRef, name: str, *, actor: Actor = LOCAL_ACTOR) -> Any: ...
    def set_review(self, ref: MaterialRef, review: Review, *, actor: Actor = LOCAL_ACTOR) -> Material: ...


class SqliteMaterialStore:
    def __init__(self, db: Database, blob_root: Path, types: TypeRegistry, pii_types_allowed: set[str]):
        self.db = db
        self.blob_root = blob_root
        self.types = types
        self.pii_types_allowed = pii_types_allowed
        blob_root.mkdir(parents=True, exist_ok=True)

    # --- blobs -------------------------------------------------------------------------------
    def blob_path(self, sha: str) -> Path:
        hexd = sha.removeprefix("sha256:")
        return self.blob_root / "sha256" / hexd[:2] / hexd[2:4] / hexd

    def _write_blob(self, data: bytes) -> str:
        sha = sha256_bytes(data)
        path = self.blob_path(sha)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        with self.db.tx() as c:
            c.execute("INSERT OR IGNORE INTO blobs(sha256, size, created_at) VALUES (?,?,?)", (sha, len(data), now_iso()))
        return sha

    def _read_blob(self, sha: str) -> bytes:
        path = self.blob_path(sha)
        if not path.exists():
            raise NotFound("blob")
        return path.read_bytes()

    # --- access ------------------------------------------------------------------------------
    @staticmethod
    def _allowed(m: Material, actor: Actor) -> bool:
        if m.scope.school != actor.scope.school:
            return False
        return actor.id == "local" or m.owner == actor.id or m.scope.teacher == actor.id

    # --- reads -------------------------------------------------------------------------------
    def get(self, ref: MaterialRef | str, *, actor: Actor = LOCAL_ACTOR, include_deleted: bool = True) -> Material:
        if isinstance(ref, str):
            ref = MaterialRef(material_id=ref)
        head = self.db.one("SELECT latest_version, status FROM materials WHERE id=?", (ref.material_id,))
        if head is None:
            raise NotFound("material", {"material_id": ref.material_id})
        version = ref.version or head["latest_version"]
        row = self.db.one("SELECT record FROM material_versions WHERE material_id=? AND version=?",
                          (ref.material_id, version))
        if row is None:
            raise NotFound("material version", {"material_id": ref.material_id, "version": version})
        m = Material.model_validate_json(row["record"])
        m.status = head["status"]
        if not self._allowed(m, actor):
            raise NotFound("material", {"material_id": ref.material_id})
        if ref.sha256 and ref.sha256 != m.content_sha256:
            raise ApiError(409, "hash_mismatch", "material content does not match the reference",
                           {"material_id": m.id, "version": m.version})
        if not include_deleted and m.status == "deleted":
            raise NotFound("material", {"material_id": ref.material_id})
        return m

    def versions(self, material_id: str, *, actor: Actor = LOCAL_ACTOR) -> list[int]:
        self.get(material_id, actor=actor)
        return [r["version"] for r in self.db.all(
            "SELECT version FROM material_versions WHERE material_id=? ORDER BY version", (material_id,))]

    def query(self, type: str | None = None, *, actor: Actor = LOCAL_ACTOR, filters: dict[str, Any] | None = None,
              q: str | None = None, limit: int = 50, cursor: str | None = None) -> Page:
        sql = "SELECT id FROM materials WHERE status='active' AND school=?"
        args: list[Any] = [actor.scope.school]
        if type:
            sql += " AND type=?"
            args.append(type)
        if q:
            sql += " AND title LIKE ?"
            args.append(f"%{q}%")
        if cursor:
            sql += " AND id < ?"
            args.append(cursor)
        sql += " ORDER BY id DESC"
        out: list[Material] = []
        for row in self.db.all(sql, tuple(args)):
            m = self.get(row["id"], actor=actor)
            if not self._allowed(m, actor):
                continue
            if filters and any(_field(m, k) != v for k, v in filters.items()):
                continue
            out.append(m)
            if len(out) > limit:
                break
        more = len(out) > limit
        out = out[:limit]
        return Page(out, out[-1].id if more and out else None)

    def find_by_source(self, kind: str, ref: str, *, actor: Actor = LOCAL_ACTOR) -> Material | None:
        row = self.db.one("SELECT id FROM materials WHERE source_kind=? AND source_ref=? ORDER BY id DESC LIMIT 1",
                          (kind, ref))
        return self.get(row["id"], actor=actor) if row else None

    def read_file(self, ref: MaterialRef, role: str, *, actor: Actor = LOCAL_ACTOR) -> bytes:
        m = self.get(ref, actor=actor)
        entry = m.file(role)
        if entry is None:
            raise NotFound("file role", {"material_id": m.id, "role": role})
        return self._read_blob(entry.sha256)

    def read_derived(self, ref: MaterialRef, name: str, *, actor: Actor = LOCAL_ACTOR) -> Any:
        m = self.get(ref, actor=actor)
        sha = m.derived.get(name)
        if sha is None:
            raise NotFound("derived form", {"material_id": m.id, "name": name})
        return json.loads(self._read_blob(sha))

    def blob_owner_check(self, sha: str, *, actor: Actor = LOCAL_ACTOR) -> bytes:
        """``GET /blobs/{sha}``: the blob must belong to a material the actor can read."""
        like = f'%"{sha}"%'
        for row in self.db.all("SELECT material_id, version FROM material_versions WHERE record LIKE ?", (like,)):
            try:
                self.get(MaterialRef(material_id=row["material_id"], version=row["version"]), actor=actor)
            except NotFound:
                continue
            return self._read_blob(sha)
        raise NotFound("blob")

    # --- writes ------------------------------------------------------------------------------
    def put(self, draft: MaterialDraft, *, actor: Actor = LOCAL_ACTOR) -> Material:
        mtype = self.types.get(draft.type)
        if mtype.manifest.pii and draft.type not in self.pii_types_allowed:
            raise ApiError(403, "pii_type_not_allowed", "this material type is not allowed by the geo profile",
                           {"type": draft.type})
        problems = mtype.validate_fields(draft.fields)
        if problems:
            raise ApiError(400, "invalid_fields", "material fields do not match the type schema",
                           {"type": draft.type, "errors": problems[:10]})
        roles = {f.role for f in draft.files}
        missing = [r for r, spec in mtype.manifest.file_roles.items() if spec.required and r not in roles]
        unknown = [r for r in roles if mtype.manifest.file_roles and r not in mtype.manifest.file_roles]
        if missing or unknown:
            raise ApiError(400, "invalid_files", "file roles do not match the type",
                           {"missing": missing, "unknown": unknown})

        files = [FileEntry(role=f.role, sha256=self._write_blob(f.data), mime=f.mime, size=len(f.data), name=f.name)
                 for f in draft.files]
        derived = {name: self._write_blob(canonical_json(value)) for name, value in draft.derived.items()}
        content = sha256_bytes(canonical_json({
            "type": draft.type, "title": draft.title, "fields": draft.fields,
            "files": sorted((f.role, f.sha256) for f in files), "derived": derived,
            "evidence": [e.model_dump(mode="json") for e in draft.evidence],
        }))
        now = now_iso()
        with self.db.tx() as c:
            if draft.material_id:
                latest = self.get(draft.material_id, actor=actor)
                if latest.content_sha256 == content and latest.status == "active":
                    return latest              # identical content: no new version
                version, supersedes, mid, created = latest.version + 1, latest.version, latest.id, latest.created_at
            else:
                version, supersedes, mid, created = 1, None, new_id("mat" if draft.source.kind != "agent" else "art"), now
            record = Material(
                id=mid, type=draft.type, version=version, title=draft.title, scope=draft.scope, owner=actor.id,
                source=draft.source, fields=draft.fields, files=files, derived=derived, pii=mtype.manifest.pii,
                retention=draft.retention, status="active", supersedes=supersedes, review=draft.review,
                evidence=draft.evidence, content_sha256=content, created_at=created, updated_at=now,
            )
            c.execute("INSERT INTO material_versions(material_id, version, content_sha256, record) VALUES (?,?,?,?)",
                      (mid, version, content, record.model_dump_json()))
            c.execute(
                "INSERT INTO materials(id, type, latest_version, status, owner, school, source_kind, source_ref, title,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
                " latest_version=excluded.latest_version, status='active', title=excluded.title,"
                " updated_at=excluded.updated_at",
                (mid, draft.type, version, "active", actor.id, draft.scope.school, draft.source.kind,
                 draft.source.ref or draft.source.mission_id, draft.title, created, now),
            )
        return record

    def set_review(self, ref: MaterialRef, review: Review, *, actor: Actor = LOCAL_ACTOR) -> Material:
        """Review state is metadata on a version; the content of the version does not change."""
        m = self.get(MaterialRef(material_id=ref.material_id, version=ref.version), actor=actor)
        m.review = review
        m.updated_at = now_iso()
        self.db.execute("UPDATE material_versions SET record=? WHERE material_id=? AND version=?",
                        (m.model_dump_json(), m.id, m.version))
        return m

    def delete(self, material_id: str, *, actor: Actor = LOCAL_ACTOR) -> None:
        """Soft delete: versions and blobs stay so that approvals and evidence still resolve."""
        self.get(material_id, actor=actor)
        self.db.execute("UPDATE materials SET status='deleted', updated_at=? WHERE id=?", (now_iso(), material_id))


def _field(m: Material, key: str) -> Any:
    if key.startswith("fields."):
        return m.fields.get(key[7:])
    if key.startswith("scope."):
        return getattr(m.scope, key[6:], None)
    return getattr(m, key, None)
