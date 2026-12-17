# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Material store records (contracts §1, §3). Pydantic models that also give the JSON schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

LocatorKind = Literal["segment", "page", "slide", "item", "row", "range", "whole"]

# The key of a locator that names the cited unit, per kind. check_plan compares plan citations
# with these values in the evidence pool.
LOCATOR_KEY: dict[str, str] = {
    "segment": "seg_id",
    "page": "page",
    "slide": "slide",
    "item": "item_id",
    "row": "row",
    "range": "start",
    "whole": "",
}


class Locator(BaseModel):
    model_config = ConfigDict(extra="allow")
    kind: LocatorKind

    def key(self) -> str:
        field = LOCATOR_KEY[self.kind]
        return str(getattr(self, field, "")) if field else "whole"


class MaterialRef(BaseModel):
    """A material, optionally pinned to a version. Frozen refs (id, version, sha256) go into missions."""

    model_config = ConfigDict(extra="forbid")
    material_id: str
    version: int | None = None
    sha256: str | None = None


class EvidenceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    material_id: str
    version: int
    sha256: str
    locator: Locator

    def identity(self) -> tuple[str, int, str, str]:
        return (self.material_id, self.version, self.locator.kind, self.locator.key())


class Scope(BaseModel):
    model_config = ConfigDict(extra="allow")
    school: str = "default"
    teacher: str = "local"


class FileEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str
    sha256: str
    mime: str
    size: int
    name: str


class Source(BaseModel):
    model_config = ConfigDict(extra="allow")
    kind: Literal["upload", "sc_import", "agent", "fixture"]
    ref: str | None = None
    mission_id: str | None = None
    agent: str | None = None
    imported_at: str | None = None


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["draft", "in_review", "approved", "rejected"] = "draft"
    approved_by: str | None = None
    approved_at: str | None = None
    approval_hash: str | None = None
    approved_version: int | None = None


class Retention(BaseModel):
    policy: str = "default"
    delete_after: str | None = None


class Material(BaseModel):
    """One version of one material (contracts §3.1). Versions are immutable."""

    id: str
    type: str
    version: int
    title: str
    scope: Scope = Field(default_factory=Scope)
    owner: str = "local"
    source: Source
    fields: dict[str, Any] = Field(default_factory=dict)
    files: list[FileEntry] = Field(default_factory=list)
    derived: dict[str, str] = Field(default_factory=dict)   # name -> sha256 of the derived JSON blob
    index: dict[str, str] = Field(default_factory=dict)
    pii: bool = False
    retention: Retention = Field(default_factory=Retention)
    status: Literal["active", "deleted"] = "active"
    supersedes: int | None = None
    review: Review | None = None                             # artifacts only (§3.4)
    evidence: list[EvidenceRef] = Field(default_factory=list)  # artifacts only
    content_sha256: str                                      # digest of files + derived + fields
    created_at: str
    updated_at: str

    def ref(self) -> MaterialRef:
        return MaterialRef(material_id=self.id, version=self.version, sha256=self.content_sha256)

    def file(self, role: str) -> FileEntry | None:
        return next((f for f in self.files if f.role == role), None)


class NewFile(BaseModel):
    role: str
    name: str
    mime: str
    data: bytes


class MaterialDraft(BaseModel):
    """What a writer hands to ``MaterialStore.put``: a new material, or a new version of ``material_id``."""

    type: str
    title: str
    material_id: str | None = None
    scope: Scope = Field(default_factory=Scope)
    source: Source
    fields: dict[str, Any] = Field(default_factory=dict)
    files: list[NewFile] = Field(default_factory=list)
    derived: dict[str, Any] = Field(default_factory=dict)    # name -> JSON value
    review: Review | None = None
    evidence: list[EvidenceRef] = Field(default_factory=list)
    retention: Retention = Field(default_factory=Retention)


class Actor(BaseModel):
    id: str = "local"
    scope: Scope = Field(default_factory=Scope)


LOCAL_ACTOR = Actor()
