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
    assert q2["options"] == []
    assert "evidence" not in q1          # citations come from the plan, not from the writer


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
    assert q1["answer"] == "B"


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


def test_an_explanation_that_points_at_the_class_material_is_flagged() -> None:
    item = {"slot_id": "q1", "type": "short_answer", "stem": "Why is benzene not a carbon allotrope?", "options": [],
            "answer": "It is a compound of carbon and hydrogen.", "evidence": ["s0012"],
            "explanation": "In this specific context of the talk, the focus was on extended structures."}
    assert check_item(item) == ['the explanation refers to the class material ("the talk"); students never see it, '
                                "explain from subject knowledge instead"]
    item["explanation"] = "讲座中提到苯是分子。"
    assert check_item(item)[0].startswith('the explanation refers to the class material ("讲座")')
    item["explanation"] = "This is the core idea taught in the background material."
    assert check_item(item)[0].startswith('the explanation refers to the class material ("background material")')
    item["explanation"] = "Allotropes are forms of one element; experimental evidence shows benzene contains hydrogen."
    assert check_item(item) == []
    item["explanation"] = "Background radiation is not involved: benzene is a compound."
    assert check_item(item) == []


def test_a_question_about_the_lecture_itself_is_flagged() -> None:
    item = {"slot_id": "q1", "type": "single_choice", "options": ["A. Energy", "B. Art", "C. Law"], "answer": "A",
            "stem": "What does the department where the speaker works focus on, as mentioned in the talk?",
            "evidence": ["s0012"], "explanation": "Materials for the energy transition."}
    assert check_item(item) == ['the question refers to the class itself ("the speaker"); ask about the knowledge '
                                "point, not about the lecture or the speaker"]
    item["stem"] = "Which material is used in solid oxide fuel cells?"
    assert check_item(item) == []


def test_a_reference_to_the_material_as_a_source_is_flagged() -> None:
    item = {"slot_id": "q1", "type": "short_answer", "options": [], "evidence": ["s0012"],
            "stem": "Beyond DNA and proteins, what structures mentioned in the material demonstrate chirality in nature?",
            "answer": "Beetle shells.", "explanation": ""}
    assert check_item(item) == ['the question refers to the class itself ("mentioned in the material"); ask about the '
                                "knowledge point, not about the lecture or the speaker"]
    item["stem"] = "Which natural structures are chiral?"
    item["explanation"] = "According to the provided material, beetle shells twist light."
    assert check_item(item)[0].startswith(
        'the explanation refers to the class material ("According to the provided material")')
    item["stem"] = "Why does the stress in the material rise when it is cooled?"
    item["explanation"] = "The material contracts; the plane of polarization rotates in the material."
    assert check_item(item) == []
