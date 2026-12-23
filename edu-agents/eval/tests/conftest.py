# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
import shutil
import sys
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL))
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def run46(tmp_path: Path) -> Path:
    """A copy of the saved PTL run 46 (scrubbed), free to modify."""
    dst = tmp_path / "missions" / "ptl-run46"
    shutil.copytree(FIXTURES / "ptl-run46", dst)
    return dst
