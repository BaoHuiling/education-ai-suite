# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""HTTP API, compatible with metrics-manager.

Same routes, request bodies, response shapes and status codes. Differences,
all because there is no Telegraf on Windows:

* System metrics come from the built-in collectors (see ``collectors``) and
  are merged into ``/api/v1/metrics/latest`` and ``/metrics/stream`` exactly
  as metrics-manager merges Telegraf's Prometheus output. ``/metrics`` stays
  custom-metrics-only, as upstream; there is no separate :9273 endpoint.
* Custom metrics are kept in memory only (no Telegraf forwarding).
* No rate limiting: the service binds to localhost by default.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse

from . import __version__, capabilities
from .collectors import Collector, CollectorRunner, default_collectors
from .models import (
    Metric,
    MetricsBatch,
    OpenTelemetryMetric,
    SimpleMetric,
    metric_series_key,
    parse_influx_line,
    prometheus_samples,
)
from .settings import get_settings
from .store import get_custom_store, get_system_store

logger = logging.getLogger(__name__)


@dataclass
class ServiceMetrics:
    start_time: float = field(default_factory=time.monotonic)
    total_requests: int = 0
    failed_requests: int = 0
    received: dict[str, int] = field(
        default_factory=lambda: dict.fromkeys(("json", "influx", "otlp", "simple"), 0)
    )
    sse_events_sent: int = 0
    sse_subscribers: int = 0
    parse_errors: int = 0

    @property
    def uptime_seconds(self) -> float:
        return time.monotonic() - self.start_time

    def to_dict(self) -> dict[str, Any]:
        total = self.total_requests
        return {
            "uptime_seconds": round(self.uptime_seconds, 2),
            "requests": {
                "total": total,
                "successful": total - self.failed_requests,
                "failed": self.failed_requests,
                "rate_limited": 0,
                "error_rate_percent": round(100 * self.failed_requests / total, 2) if total else 0.0,
            },
            "metrics_ingestion": {"total": sum(self.received.values()), "by_source": dict(self.received)},
            "sse": {"events_sent": self.sse_events_sent},
            "errors": {"parse": self.parse_errors, "storage": 0, "sse": 0},
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _metric_data(metric: Metric) -> dict[str, Any]:
    return metric.to_telegraf_json()


def _prometheus_view() -> list[tuple[str, dict[str, str], float, int]]:
    """What Telegraf's :9273 would export: system plus custom metrics."""
    samples = []
    for metric in get_system_store().snapshot():
        samples.extend(prometheus_samples(metric))
    for metric in get_custom_store().get_latest().values():
        samples.extend(prometheus_samples(metric))
    return samples


def stream_event() -> dict[str, Any]:
    """One /metrics/stream event: every system and custom series, flattened."""
    metrics = [
        {"name": name, "labels": labels, "value": value, "timestamp": ts_ns // 1_000_000}
        for name, labels, value, ts_ns in _prometheus_view()
    ]
    return {"timestamp": int(time.time() * 1000), "metrics": metrics}


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _accepted(count: int, errors: list[str] | None = None) -> dict[str, Any]:
    return {"accepted": count, "message": f"Accepted {count} metrics", "errors": errors or []}


def _parse_influx_body(body: bytes, svc: ServiceMetrics) -> tuple[list[Metric], list[str]]:
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid UTF-8 encoding in request body: {e}") from e
    metrics, errors = [], []
    for i, line in enumerate(text.strip().split("\n")):
        metric = parse_influx_line(line)
        if metric:
            metrics.append(metric)
        elif line.strip() and not line.strip().startswith("#"):
            errors.append(f"Line {i + 1}: Failed to parse")
            svc.parse_errors += 1
    return metrics, errors


_STREAM_UI_HTML = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>Metrics Stream</title></head>
<body>
  <h1>Metrics Stream</h1>
  <pre id="output"></pre>
  <script>
    const es = new EventSource("/metrics/stream");
    es.onmessage = (e) => {
      document.getElementById("output").textContent = JSON.stringify(JSON.parse(e.data), null, 2);
    };
  </script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------


def create_app(collectors: list[Collector] | None = None) -> FastAPI:
    """Build the app. ``collectors`` defaults to the Windows system collectors."""
    settings = get_settings()
    svc = ServiceMetrics()
    runner = CollectorRunner(
        default_collectors() if collectors is None else collectors,
        settings.collection_interval_seconds,
        get_system_store().update,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        capabilities.warm_up()
        runner.start()
        yield
        runner.stop()

    app = FastAPI(
        title="Metrics Manager (Windows)",
        version=__version__,
        description="metrics-manager telemetry service for Windows",
        lifespan=lifespan,
    )
    app.state.service_metrics = svc
    app.state.collector_runner = runner

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.middleware("http")
    async def count_requests(request: Request, call_next):
        svc.total_requests += 1
        try:
            response = await call_next(request)
        except Exception:
            svc.failed_requests += 1
            raise
        if response.status_code >= 400:
            svc.failed_requests += 1
        return response

    # ---- info / health ----------------------------------------------------

    @app.get("/", tags=["info"])
    def root() -> dict[str, Any]:
        return {
            "service": settings.service_name,
            "version": __version__,
            "description": "Windows metrics service with a metrics-manager compatible API",
            "endpoints": {
                "health": {"basic": "GET /health", "detailed": "GET /api/health"},
                "capabilities": {"snapshot": "GET /api/v1/capabilities?profile=minimal|expanded"},
                "ingestion": {
                    "json": "POST /api/v1/metrics",
                    "simple": "POST /api/v1/metrics/simple",
                    "influx": "POST /api/v1/metrics/influx",
                    "otlp": "POST /api/v1/metrics/otlp",
                    "influx_compat": "POST /write",
                },
                "query": {
                    "list": "GET /api/v1/metrics",
                    "latest": "GET /api/v1/metrics/latest",
                    "names": "GET /api/v1/metrics/names",
                    "prometheus": "GET /metrics",
                    "stream": "GET /metrics/stream",
                    "service_metrics": "GET /api/v1/stats",
                },
            },
        }

    @app.get("/health", tags=["metrics"])
    def health() -> dict[str, Any]:
        return {
            "status": "healthy",
            "version": __version__,
            "uptime_seconds": svc.uptime_seconds,
            "checks": {"store": True},
        }

    @app.get("/api/health", tags=["metrics"])
    def api_health() -> dict[str, Any]:
        return {
            **health(),
            "metrics_store": get_custom_store().stats(),
            "sse_subscribers": svc.sse_subscribers,
            "collectors": sorted(runner.active),
        }

    @app.get("/api/v1/stats", tags=["monitoring"])
    def stats() -> dict[str, Any]:
        return svc.to_dict()

    @app.get("/api/v1/capabilities", tags=["metrics"])
    def get_capabilities(
        profile: Literal["minimal", "expanded"] = Query(default="minimal"),
    ) -> dict[str, Any]:
        return capabilities.get_capabilities_snapshot(profile=profile)

    # ---- ingestion --------------------------------------------------------

    @app.post("/api/v1/metrics", status_code=status.HTTP_202_ACCEPTED, tags=["metrics"])
    def push_metrics(batch: MetricsBatch) -> dict[str, Any]:
        count = get_custom_store().add_metrics(batch.metrics)
        svc.received["json"] += count
        return _accepted(count)

    @app.post("/api/v1/metrics/simple", status_code=status.HTTP_202_ACCEPTED, tags=["metrics"])
    def push_simple(metric: SimpleMetric) -> dict[str, Any]:
        get_custom_store().add_metrics([metric.to_metric()])
        svc.received["simple"] += 1
        return {"accepted": 1, "message": f"Accepted metric '{metric.name}'", "errors": []}

    @app.post("/api/v1/metrics/influx", status_code=status.HTTP_202_ACCEPTED, tags=["metrics"])
    async def push_influx(request: Request) -> dict[str, Any]:
        metrics, errors = _parse_influx_body(await request.body(), svc)
        if not metrics:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "No valid metrics found in input")
        count = get_custom_store().add_metrics(metrics)
        svc.received["influx"] += count
        return _accepted(count, errors)

    @app.post("/api/v1/metrics/otlp", status_code=status.HTTP_202_ACCEPTED, tags=["metrics"])
    def push_otlp(otlp: OpenTelemetryMetric) -> dict[str, Any]:
        metrics = otlp.to_metrics()
        if not metrics:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "No valid metrics found in OTLP input")
        count = get_custom_store().add_metrics(metrics)
        svc.received["otlp"] += count
        return _accepted(count)

    @app.post("/write", status_code=status.HTTP_204_NO_CONTENT, tags=["metrics"])
    async def influx_write(request: Request) -> Response:
        metrics, _ = _parse_influx_body(await request.body(), svc)
        if metrics:
            svc.received["influx"] += get_custom_store().add_metrics(metrics)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    # ---- query ------------------------------------------------------------

    @app.get("/api/v1/metrics", tags=["metrics"])
    def list_metrics(name: str | None = Query(default=None)) -> dict[str, Any]:
        data = [_metric_data(m) for m in get_custom_store().get_metrics(name)]
        return {"metrics": data, "count": len(data)}

    @app.get("/api/v1/metrics/latest", tags=["metrics"])
    def latest_metrics() -> dict[str, Any]:
        """Custom metrics as stored, plus the Prometheus-flattened system view.

        As upstream: system entries carry ``fields: {"value": v}`` and a
        nanosecond timestamp; custom metrics win on a key collision.
        """
        metrics = {key: _metric_data(m) for key, m in get_custom_store().get_latest().items()}
        for name, labels, value, ts_ns in _prometheus_view():
            key = metric_series_key(name, labels)
            if key not in metrics:
                metrics[key] = {"name": name, "tags": labels, "fields": {"value": value}, "timestamp": ts_ns}
        return {"metrics": metrics}

    @app.get("/api/v1/metrics/names", tags=["metrics"])
    def metric_names() -> dict[str, Any]:
        names = get_custom_store().get_names()
        return {"names": names, "count": len(names)}

    @app.delete("/api/v1/metrics", tags=["metrics"])
    def clear_metrics(name: str | None = Query(default=None)) -> dict[str, Any]:
        count = get_custom_store().clear(name)
        return {"cleared": count, "message": f"Cleared {count} metrics"}

    @app.get("/metrics", response_class=PlainTextResponse, tags=["metrics"])
    def prometheus() -> str:
        """Custom metrics in Prometheus text format (as upstream's :9090/metrics)."""
        lines: list[str] = []
        seen: set[str] = set()
        for metric in get_custom_store().get_latest().values():
            for name, labels, value, ts_ns in prometheus_samples(metric):
                if name not in seen:
                    lines += [f"# HELP {name} Custom metric", f"# TYPE {name} gauge"]
                    seen.add(name)
                label_str = ",".join(f'{k}="{_escape_label(str(v))}"' for k, v in labels.items())
                label_str = f"{{{label_str}}}" if label_str else ""
                lines.append(f"{name}{label_str} {value} {ts_ns // 1_000_000}")
        return "\n".join(lines) + "\n"

    # ---- SSE --------------------------------------------------------------

    async def _event_stream(request: Request) -> AsyncIterator[str]:
        interval = settings.prometheus_poller_interval_ms / 1000
        svc.sse_subscribers += 1
        try:
            while not await request.is_disconnected():
                try:
                    data = json.dumps(stream_event())
                except Exception as e:  # noqa: BLE001
                    data = json.dumps({"error": str(e), "timestamp": int(time.time() * 1000)})
                svc.sse_events_sent += 1
                yield f"data: {data}\n\n"
                await asyncio.sleep(interval)
        finally:
            svc.sse_subscribers -= 1

    @app.get("/metrics/stream", tags=["sse"])
    async def metrics_stream(request: Request) -> Response:
        accept = request.headers.get("accept", "")
        if "text/html" in accept and "text/event-stream" not in accept:
            return HTMLResponse(_STREAM_UI_HTML)
        return StreamingResponse(
            _event_stream(request),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app
