# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Course-prep settings: config.yaml `course_prep:` with built-in defaults.

An older config.yaml without the section still works, which matters because a
user's customised copy is not rewritten on upgrade.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

MB = 1024 * 1024

#: Uncompressed size a pptx/docx container may expand to (zip-bomb guard).
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 200 * MB
#: Extracted text served by the material preview endpoint.
MAX_PREVIEW_CHARS = 200_000

#: Extension -> material kind. Legacy .ppt / .doc are rejected on purpose.
SUPPORTED_EXTENSIONS = {
    ".txt": "text",
    ".md": "text",
    ".pdf": "pdf",
    ".pptx": "pptx",
    ".docx": "docx",
}


@dataclass(frozen=True)
class Limits:
    max_files: int = 10
    max_file_mb: int = 25
    max_total_mb: int = 250
    max_pages: int = 300
    max_chars: int = 400_000

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * MB

    @property
    def max_total_bytes(self) -> int:
        return self.max_total_mb * MB

    def as_dict(self) -> dict:
        return {
            "max_files": self.max_files,
            "max_file_mb": self.max_file_mb,
            "max_total_mb": self.max_total_mb,
            "max_pages": self.max_pages,
            "max_chars": self.max_chars,
        }


@dataclass(frozen=True)
class Defaults:
    lesson_duration_min: int = 45


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("./storage/course_prep")
    limits: Limits = field(default_factory=Limits)
    defaults: Defaults = field(default_factory=Defaults)
    ocr_enabled: bool = True
    language: str = "en"


def _get(node: Any, name: str, default: Any) -> Any:
    value = getattr(node, name, None) if node is not None else None
    return default if value is None else value


def _int(node: Any, name: str, default: int) -> int:
    try:
        value = int(_get(node, name, default))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def load_settings(cfg: Any = None) -> Settings:
    """Settings from the loaded config (or `cfg`, for tests)."""
    if cfg is None:
        from utils.config_loader import config as cfg

    section = getattr(cfg, "course_prep", None)
    limits_node = getattr(section, "limits", None)
    defaults_node = getattr(section, "defaults", None)
    base_limits, base_defaults = Limits(), Defaults()

    from utils.data_dirs import writable_path

    language = str(_get(getattr(cfg, "app", None), "language", "en")).lower()
    return Settings(
        data_dir=writable_path(_get(section, "data_dir", "./storage/course_prep")),
        limits=Limits(
            max_files=_int(limits_node, "max_files", base_limits.max_files),
            max_file_mb=_int(limits_node, "max_file_mb", base_limits.max_file_mb),
            max_total_mb=_int(limits_node, "max_total_mb", base_limits.max_total_mb),
            max_pages=_int(limits_node, "max_pages", base_limits.max_pages),
            max_chars=_int(limits_node, "max_chars", base_limits.max_chars),
        ),
        defaults=Defaults(
            lesson_duration_min=_int(defaults_node, "lesson_duration_min", base_defaults.lesson_duration_min),
        ),
        ocr_enabled=bool(_get(section, "ocr_enabled", True)),
        language=language if language in ("en", "zh") else "en",
    )
