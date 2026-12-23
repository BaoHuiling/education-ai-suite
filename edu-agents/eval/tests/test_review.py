# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The reviewer: what its prompt holds, how its answers are read, the audit sample. No Claude: a fake runner."""

import json
from pathlib import Path

import measure as M
import pytest
import review as R
from common import read_json, write_json

GOOD = {"answerable": {"pass": True, "why": "s0006 says it"}, "lesson_content": {"pass": True, "why": "lesson"},
        "type_difficulty": {"pass": False, "why": "two options are right"}, "not_duplicate": {"pass": True, "why": "-"}}


def results_from(run46: Path, copies: int = 1) -> Path:
    """A results folder with the saved run as `copies` missions."""
    root = run46.parents[1]
    missions = [{"case": f"case{i}", "dir": "missions/ptl-run46", "questions": M.questions(run46),
                 "measurements": M.measure(run46)} for i in range(copies)]
    write_json(root / "results.json", {"platform": "ptl", "missions": missions})
    return root


def test_prompt_holds_only_what_the_spec_allows(run46: Path) -> None:
    qs = M.questions(run46)
    q = {**qs[0], "explanation": "WRITER-EXPLANATION", "knowledge_point": "WRITER-KP", "stem": "Q1-STEM",
         "answer": "B"}
    segs = {s["seg_id"]: s for s in read_json(run46 / "segments.json")}
    others = [{**o, "stem": f"OTHER-{o['slot_id']}"} for o in qs[1:]]
    p = R.build_prompt(q, segs, others)
    assert p.startswith(R.rubric())
    assert "Q1-STEM" in p and '"answer_key": "B"' in p
    assert "type: single_choice, difficulty: basic" in p
    assert "[00:18-00:20] unknown: segment s0005 placeholder" in p
    assert all(f"OTHER-{o['slot_id']}" in p for o in qs[1:])
    assert "WRITER-EXPLANATION" not in p and "WRITER-KP" not in p
    assert "SPDX" not in p


def test_rubric_hash_is_of_the_text_sent() -> None:
    assert R.rubric_hash().startswith("sha256:") and len(R.rubric_hash()) == 7 + 64
    assert "SPDX" not in R.rubric()


@pytest.mark.parametrize("text", [json.dumps(GOOD), "Here:\n```json\n" + json.dumps(GOOD) + "\n```",
                                  json.dumps({k: {**v, "pass": "pass" if v["pass"] else "fail"}
                                              for k, v in GOOD.items()})])
def test_parse_rating(text: str) -> None:
    out = R.parse_rating(text)
    assert out["type_difficulty"] == {"pass": False, "why": "two options are right"}
    assert [out[c]["pass"] for c in R.CRITERIA] == [True, True, False, True]


@pytest.mark.parametrize("text", ["no json", json.dumps({**GOOD, "answerable": "yes"}),
                                  json.dumps({k: v for k, v in GOOD.items() if k != "not_duplicate"}),
                                  json.dumps({**GOOD, "lesson_content": {"pass": "maybe"}})])
def test_parse_rating_rejects(text: str) -> None:
    with pytest.raises(ValueError):
        R.parse_rating(text)


def test_review_rates_every_question_and_draws_the_sample(run46: Path) -> None:
    root = results_from(run46, copies=3)
    prompts = []

    def runner(prompt: str) -> tuple[str, str]:
        prompts.append(prompt)
        return json.dumps(GOOD), "claude-test"

    out = R.review(root, runner, seed=7)
    assert len(prompts) == 12
    qs = [q for m in out["missions"] for q in m["questions"]]
    assert all(q["rating"]["verdicts"]["type_difficulty"]["pass"] is False for q in qs)
    assert out["review"] == {"rubric_sha256": R.rubric_hash(), "models": ["claude-test"]}
    assert out["audit"]["seed"] == 7 and len(out["audit"]["sample"]) == 2       # 10 % of 12, at least 2
    assert out["audit"]["sample"] == R.audit_sample([f"case{i}/q0{j}" for i in range(3) for j in range(1, 5)], 7)
    assert read_json(root / "results.json")["audit"] == out["audit"]
    again = R.review(root, runner)                                               # nothing left to rate
    assert len(prompts) == 12 and again["audit"]["seed"] == 7


def test_an_unreadable_answer_is_retried_once_then_recorded(run46: Path) -> None:
    root = results_from(run46)
    answers = iter(["not json", json.dumps(GOOD)] + ["still not json"] * 10)
    out = R.review(root, lambda p: (next(answers), "m"), seed=1)
    qs = out["missions"][0]["questions"]
    assert "verdicts" in qs[0]["rating"]
    assert all(q["rating"]["error"].startswith("unreadable reply") for q in qs[1:])
    assert out["audit"]["sample"] == ["case0/q01"]        # only rated questions are sampled


def test_audit_sample_size() -> None:
    keys = [f"c/q{i:02d}" for i in range(45)]
    assert len(R.audit_sample(keys, 3)) == 5
    assert len(R.audit_sample(keys[:3], 3)) == 2
    assert len(R.audit_sample(keys[:1], 3)) == 1
    assert R.audit_sample(keys, 3) == R.audit_sample(list(reversed(keys)), 3)
