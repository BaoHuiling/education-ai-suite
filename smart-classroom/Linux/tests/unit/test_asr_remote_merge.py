import tempfile
from pathlib import Path
from unittest.mock import patch

from components import asr_remote


def _patch_project(location):
    return patch(
        "utils.session_paths.RuntimeConfig.get_section",
        return_value={"location": location, "name": "proj"},
    )


def _segments():
    return [
        {"speaker": "SPEAKER_00", "text": "We continue with the capital.", "start": 0.0, "end": 6.2},
        {"speaker": "SPEAKER_00", "text": "Before that, a short break.", "start": 6.2, "end": 11.0},
        {"speaker": "SPEAKER_00", "text": "Two days ago, the Nobel Prize.", "start": 11.0, "end": 16.4},
        {"speaker": "SPEAKER_01", "text": "Which year?", "start": 16.4, "end": 18.0},
        {"speaker": "SPEAKER_00", "text": "2009.", "start": 18.0, "end": 19.0},
    ]


def test_cap_zero_keeps_every_segment():
    with patch.object(asr_remote, "MAX_CHARS_PER_SEGMENT", 0):
        merged = asr_remote._merge_segments(_segments())
    assert [(s["start"], s["end"], s["text"]) for s in merged] == [
        (s["start"], s["end"], s["text"]) for s in _segments()
    ]


def test_cap_zero_does_not_change_the_input():
    segments = _segments()
    with patch.object(asr_remote, "MAX_CHARS_PER_SEGMENT", 0):
        merged = asr_remote._merge_segments(segments)
    merged[0]["text"] = "changed"
    assert segments[0]["text"] == "We continue with the capital."


def test_cap_merges_same_speaker_turns_up_to_the_cap():
    with patch.object(asr_remote, "MAX_CHARS_PER_SEGMENT", 60):
        merged = asr_remote._merge_segments(_segments())
    assert [(s["speaker"], s["start"], s["end"]) for s in merged] == [
        ("SPEAKER_00", 0.0, 11.0),    # first two fit in 60 characters
        ("SPEAKER_00", 11.0, 16.4),   # the third would pass the cap
        ("SPEAKER_01", 16.4, 18.0),
        ("SPEAKER_00", 18.0, 19.0),
    ]
    assert merged[0]["text"] == "We continue with the capital. Before that, a short break."


def test_one_speaker_without_cap_keeps_timestamps_in_the_transcript():
    """No diarization -> one speaker; the timestamped transcript keeps one line per segment."""
    one_speaker = [dict(s, speaker="SPEAKER_00") for s in _segments()]
    with tempfile.TemporaryDirectory() as tmp, _patch_project(tmp), \
            patch.object(asr_remote, "MAX_CHARS_PER_SEGMENT", 0):
        asr_remote.write_transcript_files("s1", one_speaker, {"SPEAKER_00": 120})
        ts = (Path(tmp) / "proj" / "s1" / "raw" / "transcription_ts.txt").read_text(encoding="utf-8")
    lines = ts.strip().splitlines()
    assert len(lines) == 5
    assert lines[0] == f"[0-6] {asr_remote.LABEL_TEACHER}: We continue with the capital."
    assert lines[4] == f"[18-19] {asr_remote.LABEL_TEACHER}: 2009."
