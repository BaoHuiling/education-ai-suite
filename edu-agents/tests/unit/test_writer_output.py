# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Reading the writer's reply: shapes Qwen3.5-9B produced in live runs against SC."""

from __future__ import annotations

import json

from edu_agents.tools.builtin import _normalize_item, check_item, parse_json

# The rewrite-round reply of a live run (2026-12-17), shortened: options as an object, evidence as one string.
LIVE_REPLY = json.dumps({"items": [
    {"slot_id": "q1", "type": "single_choice", "stem": "What is the intended purpose of the book?",
     "options": {"A": "An exhaustive treatise", "B": "A guide based on meditation and experience",
                 "C": "A list of theories", "D": "A fictional story"},
     "answer": "B", "explanation": "The foreword says so.", "knowledge_point": "", "difficulty": "basic",
     "evidence": "s0708, s0709, s0710"},
    {"slot_id": "q2", "type": "short_answer", "stem": "Explain the garden comparison.", "options": {},
     "answer": "Cultivated or neglected, it will bring forth.", "explanation": "", "knowledge_point": "",
     "difficulty": "medium", "evidence": ["s0082: A man's mind may be likened to a garden", "s0083"]},
]})


def test_live_writer_shapes_are_normalized() -> None:
    items = [_normalize_item(i) for i in parse_json(LIVE_REPLY)["items"]]
    q1, q2 = items
    assert q1["options"] == ["A. An exhaustive treatise", "B. A guide based on meditation and experience",
                             "C. A list of theories", "D. A fictional story"]
    assert q1["evidence"] == ["s0708", "s0709", "s0710"]
    assert q2["options"] == [] and q2["evidence"] == ["s0082", "s0083"]


def test_labelled_option_values_are_not_labelled_twice() -> None:
    item = _normalize_item({"slot_id": "q1", "type": "single_choice", "stem": "s", "answer": "A",
                            "options": {"A": "A. yes", "B": "no"}})
    assert item is not None and item["options"] == ["A. yes", "B. no"]


def test_one_unreadable_item_does_not_drop_the_others() -> None:
    assert _normalize_item({"slot_id": "q1", "type": "essay", "stem": "s", "answer": "a"}) is None
    assert _normalize_item("q2") is None
    assert _normalize_item({"slot_id": "q3", "type": "true_false", "stem": "s", "answer": "true"}) is not None


# Run 9 (2026-12-17), shortened: the options lost the commas between them, so strict JSON parsing failed
# and the whole batch had to be written again.
MISSING_COMMAS = """{
  "items": [
    {
      "slot_id": "q1",
      "type": "single_choice",
      "stem": "According to the text, what is the primary result of thoughts of doubt and fear?",
      "options": [
        "A. They lead to increased energy and power."
        "B. They cause thoughts to cease and lead to failure."
        "C. They help achieve a justly ordered universe."
        "D. They are neutral and have no effect on outcomes."
      ],
      "answer": "B",
      "evidence": ["s0423", "s0424", "s0425"]
    }
  ]
}"""


def test_a_reply_with_missing_commas_is_repaired() -> None:
    q1 = _normalize_item(parse_json(MISSING_COMMAS)["items"][0])
    assert [o[:2] for o in q1["options"]] == ["A.", "B.", "C.", "D."]
    assert q1["answer"] == "B" and q1["evidence"] == ["s0423", "s0424", "s0425"]


def test_valid_json_is_read_strictly_and_garbage_still_fails() -> None:
    import pytest
    assert parse_json('Here you go: {"items": []} and some trailing words') == {"items": []}
    for bad in ("no json here", "{", "{,}"):
        with pytest.raises(ValueError):
            parse_json(bad)


def test_evidence_ids_in_student_text_are_flagged() -> None:
    item = {"slot_id": "q1", "type": "short_answer", "stem": "Why do plants need light?", "options": [],
            "answer": "To make food.", "explanation": "Segment s0012 says plants make food with light (s0013).",
            "evidence": ["s0012", "s0013", "s0014"]}
    assert check_item(item) == ["mentions evidence ids s0012, s0013; students never see them"]
    item["explanation"] = "Plants make food with light; see the class at 01:12 (s00120 is not an id)."
    assert check_item(item) == []
