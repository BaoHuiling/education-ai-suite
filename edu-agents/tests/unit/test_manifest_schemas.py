# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The manifest JSON Schemas in docs/schemas match the loaders, and the repository's manifests use them."""

from __future__ import annotations

import json
import os
from pathlib import Path

import jsonschema
import pytest
import yaml

from edu_agents.config import REPO_ROOT
from edu_agents.schemas import SCHEMA_DIR, manifest_schemas, write

pytestmark = pytest.mark.unit

PACK_MANIFESTS = sorted((REPO_ROOT / "packs").glob("*/manifest.yaml"))
TYPE_MANIFESTS = sorted((REPO_ROOT / "types").glob("*/*.yaml"))


def test_stored_schemas_are_current() -> None:
    if os.environ.get("UPDATE_GOLDEN") == "1":
        write()
    for name, text in manifest_schemas().items():
        path = SCHEMA_DIR / name
        assert path.exists() and path.read_text(encoding="utf-8") == text, \
            f"{name} is out of date: run python -m edu_agents.schemas"


@pytest.mark.parametrize(("path", "schema"), [(p, "pack-manifest") for p in PACK_MANIFESTS] +
                         [(p, "type-manifest") for p in TYPE_MANIFESTS], ids=lambda v: getattr(v, "name", v))
def test_manifests_point_editors_at_the_schema_and_match_it(path: Path, schema: str) -> None:
    text = path.read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if "yaml-language-server" in ln)
    target = (path.parent / line.split("$schema=", 1)[1].strip()).resolve()
    assert target == (SCHEMA_DIR / f"{schema}.schema.json").resolve()
    jsonschema.Draft7Validator(json.loads(target.read_text(encoding="utf-8"))).validate(yaml.safe_load(text))


def test_schema_lists_the_allowed_values() -> None:
    schema = json.loads(manifest_schemas()["pack-manifest.schema.json"])
    v = jsonschema.Draft7Validator(schema)
    m = yaml.safe_load((REPO_ROOT / "packs" / "homework" / "manifest.yaml").read_text(encoding="utf-8"))
    m["planner"]["kind"] = "auto"
    m["critic"] = "strict"
    m["colour"] = "blue"
    errors = sorted(e.message for e in v.iter_errors(m))
    assert any("'auto' is not one of ['llm', 'scripted']" in e for e in errors)
    assert any("'strict' is not one of ['llm', 'code', 'off']" in e for e in errors)
    assert any("'colour' was unexpected" in e for e in errors)
    assert schema["$defs"]["PlannerCfg"]["properties"]["kind"]["description"]      # hover help
