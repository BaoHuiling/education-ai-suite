# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""LanceClientWrapper, the embedded vector store behind Content Search.

query() takes the search API's `filter` object and the reranker calibrates on
`similarity = 1 - distance`, so the wrapper must apply the documented filter
semantics and return exact cosine distances.
"""

import numpy as np
import pytest
from datetime import timedelta
from pathlib import Path

from content_search.providers.lancedb_wrapper import lance_client
from content_search.providers.lancedb_wrapper.lance_client import LanceClientWrapper

COLL = "content-search"


@pytest.fixture
def client(tmp_path):
    return LanceClientWrapper(data_dir=str(tmp_path / "lance"))


def _rows(n, dim=16, seed=0):
    rng = np.random.default_rng(seed)
    vecs = rng.normal(size=(n, dim)).astype(np.float32)
    rows = []
    for i in range(n):
        meta = {
            "file_path": f"local://content-search/f{i % 4}.mp4",
            "type": "video" if i % 2 else "image",
            "tags": ["CS101", "physics"] if i % 3 == 0 else ["math"],
            "video_pin_second": i if i % 2 else float(i),   # int and float mixed
            "file_name": f"课堂{i}.mp4",
        }
        if i % 5 == 0:
            meta["only_some"] = "x"
        if i % 4:
            meta["timestamp"] = 100.0 + i                    # some rows lack it
        rows.append({"id": 1000 + i, "vector": vecs[i].tolist(), "meta": meta})
    return rows


def _expected(meta, filters, mode="or"):
    """Reference semantics of the search API's `filter` object."""
    def one(key, v, op="="):
        if key not in meta:
            return False
        have = meta[key]
        if isinstance(have, list):
            return op == "=" and v in have
        return {"=": have == v, ">=": have >= v, "<=": have <= v}[op]

    for key, value in filters.items():
        if key in ("timestamp_start", "timestamp_end"):
            ok = one("timestamp", value, ">=" if key == "timestamp_start" else "<=")
        else:
            values = value if isinstance(value, list) else [value]
            if not values:
                continue
            hits = [one(key, v) for v in values]
            ok = all(hits) if mode == "and" else any(hits)
        if not ok:
            return False
    return True


FILTERS = [
    ({"type": "video"}, "or"),
    ({"type": ["image", "document"]}, "or"),              # scalar field, any of
    ({"tags": ["CS101"]}, "or"),
    ({"tags": ["physics", "math"]}, "or"),                # list field, contains any
    ({"tags": ["CS101", "physics"]}, "and"),              # contains all
    ({"tags": ["CS101", "math"]}, "and"),
    ({"tags": "physics"}, "or"),                          # single value on a list field
    ({"type": "video", "tags": ["math"]}, "or"),          # keys are ANDed
    ({"video_pin_second": 3}, "or"),                      # int vs stored float
    ({"timestamp_start": 110, "timestamp_end": 125}, "or"),
    ({"timestamp_start": 130}, "or"),
    ({"only_some": "x"}, "or"),
    ({"file_name": "课堂3.mp4"}, "or"),
    ({"file_name": "it's"}, "or"),                        # quote is escaped
    ({"missing_key": "x"}, "or"),
    ({"type": "video", "missing_key": ["x", "y"]}, "or"),
    ({"tags": []}, "or"),                                 # empty list: no condition
    ({}, "or"),
]


@pytest.mark.parametrize("filters,mode", FILTERS, ids=[f"{f}-{m}" for f, m in FILTERS])
def test_filter_semantics(client, filters, mode):
    rows = _rows(40)
    client.insert(rows, COLL)
    expected = {str(r["id"]) for r in rows if _expected(r["meta"], filters, mode)}
    got = client.query(COLL, [rows[0]["vector"]], filters, n_results=100, list_filter_mode=mode)
    assert set(got["ids"][0]) == expected


@pytest.mark.parametrize("filters", [f for f, m in FILTERS if m == "or"], ids=str)
def test_get_ids_matches_filter_semantics(client, filters):
    rows = _rows(40)
    client.insert(rows, COLL)
    expected = {str(r["id"]) for r in rows if _expected(r["meta"], filters)}
    got = client.get_ids(COLL, filters)
    assert len(got) == len(expected) and set(got) == expected


def test_distances_are_exact_cosine_and_sorted(client):
    rows = _rows(50)
    client.insert(rows, COLL)
    q = np.random.default_rng(7).normal(size=16).astype(np.float32)
    res = client.query(COLL, [q.tolist()], None, n_results=10)
    mat = np.array([r["vector"] for r in rows])
    cos = mat @ q / (np.linalg.norm(mat, axis=1) * np.linalg.norm(q))
    order = np.argsort(1 - cos)[:10]
    assert res["ids"][0] == [str(rows[i]["id"]) for i in order]
    assert np.allclose(res["distances"][0], (1 - cos)[order], atol=1e-5)


def test_metadata_round_trip_get_and_query_all(client):
    rows = _rows(6)
    client.insert(rows, COLL)
    by_id = {str(r["id"]): r["meta"] for r in rows}
    assert {r["id"]: r["meta"] for r in client.query_all(COLL)} == by_id
    got = client.get([rows[2]["id"]], ["id", "meta", "vector"], COLL)
    assert got[0]["meta"] == rows[2]["meta"]
    assert np.allclose(got[0]["vector"], rows[2]["vector"])


def test_new_metadata_key_after_first_insert(client):
    rows = _rows(4)
    client.insert(rows[:2], COLL)
    late = dict(rows[2], meta={**rows[2]["meta"], "chunk_index": 3})
    client.insert([late], COLL)
    res = client.query(COLL, [late["vector"]], {"chunk_index": 3}, n_results=10)
    assert res["ids"][0] == [str(late["id"])]
    res = client.query(COLL, [late["vector"]], {"chunk_index": [3, 4]}, n_results=10)
    assert res["ids"][0] == [str(late["id"])]          # older rows read NULL: no match
    res = client.query(COLL, [late["vector"]], {"file_name": rows[0]["meta"]["file_name"]}, n_results=10)
    assert res["ids"][0] == [str(rows[0]["id"])]


def test_empty_collection(client):
    assert client.query(COLL, [[0.1] * 16], {"type": "video"}, 5) == {"ids": [[]], "metadatas": [[]], "distances": [[]]}
    assert client.query_all(COLL) == []
    assert client.get(["1"], ["meta"], COLL) == []
    assert client.get_ids(COLL, {"type": "video"}) == []
    assert client.delete(["1"], COLL) == {"delete_count": 1}
    assert client.update_meta(["1"], COLL, {"type": "video"}) == 0
    assert client.count(COLL) == 0
    assert client.ping()


def test_update_meta_keeps_vectors_and_refilters(client):
    rows = _rows(6)
    client.insert(rows, COLL)
    changed = {rows[1]["id"], rows[2]["id"]}

    assert client.update_meta(list(changed) + [999], COLL, {"session_id": "s2", "type": "doc"}, ["tags"]) == 2

    got = {r["id"]: r for r in client.get([r["id"] for r in rows], ["vector"], COLL)}
    for r in rows:
        meta = dict(r["meta"])
        if r["id"] in changed:
            del meta["tags"]
            meta.update(session_id="s2", type="doc")
        assert got[str(r["id"])]["meta"] == meta
        assert np.allclose(got[str(r["id"])]["vector"], r["vector"])
    assert set(client.get_ids(COLL, {"session_id": "s2"})) == {str(i) for i in changed}
    assert set(client.get_ids(COLL, {"type": "doc"})) == {str(i) for i in changed}
    assert not set(client.get_ids(COLL, {"tags": ["math", "CS101"]})) & {str(i) for i in changed}
    assert client.count(COLL) == 6


def test_linked_keys_match_in_queries_only(client):
    rows = _rows(4)
    for r in rows:
        r["meta"]["session_id"] = f"own{r['id']}"
    client.insert(rows, COLL)
    q = [rows[0]["vector"]]
    linked, own = str(rows[1]["id"]), str(rows[2]["id"])
    assert client.query(COLL, q, {"session_id": "b"}, 10)["ids"][0] == []

    client.update_meta([rows[1]["id"]], COLL, {"linked_session_ids": ["b", "c"], "linked_tags": ["extra"]})

    assert set(client.query(COLL, q, {"session_id": ["b", f"own{rows[2]['id']}"]}, 10)["ids"][0]) == {linked, own}
    assert client.query(COLL, q, {"tags": "extra"}, 10)["ids"][0] == [linked]
    assert client.query(COLL, q, {"tags": ["extra", "math"]}, 10, list_filter_mode="and")["ids"][0] == [linked]
    assert client.get_ids(COLL, {"session_id": "b"}) == []


def test_wrappers_share_one_handle_per_data_dir(tmp_path):
    """Indexer and retriever each create a wrapper in the ingest process; a
    delete through one must be visible through the other at once."""
    d = str(tmp_path / "lance")
    reader = LanceClientWrapper(data_dir=d)              # before the table exists
    writer = LanceClientWrapper(data_dir=d)
    rows = _rows(20)
    writer.insert(rows, COLL)
    first = reader.query(COLL, [rows[0]["vector"]], None, 1)["ids"][0][0]
    writer.delete([first], COLL)
    assert first not in reader.query(COLL, [rows[0]["vector"]], None, 20)["ids"][0]
    assert reader._table(COLL) is writer._table(COLL)


def test_maintain_builds_index_and_keeps_exact_results(client, monkeypatch):
    monkeypatch.setattr(lance_client, "_INDEX_MIN_ROWS", 500)
    rows = _rows(600)
    client.insert(rows, COLL)
    q = rows[5]["vector"]
    flt = {"tags": ["math"]}
    flat = client.query(COLL, [q], flt, 15)
    client.delete([rows[1]["id"], rows[2]["id"]], COLL)
    client.maintain(COLL)
    assert client._shared.indexed[COLL]
    indexed = client.query(COLL, [q], flt, 15)
    expected = [i for i in flat["ids"][0] if i not in (str(rows[1]["id"]), str(rows[2]["id"]))]
    assert indexed["ids"][0][:len(expected)] == expected
    assert client.count(COLL) == 598


SESSION_KEYS = ("session_id", "session_name", "artifact", "project", "ingested_at", "source")
BOTH_SOURCES = ["class-session", "topic-search"]


def _artifact_key(session_id, artifact):
    return f"local://content-search/class-sessions/{session_id}/{artifact}.txt"


def _session_rows(session_id, name, artifact="transcript", n=3, seed=1):
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        if artifact == "topics":
            meta = {"source": "topic-search", "session_id": session_id,
                    "topic": f"topic {i}", "start_time": float(i), "end_time": i + 1.0}
        else:
            meta = {"source": "class-session", "session_id": session_id,
                    "session_name": f"{name}_{session_id}", "project": "classroom",
                    "artifact": artifact, "tags": [], "type": "document",
                    "ingested_at": "2026-12-22T10:00:00+00:00",
                    "file_path": _artifact_key(session_id, artifact), "chunk_index": i}
        rows.append({"id": f"{session_id}:{artifact}:{seed}:{i}",
                     "vector": rng.normal(size=16).astype(np.float32).tolist(), "meta": meta})
    return rows


def _replace(client, filters, rows):
    """What a re-ingest does to the vector store: drop the old rows, add the new ones."""
    client.delete(client.get_ids(COLL, filters), COLL)
    client.insert(rows, COLL)


def test_session_columns_are_added_to_an_existing_table(tmp_path, monkeypatch):
    d = str(tmp_path / "lance")
    legacy = _rows(10)
    LanceClientWrapper(data_dir=d).insert(legacy, COLL)
    monkeypatch.setattr(lance_client._SharedDB, "_registry", {})

    client = LanceClientWrapper(data_dir=d)
    rows = _session_rows("s1", "Algebra")
    client.insert(rows, COLL)

    cols = client._meta_columns(client._table(COLL))
    assert {lance_client._col_name(k) for k in SESSION_KEYS} <= set(cols)
    assert sorted(client.get_ids(COLL, {"session_id": "s1"})) == sorted(r["id"] for r in rows)
    assert len(client.get_ids(COLL, {"artifact": "transcript", "project": "classroom"})) == 3
    assert client.get_ids(COLL, {"session_name": "Algebra"}) == []
    by_id = {r["id"]: r["meta"] for r in client.query_all(COLL)}
    assert all(by_id[str(r["id"])] == r["meta"] for r in legacy)


def test_reprocessing_and_resegmenting_keep_row_counts(client):
    client.insert(_rows(10), COLL)
    for artifact in ("transcript", "summary", "topics"):
        client.insert(_session_rows("s1", "Algebra", artifact), COLL)
    before = client.count(COLL)

    for seed in range(2, 5):
        for artifact in ("transcript", "summary"):
            _replace(client, {"file_path": _artifact_key("s1", artifact)},
                     _session_rows("s1", "Algebra", artifact, seed=seed))
        _replace(client, {"session_id": "s1", "source": "topic-search"},
                 _session_rows("s1", "Algebra", "topics", seed=seed))

    assert client.count(COLL) == before
    assert len(client.get_ids(COLL, {"session_id": "s1", "source": "topic-search"})) == 3
    assert len(client.get_ids(COLL, {"session_id": "s1", "source": "class-session"})) == 6


def test_deleting_a_session_spares_another_with_the_same_name(client):
    for session_id in ("s1", "s2"):
        for artifact in ("transcript", "topics"):
            client.insert(_session_rows(session_id, "Algebra", artifact), COLL)
    names = {m["meta"].get("session_name") for m in client.query_all(COLL)} - {None}
    assert names == {"Algebra_s1", "Algebra_s2"}
    s2 = sorted(client.get_ids(COLL, {"session_id": "s2"}))

    client.delete(client.get_ids(COLL, {"session_id": "s1", "source": BOTH_SOURCES}), COLL)

    assert client.get_ids(COLL, {"session_id": "s1"}) == []
    assert sorted(client.get_ids(COLL, {"session_id": "s2"})) == s2 and len(s2) == 6


def _disk_bytes(data_dir):
    return sum(p.stat().st_size for p in Path(data_dir).rglob("*") if p.is_file())


@pytest.mark.filterwarnings("ignore:optimize\\(cleanup_older_than=0\\):UserWarning")
def test_maintenance_keeps_disk_bounded_under_repeated_reingest(client, monkeypatch):
    monkeypatch.setattr(lance_client, "_CLEANUP_OLDER_THAN", timedelta(0))
    client.insert(_rows(50), COLL)
    client.insert(_session_rows("s1", "Algebra", n=20), COLL)
    tbl = client._table(COLL)
    sizes, versions = [], []
    for seed in range(2, 12):
        _replace(client, {"file_path": _artifact_key("s1", "transcript")},
                 _session_rows("s1", "Algebra", n=20, seed=seed))
        client.maintain(COLL)
        sizes.append(_disk_bytes(client.data_dir))
        versions.append(len(tbl.list_versions()))

    assert client.count(COLL) == 70
    assert max(versions) == versions[0]
    assert sizes[-1] <= sizes[0] * 1.1


def test_failed_maintenance_is_retried_next_cycle(client, monkeypatch):
    client.insert(_rows(5), COLL)
    shared = client._shared
    calls = []

    def locked_once(name):
        calls.append(name)
        if len(calls) == 1:
            raise PermissionError("[WinError 32] The process cannot access the file")

    monkeypatch.setattr(shared, "maintain", locked_once)
    shared._maintain_dirty()
    assert COLL in shared._dirty
    shared._maintain_dirty()
    assert calls == [COLL, COLL] and COLL not in shared._dirty


def test_a_key_in_absent_keeps_rows_that_have_it_out(client):
    rows = _rows(6)
    for r in rows[:2]:
        r["meta"]["app"] = "edu-agents"
    client.insert(rows, COLL)
    q = [rows[0]["vector"]]
    app_ids = {str(r["id"]) for r in rows[:2]}
    assert not app_ids & set(client.query(COLL, q, None, 10, absent=("app",))["ids"][0])
    assert set(client.query(COLL, q, {"type": "image"}, 10, absent=("app",))["ids"][0]) == {
        str(r["id"]) for r in rows[2:] if r["meta"]["type"] == "image"}
    assert set(client.query(COLL, q, {"app": "edu-agents"}, 10)["ids"][0]) == app_ids
    # a collection that never had the key: nothing to keep out
    client.insert(_rows(3, seed=1), "other")
    assert len(client.query("other", [rows[0]["vector"]], None, 10, absent=("app",))["ids"][0]) == 3
