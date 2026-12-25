# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The reviewer: what its prompt holds, how its answers are read, the audit sample. No Claude: a fake runner."""

import json
import re
import subprocess
from pathlib import Path

import measure as M
import pytest
import review as R
from common import read_json, write_json

GOOD = {"taught": {"pass": True, "why": "taught at 00:18"}, "key_correct": {"pass": True, "why": "B is right"},
        "lesson_content": {"pass": True, "why": "lesson"}, "type_difficulty": {"pass": False, "why": "two options are right"},
        "not_duplicate": {"pass": True, "why": "-"}}
USAGE = {"input_tokens": 900, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 100, "output_tokens": 50,
         "cost_usd": 0.02}


def asked(prompt: str) -> list[str]:
    return re.findall(r"^=== QUESTION (\S+) ===$", prompt, re.M)


def runner_of(calls: list[str] | None = None, verdicts: dict = GOOD, model: str = "m"):
    """Answers every question a prompt asks about with ``verdicts``."""
    def run(prompt: str) -> tuple[str, str, dict]:
        if calls is not None:
            calls.append(prompt)
        return json.dumps({i: verdicts for i in asked(prompt)}), model, USAGE
    return run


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
    segments = read_json(run46 / "segments.json")
    others = [{**o, "stem": f"OTHER-{o['slot_id']}"} for o in qs[1:]]
    p = R.build_prompt([q], segments, others)
    assert p.startswith("=== CLASS TRANSCRIPT ===\n[00:08] segment s0003 placeholder")
    assert all(s["text"] in p.split(R.rubric())[0] for s in segments)        # the whole class, before the rubric
    assert R.rubric() in p and "unknown:" not in p.split(R.rubric())[0]
    assert "=== QUESTION q01 ===" in p and "Q1-STEM" in p and '"answer_key": "B"' in p
    assert "requested type: single_choice, difficulty: basic" in p
    assert "[00:18-00:20] unknown: segment s0005 placeholder" in p
    assert all(f"OTHER-{o['slot_id']}" in p.split("=== OTHER QUESTIONS")[1] for o in qs[1:])
    assert "WRITER-EXPLANATION" not in p and "WRITER-KP" not in p
    assert "SPDX" not in p
    p = R.build_prompt([{**q, "requested": None}], segments, others)
    assert "requested type: unknown, difficulty: unknown" in p     # a missing plan slot shows, not the item's own type


def test_the_transcript_is_the_same_prefix_for_every_call_on_a_mission(run46: Path) -> None:
    qs, segments = M.questions(run46), read_json(run46 / "segments.json")
    a, b = R.build_prompt(qs[:2], segments, qs[2:]), R.build_prompt(qs[2:3], segments, [])
    head = "\n".join(["=== CLASS TRANSCRIPT ===", *R.transcript(segments), "", R.rubric()])
    assert a.startswith(head) and b.startswith(head)
    assert asked(a) == ["q01", "q02"] and asked(b) == ["q03"] and "=== OTHER QUESTIONS" not in b


def test_transcript_lines_of_about_a_minute() -> None:
    segs = [{"seg_id": "a", "start_s": 0, "end_s": 5, "role": "teacher", "text": "one "},
            {"seg_id": "b", "start_s": 20, "end_s": 30, "role": "student", "text": "two"},
            {"seg_id": "c", "start_s": 59, "end_s": 61, "role": "student", "text": "three"},
            {"seg_id": "d", "start_s": 61, "end_s": 70, "role": "student", "text": "four"},
            {"seg_id": "e", "start_s": 125, "end_s": 130, "role": "unknown", "text": "five"}]
    assert R.transcript(list(reversed(segs))) == ["[00:00] teacher: one student: two three", "[01:01] student: four",
                                                  "[02:05] five"]


def test_prompt_hash_covers_system_prompt_rubric_and_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    h = R.prompt_hash()
    assert h.startswith("sha256:") and len(h) == 7 + 64 and "SPDX" not in R.rubric()
    assert all(f'"{c}": {{"pass"' in R.rubric() for c in R.CRITERIA) and "answerable" not in R.rubric()
    monkeypatch.setattr(R, "SYSTEM", R.SYSTEM + " Be brief.")
    h2 = R.prompt_hash()
    monkeypatch.setattr(R, "rubric", lambda: "another rubric")
    assert len({h, h2, R.prompt_hash()}) == 3


@pytest.mark.parametrize("verdicts", [GOOD, {k: {**v, "pass": "pass" if v["pass"] else "fail"} for k, v in GOOD.items()}])
def test_parse_reply(verdicts: dict) -> None:
    for text in (json.dumps({"q01": verdicts}), "Here:\n```json\n" + json.dumps({"q01": verdicts}) + "\n```"):
        out = R.parse_reply(text, ["q01"])["q01"]
        assert out["type_difficulty"] == {"pass": False, "why": "two options are right"}
        assert [out[c]["pass"] for c in R.CRITERIA] == [True, True, True, False, True]


def test_parse_reply_reads_each_question_on_its_own() -> None:
    reply = {"q01": GOOD, "q02": {**GOOD, "taught": "yes"},
             "q03": {k: v for k, v in GOOD.items() if k != "key_correct"},
             "q04": {**{k: v for k, v in GOOD.items() if k not in ("taught", "key_correct")}, "answerable": {"pass": True}},
             "q05": {**GOOD, "lesson_content": {"pass": "maybe"}},
             "q06": {k: v for k, v in GOOD.items() if k != "not_duplicate"}}
    out = R.parse_reply(json.dumps(reply), ["q01", "q02", "q03", "q04", "q05", "q06", "q07"])
    assert isinstance(out["q01"], dict)
    assert out["q02"] == "q02: no verdict for taught" and out["q03"] == "q03: no verdict for key_correct"
    assert out["q04"] == "q04: no verdict for taught" and out["q05"] == "q05: lesson_content: pass is 'maybe'"
    assert out["q06"] == "q06: no verdict for not_duplicate" and out["q07"] == "q07: no verdicts"
    for text in ("no json", "[1, 2]"):
        with pytest.raises(ValueError):
            R.parse_reply(text, ["q01"])


def test_review_rates_each_mission_in_one_call_and_draws_the_sample(run46: Path) -> None:
    root = results_from(run46, copies=3)
    prompts: list[str] = []
    out = R.review(root, runner_of(prompts, model="claude-test"), seed=7)
    assert len(prompts) == 3 and all(asked(p) == ["q01", "q02", "q03", "q04"] for p in prompts)
    qs = [q for m in out["missions"] for q in m["questions"]]
    assert all(q["rating"]["verdicts"]["type_difficulty"]["pass"] is False for q in qs)
    assert all(q["rating"]["prompt_sha256"] == R.prompt_hash() for q in qs)
    assert all(m["review_usage"] == {**USAGE, "calls": 1} for m in out["missions"])
    assert out["review"] == {"prompt_sha256": R.prompt_hash(), "reviewer": "opus", "unrated": [], "audit_seed": 7,
                             "usage": {"input_tokens": 2700, "cache_creation_input_tokens": 0,
                                       "cache_read_input_tokens": 300, "output_tokens": 150, "calls": 3,
                                       "cost_usd": 0.06},
                             "models": ["claude-test"]}
    assert out["audit"]["seed"] == 7 and len(out["audit"]["sample"]) == 2       # 10 % of 12, at least 2
    assert out["audit"]["sample"] == R.audit_sample([f"case{i}/q0{j}" for i in range(3) for j in range(1, 5)], 7)
    assert read_json(root / "results.json")["audit"] == out["audit"]
    again = R.review(root, runner_of(prompts))                                   # nothing left to rate
    assert len(prompts) == 3 and again["audit"]["seed"] == 7


def test_an_unreadable_reply_is_retried_once_and_a_partial_one_rated_again_in_part(run46: Path) -> None:
    root = results_from(run46)
    partial = json.dumps({"q01": GOOD, "q03": {**GOOD, "taught": {"pass": "maybe"}}, "q04": GOOD})
    answers = iter(["not json", partial])
    calls: list[str] = []

    def runner(prompt: str) -> tuple[str, str, dict]:
        calls.append(prompt)
        return next(answers), "m", USAGE

    assert R.main([str(root)], runner=runner) == 1        # questions left unrated
    out = read_json(root / "results.json")
    qs = out["missions"][0]["questions"]
    assert len(calls) == 2 and calls[0] == calls[1]
    assert "verdicts" in qs[0]["rating"] and "verdicts" in qs[3]["rating"]
    assert qs[1]["rating"]["error"] == "unreadable verdicts: q02: no verdicts"
    assert qs[2]["rating"]["error"].startswith("unreadable verdicts: q03: taught")
    assert out["review"]["unrated"] == ["case0/q02", "case0/q03"] and "audit" not in out
    assert out["missions"][0]["review_usage"]["calls"] == 2

    assert R.main([str(root)], runner=runner_of(calls)) == 0
    assert asked(calls[2]) == ["q02", "q03"]                                     # only the unread ones
    others = calls[2].split("=== OTHER QUESTIONS")[1]
    assert qs[0]["stem"] in others and qs[3]["stem"] in others
    out = read_json(root / "results.json")
    assert out["missions"][0]["review_usage"]["calls"] == 3                      # a partial pass adds its call
    R.review(root, runner_of(calls), again=True)
    assert read_json(root / "results.json")["missions"][0]["review_usage"]["calls"] == 1    # a full pass replaces


def test_a_reply_unreadable_twice_leaves_the_mission_unrated(run46: Path) -> None:
    root = results_from(run46)
    assert R.main([str(root)], runner=lambda p: ("still not json", "m", USAGE)) == 1
    qs = read_json(root / "results.json")["missions"][0]["questions"]
    assert all(q["rating"]["error"].startswith("unreadable reply: no JSON") for q in qs)


@pytest.mark.parametrize("exc", [RuntimeError("Not logged in"), subprocess.TimeoutExpired("claude", 300)])
def test_a_failed_reviewer_run_leaves_the_questions_unrated(run46: Path, exc: Exception) -> None:
    root = results_from(run46, copies=2)
    calls: list[str] = []

    def runner(prompt: str) -> tuple[str, str, dict]:
        calls.append(prompt)
        if len(calls) == 2:
            raise exc
        return runner_of()(prompt)

    assert R.main([str(root)], runner=runner) == 1
    out = read_json(root / "results.json")
    assert len(calls) == 2 and out["review"]["unrated"] == [f"case1/q0{j}" for j in range(1, 5)]
    assert all(q["rating"]["error"].startswith("reviewer run failed") for q in out["missions"][1]["questions"])
    assert R.main([str(root)], runner=runner_of()) == 0


def test_the_sample_survives_a_pass_with_unrated_questions(run46: Path) -> None:
    root = results_from(run46, copies=3)
    before = R.review(root, runner_of())
    answers = iter([runner_of()] * 2 + [lambda p: ("broken", "m", USAGE)] * 2)
    held = R.review(root, lambda p: next(answers)(p), again=True)
    assert "audit" not in held and held["review"]["audit_seed"] == before["audit"]["seed"]
    after = R.review(root, runner_of())
    assert after["audit"] == before["audit"] and R.audit_id(after) == R.audit_id(before)


def test_a_mission_without_questions_is_skipped(run46: Path) -> None:
    root = results_from(run46)
    results = read_json(root / "results.json")
    results["missions"].append({"case": "failed", "status": "harness_error"})
    write_json(root / "results.json", results)
    assert R.main([str(root)], runner=runner_of()) == 0


def test_another_reviewer_model_rates_again(run46: Path) -> None:
    root = results_from(run46)
    calls: list[str] = []
    R.review(root, runner_of(calls))
    R.review(root, runner_of(calls))
    assert len(calls) == 1
    out = R.review(root, runner_of(calls), reviewer="sonnet")
    assert len(calls) == 2 and out["review"]["reviewer"] == "sonnet"
    assert {q["rating"]["reviewer"] for q in out["missions"][0]["questions"]} == {"sonnet"}


def test_a_missing_results_file_is_named(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="no readable results.json"):
        R.review(tmp_path, runner_of())


def test_a_changed_prompt_rates_again(run46: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = results_from(run46)
    calls: list[str] = []
    R.review(root, runner_of(calls), seed=3)
    assert len(calls) == 1
    monkeypatch.setattr(R, "rubric", lambda: "a stricter rubric")
    out = R.review(root, runner_of(calls))
    assert len(calls) == 2 and "a stricter rubric" in calls[1] and asked(calls[1]) == ["q01", "q02", "q03", "q04"]
    assert out["review"]["prompt_sha256"] == R.prompt_hash() and out["audit"]["seed"] == 3


def test_claude_runner_command_and_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    class Done:
        returncode = 0
        stderr = ""
        stdout = json.dumps({"is_error": False, "result": "{...}", "modelUsage": {"claude-opus-5-5": {}},
                             "usage": {"input_tokens": 12, "cache_creation_input_tokens": 3000,
                                       "cache_read_input_tokens": 0, "output_tokens": 800},
                             "total_cost_usd": 0.0731})

    def fake_run(cmd: list[str], **kw: object) -> Done:
        seen.update(cmd=cmd, **kw)
        return Done()

    monkeypatch.setattr(R.subprocess, "run", fake_run)
    assert R.claude_runner("claude-x", "opus")("PROMPT") == (
        "{...}", "claude-opus-5-5", {"input_tokens": 12, "cache_creation_input_tokens": 3000,
                                     "cache_read_input_tokens": 0, "output_tokens": 800, "cost_usd": 0.0731})
    cmd = seen["cmd"]
    assert cmd[:2] == ["claude-x", "-p"] and seen["input"] == "PROMPT"
    for flag, value in (("--tools", ""), ("--setting-sources", ""), ("--model", "opus"), ("--output-format", "json")):
        assert cmd[cmd.index(flag) + 1] == value
    assert "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert Path(str(seen["cwd"])) != Path.cwd()
    Done.stdout = json.dumps({"is_error": False, "result": "{}", "modelUsage": {
        "claude-haiku-x": {"outputTokens": 12}, "claude-opus-5-5": {"outputTokens": 410}}})
    text, model, usage = R.claude_runner("claude-x", "opus")("PROMPT")
    assert (text, model) == ("{}", "claude-opus-5-5") and usage["cost_usd"] == 0 and usage["input_tokens"] == 0
    Done.stdout = json.dumps({"is_error": True, "result": "Not logged in"})
    with pytest.raises(RuntimeError, match="Not logged in"):
        R.claude_runner("claude-x", "opus")("PROMPT")


def test_audit_sample_size() -> None:
    keys = [f"c/q{i:02d}" for i in range(45)]
    assert len(R.audit_sample(keys, 3)) == 5
    assert len(R.audit_sample(keys[:3], 3)) == 2
    assert len(R.audit_sample(keys[:1], 3)) == 1
    assert R.audit_sample(keys, 3) == R.audit_sample(list(reversed(keys)), 3)
