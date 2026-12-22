# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Retrieval provider (contracts §8): keyword index, content_search lifecycle, fusion, degradation.

content_search is a fake that behaves as SC's does (2026.4, LanceDB): one vector per ingest-text,
background tasks, delete by cleanup-task, filters as equality / OR-lists, errors as HTTP 200 + code.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from edu_agents.config import REPO_ROOT
from edu_agents.db import Database
from edu_agents.errors import NotFound
from edu_agents.models import MaterialDraft, MaterialRef, NewFile, Review, Source
from edu_agents.retrieval import (
    APP,
    DONE,
    FAILED,
    INDEXING,
    LOCAL,
    PENDING,
    REMOVED,
    REMOVING,
    ContentSearch,
    Hit,
    Retrieval,
    SearchFilters,
    rrf,
    terms,
)
from edu_agents.store import SqliteMaterialStore
from edu_agents.types_registry import TypeRegistry


def _matches(meta: dict[str, Any], flt: dict[str, Any]) -> bool:
    return all((meta.get(k) in v) if isinstance(v, list) else meta.get(k) == v for k, v in flt.items())


class FakeContentSearch:
    def __init__(self) -> None:
        self.healthy = True
        self.tasks: dict[str, dict[str, Any]] = {}
        self.fail_keys: set[str] = set()          # file keys whose next ingest fails
        self.searches: list[dict[str, Any]] = []
        self.scale = 1.0                          # multiplies the scores, to make every passage a weak match
        self.has_delete_by_meta = False           # Linux SC with it; older SC and Windows SC (for now) answer 404
        self.deletes: list[dict[str, Any]] = []
        self.cleanups = 0

    def vectors(self) -> list[dict[str, Any]]:
        return [t for t in self.tasks.values() if t["status"] == "COMPLETED" and t["stored"]]

    def _finish(self, t: dict[str, Any]) -> None:
        t["status"] = "FAILED" if t["fail"] else "COMPLETED"
        t["stored"] = not t["fail"]

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path, ok = req.url.path, {"code": 20000, "message": "ok", "timestamp": 0}
        if path == "/api/v1/system/health":
            ingest = "healthy" if self.healthy else "unavailable"
            return httpx.Response(200 if self.healthy else 503, json={"status": "ok", "services": {"file_ingest": ingest}})
        if not self.healthy:
            raise httpx.ConnectError("down")
        if path == "/api/v1/object/ingest-text":
            body = json.loads(req.content)
            assert body["bucket_name"] == APP and not body["file_key"].startswith("runs/")
            tid = str(uuid.uuid4())
            fail = body["file_key"] in self.fail_keys
            self.fail_keys.discard(body["file_key"])
            self.tasks[tid] = {**body, "status": "PROCESSING", "fail": fail, "stored": False}
            return httpx.Response(200, json={**ok, "data": {"task_id": tid, "status": "PROCESSING"}})
        if path.startswith("/api/v1/task/query/"):
            t = self.tasks.get(path.rsplit("/", 1)[1])
            if t is None:
                return httpx.Response(404, json={"detail": "Task not found"})
            if t["status"] == "PROCESSING":        # finishes between two polls
                t["status"] = "FAILED" if t["fail"] else "COMPLETED"
                t["stored"] = not t["fail"]
                return httpx.Response(200, json={**ok, "data": {"status": "PROCESSING", "result": None}})
            result = {"error": "boom"} if t["status"] == "FAILED" else {"message": "ok"}
            return httpx.Response(200, json={**ok, "data": {"status": t["status"], "result": result}})
        if path == "/api/v1/object/delete-by-meta":
            if not self.has_delete_by_meta:
                return httpx.Response(404, json={"detail": "Not Found"})
            flt = json.loads(req.content)["filter"]
            assert flt.get("app") == APP
            self.deletes.append(flt)
            pending = deleted = 0
            for tid, t in list(self.tasks.items()):
                if not _matches(t["meta"], flt):
                    continue
                if t["status"] == "PROCESSING":    # left alone; it finishes in the background
                    self._finish(t)
                    pending += 1
                else:
                    del self.tasks[tid]
                    deleted += 1
            return httpx.Response(200, json={**ok, "data": {"deleted_entries": deleted, "deleted_tasks": deleted,
                                                            "pending": pending}})
        if path.startswith("/api/v1/object/cleanup-task/"):
            self.cleanups += 1
            tid = path.rsplit("/", 1)[1]
            t = self.tasks.get(tid)
            if t is None:
                return httpx.Response(200, json={"code": 50002, "message": "Task not found", "data": {}})
            if t["status"] == "PROCESSING":        # refused now; the task finishes in the background
                t["status"] = "FAILED" if t["fail"] else "COMPLETED"
                t["stored"] = not t["fail"]
                return httpx.Response(200, json={"code": 40000, "message": "Task is still processing", "data": {}})
            for other in self.tasks.values():      # the index is deleted by file key
                if other["file_key"] == t["file_key"]:
                    other["stored"] = False
            del self.tasks[tid]
            return httpx.Response(200, json={**ok, "data": {"task_id": tid, "status": "COMPLETED"}})
        if path == "/api/v1/object/search":
            body = json.loads(req.content)
            self.searches.append(body)
            q = set(body["query"])
            found = []
            for t in self.vectors():
                meta = t["meta"]
                if all((meta.get(k) in v) if isinstance(v, list) else meta.get(k) == v for k, v in body["filter"].items()):
                    overlap = len(q & set(t["text"])) / max(1, len(q))
                    if overlap:
                        found.append({"id": "1", "distance": 1 - overlap, "score": round(overlap * 100 * self.scale, 2),
                                      "meta": {**meta, "chunk_text": t["text"], "type": "document"}})
            found.sort(key=lambda r: r["score"], reverse=True)
            return httpx.Response(200, json={**ok, "data": {"results": found[: body["max_num_results"]]}})
        return httpx.Response(404)


@pytest.fixture
def env(tmp_path: Path) -> Any:
    class Env:
        pass
    e = Env()
    e.db = Database(":memory:")
    e.types = TypeRegistry.load(REPO_ROOT / "types", enabled=None)
    e.store = SqliteMaterialStore(e.db, tmp_path / "blobs", e.types, {"sc.session"})
    e.fake = FakeContentSearch()
    e.cs = ContentSearch("http://cs.test", transport=httpx.MockTransport(e.fake))
    e.r = Retrieval(e.db, e.store, e.types, e.cs)
    return e


def item(store: SqliteMaterialStore, stem: str, answer: str = "A", material_id: str | None = None) -> Any:
    return store.put(MaterialDraft(type="core.item", title=stem[:20], material_id=material_id, source=Source(kind="upload"),
                                   fields={"stem": stem, "type": "short_answer", "answer": answer}))


def test_terms_split_words_and_chinese() -> None:
    assert terms("Plants make FOOD, 2 x") == ["plants", "make", "food", "2"]
    assert terms("鸡兔同笼") == ["鸡", "兔", "同", "笼", "鸡兔", "兔同", "同笼"]
    assert terms("鸡兔同笼", query=True) == ["鸡兔", "兔同", "同笼"]
    assert terms("鸡 is a bird", query=True) == ["鸡", "bird"]                  # stopwords: queries only
    assert terms("how to start a company", query=True) == ["start", "company"]
    assert terms("how to start") == ["how", "to", "start"]


def test_rrf_rewards_agreement() -> None:
    def h(cid: str, m: str) -> Hit:
        return Hit("mat", 1, cid, cid, 0.0, {"kind": "whole"}, [m])
    fused = rrf([[h("a", "keyword"), h("b", "keyword")], [h("b", "semantic"), h("c", "semantic")]])
    assert [x.chunk_id for x in fused] == ["b", "a", "c"]
    assert fused[0].matched == ["keyword", "semantic"]


def test_keyword_search_in_chinese_and_english(env: Any) -> None:
    zh = item(env.store, "笼子里有鸡和兔共35只，问鸡兔各几只？")
    en = item(env.store, "Why do plants need sunlight to make food?")
    env.r.semantic = None
    for m in (zh, en):
        assert env.r.index(m) == {"keyword": "done", "chunks": 1, "semantic": "off"}
    hits, mode = env.r.search("鸡兔同笼问题", SearchFilters())
    assert mode == "keyword" and [x.material_id for x in hits] == [zh.id]
    hits, _ = env.r.search("plant", SearchFilters())          # porter: plant ~ plants
    assert [x.material_id for x in hits] == [en.id]
    assert env.r.search("plant", SearchFilters(refs=[(zh.id, zh.version)]))[0] == []
    assert env.r.match_materials("sunlight") == [en.id]
    assert env.r.match_materials("sunlight", type="sc.session") == []


def test_semantic_index_search_replace_and_delete(env: Any) -> None:
    v1 = item(env.store, "鸡兔同笼：用方程求鸡和兔的只数")
    assert env.r.index(v1)["semantic"] == PENDING
    assert env.r.index(v1)["semantic"] == PENDING                     # indexing a version again does nothing
    assert env.r.step() is True and env.r.state(v1.id, 1)["semantic"] == INDEXING
    task = next(iter(env.fake.tasks.values()))
    assert task["file_key"] == f"{APP}/{v1.id}/v1/c0001"
    assert {k: task["meta"][k] for k in ("app", "material_id", "material_version", "material_type", "chunk_id")} == {
        "app": APP, "material_id": v1.id, "material_version": 1, "material_type": "core.item", "chunk_id": "c0001"}
    env.r.step()
    env.r.step()
    assert env.r.state(v1.id, 1)["semantic"] == DONE

    hits, mode = env.r.search("鸡兔方程", SearchFilters(refs=[(v1.id, 1)]))
    assert mode == "hybrid" and hits[0].matched == ["keyword", "semantic"]
    assert env.fake.searches[-1]["filter"] == {"app": APP, "school": "default", "material_id": [v1.id]}
    hits, _ = env.r.search("兔子几条腿", SearchFilters())            # no character pair in common: semantic only
    assert hits and hits[0].matched == ["semantic"] and hits[0].text.startswith("鸡兔同笼")
    env.fake.scale = 0.1                                            # content_search always answers k passages:
    assert env.r.search("兔子几条腿", SearchFilters())[0] == []      # weak ones are not hits
    env.fake.scale = 1.0

    v2 = item(env.store, "鸡兔同笼：用假设法求鸡和兔的只数", material_id=v1.id)
    env.r.index(v2)
    assert env.r.state(v1.id, 1)["semantic"] == REMOVING              # only the latest version stays in content_search
    for _ in range(4):
        env.r.step()
    assert env.r.state(v1.id, 1)["semantic"] == REMOVED and env.r.state(v1.id, 2)["semantic"] == DONE
    assert [t["file_key"] for t in env.fake.vectors()] == [f"{APP}/{v1.id}/v2/c0001"]
    assert env.r.search("方程", SearchFilters(refs=[(v1.id, 1)]))[0]     # an older version keeps its keyword index

    env.store.delete(v1.id)
    env.r.remove(v1.id)
    assert env.r.search("鸡兔", SearchFilters())[0] == []
    env.r.step()
    assert env.fake.vectors() == [] and env.fake.tasks == {}
    assert env.db.all("SELECT * FROM index_state") == []


def test_failed_ingest_is_retried(env: Any) -> None:
    m = item(env.store, "What is photosynthesis?")
    env.fake.fail_keys.add(f"{APP}/{m.id}/v1/c0001")
    env.r.index(m)
    for _ in range(3):
        env.r.step()
    st = env.db.one("SELECT * FROM index_state")
    assert (st["semantic"], st["attempts"]) == (FAILED, 1) and "boom" in st["error"]
    assert env.r.step() is False                                    # waits before trying again
    env.db.execute("UPDATE index_state SET retry_at=0")
    for _ in range(3):
        env.r.step()
    assert env.r.state(m.id, 1)["semantic"] == DONE
    assert len(env.fake.tasks) == 1 and len(env.fake.vectors()) == 1   # the failed task was cleaned up


def test_content_search_down_means_keyword_only(env: Any) -> None:
    m = item(env.store, "Photosynthesis needs light")
    env.r.index(m)
    env.fake.healthy = False
    env.cs.health(fresh=True)
    assert env.r.step() is False and env.r.state(m.id, 1)["semantic"] == PENDING
    hits, mode = env.r.search("photosynthesis", SearchFilters())
    assert mode == "keyword" and hits[0].material_id == m.id
    h = env.r.health()
    assert h["semantic"] == "unavailable" and "file_ingest: unavailable" in h["reason"] and h["pending"] == 1
    env.fake.healthy = True
    env.cs.health(fresh=True)
    for _ in range(3):
        env.r.step()
    assert env.r.health()["indexed"] == 1


def test_backfill_indexes_earlier_imports_and_drops_deleted(env: Any) -> None:
    kept = item(env.store, "Kept question about fractions")
    gone = item(env.store, "Deleted question about decimals")
    env.r.index(gone)
    env.store.delete(gone.id)
    assert env.r.backfill() == 1
    assert env.r.state(kept.id, 1)["chunks"] == 1
    assert env.r.match_materials("decimals") == []
    with pytest.raises(NotFound):
        env.r.state(gone.id, 1)


def test_unapproved_agent_output_is_not_indexed(env: Any) -> None:
    content = json.dumps({"items": [{"slot_id": "q1", "type": "short_answer", "stem": "Explain osmosis",
                                     "answer": "water moves"}]}).encode()
    art = env.store.put(MaterialDraft(type="core.assessment", title="quiz", source=Source(kind="agent"),
                                      files=[NewFile(role="content", name="content.json", mime="application/json",
                                                     data=content)], review=Review(state="in_review")))
    assert env.r.backfill() == 0
    approved = env.store.set_review(MaterialRef(material_id=art.id, version=1), Review(state="approved"))
    assert env.r.indexable(approved)
    assert env.r.index(approved)["chunks"] == 1
    hit = env.r.search("osmosis", SearchFilters())[0][0]
    assert hit.locator == {"kind": "item", "item_id": "q1"}


def test_a_material_deleted_while_its_chunks_are_sent_leaves_nothing_behind(env: Any) -> None:
    m = item(env.store, "Why is the sky blue?")
    env.r.index(m)
    ingest = env.cs.ingest

    def deleted_meanwhile(*a: Any) -> str:   # the teacher deletes it while the worker sends its chunk
        env.store.delete(m.id)
        env.r.remove(m.id)                   # nothing was sent yet: the row is dropped
        return ingest(*a)
    env.cs.ingest = deleted_meanwhile
    env.r.step()
    assert env.r.state(m.id, 1)["semantic"] == REMOVING      # the task that went out is cleaned up
    for _ in range(3):
        env.r.step()
    assert env.fake.tasks == {} and env.db.all("SELECT * FROM index_state") == []


def session(store: SqliteMaterialStore, sc_id: str = "s1") -> Any:
    return store.put(MaterialDraft(type="sc.session", title="class", source=Source(kind="sc_import"),
                                   fields={"sc_session_id": sc_id},
                                   files=[NewFile(role="transcript_ts", name="transcript_ts.txt", mime="text/plain",
                                                  data=b"[00:00:01] Photosynthesis needs light.")]))


def test_class_sessions_stay_in_the_keyword_index(env: Any) -> None:
    """SC indexes its sessions itself: a second copy would show up twice in SC's own search."""
    s = session(env.store)
    chunks = [{"chunk_id": "s0001", "text": "Photosynthesis needs light", "locator": {"kind": "segment"}}]
    assert env.r.index(s, chunks)["semantic"] == LOCAL
    assert env.r.step() is False and env.fake.tasks == {}
    hits, _ = env.r.search("photosynthesis", SearchFilters())
    assert [h.material_id for h in hits] == [s.id]

    # an earlier build sent it: the backfill takes it out of content_search
    env.db.execute("UPDATE index_state SET semantic=?", (PENDING,))
    env.r.types.types["sc.session"].manifest.semantic = True
    try:
        for _ in range(3):
            env.r.step()
        assert env.r.state(s.id, 1)["semantic"] == DONE and len(env.fake.vectors()) == 1
    finally:
        env.r.types.types["sc.session"].manifest.semantic = False
    env.r.backfill()
    assert env.r.state(s.id, 1)["semantic"] == REMOVING
    env.r.step()
    assert env.r.state(s.id, 1)["semantic"] == LOCAL and env.fake.tasks == {}


def test_delete_by_meta_takes_a_version_out_in_one_call(env: Any) -> None:
    env.fake.has_delete_by_meta = True
    v1 = item(env.store, "Fractions: add one half and one third")
    chunks = [{"chunk_id": f"c{i}", "text": f"Fractions part {i}"} for i in range(3)]
    env.r.index(v1, chunks)
    for _ in range(3):
        env.r.step()
    assert len(env.fake.vectors()) == 3
    v2 = item(env.store, "Fractions: add two thirds", material_id=v1.id)
    env.r.index(v2, chunks[:1])
    env.r.step()                                   # v1 out, v2 sent
    assert env.fake.deletes == [{"app": APP, "material_id": v1.id, "material_version": 1}]
    assert env.fake.cleanups == 0 and env.r.state(v1.id, 1)["semantic"] == REMOVED

    env.store.delete(v1.id)                        # deleted while v2's chunk is still being ingested
    env.r.remove(v1.id)
    env.r.step()
    assert env.r.state(v1.id, 2)["semantic"] == REMOVING   # SC left the running task alone
    env.r.step()
    assert env.fake.tasks == {} and env.db.all("SELECT * FROM index_state") == []
    assert env.fake.cleanups == 0


def test_a_new_database_removes_what_the_old_one_left(env: Any, tmp_path: Path) -> None:
    env.fake.has_delete_by_meta = True
    env.r.store_id = "folder1"
    old = item(env.store, "Old question about decimals")
    env.r.index(old)
    for _ in range(3):
        env.r.step()
    assert env.fake.vectors()[0]["meta"]["store"] == "folder1"

    db = Database(":memory:")                      # the data folder was wiped: same folder, new database
    store = SqliteMaterialStore(db, tmp_path / "blobs2", env.types, {"sc.session"})
    r = Retrieval(db, store, env.types, env.cs, store_id="folder1", fresh=True)
    new = item(store, "New question about percentages")
    r.index(new)
    for _ in range(3):
        r.step()
    assert [t["meta"]["material_id"] for t in env.fake.vectors()] == [new.id]
    assert env.fake.deletes == [{"app": APP, "store": "folder1"}]
    assert db.one("SELECT * FROM kv") is None


def test_without_delete_by_meta_a_new_database_just_starts(env: Any, tmp_path: Path) -> None:
    db = Database(":memory:")
    store = SqliteMaterialStore(db, tmp_path / "blobs2", env.types, {"sc.session"})
    r = Retrieval(db, store, env.types, env.cs, store_id="folder1", fresh=True)
    m = item(store, "Question about ratios")
    r.index(m)
    for _ in range(3):
        r.step()
    assert r.state(m.id, 1)["semantic"] == DONE and db.one("SELECT * FROM kv") is None
