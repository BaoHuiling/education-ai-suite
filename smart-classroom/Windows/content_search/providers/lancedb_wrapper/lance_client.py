#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# Vector store for Content Search, backed by an embedded LanceDB database:
# no server process and no port, the data lives in LANCE_DATA_DIR.
#
# The public methods and return shapes are the ones the indexer, retriever and
# reranker use:
#   ping, load_collection, create_collection, insert, delete, get, query, query_all
# query() takes the search API's `filter` object as is and turns it into a
# LanceDB SQL filter (_filter_sql), using the table schema to tell list columns
# from scalar ones.
#
# Storage layout, one Lance table per collection:
#   id         string
#   vector     fixed_size_list<float32>[dim]   (dim taken from the first insert)
#   meta_json  string                          (the full metadata, exact round trip)
#   m_<key>    one column per scalar / list metadata key, used for filtering;
#              added when a new key shows up (old rows read it as NULL)
#

import json
import logging
import os
import re
import threading
import time
from datetime import timedelta

import lancedb
import pyarrow as pa

logger = logging.getLogger(__name__)

_MAX_BATCH_SIZE = 5000
_ID_CHUNK = 1000
_COL_PREFIX = "m_"


def _env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


# Every add/delete writes a new table version; maintenance compacts the
# fragments, drops deleted rows and prunes versions older than this. Readers
# still on an older version keep working until then.
_CLEANUP_OLDER_THAN = timedelta(minutes=_env_float("LANCE_CLEANUP_MINUTES", 10))
# How often the background maintenance runs, if anything was written since.
_MAINTAIN_INTERVAL_S = _env_float("LANCE_MAINTAIN_INTERVAL_S", 600)
# Below this many rows an exact (flat) scan is fast enough; from here on a
# vector index is built during maintenance. Flat search at 100k rows of
# 512-d vectors takes ~65 ms, with the index ~2-8 ms.
_INDEX_MIN_ROWS = int(_env_float("LANCE_INDEX_MIN_ROWS", 50000))
# With an index, re-rank refine_factor * k candidates by exact distance, so the
# distances the reranker calibrates on stay exact and filtered recall stays 1.0.
_REFINE_FACTOR = int(_env_float("LANCE_REFINE_FACTOR", 2))
# Searches on these keys also match the list in the paired key: the class
# sessions attached to an existing file (session_artifact_service) live there.
_LINKED_KEYS = {"session_id": "linked_session_ids", "tags": "linked_tags"}


def _col_name(key: str) -> str:
    """SQL-safe column name for a metadata key (injective)."""
    return _COL_PREFIX + re.sub(r"[^0-9A-Za-z]", lambda m: f"_{ord(m.group()):x}_", key)


def _arrow_type(value):
    """Arrow type used for a metadata value, or None if it is not filterable."""
    if isinstance(value, bool):
        return pa.bool_()
    if isinstance(value, (int, float)):
        return pa.float64()          # int and float compare numerically
    if isinstance(value, str):
        return pa.string()
    if isinstance(value, (list, tuple)):
        if not value:
            return pa.list_(pa.string())
        inner = _arrow_type(value[0])
        if inner is None or pa.types.is_list(inner):
            return None
        return pa.list_(inner)
    return None


def _coerce(value, typ):
    """Value converted to the column type, or None if it does not fit."""
    if value is None:
        return None
    t = _arrow_type(value)
    if t is None or t != typ:
        if typ == pa.list_(pa.string()) and isinstance(value, (list, tuple)) and not value:
            return []
        return None
    if pa.types.is_floating(typ):
        return float(value)
    if pa.types.is_list(typ):
        if any(_arrow_type(v) != typ.value_type for v in value):
            return None
        if pa.types.is_floating(typ.value_type):
            return [float(v) for v in value]
        return list(value)
    return value


def _lit(v) -> str:
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(float(v))
    if isinstance(v, str):
        return "'" + v.replace("'", "''") + "'"
    raise ValueError(f"Unsupported filter value: {v!r}")


def _id_list(ids) -> str:
    return "id IN (" + ",".join(_lit(str(i)) for i in ids) + ")"


def _cond(cols, key, value, op="="):
    """SQL for one metadata condition.

    A list column (e.g. tags) matches if the stored list contains the value; a
    scalar column compares. A key with no column, or a range on a list column,
    matches nothing. Rows that lack the key hold NULL, which never matches.
    """
    name = _col_name(key)
    typ = cols.get(name)
    if typ is None:
        return "FALSE"
    if pa.types.is_list(typ):
        return f"array_has(`{name}`, {_lit(value)})" if op == "=" else "FALSE"
    return f"`{name}` {op} {_lit(value)}"


def _filter_sql(filters, cols, list_filter_mode="or", linked=False):
    """LanceDB SQL for the search API's `filter` object, or None for no filter.

    Different keys are ANDed. timestamp_start / timestamp_end bound the
    `timestamp` field. A list value matches if any of its values matches
    (list_filter_mode "and": all of them); an empty list adds no condition.
    With `linked`, a key in _LINKED_KEYS also matches its linked list.
    """
    conds = []
    for key, value in (filters or {}).items():
        if key in ("timestamp_start", "timestamp_end"):
            conds.append(_cond(cols, "timestamp", value, ">=" if key == "timestamp_start" else "<="))
            continue
        values = value if isinstance(value, list) else [value]
        if not values:
            continue
        parts = [_cond(cols, key, v) for v in values]
        alias = _LINKED_KEYS.get(key) if linked else None
        if alias and _col_name(alias) in cols:
            parts = [f"({p} OR {_cond(cols, alias, v)})" for p, v in zip(parts, values)]
        joiner = " AND " if list_filter_mode == "and" else " OR "
        conds.append(parts[0] if len(parts) == 1 else "(" + joiner.join(parts) + ")")
    return " AND ".join(conds) or None


class _CollectionRef:
    """What load_collection returns; callers only use `.name`."""

    def __init__(self, name):
        self.name = name


class _SharedDB:
    """One connection, table cache and write lock per data dir, per process.

    The ingest service creates several wrappers (indexer, retriever, startup
    code). A lancedb Table handle does not see versions committed through a
    different handle by default, so separate connections made a delete done by
    the indexer invisible to the retriever until restart. Sharing the handles
    fixes that and lets the write lock serialize every writer in the process.
    """
    _registry = {}
    _registry_lock = threading.Lock()

    def __init__(self, data_dir):
        # read_consistency_interval=0: every read checks for a newer version, so
        # writes from another process are seen too. No measurable cost at 100k rows.
        self.db = lancedb.connect(data_dir, read_consistency_interval=timedelta(0))
        self.tables = {}
        self.indexed = {}
        self.write_lock = threading.RLock()
        self._dirty = set()
        self._maintainer = None

    @classmethod
    def get(cls, data_dir):
        key = os.path.normcase(os.path.abspath(data_dir))
        with cls._registry_lock:
            if key not in cls._registry:
                cls._registry[key] = cls(data_dir)
            return cls._registry[key]

    def table(self, name):
        tbl = self.tables.get(name)
        if tbl is not None:
            return tbl
        with self.write_lock:
            tbl = self.tables.get(name)
            if tbl is None:
                try:
                    tbl = self.db.open_table(name)
                except (FileNotFoundError, ValueError):
                    return None
                self.tables[name] = tbl
                self.indexed[name] = self._has_vector_index(tbl)
        return tbl

    @staticmethod
    def _has_vector_index(tbl) -> bool:
        try:
            return any("vector" in (idx.columns or []) for idx in tbl.list_indices())
        except Exception as e:
            logger.debug(f"[lancedb] list_indices failed: {e}")
            return False

    def mark_dirty(self, name):
        self._dirty.add(name)
        if self._maintainer is None and _MAINTAIN_INTERVAL_S > 0:
            with self.write_lock:
                if self._maintainer is None:
                    self._maintainer = threading.Thread(target=self._maintain_loop,
                                                        name="lancedb-maintenance", daemon=True)
                    self._maintainer.start()

    def _maintain_loop(self):
        while True:
            time.sleep(_MAINTAIN_INTERVAL_S)
            self._maintain_dirty()

    def _maintain_dirty(self):
        names, self._dirty = self._dirty, set()
        for name in names:
            try:
                self.maintain(name)
            except Exception as e:
                self._dirty.add(name)
                logger.warning(f"[lancedb] Maintenance of '{name}' failed, retrying next cycle: {e}")

    def maintain(self, name):
        """Compact, drop deleted rows, prune old versions, build/update the index.

        Lance never rewrites data in place: deleted rows and old versions stay
        on disk until this runs.
        """
        tbl = self.table(name)
        if tbl is None:
            return
        with self.write_lock:
            t0 = time.monotonic()
            tbl.optimize(cleanup_older_than=_CLEANUP_OLDER_THAN)   # also updates an existing index
            if not self.indexed.get(name) and _INDEX_MIN_ROWS > 0 and tbl.count_rows() >= _INDEX_MIN_ROWS:
                from lancedb.index import HnswSq
                tbl.create_index("vector", config=HnswSq(distance_type="cosine"))
                self.indexed[name] = True
                logger.info(f"[lancedb] Built vector index on '{name}' ({tbl.count_rows()} rows).")
            logger.debug(f"[lancedb] Maintained '{name}' in {time.monotonic() - t0:.1f}s.")


class LanceClientWrapper:
    def __init__(self, data_dir: str = None):
        data_dir = data_dir or os.getenv("LANCE_DATA_DIR", "./data/lance_data")
        os.makedirs(data_dir, exist_ok=True)
        self._data_dir = data_dir
        self._shared = _SharedDB.get(data_dir)
        self._db = self._shared.db
        self._write_lock = self._shared.write_lock
        self.collection = None

    # ---------- connection / collections ----------

    @property
    def data_dir(self) -> str:
        return self._data_dir

    def ping(self) -> bool:
        """Cheap liveness probe for health endpoints."""
        try:
            self._db.list_tables()
            return True
        except Exception as e:
            logger.debug(f"[lancedb] Ping failed: {e}")
            return False

    def _table(self, name):
        return self._shared.table(name)

    def load_collection(self, collection_name: str):
        # Always succeeds. The table itself is created on the first insert, once
        # the vector dimension is known.
        self.collection = _CollectionRef(collection_name)
        return self.collection

    def create_collection(self, collection_name: str = "default"):
        self.load_collection(collection_name)

    def count(self, collection_name: str) -> int:
        tbl = self._table(collection_name)
        return tbl.count_rows() if tbl is not None else 0

    def maintain(self, collection_name: str = None):
        """Run maintenance now (it also runs in the background after writes)."""
        names = [collection_name] if collection_name else list(self._shared.tables)
        for name in names:
            self._shared.maintain(name)

    # ---------- schema helpers ----------

    @staticmethod
    def _meta_columns(tbl):
        """{column name: arrow type} of the metadata columns."""
        return {f.name: f.type for f in tbl.schema if f.name.startswith(_COL_PREFIX)}

    @staticmethod
    def _infer_types(metas):
        types = {}
        for meta in metas:
            for k, v in (meta or {}).items():
                cn = _col_name(k)
                if cn not in types:
                    t = _arrow_type(v)
                    if t is not None:
                        types[cn] = (k, t)
        return types

    @staticmethod
    def _rows(ids, vectors, metas, col_types):
        rows = []
        for i, v, m in zip(ids, vectors, metas):
            m = m or {}
            row = {"id": i, "vector": [float(x) for x in v],
                   "meta_json": json.dumps(m, ensure_ascii=False)}
            row.update(dict.fromkeys(col_types))
            for key, value in m.items():
                cn = _col_name(key)
                if cn in col_types:
                    row[cn] = _coerce(value, col_types[cn])
            rows.append(row)
        return rows

    # ---------- writes ----------

    def _ensure_columns(self, collection_name, metas, dim):
        """The table, created if needed, with a column for every filterable key of `metas`."""
        tbl = self._table(collection_name)
        new_types = self._infer_types(metas)
        if tbl is None:
            fields = [pa.field("id", pa.string()),
                      pa.field("vector", pa.list_(pa.float32(), dim)),
                      pa.field("meta_json", pa.string())]
            fields += [pa.field(cn, t) for cn, (_, t) in new_types.items()]
            tbl = self._db.create_table(collection_name, schema=pa.schema(fields))
            self._shared.tables[collection_name] = tbl
            self._shared.indexed[collection_name] = False
        else:
            existing = self._meta_columns(tbl)
            missing = [pa.field(cn, t) for cn, (_, t) in new_types.items() if cn not in existing]
            if missing:
                tbl.add_columns(missing)
        return tbl

    def insert(self, data: list, collection_name):
        self.load_collection(collection_name)
        if not data:
            return {"insert_count": 0}
        ids = [str(item["id"]) for item in data]
        vectors = [item["vector"] for item in data]
        metas = [item["meta"] for item in data]

        with self._write_lock:
            tbl = self._ensure_columns(collection_name, metas, len(vectors[0]))
            col_types = self._meta_columns(tbl)

            for start in range(0, len(ids), _MAX_BATCH_SIZE):
                end = start + _MAX_BATCH_SIZE
                tbl.add(self._rows(ids[start:end], vectors[start:end], metas[start:end], col_types))
        self._shared.mark_dirty(collection_name)
        return {"insert_count": len(ids)}

    def update_meta(self, ids: list, collection_name: str, changes: dict, remove=()) -> int:
        """Drop the `remove` keys from, then merge `changes` into, the metadata of rows `ids`.

        Vectors are kept. Returns how many rows were found and updated.
        """
        self.load_collection(collection_name)
        if self._table(collection_name) is None or not ids:
            return 0
        with self._write_lock:
            rows = self.get(ids, ["vector"], collection_name)
            if not rows:
                return 0
            metas = [{**{k: v for k, v in r["meta"].items() if k not in remove}, **changes} for r in rows]
            tbl = self._ensure_columns(collection_name, metas, len(rows[0]["vector"]))
            col_types = self._meta_columns(tbl)
            for start in range(0, len(rows), _MAX_BATCH_SIZE):
                end = start + _MAX_BATCH_SIZE
                batch = self._rows([r["id"] for r in rows[start:end]], [r["vector"] for r in rows[start:end]],
                                   metas[start:end], col_types)
                tbl.merge_insert("id").when_matched_update_all().execute(batch)
        self._shared.mark_dirty(collection_name)
        return len(rows)

    def delete(self, ids: list, collection_name: str):
        self.load_collection(collection_name)
        tbl = self._table(collection_name)
        if tbl is None or not ids:
            return {"delete_count": len(ids)}
        with self._write_lock:
            for start in range(0, len(ids), _ID_CHUNK):
                tbl.delete(_id_list(ids[start:start + _ID_CHUNK]))
        self._shared.mark_dirty(collection_name)
        return {"delete_count": len(ids)}

    # ---------- reads ----------

    def get(self, ids: list, output_fields: list, collection_name: str):
        self.load_collection(collection_name)
        tbl = self._table(collection_name)
        if tbl is None or not ids:
            return []
        want_vec = "vector" in output_fields
        cols = ["id", "meta_json"] + (["vector"] if want_vec else [])
        results = []
        for start in range(0, len(ids), _ID_CHUNK):
            chunk = ids[start:start + _ID_CHUNK]
            rows = tbl.search().where(_id_list(chunk)).select(cols).limit(len(chunk)).to_list()
            for r in rows:
                item = {"id": r["id"], "meta": json.loads(r["meta_json"])}
                if want_vec:
                    item["vector"] = list(r["vector"])
                results.append(item)
        return results

    def get_ids(self, collection_name: str, filters: dict) -> list:
        """IDs of every row whose metadata matches `filters` (same syntax as query())."""
        self.load_collection(collection_name)
        tbl = self._table(collection_name)
        if tbl is None:
            return []
        sql = _filter_sql(filters, self._meta_columns(tbl))
        count = tbl.count_rows(sql)
        if count == 0:
            return []
        s = tbl.search()
        if sql:
            s = s.where(sql)
        return [r["id"] for r in s.select(["id"]).limit(count).to_list()]

    def query(self, collection_name: str, query_embeddings: list, filters: dict = None, n_results: int = 5,
              list_filter_mode: str = "or", absent: tuple = ()):
        """Nearest rows matching `filters`; a key in `absent` must be missing from a row's metadata."""
        self.load_collection(collection_name)
        # Accept a single vector or a list of vectors.
        if query_embeddings is not None and len(query_embeddings) and not hasattr(query_embeddings[0], "__len__"):
            query_embeddings = [query_embeddings]
        out = {"ids": [], "metadatas": [], "distances": []}
        tbl = self._table(collection_name)
        sql = None
        if tbl is not None:
            cols = self._meta_columns(tbl)
            conds = [_filter_sql(filters, cols, list_filter_mode, linked=True)]
            conds += [f"`{_col_name(k)}` IS NULL" for k in absent if _col_name(k) in cols]
            sql = " AND ".join(f"({c})" for c in conds if c) or None
        refine = _REFINE_FACTOR if self._shared.indexed.get(collection_name) else None
        for q in query_embeddings:
            if tbl is None:
                rows = []
            else:
                s = (tbl.search(list(q)).distance_type("cosine")
                     .select(["id", "meta_json", "_distance"]).limit(n_results))
                if sql:
                    s = s.where(sql, prefilter=True)
                if refine:
                    s = s.refine_factor(refine)
                rows = s.to_list()
            out["ids"].append([r["id"] for r in rows])
            out["metadatas"].append([json.loads(r["meta_json"]) for r in rows])
            out["distances"].append([float(r["_distance"]) for r in rows])
        return out

    def query_all(self, collection_name: str, output_fields: list = None):
        self.load_collection(collection_name)
        tbl = self._table(collection_name)
        if tbl is None:
            return []
        count = tbl.count_rows()
        if count == 0:
            return []
        rows = tbl.search().select(["id", "meta_json"]).limit(count).to_list()
        return [{"id": r["id"], "meta": json.loads(r["meta_json"])} for r in rows]
