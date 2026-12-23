# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Turn a saved mission folder (run.py's ``missions/<id>``) into a test fixture without class content.

usage: python eval/tests/make_fixture.py <results folder>/missions/<id> eval/tests/fixtures/<name>

Questions, segment text, prompts and replies become placeholders; ids, times, counts, event codes and the shape
of each model reply stay, including broken JSON (a reply that needed json-repair still does). Free text that is
not Chinese is only replaced in the fields known to hold class content; test_fixtures.py fails on any string that
is not a placeholder, a short token or one of edu-agents' templates.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

CJK = re.compile(r"[一-鿿]")
CONTENT_KEYS = {"stem", "options", "explanation", "knowledge_point", "intent", "notes", "text", "title", "raw",
                "summary_text", "reference_answer", "note"}
KEEP_LOGS = re.compile(r"^(planner fallback: \S+|planner: control tool .*|plan invalid: .*)$")
QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"(\s*:)?')
TOKEN = re.compile(r"[A-Za-z0-9_.,\-]{1,16}")
MARKERS = ("EVIDENCE:", "SPEC:", "ITEMS:")
SLOT = re.compile(r"^q\d+: ")


def scrub(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {k: scrub(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, key) for v in value]
    if not isinstance(value, str):
        return value
    if key in CONTENT_KEYS or key == "answer" and not TOKEN.fullmatch(value):
        return f"{key} placeholder" if value else value
    if CJK.search(value):
        slot = SLOT.match(value)
        return (slot.group(0) if slot else "") + "placeholder"
    return value


def scrub_json_text(text: str) -> str:
    """Values in JSON-like text become placeholders; keys, short tokens and the punctuation stay as they were."""
    def repl(m: re.Match[str]) -> str:
        if m.group(2) or TOKEN.fullmatch(m.group(1)):
            return m.group(0)
        return '"placeholder"'
    return CJK.sub("x", QUOTED.sub(repl, text))


def scrub_capture(c: dict[str, Any]) -> dict[str, Any]:
    req = c.get("request") if isinstance(c.get("request"), dict) else {}
    out_req = {k: v for k, v in req.items() if k not in ("messages", "tools")}
    if req.get("tools"):
        out_req["tools"] = [{"type": "function", "function": {"name": t.get("function", {}).get("name")}}
                            for t in req["tools"]]
    out_req["messages"] = [{"role": m.get("role"),
                            "content": " ".join([x for x in MARKERS if x in str(m.get("content", ""))]
                                                + ["placeholder"])} for m in req.get("messages", [])]
    resp = c.get("response")
    if isinstance(resp, dict):
        resp = json.loads(json.dumps(resp))
        for ch in resp.get("choices") or []:
            msg = ch.get("message") or {}
            if isinstance(msg.get("content"), str):
                msg["content"] = scrub_json_text(msg["content"])
            for call in msg.get("tool_calls") or []:
                fn = call.get("function") or {}
                if isinstance(fn.get("arguments"), str):
                    fn["arguments"] = scrub_json_text(fn["arguments"])
    elif isinstance(resp, str):
        resp = scrub_json_text(resp)
    return {**{k: v for k, v in c.items() if k not in ("request", "response")}, "request": out_req, "response": resp}


def scrub_events(ev: Any) -> Any:
    events = ev.get("events", ev) if isinstance(ev, dict) else ev
    for e in events:
        d = e["data"]
        if e["type"] == "log" and not KEEP_LOGS.match(d.get("message", "")):
            d["message"] = "log placeholder"
        e["data"] = scrub(d)
    return {"events": events}


def main(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for f in ("case.json", "mission.json", "mission-final.json", "artifact.json", "session.json", "client.json"):
        if (src / f).exists():
            value = scrub(json.loads((src / f).read_text(encoding="utf-8")))
            if f == "case.json":
                value.update(path="placeholder.wav", subject="placeholder")
            write(dst / f, value)
    if (src / "events.json").exists():
        write(dst / "events.json", scrub_events(json.loads((src / "events.json").read_text(encoding="utf-8"))))
    if (src / "segments.json").exists():
        segs = json.loads((src / "segments.json").read_text(encoding="utf-8"))
        write(dst / "segments.json", [{**s, "text": f"segment {s['seg_id']} placeholder"} for s in segs])
    for c in sorted((src / "captures").glob("*.json")) if (src / "captures").is_dir() else []:
        write(dst / "captures" / c.name, scrub_capture(json.loads(c.read_text(encoding="utf-8"))))


def write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
