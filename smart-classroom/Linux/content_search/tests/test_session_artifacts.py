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

    async def check_file_exists(self, key, bucket_name=None):
        return key in self.indexed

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


def test_identical_text_in_another_session_already_exists(db, fakes):
    first, _ = _ingest(db, session_id="s-one")
    result, bg = _ingest(db, session_id="s-two")
    assert result["code"] == 40901 and result["data"]["task_id"] == first["task_id"]
    assert bg.tasks == [] and db.query(FileAsset).count() == 1


def test_artifact_matching_an_uploaded_file_already_exists(db, fakes):
    file_hash = hashlib.sha256(b"Teacher: hello\n").hexdigest()
    upload = task_crud.create_task(db, "file_search", {"file_hash": file_hash}, status=TaskStatus.COMPLETED)
    db.add(FileAsset(file_hash=file_hash, file_name="notes.txt", file_path="runs/r1/notes.txt",
                     bucket_name="content-search"))
    db.commit()

    result, bg = _ingest(db)
    assert result["code"] == 40901 and result["data"]["task_id"] == upload.id
    assert bg.tasks == [] and _assets(db) == []


def test_rerun_duplicating_another_session_drops_its_old_index(db, fakes):
    storage, search = fakes
    other, _ = _ingest(db, text="shared", session_id="other")
    mine, _ = _ingest(db, text="v1")
    for r in (other, mine):
        _finish(db, r["task_id"])
    search.indexed.add(KEY)

    result, _ = _ingest(db, text="shared")
    assert result["code"] == 40901 and result["data"]["task_id"] == other["task_id"]
    assert search.index_deletes == [KEY] and KEY not in storage.files
    assert _assets(db) == []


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
                      "assets_deleted": 1, "tasks_deleted": 2}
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
    assert client.post(url, json={**ok, "session_id": "other"}).json()["code"] == 40901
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
