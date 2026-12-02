# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Board OCR records carry the video time they were on screen, and can be
looked up by it."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from components.board_ocr import board_ocr_pipeline
from components.board_ocr.board_ocr_pipeline import FrameExtractor, clean_records
from components.board_ocr.board_ocr_service import board_records_in_range

SLIDE_A = "Lesson 3: adding fractions"
SLIDE_A_FULL = "Lesson 3: adding fractions with the same denominator"
SLIDE_B = "Photosynthesis needs light and water"


def _extractor(monkeypatch, frame_rate):
    monkeypatch.setattr(
        board_ocr_pipeline, "config",
        SimpleNamespace(board_ocr=SimpleNamespace(frame_rate=frame_rate)),
    )
    return FrameExtractor("rtsp://camera/stream", output_dir="frames")


def _rec(start, text):
    return {"start": start, "frame_time": start, "text": text}


def _spans(records):
    return [(r["start"], r["end"], r["text"]) for r in records]


# --- frame time -------------------------------------------------------------

@pytest.mark.parametrize("frame_rate, name, expected", [
    ("1/3", "frame_000001.jpg", 0.0),
    ("1/3", "frame_000002.jpg", 3.0),
    ("1/3", "frame_000021.jpg", 60.0),
    ("2", "frame_000004.jpg", 1.5),
])
def test_frame_n_shows_the_source_n_minus_one_intervals_in(monkeypatch, frame_rate, name, expected):
    assert _extractor(monkeypatch, frame_rate).frame_time(name) == expected


def test_the_fps_filter_rounds_up_as_frame_time_assumes(monkeypatch):
    cmd = _extractor(monkeypatch, "1/3")._build_command()
    assert cmd[cmd.index("-vf") + 1].startswith("fps=1/3:round=up,")


@pytest.mark.parametrize("frame_rate, name", [
    ("fast", "frame_000002.jpg"),
    ("0", "frame_000002.jpg"),
    ("1/3", "board.jpg"),
])
def test_frame_time_is_none_when_it_cannot_be_told(monkeypatch, frame_rate, name):
    assert _extractor(monkeypatch, frame_rate).frame_time(name) is None


@pytest.mark.parametrize("frame_rate, name, expected", [
    ("1/3", "frame_000001.jpg", 3.0),
    ("2", "frame_000004.jpg", 2.0),
])
def test_a_frame_stands_for_the_source_until_the_next_is_due(monkeypatch, frame_rate, name, expected):
    assert _extractor(monkeypatch, frame_rate).frame_end(name) == expected


# --- the worker's output ----------------------------------------------------

class _FakeOCR:
    def __init__(self, texts):
        self.texts = texts

    def extract_text_with_scores(self, path):
        return self.texts[Path(path).name], [0.9]


def test_the_worker_writes_spans_and_ends_the_last_record_with_the_last_frame(monkeypatch, tmp_path):
    from PIL import Image

    frames = tmp_path / "frames"
    frames.mkdir()
    # Frames 2 and 4 repeat the one before, so they get no record of their own.
    for name, shade in [("frame_000001.jpg", 0), ("frame_000002.jpg", 0),
                        ("frame_000003.jpg", 255), ("frame_000004.jpg", 255)]:
        Image.new("RGB", (64, 64), (shade,) * 3).save(frames / name)
    out = tmp_path / "board_ocr.txt"
    worker = board_ocr_pipeline.BoardOCRWorker(
        frames_dir=frames, output_file=out, provider="openvino", device="CPU",
        lang="en", session_id="s1", extractor=_extractor(monkeypatch, "1/3"),
    )
    worker._ocr = _FakeOCR({"frame_000001.jpg": SLIDE_A, "frame_000003.jpg": SLIDE_B})
    for path in sorted(frames.glob("frame_*.jpg")):
        worker._process_frame(path)
    worker.clean_output()

    records = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [set(r) for r in records] == [{"frame", "start", "end", "frame_time", "text"}] * 2
    assert _spans(records) == [(0.0, 6.0, SLIDE_A), (6.0, 12.0, SLIDE_B)]
    assert [r["frame_time"] for r in records] == [0.0, 6.0]


# --- spans through the cleaning pass ----------------------------------------

def test_a_record_lasts_until_the_next_one_and_the_last_is_open():
    assert _spans(clean_records([_rec(0, SLIDE_A), _rec(9, SLIDE_B)])) == [
        (0, 9, SLIDE_A),
        (9, None, SLIDE_B),
    ]


def test_a_merged_run_starts_at_its_first_frame_and_points_at_the_frame_its_text_is_from():
    cleaned = clean_records([_rec(0, SLIDE_A), _rec(3, SLIDE_A_FULL), _rec(6, SLIDE_B)])
    assert _spans(cleaned) == [(0, 6, SLIDE_A_FULL), (6, None, SLIDE_B)]
    assert [r["frame_time"] for r in cleaned] == [3, 6]


def test_a_shorter_variant_extends_the_fuller_record_it_merges_into():
    cleaned = clean_records([_rec(0, SLIDE_A_FULL), _rec(3, SLIDE_A), _rec(6, SLIDE_B)])
    assert _spans(cleaned) == [(0, 6, SLIDE_A_FULL), (6, None, SLIDE_B)]
    assert [r["frame_time"] for r in cleaned] == [0, 6]


def test_a_blank_board_ends_a_record():
    assert _spans(clean_records([
        _rec(0, SLIDE_A), _rec(6, ""), _rec(12, SLIDE_B),
    ])) == [(0, 6, SLIDE_A), (12, None, SLIDE_B)]


def test_the_same_slide_back_after_a_blank_is_one_record():
    assert _spans(clean_records([
        _rec(0, SLIDE_A), _rec(3, ""), _rec(6, SLIDE_A), _rec(9, SLIDE_B),
    ])) == [(0, 9, SLIDE_A), (9, None, SLIDE_B)]


def test_cleaning_twice_keeps_the_spans():
    once = clean_records([_rec(0, SLIDE_A), _rec(3, SLIDE_A_FULL), _rec(6, ""), _rec(9, SLIDE_B)])
    assert clean_records(once) == once


def test_records_without_a_time_get_no_span():
    cleaned = clean_records([{"text": SLIDE_A}, {"text": ""}, {"text": SLIDE_B}])
    assert [set(r) for r in cleaned] == [{"text", "frame"}, {"text", "frame"}]


# --- lookup by time ---------------------------------------------------------

BOARD = {"results": [_rec(3, SLIDE_A), _rec(9, ""), _rec(15, SLIDE_B)]}


@pytest.mark.parametrize("start, end, expected", [
    (0, None, []),                       # before anything was on screen
    (3, None, [SLIDE_A]),
    (8.9, None, [SLIDE_A]),
    (9, None, []),                       # the board was blank
    (100, None, [SLIDE_B]),              # the latest record is still on screen
    (0, 3, [SLIDE_A]),
    (5, 20, [SLIDE_A, SLIDE_B]),
    (10, 14, []),
])
def test_lookup_returns_the_records_on_screen(start, end, expected):
    assert [r["text"] for r in board_records_in_range(BOARD, start, end)] == expected


@pytest.mark.parametrize("start, end, expected", [
    (9, None, [SLIDE_B]),                # a span holds its start, not its end
    (0, 9, [SLIDE_A, SLIDE_B]),          # a range holds both of its ends
    (8.9, 8.9, [SLIDE_A]),               # a range of no length is a moment
])
def test_lookup_at_the_boundary_between_two_records(start, end, expected):
    board = {"results": [_rec(0, SLIDE_A), _rec(9, SLIDE_B)]}
    assert [r["text"] for r in board_records_in_range(board, start, end)] == expected


def test_lookup_skips_records_without_a_time():
    board = {"results": [{"text": SLIDE_A}, _rec(15, SLIDE_B)]}
    assert [r["text"] for r in board_records_in_range(board, 0, 100)] == [SLIDE_B]


# --- endpoint ---------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import board_ocr

    monkeypatch.setattr(
        board_ocr, "read_board_ocr",
        lambda session_id: {"session_id": session_id or "s1", "status": "done", **BOARD},
    )
    app = FastAPI()
    app.include_router(board_ocr.board_ocr_router)
    return TestClient(app)


def test_endpoint_returns_the_records_at_a_moment(client):
    resp = client.get("/board-ocr/ocr/by-time", params={"start": 4}, headers={"x-session-id": "s1"})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["session_id"], body["status"], body["start"], body["end"]) == ("s1", "done", 4, 4)
    assert body["count"] == 1
    assert (body["results"][0]["start"], body["results"][0]["end"]) == (3, 9)
    assert body["text"] == SLIDE_A


def test_endpoint_joins_the_text_of_a_range(client):
    body = client.get("/board-ocr/ocr/by-time", params={"start": 0, "end": 60}).json()
    assert body["count"] == 2
    assert body["text"] == f"{SLIDE_A}\n\n{SLIDE_B}"


@pytest.mark.parametrize("params, status", [
    ({"start": 10, "end": 5}, 400),
    ({}, 422),
    ({"start": -1}, 422),
])
def test_endpoint_rejects_a_bad_range(client, params, status):
    assert client.get("/board-ocr/ocr/by-time", params=params).status_code == status
