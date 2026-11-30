# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Package power, emitted as metrics-manager's ``rapl_power`` measurement
(field ``power_w``, tag ``domain`` = ``package-<n>``)."""

from __future__ import annotations

import logging
import re
import time

import win32pdh

from ..models import Metric
from . import HOSTNAME

logger = logging.getLogger(__name__)

# Package power from the Windows "Energy Meter" counters, which expose the
# Intel RAPL domains (RAPL_Package0_PKG, ..._PP0 cores, ..._PP1 graphics, ...).
# Readable without admin rights or an extra driver. "Power" is in milliwatts
# and PDH computes it from the energy delta between two collections, so with a
# long-lived query each sample is the average over the whole interval.
_PACKAGE_SUFFIX = "_pkg"
_PACKAGE_INDEX = re.compile(r"package(\d+)", re.IGNORECASE)


def get_package_power_instances():
    """Return the Energy Meter instances that measure whole-package power."""
    _, instances = win32pdh.EnumObjectItems(None, None, "Energy Meter", win32pdh.PERF_DETAIL_WIZARD)
    return [inst for inst in instances if inst.lower().endswith(_PACKAGE_SUFFIX)]


def rapl_domain(instance: str) -> str:
    """Map "RAPL_Package0_PKG" to "package-0", the Linux powercap zone name."""
    m = _PACKAGE_INDEX.search(instance)
    return f"package-{m.group(1)}" if m else instance.lower()


class PowerCollector:
    name = "power"

    def __init__(self) -> None:
        self._query = None
        self._counters: list[tuple[str, object]] = []

    def setup(self) -> bool:
        instances = get_package_power_instances()
        if not instances:
            logger.warning("No RAPL package power counter found")
            return False
        self._query = win32pdh.OpenQuery()
        self._counters = [
            (rapl_domain(inst), win32pdh.AddCounter(self._query, rf"\Energy Meter({inst})\Power"))
            for inst in instances
        ]
        win32pdh.CollectQueryData(self._query)
        logger.info(f"Power counters: {', '.join(instances)}")
        return True

    def collect(self) -> list[Metric]:
        win32pdh.CollectQueryData(self._query)
        now = time.time_ns()
        metrics = []
        for domain, counter in self._counters:
            power_mw = win32pdh.GetFormattedCounterValue(counter, win32pdh.PDH_FMT_DOUBLE)[1]
            metrics.append(
                Metric(
                    name="rapl_power",
                    tags={"host": HOSTNAME, "domain": domain},
                    fields={"power_w": round(power_mw / 1000.0, 3)},
                    timestamp=now,
                )
            )
        return metrics

    def close(self) -> None:
        if self._query is not None:
            win32pdh.CloseQuery(self._query)
            self._query = None
