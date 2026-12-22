#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#

import asyncio
import hashlib
import logging
import sys
import threading
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from fastapi import BackgroundTasks, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.v1.endpoints import object as object_endpoint
from utils import session_artifact_service as sas
from utils import task_service as ts
from utils.core_models import AITask, FileAsset
from utils.crud_task import task_crud
from utils.database import Base, get_db
from utils.schemas_task import TaskStatus

SID = "20261221-101500-abcd"
KEY = f"class-sessions/{SID}/transcript.txt"


class _FakeStorage:
    bucket = "content-search"

    def __init__(self):
        self.files = {}

    def put_bytes(self, key, data, content_type="application/octet-stream"):
        self.files[key] = data

    async def get_file_content(self, key, bucket_name=None):
        return self.files[key]

    def file_exists(self, key):
        return key in self.files

    def delete_file(self, key, missing_ok=True):
        return self.files.pop(key, None) is not None

    def delete_directory(self, prefix):
        doomed = [k for k in self.files if k.startswith(prefix + "/")]
        for key in doomed:
            del self.files[key]
        return len(doomed)


class _FakeSearch:
    def __init__(self):
        self.indexed = set()
        self.index_deletes = []
        self.meta_deletes = []
        self.meta_removed = []
        self.meta_updates = []

    async def check_file_exists(self, key, bucket_name=None):
        return key in self.indexed

    async def is_indexed(self, key, bucket_name=None):
        return key in self.indexed

    async def update_meta(self, key, bucket_name=None, meta=None, remove=None, new_file_path=None,
                          new_bucket_name=None):
        self.meta_updates.append({"key": key, "meta": meta, "remove": remove, "new_file_path": new_file_path})
        if key not in self.indexed:
            return {"updated": 0}
        if new_file_path:
            self.indexed.discard(key)
            self.indexed.add(new_file_path)
        return {"updated": 2}

    async def delete_file_index(self, key, bucket_name=None):
        self.indexed.discard(key)
        self.index_deletes.append(key)
        return {"message": "ok"}

    async def delete_by_meta(self, filters):
        self.meta_deletes.append(filters)
        return {"removed_ids": list(self.meta_removed)}

    async def get_id_maps(self):
        return {"visual": {}, "document": {f"local://content-search/{k}": [1, 2] for k in self.indexed},
                "video_summary": {}}


@pytest.fixture
def factory():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False)


@pytest.fixture
def db(factory):
    session = factory()
    yield session
    session.close()


@pytest.fixture
def fakes(monkeypatch):
    storage, search = _FakeStorage(), _FakeSearch()
    for module in (sas, object_endpoint):
        monkeypatch.setattr(module, "storage_service", storage)
        monkeypatch.setattr(module, "search_service", search)
    return storage, search


def _ingest(db, text="Teacher: hello\n", session_id=SID, artifact="transcript", meta=None, bg=None):
    bg = bg if bg is not None else BackgroundTasks()
    meta = meta if meta is not None else {"session_name": "Algebra", "tags": ["math"], "project": "p"}
    return asyncio.run(sas.ingest(db, bg, session_id, artifact, text, meta)), bg


def _assets(db, key=KEY):
    return db.query(FileAsset).filter(FileAsset.file_path == key).all()


def _indexed(db, search, text="Teacher: hello\n", session_id=SID, **kwargs):
    """Ingest an artifact and let its task finish, as if the ingest server had indexed it."""
    result, _ = _ingest(db, text=text, session_id=session_id, **kwargs)
    _finish(db, result["task_id"])
    search.indexed.add(sas.object_key(session_id, kwargs.get("artifact", "transcript")))
    return result


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def test_new_artifact_is_stored_recorded_and_queued(db, fakes):
    storage, search = fakes
    result, bg = _ingest(db, meta={"session_name": "Algebra", "tags": ["math"], "empty": [], "gone": None,
                                   "nested": {"x": 1}})

    assert result["status"] == "QUEUED"
    assert storage.files[KEY] == b"Teacher: hello\n"
    assert len(bg.tasks) == 1

    [asset] = _assets(db)
    assert asset.file_hash == hashlib.sha256(b"Teacher: hello\n").hexdigest()
    assert asset.meta["session_name"] == "Algebra"
    assert asset.meta["tags"] == ["math"]
    assert (asset.meta["source"], asset.meta["session_id"], asset.meta["artifact"]) == ("class-session", SID, "transcript")

    task = db.get(AITask, result["task_id"])
    assert task.task_type == "session_artifact_ingest"
    assert task.payload["file_key"] == KEY and task.payload["file_hash"] == asset.file_hash
    assert task.payload["meta"] == asset.meta


def test_unchanged_artifact_already_exists(db, fakes):
    _, search = fakes
    first, _ = _ingest(db)
    _finish(db, first["task_id"])
    search.indexed.add(KEY)
    result, bg = _ingest(db)

    assert result["code"] == 40901 and result["data"]["task_id"] == first["task_id"]
    assert bg.tasks == []
    assert search.index_deletes == []
    assert db.query(AITask).count() == 1


def test_own_artifact_that_lost_its_index_is_indexed_again(db, fakes):
    storage, _ = fakes
    first, _ = _ingest(db)
    _finish(db, first["task_id"])

    result, bg = _ingest(db)

    assert result["status"] == "QUEUED" and result["task_id"] != first["task_id"] and len(bg.tasks) == 1
    [asset] = _assets(db)
    assert asset.file_hash == _sha(b"Teacher: hello\n")
    assert storage.files[KEY] == b"Teacher: hello\n"


def _finish(db, task_id):
    task_crud.update_task_status(db, task_id, TaskStatus.COMPLETED)


def test_changed_artifact_replaces_index_and_asset(db, fakes):
    storage, search = fakes
    first, _ = _ingest(db, text="v1")
    _finish(db, first["task_id"])
    search.indexed.add(KEY)

    second, bg = _ingest(db, text="v2")
    assert second["status"] == "QUEUED" and len(bg.tasks) == 1
    assert search.index_deletes == [KEY]
    assert storage.files[KEY] == b"v2"
    [asset] = _assets(db)
    assert asset.size_bytes == 2 and asset.file_hash == db.get(AITask, second["task_id"]).payload["file_hash"]


def test_identical_text_in_another_session_is_attached_to_it(db, fakes):
    storage, search = fakes
    _indexed(db, search, session_id="s-one")
    result, bg = _ingest(db, session_id="s-two", meta={"session_name": "Two", "tags": ["t2"]})

    owner_key = "class-sessions/s-one/transcript.txt"
    assert result["status"] == "COMPLETED" and result["linked_to"] == owner_key
    assert bg.tasks == [] and "class-sessions/s-two/transcript.txt" not in storage.files
    [owner] = db.query(FileAsset).all()
    link = owner.meta["linked_sessions"]["class-sessions/s-two/transcript.txt"]
    assert (link["session_id"], link["session_name"], link["tags"]) == ("s-two", "Two", ["t2"])
    assert search.meta_updates == [{"key": owner_key, "remove": None, "new_file_path": None,
                                    "meta": {"linked_session_ids": ["s-two"], "linked_tags": ["t2"]}}]
    task = db.get(AITask, result["task_id"])
    assert task.task_type == "session_artifact_ingest" and "file_hash" not in task.payload
    assert (task.payload["session_id"], task.payload["linked_to"]) == ("s-two", owner_key)
    assert sas.pending_sessions(db) == []


def test_attaching_again_keeps_one_link_and_new_text_takes_it_off(db, fakes):
    _, search = fakes
    _indexed(db, search, session_id="s-one")
    _ingest(db, session_id="s-two")
    _ingest(db, session_id="s-two", meta={"tags": ["later"]})
    [owner] = db.query(FileAsset).all()
    assert list(owner.meta["linked_sessions"]) == ["class-sessions/s-two/transcript.txt"]
    assert search.meta_updates[-1]["meta"]["linked_tags"] == ["later"]

    result, bg = _ingest(db, text="new text", session_id="s-two")
    assert result["status"] == "QUEUED" and len(bg.tasks) == 1
    db.refresh(owner)
    assert "linked_sessions" not in owner.meta
    assert search.meta_updates[-1]["meta"] == {"linked_session_ids": [], "linked_tags": []}


def test_attaching_waits_for_the_identical_file_to_be_indexed(db, fakes):
    _ingest(db, session_id="s-one")
    with pytest.raises(sas.SessionBusy):
        _ingest(db, session_id="s-two")
    [owner] = db.query(FileAsset).all()
    assert "linked_sessions" not in owner.meta


def test_identical_file_that_is_not_indexed_is_taken_over(db, fakes):
    storage, search = fakes
    two_key = "class-sessions/s-two/transcript.txt"
    first, _ = _ingest(db, session_id="s-one")
    _finish(db, first["task_id"])

    result, bg = _ingest(db, session_id="s-two")

    assert result["status"] == "QUEUED" and len(bg.tasks) == 1
    [asset] = db.query(FileAsset).all()
    assert (asset.file_path, asset.meta["session_id"]) == (two_key, "s-two")
    assert "linked_sessions" not in asset.meta
    assert storage.files == {two_key: b"Teacher: hello\n"}
    assert search.index_deletes == ["class-sessions/s-one/transcript.txt"]
    assert [t.id for t in db.query(AITask).all()] == [result["task_id"]]


def test_upload_stored_without_indexing_is_taken_over_with_its_attached_sessions(db, fakes):
    storage, search = fakes
    upload_key, file_hash = "uploads/notes.txt", _sha(b"Teacher: hello\n")
    task_crud.create_task(db, "file_search", {"file_hash": file_hash, "file_key": upload_key},
                          status=TaskStatus.COMPLETED)
    other = {"session_id": "s-x", "artifact": "transcript", "tags": ["x"]}
    db.add(FileAsset(file_hash=file_hash, file_name="notes.txt", file_path=upload_key, bucket_name="content-search",
                     meta={"tags": ["notes"], "linked_sessions": {"class-sessions/s-x/transcript.txt": other}}))
    db.commit()
    storage.files[upload_key] = b"Teacher: hello\n"

    result, bg = _ingest(db)

    assert result["status"] == "QUEUED" and len(bg.tasks) == 1
    [asset] = db.query(FileAsset).all()
    assert (asset.file_path, asset.meta["session_id"], asset.meta["tags"]) == (KEY, SID, ["math"])
    assert asset.meta["linked_sessions"] == {"class-sessions/s-x/transcript.txt": other}
    meta = db.get(AITask, result["task_id"]).payload["meta"]
    assert (meta["linked_session_ids"], meta["linked_tags"]) == (["s-x"], ["x"])
    assert "linked_sessions" not in meta
    assert storage.files == {KEY: b"Teacher: hello\n"}
    assert search.index_deletes == [upload_key]
    assert db.query(AITask).count() == 1


def test_artifact_matching_an_uploaded_file_is_attached_to_it(db, fakes):
    _, search = fakes
    file_hash = _sha(b"Teacher: hello\n")
    task_crud.create_task(db, "file_search", {"file_hash": file_hash}, status=TaskStatus.COMPLETED)
    db.add(FileAsset(file_hash=file_hash, file_name="notes.txt", file_path="runs/r1/notes.txt",
                     bucket_name="content-search", meta={"tags": ["notes"]}))
    db.commit()
    search.indexed.add("runs/r1/notes.txt")

    result, bg = _ingest(db)
    assert result["linked_to"] == "runs/r1/notes.txt"
    assert bg.tasks == [] and _assets(db) == []


def test_rerun_duplicating_another_session_drops_its_old_index(db, fakes):
    storage, search = fakes
    _indexed(db, search, text="shared", session_id="other")
    _indexed(db, search, text="v1")

    result, _ = _ingest(db, text="shared")
    assert result["linked_to"] == "class-sessions/other/transcript.txt"
    assert search.index_deletes == [KEY] and KEY not in storage.files
    assert _assets(db) == []


def test_deleting_the_owner_hands_its_index_to_an_attached_session(db, fakes):
    storage, search = fakes
    one_key, two_key = "class-sessions/s-one/transcript.txt", "class-sessions/s-two/transcript.txt"
    _indexed(db, search, session_id="s-one", meta={"session_name": "One", "tags": ["t1"]})
    _ingest(db, session_id="s-two", meta={"session_name": "Two", "tags": ["t2"]})
    _ingest(db, session_id="s-three", meta={"session_name": "Three", "tags": ["t3"]})

    result = asyncio.run(sas.delete_session(db, "s-one"))

    assert (result["assets_handed_over"], result["assets_deleted"]) == (1, 0)
    move = search.meta_updates[-1]
    assert (move["key"], move["new_file_path"]) == (one_key, two_key)
    assert move["meta"]["session_id"] == "s-two" and move["meta"]["file_name"] == "transcript.txt"
    assert (move["meta"]["linked_session_ids"], move["meta"]["linked_tags"]) == (["s-three"], ["t3"])
    assert "session_name" in move["remove"] and "linked_sessions" not in move["remove"]
    assert storage.files[two_key] == b"Teacher: hello\n" and one_key not in storage.files
    [asset] = db.query(FileAsset).all()
    assert (asset.file_path, asset.meta["session_id"], asset.meta["session_name"]) == (two_key, "s-two", "Two")
    assert list(asset.meta["linked_sessions"]) == ["class-sessions/s-three/transcript.txt"]
    assert search.indexed == {two_key}
    assert search.meta_deletes == [{"session_id": "s-one", "source": ["class-session", "topic-search"]}]


def test_deleting_an_attached_session_only_takes_it_off_the_file(db, fakes):
    _, search = fakes
    _indexed(db, search, session_id="s-one")
    _ingest(db, session_id="s-two")

    result = asyncio.run(sas.delete_session(db, "s-two"))

    assert (result["links_removed"], result["tasks_deleted"], result["assets_deleted"]) == (1, 1, 0)
    [owner] = db.query(FileAsset).all()
    assert owner.file_path == "class-sessions/s-one/transcript.txt" and "linked_sessions" not in owner.meta
    assert search.meta_updates[-1]["meta"] == {"linked_session_ids": [], "linked_tags": []}
    assert search.indexed == {"class-sessions/s-one/transcript.txt"}


def test_reprocessing_the_owner_with_new_text_hands_the_old_index_over(db, fakes):
    storage, search = fakes
    one_key, two_key = "class-sessions/s-one/transcript.txt", "class-sessions/s-two/transcript.txt"
    _indexed(db, search, text="shared", session_id="s-one")
    _ingest(db, text="shared", session_id="s-two")

    result, bg = _ingest(db, text="new", session_id="s-one")

    assert result["status"] == "QUEUED" and len(bg.tasks) == 1
    hashes = {a.file_path: a.file_hash for a in db.query(FileAsset).all()}
    assert hashes == {one_key: _sha(b"new"), two_key: _sha(b"shared")}
    assert (storage.files[one_key], storage.files[two_key]) == (b"new", b"shared")
    assert search.indexed == {two_key}


def test_interrupted_ingest_of_the_same_content_does_not_block_a_new_one(db, fakes):
    _ingest(db, session_id="other")
    sas.fail_interrupted_tasks(db)
    result, bg = _ingest(db)
    assert result["status"] == "QUEUED" and len(bg.tasks) == 1
    assert [a.file_path for a in db.query(FileAsset).all()] == [KEY]


def test_resubmitting_while_running_attaches_or_refuses(db, fakes):
    first, _ = _ingest(db, text="v1")
    again, bg = _ingest(db, text="v1")
    assert again["task_id"] == first["task_id"] and bg.tasks == []
    with pytest.raises(sas.SessionBusy):
        _ingest(db, text="v2")


def test_pending_sessions(db, fakes):
    a, _ = _ingest(db, text="a", session_id="a")
    _ingest(db, text="b", session_id="b")
    _finish(db, a["task_id"])
    assert sas.pending_sessions(db) == ["b"]
    assert sas.pending_sessions(db, ["a"]) == []
    assert sas.pending_sessions(db, ["a", "b"]) == ["b"]


def test_interrupted_tasks_are_failed_at_startup(db, fakes):
    result, _ = _ingest(db)
    assert sas.fail_interrupted_tasks(db) == 1
    task = db.get(AITask, result["task_id"])
    db.refresh(task)
    assert task.status == "FAILED" and "restart" in task.result["error"]
    assert sas.pending_sessions(db) == []


def test_delete_session_removes_everything_of_that_session_only(db, fakes):
    storage, search = fakes
    mine, _ = _ingest(db)
    other, _ = _ingest(db, text="other", session_id="other")
    for r in (mine, other):
        _finish(db, r["task_id"])
    task_crud.create_task(db, "text_ingest", {"meta": {"source": "topic-search", "session_id": SID}},
                          status=TaskStatus.COMPLETED)
    task_crud.create_task(db, "text_ingest", {"meta": {"source": "upload", "session_id": SID}},
                          status=TaskStatus.COMPLETED)
    search.meta_removed = ["1", "2", "3"]

    result = asyncio.run(sas.delete_session(db, SID))

    assert search.meta_deletes == [{"session_id": SID, "source": ["class-session", "topic-search"]}]
    assert result == {"session_id": SID, "vectors_deleted": 3, "files_deleted": 1,
                      "assets_deleted": 1, "tasks_deleted": 2, "assets_handed_over": 0, "links_removed": 0}
    assert KEY not in storage.files and "class-sessions/other/transcript.txt" in storage.files
    assert [a.file_path for a in db.query(FileAsset).all()] == ["class-sessions/other/transcript.txt"]
    assert db.query(AITask).count() == 2


def test_delete_session_refuses_while_indexing_and_reports_nothing(db, fakes):
    _ingest(db)
    with pytest.raises(sas.SessionBusy):
        asyncio.run(sas.delete_session(db, SID))
    assert asyncio.run(sas.delete_session(db, "never-seen")) is None


def test_delete_session_keeps_rows_when_vector_cleanup_fails(db, fakes):
    _, search = fakes
    first, _ = _ingest(db)
    _finish(db, first["task_id"])
    search.delete_by_meta = AsyncMock(return_value={"error": "vector store down"})
    with pytest.raises(RuntimeError):
        asyncio.run(sas.delete_session(db, SID))
    assert len(_assets(db)) == 1


def test_session_artifact_tasks_wait_for_a_slot(factory, monkeypatch):
    with factory() as db:
        artifact = task_crud.create_task(db, ts.SESSION_ARTIFACT_TASK, {}, status=TaskStatus.QUEUED).id
        upload = task_crud.create_task(db, "file_search", {}, status=TaskStatus.PROCESSING).id
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(ts, "SessionLocal", factory)
    monkeypatch.setattr(ts, "_session_ingest_slots", slots)
    seen = {}

    def fake_run(task_id):
        with factory() as db:
            status = db.get(AITask, task_id).status
        slot_free = slots.acquire(blocking=False)
        if slot_free:
            slots.release()
        seen[task_id] = (status, slot_free)

    monkeypatch.setattr(ts.TaskService, "_run_task", staticmethod(fake_run))
    ts.TaskService.execute_worker_logic(artifact)
    ts.TaskService.execute_worker_logic(upload)

    assert seen[artifact] == ("PROCESSING", False)
    assert seen[upload] == ("PROCESSING", True)


@pytest.fixture
def client(db, fakes, monkeypatch):
    monkeypatch.setattr(sas.task_service, "execute_worker_logic", lambda task_id: None)
    app = FastAPI()
    app.include_router(object_endpoint.router, prefix="/api/v1/object")
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def test_ingest_endpoint_validates_input(client):
    url = "/api/v1/object/ingest-session-artifact"
    ok = {"session_id": SID, "artifact": "summary", "text": "# Summary", "meta": {}}
    assert client.post(url, json=ok).json()["code"] == 20000
    assert client.post(url, json={**ok, "session_id": "other"}).json()["code"] == 40902
    for bad in ({"session_id": "../etc"}, {"session_id": "a/b"}, {"artifact": "mindmap"}):
        assert client.post(url, json={**ok, **bad}).status_code == 422
    assert client.post(url, json={**ok, "text": "  "}).json()["code"] == 40000


def test_tags_and_files_list_include_session_artifacts(client, db, fakes):
    _, search = fakes
    _ingest(db, meta={"session_name": "Algebra", "tags": ["math", "grade-9"]})
    search.indexed.add(KEY)

    assert {"math", "grade-9"} <= set(client.get("/api/v1/object/tags").json()["data"])
    [entry] = client.get("/api/v1/object/files/list").json()["data"]["files"]
    assert entry["session_name"] == "Algebra"
    assert entry["label"] == "Algebra \u00b7 transcript"
    assert entry["status"] == "synced"


def test_tags_include_attached_sessions(client, db, fakes):
    _, search = fakes
    _indexed(db, search, session_id="s-one", meta={"tags": ["t1"]})
    _ingest(db, session_id="s-two", meta={"tags": ["t2"]})
    assert {"t1", "t2"} <= set(client.get("/api/v1/object/tags").json()["data"])


def test_session_artifacts_endpoint_reports_hash_and_index_state(client, db, fakes):
    _, search = fakes
    _indexed(db, search, session_id="s-one")
    _ingest(db, session_id="s-two")
    _ingest(db, text="# Summary", session_id="s-one", artifact="summary")
    url = "/api/v1/object/sessions/{}/artifacts"
    transcript = {"sha256": _sha(b"Teacher: hello\n"), "indexed": True}

    assert client.get(url.format("s-one")).json()["data"]["artifacts"] == {
        "transcript": transcript, "summary": {"sha256": _sha(b"# Summary"), "indexed": False}}
    assert client.get(url.format("s-two")).json()["data"]["artifacts"] == {"transcript": transcript}
    assert client.get(url.format("nothing")).json()["data"]["artifacts"] == {}
    search.is_indexed = AsyncMock(side_effect=RuntimeError("ingest service down"))
    assert client.get(url.format("s-one")).json()["code"] != 20000


@pytest.mark.parametrize("endpoint", ["cleanup-task", "files"])
def test_removing_an_upload_hands_it_to_the_attached_session(client, db, fakes, endpoint):
    storage, search = fakes
    upload_key, file_hash = "uploads/notes.txt", _sha(b"Teacher: hello\n")
    upload = task_crud.create_task(db, "file_search", {"file_hash": file_hash, "file_key": upload_key},
                                   status=TaskStatus.COMPLETED)
    db.add(FileAsset(file_hash=file_hash, file_name="notes.txt", file_path=upload_key,
                     bucket_name="content-search", meta={"tags": ["notes"], "type": "document"}))
    db.commit()
    storage.files[upload_key] = b"Teacher: hello\n"
    search.indexed.add(upload_key)
    _ingest(db)

    target = upload.id if endpoint == "cleanup-task" else file_hash
    assert client.delete(f"/api/v1/object/{endpoint}/{target}").json()["code"] == 20000

    [asset] = db.query(FileAsset).all()
    assert (asset.file_path, asset.meta["session_id"]) == (KEY, SID)
    assert search.indexed == {KEY} and search.meta_updates[-1]["remove"] == ["tags", "type"]
    assert storage.files == {KEY: b"Teacher: hello\n"}


def test_delete_endpoints(client, db, fakes):
    _, search = fakes
    assert client.delete("/api/v1/object/sessions/..%2Fx").status_code in (404, 422)
    assert client.delete("/api/v1/object/sessions/nothing-here").status_code == 404

    first, _ = _ingest(db)
    assert client.delete(f"/api/v1/object/sessions/{SID}").json()["code"] == 40902
    _finish(db, first["task_id"])
    assert client.delete(f"/api/v1/object/cleanup-task/{first['task_id']}").json()["code"] == 40000
    assert client.delete(f"/api/v1/object/sessions/{SID}").json()["data"]["assets_deleted"] == 1

    search.meta_removed = ["7"]
    body = client.delete(f"/api/v1/object/sessions/{SID}/topics").json()
    assert body["data"]["vectors_deleted"] == 1
    assert search.meta_deletes[-1] == {"session_id": SID, "source": "topic-search"}


def test_qa_waits_for_filtered_sessions_and_warns_without_a_filter(client, db, fakes):
    _ingest(db)
    ask = AsyncMock(return_value={"answer": "42", "sources": []})
    with patch("utils.qa_service.qa_service.ask", ask):
        scoped = client.post("/api/v1/object/qa", json={"question": "q", "filter": {"session_id": [SID, "x"]}}).json()
        assert scoped["code"] == 40902
        assert scoped["data"]["pending_sessions"] == [SID]
        ask.assert_not_called()

        other = client.post("/api/v1/object/qa", json={"question": "q", "filter": {"session_id": "x"}}).json()
        assert other["code"] == 20000 and "warning" not in other["data"]

        unscoped = client.post("/api/v1/object/qa", json={"question": "q"}).json()
        assert unscoped["data"]["answer"] == "42"
        assert unscoped["data"]["pending_sessions"] == [SID] and unscoped["data"]["warning"]


def _import_indexer():
    """The indexer module, with its model/media imports stubbed out."""
    stubs = {name: MagicMock() for name in (
        "moviepy", "PIL", "PIL.Image",
        "providers.lancedb_wrapper.lance_client",
        "providers.file_ingest_and_retrieve.document_parser",
        "providers.file_ingest_and_retrieve.detector",
        "providers.file_ingest_and_retrieve.utils",
        "providers.file_ingest_and_retrieve.models",
    )}
    with patch.dict(sys.modules, stubs):
        sys.modules.pop("providers.file_ingest_and_retrieve.indexer", None)
        from providers.file_ingest_and_retrieve import indexer
        sys.modules.pop("providers.file_ingest_and_retrieve.indexer", None)
    return indexer


def test_indexer_delete_by_meta_updates_both_collections_and_id_maps():
    pytest.importorskip("lancedb")
    from providers.lancedb_wrapper.lance_client import LanceClientWrapper

    Indexer = _import_indexer().Indexer
    idx = Indexer.__new__(Indexer)
    idx.visual_db_inited = idx.document_db_inited = True
    idx.visual_collection_name, idx.document_collection_name = "v", "d"
    idx.visual_id_map = {"local://b/video.mp4": [1]}
    idx.document_id_map = {"local://b/t.txt": [2, 3], "__independent_text__": [4, 5]}
    idx.video_summary_id_map = {}
    idx.client = create_autospec(LanceClientWrapper, instance=True)
    idx.client.get_ids.side_effect = lambda collection_name, filters: {"v": [], "d": ["3", "4"]}[collection_name]

    removed = idx.delete_by_meta({"session_id": SID})

    assert removed == ["3", "4"]
    idx.client.get_ids.assert_any_call(collection_name="d", filters={"session_id": SID})
    idx.client.delete.assert_called_once_with(collection_name="d", ids=["3", "4"])
    assert idx.document_id_map == {"local://b/t.txt": [2], "__independent_text__": [5]}
    assert idx.visual_id_map == {"local://b/video.mp4": [1]}


def test_indexer_update_meta_changes_entries_and_moves_them():
    pytest.importorskip("lancedb")
    from providers.lancedb_wrapper.lance_client import LanceClientWrapper

    Indexer = _import_indexer().Indexer
    idx = Indexer.__new__(Indexer)
    idx.visual_collection_name, idx.document_collection_name = "v", "d"
    idx.visual_id_map = {}
    idx.document_id_map = {"local://b/old.txt": [2, 3], "local://b/other.txt": [4]}
    idx.client = create_autospec(LanceClientWrapper, instance=True)
    idx.client.update_meta.return_value = 2

    assert idx.update_meta("local://b/old.txt", {"session_id": "s"}, ["tags"], "local://b/new.txt") == 2

    idx.client.update_meta.assert_called_once_with(
        [2, 3], "d", {"session_id": "s", "file_path": "local://b/new.txt"}, ["tags"])
    assert idx.document_id_map == {"local://b/new.txt": [2, 3], "local://b/other.txt": [4]}
    assert idx.update_meta("local://b/missing.txt", {"x": 1}) == 0


def _import_server():
    """The ingest server module, with models, vector store, storage and the legacy import stubbed out."""
    stubs = {name: MagicMock() for name in (
        "langdetect", "torch", "open_clip", "transformers", "openvino",
        "providers.local_storage.store",
        "providers.lancedb_wrapper.lance_client",
        "providers.file_ingest_and_retrieve.indexer",
        "providers.file_ingest_and_retrieve.retriever",
        "providers.file_ingest_and_retrieve.chroma_import",
        "providers.file_ingest_and_retrieve.utils",
        "providers.file_ingest_and_retrieve.models",
    )}
    log = logging.getLogger("providers")
    handlers, propagate, level = log.handlers[:], log.propagate, log.level
    with patch.dict(sys.modules, stubs), patch("logging.basicConfig"):
        sys.modules.pop("providers.file_ingest_and_retrieve.server", None)
        from providers.file_ingest_and_retrieve import server
        sys.modules.pop("providers.file_ingest_and_retrieve.server", None)
    log.handlers[:] = handlers
    log.propagate = propagate
    log.setLevel(level)
    return server


def test_delete_by_meta_endpoint_passes_the_filter_and_stops_the_legacy_import_restoring_it():
    server = _import_server()
    server.indexer.delete_by_meta.return_value = ["3", "4"]
    http = TestClient(server.app)
    flt = {"session_id": SID, "source": ["class-session", "topic-search"]}

    res = http.post("/v1/dataprep/delete_by_meta", json={"filter": flt})

    assert res.status_code == 200 and res.json()["removed_ids"] == ["3", "4"]
    server.indexer.delete_by_meta.assert_called_once_with(flt)
    server.chroma_import.forget_matching.assert_called_once_with(flt)
    for bad in ({}, {"session_id": []}):
        assert http.post("/v1/dataprep/delete_by_meta", json={"filter": bad}).status_code == 400
    server.indexer.delete_by_meta.assert_called_once()


def test_update_meta_endpoint_moves_entries_and_forgets_the_old_path_for_the_legacy_import():
    server = _import_server()
    server.indexer.update_meta.return_value = 3
    http = TestClient(server.app)
    url = "/v1/dataprep/update_meta"

    res = http.post(url, json={"file_path": "local://b/old.txt", "meta": {"session_id": "s", "tags": ["a"]},
                               "remove": ["x"], "new_file_path": "local://b/new.txt"})

    assert res.status_code == 200 and res.json() == {"updated": 3}
    server.indexer.update_meta.assert_called_once_with(
        "local://b/old.txt", {"session_id": "s", "tags": ["a"]}, ["x"], "local://b/new.txt")
    server.chroma_import.forget.assert_called_once_with("local://b/old.txt")
    assert http.post(url, json={"file_path": "local://b/new.txt", "meta": {"linked_tags": []}}).status_code == 200
    server.chroma_import.forget.assert_called_once()
    for bad in ({"file_path": "/etc/passwd"}, {"file_path": "local://b/a.txt", "new_file_path": "../b.txt"}):
        assert http.post(url, json=bad).status_code == 400
