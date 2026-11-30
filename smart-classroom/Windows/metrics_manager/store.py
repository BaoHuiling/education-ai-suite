# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""In-memory metric stores.

``CustomMetricStore`` holds metrics pushed through the API with
metrics-manager's semantics (retention window, size cap with oldest-first
eviction, latest value per series). ``SystemMetricStore`` stands in for
Telegraf's Prometheus output: it keeps the latest sample of every series the
built-in collectors produce. Collectors run on their own threads, so both are
guarded by plain locks and never held across I/O.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from .models import Metric
from .settings import get_settings


@dataclass(eq=False)
class _Stored:
    metric: Metric
    expires_at: float


class CustomMetricStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._metrics: dict[str, deque[_Stored]] = defaultdict(deque)
        # Insertion order across names, for oldest-first eviction.
        self._order: deque[tuple[str, _Stored]] = deque()

    def add_metrics(self, metrics: list[Metric]) -> int:
        settings = get_settings()
        expires_at = time.time() + settings.metrics_retention_seconds
        with self._lock:
            self._cleanup_expired()
            for metric in metrics:
                stored = _Stored(metric, expires_at)
                self._metrics[metric.name].append(stored)
                self._order.append((metric.name, stored))
            self._evict_over(settings.max_metrics_in_memory)
        return len(metrics)

    def get_metrics(self, name: str | None = None) -> list[Metric]:
        with self._lock:
            self._cleanup_expired()
            if name:
                return [s.metric for s in self._metrics.get(name, [])]
            return [s.metric for stored in self._metrics.values() for s in stored]

    def get_latest(self) -> dict[str, Metric]:
        """Latest point of every series, keyed ``name{tag=value,...}``."""
        with self._lock:
            self._cleanup_expired()
            latest: dict[str, Metric] = {}
            for stored in self._metrics.values():
                for s in stored:
                    key = s.metric.series_key
                    current = latest.get(key)
                    if current is None or (s.metric.timestamp or 0) > (current.timestamp or 0):
                        latest[key] = s.metric
            return latest

    def get_names(self) -> list[str]:
        with self._lock:
            self._cleanup_expired()
            return list(self._metrics)

    def clear(self, name: str | None = None) -> int:
        with self._lock:
            if name:
                count = len(self._metrics.pop(name, []))
                self._order = deque(item for item in self._order if item[0] != name)
            else:
                count = sum(len(v) for v in self._metrics.values())
                self._metrics.clear()
                self._order.clear()
            return count

    def stats(self) -> dict[str, Any]:
        settings = get_settings()
        with self._lock:
            self._cleanup_expired()
            counts = {name: len(v) for name, v in self._metrics.items()}
            return {
                "total_metrics": sum(counts.values()),
                "metric_names": list(counts),
                "metric_counts": counts,
                "retention_seconds": settings.metrics_retention_seconds,
                "max_metrics": settings.max_metrics_in_memory,
                # No Telegraf on Windows: metrics are served from this process.
                "telegraf_endpoint": None,
            }

    # Callers hold self._lock.
    def _cleanup_expired(self) -> None:
        now = time.time()
        # Everything shares one retention period, so expiry follows insertion order.
        while self._order and self._order[0][1].expires_at <= now:
            self._remove_oldest()

    def _evict_over(self, limit: int) -> None:
        while len(self._order) > max(limit, 0):
            self._remove_oldest()

    def _remove_oldest(self) -> None:
        # Buckets fill in the same order as self._order, so the globally
        # oldest point is always at the front of its own bucket.
        name, _ = self._order.popleft()
        bucket = self._metrics.get(name)
        if bucket:
            bucket.popleft()
            if not bucket:
                del self._metrics[name]


@dataclass
class SystemMetricStore:
    """Latest sample per series from the built-in collectors."""

    _lock: threading.Lock = field(default_factory=threading.Lock)
    _series: dict[str, tuple[Metric, float]] = field(default_factory=dict)

    def update(self, metrics: list[Metric]) -> None:
        now = time.monotonic()
        with self._lock:
            for metric in metrics:
                self._series[metric.series_key] = (metric, now)

    def snapshot(self) -> list[Metric]:
        max_age = get_settings().system_metric_expiration_seconds
        now = time.monotonic()
        with self._lock:
            stale = [k for k, (_, seen) in self._series.items() if now - seen > max_age]
            for key in stale:
                del self._series[key]
            return [metric for metric, _ in self._series.values()]

    def clear(self) -> None:
        with self._lock:
            self._series.clear()


_custom_store: CustomMetricStore | None = None
_system_store: SystemMetricStore | None = None


def get_custom_store() -> CustomMetricStore:
    global _custom_store
    if _custom_store is None:
        _custom_store = CustomMetricStore()
    return _custom_store


def get_system_store() -> SystemMetricStore:
    global _system_store
    if _system_store is None:
        _system_store = SystemMetricStore()
    return _system_store


def reset_stores() -> None:
    """Fresh stores (tests)."""
    global _custom_store, _system_store
    _custom_store = CustomMetricStore()
    _system_store = SystemMetricStore()
