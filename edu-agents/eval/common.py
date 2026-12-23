# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Shared helpers of the evaluation harness: the data set manifest, HTTP calls, JSON files, source info."""

from __future__ import annotations

import json
import re
import subprocess
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

EVAL_DIR = Path(__file__).resolve().parent
DATASET = EVAL_DIR / "dataset.yaml"
REPO_ROOT = EVAL_DIR.parents[1]
PLATFORMS = ("windows", "ptl", "linux")
# SC and edu-agents run on this machine; a system proxy must not see these calls.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class HttpError(RuntimeError):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} from {url}: {body[:300]}")
        self.status = status
        self.body = body


def call(base: str, method: str, path: str, body: Any = None, *, raw: bool = False, timeout: float = 60) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with OPENER.open(req, timeout=timeout) as r:
            out = r.read()
    except urllib.error.HTTPError as exc:
        raise HttpError(exc.code, exc.read().decode("utf-8", "replace"), req.full_url) from None
    if raw:
        return out
    text = out.decode("utf-8")
    return json.loads(text) if text.strip() else None


def load_dataset(path: Path = DATASET) -> list[dict[str, Any]]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["recordings"]


def set_session_id(case_id: str, platform: str, session_id: str, path: Path = DATASET) -> None:
    """Write one SC session id into the manifest, keeping its comments and layout."""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    in_case, in_sessions = False, False
    for i, line in enumerate(lines):
        m = re.match(r"\s*- id:\s*(\S+)", line)
        if m:
            in_case, in_sessions = m.group(1) == case_id, False
            continue
        if in_case and re.match(r"\s*sc_session:\s*$", line):
            in_sessions = True
            continue
        if in_case and in_sessions and re.match(rf"\s*{platform}:", line):
            indent = line[: len(line) - len(line.lstrip())]
            lines[i] = f"{indent}{platform}: {session_id}\n"
            path.write_text("".join(lines), encoding="utf-8")
            return
    raise KeyError(f"no sc_session.{platform} line for {case_id} in {path}")


def read_json(path: Path, default: Any = None) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")


def ts(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def source_info(folder: Path, ignore: tuple[str, ...] = ()) -> dict[str, Any]:
    """Which code a folder holds: a copy with a ``.source-commit`` file, or a git checkout (commit, and whether
    files outside ``ignore`` have uncommitted changes)."""
    info: dict[str, Any] = {"dir": str(folder)}
    if not folder.is_dir():
        return {**info, "kind": "missing"}
    marker = folder / ".source-commit"
    if marker.is_file():
        return {**info, "kind": "copy", "commit": marker.read_text(encoding="utf-8").strip(), "dirty": None}
    try:
        commit = _git(folder, "rev-parse", "HEAD")
        dirty = bool(_git(folder, "status", "--porcelain", "--", ".", *(f":(exclude){p}" for p in ignore)))
        return {**info, "kind": "git", "commit": commit, "dirty": dirty,
                "branch": _git(folder, "rev-parse", "--abbrev-ref", "HEAD")}
    except (OSError, subprocess.CalledProcessError):
        return {**info, "kind": "unknown"}


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=True,
                          timeout=30).stdout.strip()
