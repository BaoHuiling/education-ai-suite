# Metrics Manager (Windows)

On Windows, resource-utilization telemetry (CPU, GPU, NPU, memory, power) runs
as its own service, `metrics_manager`. Its HTTP API is compatible with the
[metrics-manager](https://github.com/open-edge-platform/edge-ai-libraries/tree/main/microservices/metrics-manager)
microservice.

## How it runs

- The backend (`main.py`) starts it at startup with
  `python -m metrics_manager --port 9095 --interval <monitoring.interval>`.
  The backend stops it on exit. Its output appears in the backend log as
  `[metrics_manager] ...`, and the desktop app lists it as **Metrics Manager**.
- If something already answers `GET /health` on the port, the backend uses
  that instead of starting a second copy.
- To use a service that runs elsewhere, set the URL. The backend then does
  not start one itself:

  ```yaml
  # config.yaml
  monitoring:
    interval: 2
    metrics_manager:
      url: "http://127.0.0.1:9095"   # or the METRICS_MANAGER_URL environment variable
      port: 9095
  ```

- Port 9095 is used because metrics-manager's default (9090) was ChromaDB's
  port here.

To run it by hand from `smart-classroom/Windows`:

```powershell
..\smartclassroom\Scripts\python.exe -m metrics_manager --port 9095 --interval 1
```

## How the backend uses it

The service only keeps the latest value of each series, but the Resource
Utilization panel charts a whole session. While a session is monitored
(`POST /start-monitoring`), `monitoring/monitor.py` polls
`GET /api/v1/metrics/latest` and appends each new sample to the session's
`utilization_logs/*.csv`. The mapping understands both this service and an
upstream (Linux) metrics-manager.

The backend's `GET /metrics` (header `x-session-id`) serves those files to the
UI as columnar JSON, incrementally:

```json
{
  "cursor": "…",
  "reset": true,
  "series": {
    "cpu_utilization": {"t": [1795000000000], "value": [8.5]},
    "memory": {"t": [], "total_gb": [], "available_gb": [], "used_gb": [], "percent": []},
    "gpu_utilization": {"t": [], "total_mb": [], "dedicated_mb": [], "shared_mb": [], "3d": [],
                        "video_encode": [], "video_decode": [], "video_processing": [], "copy": [], "compute": []},
    "npu_utilization": {"t": [], "value": []},
    "power": {"t": [], "value": []}
  }
}
```

- `t` is in epoch milliseconds. Values are rounded to 2 decimals.
- Pass the response's `cursor` back as `?cursor=…` to receive only the rows
  recorded since, with `reset: false`. The client appends these rows.
- A request without a cursor gets the whole session with `reset: true`, and
  the client replaces what it holds. So does a request whose cursor no longer
  applies: one from another session, from before a backend restart or a new
  monitoring run, or from before a CSV was replaced.
- Responses over 1 KB are gzipped when the client sends
  `Accept-Encoding: gzip`.

## API

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/health`, `/api/health` | `/api/health` also lists the running collectors |
| GET | `/api/v1/stats` | Request, ingestion and SSE counters |
| GET | `/api/v1/capabilities?profile=minimal\|expanded` | Built from WMI, cpuinfo and psutil |
| POST | `/api/v1/metrics`, `/api/v1/metrics/simple`, `/api/v1/metrics/influx`, `/api/v1/metrics/otlp`, `/write` | Custom metrics; same request and response bodies as upstream |
| GET | `/api/v1/metrics[?name=]`, `/api/v1/metrics/names` | Custom metrics |
| GET | `/api/v1/metrics/latest` | Custom metrics plus the system metrics, flattened Prometheus-style |
| DELETE | `/api/v1/metrics[?name=]` | Clear custom metrics |
| GET | `/metrics` | Custom metrics in Prometheus text format |
| GET | `/metrics/stream` | SSE with system and custom metrics (HTML view in a browser) |

How it differs from upstream, because there is no Telegraf on Windows:

- System metrics come from collectors built into the service. They appear in
  `/api/v1/metrics/latest` and `/metrics/stream` the way Telegraf's output
  does upstream.
- There is no separate `:9273` Prometheus endpoint.
- Custom metrics stay in memory and are not forwarded anywhere.
- There is no rate limiting. The service binds to `127.0.0.1` by default.

## System metrics

Names and units match metrics-manager's, so the same queries work on both
platforms:

| Metric | Tags | Source |
| --- | --- | --- |
| `cpu_usage_user`, `cpu_usage_system`, `cpu_usage_idle` (%) | `cpu="cpu-total"` | psutil |
| `mem_total`, `mem_used`, `mem_available` (bytes), `mem_used_percent`, `mem_available_percent` | | psutil |
| `gpu_engine_usage_usage` (%) | `engine` = render / compute / copy / video / video_enh; `type` = the Windows engine type (3D, Compute, Copy, VideoDecode, VideoEncode, VideoProcessing) | "GPU Engine" counters; NPU adapters are excluded |
| `gpu_memory_vram_used_bytes`, `gpu_memory_smem_used_bytes` | | "GPU Adapter Memory" (dedicated, shared) |
| `npu_utilization` (%) | | "GPU Engine" counters of compute-only adapters (same as Task Manager) |
| `rapl_power_power_w` | `domain="package-<n>"` | "Energy Meter" RAPL package counters |

Every series also has a `host` tag. If a machine has no NPU or no RAPL
counters, those series are absent rather than reported as zero.

Environment variables (overridden by the command-line flags): `HOST`,
`METRICS_PORT`, `COLLECTION_INTERVAL_SECONDS`, `LOG_LEVEL`,
`METRICS_RETENTION_SECONDS`, `MAX_METRICS_BATCH_SIZE`, `MAX_METRICS_IN_MEMORY`,
`PROMETHEUS_POLLER_INTERVAL_MS` and `CORS_ORIGINS`.
