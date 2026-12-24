# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Retrieval provider (contracts §8): keyword search in SQLite FTS5, semantic search through Smart
Classroom's content_search, fused with RRF.

A material version is indexed as the chunks its type's extractor gives. Every hit carries material
ID, version and locator, so it can be cited as evidence.

- The keyword index is local and always there. Text is cut into words, and Chinese into single
  characters and pairs (FTS5 has no Chinese word breaker; pairs match most two-character words).
- content_search is optional (``content_search_url``). Without it, or while it is down, search is
  keyword only and ``GET /health`` says so. A background worker sends chunks to it, retries, and
  deletes them when a material is deleted or replaced by a newer version.
- Types with ``semantic: false`` stay keyword only: class sessions, which SC indexes itself.

What content_search does that shapes this code (SC with LanceDB):

- ``POST /api/v1/object/ingest-text`` stores one text as one vector, in a background task: the task
  id is kept per chunk and polled at ``GET /api/v1/task/query/{id}``.
- ``POST /api/v1/object/delete-by-meta`` deletes a version's chunks in one call. SC without it (before
  the delete-by-meta PR) has only ``DELETE /api/v1/object/cleanup-task/{task_id}``, which removes the
  rows under the task's ``file_key``: every chunk gets a key of its own, and one call per chunk.
- ``meta`` keys become filter columns shared with SC's other clients, and the service overwrites
  ``type``: ours are named ``app``, ``material_id``, ``material_version``, ``material_type``... All
  flat values (ChromaDB, before SC's LanceDB version, takes no nested ones); the locator and text a
  hit returns are read from the local copy. ``store`` names the data folder, so a new database in a
  folder that had one can delete what the old one left.
- A failed search comes back as an empty result. Semantic search can add hits, but an empty
  answer from it does not mean that nothing matches.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any

import httpx

from .db import Database
from .errors import NotFound
from .llm.sc_openai import HEALTH_CONNECT_S
from .models import Material, MaterialRef
from .util import now_iso

log = logging.getLogger(__name__)

APP = "edu-agents"            # content_search bucket_name, and the meta key that keeps our rows apart
RRF_K = 60
HEALTH_TTL_S = 30.0
HEALTH_TIMEOUT_S = 15.0       # SC's health check waits on its VLM and video services: ~5 s when they are down
TASK_TIMEOUT_S = 600.0        # an ingest task still running after this is treated as failed
MAX_ATTEMPTS = 3              # per material version, then it stays keyword only until restart
RETRY_AFTER_S = 120.0
# content_search's score is its reranker's probability that a passage answers the query; it returns k
# passages whatever the query, and below this they are unrelated to it
SEMANTIC_MIN_SCORE = 0.05
IDLE_S = 30.0                 # worker wake-up when there is nothing in flight
BUSY_S = 2.0                  # ... and while ingest tasks are running

# semantic state of one material version; LOCAL: the type is not sent to content_search (TypeManifest.semantic)
OFF, NONE, PENDING, INDEXING, DONE, FAILED, REMOVING, REMOVED, LOCAL = (
    "off", "none", "pending", "indexing", "done", "failed", "removing", "removed", "local")
PURGE_KEY = "content_search_purge"   # kv: store id whose earlier entries are still to be removed


@dataclass
class Chunk:
    chunk_id: str
    text: str
    locator: dict[str, Any]


@dataclass
class Hit:
    material_id: str
    version: int
    chunk_id: str
    text: str
    score: float
    locator: dict[str, Any]
    matched: list[str] = field(default_factory=list)      # "keyword", "semantic"


@dataclass
class SearchFilters:
    refs: list[tuple[str, int]] | None = None   # (material_id, version); None: the latest version of each material
    types: list[str] | None = None
    school: str = "default"


# --- text to terms ------------------------------------------------------------------------------

_CJK = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_RUNS = re.compile(rf"[{_CJK}]+|[^\W_{_CJK}]+")
_IS_CJK = re.compile(rf"[{_CJK}]")
# left out of queries (not of the index): they match nearly every English passage
STOPWORDS = frozenset("""about after all also am an and any are as at be been but by can could did do does for from
had has have he her his how if in into is it its me my no not of on or our she so than that the their them then there
these they this those to too was we were what when where which who why will with would you your""".split())


def terms(text: str, *, query: bool = False) -> list[str]:
    """Search terms: lower-case words of 2+ characters or digits; Chinese as characters and pairs.

    A query uses only the pairs of a Chinese run (a single character alone), so a two-character word
    does not also match every text that has one of its characters.
    """
    out: list[str] = []
    for run in _RUNS.findall(unicodedata.normalize("NFKC", text).lower()):
        if _IS_CJK.match(run):
            pairs = [run[i:i + 2] for i in range(len(run) - 1)]
            out += (pairs or [run]) if query else [*run, *pairs]
        elif (len(run) > 1 or run.isdigit()) and not (query and run in STOPWORDS):
            out.append(run)
    return out


def _match(query: str) -> str | None:
    qs = list(dict.fromkeys(terms(query, query=True)))[:64]
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in qs) if qs else None


def rrf(lists: list[list[Hit]], k: int = RRF_K) -> list[Hit]:
    """Reciprocal rank fusion of ranked hit lists; a hit's score is the sum of 1/(k + rank)."""
    fused: dict[tuple[str, int, str], Hit] = {}
    for hits in lists:
        for rank, h in enumerate(hits, 1):
            key = (h.material_id, h.version, h.chunk_id)
            if key not in fused:
                fused[key] = Hit(h.material_id, h.version, h.chunk_id, h.text, 0.0, h.locator, [])
            f = fused[key]
            f.score += 1.0 / (k + rank)
            f.matched += [m for m in h.matched if m not in f.matched]
    out = sorted(fused.values(), key=lambda h: h.score, reverse=True)
    for h in out:
        h.score = round(h.score, 6)
    return out


# --- content_search -----------------------------------------------------------------------------

class SemanticError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class ContentSearch:
    """The content_search calls edu-agents makes. ``url`` is content_search itself (Windows SC:
    http://127.0.0.1:9011) or an SC app that passes ``/api/v1/object|task|system`` on to it (Linux SC)."""

    OK = 20000
    NOT_FOUND = 50002          # cleanup-task: no such task (already gone)

    def __init__(self, url: str, *, timeout_s: float = 30.0, transport: httpx.BaseTransport | None = None):
        self.url = url.rstrip("/")
        self._client = httpx.Client(base_url=self.url, transport=transport, trust_env=False,
                                    timeout=httpx.Timeout(timeout_s, connect=5.0))
        self._health: tuple[float, str | None] | None = None
        self._lock = threading.Lock()
        self._no_delete_by_meta = False

    def close(self) -> None:
        self._client.close()

    def health(self, *, fresh: bool = False) -> str | None:
        """Check now if the last check is older than ``HEALTH_TTL_S`` (or ``fresh``): None when search and
        ingest work, otherwise why not. Slow (seconds): only the background worker calls it."""
        with self._lock:
            cached = self._health
        if not fresh and cached and time.monotonic() - cached[0] < HEALTH_TTL_S:
            return cached[1]
        why = self._probe()
        with self._lock:
            self._health = (time.monotonic(), why)
        return why

    def cached(self) -> str | None:
        """The last check's answer, for request paths that must not wait on content_search."""
        with self._lock:
            return self._health[1] if self._health else "content_search has not been checked yet"

    def _probe(self) -> str | None:
        # 503 is normal while one of SC's video services is down: what matters is the ingest service
        try:
            r = self._client.get("/api/v1/system/health", timeout=httpx.Timeout(HEALTH_TIMEOUT_S, connect=HEALTH_CONNECT_S))
        except httpx.HTTPError:
            return f"content_search is not reachable at {self.url}"
        try:
            body = r.json()
        except ValueError:
            return f"content_search health check answered {r.status_code}"
        ingest = str(((body or {}).get("services") or {}).get("file_ingest", "")) if isinstance(body, dict) else ""
        return None if ingest == "healthy" else f"content_search is not ready (file_ingest: {ingest or r.status_code})"

    def _down(self, why: str) -> None:
        with self._lock:
            self._health = (time.monotonic(), why)

    def _call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        try:
            r = self._client.request(method, path, **kw)
        except httpx.HTTPError as exc:
            why = f"content_search is not reachable at {self.url}"
            self._down(why)
            raise SemanticError(why) from exc
        if r.status_code >= 400:
            raise SemanticError(f"content_search answered {r.status_code} to {method} {path}", r.status_code)
        try:
            body = r.json()
        except ValueError as exc:
            raise SemanticError("content_search answered with something that is not JSON") from exc
        return body if isinstance(body, dict) else {}

    def ingest(self, text: str, file_key: str, meta: dict[str, Any]) -> str:
        body = self._call("POST", "/api/v1/object/ingest-text",
                          json={"text": text, "bucket_name": APP, "file_key": file_key, "meta": meta})
        task = (body.get("data") or {}).get("task_id")
        if body.get("code") != self.OK or not task:
            raise SemanticError(f"ingest-text: {body.get('message') or body.get('code')}")
        return str(task)

    def task(self, task_id: str) -> tuple[str, Any]:
        """(status, result) of an ingest task; status ``MISSING`` when content_search does not know it."""
        try:
            body = self._call("GET", f"/api/v1/task/query/{task_id}")
        except SemanticError as exc:
            if exc.status in (404, 422):
                return "MISSING", None
            raise
        data = body.get("data") or {}
        return str(data.get("status", "")), data.get("result")

    def cleanup(self, task_id: str) -> bool:
        """Delete an ingest task and the vectors under its file key. False: try again later."""
        body = self._call("DELETE", f"/api/v1/object/cleanup-task/{task_id}")
        return body.get("code") in (self.OK, self.NOT_FOUND)

    def delete_by_meta(self, flt: dict[str, Any]) -> int | None:
        """Delete everything edu-agents ingested whose meta matches ``flt``, in one call. Returns how many of
        those ingest tasks were still running (left alone: call again later), or None when this SC has no
        delete-by-meta (an SC release before it): use ``cleanup`` then."""
        if self._no_delete_by_meta:
            return None
        try:
            body = self._call("POST", "/api/v1/object/delete-by-meta", json={"filter": {"app": APP, **flt}})
        except SemanticError as exc:
            if exc.status in (404, 405):
                self._no_delete_by_meta = True
                return None
            raise
        if body.get("code") != self.OK:
            raise SemanticError(f"delete-by-meta: {body.get('message') or body.get('code')}")
        return int((body.get("data") or {}).get("pending") or 0)

    def search(self, query: str, flt: dict[str, Any], k: int) -> list[dict[str, Any]]:
        body = self._call("POST", "/api/v1/object/search", json={"query": query, "filter": flt, "max_num_results": k})
        if body.get("code") != self.OK:
            raise SemanticError(f"search: {body.get('message') or body.get('code')}")
        results = (body.get("data") or {}).get("results") or []
        return [r for r in results if isinstance(r, dict)]


# --- the provider -------------------------------------------------------------------------------

class Retrieval:
    """Index and search material chunks. One background thread talks to content_search."""

    def __init__(self, db: Database, store: Any, types: Any, semantic: ContentSearch | None = None, *,
                 store_id: str = "", fresh: bool = False):
        """``store_id`` names this data folder in content_search (meta ``store``); ``fresh``: the database was just
        created, so what an earlier one at the same folder left in content_search is removed first."""
        self.db = db
        self.store = store
        self.types = types
        self.semantic = semantic
        self.store_id = store_id
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if fresh and semantic is not None and store_id:
            db.execute("INSERT OR REPLACE INTO kv(key, value) VALUES (?,?)", (PURGE_KEY, store_id))

    # --- lifecycle ---------------------------------------------------------------------------
    def start(self) -> None:
        """Index what earlier builds imported without an index, then keep content_search in step."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="retrieval", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None
        if self.semantic is not None:
            self.semantic.close()

    def _loop(self) -> None:
        try:
            self.backfill()
        except Exception:
            log.exception("retrieval: backfill failed")
        while not self._stop.is_set():
            busy = False
            try:
                busy = self.step()
            except Exception:
                log.exception("retrieval: semantic indexing step failed")
            self._wake.wait(BUSY_S if busy else IDLE_S)
            self._wake.clear()

    # --- indexing ----------------------------------------------------------------------------
    @staticmethod
    def indexable(m: Material) -> bool:
        """Imports and uploads; an agent's output once a teacher approved it."""
        return m.status == "active" and (m.source.kind != "agent" or (m.review is not None
                                                                      and m.review.state == "approved"))

    def chunks_of(self, m: Material) -> list[dict[str, Any]]:
        """The chunks the type's extractor gives for a stored material version."""
        mtype = self.types.types.get(m.type)
        if mtype is None or mtype.extractor is None:
            return []
        files = {f.role: self.store.read_file(m.ref(), f.role) for f in m.files}
        return list(mtype.extractor(files, dict(m.fields)).chunks)

    def index(self, m: Material, chunks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Index one material version: keyword now, semantic in the background. ``chunks`` None: run the
        type's extractor. Indexing a version again does nothing. Older versions leave content_search."""
        if chunks is None:
            chunks = self.chunks_of(m)
        cs = [Chunk(str(c["chunk_id"]), str(c["text"]), dict(c.get("locator") or {"kind": "whole"}))
              for c in chunks if str(c.get("text", "")).strip()]
        with self.db.tx() as c:
            row = c.execute("SELECT chunks, semantic FROM index_state WHERE material_id=? AND version=?",
                            (m.id, m.version)).fetchone()
            if row is not None:
                return {"keyword": "done", "chunks": row["chunks"], "semantic": row["semantic"]}
            self._delete_chunks(c, m.id, m.version)
            for ch in cs:
                cur = c.execute("INSERT INTO chunks(material_id, version, chunk_id, type, school, text, locator)"
                                " VALUES (?,?,?,?,?,?,?)", (m.id, m.version, ch.chunk_id, m.type, m.scope.school,
                                                             ch.text, json.dumps(ch.locator, ensure_ascii=False)))
                c.execute("INSERT INTO chunks_fts(rowid, terms) VALUES (?,?)", (cur.lastrowid, " ".join(terms(ch.text))))
            semantic = NONE if not cs else OFF if not self.semantic else PENDING if self._sent(m.type) else LOCAL
            c.execute("INSERT OR REPLACE INTO index_state(material_id, version, chunks, semantic, remote, attempts,"
                      " retry_at, error, updated_at) VALUES (?,?,?,?,?,0,0,NULL,?)",
                      (m.id, m.version, len(cs), semantic, "{}", now_iso()))
            for old in c.execute("SELECT version, semantic, remote FROM index_state WHERE material_id=? AND version<?",
                                 (m.id, m.version)).fetchall():
                self._retire(c, m.id, old["version"], old["semantic"], old["remote"])
        self._wake.set()
        return {"keyword": "done", "chunks": len(cs), "semantic": semantic}

    def remove(self, material_id: str) -> None:
        """A deleted material: out of both indexes (content_search in the background)."""
        with self.db.tx() as c:
            self._delete_chunks(c, material_id, None)
            for row in c.execute("SELECT version, semantic, remote FROM index_state WHERE material_id=?",
                                 (material_id,)).fetchall():
                self._retire(c, material_id, row["version"], row["semantic"], row["remote"], gone=True)
        self._wake.set()

    def _sent(self, type_id: str) -> bool:
        """Whether materials of this type go to content_search (unknown types do not)."""
        mtype = self.types.types.get(type_id)
        return mtype is not None and mtype.manifest.semantic

    @staticmethod
    def _retire(c: Any, mid: str, version: int, semantic: str, remote: str, gone: bool = False) -> None:
        """Take a version out of content_search; ``gone``: the material was deleted, drop its row once done."""
        if json.loads(remote or "{}"):
            c.execute("UPDATE index_state SET semantic=?, updated_at=? WHERE material_id=? AND version=?",
                      (REMOVING, now_iso(), mid, version))
        elif gone:
            c.execute("DELETE FROM index_state WHERE material_id=? AND version=?", (mid, version))
        elif semantic != REMOVED:
            c.execute("UPDATE index_state SET semantic=?, updated_at=? WHERE material_id=? AND version=?",
                      (REMOVED, now_iso(), mid, version))

    @staticmethod
    def _delete_chunks(c: Any, mid: str, version: int | None) -> None:
        where, args = ("material_id=?", (mid,)) if version is None else ("material_id=? AND version=?", (mid, version))
        c.execute(f"DELETE FROM chunks_fts WHERE rowid IN (SELECT rowid FROM chunks WHERE {where})", args)
        c.execute(f"DELETE FROM chunks WHERE {where}", args)

    def backfill(self) -> int:
        """Index the latest version of materials that have no index yet (imported by an earlier build,
        or approved while the backend was down). Returns how many were indexed."""
        n = 0
        rows = self.db.all("SELECT m.id, m.latest_version FROM materials m LEFT JOIN index_state s"
                           " ON s.material_id=m.id AND s.version=m.latest_version"
                           " WHERE m.status='active' AND s.material_id IS NULL ORDER BY m.id")
        for r in rows:
            try:
                m = self.store.get(MaterialRef(material_id=r["id"], version=r["latest_version"]))
                if self.indexable(m):
                    self.index(m)
                    n += 1
            except Exception as exc:       # one unreadable material must not stop the others
                log.warning("retrieval: %s v%s not indexed: %s", r["id"], r["latest_version"], exc)
                self.db.execute("INSERT OR REPLACE INTO index_state(material_id, version, chunks, semantic, remote,"
                                " attempts, retry_at, error, updated_at) VALUES (?,?,0,?,'{}',0,0,?,?)",
                                (r["id"], r["latest_version"], NONE, type(exc).__name__, now_iso()))
        for r in self.db.all("SELECT DISTINCT s.material_id FROM index_state s JOIN materials m ON m.id=s.material_id"
                             " WHERE m.status='deleted' AND s.semantic<>?", (REMOVING,)):
            self.remove(r["material_id"])
        if self.semantic is not None:
            # types not sent to content_search: drop what an earlier build sent, and do not send them now
            rows = self.db.all("SELECT s.material_id, s.version, s.remote, m.type FROM index_state s"
                               " JOIN materials m ON m.id=s.material_id WHERE s.semantic IN (?,?,?,?,?)",
                               (OFF, PENDING, INDEXING, FAILED, DONE))
            with self.db.tx() as c:
                for r in rows:
                    if not self._sent(r["type"]):
                        c.execute("UPDATE index_state SET semantic=?, updated_at=? WHERE material_id=? AND version=?",
                                  (REMOVING if json.loads(r["remote"] or "{}") else LOCAL, now_iso(),
                                   r["material_id"], r["version"]))
                c.execute("UPDATE index_state SET semantic=? WHERE semantic=?", (PENDING, OFF))
        return n

    # --- content_search in the background ------------------------------------------------------
    def step(self) -> bool:
        """One round of semantic work. True while ingest tasks are running (poll again soon)."""
        if self.semantic is None:
            return False
        if self.semantic.health() is not None:        # also keeps the cached answer fresh for searches
            return False
        try:
            if not self._purge():                     # before sending: our new chunks carry the same store id
                return True
        except SemanticError as exc:
            log.warning("retrieval: removing what an earlier data folder left in content_search: %s", exc)
            return False
        rows = self.db.all("SELECT * FROM index_state WHERE semantic IN (?,?,?,?) ORDER BY updated_at",
                           (PENDING, INDEXING, FAILED, REMOVING))
        now = time.time()
        rows = [r for r in rows if r["semantic"] != FAILED or (r["attempts"] < MAX_ATTEMPTS and r["retry_at"] <= now)]
        if not rows:
            return False
        busy = False
        for r in rows:
            if self._stop.is_set():
                break
            try:
                if r["semantic"] == REMOVING:
                    self._cleanup(r)
                elif r["semantic"] in (PENDING, FAILED):
                    self._submit(r)
                    busy = True
                else:
                    busy = self._poll(r) or busy
            except SemanticError as exc:
                log.warning("retrieval: %s v%s: %s", r["material_id"], r["version"], exc)
                if self.semantic.cached() is not None:
                    break
        return busy

    def _purge(self) -> bool:
        """A new database in a data folder that had one: delete what the earlier one left in content_search
        (its database is gone, so nothing else would). True once done or impossible (SC too old)."""
        assert self.semantic is not None
        row = self.db.one("SELECT value FROM kv WHERE key=?", (PURGE_KEY,))
        if row is None:
            return True
        running = self.semantic.delete_by_meta({"store": row["value"]})
        if running:
            return False
        self.db.execute("DELETE FROM kv WHERE key=?", (PURGE_KEY,))
        if running is None:
            log.info("retrieval: this content_search cannot delete by metadata; entries left by an earlier"
                     " database in this data folder stay there")
        return True

    def _save(self, r: Any, semantic: str, remote: dict[str, Any], **extra: Any) -> None:
        """Store the worker's progress on one version. If the version was retired meanwhile (material
        deleted, or a newer version indexed), the tasks it sent are handed to the cleanup instead."""
        key = (r["material_id"], r["version"])
        with self.db.tx() as c:
            cur = c.execute("SELECT semantic, remote FROM index_state WHERE material_id=? AND version=?", key).fetchone()
            if r["semantic"] != REMOVING and (cur is None or cur["semantic"] in (REMOVING, REMOVED)):
                merged = {**json.loads(cur["remote"] if cur else "{}"), **remote}
                if merged and cur is None:
                    c.execute("INSERT INTO index_state(material_id, version, chunks, semantic, remote, updated_at)"
                              " VALUES (?,?,0,?,?,?)", (*key, REMOVING, json.dumps(merged), now_iso()))
                elif merged:
                    c.execute("UPDATE index_state SET semantic=?, remote=?, updated_at=? WHERE material_id=? AND version=?",
                              (REMOVING, json.dumps(merged), now_iso(), *key))
                return
            cols = {"semantic": semantic, "remote": json.dumps(remote), "updated_at": now_iso(), **extra}
            sets = ", ".join(f"{k}=?" for k in cols)
            c.execute(f"UPDATE index_state SET {sets} WHERE material_id=? AND version=?", (*cols.values(), *key))

    def _submit(self, r: Any) -> None:
        """Send the chunks that are not in content_search yet (all, or those that failed)."""
        assert self.semantic is not None
        remote: dict[str, Any] = json.loads(r["remote"] or "{}")
        head = self.db.one("SELECT type, status FROM materials WHERE id=?", (r["material_id"],))
        chunks = self.db.all("SELECT chunk_id, text, school FROM chunks WHERE material_id=? AND version=?"
                             " ORDER BY rowid", (r["material_id"], r["version"]))
        try:
            for ch in chunks:
                entry = remote.get(ch["chunk_id"])
                if entry and entry["status"] != FAILED:
                    continue
                if entry:                              # a failed task: clear what it left before sending again
                    self.semantic.cleanup(entry["task"])
                task = self.semantic.ingest(ch["text"], f"{APP}/{r['material_id']}/v{r['version']}/{ch['chunk_id']}", {
                    "app": APP, "material_id": r["material_id"], "material_version": r["version"],
                    "material_type": head["type"] if head else "", "school": ch["school"],
                    "chunk_id": ch["chunk_id"], "store": self.store_id,
                })
                remote[ch["chunk_id"]] = {"task": task, "status": INDEXING, "at": time.time()}
        finally:
            running = any(e["status"] == INDEXING for e in remote.values())
            self._save(r, INDEXING if running else r["semantic"], remote)

    def _poll(self, r: Any) -> bool:
        assert self.semantic is not None
        remote: dict[str, Any] = json.loads(r["remote"] or "{}")
        errors = []
        for cid, entry in remote.items():
            if entry["status"] != INDEXING:
                continue
            status, result = self.semantic.task(entry["task"])
            if status == "COMPLETED":
                entry["status"] = DONE
            elif status in ("FAILED", "MISSING") or time.time() - entry["at"] > TASK_TIMEOUT_S:
                entry["status"] = FAILED
                errors.append(f"{cid}: {(result or {}).get('error') if isinstance(result, dict) else status}")
        states = {e["status"] for e in remote.values()}
        unsent = {x["chunk_id"] for x in self.db.all(
            "SELECT chunk_id FROM chunks WHERE material_id=? AND version=?", (r["material_id"], r["version"]))} - set(remote)
        if INDEXING in states:
            self._save(r, INDEXING, remote)
            return True
        if FAILED in states:
            attempts = r["attempts"] + 1
            self._save(r, FAILED, remote, attempts=attempts, retry_at=time.time() + RETRY_AFTER_S,
                       error="; ".join(errors)[:500] or "some chunks failed")
            log.warning("retrieval: %s v%s: semantic indexing failed (attempt %d): %s", r["material_id"], r["version"],
                        attempts, errors[:3])
            return False
        self._save(r, PENDING if unsent else DONE, remote, error=None)
        return bool(unsent)

    def _cleanup(self, r: Any) -> None:
        """Take a retired version out of content_search: one delete-by-meta call, or one cleanup per chunk."""
        assert self.semantic is not None
        remote: dict[str, Any] = json.loads(r["remote"] or "{}")
        running = self.semantic.delete_by_meta({"material_id": r["material_id"], "material_version": r["version"]})
        if running:                                   # some of its ingest tasks are still running: next round
            return
        if running == 0:
            remote = {}
        for cid in list(remote):
            if self.semantic.cleanup(remote[cid]["task"]):
                del remote[cid]
        if remote:
            self._save(r, REMOVING, remote)
            return
        head = self.db.one("SELECT status, type, latest_version FROM materials WHERE id=?", (r["material_id"],))
        if head is None or head["status"] == "deleted":
            self.db.execute("DELETE FROM index_state WHERE material_id=? AND version=?", (r["material_id"], r["version"]))
        else:
            local = r["version"] == head["latest_version"] and not self._sent(head["type"])
            self._save(r, LOCAL if local else REMOVED, remote)

    # --- search ------------------------------------------------------------------------------
    def search(self, query: str, filters: SearchFilters, k: int = 10) -> tuple[list[Hit], str]:
        """Up to ``k`` hits, best first, and the mode used: ``hybrid`` or ``keyword``."""
        if filters.refs is not None and not filters.refs:
            return [], "keyword"
        keyword = self._keyword(query, filters, k * 3)
        semantic = self._semantic(query, filters, k * 3)
        return rrf([keyword, semantic or []])[:k], "keyword" if semantic is None else "hybrid"

    def _scope_sql(self, filters: SearchFilters) -> tuple[str, list[Any]]:
        sql, args = " AND c.school=?", [filters.school]
        if filters.refs is not None:
            sql += " AND (" + " OR ".join("(c.material_id=? AND c.version=?)" for _ in filters.refs) + ")"
            args += [x for ref in filters.refs for x in ref]
        else:
            sql += " AND m.latest_version=c.version AND m.status='active'"
        if filters.types:
            sql += f" AND c.type IN ({','.join('?' for _ in filters.types)})"
            args += list(filters.types)
        return sql, args

    def _keyword(self, query: str, filters: SearchFilters, k: int) -> list[Hit]:
        match = _match(query)
        if match is None:
            return []
        scope, args = self._scope_sql(filters)
        rows = self.db.all("SELECT c.material_id, c.version, c.chunk_id, c.text, c.locator, bm25(chunks_fts) AS rank"
                           " FROM chunks_fts JOIN chunks c ON c.rowid=chunks_fts.rowid"
                           " JOIN materials m ON m.id=c.material_id"
                           f" WHERE chunks_fts MATCH ?{scope} ORDER BY rank LIMIT ?", (match, *args, k))
        return [Hit(r["material_id"], r["version"], r["chunk_id"], r["text"], -float(r["rank"]),
                    json.loads(r["locator"]), ["keyword"]) for r in rows]

    def _semantic(self, query: str, filters: SearchFilters, k: int) -> list[Hit] | None:
        """Hits from content_search, or None when it is not configured or not available."""
        if self.semantic is None or self.semantic.cached() is not None:
            return None
        flt: dict[str, Any] = {"app": APP, "school": filters.school}
        if filters.refs is not None:
            flt["material_id"] = sorted({mid for mid, _ in filters.refs})
        if filters.types:
            flt["material_type"] = list(filters.types)
        try:
            results = self.semantic.search(query, flt, min(max(k, 1), 50))
        except SemanticError as exc:
            log.warning("retrieval: semantic search failed: %s", exc)
            return None
        wanted = set(filters.refs) if filters.refs is not None else None
        hits: list[Hit] = []
        seen: set[tuple[str, int, str]] = set()
        for res in results:
            meta = res.get("meta") or {}
            try:
                key = (str(meta["material_id"]), int(meta["material_version"]), str(meta["chunk_id"]))
            except (KeyError, TypeError, ValueError):
                continue
            if key in seen or (wanted is not None and key[:2] not in wanted):
                continue
            seen.add(key)
            # the local copy is the truth: it exists only for versions that are still indexed
            scope, args = self._scope_sql(SearchFilters(refs=[key[:2]] if wanted is not None else None,
                                                        types=filters.types, school=filters.school))
            row = self.db.one("SELECT c.text, c.locator FROM chunks c JOIN materials m ON m.id=c.material_id"
                              f" WHERE c.material_id=? AND c.version=? AND c.chunk_id=?{scope}", (*key, *args))
            score = float(res.get("score") or 0.0) / 100.0
            if row is not None and score >= SEMANTIC_MIN_SCORE:
                hits.append(Hit(key[0], key[1], key[2], row["text"], score, json.loads(row["locator"]), ["semantic"]))
        return hits

    def match_materials(self, q: str, *, type: str | None = None, school: str = "default",  # noqa: A002
                        limit: int = 50) -> list[str]:
        """``GET /materials?q=``: active materials whose latest version's text matches, best first."""
        match = _match(q)
        if match is None:
            return []
        scope, args = self._scope_sql(SearchFilters(types=[type] if type else None, school=school))
        # bm25() can't be aggregated: best chunks first, then the first chunk of each material
        rows = self.db.all("SELECT c.material_id FROM chunks_fts JOIN chunks c ON c.rowid=chunks_fts.rowid"
                           " JOIN materials m ON m.id=c.material_id"
                           f" WHERE chunks_fts MATCH ?{scope} ORDER BY bm25(chunks_fts) LIMIT ?",
                           (match, *args, min(limit * 20, 5000)))
        return list(dict.fromkeys(r["material_id"] for r in rows))[:limit]

    # --- reading -----------------------------------------------------------------------------
    def chunks(self, material_id: str, version: int) -> list[Chunk]:
        """The indexed chunks of one version, in order."""
        return [Chunk(r["chunk_id"], r["text"], json.loads(r["locator"])) for r in self.db.all(
            "SELECT chunk_id, text, locator FROM chunks WHERE material_id=? AND version=? ORDER BY rowid",
            (material_id, version))]

    def state(self, material_id: str, version: int) -> dict[str, Any]:
        row = self.db.one("SELECT chunks, semantic, error FROM index_state WHERE material_id=? AND version=?",
                          (material_id, version))
        if row is None:
            raise NotFound("index state", {"material_id": material_id, "version": version})
        return dict(row)

    def health(self) -> dict[str, Any]:
        counts = {r["semantic"]: r["n"] for r in self.db.all(
            "SELECT semantic, COUNT(*) AS n FROM index_state GROUP BY semantic")}
        out: dict[str, Any] = {"keyword": "ok", "chunks": self.db.one("SELECT COUNT(*) AS n FROM chunks")["n"]}
        if self.semantic is None:
            return {**out, "semantic": "not_configured"}
        why = self.semantic.cached()
        return {**out, "semantic": "ok" if why is None else "unavailable", "reason": why, "url": self.semantic.url,
                "indexed": counts.get(DONE, 0), "pending": counts.get(PENDING, 0) + counts.get(INDEXING, 0),
                "failed": counts.get(FAILED, 0)}

    def wake(self) -> None:
        self._wake.set()


class ReadOnlyRetrieval:
    """Retrieval as tools see it: search and read, no indexing."""

    def __init__(self, retrieval: Retrieval):
        self._r = retrieval

    def search(self, query: str, filters: SearchFilters, k: int = 10) -> tuple[list[Hit], str]:
        return self._r.search(query, filters, k)

    def chunks(self, material_id: str, version: int) -> list[Chunk]:
        return self._r.chunks(material_id, version)
