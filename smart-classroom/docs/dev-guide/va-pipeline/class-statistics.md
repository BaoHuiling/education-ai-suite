# Class Statistics

This page describes how the Windows application computes the classroom
engagement statistics in `class_statistics.json`: the student count, stand-ups
and hand raises. The live `/class-statistics` stream uses the same calculation
and is updated every few seconds while a session runs. The file is written
once the session's video analytics have finished.

```json
{
  "student_count": 42,
  "stand_count": 12,
  "raise_up_count": 37,
  "stand_reid": [ { "student_id": 3, "count": 2 }, { "student_id": 9, "count": 1 } ],
  "duration_sec": 2460.0
}
```

| Field | Meaning |
| --- | --- |
| `student_count` | Typical number of students in view during the class |
| `stand_count` | Stand-ups, the sum of `stand_reid` |
| `stand_reid` | Stand-ups per student ID |
| `raise_up_count` | Hand raises of the whole class |
| `duration_sec` | Video length in seconds |

All counts are estimates based on body keypoints. They indicate how active a
class was rather than giving an exact tally, and are most useful for comparing
classes recorded with the same camera setup.

## Input

The statistics are computed from the front camera's posture output
(`front_posture.txt`). The front pose model runs on every third frame by
default (`front_inference_interval`). Only those frames are used, and every
time below is in seconds of video time, so the results do not depend on the
inference rate.

For each person on a frame the input provides:

* a bounding box `(x_min, y_min, x_max, y_max)` in frame-relative coordinates;
* a posture label: `sit`, `stand`, `sit_raise_up` or `stand_raise_up`;
* a student ID from person re-identification (ReID), only for students labelled
  as standing. At most two standing students per frame get an ID, those
  detected with the highest confidence.

## Student Count

`student_count` is the usual number of people in view during the class.

1. Count the people on each frame.
2. Split the video into time blocks of `count_bucket_sec` seconds.
3. For each block, sort its frame counts and pick one value. With the default
   `count_percentile` of 50, this is the middle value. A higher
   `count_percentile` picks a value closer to the highest counts.
4. `student_count` is the middle value of all block values, rounded to a whole
   number.

If a student is missed on a few frames, or counted twice, the block value
usually does not change. Students who arrive late or leave early only change a few blocks,
so the result stays stable. During a live session, before the first block is
complete, the value of the current block is used.

## Same Person

Stand-ups and hand raises need to know if two boxes on different frames show
the same student. The boxes are compared by position. Two boxes show the same
person when both of these are true:

* Left to right, they overlap by at least half the width of the narrower box.
* Their bottom edges are close. The distance is at most half the height of the
  shorter box.

The top of the box is not used. When a student raises an arm, the box gets
taller at the top, but the bottom stays at the seat.

If several boxes match, the best match is used. One box matches only one
person on each frame.

## Stand-ups

Stand-ups are counted for each student ID. Only standing students get an ID.
A standing student is not seen as standing on every frame, so the ID can
disappear for some time and come back. The steps for one ID are:

1. A stand-up starts when the ID appears.
2. The stand-up is counted when the ID is still seen `stand_confirm_sec`
   seconds after the start. IDs seen only for a moment are not counted.
3. If the ID comes back within `stand_cooldown_sec` seconds, it is the same
   stand-up.
4. If the ID is not seen for more than `stand_cooldown_sec` seconds, the
   stand-up ends. The next time the ID appears, a new stand-up starts.

For example, with the default values:

* A student stands for 30 seconds. The ID disappears for 20 seconds in the
  middle. This is 1 stand-up.
* The student sits down and stands up again 5 minutes later. This is a second
  stand-up.

Sometimes the same student gets a new ID. The new ID is joined to an older ID
when all of these are true:

* The new ID has no stand-up yet.
* The older ID was seen in the last `stand_cooldown_sec` seconds.
* The older ID is not on the current frame.
* The new ID is at the place where the older ID was last seen (see
  [Same Person](#same-person)).

After that, the new ID counts as the older ID.

`stand_reid` lists the number of stand-ups for each ID:

```text
stand_count = sum of all counts in stand_reid
```

## Hand Raises

Students usually raise their hands while seated, and seated students have no
ID. So `raise_up_count` is one total for the whole class. There is no count
for each student. A person who raised a hand recently is followed with the
[Same Person](#same-person) check. The steps for one person are:

1. A raise starts when the person is seen with a raised hand.
2. The raise is counted when the hand stays up for `raise_confirm_sec`
   seconds. If the hand goes down before that, the raise is not counted.
3. Each raise is counted only once.
4. If the hand is down for more than `raise_cooldown_sec` seconds, the person
   is forgotten. Only then can the same person's next raise count again.

For example, with the default values:

* A student raises a hand, lowers it for 3 seconds, and raises it again. This
  is 1 raise.
* The student lowers the hand for 15 seconds and then raises it again. This is
  2 raises.
* Two students next to each other raise their hands at the same time. This is
  2 raises.

## Configuration

The parameters are under `va_pipeline.pose_statistics` in `config.yaml` and
in the application's settings page.

| Key | Default | Effect of a larger value |
| --- | --- | --- |
| `count_bucket_sec` | `60` | Longer time blocks, so fewer blocks |
| `count_percentile` | `50` | Each block uses a value closer to its highest counts |
| `stand_confirm_sec` | `2.0` | Short stand-ups are no longer counted |
| `stand_cooldown_sec` | `60.0` | A student standing again sooner is still one stand-up |
| `raise_confirm_sec` | `0.2` | Brief raises are no longer counted |
| `raise_cooldown_sec` | `10.0` | A student raising again sooner is still one raise |

A longer cooldown gives lower counts. But real repeats by the same student in
that time are then counted as one. A shorter confirmation time counts more
events, and also more detection mistakes.

## Interpreting the Results

* **Group standing.** When many students stand at the same time, such as for a
  class greeting or a group activity, only the students who get an ID are
  counted, and these stand-ups are not told apart from a student standing up on
  their own.
* **Student IDs.** IDs are assigned within one session and are not linked to
  names. The same student can appear under more than one ID, for example after
  sitting down for longer than `stand_cooldown_sec` with a different appearance
  to the camera.
* **Older sessions.** Sessions recorded with earlier versions may also contain
  `raise_reid`, a per-ID hand-raise list. It is no longer produced, because it
  only covered hands raised while standing.

## Linux

The Linux backend uses its own pipeline and computes these statistics
differently: thresholds are counted in frames (`VA_POSE_*`), and the student
count is the average over the most recent frames. See
[va-pipeline-guide.md](./va-pipeline-guide.md#8-classroom-statistics).
