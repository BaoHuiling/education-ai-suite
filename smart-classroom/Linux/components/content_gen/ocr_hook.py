# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional


def make_ocr_fn(app_state) -> Optional[Callable[[Path], str]]:
    """OCR for text-less PDF pages, when the `ocr` capability is running.

    course_prep requests that capability itself while `course_prep.ocr_enabled`
    is on.
    """
    features = getattr(app_state, "features", None)
    if features is None or not features.needs_capability("ocr"):
        return None

    def ocr(image: Path) -> str:
        from model_manager import ModelManager

        return str(ModelManager.instance().ocr().extract_text(str(image)) or "")

    return ocr
