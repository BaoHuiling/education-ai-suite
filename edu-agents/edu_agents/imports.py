# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Import records (``GET /imports/{id}``) and uploads (``POST /materials``, contracts §3.5).

An upload is checked before the request returns: type, file roles, sizes, and the fields (except
required ones the type's extractor may fill in). Extraction, registration and indexing run in the background;
the import record shows each step.

The same upload again (same type, scope, fields and file contents; names and title do not count) adds nothing:
the import ends with the material the first one made, ``register`` skipped with ``duplicate_of``. Once that
material is deleted or has a newer version, the upload is new again.
"""

from __future__ import annotations

import mimetypes
from concurrent.futures import Executor
from dataclasses import dataclass, field
from typing import Any

from .errors import ApiError
from .models import Material, MaterialDraft, MaterialRef, NewFile, Scope, Source
from .util import canonical_json, dumps, loads, new_id, now_iso, sha256_bytes

MAX_UPLOAD_BYTES = 64 * 1024 * 1024        # per file
GENERIC_MIME = ("", "application/octet-stream")


class ImportLog:
    """Rows of the ``imports`` table: one per import, with its steps."""

    def __init__(self, db: Any):
        self.db = db

    def start(self, kind: str) -> dict[str, Any]:
        rec: dict[str, Any] = {"id": new_id("imp"), "steps": []}
        self.db.execute("INSERT INTO imports(id, kind, status, steps, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                        (rec["id"], kind, "running", "[]", now_iso(), now_iso()))
        return rec

    def step(self, rec: dict[str, Any], name: str, status: str = "done", **detail: Any) -> None:
        rec["steps"].append({"step": name, "status": status, "at": now_iso(), **detail})
        self.db.execute("UPDATE imports SET steps=?, updated_at=? WHERE id=?", (dumps(rec["steps"]), now_iso(), rec["id"]))

    def finish(self, rec: dict[str, Any], status: str, mat: Material | None, error: str | None = None) -> None:
        self.db.execute("UPDATE imports SET status=?, material_id=?, version=?, error=?, updated_at=? WHERE id=?",
                        (status, mat.id if mat else None, mat.version if mat else None, error, now_iso(), rec["id"]))
        rec["status"] = status
        rec["material_id"] = mat.id if mat else None

    def get(self, import_id: str) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM imports WHERE id=?", (import_id,))
        return None if row is None else {**dict(row), "steps": loads(row["steps"], [])}

    def last_id(self) -> str | None:
        r = self.db.one("SELECT id FROM imports ORDER BY created_at DESC, id DESC LIMIT 1")
        return r["id"] if r else None

    def interrupted(self) -> int:
        """At startup: imports that were running when the backend stopped will not finish."""
        return self.db.execute("UPDATE imports SET status='failed', error=?, updated_at=? WHERE status='running'",
                               ("interrupted: the backend stopped before the import finished", now_iso()))


@dataclass
class Upload:
    type: str
    files: list[NewFile] = field(default_factory=list)
    fields: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    scope: dict[str, Any] = field(default_factory=dict)       # extra scope keys, e.g. class or subject


class UploadImporter:
    """``POST /materials``: ``validate`` now; ``extract → register → index`` on the import executor."""

    def __init__(self, store: Any, types: Any, retrieval: Any, log: ImportLog, executor: Executor):
        self.store = store
        self.types = types
        self.retrieval = retrieval
        self.log = log
        self.executor = executor

    def check(self, up: Upload) -> None:
        """Problems the teacher can fix in the request: 400, or 403 for a type the geo profile forbids."""
        if not self.types.has(up.type):
            raise ApiError(400, "unknown_type", f"material type {up.type} is not installed",
                           {"types": sorted(self.types.types)})
        mtype = self.types.get(up.type)
        if mtype.manifest.pii and up.type not in self.store.pii_types_allowed:
            raise ApiError(403, "pii_type_not_allowed", "this material type is not allowed by the geo profile",
                           {"type": up.type})
        spec = mtype.manifest.file_roles
        roles = [f.role for f in up.files]
        missing = [r for r, s in spec.items() if s.required and r not in roles]
        unknown = [r for r in roles if r not in spec]
        dup = sorted({r for r in roles if roles.count(r) > 1})
        if missing or unknown or dup:
            raise ApiError(400, "invalid_files", "file roles do not match the type",
                           {"missing": missing, "unknown": unknown, "duplicate": dup, "roles": sorted(spec)})
        for f in up.files:
            accepted = spec[f.role].mime
            if f.mime in GENERIC_MIME or not f.mime:
                f.mime = (mimetypes.guess_type(f.name)[0] or "") if f.name else ""
            if accepted and f.mime not in accepted:
                if f.mime in GENERIC_MIME:
                    f.mime = accepted[0]
                else:
                    raise ApiError(400, "invalid_files", f"{f.role}: {f.mime} is not accepted",
                                   {"role": f.role, "accepted": accepted})
            f.mime = f.mime or "application/octet-stream"
            if len(f.data) > MAX_UPLOAD_BYTES:
                raise ApiError(413, "file_too_large", f"{f.role} is larger than {MAX_UPLOAD_BYTES >> 20} MB",
                               {"role": f.role})
        problems = mtype.validate_fields(up.fields, partial=mtype.extractor is not None)
        if problems:
            raise ApiError(400, "invalid_fields", "material fields do not match the type schema",
                           {"type": up.type, "errors": problems[:10]})

    def submit(self, up: Upload) -> str:
        """Check the upload, record it, and run the rest in the background. Returns the import ID."""
        self.check(up)
        rec = self.log.start("upload")
        self.log.step(rec, "validate")
        self.executor.submit(self._run, rec, up)
        return rec["id"]

    @staticmethod
    def _key(up: Upload) -> str:
        return sha256_bytes(canonical_json({"type": up.type, "scope": up.scope, "fields": up.fields,
                                            "files": sorted((f.role, sha256_bytes(f.data)) for f in up.files)}))

    def _duplicate(self, key: str) -> Material | None:
        row = self.store.db.one("SELECT u.material_id, u.version FROM upload_keys u JOIN materials m ON m.id=u.material_id"
                                " WHERE u.key=? AND m.status='active' AND m.latest_version=u.version", (key,))
        return None if row is None else self.store.get(MaterialRef(material_id=row["material_id"], version=row["version"]))

    def _run(self, rec: dict[str, Any], up: Upload) -> None:
        try:
            key = self._key(up)
            same = self._duplicate(key)
            if same is not None:
                self.log.step(rec, "register", "skipped", duplicate_of=same.id)
                self.log.finish(rec, "done", same)
                return
            mtype = self.types.get(up.type)
            files = {f.role: f.data for f in up.files}
            extracted = mtype.extractor(files, dict(up.fields)) if mtype.extractor else None
            self.log.step(rec, "extract", "done" if extracted else "skipped",
                          **({"chunks": len(extracted.chunks)} if extracted else {}))
            first = up.files[0].name if up.files else None
            mat = self.store.put(MaterialDraft(
                type=up.type, title=(up.title or first or mtype.manifest.title.get("en-US") or up.type)[:200],
                scope=Scope(**{**up.scope, "school": Scope().school, "teacher": Scope().teacher}),
                source=Source(kind="upload", ref=first, imported_at=now_iso()),
                fields={**(extracted.fields if extracted else {}), **up.fields},
                files=up.files, derived=extracted.derived if extracted else {},
            ))
            self.store.db.execute("INSERT OR REPLACE INTO upload_keys(key, material_id, version) VALUES (?,?,?)",
                                  (key, mat.id, mat.version))
            self.log.step(rec, "register")
            idx = self.retrieval.index(mat, extracted.chunks if extracted else None)
            self.log.step(rec, "index", **idx)
            self.log.finish(rec, "done", mat)
        except ApiError as exc:
            self.log.step(rec, "register", "failed")
            self.log.finish(rec, "failed", None, f"{exc.message} {dumps(exc.details)}" if exc.details else exc.message)
        except Exception as exc:          # an extractor bug must end as a failed import, not a stuck one
            self.log.finish(rec, "failed", None, f"import failed: {type(exc).__name__}: {exc}"[:500])
