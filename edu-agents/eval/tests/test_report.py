# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Report rendering: one run, the audit agreement, and the comparison of two runs."""

import json
import shutil
from pathlib import Path

import measure as M
import report as P
import review as R
from common import write_json

VERDICTS = {"answerable": {"pass": True, "why": "it is in s0006"}, "lesson_content": {"pass": False, "why": "rules"},
            "type_difficulty": {"pass": True, "why": "ok"}, "not_duplicate": {"pass": True, "why": "ok"}}


def make_results(run46: Path) -> Path:
    root = run46.parents[1]
    under_test = {"edu_agents": {"kind": "git", "commit": "9d774e1abcdef", "dirty": False, "server_version": "0.1.0"},
                  "sc": {"kind": "copy", "commit": "ee4130b", "dirty": None}, "models": ["Qwen/Qwen3.5-9B"]}
    mission = {"case": "jingjixue", "language": "zh", "length_min": 70, "status": "done",
               "dir": "missions/ptl-run46", "measurements": M.measure(run46), "questions": M.questions(run46)}
    failed = {"case": "chemistry", "language": "en", "length_min": 50, "status": "failed", "dir": "missions/x"}
    write_json(root / "results.json", {"platform": "ptl", "started_at": "2026-12-23T08:00:00+00:00",
                                       "under_test": under_test, "data_root_fresh": True, "capture": True,
                                       "missions": [mission, failed]})
    R.review(root, lambda p: (json.dumps(VERDICTS), "claude-x"), seed=11)
    return root


def test_report_of_one_run(run46: Path) -> None:
    root = make_results(run46)
    text = P.report(root)
    assert "edu-agents: `9d774e1abc` (git)" in text and "Smart Classroom: `ee4130b` (copy)" in text
    assert "| recording | lang | min | status | draft s | ≤600 s |" in text
    row = next(x for x in text.splitlines() if x.startswith("| jingjixue"))
    assert [c.strip() for c in row.strip().strip("|").split("|")][4:15] == ["82", "n/a", "6 (2/4/0)", "llm", "0/0", "0/4", "2/0", "-", "1",
                                      "00:18-04:35 of 04:35 (94%)", "0/4"]
    assert next(x for x in text.splitlines() if x.startswith("| chemistry")).count("| - ") == 11
    assert "| lesson_content | 0 | 4 |" in text and "| answerable | 4 | 4 |" in text
    sample_id = R.audit_id(json.loads((root / "results.json").read_text(encoding="utf-8")))
    assert "2 of 4 questions, drawn with seed 11" in text and f'`sample: "{sample_id}"`' in text
    assert "lesson_content: **fail**: rules" in text
    assert "  - cited:" in text and "placeholder" in text.split("  - cited:")[1].splitlines()[1]
    assert "  - other questions: stem placeholder / stem placeholder / stem placeholder" in text
    assert "Audit: not done yet (no audit.yaml)." in text
    assert "unrated" not in text


def test_unrated_questions_show_and_hold_back_the_sample(run46: Path) -> None:
    root = make_results(run46)
    answers = iter([json.dumps(VERDICTS)] * 2 + ["broken"] * 4)
    R.review(root, lambda p: (next(answers), "claude-x"), again=True)
    text = P.report(root)
    assert "**2 questions unrated**" in text
    assert next(x for x in text.splitlines() if x.startswith("| jingjixue")).endswith("0/2, **2 unrated** |")
    assert "No audit sample: not every question is rated yet" in text


def test_audit_agreement(run46: Path) -> None:
    root = make_results(run46)
    results = json.loads((root / "results.json").read_text(encoding="utf-8"))
    sample, sid = results["audit"]["sample"], R.audit_id(results)
    (root / "audit.yaml").write_text(
        f'sample: "{sid}"\ndisagree:\n  - question: {sample[0]}\n    criteria: [lesson_content, answerable, duplicate]\n'
        "  - question: jingjixue/q99\n    criteria: [answerable]\n  - just text\n", encoding="utf-8")
    text = P.report(root)
    assert "the user agrees with 6 of 8 verdicts (75%)" in text
    assert "- audit.yaml: `duplicate` is not a criterion" in text
    assert "- audit.yaml: `jingjixue/q99` is not in the sample" in text
    assert "- audit.yaml: `just text` is not an entry with question and criteria" in text
    (root / "audit.yaml").write_text(f'sample: "{sid}"\ndisagree: []\n', encoding="utf-8")
    assert "agrees with 8 of 8 verdicts (100%)" in P.report(root)
    (root / "audit.yaml").write_text("sample: 0123456789ab\ndisagree: []\n", encoding="utf-8")
    assert "Audit: **not counted**: audit.yaml is for sample 0123456789ab" in P.report(root)
    (root / "audit.yaml").write_text("sample: 012345670123\ndisagree: []\n", encoding="utf-8")
    assert "`sample:` must be the quoted id the report prints" in P.report(root)
    (root / "audit.yaml").write_text("sample: [\n", encoding="utf-8")
    assert "Audit: **not counted**: audit.yaml is not valid YAML" in P.report(root)
    for bad in ("- a list\n", f"sample: {sid}\ndisagree: jingjixue/q01\n"):
        (root / "audit.yaml").write_text(bad, encoding="utf-8")
        assert "Audit: **not counted**: audit.yaml needs `sample:` and a `disagree:` list." in P.report(root)


def test_an_audit_does_not_carry_over_to_new_verdicts(run46: Path) -> None:
    root = make_results(run46)
    sid = R.audit_id(json.loads((root / "results.json").read_text(encoding="utf-8")))
    (root / "audit.yaml").write_text(f'sample: "{sid}"\ndisagree: []\n', encoding="utf-8")
    flipped = {**VERDICTS, "answerable": {"pass": False, "why": "not in the cited segments"}}
    R.review(root, lambda p: (json.dumps(flipped), "claude-x"), again=True)
    results = json.loads((root / "results.json").read_text(encoding="utf-8"))
    assert results["audit"]["seed"] == 11 and R.audit_id(results) != sid
    assert f"Audit: **not counted**: audit.yaml is for sample {sid}" in P.report(root)
    R.review(root, lambda p: (json.dumps(VERDICTS), "claude-x"), again=True)
    assert "agrees with 8 of 8 verdicts (100%)" in P.report(root)      # same verdicts again: the audit holds


def test_comparison_of_two_runs(run46: Path, tmp_path: Path) -> None:
    a = make_results(run46)
    b = tmp_path / "b"
    shutil.copytree(a, b)
    rb = json.loads((b / "results.json").read_text(encoding="utf-8"))
    rb["missions"][0]["measurements"]["wall_s"] = 640.0
    rb["missions"][0]["measurements"]["done_criterion"] = {"applies": True, "limit_s": 600, "met": False}
    write_json(b / "results.json", rb)
    text = P.compare(a, b)
    lines = text.splitlines()
    assert "| jingjixue | status | done | done |" in lines
    assert "|  | draft s | 82 | 640 |" in lines
    assert "|  | ≤600 s | n/a | **no** |" in lines
    assert "| lesson_content | 0/4 | 0/4 |" in lines


def test_main_writes_the_report(run46: Path) -> None:
    root = make_results(run46)
    assert P.main([str(root)]) == 0
    assert (root / "report.md").read_text(encoding="utf-8").startswith("# Evaluation run: ptl")
