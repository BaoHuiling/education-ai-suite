#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#

"""POST /api/v1/object/delete-by-meta.

An app that ingests many small texts (one per chunk) tags them with its own
`app` metadata and removes them with one call, instead of one cleanup-task call
per chunk. Content Smart Classroom indexes itself has no `app` and stays out of
reach.
"""

import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from api.v1.endpoints import object as object_endpoint
from utils import meta_filter
from utils.core_models import AITask, FileAsset
from utils.database import Base
from utils.task_service import SESSION_ARTIFACT_TASK

APP = {"app": "edu-agents"}


# --- the filter --------------------------------------------------------------------------------

@pytest.mark.parametrize("meta,filters,expected", [
    ({"app": "a", "n": 2}, {"app": "a"}, True),
    ({"app": "a", "n": 2}, {"app": "a", "n": 2.0}, True),       # int and float compare as numbers
    ({"app": "a", "n": 2}, {"app": "a", "n": 3}, False),         # keys are ANDed
    ({"app": "a"}, {"app": ["b", "a"]}, True),                   # a list value: any of
    ({"tags": ["x", "y"]}, {"tags": "y"}, True),                 # a list field: contains
    ({"tags": ["x", "y"]}, {"tags": ["z", "x"]}, True),
    ({"flag": True}, {"flag": 1}, False),                        # booleans are not numbers
    ({"n": "2"}, {"n": 2}, False),
    ({"app": "a"}, {"app": "a", "other": "x"}, False),           # a missing key never matches
    (None, {"app": "a"}, False),
])
def test_matches(meta, filters, expected):
    assert meta_filter.matches(meta, filters) is expected


@pytest.mark.parametrize("filters", [{}, {"material_id": "m1"}, {"app": []}, {"app": "a", "tags": []},
                                     {"app": "a", "timestamp_start": 1}, {"app": {"b": 1}},
                                     {"app": [None]}, [1]])
def test_the_filter_must_name_the_app_and_have_usable_values(filters):
    assert meta_filter.problem(filters)


def test_a_filter_naming_the_app_is_accepted():
    assert meta_filter.problem({"app": "edu-agents", "material_id": ["m1", "m2"], "version": 2}) is None


# --- the endpoint ------------------------------------------------------------------------------

class _FakeSearch:
    def __init__(self, removed_ids=(), error=None):
        self.removed_ids = list(removed_ids)
        self.error = error
        self.calls = []

    async def delete_by_meta(self, filters):
        self.calls.append(filters)
        if self.error:
            return {"error": self.error}
        return {"message": "...", "removed_ids": self.removed_ids}


class _FakeStorage:
    def __init__(self, root):
        self.root = root
        self.deleted = []

    def get_run_directory(self, run_id, bucket_name=None):
        return self.root / (bucket_name or "content-search") / "runs" / run_id

    def file_exists(self, file_key):
        return file_key.startswith("uploads/")

    def delete_file(self, file_key, missing_ok=True):
        self.deleted.append(file_key)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def _task(db, task_id, status, payload, task_type="text_ingest"):
    db.add(AITask(id=task_id, task_type=task_type, status=status, payload=payload))


def _text(key, material):
    return {"text": "...", "bucket_name": "edu-agents", "file_key": f"edu-agents/{material}/v1/{key}",
            "meta": {**APP, "material_id": material, "tags": ["default"]}}


def _run(db, filters):
    return asyncio.run(object_endpoint.delete_by_meta(object_endpoint.DeleteByMetaRequest(filter=filters), db=db))


def test_delete_by_meta_removes_entries_files_and_tasks(db, tmp_path, monkeypatch):
    run_dir = tmp_path / "content-search" / "runs" / "r1"
    (run_dir / "raw").mkdir(parents=True)
    (run_dir / "raw" / "a.pdf").write_bytes(b"%PDF")
    search = _FakeSearch(removed_ids=["1", "2", "3", "4"])
    storage = _FakeStorage(tmp_path)
    monkeypatch.setattr(object_endpoint, "search_service", search)
    monkeypatch.setattr(object_endpoint, "storage_service", storage)

    _task(db, "done-m1", "COMPLETED", _text("c0", "m1"))
    _task(db, "done-m2", "COMPLETED", _text("c0", "m2"))
    _task(db, "running-m1", "PROCESSING", _text("c1", "m1"))
    _task(db, "queued-m1", "QUEUED", _text("c3", "m1"))
    _task(db, "failed-m1", "FAILED", {**_text("c2", "m1"), "file_key": "uploads/c2.txt"})
    _task(db, "upload-m1", "COMPLETED", {"file_key": "runs/r1/raw/a.pdf", "bucket_name": "content-search",
                                         "file_hash": "h1", "meta": {**APP, "material_id": "m1"}},
          task_type="file_search")
    db.add(FileAsset(file_hash="h1", file_name="a.pdf", file_path="runs/r1/raw/a.pdf", bucket_name="content-search"))
    _task(db, "search", "COMPLETED", {"query": "x", "filter": {**APP, "material_id": "m1"}}, task_type="file_search")
    _task(db, "session", "COMPLETED", {"file_key": "class-sessions/s1/transcript.txt",
                                       "meta": {"source": "class-session", "session_id": "s1", "material_id": "m1"}},
          task_type=SESSION_ARTIFACT_TASK)
    db.commit()

    response = _run(db, {**APP, "material_id": "m1"})

    assert response["code"] == 20000
    assert response["data"] == {"deleted_entries": 4, "deleted_tasks": 3, "pending": 2}
    assert search.calls == [{**APP, "material_id": "m1"}]
    assert {t.id for t in db.query(AITask)} == {"done-m2", "running-m1", "queued-m1", "search", "session"}
    assert db.query(FileAsset).count() == 0
    assert not run_dir.exists()
    assert storage.deleted == ["uploads/c2.txt"]


@pytest.mark.parametrize("filters", [{"material_id": "m1"}, {"app": "edu-agents", "timestamp_end": 5}])
def test_delete_by_meta_refuses_a_filter_without_the_app(db, monkeypatch, filters):
    search = _FakeSearch()
    monkeypatch.setattr(object_endpoint, "search_service", search)
    _task(db, "done-m1", "COMPLETED", _text("c0", "m1"))
    db.commit()
    assert _run(db, filters)["code"] == 40000
    assert search.calls == [] and db.query(AITask).count() == 1


def test_delete_by_meta_keeps_the_tasks_when_the_index_delete_fails(db, tmp_path, monkeypatch):
    monkeypatch.setattr(object_endpoint, "search_service", _FakeSearch(error="ingest service down"))
    monkeypatch.setattr(object_endpoint, "storage_service", _FakeStorage(tmp_path))
    _task(db, "done-m1", "COMPLETED", _text("c0", "m1"))
    db.commit()
    response = _run(db, {**APP, "material_id": "m1"})
    assert response["code"] == 50003
    assert db.query(AITask).count() == 1


def test_a_file_a_class_session_is_attached_to_goes_to_the_session_first(db, tmp_path, monkeypatch):
    order = []

    class Search(_FakeSearch):
        async def delete_by_meta(self, filters):
            order.append("delete")
            return await super().delete_by_meta(filters)

    async def hand_over(db_, file_hash, file_path):
        order.append(f"hand over {file_hash}")
        return file_hash == "h1"

    monkeypatch.setattr(object_endpoint, "search_service", Search())
    monkeypatch.setattr(object_endpoint, "storage_service", _FakeStorage(tmp_path))
    monkeypatch.setattr(object_endpoint.session_artifact_service, "hand_over", hand_over)
    _task(db, "upload-m1", "COMPLETED", {"file_key": "runs/r1/raw/a.pdf", "bucket_name": "content-search",
                                         "file_hash": "h1", "meta": {**APP, "material_id": "m1"}},
          task_type="file_search")
    db.add(FileAsset(file_hash="h1", file_name="a.pdf", file_path="class-sessions/s1/transcript.txt",
                     bucket_name="content-search"))
    db.commit()

    response = _run(db, {**APP, "material_id": "m1"})

    assert response["code"] == 20000 and response["data"]["deleted_tasks"] == 1
    assert order == ["hand over h1", "delete"]          # handed over before the app's vectors are deleted
    assert db.query(FileAsset).count() == 1             # the row now belongs to the session
