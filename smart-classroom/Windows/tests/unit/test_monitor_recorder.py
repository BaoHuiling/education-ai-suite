"""monitoring.monitor: metrics-manager latest view -> session CSV rows."""

import os
import tempfile

import pytest

from monitoring import monitor

_NS = 1_795_000_000_000_000_000
_GIB = 1024 ** 3


def _entry(name, value, ts=_NS, **tags):
    return {"name": name, "tags": tags, "fields": {"value": value}, "timestamp": ts}


def _latest(*entries):
    return {f"{e['name']}{sorted(e['tags'].items())}": e for e in entries}


def test_windows_service_payload():
    latest = _latest(
        _entry("cpu_usage_idle", 92.0, cpu="cpu-total", host="h"),
        _entry("mem_total", 32 * _GIB, host="h"),
        _entry("mem_used", 24 * _GIB, host="h"),
        _entry("mem_available", 8 * _GIB, host="h"),
        _entry("mem_used_percent", 75.0, host="h"),
        _entry("gpu_engine_usage_usage", 20.0, engine="render", type="3D"),
        _entry("gpu_engine_usage_usage", 5.0, engine="video", type="VideoDecode"),
        _entry("gpu_engine_usage_usage", 3.0, engine="video", type="VideoEncode"),
        _entry("gpu_engine_usage_usage", 1.0, engine="compute", type="Compute"),
        _entry("gpu_memory_vram_used_bytes", 0.0),
        _entry("gpu_memory_smem_used_bytes", 512 * 1024 * 1024),
        _entry("npu_utilization", 40.0),
        _entry("rapl_power_power_w", 15.5, domain="package-0"),
        _entry("custom_fps", 30.0),
    )
    samples = monitor.samples_from_latest(latest)

    assert samples["cpu_utilization"] == (pytest.approx(_NS / 1e9), [8.0])
    assert samples["memory"][1] == [32.0, 8.0, 24.0, 75.0]
    #                                       total  dedicated shared  3D   Enc  Dec  Proc Copy Compute
    assert samples["gpu_utilization"][1] == [512.0, 0.0, 512.0, 20.0, 3.0, 5.0, 0.0, 0.0, 1.0]
    assert samples["npu_utilization"][1] == [40.0]
    assert samples["power"][1] == [15.5]


def test_linux_metrics_manager_payload():
    """Upstream metrics-manager (qmassa engines, mem without `available`, ms timestamps)."""
    latest = _latest(
        _entry("cpu_usage_idle", 50.0, 1_795_000_000_000, cpu="cpu-total"),
        _entry("cpu_usage_idle", 10.0, cpu="cpu0"),
        _entry("mem_total", 16 * _GIB),
        _entry("mem_used", 4 * _GIB),
        _entry("mem_available_percent", 75.0),
        _entry("mem_used_percent", 25.0),
        _entry("gpu_engine_usage_usage", 30.0, engine="render", type="render", gpu_id="0"),
        _entry("gpu_engine_usage_usage", 10.0, engine="video_enh", type="video_enh", gpu_id="0"),
        _entry("powerstat_package_current_power_consumption_watts", 12.0, package_id="0"),
    )
    samples = monitor.samples_from_latest(latest)

    assert samples["cpu_utilization"] == (pytest.approx(1_795_000_000), [50.0])
    assert samples["memory"][1] == [16.0, 12.0, 4.0, 25.0]
    assert samples["gpu_utilization"][1] == [0.0, 0.0, 0.0, 30.0, 0.0, 0.0, 10.0, 0.0, 0.0]
    assert samples["power"][1] == [12.0]
    assert "npu_utilization" not in samples


def test_empty_payload():
    assert monitor.samples_from_latest({}) == {}


@pytest.fixture
def logs_dir():
    monitor._reset_caches()
    with tempfile.TemporaryDirectory() as tmp:
        yield tmp
    monitor._reset_caches()


_T0 = 1_795_000_000  # seconds; CSV rows are second-resolution local time


def test_full_history_is_columnar(logs_dir):
    monitor._append_row(logs_dir, "cpu_utilization", _T0, [8.0])
    monitor._append_row(logs_dir, "cpu_utilization", _T0 + 2, [9.456])
    monitor._append_row(logs_dir, "gpu_utilization", _T0, [1, 2, 3, 4, 5, 6, 7, 8, 9])

    with open(os.path.join(logs_dir, "cpu_utilization.csv"), encoding="utf-8") as f:
        assert f.readline().strip() == "timestamp,total_cpu_utilization"  # CSV layout unchanged

    data = monitor.get_metrics(logs_dir)
    assert data["reset"] is True and data["cursor"]
    cpu = data["series"]["cpu_utilization"]
    assert cpu == {"t": [_T0 * 1000, (_T0 + 2) * 1000], "value": [8, 9.46]}  # 2 decimals, ints compact
    gpu = data["series"]["gpu_utilization"]
    assert gpu["t"] == [_T0 * 1000] and gpu["3d"] == [4] and gpu["compute"] == [9]
    assert data["series"]["npu_utilization"] == {"t": [], "value": []}
    assert data["series"]["memory"] == {"t": [], "total_gb": [], "available_gb": [], "used_gb": [], "percent": []}


def test_cursor_returns_only_new_rows(logs_dir):
    monitor._append_row(logs_dir, "cpu_utilization", _T0, [1.0])
    first = monitor.get_metrics(logs_dir)

    same = monitor.get_metrics(logs_dir, first["cursor"])
    assert same["reset"] is False
    assert same["series"]["cpu_utilization"] == {"t": [], "value": []}
    assert same["cursor"] == first["cursor"]

    monitor._append_row(logs_dir, "cpu_utilization", _T0 + 2, [2.0])
    # A source that first appears mid-session arrives whole as a delta.
    monitor._append_row(logs_dir, "power", _T0 + 2, [15.5])
    nxt = monitor.get_metrics(logs_dir, same["cursor"])
    assert nxt["reset"] is False
    assert nxt["series"]["cpu_utilization"] == {"t": [(_T0 + 2) * 1000], "value": [2]}
    assert nxt["series"]["power"] == {"t": [(_T0 + 2) * 1000], "value": [15.5]}


def test_partial_trailing_line_waits_for_completion(logs_dir):
    monitor._append_row(logs_dir, "cpu_utilization", _T0, [1.0])
    path = os.path.join(logs_dir, "cpu_utilization.csv")
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write("2026-11-27T11:00:00,5")  # no newline yet
    first = monitor.get_metrics(logs_dir)
    assert first["series"]["cpu_utilization"]["value"] == [1]
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write(".5\r\n")
    nxt = monitor.get_metrics(logs_dir, first["cursor"])
    assert nxt["series"]["cpu_utilization"]["value"] == [5.5]


@pytest.mark.parametrize("cursor", ["garbage", "a|b", "", None])
def test_unusable_cursor_resets(logs_dir, cursor):
    monitor._append_row(logs_dir, "cpu_utilization", _T0, [1.0])
    data = monitor.get_metrics(logs_dir, cursor)
    assert data["reset"] is True and data["series"]["cpu_utilization"]["value"] == [1]


def test_cursor_from_another_session_resets(logs_dir):
    other = os.path.join(logs_dir, "other")
    os.makedirs(other)
    monitor._append_row(other, "cpu_utilization", _T0, [1.0])
    monitor._append_row(logs_dir, "cpu_utilization", _T0, [7.0])
    foreign = monitor.get_metrics(other)["cursor"]
    data = monitor.get_metrics(logs_dir, foreign)
    assert data["reset"] is True and data["series"]["cpu_utilization"]["value"] == [7]


def test_replaced_file_resets(logs_dir):
    monitor._append_row(logs_dir, "cpu_utilization", _T0, [1.0])
    monitor._append_row(logs_dir, "cpu_utilization", _T0 + 2, [2.0])
    cursor = monitor.get_metrics(logs_dir)["cursor"]
    os.remove(os.path.join(logs_dir, "cpu_utilization.csv"))
    monitor._append_row(logs_dir, "cpu_utilization", _T0 + 4, [3.0])  # shorter file
    data = monitor.get_metrics(logs_dir, cursor)
    assert data["reset"] is True and data["series"]["cpu_utilization"]["value"] == [3]


def test_cache_reset_invalidates_cursor(logs_dir):
    monitor._append_row(logs_dir, "cpu_utilization", _T0, [1.0])
    cursor = monitor.get_metrics(logs_dir)["cursor"]
    monitor._reset_caches()  # e.g. start_monitoring
    data = monitor.get_metrics(logs_dir, cursor)
    assert data["reset"] is True and data["series"]["cpu_utilization"]["value"] == [1]


def test_skips_non_finite_and_malformed_rows(logs_dir):
    path = os.path.join(logs_dir, "npu_metrics.csv")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("timestamp,total_npu_utilization\n2026-11-27T11:00:00,nan\nbad\n2026-11-27T11:00:02,4\n")
    assert monitor.get_metrics(logs_dir)["series"]["npu_utilization"]["value"] == [4]


def test_endpoint_gzip_and_cursor(logs_dir, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import endpoints

    monkeypatch.setattr(endpoints.SessionPaths, "utilization_logs_dir", staticmethod(lambda sid: logs_dir))
    for i in range(200):
        monitor._append_row(logs_dir, "cpu_utilization", _T0 + 2 * i, [i / 3])
    app = FastAPI()
    app.include_router(endpoints.router)
    client = TestClient(app)

    r = client.get("/metrics", headers={"x-session-id": "s1", "accept-encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    body = r.json()  # TestClient decompresses
    assert body["reset"] is True and len(body["series"]["cpu_utilization"]["t"]) == 200

    r = client.get("/metrics", params={"cursor": body["cursor"]},
                   headers={"x-session-id": "s1", "accept-encoding": "gzip"})
    assert "content-encoding" not in r.headers  # small delta: not worth compressing
    assert r.json()["reset"] is False and r.json()["series"]["cpu_utilization"]["t"] == []

    r = client.get("/metrics", headers={"x-session-id": "s1", "accept-encoding": "identity"})
    assert "content-encoding" not in r.headers and r.json()["reset"] is True

    r = client.get("/metrics")
    assert r.json() == monitor.empty_payload()
