# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Material store contract (contracts §12): immutable versions, dedup, soft delete, access checks."""

from __future__ import annotations

from pathlib import Path

import pytest

from edu_agents.config import REPO_ROOT
from edu_agents.db import Database
from edu_agents.errors import ApiError, NotFound
from edu_agents.models import Actor, MaterialDraft, MaterialRef, NewFile, Scope, Source
from edu_agents.store import SqliteMaterialStore
from edu_agents.types_registry import TypeRegistry

pytestmark = pytest.mark.unit


@pytest.fixture
def store(tmp_path: Path) -> SqliteMaterialStore:
    types = TypeRegistry.load(REPO_ROOT / "types", enabled=["core", "sc"])
    return SqliteMaterialStore(Database(tmp_path / "db.sqlite"), tmp_path / "blobs", types, {"sc.session"})


def item(stem: str = "1 + 1 = ?", material_id: str | None = None, school: str = "default") -> MaterialDraft:
    return MaterialDraft(type="core.item", title=stem, material_id=material_id, scope=Scope(school=school),
                         source=Source(kind="upload"), fields={"stem": stem, "type": "fill_blank", "answer": "2"})


def session(name: str, data: bytes) -> MaterialDraft:
    return MaterialDraft(type="sc.session", title=name, source=Source(kind="fixture"), fields={"sc_session_id": name},
                         files=[NewFile(role="transcript_ts", name="t.txt", mime="text/plain", data=data)])


def test_versions_are_immutable(store: SqliteMaterialStore) -> None:
    v1 = store.put(item())
    v2 = store.put(item("2 + 2 = ?", material_id=v1.id))
    assert (v1.version, v2.version) == (1, 2)
    assert v2.supersedes == 1
    assert store.get(MaterialRef(material_id=v1.id, version=1)).fields["stem"] == "1 + 1 = ?"
    assert store.get(v1.id).version == 2


def test_identical_content_is_stored_once(store: SqliteMaterialStore) -> None:
    v1 = store.put(item())
    assert store.put(item(material_id=v1.id)).version == 1
    a = store.put(session("a", b"[0-1] TEACHER: same"))
    b = store.put(session("b", b"[0-1] TEACHER: same"))
    assert a.files[0].sha256 == b.files[0].sha256
    assert len([p for p in (store.blob_root / "sha256").rglob("*") if p.is_file()]) == 1


def test_hash_is_full_sha256(store: SqliteMaterialStore) -> None:
    v1 = store.put(item())
    assert v1.content_sha256.startswith("sha256:") and len(v1.content_sha256) == 7 + 64


def test_soft_delete_keeps_evidence_resolvable(store: SqliteMaterialStore) -> None:
    v1 = store.put(item())
    store.delete(v1.id)
    assert store.get(MaterialRef(material_id=v1.id, version=1, sha256=v1.content_sha256)).status == "deleted"
    assert store.query("core.item").items == []
    with pytest.raises(NotFound):
        store.get(v1.id, include_deleted=False)


def test_access_is_checked_on_every_path(store: SqliteMaterialStore) -> None:
    v1 = store.put(session("north", b"[0-1] TEACHER: north"))
    store.db.execute("UPDATE materials SET school='north' WHERE id=?", (v1.id,))
    rec = store.get(v1.id)
    rec.scope.school = "north"
    store.db.execute("UPDATE material_versions SET record=? WHERE material_id=?", (rec.model_dump_json(), v1.id))
    other_school = Actor(id="local", scope=Scope(school="south"))
    with pytest.raises(NotFound):
        store.get(v1.id, actor=other_school)
    assert store.query("sc.session", actor=other_school).items == []
    with pytest.raises(NotFound):
        store.read_file(v1.ref(), "transcript_ts", actor=other_school)
    with pytest.raises(NotFound):
        store.blob_owner_check(v1.files[0].sha256, actor=other_school)
    teacher = Actor(id="t2", scope=Scope(school="north", teacher="t2"))
    with pytest.raises(NotFound):
        store.get(v1.id, actor=teacher)      # same school, not the owner or the scoped teacher
    same_school = Actor(id="local", scope=Scope(school="north"))
    assert store.blob_owner_check(v1.files[0].sha256, actor=same_school) == b"[0-1] TEACHER: north"


def test_hash_mismatch_is_rejected(store: SqliteMaterialStore) -> None:
    v1 = store.put(item())
    with pytest.raises(ApiError) as exc:
        store.get(MaterialRef(material_id=v1.id, version=1, sha256="sha256:" + "0" * 64))
    assert exc.value.code == "hash_mismatch"


def test_fields_and_files_are_validated(store: SqliteMaterialStore) -> None:
    with pytest.raises(ApiError) as exc:
        store.put(MaterialDraft(type="core.item", title="x", source=Source(kind="upload"), fields={"stem": "x"}))
    assert exc.value.code == "invalid_fields"
    with pytest.raises(ApiError) as exc:
        store.put(MaterialDraft(type="sc.session", title="x", source=Source(kind="fixture"), fields={"sc_session_id": "x"}))
    assert exc.value.code == "invalid_files"


def test_pii_types_need_the_profile(tmp_path: Path) -> None:
    types = TypeRegistry.load(REPO_ROOT / "types", enabled=["core", "sc"])
    store = SqliteMaterialStore(Database(tmp_path / "db.sqlite"), tmp_path / "blobs", types, set())
    with pytest.raises(ApiError) as exc:
        store.put(session("x", b"[0-1] TEACHER: x"))
    assert exc.value.code == "pii_type_not_allowed"
