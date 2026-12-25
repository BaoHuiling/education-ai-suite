# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""run.py's mission flow against a fake edu-agents API, the manifest, process.py's language check, the proxy."""

import argparse
import http.server
import json
import shutil
import threading
import urllib.request
from pathlib import Path

import common
import process
import pytest
import run
from capture import CaptureProxy

EVAL = Path(__file__).resolve().parents[1]
SRC = EVAL / "tests" / "fixtures" / "ptl-run46"


class FakeApi:
    """Serves the saved run: running once, then the draft; approve, export, events."""

    def __init__(self) -> None:
        self.mission = json.loads((SRC / "mission.json").read_text(encoding="utf-8"))
        self.artifact = json.loads((SRC / "artifact.json").read_text(encoding="utf-8"))
        self.events = json.loads((SRC / "events.json").read_text(encoding="utf-8"))["events"]
        self.calls: list[tuple[str, str, object]] = []
        self.polls = 0
        self.approved = False
        self.cancelled = False

    def __call__(self, base: str, method: str, path: str, body: object = None, *, raw: bool = False,
                 timeout: float = 60) -> object:
        self.calls.append((method, path, body))
        mid, art = self.mission["id"], self.mission["interrupt"]["artifact"]
        if (method, path) == ("POST", "/missions"):
            return {**self.mission, "status": "queued"}
        if (method, path) == ("GET", f"/missions/{mid}"):
            self.polls += 1
            if self.approved:
                return {**self.mission, "status": "done", "interrupt": None}
            return self.mission if self.polls > 1 else {**self.mission, "status": "running", "interrupt": None}
        if (method, path) == ("GET", f"/artifacts/{art['artifact_id']}/versions/{art['version']}"):
            return self.artifact
        if method == "GET" and path.startswith("/materials/"):
            return {"id": "mat_1", "version": 1, "title": "t", "fields": {"duration_s": 275.0},
                    "derived": {"segments": "sha256:abc"}}
        if (method, path) == ("GET", "/blobs/sha256:abc"):
            return (SRC / "segments.json").read_bytes()
        if (method, path) == ("POST", f"/missions/{mid}/cancel"):
            self.cancelled = True
            return {**self.mission, "status": "cancelled"}
        if (method, path) == ("POST", f"/missions/{mid}/resume"):
            self.approved = True
            return self.mission
        if (method, path) == ("POST", f"/artifacts/{art['artifact_id']}/exports"):
            return {"export_id": "exp_1", "status": "done"}
        if (method, path) == ("GET", "/exports/exp_1/file"):
            return b"# export"
        if method == "GET" and path.startswith(f"/missions/{mid}/events?after="):
            after = int(path.rsplit("=", 1)[1])
            page = [e for e in self.events if e["seq"] > after]
            return {"events": page, "next_after": page[-1]["seq"] if page else after}
        raise AssertionError(f"unexpected call {method} {path}")


def args(tmp_path: Path) -> argparse.Namespace:
    return run.parse_args(["--platform", "ptl", "--out", str(tmp_path / "out"), "--no-capture"])


def test_run_case_follows_approves_exports_and_measures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi()
    monkeypatch.setattr(run, "call", api)
    monkeypatch.setattr(run, "POLL_S", 0)
    case = {"id": "ptl-run46", "path": "x.wav", "language": "zh", "subject": "s", "length_min": 70,
            "mission": {"locale": "zh-CN", "params": {"question_count": 4, "grade": 9}},
            "sc_session": {"ptl": "20261023-163737-10f6"}}
    a = args(tmp_path)
    entry = run.run_case("http://x/api/v1", case, a, tmp_path / "out", None)

    mdir = tmp_path / "out" / "missions" / "ptl-run46"
    for f in ("case.json", "mission.json", "artifact.json", "session.json", "segments.json", "mission-final.json",
              "export.md", "events.json", "client.json"):
        assert (mdir / f).exists(), f
    post = api.calls[0]
    assert post[2] == {"agent": "homework", "locale": "zh-CN", "params": {"question_count": 4, "grade": 9},
                       "inputs": {"session": {"sc_session_id": "20261023-163737-10f6"}}}
    resume = next(c for c in api.calls if c[1].endswith("/resume"))
    assert resume[2]["action"] == "approve" and resume[2]["artifact_version"] == 1
    assert entry["status"] == "done" and entry["exported"] is True
    assert entry["measurements"]["done_criterion"] == {"applies": True, "limit_s": 600, "met": True}
    assert entry["measurements"]["writer_json_repairs"]["measured"] is False      # no proxy in this test
    assert len(entry["questions"]) == 4
    assert entry["models"] == ["Qwen/Qwen3-VL-8B-Instruct"]


def test_run_case_cancels_a_mission_that_asks_the_teacher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi()
    api.mission = {**api.mission, "interrupt": {**api.mission["interrupt"], "kind": "question"}}
    for e in api.events:
        if e["type"] == "interrupt.opened":
            e["data"]["interrupt"]["kind"] = "question"
    monkeypatch.setattr(run, "call", api)
    monkeypatch.setattr(run, "POLL_S", 0)
    case = {"id": "q", "language": "zh", "length_min": 45, "mission": {"locale": "zh-CN"}, "sc_session": {"ptl": "s"}}
    entry = run.run_case("http://x/api/v1", case, args(tmp_path), tmp_path / "out", None)
    assert api.cancelled
    assert entry["status"] == "waiting" and entry["stopped_at"] == "question"
    assert entry["measurements"]["draft"] is False
    assert (tmp_path / "out" / "missions" / "q" / "events.json").exists()
    assert not any(c[1].endswith("/resume") for c in api.calls)


def ptl_case() -> dict:
    return {"id": "c", "language": "zh", "length_min": 70, "mission": {"locale": "zh-CN"}, "sc_session": {"ptl": "s"}}


def test_a_failed_export_after_approval_is_recorded_not_cancelled(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi()

    def broken_export(base: str, method: str, path: str, body: object = None, **kw: object) -> object:
        if method == "POST" and path.endswith("/exports"):
            raise common.HttpError(500, "exporter failed", path)
        return api(base, method, path, body, **kw)

    monkeypatch.setattr(run, "call", broken_export)
    monkeypatch.setattr(run, "POLL_S", 0)
    entry = run.run_case("http://x/api/v1", ptl_case(), args(tmp_path), tmp_path / "out", None)
    assert entry["status"] == "done" and entry["exported"] is False
    assert entry["export_error"].startswith("export failed: HTTP 500") and "exporter failed" in entry["export_error"]
    assert not api.cancelled
    assert entry["measurements"]["draft"] is True


def test_an_unexpected_mission_shape_ends_only_that_mission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi()
    api.mission = {k: v for k, v in api.mission.items() if k != "budget"}
    monkeypatch.setattr(run, "call", api)
    monkeypatch.setattr(run, "POLL_S", 0)
    entry = run.run_case("http://x/api/v1", ptl_case(), args(tmp_path), tmp_path / "out", None)
    assert entry["status"] == "harness_error" and "budget" in entry["error"] and api.cancelled


def test_results_inside_the_repository_are_refused() -> None:
    with pytest.raises(SystemExit, match="inside the repository"):
        run.main(["--platform", "windows", "--out", str(EVAL / "runs" / "x"), "--no-capture"])


def test_dataset_manifest_and_writing_a_session_id(tmp_path: Path) -> None:
    cases = common.load_dataset()
    assert [c["id"] for c in cases] == ["yingzi", "jingjixue", "chemistry"]
    assert any(c["length_min"] >= 60 for c in cases)
    for c in cases:
        assert set(c) >= {"id", "path", "language", "subject", "length_min", "mission", "sc_session"}
        assert set(c["sc_session"]) == set(common.PLATFORMS)
    copy = tmp_path / "dataset.yaml"
    shutil.copy(EVAL / "dataset.yaml", copy)
    common.set_session_id("jingjixue", "ptl", "20261223-150000-abcd", copy)
    after = common.load_dataset(copy)
    assert after[1]["sc_session"] == {"windows": None, "ptl": "20261223-150000-abcd", "linux": None}
    assert after[0]["sc_session"]["ptl"] is None
    assert copy.read_text(encoding="utf-8").startswith("# SPDX")
    with pytest.raises(KeyError):
        common.set_session_id("nope", "ptl", "x", copy)


def test_transcript_language() -> None:
    assert process.transcript_language("[0-3] 教师: 这是一行测试文字。\n[3-5] 学生_1: 好的") == "zh"
    assert process.transcript_language("[0-3] TEACHER: Today we look at the periodic table.") == "en"
    assert process.transcript_language("") == "en"


def test_capture_proxy_records_into_the_mission_folder(tmp_path: Path) -> None:
    class Upstream(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers["Content-Length"]))
            out = json.dumps({"echo": json.loads(body)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a: object) -> None:
            pass

    up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    proxy = CaptureProxy(0, f"http://127.0.0.1:{up.server_address[1]}", tmp_path / "unassigned")
    proxy.start()
    port = proxy.server.server_address[1]
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def post(n: int) -> dict:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", method="POST",
                                         data=json.dumps({"n": n}).encode(), headers={"Content-Type": "application/json"})
            with opener.open(req, timeout=10) as r:
                return json.loads(r.read())

        assert post(1) == {"echo": {"n": 1}}
        proxy.record_into(tmp_path / "m" / "captures")
        post(2)
        post(3)
        proxy.record_into(None)
    finally:
        proxy.stop()
        up.shutdown()
    assert [f.name for f in (tmp_path / "unassigned").iterdir()] == ["001-200.json"]
    saved = sorted((tmp_path / "m" / "captures").iterdir())
    assert [f.name for f in saved] == ["001-200.json", "002-200.json"]
    rec = json.loads(saved[1].read_text(encoding="utf-8"))
    assert rec["request"] == {"n": 3} and rec["response"] == {"echo": {"n": 3}} and rec["status"] == 200


def test_source_info(tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / ".source-commit").write_text("ee4130b\n", encoding="utf-8")
    assert common.source_info(copy) == {"dir": str(copy), "kind": "copy", "commit": "ee4130b", "dirty": None}
    assert common.source_info(tmp_path / "nope")["kind"] == "missing"
    here = common.source_info(EVAL.parent, ignore=("eval",))
    if here["kind"] == "git":                # not on a git archive copy (the PTL procedure)
        assert len(here["commit"]) == 40 and isinstance(here["dirty"], bool)


def test_a_call_in_flight_stays_with_the_mission_it_started_in(tmp_path: Path) -> None:
    arrived, release = threading.Event(), threading.Event()

    class Slow(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            arrived.set()
            release.wait(10)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a: object) -> None:
            pass

    up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    proxy = CaptureProxy(0, f"http://127.0.0.1:{up.server_address[1]}", tmp_path / "unassigned")
    proxy.start()
    try:
        proxy.record_into(tmp_path / "first")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(f"http://127.0.0.1:{proxy.server.server_address[1]}/v1/chat/completions",
                                     method="POST", data=b"{}", headers={"Content-Type": "application/json"})
        t = threading.Thread(target=lambda: opener.open(req, timeout=10).read())
        t.start()
        assert arrived.wait(10)              # the proxy fixed the folder before it forwarded
        proxy.record_into(tmp_path / "second")
        release.set()
        t.join(10)
    finally:
        proxy.stop()
        up.shutdown()
    assert [f.name for f in (tmp_path / "first").iterdir()] == ["001-200.json"]
    assert not (tmp_path / "second").exists()
