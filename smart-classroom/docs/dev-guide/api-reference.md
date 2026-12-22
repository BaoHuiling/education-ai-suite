<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Smart Classroom API Reference

This page is the entry point for integrating with the Smart Classroom backend
on Windows and Linux. It contains:

- the services and ports each platform runs,
- conventions shared by all endpoints (session IDs, feature switches, streaming, errors),
- an index of every endpoint, with links to the detailed guide for each module,
- the full reference for the endpoints that have no separate guide: the
  session API (`/api/v1/sessions`), the audio pipeline, and the general
  endpoints.

The endpoint lists are taken from the backend source in
`smart-classroom/Windows` and `smart-classroom/Linux`.

## Services and Ports

The main backend is a FastAPI application on port `8000`. Most integrations need only this service.

| Service | Port | Windows | Linux | Notes |
|---|---|---|---|---|
| Smart Classroom backend | 8000 | Yes | Yes | Session, audio pipeline, report, VA, OCR and `/v1/chat/completions` endpoints. |
| Content Search API | 9011 | Yes | Yes | `/api/v1/object`, `/api/v1/task`, `/api/v1/system`. On Linux, call it through port 8000 (see below). |
| Grading API | 9012 | Yes | No | Disabled by default (`features.grading.enabled: false`). |
| Metrics manager | 9095 | Yes | No | Resource utilization service. The backend reads it for `/metrics`. |
| MediaMTX | 8554 (RTSP), 8888 (HLS), 8889 (WebRTC) | Yes | Yes | Stream URLs for the annotated video returned by the VA API. |

Where each service listens:

- **Windows:** the backend binds to `127.0.0.1:8000`. It accepts requests from the same machine only.
- **Linux:** the backend runs in the `app` container and is published on host port `8000`.
  The other services are internal to the Docker network. The backend proxies the
  Content Search paths (`/api/v1/object/*`, `/api/v1/task/*`, `/api/v1/system/*`) and
  the audio-analyzer realtime WebSocket (`/v1/realtime`), so clients use port `8000` only.
  See [Linux Docker Architecture](../user-guide/linux-docker-architecture.md) for the full
  container and port list.

## Conventions

### Base URL and authentication

The base URL is `http://<host>:8000`. The backend has no authentication. CORS
allows all origins. Deploy it on a trusted network only.

### Interactive API documentation

The backend serves the FastAPI-generated OpenAPI documents:

- Swagger UI: `http://<host>:8000/docs`
- OpenAPI schema: `http://<host>:8000/openapi.json`

These list only the routes mounted in the running instance. The Linux
proxy routes are not included.

### Feature switches

Endpoints belong to features that are switched on and off in the `features:`
block of `config.yaml`. Routes of a disabled feature are not mounted: requests to them
return `404`, except that on Linux a `GET` returns the web UI page (`index.html`) when the
UI is installed. Call `GET /features` to find out which features are enabled; the table in
[Endpoint Index](#endpoint-index) shows which feature owns each route.

| Feature id | Routes it mounts |
|---|---|
| `asr` | `/upload-audio`, `/transcribe`, `/devices` and `/stop-mic` (Windows), `/live-transcript` (Linux) |
| `summary` | `/summarize` |
| `mindmap` | `/mindmap` |
| `topic_segmentation` | `/content-segmentation` |
| `video_analytics` | Linux: `/upload-video`, VA pipeline routes, `/class-statistics` |
| `board_ocr` | `/board-ocr/*` (Windows) |
| `report` | `/report/*` |
| `content_search`, `qa` | Starts the Content Search services on port 9011 |
| `grading` | Starts the Grading service on port 9012 (Windows) |
| `content_gen`, `course_prep` | `/api/v1/content-gen/*` and `/api/v1/course-prep/*` |

On Windows, the VA pipeline routes and `/class-statistics` are always mounted.

### Session IDs

Most data in Smart Classroom belongs to a session: one class recording and the
outputs produced from it. All outputs of a session are saved in one directory,
`<Project.location>/<Project.name>/<session_id>/` (see `GET /project`).

- Get a new ID from `GET /create-session`, or let `POST /api/v1/sessions/process` create one.
  Generated IDs have the form `YYYYMMDD-HHMMSS-xxxx`, for example `20261208-101500-1a2b`.
- Endpoints receive the session ID in one of these ways:
  - the `X-Session-ID` header (case-insensitive; written `x-session-id` in some guides),
  - a `session_id` field in the JSON body,
  - a path parameter (`/api/v1/sessions/{session_id}/...`, `/report/{session_id}`).

  The section for each endpoint says which one it uses.
- On Windows, a session ID in a header must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`,
  because it is used as a directory name.

### Streaming responses

Long-running endpoints (`/transcribe`, `/summarize`, `/report/generate`, VA
monitoring) stream **NDJSON**: one JSON object per line, sent as each object is
produced. Read the response line by line. Do not wait for the whole body.

### Errors

Validation and processing errors use the FastAPI format:

```json
{ "detail": "stage transcribe requires audio_path" }
```

`422` means the request body or parameters do not match the schema. A few older
endpoints return `{"status": "error", "message": ...}` or `{"error": ...}`. Those
cases are noted in the endpoint sections.

## Endpoint Index

All paths are on port `8000` unless stated otherwise. The Windows and Linux columns show where each endpoint exists.

### Session orchestration

| Method | Path | Purpose | Windows | Linux | Reference |
|---|---|---|:-:|:-:|---|
| POST | `/api/v1/sessions/process` | Run a list of stages in the background | ✓ | ✓ | [below](#post-apiv1sessionsprocess) |
| GET | `/api/v1/sessions` | List sessions, newest first | ✓ | ✓ | [below](#get-apiv1sessions) |
| GET | `/api/v1/sessions/running` | List running sessions | ✓ | ✓ | [below](#get-apiv1sessionsrunning) |
| GET | `/api/v1/sessions/{session_id}/status` | Session and stage status | ✓ | ✓ | [below](#get-apiv1sessionssession_idstatus) |
| GET | `/api/v1/sessions/{session_id}/ingest` | Session artifact indexing status | ✓ | ✓ | [Session Ingest API](content-search/session-auto-ingest/session-ingest-api.md#get-ingest-status) |
| POST | `/api/v1/sessions/{session_id}/reingest` | Retry or recheck session artifacts | ✓ | ✓ | [Session Ingest API](content-search/session-auto-ingest/session-ingest-api.md#retry-and-delete) |
| POST | `/api/v1/sessions/{session_id}/cancel` | Cancel a running session | ✓ | ✓ | [below](#post-apiv1sessionssession_idcancel) |
| DELETE | `/api/v1/sessions/{session_id}` | Delete a session and its files | ✓ | ✓ | [below](#delete-apiv1sessionssession_id) |
| POST | `/api/v1/sessions/register` | Record a session whose stages the client calls one by one | ✓ | ✓ | [below](#post-apiv1sessionsregister) |
| POST | `/api/v1/sessions/{session_id}/finalize` | Close a registered session | ✓ | ✓ | [below](#post-apiv1sessionssession_idfinalize) |
| GET | `/api/v1/sessions/{session_id}/events` | Per-stage timings and errors | ✓ | – | [below](#get-apiv1sessionssession_idevents) |
| GET | `/api/v1/sessions/{session_id}/artifacts` | List stage outputs | ✓ | – | [below](#get-apiv1sessionssession_idartifacts) |
| GET | `/api/v1/sessions/{session_id}/artifacts/{stage}` | Read one stage output as text | ✓ | – | [below](#get-apiv1sessionssession_idartifactsstage) |

### Audio pipeline (stage by stage)

| Method | Path | Purpose | Windows | Linux | Reference |
|---|---|---|:-:|:-:|---|
| POST | `/upload-audio` | Upload an audio file | ✓ | ✓ | [below](#post-upload-audio) |
| POST | `/transcribe` | Transcribe audio (NDJSON stream) | ✓ | ✓ | [below](#post-transcribe) |
| GET | `/devices` | List microphone devices | ✓ | – | [below](#get-devices) |
| POST | `/stop-mic` | Stop microphone recording | ✓ | – | [below](#post-stop-mic) |
| POST | `/live-transcript` | Save a transcript produced in the browser | – | ✓ | [below](#post-live-transcript) |
| WebSocket | `/v1/realtime` | Realtime transcription (proxied to audio-analyzer) | – | ✓ | [Audio Analyzer API](https://github.com/open-edge-platform/edge-ai-libraries/blob/main/microservices/audio-analyzer/docs/user-guide/api-reference.md) |
| POST | `/summarize` | Summarize the transcript (NDJSON stream) | ✓ | ✓ | [below](#post-summarize) |
| POST | `/mindmap` | Generate a Mermaid mind map | ✓ | ✓ | [below](#post-mindmap) |
| POST | `/content-segmentation` | Split the transcript into topics | ✓ | ✓ | [below](#post-content-segmentation) |
| POST | `/search-content` | Search topics across sessions | ✓ | ✓ | [below](#post-search-content) |

### Class report

| Method | Path | Purpose | Windows | Linux | Reference |
|---|---|---|:-:|:-:|---|
| POST | `/report/generate` | Generate the class report (NDJSON stream) | ✓ | ✓ | [Report Generator API](report-generator/report-generator-api.md) |
| GET | `/report/template-fields` | Field catalog for the report | ✓ | ✓ | same |
| GET | `/report/capabilities` | Available download formats | ✓ | ✓ | same |
| POST / GET | `/report/{session_id}/mindmap-image` | Upload / fetch the mind map image | ✓ | ✓ | same |
| GET | `/report/{session_id}` | Read the report (Markdown) | ✓ | ✓ | same |
| GET | `/report/{session_id}/download` | Download as DOCX or PDF | ✓ | ✓ | same |
| POST | `/report/{session_id}/reselect` | Change selected fields without regenerating | ✓ | ✓ | same |

### Video analytics and board OCR

| Method | Path | Purpose | Windows | Linux | Reference |
|---|---|---|:-:|:-:|---|
| POST | `/upload-video` | Upload a video clip for a pipeline | – | ✓ | [VA Pipeline API](va-pipeline/va-pipeline-api.md) |
| POST | `/start-video-analytics-pipeline` | Start front/back/content pipelines | ✓ | ✓ | [VA Pipeline API](va-pipeline/va-pipeline-api.md), [VA Pipeline Guide](va-pipeline/va-pipeline-guide.md) |
| POST | `/stop-video-analytics-pipeline` | Stop pipelines | ✓ | ✓ | same |
| GET | `/monitor-video-analytics-pipeline` | Pipeline status (NDJSON stream) | ✓ | ✓ | same |
| GET | `/class-statistics` | Student count, stand-up and hand-raise statistics | ✓ | ✓ | same, and [Class Statistics](va-pipeline/class-statistics.md) |
| GET | `/check-recorded-videos` | Which recorded videos a session has | ✓ | ✓ | [below](#get-check-recorded-videos) |
| GET | `/recorded-video/{videoType}` | Stream a recorded video | ✓ | ✓ | [below](#get-recorded-videovideotype) |
| GET | `/board-ocr/ocr` | Board OCR records of a session | ✓ | – | [Board OCR API](board-ocr/board-ocr-api.md) |
| GET | `/board-ocr/ocr/by-time` | Board OCR records for a time or range | ✓ | – | same |
| POST | `/board-ocr/summary` | Summarize the board content | ✓ | – | same |

### Course preparation

| Method | Path | Purpose | Windows | Linux | Reference |
|---|---|---|:-:|:-:|---|
| GET | `/api/v1/course-prep/capabilities` | Supported formats, limits and defaults | ✓ | ✓ | [Course Preparation API](course-prep/course-prep-api.md#general) |
| POST / GET | `/api/v1/course-prep/courses` | Create / list courses | ✓ | ✓ | [Courses](course-prep/course-prep-api.md#courses) |
| GET / PATCH / DELETE | `/api/v1/course-prep/courses/{course_id}` | Read, update, delete a course | ✓ | ✓ | same |
| POST / GET | `/api/v1/course-prep/courses/{course_id}/materials` | Upload / list materials | ✓ | ✓ | [Materials](course-prep/course-prep-api.md#materials) |
| GET / DELETE | `/api/v1/course-prep/courses/{course_id}/materials/{material_id}[/text]` | Preview text / delete a material | ✓ | ✓ | same |
| GET / PUT | `/api/v1/course-prep/courses/{course_id}/outline` | Read / save the topic outline | ✓ | ✓ | [Outline](course-prep/course-prep-api.md#outline) |
| GET | `/api/v1/course-prep/courses/{course_id}/outputs` | Status of each output | ✓ | ✓ | [Outputs](course-prep/course-prep-api.md#outputs-drafts) |
| GET / PUT | `/api/v1/course-prep/courses/{course_id}/outputs/{kind}` | Read / save an edited draft | ✓ | ✓ | same |
| POST | `/api/v1/course-prep/courses/{course_id}/outputs/{kind}/revert` | Restore the original draft | ✓ | ✓ | same |
| POST | `/api/v1/course-prep/courses/{course_id}/outputs/{kind}/regenerate` | Regenerate one output | ✓ | ✓ | same |
| GET | `/api/v1/course-prep/courses/{course_id}/outputs/{kind}/export` | Download one output (docx, md, pdf) | ✓ | ✓ | [Export](course-prep/course-prep-api.md#export) |
| GET | `/api/v1/course-prep/courses/{course_id}/export` | Download all outputs as a zip | ✓ | ✓ | same |
| GET | `/api/v1/content-gen/capabilities` | Same as course-prep capabilities | ✓ | ✓ | [Generation jobs](course-prep/course-prep-api.md#generation-jobs) |
| POST | `/api/v1/content-gen/jobs` | Start a generation job | ✓ | ✓ | same |
| GET | `/api/v1/content-gen/jobs/{job_id}` | Job status | ✓ | ✓ | same |
| GET | `/api/v1/content-gen/jobs/{job_id}/events` | Job progress (NDJSON stream) | ✓ | ✓ | same |
| POST | `/api/v1/content-gen/jobs/{job_id}/cancel` | Cancel a job | ✓ | ✓ | same |

### Document OCR

| Method | Path | Purpose | Windows | Linux | Reference |
|---|---|---|:-:|:-:|---|
| POST | `/ocr/detect-file` | Check whether a PDF has a text layer | ✓ | ✓ | [below](#post-ocrdetect-file) |
| POST | `/ocr/extract-text` | Extract text from a PDF or image | ✓ | ✓ | [below](#post-ocrextract-text) |

### Model serving

| Method | Path | Purpose | Windows | Linux | Reference |
|---|---|---|:-:|:-:|---|
| POST | `/v1/chat/completions` | OpenAI-compatible chat completions on the loaded VLM/LLM | ✓ | ✓ | [VLM and LLM Serving Guide](../user-guide/vlm-llm-serving/serving-guide.md) |

### System, configuration and monitoring

| Method | Path | Purpose | Windows | Linux | Reference |
|---|---|---|:-:|:-:|---|
| GET | `/health` | Backend and model status | ✓ | ✓ | [below](#get-health) |
| GET | `/create-session` | Generate a session ID | ✓ | ✓ | [below](#get-create-session) |
| GET | `/features` | Enabled features and their routes | ✓ | ✓ | [below](#get-features) |
| GET / POST | `/project` | Read / update the project settings | ✓ | ✓ | [below](#get-project-and-post-project) |
| GET | `/platform-info` | Hardware and model information | ✓ | ✓ | [below](#get-platform-info) |
| GET | `/performance-metrics` | Processing metrics of a session | ✓ | ✓ | [below](#get-performance-metrics) |
| GET | `/metrics` | Resource utilization time series | ✓ | ✓ | [below](#get-metrics), [Metrics Manager (Windows)](metrics-manager/metrics-manager-windows.md) |
| POST | `/start-monitoring` | Start utilization logging for a session | ✓ | – | [below](#post-start-monitoring-and-post-stop-monitoring) |
| POST | `/stop-monitoring` | Stop utilization logging | ✓ | – | same |
| GET | `/processing-stats` | Per-stage processing time records | ✓ | – | [Processing Time Statistics](processing-time-statistics/processing-time-statistics.md) |
| POST | `/mark-video-usage` | Mark a session as having video | ✓ | ✓ | [below](#post-mark-video-usage) |
| POST | `/store-video-duration` | Record the video duration of a session | ✓ | ✓ | [below](#post-store-video-duration-and-post-store-audio-duration) |
| POST | `/store-audio-duration` | Record the audio duration of a session | ✓ | ✓ | same |

### Other services

| Service | Platforms | Reference |
|---|---|---|
| Content Search (`:9011`; Linux through `:8000`) | Windows, Linux | [Content Search API](content-search/Content_search_API.md), [Session Ingest API](content-search/session-auto-ingest/session-ingest-api.md), plus [File Ingest and Retrieve](content-search/file_ingest_and_retrieve/API_GUIDE.md), [Video Preprocess](content-search/video_preprocess/API_GUIDE.md) and [VLM Serving](content-search/vlm_openvino_serving/API_GUIDE.md) for the internal services |
| Grading (`:9012`) | Windows | [Grading API](grading/API_GUIDE.md) |

---

## Session API

`/api/v1/sessions` manages the post-class pipeline of a session. Run it in one of two ways:

- **Orchestrated:** `POST /api/v1/sessions/process` creates the session and runs the
  requested stages in a background thread. Poll `GET .../status` until the session
  reaches a terminal state, then read the outputs.
- **Client-driven (Windows only):** the client calls the stage endpoints
  (`/transcribe`, `/summarize`, …) itself, to show results as they stream.
  `POST /api/v1/sessions/register` records the session first, so it shows in the
  session history with the same status fields. `POST .../finalize` closes it when the
  client is done.

### Stages

| Stage | Feature | Input | Runs after | Windows name | Linux name |
|---|---|---|---|---|---|
| Transcription | `asr` | `audio_path` | – | `transcribe` | `transcribe` |
| Summary | `summary` | transcript | transcription | `summarize` | `summarize` |
| Mind map | `mindmap` | summary | summary | `mindmap` | `mindmap` |
| Video analytics | `video_analytics` | `video_sources` | – (parallel with the audio stages) | `va` | `video_analytics` (see note) |
| Topic segmentation | `topic_segmentation` | transcript | transcription, summary, mind map, video analytics | `segmentation` | `segmentation` |
| Class report | `report` | all of the above | segmentation | `report` | – |

Notes:

- Stage names differ between the platforms: video analytics is `va` on Windows and `video_analytics` on Linux.
- On Linux, `process` runs only the audio stages (`transcribe`, `summarize`, `mindmap`,
  `segmentation`). It accepts `video_analytics` but does not start video
  analytics; start the pipelines with the [VA Pipeline API](va-pipeline/va-pipeline-api.md).
  On Linux, generate the report with `POST /report/generate`.
- The backend does not add a stage's dependencies to the list for you. List all the
  stages you need, for example `["transcribe", "summarize", "mindmap"]` for a mind map.

### Status values

| Field | Values |
|---|---|
| Session `state` | `pending`, `running`, `completed`, `failed`, `cancelled`. `completed`, `failed` and `cancelled` are terminal. |
| Stage status (in `stages`) | `pending`, `running`, `done`, `failed`, `skipped` (not requested). Windows also uses `interrupted`. |

`stages` always lists every stage of the platform; stages that were not
requested have the status `skipped`. If the backend restarts while a session is
running, the session ends as `failed` with
`error: "process interrupted (restart)"`.

### POST /api/v1/sessions/process

Creates a session and runs the requested stages in the background. Returns immediately.

**Request body**

| Field | Type | Required | Description |
|---|---|---|---|
| `stages` | string[] | Yes | Stage names from [Stages](#stages). Must not be empty. |
| `audio_path` | string | If `transcribe` is requested | Path of an audio file **on the server**, for example the `path` returned by `POST /upload-audio`. |
| `video_sources` | object | If `va` is requested (Windows) | Map of pipeline name to source. Names are `front`, `back`, `content` (`board` is an alias of `content`). A source is a file path on the server or an `rtsp://` URL. |

```bash
curl -X POST http://127.0.0.1:8000/api/v1/sessions/process \
  -H "Content-Type: application/json" \
  -d '{
        "stages": ["transcribe", "summarize", "mindmap"],
        "audio_path": "C:/data/lesson.wav"
      }'
```

**Response `200`**

```json
{
  "session_id": "20261208-101500-1a2b",
  "stages": {"transcribe": "pending", "summarize": "pending", "mindmap": "pending",
             "va": "skipped", "segmentation": "skipped", "report": "skipped"},
  "output_dir": "C:\\...\\storage\\smart-classroom\\20261208-101500-1a2b",
  "started_at": "2026-12-08T02:15:00+00:00"
}
```

**Errors**

| Status | When |
|---|---|
| `400` | `stages` empty; unknown stage name; `transcribe` without `audio_path`; a file in `audio_path` or `video_sources` does not exist; unknown video source name (Windows). |
| `429` | Two sessions are already being processed. At most two orchestrated sessions run at the same time. |

### GET /api/v1/sessions

Lists sessions, newest first.

| Query parameter | Platforms | Description |
|---|---|---|
| `limit` | Windows | 1–200. If omitted, all sessions are returned. |
| `offset` | Windows | Number of sessions to skip. Default `0`. |

**Response `200`**

```json
{
  "total": 42,
  "sessions": [
    {
      "session_id": "20261208-101500-1a2b",
      "state": "completed",
      "current_stage": null,
      "stages": {"transcribe": "done", "summarize": "done", "mindmap": "done"},
      "sources": {"audio": "lesson.wav", "video": {"back": "back.mp4"}},
      "error": null,
      "started_at": "2026-12-08T02:15:00+00:00",
      "updated_at": "2026-12-08T02:21:37+00:00"
    }
  ]
}
```

`total` is the number of sessions in the database, not the length of this page.
Timestamps are ISO 8601 in UTC.
`sources` contains file names only. The Linux response has no `error` field.

### GET /api/v1/sessions/running

Lists the sessions whose `state` is `running`, in the same format as `GET /api/v1/sessions`.

### GET /api/v1/sessions/{session_id}/status

Returns the current state of one session. Poll this endpoint to follow an orchestrated run.

**Response `200`**

```json
{
  "session_id": "20261208-101500-1a2b",
  "state": "running",
  "current_stage": "summarize",
  "stages": {"transcribe": "done", "summarize": "running", "mindmap": "pending",
             "va": "skipped", "segmentation": "skipped", "report": "skipped"},
  "sources": {"audio": "lesson.wav"},
  "output_dir": "C:\\...\\storage\\smart-classroom\\20261208-101500-1a2b",
  "error": null,
  "started_at": "2026-12-08T02:15:00+00:00",
  "updated_at": "2026-12-08T02:17:02+00:00"
}
```

**Errors:** `404` if the session does not exist.

### POST /api/v1/sessions/{session_id}/cancel

Requests cancellation of a running orchestrated session. The current stage
finishes, the remaining stages are not started, and the session ends as
`cancelled`. On Windows, running VA pipelines are stopped.

**Response `200`:** `{"session_id": "...", "cancelled": true}`

**Errors**

| Status | When |
|---|---|
| `404` | The session does not exist. |
| `409` | The session is not running, or (Windows) it is a client-driven session; stop those where they were started. |

### DELETE /api/v1/sessions/{session_id}

Deletes the session record and its output directory.

**Response `200`:** `{"session_id": "...", "deleted": true, "files_removed": true}`.
`files_removed` is `false` if the session had no output directory.

**Errors:** `404` if the session does not exist; `409` if it is running; `500` if
the record was deleted but the files could not be removed.

### POST /api/v1/sessions/register

*Windows only.* Records a client-driven session without starting any processing.
Call it before calling the stage endpoints yourself.

**Request body**

| Field | Type | Required | Description |
|---|---|---|---|
| `session_id` | string | Yes | An ID returned by `GET /create-session`. Other IDs are rejected. |
| `stages` | string[] | Yes | Stages the client is going to run. |
| `audio_path` | string | No | Recorded as the session source. |
| `video_sources` | object | No | Recorded as the session source. |

**Response `200`**

```json
{
  "session_id": "20261208-101500-1a2b",
  "state": "running",
  "stages": {"transcribe": "pending", "summarize": "pending", "...": "skipped"},
  "output_dir": "C:\\...\\20261208-101500-1a2b",
  "started_at": "2026-12-08T02:15:00+00:00",
  "already_registered": false
}
```

The call is idempotent. If the session is already registered, nothing changes
and `already_registered` is `true`.

**Errors:** `400` if the ID was not generated by the server, `stages` is empty, or a stage name is unknown.

As each stage endpoint (`/transcribe`, `/summarize`, `/mindmap`,
`/content-segmentation`, the VA pipeline) runs, it updates that stage's status in the session.

### POST /api/v1/sessions/{session_id}/finalize

*Windows only.* Closes a client-driven session.

**Request body**

| Field | Type | Required | Description |
|---|---|---|---|
| `outcome` | string | No | `completed` (default), `aborted` (the client went away before the run finished) or `failed`. |
| `error` | string | No | Reason recorded with `aborted` or `failed`. |

**Response `200`:** `{"session_id": "...", "state": "completed", "error": null}`

If the session is already in a terminal state, its state is returned unchanged.
An `aborted` or `failed` outcome sets the state to `failed`.

**Errors:** `404` if the session does not exist; `409` if the session is
orchestrated (`process`); those sessions close themselves.

### GET /api/v1/sessions/{session_id}/events

*Windows only.* Returns the start time, end time, duration and error of each stage
run, read from `<session>/logs/stage_events.jsonl`.

**Response `200`**

```json
{
  "session_id": "20261208-101500-1a2b",
  "events": [
    {
      "session_id": "20261208-101500-1a2b",
      "stage": "transcribe",
      "status": "done",
      "started_at": "2026-12-08T02:15:01+00:00",
      "ended_at": "2026-12-08T02:16:40+00:00",
      "duration_sec": 99.2,
      "error_class": null,
      "error_detail": null
    }
  ]
}
```

**Errors:** `404` if the session does not exist.

### GET /api/v1/sessions/{session_id}/artifacts

*Windows only.* Lists the stage outputs that exist on disk. Stages that did not run are left out.

| `stage` | `kind` | File |
|---|---|---|
| `transcribe` | `transcript` | `raw/transcription.txt` |
| `summarize` | `markdown` | `result/summary.md` |
| `mindmap` | `mindmap` | `result/mindmap.mmd` (Mermaid) |
| `va` | `stats` | `raw/va/class_statistics.json` |
| `segmentation` | `topics` | `result/topics.json` |
| `report` | `markdown` | `result/class_report.md` |

**Response `200`**

```json
{
  "session_id": "20261208-101500-1a2b",
  "artifacts": [
    {"stage": "transcribe", "kind": "transcript", "filename": "transcription.txt", "size_bytes": 18234},
    {"stage": "summarize", "kind": "markdown", "filename": "summary.md", "size_bytes": 2310}
  ]
}
```

### GET /api/v1/sessions/{session_id}/artifacts/{stage}

*Windows only.* Returns one stage output as text.

| Query | Description |
|---|---|
| `timestamps` | `true` returns `transcription_ts.txt` instead of `transcription.txt`: every line starts with `[start-end]` in seconds. Only for the `transcribe` stage. Default `false`. |

**Response `200`:** the fields of the artifact list entry, plus:

| Field | Description |
|---|---|
| `session_id` | Session ID. |
| `content` | File content (UTF-8). At most 2 MiB. |
| `truncated` | `true` if the file is larger than 2 MiB and `content` was cut. |

**Errors:** `404` if the session does not exist, the stage has no output listed
above, the file has not been written, or `timestamps=true` is used with a stage
other than `transcribe`.

---

## Audio Pipeline Endpoints

The client calls these endpoints one at a time. On Windows, each call updates the stage status of
the session (see [Session API](#session-api)). Every call works on a session ID, and its outputs are
written to that session's directory.

Typical order:

1. `GET /create-session` → `session-id`
2. (Windows, optional) `POST /api/v1/sessions/register`
3. `POST /upload-audio` → `path`
4. `POST /transcribe` with `X-Session-ID` and `audio_filename = path`
5. `POST /summarize`, then `POST /mindmap`, then `POST /content-segmentation`, each with `session_id`
6. (Windows) `POST /api/v1/sessions/{session_id}/finalize`

### POST /upload-audio

Uploads an audio file to `<Project.location>/<Project.name>/audio/`.

- Content-Type: `multipart/form-data`, field `file`.
- Allowed extensions and maximum size are set by `audio_util.allowed_extensions` and
  `audio_util.max_size_mb` in `config.yaml`.

```bash
curl -X POST http://127.0.0.1:8000/upload-audio -F "file=@lesson.wav"
```

**Response `201`**

```json
{"filename": "lesson.wav", "message": "File uploaded successfully", "path": "storage/smart-classroom/audio/lesson.wav"}
```

**Errors:** `400` `{"status": "error", "message": "Invalid file type" | "File too large" | "No filename provided"}`; `500` on other failures.

### POST /transcribe

Transcribes an audio file, or (Windows) a microphone, and streams the result.

| Header | Required | Description |
|---|---|---|
| `X-Session-ID` | No | Session to write to. If omitted, a new session ID is created. The ID used is returned in the `X-Session-ID` response header. |

**Request body**

| Field | Type | Required | Description |
|---|---|---|---|
| `audio_filename` | string | Yes | Server path of the audio file (the `path` from `/upload-audio`). Not used for microphone input. |
| `source_type` | string | No | `audio_file` (default) or `microphone` (Windows; records from `Project.microphone`, see `/devices` and `/project`). |

**Response `200`:** NDJSON stream. Each chunk of audio produces one line:

```json
{"chunk_index": 0, "start_time": 0.0, "end_time": 28.4,
 "text": "Good morning everyone.\n",
 "segments": [{"speaker": "TEACHER", "text": "Good morning everyone.", "start": 0.0, "end": 1.8}]}
```

The last line has `"event": "final"`, together with speaker statistics. The transcript
is saved to `<session>/raw/transcription.txt`. On Windows, chunk lines also include
`chunk_path`. If every chunk fails, the stream ends early and the stage is recorded as
`failed`.

### GET /devices

*Windows only.* Lists the DirectShow audio input devices.

**Response `200`:** `{"devices": ["audio=Microphone Array (Realtek(R) Audio)"]}`

Set the device as `Project.microphone` with `POST /project`, without the `audio=` prefix.

### POST /stop-mic

*Windows only.* Stops microphone recording for a session.

| Query parameter | Required | Description |
|---|---|---|
| `session_id` | Yes | The session that is recording. |

**Response `200`:** `{"status": "stopped", "message": "..."}`, or `{"status": "idle", ...}` if no recording was running.

### POST /live-transcript

*Linux only.* On Linux, browser microphone capture is transcribed over the
`/v1/realtime` WebSocket. This endpoint saves the final segments to the session
transcript files, so later stages can read them as they do a file transcript.

**Request body**

| Field | Type | Required | Description |
|---|---|---|---|
| `session_id` | string | Yes | Session to write to. |
| `segments` | object[] | Yes | Transcript segments. Must not be empty. |
| `language` | string | No | Detected language. |

**Errors:** `400` if `segments` is empty.

### POST /summarize

Summarizes the session transcript and streams the summary.

**Request body:** `{"session_id": "20261208-101500-1a2b"}`

**Response `200`:** NDJSON stream.

- Text: `{"token": "## Overview\n", "error": ""}`. Join the `token` values to get the
  Markdown summary, which is also saved to `<session>/result/summary.md`.
- Progress, for long transcripts summarized in parts: `{"token": "", "error": "", "event": "progress", "stage": "map", "chunk": 2, "chunks": 5}`.
- Error: `{"token": "", "error": "[ERROR]: ..."}`. The stream ends after this line.
- (Windows) `{"token": "", "error": "", "board_ocr_partial": true}`: board OCR was still
  running, so the summary used only part of the board content.

### POST /mindmap

Generates a mind map from the session summary. Run `/summarize` first.

**Request body:** `{"session_id": "20261208-101500-1a2b"}`

**Response `200`:** `{"mindmap": "mindmap\n  root((Photosynthesis))\n    ...", "error": ""}`. The value is
Mermaid source, also saved to `<session>/result/mindmap.mmd`.

**Errors:** `500` `{"detail": "Mindmap generation failed: ..."}`

### POST /content-segmentation

Splits the transcript into topics with start and end times. The topics are saved to
`<session>/result/topics.json` and indexed in Content Search, which makes them
searchable with `/search-content`. Requires the `content_search` feature.

**Request body:** `{"session_id": "20261208-101500-1a2b"}`

**Response `200`**

- Windows: `{"session_id": "...", "warnings": [...]}`. `warnings` lists inputs that
  were shortened because they exceeded the model context.
- Linux: `{"session_id": "..."}`

Read the topics with `GET /api/v1/sessions/{session_id}/artifacts/segmentation` (Windows) or from the session directory.

**Errors**

| Status | When |
|---|---|
| `400` | The audio and video durations recorded for the session (`/store-audio-duration`, `/store-video-duration`) differ by more than 10%. |
| `500` | `{"detail": "content segmentation failed: ..."}` |

### POST /search-content

Searches the topics indexed by `/content-segmentation`, across all sessions.

**Request body**

| Field | Type | Required | Description |
|---|---|---|---|
| `session_id` | string | Yes | Returned in the response; does not limit the search. |
| `query` | string | Yes | Search text. |
| `top_k` | integer | No | Maximum results. Default `5`. |

**Response `200`**

```json
{
  "session_id": "20261208-101500-1a2b",
  "query": "light reaction",
  "results": [
    {"score": 0.82, "session_id": "20261208-101500-1a2b", "topic": "Light-dependent reactions",
     "start_time": 312.0, "end_time": 540.5, "text": "..."}
  ]
}
```

If Content Search cannot be reached, `results` is an empty list.

---

## General Endpoints

### GET /health

**Response `200`:** `{"status": "ok", "hub": {...}}`. `hub` gives the state of each
model capability (`state`, `loaded`, `provider`, `device`, ...). On Linux, the
container health check uses this endpoint.

### GET /create-session

**Response `200`:** `{"session-id": "20261208-101500-1a2b"}`. The key contains a hyphen.

### GET /features

Lists the enabled features in dependency order, with the routes each one serves.

**Response `200`**

```json
{
  "features": [
    {"id": "asr", "chunking": true, "diarization": true,
     "endpoints": {"upload_audio": "/upload-audio", "transcribe": "/transcribe"},
     "dependency": [], "requires": ["asr"], "stage": "transcribe"}
  ]
}
```

Fields other than `id`, `endpoints`, `dependency` and `requires` depend on the feature.
Linux descriptors have no `stage` field. Returns `503` with `{"features": []}` while the
backend is still starting.

### GET /project and POST /project

Read or update the `Project` section of `runtime_config.yaml`. This section controls where session data is stored.

| Field | Type | Description |
|---|---|---|
| `name` | string | Project name. Sessions are stored in `<location>/<name>/`. |
| `location` | string | Storage root directory. |
| `microphone` | string | (Windows) Microphone device name for `source_type: microphone`. |

`POST` requires `name` and `location`; `microphone` is optional. It returns the updated section.

### GET /platform-info

Returns the hardware and the configured models, as shown in the UI's platform panel:
`Processor`, `Memory`, `Storage`, `iGPU`, `NPU`, `asr_model`, `summarizer_model`.
Returns `500` `{"error": "Error fetching platform info"}` on failure.

### GET /performance-metrics

Returns the latest values from the session's `logs/performance_metrics.csv`, grouped by
metric group. Returns `{}` if nothing has been recorded.

| Header | Required | Description |
|---|---|---|
| `X-Session-ID` | Yes | Session ID. |

The header `session_id` (with an underscore) is still accepted for older clients. Do not
use it in new code: proxies such as nginx drop header names with underscores by default.

**Errors:** `400` `{"error": "Missing required header: X-Session-ID"}`; `500` if the metrics cannot be read.

### GET /metrics

Resource utilization (CPU, GPU, NPU, memory, power) over time.

- **Windows:** send `X-Session-ID`. The data is the session's utilization log,
  recorded between `POST /start-monitoring` and `POST /stop-monitoring`, as column
  series. Pass the `cursor` from the previous response as the `cursor` query parameter
  to receive only new rows. Large responses are gzip-compressed when the client sends
  `Accept-Encoding: gzip`. Without `X-Session-ID`, an empty payload is returned. See
  [Metrics Manager (Windows)](metrics-manager/metrics-manager-windows.md).
- **Linux:** no parameters. Returns the current window collected by the
  `metrics-collector` container, which runs all the time.

### POST /start-monitoring and POST /stop-monitoring

*Windows only.* `start-monitoring` starts writing utilization logs for the session in
`X-Session-ID` to `<session>/logs/utilization_logs/`. `stop-monitoring` stops logging.
Both return `{"status": "success", "message": "..."}`.

### POST /mark-video-usage

Marks the session in `X-Session-ID` as having video. Used by the class report.
This flag and the durations below are held in memory and are lost when the backend restarts.

**Response `200`:** `{"status": "success", "message": "Video usage marked for session"}`. **Errors:** `400` without the header.

### POST /store-video-duration and POST /store-audio-duration

Record the media duration of the session in `X-Session-ID`. The class report uses them,
and `/content-segmentation` checks that the two durations match. Each call also marks the
session as having audio or video.

**Request body:** `{"duration": 2712.5}` (seconds, greater than 0).

**Errors:** `400` without the header or with a duration of 0 or less.

### GET /check-recorded-videos

Shows which recorded videos exist for the session in `X-Session-ID`, and the one the UI plays (the first that exists, in the order back, board, front).

**Response `200`**

```json
{
  "session_id": "20261208-101500-1a2b",
  "back": ".../back.mp4", "board": ".../content.mp4", "front": null,
  "selected_video": "back", "selected_path": ".../back.mp4"
}
```

If the session directory does not exist, all values are `null` and `message` is `"No session path found"`.

### GET /recorded-video/{videoType}

Streams a recorded video (`video/mp4`, supports HTTP range requests).

- `videoType`: `back`, `board` or `front`.
- Session: `X-Session-ID` header or `?session_id=` query parameter. The query
  parameter makes it usable as the `src` of an HTML `<video>` element.

**Errors:** `400` for a missing session or an invalid `videoType`; `404` if the file does not exist.

### POST /ocr/detect-file

Checks whether an uploaded PDF has a text layer or must be OCR'd.

- Content-Type: `multipart/form-data`, field `file` (`.pdf`).

**Response `200`:** `{"code": 200, "data": {"is_digital": true}, "message": "...", "timestamp": 1765160100}`

### POST /ocr/extract-text

Extracts text from a PDF or image (`.pdf`, `.png`, `.jpg`, `.jpeg`, `.bmp`, `.tiff`).

- Content-Type: `multipart/form-data`, field `file`.
- Optional `X-Session-ID` header: the text is also saved as `ocr_result.txt` in the session.

**Response `200`**

```json
{
  "code": 200,
  "data": {"status": "SUCCESS", "input_file": "notes.pdf", "text": "...", "result_file": ".../ocr_result.txt"},
  "message": "...",
  "timestamp": 1765160100
}
```

**Errors:** `400` for a missing file or an unsupported type; `500` on processing errors.

---

## Platform Differences

| Area | Windows | Linux |
|---|---|---|
| Deployment | Desktop application; backend on `127.0.0.1:8000` | Docker Compose; backend published on host port `8000` |
| Session API | All 11 endpoints | `process`, list, `running`, `status`, `cancel`, `delete` only |
| `process` stages | `transcribe`, `summarize`, `mindmap`, `va`, `segmentation`, `report` | `transcribe`, `summarize`, `mindmap`, `segmentation` (`video_analytics` is accepted but not run) |
| Live microphone | Server-side recording (`source_type: microphone`, `/devices`, `/stop-mic`) | Browser capture over `/v1/realtime`, saved with `/live-transcript` |
| Video upload | Sources are server file paths or RTSP URLs | `POST /upload-video`, then use the returned path |
| Board OCR | `/board-ocr/*` | Not available |
| Grading | Port 9012 (disabled by default) | Not available |
| Monitoring | `/start-monitoring`, `/stop-monitoring`, per-session `/metrics` | `/metrics` from the `metrics-collector` container |
| Processing statistics | `/processing-stats` | Not available |
| Content Search | Port 9011 directly | Through port 8000 (proxy) |
