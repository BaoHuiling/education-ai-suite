# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The reviewer: what its prompt holds, how its answers are read, the audit sample. No Claude: a fake runner."""

import json
import subprocess
from pathlib import Path

import measure as M
import pytest
import review as R
from common import read_json, write_json

GOOD = {"taught": {"pass": True, "why": "s0006 teaches it"}, "key_correct": {"pass": True, "why": "B is right"},
        "lesson_content": {"pass": True, "why": "lesson"}, "type_difficulty": {"pass": False, "why": "two options are right"},
        "not_duplicate": {"pass": True, "why": "-"}}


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
    assert all(f'"{c}": {{"pass"' in R.rubric() for c in R.CRITERIA) and "answerable" not in R.rubric()
    assert "Q1-STEM" in p and '"answer_key": "B"' in p
    assert "type: single_choice, difficulty: basic" in p
    assert "[00:18-00:20] unknown: segment s0005 placeholder" in p
    assert all(f"OTHER-{o['slot_id']}" in p for o in qs[1:])
    assert "WRITER-EXPLANATION" not in p and "WRITER-KP" not in p
    assert "SPDX" not in p
    p = R.build_prompt({**q, "requested": None}, segs, others)
    assert "type: unknown, difficulty: unknown" in p          # a missing plan slot shows, not the item's own type


def test_prompt_hash_covers_system_prompt_rubric_and_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    h = R.prompt_hash()
    assert h.startswith("sha256:") and len(h) == 7 + 64 and "SPDX" not in R.rubric()
    monkeypatch.setattr(R, "SYSTEM", R.SYSTEM + " Be brief.")
    h2 = R.prompt_hash()
    monkeypatch.setattr(R, "rubric", lambda: "another rubric")
    assert len({h, h2, R.prompt_hash()}) == 3


@pytest.mark.parametrize("text", [json.dumps(GOOD), "Here:\n```json\n" + json.dumps(GOOD) + "\n```",
                                  json.dumps({k: {**v, "pass": "pass" if v["pass"] else "fail"}
                                              for k, v in GOOD.items()})])
def test_parse_rating(text: str) -> None:
    out = R.parse_rating(text)
    assert out["type_difficulty"] == {"pass": False, "why": "two options are right"}
    assert [out[c]["pass"] for c in R.CRITERIA] == [True, True, True, False, True]


@pytest.mark.parametrize("text", ["no json", json.dumps({**GOOD, "taught": "yes"}),
                                  json.dumps({k: v for k, v in GOOD.items() if k != "key_correct"}),
                                  json.dumps({**{k: v for k, v in GOOD.items() if k not in ("taught", "key_correct")},
                                              "answerable": {"pass": True}}),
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
    assert all(q["rating"]["prompt_sha256"] == R.prompt_hash() for q in qs)
    assert out["review"] == {"prompt_sha256": R.prompt_hash(), "reviewer": "opus", "unrated": [], "audit_seed": 7,
                             "models": ["claude-test"]}
    assert out["audit"]["seed"] == 7 and len(out["audit"]["sample"]) == 2       # 10 % of 12, at least 2
    assert out["audit"]["sample"] == R.audit_sample([f"case{i}/q0{j}" for i in range(3) for j in range(1, 5)], 7)
    assert read_json(root / "results.json")["audit"] == out["audit"]
    again = R.review(root, runner)                                               # nothing left to rate
    assert len(prompts) == 12 and again["audit"]["seed"] == 7


def test_an_unreadable_answer_is_retried_once_then_recorded(run46: Path) -> None:
    root = results_from(run46)
    answers = iter(["not json", json.dumps(GOOD)] + ["still not json"] * 10)
    calls = []

    def runner(prompt: str) -> tuple[str, str]:
        calls.append(prompt)
        return next(answers), "m"

    assert R.main([str(root)], runner=runner) == 1        # questions left unrated
    out = read_json(root / "results.json")
    qs = out["missions"][0]["questions"]
    assert len(calls) == 2 + 3 * 2
    assert "verdicts" in qs[0]["rating"]
    assert all(q["rating"]["error"].startswith("unreadable reply") for q in qs[1:])
    assert out["review"]["unrated"] == ["case0/q02", "case0/q03", "case0/q04"]
    assert "audit" not in out                             # the sample waits until every question is rated


@pytest.mark.parametrize("exc", [RuntimeError("Not logged in"), subprocess.TimeoutExpired("claude", 300)])
def test_a_failed_reviewer_run_leaves_the_question_unrated(run46: Path, exc: Exception) -> None:
    root = results_from(run46)
    calls = []

    def runner(prompt: str) -> tuple[str, str]:
        calls.append(prompt)
        if len(calls) == 2:
            raise exc
        return json.dumps(GOOD), "m"

    assert R.main([str(root)], runner=runner) == 1
    out = read_json(root / "results.json")
    assert len(calls) == 4 and out["review"]["unrated"] == ["case0/q02"]
    assert out["missions"][0]["questions"][1]["rating"]["error"].startswith("reviewer run failed")
    assert R.main([str(root)], runner=lambda p: (json.dumps(GOOD), "m")) == 0


def test_the_sample_survives_a_pass_with_unrated_questions(run46: Path) -> None:
    root = results_from(run46, copies=3)
    before = R.review(root, lambda p: (json.dumps(GOOD), "m"))
    answers = iter([json.dumps(GOOD)] * 11 + ["broken"] * 2)
    held = R.review(root, lambda p: (next(answers), "m"), again=True)
    assert "audit" not in held and held["review"]["audit_seed"] == before["audit"]["seed"]
    after = R.review(root, lambda p: (json.dumps(GOOD), "m"))
    assert after["audit"] == before["audit"] and R.audit_id(after) == R.audit_id(before)


def test_a_mission_without_questions_is_skipped(run46: Path) -> None:
    root = results_from(run46)
    results = read_json(root / "results.json")
    results["missions"].append({"case": "failed", "status": "harness_error"})
    write_json(root / "results.json", results)
    assert R.main([str(root)], runner=lambda p: (json.dumps(GOOD), "m")) == 0


def test_another_reviewer_model_rates_again(run46: Path) -> None:
    root = results_from(run46)
    calls = []

    def runner(prompt: str) -> tuple[str, str]:
        calls.append(prompt)
        return json.dumps(GOOD), "m"

    R.review(root, runner)
    R.review(root, runner)
    assert len(calls) == 4
    out = R.review(root, runner, reviewer="sonnet")
    assert len(calls) == 8 and out["review"]["reviewer"] == "sonnet"
    assert {q["rating"]["reviewer"] for q in out["missions"][0]["questions"]} == {"sonnet"}


def test_a_missing_results_file_is_named(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="no readable results.json"):
        R.review(tmp_path, lambda p: ("", "m"))


def test_a_changed_prompt_rates_again(run46: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = results_from(run46)
    calls = []

    def runner(prompt: str) -> tuple[str, str]:
        calls.append(prompt)
        return json.dumps(GOOD), "m"

    R.review(root, runner, seed=3)
    assert len(calls) == 4
    monkeypatch.setattr(R, "rubric", lambda: "a stricter rubric")
    out = R.review(root, runner)
    assert len(calls) == 8 and all(c.startswith("a stricter rubric") for c in calls[4:])
    assert out["review"]["prompt_sha256"] == R.prompt_hash() and out["audit"]["seed"] == 3


def test_claude_runner_command_and_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    class Done:
        returncode = 0
        stderr = ""
        stdout = json.dumps({"is_error": False, "result": "{...}", "modelUsage": {"claude-opus-5-5": {}}})

    def fake_run(cmd: list[str], **kw: object) -> Done:
        seen.update(cmd=cmd, **kw)
        return Done()

    monkeypatch.setattr(R.subprocess, "run", fake_run)
    assert R.claude_runner("claude-x", "opus")("PROMPT") == ("{...}", "claude-opus-5-5")
    cmd = seen["cmd"]
    assert cmd[:2] == ["claude-x", "-p"] and seen["input"] == "PROMPT"
    for flag, value in (("--tools", ""), ("--setting-sources", ""), ("--model", "opus"), ("--output-format", "json")):
        assert cmd[cmd.index(flag) + 1] == value
    assert "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert Path(str(seen["cwd"])) != Path.cwd()
    Done.stdout = json.dumps({"is_error": False, "result": "{}", "modelUsage": {
        "claude-haiku-x": {"outputTokens": 12}, "claude-opus-5-5": {"outputTokens": 410}}})
    assert R.claude_runner("claude-x", "opus")("PROMPT") == ("{}", "claude-opus-5-5")
    Done.stdout = json.dumps({"is_error": True, "result": "Not logged in"})
    with pytest.raises(RuntimeError, match="Not logged in"):
        R.claude_runner("claude-x", "opus")("PROMPT")


def test_audit_sample_size() -> None:
    keys = [f"c/q{i:02d}" for i in range(45)]
    assert len(R.audit_sample(keys, 3)) == 5
    assert len(R.audit_sample(keys[:3], 3)) == 2
    assert len(R.audit_sample(keys[:1], 3)) == 1
    assert R.audit_sample(keys, 3) == R.audit_sample(list(reversed(keys)), 3)
