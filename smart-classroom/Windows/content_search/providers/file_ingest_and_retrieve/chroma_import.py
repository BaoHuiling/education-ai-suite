#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# One-off import of the index an earlier release kept in ChromaDB.
#
# The legacy chroma.sqlite3 is read with the standard sqlite3 module (chromadb
# is no longer installed). It holds every row's id and metadata but not the
# vectors, which lived in Chroma's HNSW files, so the vectors are recomputed:
#
# - document collection: every row (document chunk, video summary, raw text)
#   carries `chunk_text`, the exact text that was embedded. It is embedded again
#   and stored with the same id and metadata. No parsing, no VLM.
# - visual collection: video frames and images are re-embedded from the stored
#   file through the normal ingest path, with the file's original metadata.
#
# Runs in a background thread of the ingest service, so search works (on what
# has been imported so far) while it runs. A marker file in the LanceDB data
# dir records the result; the legacy directory is left untouched.
#

import json
import logging
import os
import sqlite3
import threading
import time


logger = logging.getLogger(__name__)

MARKER_NAME = "chroma_import.json"
FORGOTTEN_NAME = "chroma_import.forgotten"
FORGOTTEN_FILTERS_NAME = "chroma_import.forgotten_filters"
# Per-frame keys the indexer sets on top of the file's metadata.
_FRAME_KEYS = ("video_pin_second", "video_start_second", "video_end_second")
_EMBED_BATCH = 64


def _split_local_uri(file_path):
    """("bucket", "key") from "local://bucket/key", or (None, None)."""
    if not file_path.startswith("local://"):
        return None, None
    bucket, _, key = file_path[len("local://"):].partition("/")
    return (bucket, key) if bucket and key else (None, None)


def _matches(meta, filters):
    """Whether `meta` matches the search API's `filter` object (lance_client._filter_sql, "or" mode)."""
    for key, value in filters.items():
        if key in ("timestamp_start", "timestamp_end"):
            ts = meta.get("timestamp")
            if not isinstance(ts, (int, float)) or (ts < value if key == "timestamp_start" else ts > value):
                return False
            continue
        values = value if isinstance(value, list) else [value]
        if not values:
            continue
        have = meta.get(key)
        have = have if isinstance(have, list) else [have]
        if not any(v in have for v in values):
            return False
    return True


def read_chroma_index(sqlite_path):
    """{collection name: [(id, metadata dict), ...]} from a Chroma 1.x chroma.sqlite3."""
    con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    try:
        segs = con.execute(
            "SELECT c.name, s.id FROM collections c JOIN segments s ON s.collection = c.id "
            "WHERE s.scope = 'METADATA'"
        ).fetchall()
        out = {}
        for coll, seg in segs:
            rows = con.execute(
                "SELECT id, embedding_id FROM embeddings WHERE segment_id = ? ORDER BY id", (seg,)
            ).fetchall()
            metas = {rid: {} for rid, _ in rows}

            def _value(s, i, f, b):
                if s is not None:
                    return s
                if i is not None:
                    return int(i)
                if f is not None:
                    return float(f)
                if b is not None:
                    return bool(b)
                return None

            for rid, key, s, i, f, b in con.execute(
                "SELECT m.id, m.key, m.string_value, m.int_value, m.float_value, m.bool_value "
                "FROM embedding_metadata m JOIN embeddings e ON e.id = m.id WHERE e.segment_id = ?", (seg,)
            ):
                if not key.startswith("chroma:"):
                    metas[rid][key] = _value(s, i, f, b)
            try:
                arrays = con.execute(
                    "SELECT a.id, a.key, a.string_value, a.int_value, a.float_value, a.bool_value "
                    "FROM embedding_metadata_array a JOIN embeddings e ON e.id = a.id "
                    "WHERE e.segment_id = ? ORDER BY a.rowid", (seg,)
                ).fetchall()
            except sqlite3.OperationalError:   # Chroma releases before array metadata
                arrays = []
            for rid, key, s, i, f, b in arrays:
                metas[rid].setdefault(key, []).append(_value(s, i, f, b))
            out[coll] = [(eid, metas[rid]) for rid, eid in rows]
        return out
    finally:
        con.close()


class ChromaImport:
    """Imports a legacy Chroma index into the indexer's (LanceDB) collections.

    ingest_file(bucket, key, meta) and file_exists(bucket, key) are supplied by
    the ingest service, so visual files take exactly the normal ingest path.
    """

    def __init__(self, indexer, legacy_dir, marker_dir, ingest_file, file_exists):
        self.indexer = indexer
        self.legacy_dir = legacy_dir
        self.marker_path = os.path.join(marker_dir, MARKER_NAME)
        self._forgotten_path = os.path.join(marker_dir, FORGOTTEN_NAME)
        self._forgotten_filters_path = os.path.join(marker_dir, FORGOTTEN_FILTERS_NAME)
        self._ingest_file = ingest_file
        self._file_exists = file_exists
        self._forgotten = set()
        try:
            with open(self._forgotten_path, encoding="utf-8") as f:
                self._forgotten = {line.strip() for line in f if line.strip()}
        except OSError:
            pass
        self._forgotten_filters = []
        try:
            with open(self._forgotten_filters_path, encoding="utf-8") as f:
                self._forgotten_filters = [json.loads(line) for line in f if line.strip()]
        except (OSError, ValueError):
            pass
        self._stopped = False
        self._lock = threading.Lock()
        self.status = {"state": "idle"}

    # Called by the delete endpoints, so a file deleted while the import runs
    # (or before an interrupted import resumes) is not brought back.
    def forget(self, file_path):
        if not self.pending():
            return
        with self._lock:
            if file_path in self._forgotten:
                return
            self._forgotten.add(file_path)
            try:
                with open(self._forgotten_path, "a", encoding="utf-8") as f:
                    f.write(f"{file_path}\n")
            except OSError as e:
                logger.warning(f"[import] Could not record deleted file {file_path}: {e}")

    def forget_matching(self, filters):
        """Like forget(), for every row whose metadata matches `filters` (delete_by_meta)."""
        if not self.pending():
            return
        with self._lock:
            if filters in self._forgotten_filters:
                return
            self._forgotten_filters.append(filters)
            try:
                with open(self._forgotten_filters_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(filters, ensure_ascii=False) + "\n")
            except OSError as e:
                logger.warning(f"[import] Could not record deleted filter {filters}: {e}")

    def cancel(self):
        """Stop and never resume (the whole index was cleared on purpose)."""
        if not self.pending():
            return
        self._stopped = True
        self._write_marker({"state": "cancelled", "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")})

    def _write_marker(self, status):
        self.status = status
        try:
            with open(self.marker_path, "w", encoding="utf-8") as f:
                json.dump(status, f, indent=2, ensure_ascii=False)
        except OSError as e:
            logger.warning(f"[import] Could not write {self.marker_path}: {e}")

    def _skip(self, file_path, meta=None):
        with self._lock:
            return (self._stopped or file_path in self._forgotten
                    or (meta is not None and any(_matches(meta, f) for f in self._forgotten_filters)))

    def pending(self):
        """True if there is a legacy index that has not been imported yet."""
        if not self.legacy_dir or os.path.exists(self.marker_path):
            return False
        return os.path.isfile(os.path.join(self.legacy_dir, "chroma.sqlite3"))

    def start(self):
        if os.path.exists(self.marker_path):
            try:
                with open(self.marker_path, encoding="utf-8") as f:
                    self.status = json.load(f)
            except (OSError, ValueError):
                self.status = {"state": "done"}
            return None
        if not self.pending():
            self.status = {"state": "none"}
            return None
        t = threading.Thread(target=self.run, name="chroma-import", daemon=True)
        t.start()
        return t

    def run(self):
        try:
            self._run()
        except Exception as e:
            # Left for the next start, which resumes where this one stopped.
            self.status = {"state": "failed", "error": f"{type(e).__name__}: {e}"}
            logger.exception(f"[import] Import of the ChromaDB index failed: {e}")

    def _run(self):
        t0 = time.monotonic()
        sqlite_path = os.path.join(self.legacy_dir, "chroma.sqlite3")
        self.status = {"state": "running", "legacy_dir": self.legacy_dir}
        logger.info(f"[import] Importing the ChromaDB index from {self.legacy_dir} ...")
        legacy = read_chroma_index(sqlite_path)   # read-only; the legacy dir is never modified

        stats = {"documents_rows": 0, "visual_files": 0, "document_files": 0,
                 "skipped_missing_files": [], "failed_files": []}
        doc_rows = legacy.get(self.indexer.document_collection_name, [])
        reparse = self._import_documents(doc_rows, stats)
        files = self._visual_files(legacy.get(self.indexer.visual_collection_name, []))
        files.update(reparse)
        for file_path, meta in files.items():
            if self._stopped:
                break
            self._import_file(file_path, meta, stats)

        if self._stopped:
            logger.info("[import] Cancelled.")
            return
        stats.update(state="done", seconds=round(time.monotonic() - t0, 1),
                     legacy_dir=self.legacy_dir, finished_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
        self._write_marker(stats)
        logger.info(
            f"[import] Done in {stats['seconds']}s: {stats['documents_rows']} text rows, "
            f"{stats['visual_files']} visual and {stats['document_files']} document files re-embedded, "
            f"{len(stats['skipped_missing_files'])} missing, {len(stats['failed_files'])} failed."
        )

    def _import_documents(self, rows, stats):
        """Re-embed rows that carry chunk_text; return {file_path: meta} to re-ingest for the rest."""
        have = {str(i) for ids in self.indexer.document_id_map.values() for i in ids}
        have |= {str(i) for ids in self.indexer.video_summary_id_map.values() for i in ids}
        todo, reparse = [], {}
        for rid, meta in rows:
            if rid in have:
                continue
            fp = meta.get("file_path")
            if self._skip(fp, meta):
                continue
            if isinstance(meta.get("chunk_text"), str) and meta["chunk_text"]:
                todo.append((rid, meta))
            elif fp and fp not in reparse:
                base = {k: v for k, v in meta.items()
                        if k not in ("chunk_index", "chunk_text") and not k.startswith("doc_")}
                reparse[fp] = base
        for start in range(0, len(todo), _EMBED_BATCH):
            if self._stopped:
                break
            batch = [(rid, meta) for rid, meta in todo[start:start + _EMBED_BATCH]
                     if not self._skip(meta.get("file_path"), meta)]
            if batch:
                self.indexer.restore_documents(batch)
                stats["documents_rows"] += len(batch)
        return reparse

    def _visual_files(self, rows):
        files = {}
        for _, meta in rows:
            fp = meta.get("file_path")
            if fp and fp not in self.indexer.visual_id_map and fp not in files:
                files[fp] = {k: v for k, v in meta.items() if k not in _FRAME_KEYS}
        return files

    def _import_file(self, file_path, meta, stats):
        if self._skip(file_path, meta) or file_path in self.indexer.visual_id_map \
                or file_path in self.indexer.document_id_map:
            return
        bucket, key = _split_local_uri(file_path)
        if not bucket or not self._file_exists(bucket, key):
            stats["skipped_missing_files"].append(file_path)
            logger.warning(f"[import] {file_path} is not in storage any more, skipped.")
            return
        try:
            res = self._ingest_file(bucket, key, dict(meta))
            kind = "visual_files" if "visual" in (res or {}) else "document_files"
            stats[kind] += 1
            logger.info(f"[import] Re-embedded {file_path}.")
        except Exception as e:
            stats["failed_files"].append(file_path)
            logger.error(f"[import] Re-embedding {file_path} failed: {e}")
