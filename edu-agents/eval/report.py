# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Markdown report of a run, or a side-by-side comparison of two runs (tuning A/B).

usage: python eval/report.py <results folder> [<results folder B>] [--out <file>]

One run: what was under test, one row per mission, the rubric pass rates, the audit sample with the reviewer's
verdicts, and the agreement with the user's audit (``audit.yaml`` beside results.json). Two runs: the same
measurements side by side per recording. Writes ``report.md`` (``compare.md`` for two runs) into the first folder
unless --out.

audit.yaml: the id of the sample it was made for (the report prints it; it covers the questions and their pass/fail
verdicts), and the sampled questions where the user disagrees with the reviewer; unlisted criteria count as agreed.
An audit made for another sample or for other verdicts is not counted.
    sample: "3f2a9c81d07e"
    disagree:
      - {question: chemistry/q02, criteria: [taught], note: the point is taught in s0123, which it cites}
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import yaml
from common import read_json
from review import CRITERIA, USAGE_KEYS, audit_id, clock, is_rated


def load(folder: Path) -> dict[str, Any]:
    results = read_json(folder / "results.json")
    if results is None:
        sys.exit(f"no results.json in {folder}")
    return results


def cell(v: Any) -> str:
    return "-" if v is None else str(v).replace("|", "\\|").replace("\n", " ")


def verdicts(q: dict[str, Any], results: dict[str, Any]) -> dict[str, Any] | None:
    """The question's verdicts if they were made with the reviewer prompt and model the run records."""
    rev = results.get("review") or {}
    current = rev.get("prompt_sha256")
    return q["rating"]["verdicts"] if current and is_rated(q, current, rev.get("reviewer")) else None


def row(m: dict[str, Any], results: dict[str, Any]) -> list[str]:
    x = m.get("measurements")
    if not x:
        return [m["case"], m.get("language", ""), str(m.get("length_min", "")), m.get("status", "-")] + ["-"] * 11
    roles = x["llm"]["by_role"]
    calls = "/".join(str(int(roles.get(r, {}).get("calls", 0))) for r in ("planner", "writer", "critic"))
    rep = x["writer_json_repairs"]
    span = x["class_span"]
    done = x["done_criterion"]
    qs = m.get("questions") or []
    rated = [v for q in qs if (v := verdicts(q, results))]
    allpass = f"{sum(all(v['pass'] for v in r.values()) for r in rated)}/{len(rated)}" if rated else "-"
    if qs and len(rated) < len(qs):
        allpass += f", **{len(qs) - len(rated)} unrated**"
    return [
        m["case"], m.get("language", ""), str(m.get("length_min", "")), m.get("status", "-"),
        f"{x['wall_s']:.0f}" if x["wall_s"] is not None else "-",
        ("yes" if done["met"] else "**no**") if done["applies"] else "n/a",
        f"{x['llm']['total']} ({calls})", f"{x['plan_source']}" + (f" ({x['fallback']})" if x["fallback"] else ""),
        f"{x['invalid_outputs']['planner']}/{x['invalid_outputs']['writer']}",
        f"{rep['repaired']}/{rep['replies']}" if rep["measured"] else "-",
        f"{x['rewrites']['after_validate']}/{x['rewrites']['after_critic']}",
        " ".join(c["summary"] for c in x["critic"]) or "-",
        str(len(x["warnings"])),
        f"{clock(span['start_s'])}-{clock(span['end_s'])} of {clock(span['class_s'])} ({span['fraction']:.0%})"
        if span and span["start_s"] is not None else "-",
        allpass,
    ]


HEAD = ["recording", "lang", "min", "status", "draft s", "≤600 s", "LLM calls (p/w/c)", "plan", "invalid p/w",
        "JSON repairs", "rewrites v/c", "critic", "warnings", "cited span", "all criteria pass"]


def table(head: list[str], rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(map(cell, r)) + " |"
                                                                        for r in rows]


def criteria_of(results: dict[str, Any]) -> list[str]:
    """The criteria the counted ratings carry: CRITERIA, or those of the rubric an older run was rated with."""
    seen = [c for m in results["missions"] for q in m.get("questions") or [] for c in verdicts(q, results) or {}]
    return list(dict.fromkeys(seen)) or list(CRITERIA)


def pass_rates(results: dict[str, Any]) -> dict[str, tuple[int, int]]:
    out = {c: (0, 0) for c in criteria_of(results)}
    for m in results["missions"]:
        for q in m.get("questions") or []:
            for c, v in (verdicts(q, results) or {}).items():
                p, n = out[c]
                out[c] = (p + bool(v["pass"]), n + 1)
    return out


def under_test(results: dict[str, Any]) -> list[str]:
    u = results.get("under_test") or {}

    def code(x: dict[str, Any]) -> str:
        if not x:
            return "-"
        commit = (x.get("commit") or "?")[:10]
        dirty = ", uncommitted changes" if x.get("dirty") else ""
        return f"`{commit}` ({x.get('kind')}{dirty})"

    rev = results.get("review") or {}
    audit = results.get("audit") or {}
    return [
        f"- Platform: {results.get('platform')}; started {results.get('started_at')}, "
        f"finished {results.get('finished_at', '-')}",
        f"- edu-agents: {code(u.get('edu_agents') or {})}, version {(u.get('edu_agents') or {}).get('server_version')}",
        f"- Smart Classroom: {code(u.get('sc') or {})}",
        f"- Model: {', '.join(u.get('models') or []) or '-'}",
        f"- edu-agents data folder new: {results.get('data_root_fresh')}; model calls captured: {results.get('capture')}",
        f"- Reviewer: {', '.join(rev.get('models') or []) or 'not run'}; prompt `{rev.get('prompt_sha256', '-')[:19]}`"
        + (f"; **{len(rev['unrated'])} questions unrated**" if rev.get("unrated") else "")
        + (f"; {ru['calls']} call{'s' * (ru['calls'] != 1)}, {sum(ru[k] for k in USAGE_KEYS[:3])} tokens in ({ru['cache_read_input_tokens']} "
           f"from cache), {ru['output_tokens']} out, ${ru['cost_usd']:.2f}" if (ru := rev.get("usage")) and ru.get("calls")
           else "")
        + (f"; audit seed {audit['seed']}" if audit else ""),
    ]


def audit_section(results: dict[str, Any], folder: Path) -> list[str]:
    audit = results.get("audit")
    if not audit:
        return ["No audit sample: not every question is rated yet (review.py)."]
    by_key = {f"{m['case']}/{q['slot_id']}": (m, q) for m in results["missions"] for q in m.get("questions") or []}
    out = [f"{len(audit['sample'])} of {len(by_key)} questions, drawn with seed {audit['seed']}. Disagreements go "
           f"into `audit.yaml` beside results.json, with `sample: \"{audit_id(results)}\"`.", ""]
    for key in audit["sample"]:
        m, q = by_key[key]
        asked = q.get("requested") or {}
        segs = {s["seg_id"]: s for s in read_json(folder / m["dir"] / "segments.json", [])}
        out += [f"**{key}** ({asked.get('type')}, {asked.get('difficulty')}): {q.get('stem')}"]
        out += [f"  - {o}" for o in q.get("options") or []]
        out += [f"  - key: {q.get('answer')}", "  - cited:"]
        for e in q.get("evidence") or []:
            s = segs.get(e["seg_id"])
            out.append(f"    - {e['seg_id']} [{clock(s['start_s'])}-{clock(s['end_s'])}] {s.get('role', '')}: {s['text']}"
                       if s else f"    - {e['seg_id']} (not found)")
        others = [o.get("stem") for o in m.get("questions") or [] if o is not q]
        out.append("  - other questions: " + " / ".join(map(str, others)))
        for c, v in (verdicts(q, results) or {}).items():
            out.append(f"  - {c}: {'pass' if v['pass'] else '**fail**'}: {v['why']}")
        out.append("")
    out += agreement(audit, audit_id(results), criteria_of(results), folder / "audit.yaml")
    return out


def agreement(audit: dict[str, Any], current: str | None, criteria: list[str], path: Path) -> list[str]:
    if not path.exists():
        return ["Audit: not done yet (no audit.yaml)."]
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        return [f"Audit: **not counted**: audit.yaml is not valid YAML ({str(exc).splitlines()[0]})."]
    if not isinstance(data, dict) or not isinstance(data.get("disagree") or [], list):
        return ["Audit: **not counted**: audit.yaml needs `sample:` and a `disagree:` list."]
    if not isinstance(data.get("sample"), str):
        return [f"Audit: **not counted**: `sample:` must be the quoted id the report prints, as in "
                f"`sample: \"{current}\"` (YAML read `{data.get('sample')}`)."]
    if data["sample"] != current:
        return [f"Audit: **not counted**: audit.yaml is for sample {data.get('sample')}, the sample and verdicts now "
                f"are {current} (the questions were rated again or drawn anew)."]
    sample = set(audit["sample"])
    disagreed, problems = set(), []
    for d in data.get("disagree") or []:
        if not isinstance(d, dict):
            problems.append(f"`{d}` is not an entry with question and criteria")
            continue
        if d.get("question") not in sample:
            problems.append(f"`{d.get('question')}` is not in the sample")
            continue
        for c in d.get("criteria") or []:
            if c in criteria:
                disagreed.add((d["question"], c))
            else:
                problems.append(f"`{c}` is not a criterion ({', '.join(criteria)})")
    total = len(sample) * len(criteria)
    out = [f"Audit: the user agrees with {total - len(disagreed)} of {total} verdicts "
           f"({(total - len(disagreed)) / total:.0%})."]
    return out + [f"- audit.yaml: {p}, not counted" for p in problems]


def report(folder: Path) -> str:
    results = load(folder)
    rates = pass_rates(results)
    lines = [f"# Evaluation run: {results.get('platform')}", "", *under_test(results), "", "## Missions", "",
             *table(HEAD, [row(m, results) for m in results["missions"]]), "",
             "Calls p/w/c: planner, writer, critic. Invalid p/w: planner replies that were not a tool call, writer "
             "replies that gave no item. JSON repairs: writer replies strict parsing rejects / writer replies.", "",
             "## Rubric pass rates", "",
             *table(["criterion", "pass", "rated"], [[c, str(p), str(n)] for c, (p, n) in rates.items()]), "",
             "## Audit sample", "", *audit_section(results, folder)]
    return "\n".join(lines) + "\n"


def compare(a_dir: Path, b_dir: Path) -> str:
    a, b = load(a_dir), load(b_dir)
    head = ["recording", "measure", f"A: {a_dir.name}", f"B: {b_dir.name}"]
    ma, mb = {m["case"]: m for m in a["missions"]}, {m["case"]: m for m in b["missions"]}
    rows = []
    for case in [c for c in ma if c in mb] + [c for c in mb if c not in ma]:
        ra = row(ma[case], a) if case in ma else ["-"] * len(HEAD)
        rb = row(mb[case], b) if case in mb else ["-"] * len(HEAD)
        rows += [[case if i == 3 else "", HEAD[i], ra[i], rb[i]] for i in range(3, len(HEAD))]
    pa, pb = pass_rates(a), pass_rates(b)
    rate = {c: f"{p}/{n}" for c, (p, n) in pa.items()}, {c: f"{p}/{n}" for c, (p, n) in pb.items()}
    ha, hb = ((x.get("review") or {}).get("prompt_sha256") for x in (a, b))
    note = [] if ha == hb else [f"The runs were rated with different reviewer prompts (A `{str(ha)[:19]}`, B "
                                f"`{str(hb)[:19]}`): their pass rates do not compare. review.py rates a run again "
                                "with the current prompt.", ""]
    lines = [f"# Comparison: {a_dir.name} vs {b_dir.name}", "", "A:", *under_test(a), "", "B:", *under_test(b), "",
             "## Missions", "", *table(head, rows), "", "## Rubric pass rates", "", *note,
             *table(["criterion", "A", "B"], [[c, rate[0].get(c, "-"), rate[1].get(c, "-")]
                                              for c in dict.fromkeys([*pa, *pb])])]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results", nargs="+", help="one results folder, or two to compare")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if len(a.results) > 2:
        sys.exit("one or two results folders")
    folders = [Path(x) for x in a.results]
    text = report(folders[0]) if len(folders) == 1 else compare(*folders)
    out = Path(a.out) if a.out else folders[0] / ("report.md" if len(folders) == 1 else "compare.md")
    out.write_text(text, encoding="utf-8")
    print("wrote", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
