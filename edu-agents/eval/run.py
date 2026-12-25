# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Run the evaluation set through a running edu-agents and write one results file (M2-plan §4.2).

usage: python eval/run.py --platform windows|ptl|linux --out <new folder> [--only id,id] [--api URL]
                          [--sc-url URL] [--capture-port 8002 | --no-capture] [--timeout-s 1800]

Starts no service: SC and edu-agents must be running, edu-agents with ``eval/edu-agents.yaml`` so that its model
calls pass through the capture proxy this script runs on ``--capture-port``. One homework mission per recording
of ``dataset.yaml`` that has an SC session on the platform, one after another: follow it to the draft, approve,
export. Per mission, ``missions/<id>/`` keeps the request, mission, events, draft, cited class segments, export
and model calls; ``results.json`` has what was under test and the measurements.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from capture import CaptureProxy
from common import (
    EVAL_DIR,
    PLATFORMS,
    REPO_ROOT,
    HttpError,
    call,
    load_dataset,
    read_json,
    source_info,
    write_json,
)
from measure import measure, questions

ACTIVE = ("queued", "running")
POLL_S = 2.0
MODEL = "Qwen3.5-9B"          # the only model M2 validates (M2-plan decision 5)


def main(argv: list[str] | None = None) -> int:
    a = parse_args(argv)
    out = Path(a.out).resolve()
    if out.is_relative_to(REPO_ROOT):
        sys.exit(f"{out} is inside the repository; results hold class content, give a folder outside it")
    if (out / "results.json").exists():
        sys.exit(f"{out} already has results.json; give a new folder")
    cases = [c for c in load_dataset() if not a.only or c["id"] in a.only]
    missing = [c["id"] for c in cases if not (c.get("sc_session") or {}).get(a.platform)]
    if missing:
        sys.exit(f"no SC session on {a.platform} for {', '.join(missing)}: run eval/process.py first, or --only")
    api = a.api.rstrip("/") + "/api/v1"
    ea_dir = Path(a.edu_agents_dir).resolve()
    sc_dir = Path(a.sc_dir).resolve() if a.sc_dir else ea_dir.parent / "smart-classroom" / a.platform_dir

    proxy = None
    if not a.no_capture:
        proxy = CaptureProxy(a.capture_port, a.sc_url, out / "captures-unassigned")
        proxy.start()
    try:
        health = wait_ready(api, a.ready_timeout_s)
        results: dict[str, Any] = {
            "platform": a.platform,
            "started_at": now(),
            "harness": source_info(EVAL_DIR),
            "under_test": {
                "edu_agents": {**source_info(ea_dir, ignore=("eval",)), "server_version": health.get("version")},
                "sc": {**source_info(sc_dir), "health": sc_health(a.sc_url)},
                "llm": (health.get("providers") or {}).get("default"),
            },
            "data_root_fresh": data_root_fresh(api),
            "capture": proxy is not None,
            "missions": [],
        }
        for key in ("edu_agents", "sc"):
            u = results["under_test"][key]
            print(f"{key} code recorded from {u['dir']}: {u.get('kind')} {u.get('commit', '')[:10]}"
                  + (" (uncommitted changes)" if u.get("dirty") else ""), flush=True)
        if not results["data_root_fresh"]:
            print("note: edu-agents' data folder has missions or drafts from before; start it with a new --data-root "
                  "to keep runs apart.", flush=True)
        write_json(out / "results.json", results)
        for case in cases:
            results["missions"].append(run_case(api, case, a, out, proxy))
            write_json(out / "results.json", results)
        models = sorted({m for x in results["missions"] for m in x.get("models", [])})
        results["under_test"]["models"] = models
        if not models:
            print("warning: no model call was recorded in any mission", flush=True)
        elif any(MODEL not in m for m in models):
            print(f"warning: model under test is {models}, M2 validates {MODEL} only", flush=True)
        results["finished_at"] = now()
        write_json(out / "results.json", results)
    finally:
        if proxy is not None:
            proxy.stop()
    print_summary(results)
    return 0


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--platform", required=True, choices=PLATFORMS)
    p.add_argument("--out", required=True, help="new folder for the results (outside the repo: class content)")
    p.add_argument("--only", type=lambda s: [x for x in s.split(",") if x], default=None, help="recording ids")
    p.add_argument("--api", default="http://127.0.0.1:8100", help="edu-agents")
    p.add_argument("--sc-url", default="http://127.0.0.1:8000", help="Smart Classroom (model and health)")
    p.add_argument("--capture-port", type=int, default=8002)
    p.add_argument("--no-capture", action="store_true",
                   help="no proxy: edu-agents must then send its model calls to SC itself; no JSON repair count")
    p.add_argument("--timeout-s", type=float, default=1800, help="per mission, until the draft")
    p.add_argument("--ready-timeout-s", type=float, default=180)
    p.add_argument("--edu-agents-dir", default=str(EVAL_DIR.parent), help="the edu-agents code that runs")
    p.add_argument("--sc-dir", default=None, help="the SC code that runs (default: the sibling checkout)")
    a = p.parse_args(argv)
    a.platform_dir = "Linux" if a.platform == "linux" else "Windows"
    return a


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def wait_ready(api: str, timeout_s: float) -> dict[str, Any]:
    """edu-agents' health once the homework agent is available (its model calls reach SC through the proxy)."""
    deadline = time.monotonic() + timeout_s
    health: dict[str, Any] = {}
    while time.monotonic() < deadline:
        try:
            health = call(api, "GET", "/health", timeout=30)
            if (health.get("agents") or {}).get("homework") == "ok":
                return health
        except (HttpError, OSError):
            pass
        time.sleep(3)
    sys.exit(f"edu-agents at {api} is not ready: {health or 'no answer'}")


def sc_health(sc_url: str) -> Any:
    try:
        return call(sc_url, "GET", "/health", timeout=15)
    except (HttpError, OSError) as exc:
        return {"error": str(exc)[:200]}


def data_root_fresh(api: str) -> bool:
    missions = call(api, "GET", "/missions?limit=1")["items"]
    drafts = call(api, "GET", "/materials?type=core.assessment&limit=1")["items"]
    return not missions and not drafts


def run_case(api: str, case: dict[str, Any], a: argparse.Namespace, out: Path,
             proxy: CaptureProxy | None) -> dict[str, Any]:
    sid = case["sc_session"][a.platform]
    mdir = out / "missions" / case["id"]
    body = {"agent": "homework", "locale": case["mission"]["locale"],
            "inputs": {"session": {"sc_session_id": sid}}, "params": case["mission"].get("params") or {}}
    write_json(mdir / "case.json", {**{k: v for k, v in case.items() if k != "sc_session"},
                                    "platform": a.platform, "sc_session_id": sid, "request": body})
    entry: dict[str, Any] = {"case": case["id"], "language": case["language"], "length_min": case["length_min"],
                             "sc_session_id": sid, "dir": f"missions/{case['id']}"}
    if proxy is not None:
        proxy.record_into(mdir / "captures")
    print(f"== {case['id']} (SC session {sid})", flush=True)
    t0 = time.monotonic()
    client: dict[str, Any] = {"posted_at": now()}
    try:
        m = call(api, "POST", "/missions", body)
        entry["mission_id"] = mid = m["id"]
        m = follow(api, mid, t0, a.timeout_s)
        client["stopped_after_s"] = round(time.monotonic() - t0, 1)
        write_json(mdir / "mission.json", m)
        itr = m.get("interrupt") or {}
        if m["status"] == "waiting" and itr.get("kind") == "output_review":
            save_draft(api, m, mdir)
            final, entry["exported"], export_error = approve_and_export(api, m, mdir)
            if export_error:
                entry["export_error"] = export_error
            write_json(mdir / "mission-final.json", final)
            entry["status"] = final["status"]
        else:
            entry["status"] = m["status"]
            entry["outcome"] = m.get("outcome")
            if m["status"] in ACTIVE or m["status"] == "waiting":
                entry["stopped_at"] = itr.get("kind") or "timeout"
                call(api, "POST", f"/missions/{mid}/cancel")
    except (HttpError, OSError, KeyError, TypeError) as exc:      # one mission's failure must not end the batch
        entry["status"] = "harness_error"
        entry["error"] = str(exc)[:500]
        print("   error:", entry["error"], flush=True)
        if "mission_id" in entry:      # a mission left running would share SC's model with the next one
            try:
                call(api, "POST", f"/missions/{entry['mission_id']}/cancel")
            except (HttpError, OSError):
                pass
    finally:
        if proxy is not None:
            proxy.record_into(None)
        write_json(mdir / "client.json", client)
        if "mission_id" in entry:
            try:
                write_json(mdir / "events.json", all_events(api, entry["mission_id"]))
            except (HttpError, OSError) as exc:
                entry.setdefault("error", f"events not saved: {exc}"[:500])
    if "mission_id" in entry:
        entry["measurements"] = measure(mdir)
        entry["questions"] = questions(mdir)
        events = read_json(mdir / "events.json", {"events": []})["events"]
        entry["models"] = sorted({e["data"].get("model") for e in events if e["type"] == "llm.call"} - {None})
    return entry


def follow(api: str, mid: str, t0: float, timeout_s: float) -> dict[str, Any]:
    last = ""
    while True:
        m = get_retrying(api, f"/missions/{mid}")
        b = m["budget"]
        line = f"{m['status']} {m['phase']} llm {b['llm_calls']['used']}/{b['llm_calls']['limit']}"
        if line != last:
            print(f"   {time.monotonic() - t0:6.0f}s {line}", flush=True)
            last = line
        if m["status"] not in ACTIVE or time.monotonic() - t0 > timeout_s:
            return m
        time.sleep(POLL_S)


def get_retrying(api: str, path: str, tries: int = 3) -> Any:
    for i in range(tries):
        try:
            return call(api, "GET", path)
        except (HttpError, OSError) as exc:
            if i == tries - 1 or (isinstance(exc, HttpError) and exc.status < 500):
                raise
            time.sleep(2)


def save_draft(api: str, m: dict[str, Any], mdir: Path) -> None:
    art = m["interrupt"]["artifact"]
    write_json(mdir / "artifact.json", call(api, "GET", f"/artifacts/{art['artifact_id']}/versions/{art['version']}"))
    session = m["inputs"]["session"][0]
    mat = call(api, "GET", f"/materials/{session['material_id']}/versions/{session['version']}")
    write_json(mdir / "session.json", {k: v for k, v in mat.items() if k in ("id", "version", "title", "fields")})
    segments = call(api, "GET", f"/blobs/{mat['derived']['segments']}", raw=True)
    (mdir / "segments.json").write_bytes(segments)


def approve_and_export(api: str, m: dict[str, Any], mdir: Path) -> tuple[dict[str, Any], bool, str | None]:
    """Approve the draft and save its Markdown export; the final mission, whether the export was saved and why not.

    Only the approval can raise: once approved, the mission is done, and a failed export is recorded, not cancelled.
    """
    itr = m["interrupt"]
    art = itr["artifact"]
    call(api, "POST", f"/missions/{m['id']}/resume",
         {"interrupt_id": itr["id"], "action": "approve", "artifact_version": art["version"]})
    error = None
    try:
        for _ in range(60):
            m = get_retrying(api, f"/missions/{m['id']}")
            if m["status"] not in (*ACTIVE, "waiting"):
                break
            time.sleep(1)
        exp = call(api, "POST", f"/artifacts/{art['artifact_id']}/exports", {"format": "md", "version": art["version"]})
        for _ in range(30):
            try:
                (mdir / "export.md").write_bytes(call(api, "GET", f"/exports/{exp['export_id']}/file", raw=True))
                break
            except HttpError as exc:
                if exc.status not in (404, 409):
                    raise
                time.sleep(1)
        else:
            error = "export not ready after 30 s"
    except (HttpError, OSError, KeyError, TypeError) as exc:
        error = f"export failed: {exc}"[:500]
    print(f"   {m['status']}, " + (error or "exported"), flush=True)
    return m, error is None, error


def all_events(api: str, mid: str) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    after = 0
    while True:
        page = call(api, "GET", f"/missions/{mid}/events?after={after}")
        events += page["events"]
        if not page["events"]:
            return {"events": events}
        after = page["next_after"]


def print_summary(results: dict[str, Any]) -> None:
    for m in results["missions"]:
        x = m.get("measurements")
        if not x:
            print(f"{m['case']}: {m.get('status')} {m.get('error', '')}")
            continue
        wall = f"{x['wall_s']:.0f}s" if x["wall_s"] is not None else "-"
        print(f"{m['case']}: {m['status']}, draft {x['draft']}, wall {wall}, llm {x['llm']['total']}, "
              f"plan {x['plan_source']}, warnings {len(x['warnings'])}")


if __name__ == "__main__":
    sys.exit(main())
