# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Extractor for ``sc.session``: transcript segments, topics and text chunks.

SC writes ``raw/transcription_ts.txt`` as ``[start-end] LABEL: text`` lines (integer seconds;
labels TEACHER / STUDENT_n / SPEAKER_n, or 教师 / 学生_n / 说话人_n). Segment IDs are assigned
in order (``s0001`` …), so they are stable for a given transcript hash (contracts §6.3).
"""

from __future__ import annotations

import json
import re
from typing import Any

from edu_agents.pack_api import Extracted

LINE = re.compile(r"^\[(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\]\s*(?:([^:：\s][^:：]{0,24})[:：]\s*)?(.*)$")
TEACHER = ("TEACHER", "教师", "老师")
STUDENT = ("STUDENT", "学生")
CHUNK_CHARS = 600


def role_of(label: str | None) -> str:
    if not label:
        return "unknown"
    head = label.split("_")[0].strip().upper() if label.isascii() else label.split("_")[0].strip()
    if head in TEACHER:
        return "teacher"
    if head in STUDENT:
        return "student"
    return "unknown"


def parse_segments(text: str) -> list[dict[str, Any]]:
    segs = []
    for line in text.splitlines():
        m = LINE.match(line.strip())
        if not m or not m.group(4).strip():
            continue
        segs.append({
            "seg_id": f"s{len(segs) + 1:04d}", "start_s": float(m.group(1)), "end_s": float(m.group(2)),
            "role": role_of(m.group(3)), "text": m.group(4).strip(),
        })
    return segs


def parse_topics(raw: bytes | None, segs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        items = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return []
    if isinstance(items, dict):
        items = items.get("topics", [])
    topics = []
    for item in items if isinstance(items, list) else []:
        try:
            start, end = float(item["start_time"]), float(item["end_time"])
        except (KeyError, TypeError, ValueError):
            continue
        ids = [s["seg_id"] for s in segs if s["end_s"] > start and s["start_s"] < end]
        topics.append({"topic_id": f"t{len(topics) + 1}", "title": str(item.get("topic", "")).strip(),
                       "start_s": start, "end_s": end, "seg_ids": ids})
    return topics


def chunks_of(segs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    for s in segs:
        cur.append(s)
        if sum(len(x["text"]) for x in cur) >= CHUNK_CHARS:
            out.append(_chunk(cur, len(out)))
            cur = []
    if cur:
        out.append(_chunk(cur, len(out)))
    return out


def _chunk(segs: list[dict[str, Any]], n: int) -> dict[str, Any]:
    return {"chunk_id": f"c{n + 1:04d}", "text": "\n".join(s["text"] for s in segs),
            "locator": {"kind": "range", "start": segs[0]["seg_id"], "end": segs[-1]["seg_id"],
                        "start_s": segs[0]["start_s"], "end_s": segs[-1]["end_s"]}}


def extract_session(files: dict[str, bytes], fields: dict[str, Any]) -> Extracted:
    text = files.get("transcript_ts", b"").decode("utf-8", "replace")
    segs = parse_segments(text)
    topics = parse_topics(files.get("topics"), segs)
    joined = "".join(s["text"] for s in segs)
    cjk = len(re.findall(r"[一-鿿]", joined))
    language = "unknown" if not joined else ("zh" if cjk / max(1, len(joined)) > 0.2 else "en")
    return Extracted(
        derived={"segments": segs, "topics": topics},
        chunks=chunks_of(segs),
        fields={"language": language, "duration_s": segs[-1]["end_s"] if segs else 0.0,
                "segment_count": len(segs), "topic_count": len(topics)},
    )
