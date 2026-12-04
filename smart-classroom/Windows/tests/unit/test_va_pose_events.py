# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Stand / raise-hand counting.

Events do not depend on the pose inference rate.

The pose model may be inferred on every frame or every Nth one (gvadetect
inference-interval, with gvatrack carrying the boxes in between). Statistics
read only the inferred frames -- gvaposturedetect marks the others label_id 0
-- and the confirmation windows are in seconds on frame timestamps, so the
same scene yields the same events at 15 fps and at 5 fps.

The service is built with object.__new__, as in test_va_pipeline_stop.py, and
reads a real front_posture.txt from a temporary directory.
"""

import json
import logging

import pytest

from components.va.va_pipeline_service import VideoAnalyticsPipelineService

S = 1_000_000_000  # ns per second


def make_service():
    svc = object.__new__(VideoAnalyticsPipelineService)
    svc.logger = logging.getLogger("test.va.events")
    svc.max_input_framerate = "15/1"
    svc.count_bucket_sec = 60
    svc.count_percentile = 90
    svc.raise_confirm_sec = 0.4
    svc.raise_cooldown_sec = 10.0
    svc.stand_confirm_sec = 0.6
    svc.stand_cooldown_sec = 60.0
    return svc


def obj(x, label, student_id=0):
    o = {"detection": {"bounding_box": {"x_min": x, "x_max": x + 0.04,
                                        "y_min": 0.5, "y_max": 0.6},
                       "label": label}}
    if student_id:
        o["id"] = student_id
    return o


def scene(t):
    """One seated student (x=0.1) raising a hand during 3-5 s, and a student
    (x=0.6, ReID id 7) standing during 10-14 s."""
    objs = [obj(0.1, "sit_raise_up" if 3 <= t < 5 else "sit")]
    objs.append(obj(0.6, "stand", 7) if 10 <= t < 14 else obj(0.6, "sit"))
    return objs


def write(path, fps, interval=1, seconds=20):
    """Frames at `fps`; with interval > 1 only every interval-th one is
    inferred and the rest are marked tracked (holding the last inference)."""
    with open(path, "w", encoding="utf-8") as fh:
        held = []
        for k in range(int(seconds * fps)):
            t = k / fps
            inferred = k % interval == 0
            if inferred:
                held = scene(t)
            marker = {"x": 0, "y": 0, "w": 1920, "h": 1080,
                      "posture_frame": {"label_id": 1 if inferred else 0}}
            fh.write(json.dumps({"objects": held + [marker], "timestamp": round(t * S)}) + "\n")


@pytest.mark.parametrize("interval", [1, 2, 3, 5])
def test_events_independent_of_inference_interval(tmp_path, interval):
    posture = tmp_path / "front_posture.txt"
    write(posture, fps=15, interval=interval)
    stats, _ = make_service().get_pose_stats(str(posture))
    assert stats["raise_up_count"] == 1
    assert stats["stand_count"] == 1
    assert stats["stand_reid"] == [{"student_id": 7, "count": 1}]


def test_tracked_frames_are_not_counted(tmp_path):
    posture = tmp_path / "front_posture.txt"
    with open(posture, "w", encoding="utf-8") as fh:
        for k in range(30):
            # Tracked frames flipping the label must not create transitions.
            label = "sit_raise_up" if k % 3 else "sit"
            marker = {"posture_frame": {"label_id": 0 if k % 3 else 1}}
            fh.write(json.dumps({"objects": [obj(0.1, label), marker],
                                 "timestamp": round(k / 15 * S)}) + "\n")
    stats, _ = make_service().get_pose_stats(str(posture))
    assert stats["raise_up_count"] == 0


def test_brief_raise_flicker_is_filtered(tmp_path):
    posture = tmp_path / "front_posture.txt"
    with open(posture, "w", encoding="utf-8") as fh:
        for k in range(15 * 10):
            t = k / 15
            # 0.2 s blips, shorter than raise_confirm_sec
            label = "sit_raise_up" if int(t * 10) % 20 in (0, 1) and t > 1 else "sit"
            fh.write(json.dumps({"objects": [obj(0.1, label)], "timestamp": round(t * S)}) + "\n")
    stats, _ = make_service().get_pose_stats(str(posture))
    assert stats["raise_up_count"] == 0


def test_timestamp_restart_resets_tracking(tmp_path):
    posture = tmp_path / "front_posture.txt"
    svc = make_service()
    write(posture, fps=15, seconds=12)  # stand from 10 s, confirmed by 10.6 s
    # Restarted pipeline: timestamps start again at 0 with the student standing.
    with open(posture, "a", encoding="utf-8") as fh:
        for k in range(15):
            fh.write(json.dumps({"objects": [obj(0.6, "stand", 7)],
                                 "timestamp": round(k / 15 * S)}) + "\n")
    stats, _ = svc.get_pose_stats(str(posture))
    assert stats["stand_count"] == 2


def write_scene(path, scene_at, fps=15, seconds=20):
    """Every frame inferred; scene_at(t) returns the objects at time t."""
    with open(path, "w", encoding="utf-8") as fh:
        for k in range(int(seconds * fps)):
            t = k / fps
            fh.write(json.dumps({"objects": scene_at(t), "timestamp": round(t * S)}) + "\n")


def stats_of(tmp_path, scene_at, seconds=20):
    posture = tmp_path / "front_posture.txt"
    write_scene(posture, scene_at, seconds=seconds)
    return make_service().get_pose_stats(str(posture))[0]


def test_hand_dipping_briefly_is_one_raise(tmp_path):
    # Down for 0.5 s between two raised spells: one raise.
    def at(t):
        return [obj(0.1, "sit_raise_up" if 1 <= t < 4 or 4.5 <= t < 7 else "sit")]
    assert stats_of(tmp_path, at)["raise_up_count"] == 1


def test_same_person_raising_again_within_cooldown_is_one_raise(tmp_path):
    # Hand down 5 s, under raise_cooldown_sec.
    def soon(t):
        return [obj(0.1, "sit_raise_up" if 1 <= t < 3 or 8 <= t < 10 else "sit")]
    assert stats_of(tmp_path, soon)["raise_up_count"] == 1

    # Hand down 12 s: a new raise.
    def later(t):
        return [obj(0.1, "sit_raise_up" if 1 <= t < 3 or 15 <= t < 17 else "sit")]
    assert stats_of(tmp_path, later)["raise_up_count"] == 2


def test_raise_survives_the_box_stretching_upwards(tmp_path):
    # Raising an arm extends the box upwards; it is still the same person.
    def at(t):
        if 1 <= t < 3 or 5 <= t < 7:
            o = obj(0.1, "sit_raise_up")
            o["detection"]["bounding_box"]["y_min"] = 0.35
            return [o]
        return [obj(0.1, "sit")]
    assert stats_of(tmp_path, at)["raise_up_count"] == 1


def test_neighbours_raising_are_counted_separately(tmp_path):
    def at(t):
        label = "sit_raise_up" if 2 <= t < 4 else "sit"
        return [obj(0.1, label), obj(0.15, label)]
    assert stats_of(tmp_path, at)["raise_up_count"] == 2


def test_no_per_student_raise_list(tmp_path):
    def at(t):
        return [obj(0.6, "stand_raise_up", 7) if 2 <= t < 6 else obj(0.6, "sit")]
    stats = stats_of(tmp_path, at)
    assert stats["raise_up_count"] == 1
    assert "raise_reid" not in stats


def test_stand_count_is_the_sum_of_stand_reid(tmp_path):
    # A standing student without a ReID id is not counted.
    def at(t):
        objs = [obj(0.6, "stand", 7) if 2 <= t < 6 else obj(0.6, "sit")]
        objs.append(obj(0.3, "stand" if 2 <= t < 6 else "sit"))
        return objs
    stats = stats_of(tmp_path, at)
    assert stats["stand_reid"] == [{"student_id": 7, "count": 1}]
    assert stats["stand_count"] == 1


def test_id_coming_and_going_within_cooldown_is_one_stand(tmp_path):
    # The stand label (and the id with it) drops out for 20 s mid-stand.
    def at(t):
        return [obj(0.6, "stand", 7) if 2 <= t < 6 or 26 <= t < 30 else obj(0.6, "sit")]
    stats = stats_of(tmp_path, at, seconds=40)
    assert stats["stand_reid"] == [{"student_id": 7, "count": 1}]


def test_same_id_after_cooldown_is_a_new_stand(tmp_path):
    def at(t):
        return [obj(0.6, "stand", 7) if 2 <= t < 6 or 70 <= t < 74 else obj(0.6, "sit")]
    stats = stats_of(tmp_path, at, seconds=80)
    assert stats["stand_reid"] == [{"student_id": 7, "count": 2}]


def test_id_split_at_the_same_place_is_merged(tmp_path):
    # ReID gives the same student a new id 9 after a gap; same place, id 7 gone.
    def at(t):
        if 2 <= t < 6:
            return [obj(0.6, "stand", 7)]
        if 15 <= t < 19:
            return [obj(0.6, "stand", 9)]
        return [obj(0.6, "sit")]
    stats = stats_of(tmp_path, at, seconds=30)
    assert stats["stand_reid"] == [{"student_id": 7, "count": 1}]
    assert stats["stand_count"] == 1


def test_two_ids_standing_together_are_not_merged(tmp_path):
    def at(t):
        if 2 <= t < 6:
            return [obj(0.6, "stand", 7), obj(0.605, "stand", 9)]
        return [obj(0.6, "sit")]
    stats = stats_of(tmp_path, at)
    assert stats["stand_count"] == 2
