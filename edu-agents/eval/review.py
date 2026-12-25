# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Rate every question of a run with an independent Claude reviewer, and pick the audit sample.

usage: python eval/review.py <results folder> [--claude <path>] [--model opus] [--seed N] [--again]

Per mission, one headless ``claude -p`` run without tools, user settings or MCP servers, started in an empty
folder, rates the questions still to rate. It sees only the whole class transcript, the rubric (rubric.md), and per
question its key, the text of the segments it cites and the requested type and difficulty (plus the mission's other
questions, for duplicates); nothing the writer or the critic saw or said beyond the questions. One call per mission
sends the transcript once. Each verdict goes into results.json (``questions[].rating``) with the reviewer model and
the hash of the reviewer prompt (system prompt, rubric, layout), the call's tokens and cost into
``review_usage`` of the mission. A rating made with another prompt is made again; --again rates every question
again. Once every question is rated, 10 % of them, at least 2,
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
BLOCK_S = 60                                   # transcript lines of about a minute: timestamps cost tokens
USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
Runner = Callable[[str], tuple[str, str, dict[str, Any]]]     # prompt -> (reply text, reviewer model, usage)


def rubric() -> str:
    text = (EVAL_DIR / "rubric.md").read_text(encoding="utf-8")
    return re.sub(r"\A(\s*<!--.*?-->\s*)+", "", text, flags=re.S).strip()


def prompt_hash() -> str:
    """SHA-256 of what the reviewer gets besides the question itself: system prompt, rubric and prompt layout."""
    layout = build_prompt([{"slot_id": "q1", "type": "T", "stem": "S", "options": ["O"], "answer": "A",
                            "evidence": [{"seg_id": "s1"}], "requested": {"type": "T", "difficulty": "D"}}],
                          [{"seg_id": "s1", "start_s": 0, "end_s": 1, "role": "R", "text": "X"}],
                          [{"stem": "S2", "options": []}])
    return "sha256:" + hashlib.sha256((SYSTEM + "\n" + layout).encode("utf-8")).hexdigest()


def clock(s: float | None) -> str:
    return "?" if s is None else f"{int(s) // 60:02d}:{int(s) % 60:02d}"


def transcript(segments: list[dict[str, Any]]) -> list[str]:
    """The whole class in lines of about BLOCK_S seconds, each led by its start time; a new known role is named."""
    lines: list[str] = []
    cur: list[str] = []
    start, role = None, None
    for seg in sorted(segments, key=lambda x: x["start_s"]):
        if start is None or seg["start_s"] - start >= BLOCK_S:
            if cur:
                lines.append(f"[{clock(start)}] " + " ".join(cur))
            cur, start, role = [], seg["start_s"], None
        r = seg.get("role")
        cur.append((f"{r}: " if r and r != "unknown" and r != role else "") + str(seg.get("text", "")).strip())
        role = r
    if cur:
        lines.append(f"[{clock(start)}] " + " ".join(cur))
    return lines


def build_prompt(qs: list[dict[str, Any]], segments: list[dict[str, Any]], others: list[dict[str, Any]]) -> str:
    """The transcript first (the same for every call on a mission), then the rubric, then the questions to rate."""
    by_id = {s["seg_id"]: s for s in segments}
    lines = ["=== CLASS TRANSCRIPT ===", *(transcript(segments) or ["(none)"]), "", rubric()]
    for q in qs:
        asked = q.get("requested") or {}
        question = {"type": q.get("type"), "stem": q.get("stem"), "options": q.get("options") or [],
                    "answer_key": q.get("answer")}
        cited = []
        for e in q.get("evidence") or []:
            seg = by_id.get(e["seg_id"])
            cited.append(f"[{clock(seg['start_s'])}-{clock(seg['end_s'])}] {seg.get('role', 'unknown')}: {seg['text']}"
                         if seg else f"{e['seg_id']}: (segment not found)")
        requested = (f"requested type: {asked.get('type') or 'unknown'}, "
                     f"difficulty: {asked.get('difficulty') or 'unknown'}")
        lines += ["", f"=== QUESTION {q['slot_id']} ===", requested,
                  json.dumps(question, ensure_ascii=False, indent=1), "cited segments:", *(cited or ["(none)"])]
    if others:
        lines += ["", "=== OTHER QUESTIONS OF THE HOMEWORK (rated before; for duplicates only) ==="]
        lines += [f"- {json.dumps({'stem': o.get('stem'), 'options': o.get('options') or []}, ensure_ascii=False)}"
                  for o in others]
    return "\n".join(lines) + "\n"


def parse_verdicts(raw: Any) -> dict[str, dict[str, Any]]:
    """One question's verdicts on CRITERIA; ValueError if any is missing or not pass/fail."""
    if not isinstance(raw, dict):
        raise ValueError("no verdicts")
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


def parse_reply(text: str, ids: list[str]) -> dict[str, dict[str, Any] | str]:
    """Each question's verdicts from a reply keyed by question id, or why they could not be read."""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON in the reply")
    raw = json.loads(m.group(0))
    if not isinstance(raw, dict):
        raise ValueError("the reply is not an object")
    out: dict[str, dict[str, Any] | str] = {}
    for i in ids:
        try:
            out[i] = parse_verdicts(raw.get(i))
        except ValueError as exc:
            out[i] = f"{i}: {exc}"
    return out


def claude_runner(claude: str, model: str) -> Runner:
    def run(prompt: str) -> tuple[str, str, dict[str, Any]]:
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
        by_model = out.get("modelUsage") or {}
        # the CLI may make side calls on other models; the verdict comes from the one that wrote the most
        main = max(by_model, key=lambda k: (by_model[k] or {}).get("outputTokens", 0), default=model)
        usage = {k: int((out.get("usage") or {}).get(k) or 0) for k in USAGE_KEYS}
        return out.get("result") or "", main, {**usage, "cost_usd": float(out.get("total_cost_usd") or 0)}
    return run


def sum_usage(*parts: dict[str, Any]) -> dict[str, Any]:
    out = {k: sum(p.get(k) or 0 for p in parts) for k in (*USAGE_KEYS, "calls", "cost_usd")}
    return {**out, "cost_usd": round(out["cost_usd"], 4)}


def rate(prompt: str, ids: list[str], runner: Runner) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Ratings for the questions ``ids`` from one reviewer call (retried once if unreadable), and the calls' usage."""
    used: dict[str, Any] = {}
    last = ""
    for _ in range(2):
        try:
            text, model, usage = runner(prompt)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            return {i: {"error": f"reviewer run failed: {exc}"[:300]} for i in ids}, used
        used = sum_usage(used, {**usage, "calls": 1})
        try:
            got = parse_reply(text, ids)
        except (ValueError, json.JSONDecodeError) as exc:
            last = f"{exc}: {text[:200]}"
            continue
        return {i: {"verdicts": v, "model": model} if isinstance(v, dict) else {"error": f"unreadable verdicts: {v}"}
                for i, v in got.items()}, used
    return {i: {"error": f"unreadable reply: {last}"} for i in ids}, used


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
        todo = [q for q in qs if again or not is_rated(q, current, reviewer)]
        if not todo:
            continue
        segments = read_json(results_dir / m["dir"] / "segments.json", [])
        others = [q for q in qs if q not in todo]
        ratings, used = rate(build_prompt(todo, segments, others), [q["slot_id"] for q in todo], runner)
        for q in todo:
            q["rating"] = {**ratings[q["slot_id"]], "prompt_sha256": current, "reviewer": reviewer}
            print(f"{m['case']}/{q['slot_id']}: " + (" ".join(f"{c}={'pass' if v['pass'] else 'FAIL'}"
                  for c, v in q["rating"]["verdicts"].items()) if "verdicts" in q["rating"] else q["rating"]["error"]),
                  flush=True)
        # the usage of the calls behind the current ratings: a full pass replaces it, a partial one adds to it
        m["review_usage"] = sum_usage({} if len(todo) == len(qs) else m.get("review_usage") or {}, used)
        write_json(results_dir / "results.json", results)
    keys = [(f"{m['case']}/{q['slot_id']}", q) for m in results["missions"] for q in m.get("questions") or []]
    unrated = [k for k, q in keys if not is_rated(q, current, reviewer)]
    kept = [seed, (results.pop("audit", None) or {}).get("seed"), (results.get("review") or {}).get("audit_seed")]
    s = next((x for x in kept if x is not None), None)
    s = s if s is not None else random.SystemRandom().randrange(2**31)
    # The seed outlives a pass that leaves questions unrated, so the sample comes back the same.
    results["review"] = {"prompt_sha256": current, "reviewer": reviewer, "unrated": unrated, "audit_seed": s,
                         "usage": sum_usage(*(m.get("review_usage") or {} for m in results["missions"])),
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
