"""Session resource-utilization recording, fed by the metrics service.

System metrics are collected continuously by a separate process with a
metrics-manager compatible API (see ``monitoring/metrics_service.py`` and the
``metrics_manager`` package). That API only serves the latest value of each
series, while the UI charts a whole session, so while a session is monitored
we poll ``/api/v1/metrics/latest`` and append every new sample to the
session's CSV files. ``get_metrics`` serves those files to the UI as columnar
JSON, incrementally: a cursor from the previous response selects only the
rows recorded since.
"""

import csv
import itertools
import logging
import math
import os
import secrets
import threading
import time
import zlib
from collections import defaultdict
from datetime import datetime

import requests

from monitoring import metrics_service

logger = logging.getLogger(__name__)
INTERVAL_SECONDS = metrics_service.interval_seconds()
_GIB = 1024 ** 3
_MIB = 1024 ** 2

# source key -> (CSV file, CSV header, API column names). The CSV layout is
# unchanged from the in-process collectors, so logs recorded by earlier
# versions stay readable. The API names the columns after "t", in CSV order.
SOURCES = {
    "cpu_utilization": ("cpu_utilization.csv", ["timestamp", "total_cpu_utilization"], ["value"]),
    "gpu_utilization": ("gpu_metrics.csv", [
        "timestamp", "total_memory_mb", "dedicated_memory_mb", "shared_memory_mb",
        "3D_utilization_percent", "VideoEncode_utilization_percent",
        "VideoDecode_utilization_percent", "VideoProcessing_utilization_percent",
        "Copy_utilization_percent", "Compute_utilization_percent",
    ], [
        "total_mb", "dedicated_mb", "shared_mb",
        "3d", "video_encode", "video_decode", "video_processing", "copy", "compute",
    ]),
    "memory": ("memory_metrics.csv", ["timestamp", "total_gb", "available_gb", "used_gb", "usage_percent"],
               ["total_gb", "available_gb", "used_gb", "percent"]),
    "power": ("power_metrics.csv", ["timestamp", "power_usage(w)"], ["value"]),
    "npu_utilization": ("npu_metrics.csv", ["timestamp", "total_npu_utilization"], ["value"]),
}

# GPU engine columns of gpu_metrics.csv, in order.
_GPU_ENGINES = ["3D", "VideoEncode", "VideoDecode", "VideoProcessing", "Copy", "Compute"]
# gpu_engine_usage `type` (Windows engine type) or, failing that, `engine`
# (metrics-manager's engine class, as on Linux) -> column.
_GPU_COLUMN = {
    **{name: name for name in _GPU_ENGINES},
    "render": "3D",
    "compute": "Compute",
    "copy": "Copy",
    "video": "VideoDecode",
    "video_enh": "VideoProcessing",
}


# ---------------------------------------------------------------------------
# metrics-manager latest view -> CSV rows
# ---------------------------------------------------------------------------

def _seconds(ts) -> float:
    """Seconds, milliseconds or nanoseconds since the epoch -> seconds."""
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return time.time()
    if ts < 1e12:
        return ts
    if ts < 1e15:
        return ts / 1e3
    return ts / 1e9


def samples_from_latest(metrics: dict) -> dict:
    """Map a ``/api/v1/metrics/latest`` body's ``metrics`` to CSV samples.

    Returns ``{source: (timestamp_seconds, [values...])}`` for every source
    the service currently reports; a source with no data is left out.
    """
    series = defaultdict(list)  # prometheus name -> [(tags, value, ts)]
    for entry in (metrics or {}).values():
        if not isinstance(entry, dict):
            continue
        value = (entry.get("fields") or {}).get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        series[entry.get("name")].append((entry.get("tags") or {}, float(value), _seconds(entry.get("timestamp"))))

    def first(name):
        return series[name][0] if series.get(name) else None

    out = {}

    idle = [s for s in series.get("cpu_usage_idle", []) if s[0].get("cpu", "cpu-total") == "cpu-total"]
    if idle:
        _, value, ts = idle[0]
        out["cpu_utilization"] = (ts, [100.0 - value])

    total, used, pct = first("mem_total"), first("mem_used"), first("mem_used_percent")
    if total and pct:
        available = first("mem_available")
        if available:
            available_b = available[1]
        elif first("mem_available_percent"):
            available_b = total[1] * first("mem_available_percent")[1] / 100.0
        else:
            available_b = total[1] - (used[1] if used else 0.0)
        used_b = used[1] if used else total[1] - available_b
        out["memory"] = (pct[2], [total[1] / _GIB, available_b / _GIB, used_b / _GIB, pct[1]])

    engines = series.get("gpu_engine_usage_usage", [])
    vram = series.get("gpu_memory_vram_used_bytes", [])
    smem = series.get("gpu_memory_smem_used_bytes", [])
    if engines or vram or smem:
        usage = dict.fromkeys(_GPU_ENGINES, 0.0)
        for tags, value, _ in engines:
            column = _GPU_COLUMN.get(tags.get("type")) or _GPU_COLUMN.get(tags.get("engine"))
            if column:
                usage[column] += value
        dedicated = sum(v for _, v, _ in vram) / _MIB
        shared = sum(v for _, v, _ in smem) / _MIB
        ts = max(t for _, _, t in engines + vram + smem)
        out["gpu_utilization"] = (ts, [dedicated + shared, dedicated, shared] + [usage[e] for e in _GPU_ENGINES])

    npu = series.get("npu_utilization", [])
    if npu:
        out["npu_utilization"] = (max(t for _, _, t in npu), [max(v for _, v, _ in npu)])

    power = [s for s in series.get("rapl_power_power_w", []) if str(s[0].get("domain", "")).startswith("package")]
    power = power or series.get("powerstat_package_current_power_consumption_watts", [])
    if power:
        out["power"] = (max(t for _, _, t in power), [round(sum(v for _, v, _ in power), 3)])

    return out


def _append_row(output_dir, source, ts, values):
    file_name, header, _ = SOURCES[source]
    path = os.path.join(output_dir, file_name)
    new_file = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if new_file:
            writer.writerow(header)
        writer.writerow([datetime.fromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%S")] + values)


class _Recorder(threading.Thread):
    """Polls the metrics service and appends each new sample to the session CSVs."""

    def __init__(self, output_dir):
        super().__init__(name="metrics-recorder", daemon=True)
        self.output_dir = output_dir
        self.stop_event = threading.Event()

    def run(self):
        os.makedirs(self.output_dir, exist_ok=True)
        # Twice per sampling interval, so no sample is skipped; repeats are
        # dropped by timestamp. Start from the sample current at session start.
        poll = max(0.5, INTERVAL_SECONDS / 2)
        last = defaultdict(lambda: time.time() - INTERVAL_SECONDS)
        reachable = True
        while not self.stop_event.is_set():
            try:
                resp = metrics_service.get("/api/v1/metrics/latest")
                resp.raise_for_status()
                latest = resp.json().get("metrics", {})
            except (requests.RequestException, ValueError) as e:
                if reachable:
                    logger.warning("Metrics service unreachable at %s: %s", metrics_service.base_url(), e)
                    reachable = False
                self.stop_event.wait(poll)
                continue
            if not reachable:
                logger.info("Metrics service reachable again")
                reachable = True

            for source, (ts, values) in samples_from_latest(latest).items():
                if ts <= last[source]:
                    continue
                last[source] = ts
                try:
                    _append_row(self.output_dir, source, ts, values)
                except OSError as e:
                    logger.error("Cannot write %s sample: %s", source, e)
            self.stop_event.wait(poll)


_recorder = None
_recorder_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Session CSV reading
# ---------------------------------------------------------------------------

# /metrics is polled for the whole length of a session, so every CSV is parsed
# once, incrementally: we keep its rows in columnar form and resume from the
# byte offset we stopped at.
#   _read_state: {abs_path: {"offset": int, "epoch": int, "cols": {name: list}}}
# `epoch` is new whenever a file's rows restart from scratch, so a cursor taken
# before that can be told apart from one taken after.
_read_state = {}
_read_lock = threading.Lock()
_epochs = itertools.count(1)
# Distinguishes this backend process: cursors from before a restart are stale.
_PROCESS_TOKEN = secrets.token_hex(4)

def _reset_caches():
    """Drop all incremental-read state (called when a new monitoring run starts)."""
    with _read_lock:
        _read_state.clear()

def _compact(value):
    """Two decimals; integral values as ints ("0" rather than "0.0" on the wire)."""
    value = round(value, 2)
    return int(value) if value.is_integer() else value

def _load(file_path, columns):
    """Parse whatever was appended to a metrics CSV since the last call.

    Returns the file's state, or None if it does not exist. A malformed or
    non-finite row is skipped on its own, and a partially written trailing
    line is left unconsumed so it gets picked up once complete. Caller holds
    _read_lock.
    """
    key = os.path.abspath(file_path)
    try:
        size = os.path.getsize(key)
    except OSError:
        return None  # not recorded (yet); polled on every call, so no logging

    state = _read_state.get(key)
    # A shrinking file means it was truncated or replaced - start over.
    if state is None or size < state["offset"]:
        state = {"offset": 0, "epoch": next(_epochs), "cols": _empty_columns(columns)}
        _read_state[key] = state

    if size > state["offset"]:
        try:
            # Binary mode: text-mode tell()/seek() offsets are opaque and
            # would not line up with the byte counts we track here.
            with open(key, "rb") as f:
                f.seek(state["offset"])
                chunk = f.read()
        except OSError as e:
            logger.error(f"Error reading log file {key}: {e}")
            return state

        # The recorder writes whole rows, but a read can still land mid-write.
        end = chunk.rfind(b"\n") + 1
        if end:
            lines = chunk[:end].decode("utf-8", errors="replace").splitlines()
            if state["offset"] == 0 and lines:
                lines = lines[1:]  # header
            cols = state["cols"]
            targets = [cols[name] for name in columns]
            for line in lines:
                values = line.strip().split(",")
                try:
                    t = int(datetime.fromisoformat(values[0]).timestamp() * 1000)
                    row = [float(values[i + 1]) for i in range(len(columns))]
                except (IndexError, ValueError):
                    logger.debug(f"Skipping malformed row in {key}: {line!r}")
                    continue
                if not all(math.isfinite(v) for v in row):
                    continue  # not representable in JSON
                cols["t"].append(t)
                for target, value in zip(targets, row):
                    target.append(_compact(value))
            state["offset"] += end
    return state

def _empty_columns(columns):
    return {"t": [], **{name: [] for name in columns}}

def _cursor_token(metrics_logs):
    """Ties a cursor to this backend process and this session's directory."""
    path = os.path.abspath(metrics_logs).encode("utf-8", errors="replace")
    return f"{_PROCESS_TOKEN}{zlib.crc32(path):08x}"

def _parse_cursor(cursor, token):
    """Cursor -> [(epoch, rows already sent)] per source, or None if unusable."""
    if not cursor:
        return None
    parts = cursor.split("|")
    if len(parts) != len(SOURCES) + 1 or parts[0] != token:
        return None
    try:
        positions = [tuple(int(x) for x in part.split(".")) for part in parts[1:]]
    except ValueError:
        return None
    return positions if all(len(p) == 2 for p in positions) else None

def empty_payload():
    """What /metrics returns when there is no session to report on."""
    return {
        "cursor": None,
        "reset": True,
        "series": {source: _empty_columns(cols) for source, (_, _, cols) in SOURCES.items()},
    }


# ---------------------------------------------------------------------------
# Public API (api/endpoints.py)
# ---------------------------------------------------------------------------

def start_service():
    """Make sure the metrics service runs, so samples exist before a session starts."""
    metrics_service.ensure_running()

def is_monitoring_active():
    """Check if a session is currently being recorded"""
    return _recorder is not None and _recorder.is_alive()

def start_monitoring(metrics_logs="./logs"):
    global _recorder
    metrics_service.ensure_running()
    with _recorder_lock:
        if is_monitoring_active():
            logger.info("Stopping existing monitoring before starting new one...")
            _stop_recorder()
        _reset_caches()
        _recorder = _Recorder(metrics_logs)
        _recorder.start()
    logger.info("Recording resource utilization to %s", metrics_logs)

def _stop_recorder():
    global _recorder
    if _recorder is not None:
        _recorder.stop_event.set()
        _recorder.join(timeout=5)
    _recorder = None

def stop_monitoring():
    with _recorder_lock:
        _stop_recorder()

def get_metrics(metrics_logs, cursor=None):
    """Session metrics as columnar series, ``{column: [values...]}``, ``t`` in epoch ms.

    Without a cursor, or with one this call cannot continue from (another
    session, a backend restart, a CSV that was replaced), every row is
    returned with ``reset`` true and the client replaces what it has.
    Otherwise only the rows recorded since that cursor are returned and the
    client appends them. Either way, pass ``cursor`` back on the next call.
    """
    token = _cursor_token(metrics_logs)
    positions = _parse_cursor(cursor, token)
    with _read_lock:
        states = {
            source: _load(os.path.join(metrics_logs, file_name), cols)
            for source, (file_name, _, cols) in SOURCES.items()
        }

        reset = positions is None
        if not reset:
            starts = {}
            for (source, state), (epoch, sent) in zip(states.items(), positions):
                rows = len(state["cols"]["t"]) if state else 0
                if sent == 0:
                    starts[source] = 0  # nothing sent yet: any epoch will do
                elif state is not None and state["epoch"] == epoch and sent <= rows:
                    starts[source] = sent
                else:
                    reset = True
                    break
        if reset:
            starts = dict.fromkeys(SOURCES, 0)

        series = {}
        parts = [token]
        for source, state in states.items():
            if state is None:
                series[source] = _empty_columns(SOURCES[source][2])
                parts.append("0.0")
                continue
            rows = len(state["cols"]["t"])
            # Slices are copies, so they can be serialized after the lock is released.
            series[source] = {name: col[starts[source]:rows] for name, col in state["cols"].items()}
            parts.append(f"{state['epoch']}.{rows}")

    return {"cursor": "|".join(parts), "reset": reset, "series": series}
