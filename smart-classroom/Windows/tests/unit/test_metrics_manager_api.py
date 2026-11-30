"""metrics_manager service: metrics-manager compatible API, with a fake collector."""

import time

import pytest
from fastapi.testclient import TestClient

from metrics_manager import app as app_module
from metrics_manager import settings as settings_module
from metrics_manager.models import Metric, metric_series_key, parse_influx_line, prometheus_samples
from metrics_manager.store import reset_stores


class _FakeCpu:
    name = "cpu"

    def setup(self):
        return True

    def collect(self):
        return [Metric(name="cpu", tags={"cpu": "cpu-total", "host": "h"},
                       fields={"usage_idle": 90.0, "usage_user": 7.5})]

    def close(self):
        pass


@pytest.fixture
def client(monkeypatch):
    settings_module.configure(collection_interval_seconds=0.1, max_metrics_batch_size=3)
    reset_stores()
    monkeypatch.setattr(app_module.capabilities, "warm_up", lambda: None)
    with TestClient(app_module.create_app(collectors=[_FakeCpu()])) as c:
        deadline = time.time() + 5
        while time.time() < deadline and "cpu_usage_idle{cpu=cpu-total,host=h}" not in \
                c.get("/api/v1/metrics/latest").json()["metrics"]:
            time.sleep(0.05)
        yield c
    settings_module.configure()
    reset_stores()


def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "healthy" and body["checks"] == {"store": True}
    detailed = client.get("/api/health").json()
    assert detailed["collectors"] == ["cpu"]
    assert detailed["metrics_store"]["total_metrics"] == 0


def test_latest_merges_flattened_system_metrics(client):
    metrics = client.get("/api/v1/metrics/latest").json()["metrics"]
    idle = metrics["cpu_usage_idle{cpu=cpu-total,host=h}"]
    assert idle["name"] == "cpu_usage_idle"
    assert idle["fields"] == {"value": 90.0}
    assert idle["tags"] == {"cpu": "cpu-total", "host": "h"}
    assert idle["timestamp"] > 1e18  # nanoseconds, as upstream's Telegraf-scraped entries


def test_push_and_query(client):
    r = client.post("/api/v1/metrics/simple", json={"name": "fps", "value": 29.97, "tags": {"source": "cam1"}})
    assert r.status_code == 202 and r.json()["accepted"] == 1

    r = client.post("/api/v1/metrics", json={"metrics": [
        {"name": "inference", "fields": {"latency_ms": 23.5}, "tags": {"model": "yolo"}, "timestamp": 1704067200},
    ]})
    assert r.status_code == 202 and r.json() == {"accepted": 1, "message": "Accepted 1 metrics", "errors": []}

    r = client.post("/api/v1/metrics/influx", content="mem,host=a used_percent=67.5\nnot a metric")
    assert r.status_code == 202
    assert r.json()["accepted"] == 1 and r.json()["errors"] == ["Line 2: Failed to parse"]

    assert client.post("/write", content="w v=1i").status_code == 204

    otlp = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [
        {"name": "lat", "histogram": {"aggregationTemporality": 2, "dataPoints": [{"count": "4", "sum": 10}]}},
    ]}]}]}
    assert client.post("/api/v1/metrics/otlp", json=otlp).json()["accepted"] == 1

    assert sorted(client.get("/api/v1/metrics/names").json()["names"]) == ["fps", "inference", "lat", "mem", "w"]
    listed = client.get("/api/v1/metrics", params={"name": "inference"}).json()
    assert listed["count"] == 1
    assert listed["metrics"][0]["timestamp"] == 1704067200  # seconds, as upstream

    latest = client.get("/api/v1/metrics/latest").json()["metrics"]
    assert latest["fps{source=cam1}"]["fields"] == {"value": 29.97}
    assert latest["lat{temporality=cumulative}"]["fields"] == {"count": 4, "sum": 10.0, "avg": 2.5}

    prom = client.get("/metrics").text
    assert 'fps{source="cam1"} 29.97' in prom
    assert "inference_latency_ms" in prom
    assert "cpu_usage_idle" not in prom  # custom metrics only, as upstream :9090/metrics

    assert client.delete("/api/v1/metrics", params={"name": "fps"}).json()["cleared"] == 1
    assert client.delete("/api/v1/metrics").json()["cleared"] == 4
    assert client.get("/api/v1/metrics").json() == {"metrics": [], "count": 0}

    stats = client.get("/api/v1/stats").json()
    assert stats["metrics_ingestion"]["by_source"] == {"json": 1, "influx": 2, "otlp": 1, "simple": 1}


def test_rejects_invalid_input(client):
    assert client.post("/api/v1/metrics", json={"metrics": []}).status_code == 422
    too_many = {"metrics": [{"name": "m", "fields": {"v": 1}}] * 4}
    assert client.post("/api/v1/metrics", json=too_many).status_code == 422
    assert client.post("/api/v1/metrics/influx", content="garbage").status_code == 400
    assert client.post("/api/v1/metrics/otlp", json={"resourceMetrics": []}).status_code == 400


def test_stream_serves_html_to_browsers(client):
    r = client.get("/metrics/stream", headers={"accept": "text/html"})
    assert r.status_code == 200 and "EventSource" in r.text


def test_stream_event_shape(client):
    # TestClient cannot disconnect from an endless SSE response; check the payload builder.
    event = app_module.stream_event()
    sample = next(m for m in event["metrics"] if m["name"] == "cpu_usage_user")
    assert sample["labels"] == {"cpu": "cpu-total", "host": "h"} and sample["value"] == 7.5
    assert sample["timestamp"] < 1e14 and event["timestamp"] < 1e14  # milliseconds


def test_series_key_and_flattening():
    assert metric_series_key("fps", {"b": "2", "a": "x,y"}) == "fps{a=x\\,y,b=2}"
    metric = Metric(name="gpu_engine_usage", tags={"engine": "render"}, fields={"usage": 12.5}, timestamp=5)
    assert prometheus_samples(metric) == [("gpu_engine_usage_usage", {"engine": "render"}, 12.5, 5_000_000_000)]
    value = Metric(name="npu", fields={"value": 1, "state": "on", "ok": True})
    names = {(n, v) for n, labels, v, _ in prometheus_samples(value)}
    assert names == {("npu", 1.0), ("npu_ok", 1.0)}
    assert prometheus_samples(value)[0][1] == {"state": "on"}


def test_influx_parsing():
    m = parse_influx_line(r'm\ x,t\=1=a\ b f="s p",i=3i,b=true 1704067200000000000')
    assert m.name == "m x" and m.tags == {"t=1": "a b"}
    assert m.fields == {"f": "s p", "i": 3, "b": True}
    assert m.timestamp == 1704067200000000000
    assert parse_influx_line("only_measurement") is None
