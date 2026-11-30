# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Built-in system collectors (the Windows stand-in for metrics-manager's Telegraf inputs).

Each collector emits metrics under the measurement and field names
metrics-manager publishes on Linux, so its Prometheus-flattened names
(``cpu_usage_idle``, ``mem_used_percent``, ``gpu_engine_usage_usage``,
``npu_utilization``, ``rapl_power_power_w``, ...) are the same on both.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Callable, Protocol

from ..models import Metric

logger = logging.getLogger(__name__)

HOSTNAME = socket.gethostname()


class Collector(Protocol):
    name: str

    def setup(self) -> bool:
        """Prepare to collect; False if this machine has nothing to report."""

    def collect(self) -> list[Metric]:
        """One sample. Raising skips the sample; the next one is still taken."""

    def close(self) -> None: ...


def default_collectors() -> list[Collector]:
    from .cpu import CpuCollector
    from .gpu import GpuCollector
    from .memory import MemoryCollector
    from .npu import NpuCollector
    from .power import PowerCollector

    return [CpuCollector(), MemoryCollector(), GpuCollector(), NpuCollector(), PowerCollector()]


class CollectorRunner:
    """Runs every collector on its own thread at a fixed interval."""

    def __init__(
        self,
        collectors: list[Collector],
        interval_seconds: float,
        publish: Callable[[list[Metric]], None],
    ) -> None:
        self._collectors = collectors
        self._interval = max(float(interval_seconds), 0.1)
        self._publish = publish
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.active: list[str] = []

    def start(self) -> None:
        self._stop.clear()
        for collector in self._collectors:
            thread = threading.Thread(
                target=self._run, args=(collector,), name=f"collector-{collector.name}", daemon=True
            )
            self._threads.append(thread)
            thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout)
        self._threads = []

    def _run(self, collector: Collector) -> None:
        try:
            if not collector.setup():
                logger.warning("%s collector disabled: nothing to collect on this machine", collector.name)
                return
        except Exception as e:  # noqa: BLE001 - one broken collector must not stop the others
            logger.warning("%s collector disabled: %s", collector.name, e)
            return

        self.active.append(collector.name)
        logger.info("%s collector started (every %.1fs)", collector.name, self._interval)
        errors = 0
        try:
            while not self._stop.is_set():
                started = time.perf_counter()
                try:
                    metrics = collector.collect()
                    if metrics:
                        self._publish(metrics)
                    errors = 0
                except Exception as e:  # noqa: BLE001
                    errors += 1
                    # Log the first failure of a run, then stay quiet until it recovers.
                    log = logger.error if errors == 1 else logger.debug
                    log("%s collector error: %s", collector.name, e)
                elapsed = time.perf_counter() - started
                self._stop.wait(max(0.0, self._interval - elapsed))
        finally:
            try:
                collector.close()
            except Exception:  # noqa: BLE001
                pass
            if collector.name in self.active:
                self.active.remove(collector.name)
            logger.info("%s collector stopped", collector.name)
