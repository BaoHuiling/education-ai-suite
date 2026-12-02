<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Board OCR API Guide

This document is derived from the backend implementation:

- `api/board_ocr.py`
- `components/board_ocr/board_ocr_pipeline.py`
- `components/board_ocr/board_ocr_service.py`
- `model_manager/features/board_ocr_feature.py`
- `config.yaml` (`features.board_ocr`, `board_ocr`)

Use it as an integration reference for reading board / content-screen text
captured during a class, in full or by video time.

## Availability and Feature Switch

Board OCR endpoints are mounted through the feature module system.

- Feature id: `board_ocr`
- Config switch: `features.board_ocr.enabled`
- Dependency feature: `video_analytics`

When the feature is enabled, board OCR runs alongside the VA `content`
pipeline: it starts when that pipeline starts and reads the same video source.
There is no separate start call.

## How Records Are Produced

1. FFmpeg samples one frame from the content video every
   `1 / board_ocr.frame_rate` seconds (default `"1/3"`: one frame every 3 seconds).
2. A frame that looks the same as the last one kept is skipped, so a slide that
   stays on screen for a minute produces one OCR call, not twenty.
3. Frames whose mean OCR confidence is low are dropped.
4. When processing ends, adjacent records whose text is nearly the same (a line
   being written or erased, OCR noise) are merged into one.

Because of steps 2 and 4, a record stands for a stretch of video, not a single
moment. Each record therefore carries the time span its content was on screen.

## API Summary

| Method | Path | Purpose | Response |
|---|---|---|---|
| `GET` | `/board-ocr/ocr` | All board OCR records of a session, with processing status | JSON (`session_id`, `status`, `count`, `results`, `text`) |
| `GET` | `/board-ocr/ocr/by-time?start=<s>[&end=<s>]` | The records on screen at a moment, or during a time range | JSON (`session_id`, `status`, `start`, `end`, `count`, `results`, `text`) |
| `POST` | `/board-ocr/summary` | LLM summary of the captured board text | JSON (`session_id`, `status`, `board_ocr_status`, `frames`, `board_text_chars`, `summary`) |

All three read the session from the `x-session-id` header. Without the header,
they use the session board OCR is currently running for, and return `400` if
there is none.

## Record Fields

```json
{"frame": 2, "start": 27.0, "end": 48.0, "frame_time": 27.0, "text": "Photosynthesis needs light\nPlants make sugar from water"}
```

| Field | Type | Meaning |
|---|---|---|
| `frame` | int | Sequence number of the record, from 1. |
| `start` | float | Video time (seconds) the content was first seen. For merged records, the first frame of the run. |
| `end` | float or null | Video time (seconds) the content was first seen replaced: by the next record, or by a blank board. `null` only while processing is still running and this is the latest record (it is still on screen). |
| `frame_time` | float | Video time (seconds) of the frame the text was read from. Equals `start` unless records were merged, where the kept text may come from a later, more complete frame. Use it to find the picture again in the source video. |
| `text` | string | OCR text of the frame, lines separated by `\n`. |

### Time base and precision

- Times are seconds from the first frame of the video source. For a video file
  this is its playback position; for an RTSP stream it is the time since board
  OCR started reading the stream.
- `start` and `end` are sample times, so they are accurate to one sampling
  interval. With the default `frame_rate` of `"1/3"`, a slide that changes at
  20 s is first seen at 21 s, the next sample.
- Sessions processed before records carried times have no `start`, `end` or
  `frame_time`. `/board-ocr/ocr/by-time` leaves those records out.

## Status Values

| `status` | Meaning |
|---|---|
| `frame_extraction_in_progress` | Frames are still being sampled from the video. |
| `ocr_in_progress` | Sampling has finished; OCR is still working through the sampled frames. |
| `done` | Every sampled frame has been OCR'd. |

A session with no board OCR result returns `404`.

---

## Detailed API Specs

### 1. Get All Records

- Method: `GET`
- Path: `/board-ocr/ocr`
- Header: `x-session-id` (optional, see above)

Response:

```json
{
  "session_id": "20260708-100000-abcd",
  "status": "done",
  "count": 2,
  "results": [
    {"frame": 1, "start": 0.0, "end": 21.0, "frame_time": 0.0, "text": "Lesson 3 Adding Fractions\nKeep the denominator the same"},
    {"frame": 2, "start": 27.0, "end": 48.0, "frame_time": 27.0, "text": "Photosynthesis needs light\nPlants make sugar from water"}
  ],
  "text": "Lesson 3 Adding Fractions\nKeep the denominator the same\n\nPhotosynthesis needs light\nPlants make sugar from water"
}
```

`results` is what is stored for the session. While processing is running, it
holds one record per OCR'd frame, without `end`, including records with empty
`text` for a blank board and near-duplicates not merged yet. When processing
finishes, the stored records are merged and every one gets an `end`. `status`
turns `done` a moment before that rewrite, so a read right at that point can
still see unmerged records. `/board-ocr/ocr/by-time` merges in memory and
always returns records with spans, so use it for time-based reads.

### 2. Get Records by Time

- Method: `GET`
- Path: `/board-ocr/ocr/by-time`
- Header: `x-session-id` (optional, see above)
- Query parameters:

| Parameter | Required | Meaning |
|---|---|---|
| `start` | yes | Video time in seconds, `>= 0`. Alone, it asks for the moment `start`. |
| `end` | no | End of a time range in seconds, `>= start`. Omit it to ask for a single moment. |

#### Query logic

Each record covers the half-open span `[start, end)`: it holds its `start` but
not its `end`, and a record whose `end` is `null` covers everything from its
`start` on. Spans never overlap. Between two spans there may be a gap, when
the board was blank.

- **A moment `t`** (`?start=t`) returns the record on screen at `t`, that is,
  the one with `record.start <= t < record.end`.
  - At most one record is returned.
  - Nothing is returned if the board was blank at `t`, if `t` is before the
    first record, or if `t` is past the end of the video.
  - At the boundary where one record ends and the next starts, the later
    record is returned.
- **A range `[s, e]`** (`?start=s&end=e`) returns every record that was on
  screen at any moment of the range, that is, every one with
  `record.start <= e` and `record.end > s`.
  - The range includes both of its ends: a record starting exactly at `e` is
    included.
  - A record already on screen when the range begins is included, even though
    it started before `s`. Any overlap counts, however short.
  - Records are returned whole, with their own `start` and `end`, not clipped
    to the range, and in time order.
  - A range with `e == s` is the same as asking for the moment `s`.

Example, for a session with these records:

```text
  0 s            21 s      27 s            48 s
  |----- A ------|  blank  |----- B -------|
```

| Query | Returns | Why |
|---|---|---|
| `?start=0` | A | A covers `[0, 21)` |
| `?start=20.9` | A | still within A |
| `?start=21` | nothing | the board was blank |
| `?start=27` | B | B covers `[27, 48)` |
| `?start=100` | nothing | past the end of the video |
| `?start=10&end=30` | A, B | both overlap the range |
| `?start=20&end=22` | A | A overlaps the range for 1 s |
| `?start=22&end=26` | nothing | the range lies within the blank |

Response:

```json
{
  "session_id": "20260708-100000-abcd",
  "status": "done",
  "start": 10.0,
  "end": 30.0,
  "count": 2,
  "results": [
    {"frame": 1, "start": 0.0, "end": 21.0, "frame_time": 0.0, "text": "Lesson 3 Adding Fractions\nKeep the denominator the same"},
    {"frame": 2, "start": 27.0, "end": 48.0, "frame_time": 27.0, "text": "Photosynthesis needs light\nPlants make sugar from water"}
  ],
  "text": "Lesson 3 Adding Fractions\nKeep the denominator the same\n\nPhotosynthesis needs light\nPlants make sugar from water"
}
```

- `start` / `end` echo the query; for a single moment `end` equals `start`.
- `text` joins the `text` of the returned records with a blank line.
- While `status` is not `done`, the later part of the video may not be OCR'd
  yet, and the latest record has `end: null` because it is still on screen.

Errors:

| Status | When |
|---|---|
| `400` | `end` is before `start`; or no `x-session-id` and no running board OCR session |
| `404` | The session has no board OCR result |
| `422` | `start` missing or negative, `end` negative, or an invalid `x-session-id` |

### 3. Summarize the Board

- Method: `POST`
- Path: `/board-ocr/summary`
- Header: `x-session-id` (optional, see above)

Summarizes all board text of the session with the text generation model.

Response:

```json
{
  "session_id": "20260708-100000-abcd",
  "status": "done",
  "board_ocr_status": "done",
  "frames": 2,
  "board_text_chars": 111,
  "summary": "- The board introduced adding fractions ..."
}
```

- `status` is `no_board_text` with `summary: null` when no board text was
  captured.
- `board_ocr_status` is the board OCR `status` at the time of the call; if it is
  not `done`, the summary covers only the part of the video processed so far.
- `frames` is the number of stored records; `board_text_chars` is the length
  of the text sent to the model.
