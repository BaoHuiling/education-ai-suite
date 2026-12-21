# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""``sc_http`` against a fake SC sessions API that behaves like SC's (Windows ``api/v1/endpoints/sessions.py``)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest

from edu_agents.errors import ImportFailed
from edu_agents.sources import ScHttp, ScLocalDir
from edu_agents.testing import DryRun

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "sc_sessions"
SID = "demo-math-7"
# stage -> (kind, file under the session dir), as SC's _STAGE_ARTIFACTS; transcribe also has the timestamped file
STAGES = {"transcribe": ("transcript", "raw/transcription.txt"), "summarize": ("markdown", "result/summary.md"),
          "mindmap": ("mindmap", "result/mindmap.mmd"), "va": ("stats", "raw/va/class_statistics.json"),
          "segmentation": ("topics", "result/topics.json")}


def fake_sc(root: Path, *, timestamps: bool = True, state: str = "completed", limit: int = 2 * 1024 * 1024) -> Any:
    """SC reads artifacts in text mode (CRLF -> LF) and cuts them at ``limit`` characters."""

    def handler(req: httpx.Request) -> httpx.Response:
        parts = req.url.path.strip("/").split("/")          # api v1 sessions [id] [artifacts|status] [stage]
        if parts[:3] != ["api", "v1", "sessions"]:
            return httpx.Response(404)
        if len(parts) == 3:
            return httpx.Response(200, json={"total": 1, "sessions": [{
                "session_id": SID, "state": state, "started_at": "2026-12-01T01:00:00+00:00",
                "stages": {"transcribe": "done", "summarize": "done", "va": "skipped"}}]})
        sid, d = parts[3], root / parts[3]
        if not d.is_dir():
            return httpx.Response(404, json={"detail": "session not found"})
        if parts[4:] == ["status"]:
            return httpx.Response(200, json={"session_id": sid, "state": state})
        listed = {st: (k, d / f) for st, (k, f) in STAGES.items() if (d / f).is_file()}
        if parts[4:] == ["artifacts"]:
            return httpx.Response(200, json={"session_id": sid, "artifacts": [
                {"stage": st, "kind": k, "filename": p.name, "size_bytes": p.stat().st_size} for st, (k, p) in listed.items()]})
        stage = parts[5]
        if stage not in listed:
            return httpx.Response(404, json={"detail": "no output"})
        kind, path = listed[stage]
        if timestamps and req.url.params.get("timestamps") == "true":   # an older SC ignores the parameter
            if stage != "transcribe":
                return httpx.Response(404, json={"detail": "no timestamped output"})
            path = d / "raw" / "transcription_ts.txt"
            if not path.is_file():
                return httpx.Response(404, json={"detail": "no output"})
        with open(path, encoding="utf-8", errors="replace") as f:
            content = f.read(limit + 1)
        return httpx.Response(200, json={"session_id": sid, "stage": stage, "kind": kind, "filename": path.name,
                                         "size_bytes": path.stat().st_size, "content": content[:limit],
                                         "truncated": len(content) > limit})
    return httpx.MockTransport(handler)


@pytest.fixture
def sc_dir(tmp_path: Path) -> Path:
    """The fixture session with Windows line endings and a plain transcript, as SC writes them."""
    root = tmp_path / "sessions"
    shutil.copytree(FIXTURES / SID, root / SID)
    for f in (root / SID).rglob("*"):
        if f.is_file():
            f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    ts = (root / SID / "raw" / "transcription_ts.txt").read_text(encoding="utf-8")
    (root / SID / "raw" / "transcription.txt").write_text(
        "\n".join(line.split("] ", 1)[-1] for line in ts.splitlines()), encoding="utf-8")
    return root


def _importer(dry: DryRun, *sources: Any) -> Any:
    imp = dry.services.importer
    imp.sources = {s.name: s for s in sources}
    return imp


def test_lists_and_describes_sessions(sc_dir: Path) -> None:
    src = ScHttp("sc_http", "http://sc:8000", transport=fake_sc(sc_dir))
    assert src.health() is None
    [ref] = src.list_sessions()
    assert (ref.session_id, ref.state, ref.stages) == (SID, "completed", ["summarize", "transcribe"])
    m = src.describe(SID)
    assert m.state == "finalized" and {"transcript_ts", "transcript", "summary", "topics"} <= set(m.roles)


def test_local_dir_lists_only_session_folders(sc_dir: Path) -> None:
    """SC's ``audio/`` folder of uploaded recordings sits next to the sessions on both platforms."""
    (sc_dir / "audio").mkdir()
    (sc_dir / "audio" / "lesson.wav").write_bytes(b"RIFF")
    local = ScLocalDir("sc_local_dir", sc_dir, "http://sc:8000")
    assert [r.session_id for r in local.list_sessions()] == [SID]


def test_both_sources_give_the_same_version(sc_dir: Path) -> None:
    with DryRun() as dry:
        local = ScLocalDir("sc_local_dir", sc_dir, "http://sc:8000")
        http = ScHttp("sc_http", "http://sc:8000", transport=fake_sc(sc_dir))
        imp = _importer(dry, local, http)
        a = imp.import_session(SID, "sc_local_dir")
        b = imp.import_session(SID, "sc_http")
        assert (b.id, b.version, b.content_sha256) == (a.id, a.version, a.content_sha256)
        segs = dry.services.store.read_derived(b.ref(), "segments")
        assert segs[0]["seg_id"] == "s0001" and segs[0]["end_s"] > segs[0]["start_s"]
        assert "\r" not in dry.services.store.read_file(b.ref(), "transcript_ts").decode("utf-8")


def test_an_sc_without_the_timestamped_transcript_says_why(sc_dir: Path) -> None:
    with DryRun() as dry:
        imp = _importer(dry, ScHttp("sc_http", "http://sc:8000", transport=fake_sc(sc_dir, timestamps=False)))
        with pytest.raises(ImportFailed, match="does not serve the timestamped transcript"):
            imp.import_session(SID)


def test_a_running_session_is_not_imported(sc_dir: Path) -> None:
    src = ScHttp("sc_http", "http://sc:8000", transport=fake_sc(sc_dir, state="running"))
    m = src.describe(SID)
    assert m.state == "incomplete" and "still being processed" in (m.reason or "")


def test_a_cut_transcript_is_refused(sc_dir: Path) -> None:
    with DryRun() as dry:
        imp = _importer(dry, ScHttp("sc_http", "http://sc:8000", transport=fake_sc(sc_dir, limit=100)))
        with pytest.raises(ImportFailed, match="cut the transcript_ts file short"):
            imp.import_session(SID)


def test_unknown_session_and_unreachable_sc() -> None:
    src = ScHttp("sc_http", "http://sc:8000", transport=fake_sc(Path("missing")))
    with pytest.raises(ImportFailed, match="session not found"):
        src.describe("20261201-000000-abcd")
    with pytest.raises(ImportFailed, match="invalid session id"):
        src.describe("../etc")

    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=req)
    dead = ScHttp("sc_http", "http://sc:8000", transport=httpx.MockTransport(down))
    assert "not reachable" in (dead.health() or "")


def test_settings_select_sc_http(tmp_path: Path) -> None:
    from edu_agents.config import Settings
    cfg = tmp_path / "c.yaml"
    cfg.write_text(json.dumps({"session_sources": [{"kind": "sc_http", "sc_url": "http://10.0.0.5:8000"},
                                                   {"kind": "sc_local_dir", "root": "sessions"}]}), encoding="utf-8")
    s = Settings.load(cfg, data_root=tmp_path / "data")
    assert [(x.kind, x.name) for x in s.session_sources] == [("sc_http", "sc_http"), ("sc_local_dir", "sc_local_dir")]
