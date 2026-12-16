# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Service settings.

Environment variable names follow metrics-manager's (case-insensitive, no
prefix) where the setting exists there; command-line flags override them.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

DEFAULT_PORT = 9095  # not upstream's 9090: ChromaDB held it when this was chosen; kept for existing configs


def _env(name: str, default: str) -> str:
    for key in (name, name.lower()):
        if key in os.environ:
            return os.environ[key]
    return default


@dataclass
class Settings:
    service_name: str = "metrics-manager-windows"
    host: str = field(default_factory=lambda: _env("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(_env("METRICS_PORT", str(DEFAULT_PORT))))
    log_level: str = field(default_factory=lambda: _env("LOG_LEVEL", "INFO").upper())
    # How often the built-in system collectors sample (Telegraf's `interval`).
    collection_interval_seconds: float = field(
        default_factory=lambda: float(_env("COLLECTION_INTERVAL_SECONDS", "1"))
    )
    # System series not refreshed for this long are dropped, like Telegraf's
    # prometheus_client expiration_interval.
    system_metric_expiration_seconds: float = 60.0
    metrics_retention_seconds: int = field(
        default_factory=lambda: int(_env("METRICS_RETENTION_SECONDS", "300"))
    )
    max_metrics_batch_size: int = field(
        default_factory=lambda: int(_env("MAX_METRICS_BATCH_SIZE", "1000"))
    )
    max_metrics_in_memory: int = field(
        default_factory=lambda: int(_env("MAX_METRICS_IN_MEMORY", "100000"))
    )
    # SSE push period (/metrics/stream).
    prometheus_poller_interval_ms: int = field(
        default_factory=lambda: int(_env("PROMETHEUS_POLLER_INTERVAL_MS", "500"))
    )
    # Comma-separated; empty disables CORS (the backend calls us server-side).
    cors_origins: list[str] = field(
        default_factory=lambda: [
            o.strip() for o in _env("CORS_ORIGINS", "").split(",") if o.strip()
        ]
    )


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def configure(**overrides) -> Settings:
    """Replace the active settings (CLI flags, tests)."""
    global _settings
    settings = Settings()
    for key, value in overrides.items():
        if value is not None:
            setattr(settings, key, value)
    _settings = settings
    return settings
