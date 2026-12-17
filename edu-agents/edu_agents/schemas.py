# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""JSON Schemas of the pack and type manifests, generated from the pydantic models that load them.

They are stored in ``docs/schemas/`` for editors and other tools. With the YAML extension of an
editor (in VS Code: Red Hat "YAML"), the first line of a manifest,
``# yaml-language-server: $schema=<relative path>/docs/schemas/pack-manifest.schema.json``, gives
completion, the allowed values of each field, hover help and error marks.

Regenerate after changing a manifest model: ``python -m edu_agents.schemas``. A test checks that the
stored files are current.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import REPO_ROOT
from .packs import Manifest
from .types_registry import TypeManifest

SCHEMA_DIR = REPO_ROOT / "docs" / "schemas"
DIALECT = "http://json-schema.org/draft-07/schema#"     # the dialect editors support best


def manifest_schemas() -> dict[str, str]:
    """File name -> schema text."""
    out = {}
    for name, model in (("pack-manifest", Manifest), ("type-manifest", TypeManifest)):
        schema: dict[str, Any] = {"$schema": DIALECT, **model.model_json_schema()}
        out[f"{name}.schema.json"] = json.dumps(schema, indent=2, ensure_ascii=False) + "\n"
    return out


def write(directory: Path = SCHEMA_DIR) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, text in manifest_schemas().items():
        path = directory / name
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    return paths


if __name__ == "__main__":
    for p in write():
        print(p)
