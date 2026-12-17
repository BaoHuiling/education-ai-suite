# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""requirements.txt pins every dependency of pyproject.toml, inside the range pyproject allows."""

from __future__ import annotations

import tomllib

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from edu_agents.config import REPO_ROOT

pytestmark = pytest.mark.unit


def test_requirements_pin_the_pyproject_dependencies() -> None:
    deps = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    pins = {}
    for line in (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, _, version = line.partition("==")
            assert version, f"not pinned: {line}"
            pins[canonicalize_name(name)] = version
    for dep in map(Requirement, deps):
        version = pins.get(canonicalize_name(dep.name))
        assert version is not None, f"{dep.name} is missing from requirements.txt"
        assert dep.specifier.contains(version), f"{dep.name}=={version} is outside {dep.specifier}"
