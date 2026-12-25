# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Rate every question of a run with an independent Claude reviewer, and pick the audit sample.

usage: python eval/review.py <results folder> [--claude <path>] [--model opus] [--seed N] [--again]

Per question, one headless ``claude -p`` run without tools, user settings or MCP servers, started in an empty
folder, sees only the rubric (rubric.md), the question with its key, the text of the segments it cites, the
requested type and difficulty, and the other questions of the draft (for duplicates); nothing the writer or the
critic saw or said beyond the questions. Each verdict goes into results.json (``questions[].rating``) with the
reviewer model and the hash of the reviewer prompt (system prompt, rubric, layout). A rating made with another
prompt is made again; --again rates every question again. Once every question is rated, 10 % of them, at least 2,
are drawn with a recorded seed for the user's audit (``audit``; report.py lists them with the id an audit.yaml
must carry). Exit code 1 while any question is unrated, a failed reviewer run included.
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

CRITERIA = ("taught", "key_correct", "lesson_content", "type_difficulty", "not_duplicate")
SYSTEM = "You are a strict, fair reviewer of homework questions. Reply exactly in the format asked for."
AUDIT_SHARE, AUDIT_MIN = 0.10, 2
DEFAULT_MODEL = "opus"
Runner = Callable[[str], tuple[str, str]]       # prompt -> (reply text, reviewer model)


def rubric() -> str:
    text = (EVAL_DIR / "rubric.md").read_text(encoding="utf-8")
    return re.sub(r"\A(\s*<!--.*?-->\s*)+", "", text, flags=re.S).strip()


def prompt_hash() -> str:
    """SHA-256 of what the reviewer gets besides the question itself: system prompt, rubric and prompt layout."""
    layout = build_prompt({"type": "T", "stem": "S", "options": ["O"], "answer": "A", "evidence": [{"seg_id": "s1"}],
                           "requested": {"type": "T", "difficulty": "D"}},
                          {"s1": {"seg_id": "s1", "start_s": 0, "end_s": 1, "role": "R", "text": "X"}},
                          [{"stem": "S2", "options": []}])
    return "sha256:" + hashlib.sha256((SYSTEM + "\n" + layout).encode("utf-8")).hexdigest()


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
             f"type: {asked.get('type') or 'unknown'}, difficulty: {asked.get('difficulty') or 'unknown'}",
             "", "=== QUESTION ===", json.dumps(question, ensure_ascii=False, indent=1),
             "", "=== CITED SEGMENTS ===", *(cited or ["(none)"]),
             "", "=== OTHER QUESTIONS OF THE HOMEWORK ==="]
    lines += [f"- {json.dumps({'stem': o.get('stem'), 'options': o.get('options') or []}, ensure_ascii=False)}"
              for o in others] or ["(none)"]
    return "\n".join(lines) + "\n"


def parse_rating(text: str) -> dict[str, dict[str, Any]]:
    """The verdicts on CRITERIA from the reviewer's reply; ValueError if any is missing or not pass/fail."""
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


def claude_runner(claude: str, model: str) -> Runner:
    def run(prompt: str) -> tuple[str, str]:
        cmd = [claude, "-p", "--tools", "", "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
               "--output-format", "json", "--model", model, "--system-prompt", SYSTEM]
        with tempfile.TemporaryDirectory() as empty:
            r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", cwd=empty,
                               timeout=600)
        try:
            out = json.loads(r.stdout)
        except ValueError:
            raise RuntimeError(f"claude -p exit {r.returncode}: {(r.stdout + r.stderr)[-300:]}") from None
        if out.get("is_error"):
            raise RuntimeError(f"claude -p: {out.get('result') or out.get('api_error')}")
        usage = out.get("modelUsage") or {}
        # the CLI may make side calls on other models; the verdict comes from the one that wrote the most
        main = max(usage, key=lambda k: (usage[k] or {}).get("outputTokens", 0), default=model)
        return out.get("result") or "", main
    return run


def rate(prompt: str, runner: Runner) -> dict[str, Any]:
    last = ""
    for _ in range(2):
        try:
            text, model = runner(prompt)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            return {"error": f"reviewer run failed: {exc}"[:300]}
        try:
            return {"verdicts": parse_rating(text), "model": model}
        except (ValueError, json.JSONDecodeError) as exc:
            last = f"{exc}: {text[:200]}"
    return {"error": f"unreadable reply: {last}"}


def audit_id(results: dict[str, Any]) -> str | None:
    """Names the sample and the pass/fail verdicts on it: an audit.yaml made for other verdicts does not count."""
    audit = results.get("audit")
    if not audit:
        return None
    qs = {f"{m['case']}/{q['slot_id']}": q for m in results["missions"] for q in m.get("questions") or []}
    shown = [[k, {c: v["pass"] for c, v in (qs[k].get("rating") or {}).get("verdicts", {}).items()}]
             for k in audit["sample"]]
    return hashlib.sha256(json.dumps([audit["seed"], shown], sort_keys=True).encode()).hexdigest()[:12]


def audit_sample(keys: list[str], seed: int) -> list[str]:
    n = min(len(keys), max(AUDIT_MIN, math.ceil(AUDIT_SHARE * len(keys))))
    return sorted(random.Random(seed).sample(sorted(keys), n))


def is_rated(q: dict[str, Any], current: str, reviewer: str | None = None) -> bool:
    """Rated with the current prompt, and by ``reviewer`` (the --model asked for) when given."""
    r = q.get("rating") or {}
    return "verdicts" in r and r.get("prompt_sha256") == current and reviewer in (None, r.get("reviewer"))


def review(results_dir: Path, runner: Runner, *, reviewer: str = DEFAULT_MODEL, seed: int | None = None,
           again: bool = False) -> dict[str, Any]:
    results = read_json(results_dir / "results.json")
    if not isinstance(results, dict):
        sys.exit(f"no readable results.json in {results_dir}")
    current = prompt_hash()
    for m in results["missions"]:
        qs = m.get("questions") or []
        if not qs:
            continue
        segs = {s["seg_id"]: s for s in read_json(results_dir / m["dir"] / "segments.json", [])}
        for i, q in enumerate(qs):
            if is_rated(q, current, reviewer) and not again:
                continue
            q["rating"] = {**rate(build_prompt(q, segs, qs[:i] + qs[i + 1:]), runner), "prompt_sha256": current,
                           "reviewer": reviewer}
            print(f"{m['case']}/{q['slot_id']}: " + (" ".join(f"{c}={'pass' if v['pass'] else 'FAIL'}"
                  for c, v in q["rating"]["verdicts"].items()) if "verdicts" in q["rating"] else q["rating"]["error"]),
                  flush=True)
            write_json(results_dir / "results.json", results)
    keys = [(f"{m['case']}/{q['slot_id']}", q) for m in results["missions"] for q in m.get("questions") or []]
    unrated = [k for k, q in keys if not is_rated(q, current, reviewer)]
    kept = [seed, (results.pop("audit", None) or {}).get("seed"), (results.get("review") or {}).get("audit_seed")]
    s = next((x for x in kept if x is not None), None)
    s = s if s is not None else random.SystemRandom().randrange(2**31)
    # The seed outlives a pass that leaves questions unrated, so the sample comes back the same.
    results["review"] = {"prompt_sha256": current, "reviewer": reviewer, "unrated": unrated, "audit_seed": s,
                         "models": sorted({q["rating"]["model"] for _, q in keys if is_rated(q, current, reviewer)})}
    if keys and not unrated:
        results["audit"] = {"seed": s, "sample": audit_sample([k for k, _ in keys], s), "prompt_sha256": current}
    write_json(results_dir / "results.json", results)
    return results


def default_claude() -> str:
    return os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"


def main(argv: list[str] | None = None, runner: Runner | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results")
    ap.add_argument("--claude", default=default_claude(), help="the claude CLI (default: CLAUDE_BIN, then PATH)")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="pinned: without user settings the CLI's default differs; "
                    "ratings by another --model are made again")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--again", action="store_true")
    a = ap.parse_args(argv)
    out = review(Path(a.results), runner or claude_runner(a.claude, a.model), reviewer=a.model, seed=a.seed,
                 again=a.again)
    if out["review"]["unrated"]:
        print(f"{len(out['review']['unrated'])} questions unrated: run review.py again", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
