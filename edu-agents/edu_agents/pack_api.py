# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The public pack API. Agent packs and type packs import only this module (contracts §5.3).

Everything else under ``edu_agents`` is core internals and may change without notice; the CI
isolation check rejects pack code that imports it.
"""

from __future__ import annotations

from .documents import DOCX_MIME, DocxWriter
from .errors import HookError, InvalidEdit
from .llm import ChatRequest, ChatResult
from .models import EvidenceRef, Locator, Material, MaterialRef
from .runtime.context import Ctx
from .runtime.hooks import AgentHooks, DefaultHooks
from .runtime.types import (
    ArtifactDraft,
    Candidate,
    Critique,
    MissionRequest,
    Need,
    Start,
    WorkItem,
    WorkRequest,
    WorkResult,
)
from .steplog import question_numbers, say
from .tools import Cost, ToolContext, ToolResult, ToolSpec, failed
from .tools.builtin import check_item, parse_json
from .types_registry import Extracted

__all__ = [
    "AgentHooks", "ArtifactDraft", "Candidate", "ChatRequest", "ChatResult", "Cost", "Critique", "Ctx",
    "DOCX_MIME", "DefaultHooks", "DocxWriter", "EvidenceRef", "Extracted", "HookError", "InvalidEdit", "Locator", "Material", "MaterialRef",
    "MissionRequest", "Need", "Start", "ToolContext", "ToolResult", "ToolSpec", "WorkItem", "WorkRequest",
    "WorkResult", "check_item", "failed", "parse_json", "question_numbers", "say",
]
