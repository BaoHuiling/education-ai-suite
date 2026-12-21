# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Extractors for the core types: the text a teacher would search for, as chunks for the retriever.

``core.item``: one chunk with the question, its options, answer, explanation and knowledge points.
``core.assessment``: one chunk per question of the ``content`` file, located by its ``slot_id``.
"""

from __future__ import annotations

import json
from typing import Any

from edu_agents.pack_api import Extracted


def _item_text(it: dict[str, Any]) -> str:
    parts = [str(it.get("stem", ""))]
    parts += [str(o) for o in it.get("options") or []]
    if it.get("answer"):
        parts.append(str(it["answer"]))
    if it.get("explanation"):
        parts.append(str(it["explanation"]))
    kps = it.get("knowledge_points") or ([it["knowledge_point"]] if it.get("knowledge_point") else [])
    parts += [str(k) for k in kps]
    return "\n".join(p.strip() for p in parts if str(p).strip())


def extract_item(files: dict[str, bytes], fields: dict[str, Any]) -> Extracted:
    text = _item_text(fields)
    return Extracted(chunks=[{"chunk_id": "c0001", "text": text, "locator": {"kind": "whole"}}] if text else [])


def extract_assessment(files: dict[str, bytes], fields: dict[str, Any]) -> Extracted:
    try:
        content = json.loads(files.get("content", b"{}").decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return Extracted()
    items = content.get("items", []) if isinstance(content, dict) else []
    chunks = []
    for n, it in enumerate(i for i in items if isinstance(i, dict)):
        text = _item_text(it)
        if text:
            item_id = str(it.get("slot_id") or f"q{n + 1}")
            chunks.append({"chunk_id": f"c{n + 1:04d}", "text": text, "locator": {"kind": "item", "item_id": item_id}})
    return Extracted(chunks=chunks)
