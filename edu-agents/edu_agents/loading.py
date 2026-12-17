# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Load a pack directory as a Python package and resolve ``module:attr`` references inside it.

The core finds packs by scanning directories and never imports one by name. Each pack directory
is registered as a package named ``edu_agents_<id>`` (agent packs) or ``edu_agents_types_<id>``
(type packs), and its manifest references code as ``<package>.<module>:<attr>``.
"""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

from .errors import PackError


def package_name(prefix: str, pack_id: str) -> str:
    return prefix + re.sub(r"[^0-9a-zA-Z_]", "_", pack_id)


def load_package(name: str, directory: Path) -> None:
    """Register ``directory`` as package ``name`` (idempotent)."""
    existing = sys.modules.get(name)
    if existing is not None:
        if Path(list(getattr(existing, "__path__", [""]))[0]) == directory:
            return
        for mod in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
            del sys.modules[mod]      # same pack id from another directory: drop the old modules
    init = directory / "__init__.py"
    if init.exists():
        spec = importlib.util.spec_from_file_location(name, init, submodule_search_locations=[str(directory)])
    else:   # a plain directory: a package without code of its own
        spec = importlib.machinery.ModuleSpec(name, None, is_package=True)
        spec.submodule_search_locations = [str(directory)]
    if spec is None:
        raise PackError(f"cannot load package from {directory.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    if spec.loader is not None:
        spec.loader.exec_module(module)


def resolve(ref: str, package: str) -> Any:
    """Resolve ``package.module:attr``. The module must belong to ``package``."""
    if ":" not in ref:
        raise PackError(f"reference {ref!r} must look like module:attr")
    module_name, attr = ref.split(":", 1)
    if module_name != package and not module_name.startswith(package + "."):
        raise PackError(f"reference {ref!r} must point inside package {package}")
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:  # the pack's own code failed to import
        raise PackError(f"cannot import {module_name}: {type(exc).__name__}: {exc}") from exc
    try:
        return getattr(module, attr)
    except AttributeError as exc:
        raise PackError(f"{module_name} has no attribute {attr}") from exc
