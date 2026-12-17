# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""sc.session extractor against the formats SC writes (transcription_ts.txt, topics.json)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from edu_agents.config import REPO_ROOT
from edu_agents.types_registry import TypeRegistry

pytestmark = pytest.mark.unit
DEMO = REPO_ROOT / "tests" / "fixtures" / "sc_sessions" / "demo-math-7"


@pytest.fixture(scope="module")
def extract() -> Callable[..., Any]:
    return TypeRegistry.load(REPO_ROOT / "types", enabled=["sc"]).get("sc.session").extractor


def test_parses_both_label_languages(extract: Callable[..., Any]) -> None:
    text = ("[0-5] TEACHER: Good morning.\n[5-9] STUDENT_2: Hello.\n[9-12] 教师: 今天学方程。\n"
            "[12-15] 学生_1: 好的。\n[15-18] SPEAKER_3: noise\n[18-20] untagged line\nbroken line\n")
    out = extract({"transcript_ts": text.encode()}, {})
    segs = out.derived["segments"]
    assert [s["seg_id"] for s in segs] == ["s0001", "s0002", "s0003", "s0004", "s0005", "s0006"]
    assert [s["role"] for s in segs] == ["teacher", "student", "teacher", "student", "unknown", "unknown"]
    assert segs[5]["text"] == "untagged line"
    assert out.fields["duration_s"] == 20.0


def test_segment_ids_are_stable(extract: Callable[..., Any]) -> None:
    data = (DEMO / "raw" / "transcription_ts.txt").read_bytes()
    a = extract({"transcript_ts": data}, {}).derived["segments"]
    b = extract({"transcript_ts": data}, {}).derived["segments"]
    assert a == b and len(a) == 18


def test_topics_map_to_segments(extract: Callable[..., Any]) -> None:
    out = extract({"transcript_ts": (DEMO / "raw" / "transcription_ts.txt").read_bytes(),
                   "topics": (DEMO / "result" / "topics.json").read_bytes()}, {})
    topics = out.derived["topics"]
    assert [t["topic_id"] for t in topics] == ["t1", "t2"]
    assert topics[0]["seg_ids"][0] == "s0001" and topics[1]["seg_ids"][0] == "s0009"
    assert out.fields["language"] == "zh" and out.chunks


def test_bad_topics_file_is_ignored(extract: Callable[..., Any]) -> None:
    out = extract({"transcript_ts": b"[0-1] TEACHER: hi", "topics": b"{not json"}, {})
    assert out.derived["topics"] == []
    out = extract({"transcript_ts": b"[0-1] TEACHER: hi", "topics": json.dumps([{"topic": "x"}]).encode()}, {})
    assert out.derived["topics"] == []
