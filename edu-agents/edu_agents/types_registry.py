# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Material types from type packs (contracts §3.3). The core knows no type by name."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import PackError
from .loading import load_package, package_name, resolve
from .models import LocatorKind

log = logging.getLogger(__name__)

TYPE_PACKAGE_PREFIX = "edu_agents_types_"


class FileRole(BaseModel):
    """One file a material of this type carries."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
    mime: list[str] = Field(default_factory=list)
    """Accepted MIME types, e.g. ["application/json"]. Empty: any."""
    required: bool = False
    """Every version must have this file."""


class TypeManifest(BaseModel):
    """<id>.yaml of a material type in a type pack (contracts §4.2). Guide: docs/adding-a-agent-pack.md."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True, title="edu-agents material type")
    api_version: int
    """Version of this format (1)."""
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_]*)+$")
    """Type id, <namespace>.<name>, e.g. "core.item"; also the file name without .yaml."""
    version: int
    """Type version; raise it when fields_schema changes incompatibly."""
    title: dict[str, str]
    """Name shown to teachers, per locale."""
    fields_schema: str | None = None
    """Path in the type pack of the JSON Schema for the material's searchable fields."""
    file_roles: dict[str, FileRole] = Field(default_factory=dict)
    """Files a material of this type carries, by role, e.g. content, transcript_ts."""
    extractor: str | None = None
    """module:function in the type pack that parses the files into derived forms and chunks."""
    locators: list[LocatorKind] = Field(default_factory=lambda: ["whole"])
    """How evidence can point inside the material."""
    pii: bool = False
    """The material holds student data; the geo profile decides whether it may be stored."""
    semantic: bool = True
    """Send the chunks to Smart Classroom's content_search for semantic search as well. False for content SC
    indexes itself (class sessions): a second copy would show up twice in SC's own search."""
    retention_default: str | None = None
    """ISO 8601 duration after which materials of this type are deleted, e.g. P180D. Empty: kept."""
    display: dict[str, Any] = Field(default_factory=dict)
    """Hints for the UI (not used by the backend)."""


@dataclass
class Extracted:
    """Extractor output: derived forms (stored as JSON blobs) and text chunks for the retriever."""

    derived: dict[str, Any] = field(default_factory=dict)
    chunks: list[dict[str, Any]] = field(default_factory=list)
    fields: dict[str, Any] = field(default_factory=dict)   # fields the extractor can fill in


Extractor = Callable[[dict[str, bytes], dict[str, Any]], Extracted]


@dataclass
class MaterialType:
    manifest: TypeManifest
    pack: str
    fields_schema: dict[str, Any]
    extractor: Extractor | None

    @property
    def id(self) -> str:
        return self.manifest.id

    def validate_fields(self, fields: dict[str, Any], *, partial: bool = False) -> list[str]:
        """Schema problems; ``partial``: missing required fields are not problems (the extractor may add them)."""
        validator = jsonschema.Draft202012Validator(self.fields_schema)
        return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in validator.iter_errors(fields)
                if not (partial and e.validator == "required" and not e.absolute_path)]

    def public(self) -> dict[str, Any]:
        m = self.manifest
        return {
            "id": m.id, "version": m.version, "title": m.title, "pack": self.pack,
            "fields_schema": self.fields_schema, "file_roles": {k: v.model_dump() for k, v in m.file_roles.items()},
            "locators": m.locators, "pii": m.pii,
        }


class TypeRegistry:
    def __init__(self) -> None:
        self.types: dict[str, MaterialType] = {}
        self.packs: dict[str, Path] = {}
        self.errors: dict[str, str] = {}

    def get(self, type_id: str) -> MaterialType:
        try:
            return self.types[type_id]
        except KeyError:
            raise PackError(f"material type {type_id} is not installed") from None

    def has(self, type_id: str) -> bool:
        return type_id in self.types

    @classmethod
    def load(cls, root: Path, enabled: list[str] | None) -> TypeRegistry:
        reg = cls()
        if not root.is_dir():
            return reg
        for pack_dir in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
            if enabled is not None and pack_dir.name not in enabled:
                continue
            try:
                reg._load_pack(pack_dir)
            except PackError as exc:
                reg.errors[pack_dir.name] = str(exc)
                log.warning("type pack %s not loaded: %s", pack_dir.name, exc)
        return reg

    def _load_pack(self, pack_dir: Path) -> None:
        pkg = package_name(TYPE_PACKAGE_PREFIX, pack_dir.name)
        if (pack_dir / "__init__.py").exists() or any(pack_dir.glob("*.py")):
            load_package(pkg, pack_dir)
        loaded: dict[str, MaterialType] = {}
        for path in sorted(pack_dir.glob("*.yaml")):
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            try:
                manifest = TypeManifest.model_validate(raw)
            except ValidationError as exc:
                raise PackError(f"{path.name}: {exc.errors()[0]['loc']}: {exc.errors()[0]['msg']}") from exc
            schema: dict[str, Any] = {"type": "object"}
            if manifest.fields_schema:
                schema = json.loads((pack_dir / manifest.fields_schema).read_text(encoding="utf-8"))
                jsonschema.Draft202012Validator.check_schema(schema)
            extractor = resolve(manifest.extractor, pkg) if manifest.extractor else None
            if manifest.id in self.types or manifest.id in loaded:
                raise PackError(f"type {manifest.id} is declared twice")
            loaded[manifest.id] = MaterialType(manifest, pack_dir.name, schema, extractor)
        self.types.update(loaded)
        self.packs[pack_dir.name] = pack_dir
