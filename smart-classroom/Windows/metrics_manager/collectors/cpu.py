# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Total CPU usage, as Telegraf's ``inputs.cpu`` (totalcpu, percpu = false)."""

from __future__ import annotations

import psutil  # type: ignore

from ..models import Metric
from . import HOSTNAME


class CpuCollector:
    name = "cpu"

    def setup(self) -> bool:
        # The first call only primes psutil's baseline; it returns zeros.
        psutil.cpu_times_percent(interval=None)
        return True

    def collect(self) -> list[Metric]:
        # Percentages since the previous call, i.e. averaged over the interval.
        times = psutil.cpu_times_percent(interval=None)
        return [
            Metric(
                name="cpu",
                tags={"cpu": "cpu-total", "host": HOSTNAME},
                fields={
                    "usage_user": float(times.user),
                    "usage_system": float(times.system),
                    "usage_idle": float(times.idle),
                },
            )
        ]

    def close(self) -> None:
        pass
