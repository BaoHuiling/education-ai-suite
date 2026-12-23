# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Rate every question of a run with an independent Claude reviewer, and pick the audit sample.

usage: python eval/review.py <results folder> [--claude <path>] [--model <name>] [--seed N] [--again]

Per question, one headless ``claude -p`` run without tools, started in an empty folder, sees only the rubric
(rubric.md), the question with its key, the text of the segments it cites, the requested type and difficulty,
and the other questions of the draft (for duplicates); nothing the writer or the critic saw or said beyond the
questions. The verdicts go into results.json (``questions[].rating``), with the reviewer model and a hash of the
rubric (``review``). Then 10 % of the questions, at least 2, are drawn with a recorded seed for the user's audit
(``audit``; report.py lists them). Questions rated before are kept unless --again.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from common import EVAL_DIR, read_json, write_json

CRITERIA = ("answerable", "lesson_content", "type_difficulty", "not_duplicate")
SYSTEM = "You are a strict, fair reviewer of homework questions. Reply exactly in the format asked for."
AUDIT_SHARE, AUDIT_MIN = 0.10, 2
Runner = Callable[[str], tuple[str, str]]       # prompt -> (reply text, reviewer model)


def rubric() -> str:
    text = (EVAL_DIR / "rubric.md").read_text(encoding="utf-8")
    return re.sub(r"\A(\s*<!--.*?-->\s*)+", "", text, flags=re.S).strip()


def rubric_hash() -> str:
    return "sha256:" + hashlib.sha256(rubric().encode("utf-8")).hexdigest()


def clock(s: float | None) -> str:
    return "?" if s is None else f"{int(s) // 60:02d}:{int(s) % 60:02d}"


def build_prompt(q: dict[str, Any], segments: dict[str, dict[str, Any]], others: list[dict[str, Any]]) -> str:
    asked = q.get("requested") or {}
    question = {"type": q.get("type"), "stem": q.get("stem"), "options": q.get("options") or [],
                "answer_key": q.get("answer")}
    cited = []
    for e in q.get("evidence") or []:
        s = segments.get(e["seg_id"])
        cited.append(f"[{clock(s['start_s'])}-{clock(s['end_s'])}] {s.get('role', 'unknown')}: {s['text']}" if s
                     else f"{e['seg_id']}: (segment not found)")
    lines = [rubric(), "", "=== REQUESTED ===",
             f"type: {asked.get('type') or q.get('type')}, difficulty: {asked.get('difficulty') or q.get('difficulty')}",
             "", "=== QUESTION ===", json.dumps(question, ensure_ascii=False, indent=1),
             "", "=== CITED SEGMENTS ===", *(cited or ["(none)"]),
             "", "=== OTHER QUESTIONS OF THE HOMEWORK ==="]
    lines += [f"- {json.dumps({'stem': o.get('stem'), 'options': o.get('options') or []}, ensure_ascii=False)}"
              for o in others] or ["(none)"]
    return "\n".join(lines) + "\n"


def parse_rating(text: str) -> dict[str, dict[str, Any]]:
    """The four verdicts from the reviewer's reply; ValueError if any is missing or not pass/fail."""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON in the reply")
    raw = json.loads(m.group(0))
    out = {}
    for c in CRITERIA:
        v = raw.get(c)
        if not isinstance(v, dict) or "pass" not in v:
            raise ValueError(f"no verdict for {c}")
        p = v["pass"]
        if isinstance(p, str) and p.strip().lower() in ("pass", "true", "yes", "fail", "false", "no"):
            p = p.strip().lower() in ("pass", "true", "yes")
        if not isinstance(p, bool):
            raise ValueError(f"{c}: pass is {p!r}")
        out[c] = {"pass": p, "why": str(v.get("why", "")).strip()}
    return out


def claude_runner(claude: str, model: str | None) -> Runner:
    def run(prompt: str) -> tuple[str, str]:
        cmd = [claude, "-p", "--tools", "", "--no-session-persistence", "--output-format", "json",
               "--system-prompt", SYSTEM] + (["--model", model] if model else [])
        with tempfile.TemporaryDirectory() as empty:
            r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", cwd=empty,
                               timeout=600)
        try:
            out = json.loads(r.stdout)
        except ValueError:
            raise RuntimeError(f"claude -p exit {r.returncode}: {(r.stdout + r.stderr)[-300:]}") from None
        if out.get("is_error"):
            raise RuntimeError(f"claude -p: {out.get('result') or out.get('api_error')}")
        return out.get("result") or "", ",".join(sorted(out.get("modelUsage") or {})) or (model or "default")
    return run


def rate(prompt: str, runner: Runner) -> dict[str, Any]:
    last = ""
    for _ in range(2):
        text, model = runner(prompt)
        try:
            return {"verdicts": parse_rating(text), "model": model}
        except (ValueError, json.JSONDecodeError) as exc:
            last = f"{exc}: {text[:200]}"
    return {"error": f"unreadable reply: {last}"}


def audit_sample(keys: list[str], seed: int) -> list[str]:
    n = min(len(keys), max(AUDIT_MIN, math.ceil(AUDIT_SHARE * len(keys))))
    return sorted(random.Random(seed).sample(sorted(keys), n))


def review(results_dir: Path, runner: Runner, *, seed: int | None = None, again: bool = False) -> dict[str, Any]:
    results = read_json(results_dir / "results.json")
    models = set()
    for m in results["missions"]:
        qs = m.get("questions") or []
        segs = {s["seg_id"]: s for s in read_json(results_dir / m["dir"] / "segments.json", [])}
        for i, q in enumerate(qs):
            if "verdicts" in (q.get("rating") or {}) and not again:
                continue
            q["rating"] = rate(build_prompt(q, segs, qs[:i] + qs[i + 1:]), runner)
            models.add(q["rating"].get("model"))
            print(f"{m['case']}/{q['slot_id']}: " + (" ".join(f"{c}={'pass' if v['pass'] else 'FAIL'}"
                  for c, v in q["rating"]["verdicts"].items()) if "verdicts" in q["rating"] else q["rating"]["error"]),
                  flush=True)
            write_json(results_dir / "results.json", results)
    rated = [f"{m['case']}/{q['slot_id']}" for m in results["missions"] for q in m.get("questions") or []
             if "verdicts" in (q.get("rating") or {})]
    prev = results.get("review") or {}
    results["review"] = {"rubric_sha256": rubric_hash(),
                         "models": sorted((set(prev.get("models", [])) | models) - {None})}
    if rated:
        s = seed if seed is not None else (results.get("audit") or {}).get("seed")
        s = s if s is not None else random.SystemRandom().randrange(2**31)
        results["audit"] = {"seed": s, "sample": audit_sample(rated, s)}
    write_json(results_dir / "results.json", results)
    return results


def default_claude() -> str:
    return os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results")
    ap.add_argument("--claude", default=default_claude(), help="the claude CLI (default: CLAUDE_BIN, then PATH)")
    ap.add_argument("--model", default=None)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--again", action="store_true")
    a = ap.parse_args()
    review(Path(a.results), claude_runner(a.claude, a.model), seed=a.seed, again=a.again)
    sys.exit(0)
