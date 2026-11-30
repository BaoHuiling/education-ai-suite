# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""GPU engine utilization and memory from the Windows "GPU Engine" and
"GPU Adapter Memory" performance counters.

Emitted as metrics-manager's GPU measurements:

* ``gpu_engine_usage`` (field ``usage``, %) per engine type. ``engine`` holds
  the engine class metrics-manager reports on Linux (render, compute, copy,
  video, video_enh); ``type`` keeps the Windows engine type, so VideoDecode
  and VideoEncode stay separate series of the ``video`` class.
* ``gpu_memory`` (``vram_used_bytes`` = dedicated, ``smem_used_bytes`` = shared).

Totals cover every adapter except NPUs, whose engines Windows also lists
under "GPU Engine" (they are reported by the NPU collector).
"""

from __future__ import annotations

import logging
import re
import time
from collections import defaultdict

import win32pdh

from ..models import Metric
from . import HOSTNAME
from .npu import get_npu_luids

logger = logging.getLogger(__name__)

# Windows engine type -> metrics-manager (qmassa) engine class.
ENGINE_CLASSES = {
    "3D": "render",
    "Compute": "compute",
    "Copy": "copy",
    "VideoDecode": "video",
    "VideoEncode": "video",
    "VideoProcessing": "video_enh",
}


def get_gpu_memory_total():
    """Return (total, dedicated, shared) GPU memory in use, in MB, or Nones on failure."""
    try:
        query = win32pdh.OpenQuery()
        counters_dedicated = []
        counters_shared = []

        instances = win32pdh.EnumObjectItems(None, None, "GPU Adapter Memory", win32pdh.PERF_DETAIL_WIZARD)[1]
        for inst in instances:
            counters_dedicated.append(
                win32pdh.AddCounter(query, f"\\GPU Adapter Memory({inst})\\Dedicated Usage")
            )
            counters_shared.append(
                win32pdh.AddCounter(query, f"\\GPU Adapter Memory({inst})\\Shared Usage")
            )

        win32pdh.CollectQueryData(query)

        total_dedicated = 0
        total_shared = 0

        for c in counters_dedicated:
            _, val = win32pdh.GetFormattedCounterValue(c, win32pdh.PDH_FMT_LARGE)
            total_dedicated += val

        for c in counters_shared:
            _, val = win32pdh.GetFormattedCounterValue(c, win32pdh.PDH_FMT_LARGE)
            total_shared += val

        win32pdh.CloseQuery(query)

        dedicated_mb = total_dedicated / (1024 * 1024)
        shared_mb = total_shared / (1024 * 1024)
        total_mb = dedicated_mb + shared_mb

        return total_mb, dedicated_mb, shared_mb

    except Exception as e:
        logger.error(f"Error: {e}")
        return None, None, None


def get_gpu_utilization(excluded_luids=()):
    """Return {"engtype_<Type>": percent} summed over all matching engine instances."""
    query = win32pdh.OpenQuery()
    counters = []

    _, instances = win32pdh.EnumObjectItems(None, None, "GPU Engine", win32pdh.PERF_DETAIL_WIZARD)
    engine_types = [f"engtype_{t}" for t in ENGINE_CLASSES]

    for inst in instances:
        if any(luid in inst.lower() for luid in excluded_luids):
            continue
        for engine_type in engine_types:
            if re.search(engine_type, inst, re.IGNORECASE):
                try:
                    c = win32pdh.AddCounter(query, f"\\GPU Engine({inst})\\Utilization Percentage")
                    counters.append((c, engine_type))
                except Exception as e:
                    logger.info(f"Skipping {inst}: {e}")
    win32pdh.CollectQueryData(query)
    time.sleep(0.2)
    win32pdh.CollectQueryData(query)

    engine_totals = defaultdict(float)
    for c, engine_type in counters:
        try:
            _, val = win32pdh.GetFormattedCounterValue(c, win32pdh.PDH_FMT_DOUBLE)
            engine_totals[engine_type] += val
        except Exception:
            pass

    win32pdh.CloseQuery(query)
    return engine_totals


class GpuCollector:
    name = "gpu"

    def __init__(self) -> None:
        self._npu_luids: set[str] = set()

    def setup(self) -> bool:
        win32pdh.EnumObjectItems(None, None, "GPU Engine", win32pdh.PERF_DETAIL_WIZARD)
        try:
            self._npu_luids = get_npu_luids()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"NPU detection failed, GPU totals may include NPU: {e}")
        return True

    def collect(self) -> list[Metric]:
        # Both sample at the same moment; stamp them together.
        now = time.time_ns()
        engine_totals = get_gpu_utilization(self._npu_luids)
        metrics = [
            Metric(
                name="gpu_engine_usage",
                tags={"host": HOSTNAME, "engine": engine_class, "type": engine_type},
                fields={"usage": float(engine_totals.get(f"engtype_{engine_type}", 0.0))},
                timestamp=now,
            )
            for engine_type, engine_class in ENGINE_CLASSES.items()
        ]

        _, dedicated_mb, shared_mb = get_gpu_memory_total()
        if dedicated_mb is not None:
            metrics.append(
                Metric(
                    name="gpu_memory",
                    tags={"host": HOSTNAME},
                    fields={
                        "vram_used_bytes": int(dedicated_mb * 1024 * 1024),
                        "smem_used_bytes": int(shared_mb * 1024 * 1024),
                    },
                    timestamp=now,
                )
            )
        return metrics

    def close(self) -> None:
        pass
