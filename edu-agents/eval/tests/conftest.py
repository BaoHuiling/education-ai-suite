# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
import shutil
import sys
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL))
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _copy(tmp_path: Path, name: str) -> Path:
    dst = tmp_path / "missions" / name
    shutil.copytree(FIXTURES / name, dst)
    return dst


@pytest.fixture
def run46(tmp_path: Path) -> Path:
    """PTL run 46 (scrubbed), free to modify: LLM plan, two rewrites after the structural check, a warning."""
    return _copy(tmp_path, "ptl-run46")


@pytest.fixture
def run2(tmp_path: Path) -> Path:
    """PTL run 2 (scrubbed), on the code m2/integration started from: planner fallback, three critic passes."""
    return _copy(tmp_path, "ptl-run2")
