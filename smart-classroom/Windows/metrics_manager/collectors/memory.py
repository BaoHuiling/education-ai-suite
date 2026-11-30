# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""System memory, as Telegraf's ``inputs.mem`` (sizes in bytes)."""

from __future__ import annotations

import psutil  # type: ignore

from ..models import Metric
from . import HOSTNAME


class MemoryCollector:
    name = "mem"

    def setup(self) -> bool:
        return True

    def collect(self) -> list[Metric]:
        vm = psutil.virtual_memory()
        return [
            Metric(
                name="mem",
                tags={"host": HOSTNAME},
                fields={
                    "total": int(vm.total),
                    "used": int(vm.used),
                    "available": int(vm.available),
                    "used_percent": float(vm.percent),
                    "available_percent": 100.0 * vm.available / vm.total if vm.total else 0.0,
                },
            )
        ]

    def close(self) -> None:
        pass
