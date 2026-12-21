# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What this install accepts and produces; served as-is and quoted in the README."""

from __future__ import annotations

from .limits import SUPPORTED_EXTENSIONS, Settings
from .models import OUTPUT_ORDER, SCHEMA_VERSION, GenOptions
from .render import EXPORT_FORMATS


def _model_info(cfg) -> dict:
    text_gen = getattr(getattr(cfg, "models", None), "text_gen", None)
    return {
        "name": getattr(text_gen, "vlm_name", None),
        "device": getattr(text_gen, "device", None),
        "weight_format": getattr(text_gen, "weight_format", None),
        "runs_locally": True,
    }


def capabilities(settings: Settings, *, ocr_available: bool = False, cfg=None) -> dict:
    if cfg is None:
        from utils.config_loader import config as cfg

    return {
        "schema_version": SCHEMA_VERSION,
        "formats": [{"extension": ext, "kind": kind} for ext, kind in sorted(SUPPORTED_EXTENSIONS.items())],
        "limits": settings.limits.as_dict(),
        "outputs": [{"id": kind, "export": list(EXPORT_FORMATS[kind])} for kind in OUTPUT_ORDER],
        "defaults": {
            "language": settings.language,
            "lesson": {"duration_min": settings.defaults.lesson_duration_min},
        },
        "languages": ["en", "zh"],
        "model": _model_info(cfg),
        "ocr_enabled": bool(settings.ocr_enabled and ocr_available),
    }


def apply_defaults(options: GenOptions, settings: Settings) -> GenOptions:
    """Fill the values the caller left out from `course_prep.defaults`."""
    d = settings.defaults
    if "duration_min" not in options.lesson.model_fields_set:
        options.lesson.duration_min = d.lesson_duration_min
    return options
