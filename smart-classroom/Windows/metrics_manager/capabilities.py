# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Platform and device inventory for ``GET /api/v1/capabilities``.

Same response shape as metrics-manager, filled from WMI, cpuinfo and psutil
instead of sysfs/lspci. Hardware does not change while we run, so the
inventory is detected once; only free storage is refreshed per request.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import platform
import re
import threading
import time
from typing import Any

import psutil  # type: ignore

logger = logging.getLogger(__name__)

_GIB = 1024**3
_VENDORS = {"8086": "Intel", "10de": "NVIDIA", "1002": "AMD", "1414": "Microsoft"}
_PCI_IDS = re.compile(r"VEN_([0-9A-F]{4})&DEV_([0-9A-F]{4})", re.IGNORECASE)
# Intel discrete GPUs: Arc A-/B-series.
_INTEL_DGPU = re.compile(r"Arc\(TM\)\s+[AB]\d{3}", re.IGNORECASE)
# Display adapters that are not GPUs.
_NOT_A_GPU = re.compile(r"basic display|remote display|indirect display|virtual", re.IGNORECASE)

_lock = threading.Lock()
_inventory: dict[str, Any] | None = None


def _wmi_query(fn):
    """Run fn(wmi_connection) with COM initialised on this thread."""
    import pythoncom
    import wmi

    pythoncom.CoInitialize()
    try:
        return fn(wmi.WMI())
    finally:
        pythoncom.CoUninitialize()


def _pci_ids(pnp_device_id: str | None) -> tuple[str | None, str | None]:
    m = _PCI_IDS.search(pnp_device_id or "")
    return (m.group(1).lower(), m.group(2).lower()) if m else (None, None)


def _detect_cpu() -> dict[str, Any]:
    try:
        import cpuinfo

        model = cpuinfo.get_cpu_info().get("brand_raw")
    except Exception:  # noqa: BLE001
        model = None
    model = model or platform.processor() or "CPU"
    return {
        "id": "cpu0",
        "category": "cpu",
        "present": True,
        "commercial_reference": model,
        "model": model,
        "vendor": "8086" if "intel" in model.lower() else None,
        "vendor_name": "Intel" if "intel" in model.lower() else None,
        "capabilities": ["utilization"],
        "sw_functional_capabilities": ["inference"],
        "specs": {
            "physical_cores": psutil.cpu_count(logical=False),
            "logical_cores": psutil.cpu_count(logical=True),
        },
    }


def _detect_gpus(conn) -> list[dict[str, Any]]:
    gpus = []
    for adapter in conn.Win32_VideoController():
        name = (adapter.Name or "").strip()
        if not name or _NOT_A_GPU.search(name):
            continue
        vendor, device = _pci_ids(adapter.PNPDeviceID)
        vendor_name = _VENDORS.get(vendor or "") or adapter.AdapterCompatibility
        is_intel = vendor == "8086" or "intel" in name.lower()
        discrete = bool(_INTEL_DGPU.search(name)) if is_intel else vendor in ("10de", "1002")
        gpus.append(
            {
                "category": "dgpu" if discrete else "igpu",
                "present": True,
                "commercial_reference": name,
                "model": name,
                "vendor": vendor,
                "vendor_name": vendor_name,
                "pci_device": device,
                "driver": adapter.DriverVersion,
                "capabilities": ["engine_usage", "memory"],
                "sw_functional_capabilities": ["inference", "media"],
                "details": {"pnp_device_id": adapter.PNPDeviceID},
            }
        )
    return gpus


def _detect_npus(conn) -> list[dict[str, Any]]:
    npus = []
    # Filter in WQL: enumerating every PnP entity takes seconds.
    wql = (
        "SELECT Name, PNPDeviceID, Service FROM Win32_PnPEntity "
        "WHERE Name LIKE '%AI Boost%' OR Name LIKE '%NPU%'"
    )
    for device in conn.query(wql):
        name = device.Name or ""
        if "AI Boost" not in name and not re.search(r"\bNPU\b", name):
            continue
        vendor, pci_device = _pci_ids(device.PNPDeviceID)
        if pci_device is None:
            continue  # software/ACPI companions of the NPU, not the device
        npus.append(
            {
                "category": "npu",
                "present": True,
                "commercial_reference": name,
                "model": name,
                "vendor": vendor,
                "vendor_name": _VENDORS.get(vendor or ""),
                "pci_device": pci_device,
                "driver": getattr(device, "Service", None),
                "capabilities": ["utilization"],
                "sw_functional_capabilities": ["inference"],
                "details": {"pnp_device_id": device.PNPDeviceID},
            }
        )
    return npus


def _detect_system(conn) -> dict[str, Any]:
    info: dict[str, Any] = {}
    try:
        cs = conn.Win32_ComputerSystem()[0]
        info = {"vendor_name": cs.Manufacturer, "product_name": cs.Model}
    except Exception:  # noqa: BLE001
        pass
    try:
        # SMBIOSMemoryType 34 = DDR5, 35 = LPDDR5, 26 = DDR4, 30 = LPDDR4
        smbios = {26: "DDR4", 30: "LPDDR4", 34: "DDR5", 35: "LPDDR5"}
        types = {smbios.get(int(m.SMBIOSMemoryType or 0)) for m in conn.Win32_PhysicalMemory()}
        types.discard(None)
        info["memory_type"] = sorted(types)[0] if len(types) == 1 else None
    except Exception:  # noqa: BLE001
        pass
    return info


def _detect_inventory() -> dict[str, Any]:
    devices: list[dict[str, Any]] = [_detect_cpu()]
    system: dict[str, Any] = {}
    try:
        gpus, npus, system = _wmi_query(lambda c: (_detect_gpus(c), _detect_npus(c), _detect_system(c)))
        devices += gpus + npus
    except Exception as e:  # noqa: BLE001
        logger.warning("WMI device detection failed: %s", e)

    counters: dict[str, int] = {}
    for device in devices:
        category = device["category"]
        device["id"] = device.get("id") or f"{category}{counters.get(category, 0)}"
        counters[category] = counters.get(category, 0) + 1
    return {"devices": devices, "system": system}


def warm_up() -> None:
    """Detect the inventory ahead of the first request (WMI is slow)."""
    threading.Thread(target=_inventory_cached, name="capabilities-warmup", daemon=True).start()


def _inventory_cached() -> dict[str, Any]:
    global _inventory
    with _lock:
        if _inventory is None:
            _inventory = _detect_inventory()
        return _inventory


def _storage() -> dict[str, Any]:
    drive = os.environ.get("SystemDrive", "C:") + "\\"
    try:
        usage = psutil.disk_usage(drive)
    except OSError:
        return {}
    return {
        "mount_point": drive,
        "total_capacity_gib": round(usage.total / _GIB, 2),
        "available_gib": round(usage.free / _GIB, 2),
        "total_bytes": usage.total,
        "available_bytes": usage.free,
    }


def get_capabilities_snapshot(profile: str = "minimal") -> dict[str, Any]:
    inventory = _inventory_cached()
    system = inventory["system"]
    devices = inventory["devices"]
    hostname = platform.node()

    summary = {"cpu": 0, "igpu": 0, "dgpu": 0, "npu": 0}
    for device in devices:
        summary[device["category"]] = summary.get(device["category"], 0) + 1

    memory = {"installed_gib": round(psutil.virtual_memory().total / _GIB, 2)}
    if system.get("memory_type"):
        memory["type"] = system["memory_type"]

    if profile == "minimal":
        keep = ("id", "category", "present", "commercial_reference", "capabilities")
        devices = [{k: d[k] for k in keep if k in d} for d in devices]

    return {
        "generated_at": int(time.time()),
        "profile": profile,
        "categories": {},
        "platform": {
            "hostname": hostname,
            "vendor": None,
            "vendor_name": system.get("vendor_name"),
            "os": platform.system(),
            "kernel": platform.version(),
            "architecture": platform.machine().lower(),
            "system": {
                "hostname": hostname,
                "vendor_name": system.get("vendor_name"),
                "product_name": system.get("product_name"),
            },
            "system_memory": memory,
            "system_storage": _storage(),
            "device_summary": summary,
        },
        "devices": devices,
        "inference_runtimes": {
            "openvino": importlib.util.find_spec("openvino") is not None,
        },
    }
