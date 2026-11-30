# Copyright (C) 2025-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Metric data model and input parsers.

Mirrors ``app/models.py`` of the metrics-manager so that requests accepted
there are accepted here with the same meaning: JSON batch, simple, InfluxDB
line protocol and OTLP/JSON input, and the same ``name{tag=value,...}``
series keys.
"""

from __future__ import annotations

import math
import time
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from .settings import get_settings

_SERIES_KEY_ESCAPES = str.maketrans({"\\": "\\\\", ",": "\\,", "=": "\\="})


def metric_series_key(name: str, tags: dict[str, str] | None) -> str:
    """Identify a series without confusing label content with key separators."""
    if not tags:
        return name
    labels = ",".join(
        f"{key.translate(_SERIES_KEY_ESCAPES)}={value.translate(_SERIES_KEY_ESCAPES)}"
        for key, value in sorted(tags.items())
    )
    return f"{name}{{{labels}}}"


def normalize_timestamp_ns(value: int | float | str | None) -> int:
    """Seconds (< 1e12), milliseconds (< 1e15) or nanoseconds -> nanoseconds."""
    if value is None:
        return time.time_ns()
    if isinstance(value, str):
        value = float(value)
    if value < 1e12:
        return int(value * 1e9)
    if value < 1e15:
        return int(value * 1e6)
    return int(value)


class MetricType(StrEnum):
    GAUGE = "gauge"
    COUNTER = "counter"
    HISTOGRAM = "histogram"
    SUMMARY = "summary"


class Metric(BaseModel):
    """One data point: a measurement name, its fields, tags and a timestamp (ns)."""

    name: str = Field(..., min_length=1, max_length=256, description="Metric name")
    fields: dict[str, int | float | str | bool] = Field(
        ..., min_length=1, description="Metric field values (at least one required)"
    )
    tags: dict[str, str] | None = Field(
        default_factory=dict, description="Metric tags/labels"
    )
    timestamp: int | None = Field(
        default_factory=time.time_ns,
        description="Unix timestamp (seconds, milliseconds or nanoseconds)",
    )
    metric_type: MetricType = Field(
        default=MetricType.GAUGE, description="Type of metric"
    )

    @field_validator("timestamp", mode="before")
    @classmethod
    def _normalize_timestamp(cls, v: int | float | str | None) -> int:
        return normalize_timestamp_ns(v)

    @property
    def series_key(self) -> str:
        return metric_series_key(self.name, self.tags)

    def to_telegraf_json(self) -> dict[str, Any]:
        """Telegraf JSON shape, with the timestamp in seconds (as upstream)."""
        ts = self.timestamp // 1_000_000_000 if self.timestamp else int(time.time())
        return {
            "name": self.name,
            "tags": self.tags or {},
            "fields": self.fields,
            "timestamp": ts,
        }


class MetricsBatch(BaseModel):
    metrics: list[Metric] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _check_batch_size(self) -> MetricsBatch:
        limit = get_settings().max_metrics_batch_size
        if len(self.metrics) > limit:
            raise ValueError(
                f"Batch size {len(self.metrics)} exceeds the configured limit of {limit}"
            )
        return self


class SimpleMetric(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    value: int | float = Field(..., description="Metric value")
    tags: dict[str, str] | None = Field(default_factory=dict)
    timestamp: int | float | None = Field(
        default=None,
        description="Unix timestamp in seconds, milliseconds or nanoseconds; defaults to now.",
    )

    def to_metric(self) -> Metric:
        return Metric.model_validate(
            {
                "name": self.name,
                "fields": {"value": self.value},
                "tags": self.tags,
                "timestamp": self.timestamp,
            }
        )


# ---------------------------------------------------------------------------
# InfluxDB line protocol
# ---------------------------------------------------------------------------


def _split_unescaped(s: str, sep: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    in_quotes = False
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            current.append(s[i : i + 2])
            i += 2
            continue
        if ch == '"':
            in_quotes = not in_quotes
        if ch == sep and not in_quotes:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    parts.append("".join(current))
    return parts


def _split_key_value(s: str) -> tuple[str, str] | None:
    """Split ``key=value`` at the first unescaped ``=``."""
    parts = _split_unescaped(s, "=")
    if len(parts) < 2:
        return None
    return parts[0], "=".join(parts[1:])


def _unescape_tag(s: str) -> str:
    return s.replace("\\,", ",").replace("\\ ", " ").replace("\\=", "=")


def _unescape_string_field(s: str) -> str:
    return s.replace('\\"', '"').replace("\\\\", "\\")


def parse_influx_line(line: str) -> Metric | None:
    """Parse ``measurement[,tag=v...] field=v[,...] [timestamp]``; None if invalid."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    try:
        parts = _split_unescaped(line, " ")
        if len(parts) < 2:
            return None

        meas_tags = _split_unescaped(parts[0], ",")
        name = _unescape_tag(meas_tags[0])
        tags: dict[str, str] = {}
        for tag in meas_tags[1:]:
            kv = _split_key_value(tag)
            if kv:
                tags[_unescape_tag(kv[0])] = _unescape_tag(kv[1])

        fields: dict[str, int | float | str | bool] = {}
        for field in _split_unescaped(parts[1], ","):
            kv = _split_key_value(field)
            if not kv:
                continue
            k, v = kv
            key = _unescape_tag(k)
            if v.endswith(("i", "u")) and v[:-1].lstrip("-").isdigit():
                fields[key] = int(v[:-1])
            elif len(v) >= 2 and v.startswith('"') and v.endswith('"'):
                fields[key] = _unescape_string_field(v[1:-1])
            elif v.lower() in ("t", "true", "f", "false"):
                fields[key] = v.lower() in ("t", "true")
            else:
                try:
                    fields[key] = float(v)
                except ValueError:
                    fields[key] = v

        timestamp = None
        if len(parts) > 2 and parts[2].strip():
            try:
                timestamp = int(parts[2])
            except ValueError:
                pass

        return Metric(name=name, fields=fields, tags=tags, timestamp=timestamp)
    except Exception:  # noqa: BLE001 - a bad line is reported by the caller
        return None


# ---------------------------------------------------------------------------
# OpenTelemetry (OTLP/JSON)
# ---------------------------------------------------------------------------


def _otlp_attribute_value(value: dict[str, Any]) -> str:
    for key in ("stringValue", "intValue", "doubleValue"):
        if key in value:
            return str(value[key])
    if "boolValue" in value:
        return "true" if value["boolValue"] else "false"
    return ""


def _otlp_attributes(attributes: list[dict[str, Any]]) -> dict[str, str]:
    return {
        a.get("key", ""): _otlp_attribute_value(a.get("value", {})) for a in attributes
    }


_OTLP_TEMPORALITY: dict[int | str, str] = {
    1: "delta",
    2: "cumulative",
    "AGGREGATION_TEMPORALITY_DELTA": "delta",
    "AGGREGATION_TEMPORALITY_CUMULATIVE": "cumulative",
}


def _otlp_temporality(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int | str):
        return None
    return _OTLP_TEMPORALITY.get(value)


def _otlp_int(value: Any) -> int:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ValueError(f"not an integer: {value!r}")
    return int(value)


def _otlp_finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _otlp_point_fields(
    dp: dict[str, Any], metric_type: MetricType
) -> dict[str, int | float]:
    if dp.get("asDouble") is not None:
        return {"value": dp["asDouble"]}
    if "asInt" in dp:
        return {"value": _otlp_int(dp["asInt"])}
    if metric_type == MetricType.HISTOGRAM:
        count = _otlp_int(dp.get("count", 0))
        if count < 0:
            raise ValueError(f"negative histogram count: {count}")
        fields: dict[str, int | float] = {"count": count}
        for key in ("sum", "min", "max"):
            if dp.get(key) is not None:
                number = _otlp_finite_float(dp[key])
                if number is not None:
                    fields[key] = number
        if "sum" in fields and count > 0:
            fields["avg"] = fields["sum"] / count
        return fields
    return {"value": 0}


class OpenTelemetryMetric(BaseModel):
    resource_metrics: list[dict[str, Any]] = Field(
        default_factory=list, alias="resourceMetrics"
    )

    def to_metrics(self) -> list[Metric]:
        """Gauge/sum points -> ``value``; histograms -> count/sum/min/max/avg."""
        metrics: list[Metric] = []
        for rm in self.resource_metrics:
            resource_attrs = _otlp_attributes(
                rm.get("resource", {}).get("attributes", [])
            )
            for sm in rm.get("scopeMetrics", []):
                for m in sm.get("metrics", []):
                    name = m.get("name", "unknown")
                    data: dict[str, Any] = {}
                    metric_type = MetricType.GAUGE
                    temporality = None
                    if "gauge" in m:
                        data = m["gauge"]
                    elif "sum" in m:
                        data = m["sum"]
                        temporality = _otlp_temporality(
                            data.get("aggregationTemporality")
                        )
                    elif "histogram" in m:
                        data = m["histogram"]
                        metric_type = MetricType.HISTOGRAM
                        temporality = _otlp_temporality(
                            data.get("aggregationTemporality")
                        )
                    for dp in data.get("dataPoints", []):
                        try:
                            fields = _otlp_point_fields(dp, metric_type)
                        except (TypeError, ValueError):
                            continue
                        tags = dict(resource_attrs)
                        tags.update(_otlp_attributes(dp.get("attributes", [])))
                        if temporality:
                            tags["temporality"] = temporality
                        metrics.append(
                            Metric(
                                name=name,
                                fields=fields,
                                tags=tags,
                                timestamp=dp.get("timeUnixNano"),
                                metric_type=metric_type,
                            )
                        )
        return metrics


# ---------------------------------------------------------------------------
# Prometheus flattening (Telegraf prometheus_client, metric_version = 1)
# ---------------------------------------------------------------------------


def _sanitize_prometheus_name(name: str) -> str:
    out = "".join(c if c.isalnum() or c in "_:" else "_" for c in name)
    return f"_{out}" if out[:1].isdigit() else out


def prometheus_samples(metric: Metric) -> list[tuple[str, dict[str, str], float, int]]:
    """Flatten a metric the way metrics-manager's Telegraf exports it.

    ``<measurement>_<field>`` per numeric field (just ``<measurement>`` for a
    field called ``value``), booleans as 0/1, string fields as labels
    (``string_as_label = true``). Returns ``(name, labels, value, ts_ns)``.
    """
    labels = {_sanitize_prometheus_name(k): v for k, v in (metric.tags or {}).items()}
    for key, value in metric.fields.items():
        if isinstance(value, str):
            labels[_sanitize_prometheus_name(key)] = value
    ts = metric.timestamp or time.time_ns()
    samples = []
    for key, value in metric.fields.items():
        if isinstance(value, str):
            continue
        number = (
            float(value) if not isinstance(value, bool) else (1.0 if value else 0.0)
        )
        if not math.isfinite(number):
            continue
        raw = metric.name if key == "value" else f"{metric.name}_{key}"
        samples.append((_sanitize_prometheus_name(raw), labels, number, ts))
    return samples
