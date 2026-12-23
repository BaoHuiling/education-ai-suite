# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Process the recordings of the data set through Smart Classroom and record the session ids in dataset.yaml.

usage: python eval/process.py --platform windows|ptl|linux --data-root <folder> --language zh|en
                              [--only id,id] [--sc-url URL] [--audio-dir <folder>]

Once per platform. SC transcribes with its ``app.language``, so start SC with ``app.language: zh`` for the zh
recordings and with ``en`` for the en ones, and give the same ``--language``. Each recording goes through SC's
``POST /api/v1/sessions/process`` (the stages the sessions need: transcript, summary, mind map, topics). SC takes
audio only, so a video's audio track is extracted first with ffmpeg into ``--audio-dir``.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from common import PLATFORMS, call, load_dataset, set_session_id

STAGES = ["transcribe", "summarize", "mindmap", "segmentation"]
AUDIO = (".wav", ".mp3", ".m4a")
TERMINAL = ("completed", "failed", "cancelled")


def main(argv: list[str] | None = None) -> int:
    a = parse_args(argv)
    cases = [c for c in load_dataset() if c["language"] == a.language and (not a.only or c["id"] in a.only)]
    if not cases:
        sys.exit(f"no {a.language} recordings selected")
    failed = []
    for case in cases:
        sid = process(case, a)
        if sid:
            set_session_id(case["id"], a.platform, sid)
            print(f"   {case['id']}: sc_session.{a.platform} = {sid}", flush=True)
        else:
            failed.append(case["id"])
    return 1 if failed else 0


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--platform", required=True, choices=PLATFORMS)
    p.add_argument("--data-root", required=True, help="folder the manifest's paths are relative to")
    p.add_argument("--language", required=True, choices=("zh", "en"), help="SC's app.language right now")
    p.add_argument("--only", type=lambda s: [x for x in s.split(",") if x], default=None)
    p.add_argument("--sc-url", default="http://127.0.0.1:8000")
    p.add_argument("--audio-dir", default=str(Path(tempfile.gettempdir()) / "edu-agents-eval-audio"))
    p.add_argument("--poll-s", type=float, default=10)
    return p.parse_args(argv)


def audio_of(path: Path, audio_dir: Path) -> Path:
    if path.suffix.lower() in AUDIO:
        return path
    out = audio_dir / (path.stem + ".wav")
    if not out.exists():
        ffmpeg = shutil.which("ffmpeg") or sys.exit("ffmpeg is needed to take the audio out of " + str(path))
        audio_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
                        str(out)], check=True)
    return out


def process(case: dict[str, Any], a: argparse.Namespace) -> str | None:
    src = Path(a.data_root) / case["path"]
    if not src.is_file():
        sys.exit(f"{case['id']}: {src} not found")
    audio = audio_of(src, Path(a.audio_dir)).resolve()
    print(f"== {case['id']}: {audio}", flush=True)
    started = call(a.sc_url, "POST", "/api/v1/sessions/process", {"stages": STAGES, "audio_path": str(audio)})
    sid = started["session_id"]
    t0, last = time.monotonic(), ""
    while True:
        st = call(a.sc_url, "GET", f"/api/v1/sessions/{sid}/status")
        line = f"{st['state']} " + " ".join(f"{k}={v}" for k, v in (st.get("stages") or {}).items() if v != "skipped")
        if line != last:
            print(f"   {time.monotonic() - t0:6.0f}s {line}", flush=True)
            last = line
        if st["state"] in TERMINAL:
            break
        time.sleep(a.poll_s)
    if st["state"] != "completed":
        print(f"   {case['id']}: session {sid} {st['state']}: {st.get('error')}", flush=True)
        return None
    text = call(a.sc_url, "GET", f"/api/v1/sessions/{sid}/artifacts/transcribe?timestamps=true").get("content", "")
    found = transcript_language(text)
    if found != case["language"]:
        print(f"   {case['id']}: the transcript reads as {found}, the recording is {case['language']}: "
              f"SC's app.language is wrong; session {sid} not recorded", flush=True)
        return None
    return sid


def transcript_language(text: str) -> str:
    """zh or en, by the share of CJK characters (as edu-agents' sc.session extractor decides)."""
    body = "".join(re.sub(r"^\[[^\]]*\]\s*[^:：]{0,24}[:：]?", "", line) for line in text.splitlines())
    cjk = len(re.findall(r"[一-鿿]", body))
    return "zh" if body and cjk / len(body) > 0.2 else "en"


if __name__ == "__main__":
    sys.exit(main())
