# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One-off import of a ChromaDB index left by an earlier release.

chroma.sqlite3 is read with the standard sqlite3 module (chromadb is no longer
installed). The fixture builds the tables Chroma 1.x writes, with the columns
it has, so the test needs no chromadb either.
"""

import json
import os
import sqlite3

import pytest

from content_search.providers.file_ingest_and_retrieve import chroma_import
from content_search.providers.file_ingest_and_retrieve.chroma_import import ChromaImport, read_chroma_index

VISUAL = "content-search"
DOCS = "content-search_documents"


def _make_chroma(path, collections):
    """collections: {name: [(embedding_id, metadata)]} -> a Chroma 1.x chroma.sqlite3."""
    os.makedirs(path, exist_ok=True)
    con = sqlite3.connect(os.path.join(path, "chroma.sqlite3"))
    con.executescript("""
        CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT, dimension INTEGER, database_id TEXT,
                                  config_json_str TEXT, schema_str TEXT);
        CREATE TABLE segments (id TEXT PRIMARY KEY, type TEXT, scope TEXT, collection TEXT);
        CREATE TABLE embeddings (id INTEGER PRIMARY KEY, segment_id TEXT, embedding_id TEXT, seq_id BLOB,
                                 created_at TIMESTAMP);
        CREATE TABLE embedding_metadata (id INTEGER, key TEXT, string_value TEXT, int_value INTEGER,
                                         float_value REAL, bool_value INTEGER);
        CREATE TABLE embedding_metadata_array (id INTEGER, key TEXT, string_value TEXT, int_value INTEGER,
                                               float_value REAL, bool_value INTEGER);
    """)
    rid = 0
    for n, (name, rows) in enumerate(collections.items()):
        cid, vseg, mseg = f"c{n}", f"v{n}", f"m{n}"
        con.execute("INSERT INTO collections VALUES (?, ?, 4, 'db', '{}', '{}')", (cid, name))
        con.execute("INSERT INTO segments VALUES (?, 'urn:chroma:segment/vector/hnsw-local-persisted', 'VECTOR', ?)", (vseg, cid))
        con.execute("INSERT INTO segments VALUES (?, 'urn:chroma:segment/metadata/sqlite', 'METADATA', ?)", (mseg, cid))
        for eid, meta in rows:
            rid += 1
            con.execute("INSERT INTO embeddings VALUES (?, ?, ?, ?, '2026-01-01')", (rid, mseg, eid, rid))
            for key, value in meta.items():
                values = value if isinstance(value, list) else [value]
                table = "embedding_metadata_array" if isinstance(value, list) else "embedding_metadata"
                for v in values:
                    cols = (v if isinstance(v, str) else None,
                            v if isinstance(v, int) and not isinstance(v, bool) else None,
                            v if isinstance(v, float) else None,
                            int(v) if isinstance(v, bool) else None)
                    con.execute(f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?)", (rid, key, *cols))
    con.commit()
    con.close()


VIDEO = "local://content-search/runs/r1/raw/video/lesson.mp4"
IMAGE = "local://content-search/runs/r1/raw/image/board.png"
GONE = "local://content-search/runs/r1/raw/image/deleted-before-upgrade.png"
PDF = "local://content-search/runs/r1/raw/document/notes.pdf"
SUMMARY = "local://content-search/runs/r1/derived/video/lesson.mp4/chunksum-v1/summaries/chunk_0001/summary.txt"


def _frame(sec):
    return {"file_path": VIDEO, "file_name": "lesson.mp4", "type": "video", "tags": ["CS101", "physics"],
            "video_pin_second": sec, "video_start_second": max(0.0, sec - 3.5), "video_end_second": sec + 3.5}


LEGACY = {
    VISUAL: [
        ("11", _frame(0.0)), ("12", _frame(0.5)),
        ("13", {"file_path": IMAGE, "file_name": "board.png", "type": "image", "tags": ["math"]}),
        ("14", {"file_path": GONE, "file_name": "gone.png", "type": "image", "tags": ["math"]}),
    ],
    DOCS: [
        ("21", {"file_path": PDF, "type": "document", "tags": ["CS101"], "chunk_index": 0,
                "chunk_text": "Newton's first law", "doc_page_number": 1, "doc_filetype": "application/pdf"}),
        ("22", {"file_path": SUMMARY, "type": "document", "chunk_text": "A teacher explains forces.",
                "summary_key": "runs/r1/derived/video/lesson.mp4/chunksum-v1/summaries/chunk_0001/summary.txt",
                "file_key": "runs/r1/raw/video/lesson.mp4", "start_time": 0.0, "end_time": 30.0,
                "chunk_index": 1, "reused": False, "tags": ["CS101"]}),
        ("23", {"type": "document", "chunk_text": "independent text", "chunk_index": 0}),
        # A row from before chunk_text existed: the file is parsed again.
        ("24", {"file_path": "local://content-search/old.docx", "type": "document", "chunk_index": 0,
                "doc_page_number": 2, "tags": ["old"]}),
    ],
}


class FakeIndexer:
    visual_collection_name = VISUAL
    document_collection_name = DOCS

    def __init__(self):
        self.visual_id_map, self.document_id_map, self.video_summary_id_map = {}, {}, {}
        self.restored = []

    def restore_documents(self, items):
        for node_id, meta in items:
            self.restored.append((node_id, meta))
            self.document_id_map.setdefault(meta.get("file_path", "__independent_text__"), []).append(int(node_id))


@pytest.fixture
def env(tmp_path):
    legacy = str(tmp_path / "chroma")
    marker = str(tmp_path / "lance")
    os.makedirs(marker)
    _make_chroma(legacy, LEGACY)
    indexer = FakeIndexer()
    ingested = []
    stored = {"runs/r1/raw/video/lesson.mp4", "runs/r1/raw/image/board.png", "old.docx"}

    def ingest_file(bucket, key, meta):
        ingested.append((bucket, key, meta))
        fp = f"local://{bucket}/{key}"
        if key.endswith(".docx"):
            indexer.document_id_map[fp] = [99]
            return {"document": {"insert_count": 1}}
        indexer.visual_id_map[fp] = [98]
        return {"visual": {"insert_count": 1}}

    def make():
        return ChromaImport(indexer, legacy, marker, ingest_file, lambda b, k: k in stored)

    return make, indexer, ingested, marker


def test_reads_ids_metadata_types_and_arrays(tmp_path):
    _make_chroma(str(tmp_path), LEGACY)
    got = read_chroma_index(str(tmp_path / "chroma.sqlite3"))
    assert got[VISUAL][0] == ("11", _frame(0.0))
    assert got[DOCS][1] == LEGACY[DOCS][1]
    assert isinstance(got[DOCS][1][1]["reused"], bool)
    assert isinstance(got[DOCS][0][1]["chunk_index"], int)


def test_import_re_embeds_text_rows_and_re_ingests_files(env):
    make, indexer, ingested, marker = env
    imp = make()
    assert imp.pending()
    imp.run()

    # Text rows keep their id and full metadata; only the vector is recomputed.
    assert [r[0] for r in indexer.restored] == ["21", "22", "23"]
    assert indexer.restored[1][1] == LEGACY[DOCS][1][1]

    # Visual files go through the normal ingest path once each, with the
    # file's metadata minus the per-frame keys; the parsed-again document
    # loses its per-chunk keys.
    by_key = {k: m for _, k, m in ingested}
    assert set(by_key) == {"runs/r1/raw/video/lesson.mp4", "runs/r1/raw/image/board.png", "old.docx"}
    assert by_key["runs/r1/raw/video/lesson.mp4"] == {"file_path": VIDEO, "file_name": "lesson.mp4",
                                                       "type": "video", "tags": ["CS101", "physics"]}
    assert by_key["old.docx"] == {"file_path": "local://content-search/old.docx", "type": "document", "tags": ["old"]}

    status = json.load(open(os.path.join(marker, chroma_import.MARKER_NAME), encoding="utf-8"))
    assert status["state"] == "done"
    assert status["documents_rows"] == 3 and status["visual_files"] == 2 and status["document_files"] == 1
    assert status["skipped_missing_files"] == [GONE]
    assert not imp.pending()


def test_runs_once(env):
    make, indexer, ingested, _ = env
    make().run()
    n = len(ingested)
    again = make()
    assert again.start() is None
    assert again.status["state"] == "done"
    assert len(ingested) == n


def test_resume_skips_what_is_already_imported(env):
    make, indexer, ingested, _ = env
    indexer.document_id_map[PDF] = [21]
    indexer.visual_id_map[VIDEO] = [1, 2]
    make().run()
    assert [r[0] for r in indexer.restored] == ["22", "23"]
    assert "runs/r1/raw/video/lesson.mp4" not in {k for _, k, _ in ingested}


def test_files_deleted_before_or_during_import_stay_deleted(env):
    make, indexer, ingested, _ = env
    make().forget(IMAGE)              # recorded on disk ...
    make().forget(SUMMARY)
    make().run()                      # ... so a later (resumed) run honours it
    assert "runs/r1/raw/image/board.png" not in {k for _, k, _ in ingested}
    assert "22" not in [r[0] for r in indexer.restored]


def test_rows_deleted_by_metadata_before_or_during_import_stay_deleted(env):
    make, indexer, ingested, _ = env
    make().forget_matching({"tags": ["CS101"]})   # recorded on disk too
    make().run()
    assert [r[0] for r in indexer.restored] == ["23"]
    assert {k for _, k, _ in ingested} == {"runs/r1/raw/image/board.png", "old.docx"}


def test_cancel_after_delete_all(env):
    make, indexer, ingested, marker = env
    imp = make()
    imp.cancel()
    assert not imp.pending()
    assert make().start() is None
    assert ingested == [] and indexer.restored == []


def test_nothing_to_import(tmp_path):
    imp = ChromaImport(FakeIndexer(), str(tmp_path / "no-chroma"), str(tmp_path), None, None)
    assert imp.start() is None
    assert imp.status == {"state": "none"}
    imp = ChromaImport(FakeIndexer(), None, str(tmp_path), None, None)
    assert not imp.pending()


def test_unreadable_legacy_index_is_left_for_next_start(tmp_path):
    legacy = tmp_path / "chroma"
    legacy.mkdir()
    (legacy / "chroma.sqlite3").write_bytes(b"not a database")
    imp = ChromaImport(FakeIndexer(), str(legacy), str(tmp_path), None, None)
    imp.run()
    assert imp.status["state"] == "failed"
    assert imp.pending()
