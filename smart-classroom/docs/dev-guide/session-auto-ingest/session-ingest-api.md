# Session Ingest API

This reference covers the session and Content Search endpoints involved in
automatic transcript and summary indexing on Linux and Windows. For lifecycle,
configuration and edge cases, see the [Session Auto-Ingest Flow](session-ingest-flow.md).

## Services And Responses

The main Smart Classroom backend normally listens on port `8000`; session routes
use `/api/v1/sessions`. Content Search uses the configured
`content_search.host_addr` and `port` (shipped default `127.0.0.1:9011`) and its
routes start with `/api/v1/object` or `/api/v1/task`. Linux deployments can also
expose Content Search through the main backend. The examples below use direct
service addresses; accessibility depends on deployment networking.

Main backend responses are JSON, with HTTP errors such as `404`, `409` and
`503` using `{"detail": "..."}`. Content Search responses normally use an
HTTP 200 envelope with `code`, `data`, `message` and a Unix `timestamp`.
Check `code`, not just the HTTP status: `20000` is success. Schema validation
can instead return HTTP `422`.

## Endpoint Summary

| Service | Method and path | Purpose |
|---|---|---|
| Main | `POST /api/v1/sessions/register` | Register a caller-driven session and its metadata. |
| Main | `POST /api/v1/sessions/process` | Start an orchestrated session with metadata. |
| Main | `POST /api/v1/sessions/{session_id}/finalize` | Close a caller-driven session and queue missing completed artifacts. |
| Main | `GET /api/v1/sessions` | List sessions and aggregate ingest status. |
| Main | `GET /api/v1/sessions/{session_id}/status` | Session stages, metadata and stored ingest records. |
| Main | `GET /api/v1/sessions/{session_id}/ingest` | Computed aggregate and per-artifact status. |
| Main | `POST /api/v1/sessions/{session_id}/reingest` | Retry or recheck artifacts from completed stages. |
| Main | `DELETE /api/v1/sessions/{session_id}` | Delete a session after Content Search cleanup. |
| Content Search | `POST /api/v1/object/ingest-session-artifact` | Submit a session artifact for indexing. |
| Content Search | `GET /api/v1/task/query/{task_id}` | Poll the Content Search indexing task. |
| Content Search | `GET /api/v1/object/sessions/{session_id}/artifacts` | Check hashes and index presence. |
| Content Search | `DELETE /api/v1/object/sessions/{session_id}` | Remove indexed session content. |
| Content Search | `DELETE /api/v1/object/sessions/{session_id}/topics` | Remove topic-search vectors before re-segmentation. |
| Content Search | `POST /api/v1/object/qa` | Ask a question with optional session filters. |
| Content Search | `POST /api/v1/object/search` | Search indexed content with optional filters. |

## Create And Finalize A Session

`POST /register` records a session whose stages the caller runs; it does not
start the stages. First obtain `session_id` from `GET /create-session`. The
`session_name` and `tags` fields are optional and also accepted by
`POST /process`. The orchestrated `/process` validates its sources, starts the
pipeline and generates the session ID itself.

```json
{
  "session_id": "20261208-101500-1a2b",
  "stages": ["transcribe", "summarize"],
  "session_name": "Physics",
  "tags": ["grade-10", "mechanics"]
}
```

Register returns the ID, state, stages, output directory, start time and
`already_registered`. Registration and processing reject invalid stages or
metadata with HTTP `400`; `/process` can also return `429` for the concurrency
limit. A caller-driven session can be finalized with:

```http
POST /api/v1/sessions/20261208-101500-1a2b/finalize
Content-Type: application/json

{"outcome": "completed"}
```

`outcome` is `completed`, `aborted` or `failed`; `error` is optional. Finalize
returns `session_id`, `state` and `error`; it returns `404` for an unknown
session and `409` for an orchestrator-owned running session. Finalizing again
still checks for missing completed artifacts. Windows can also derive completion
of caller-driven sessions from their declared stages.

## Get Ingest Status

```http
GET /api/v1/sessions/20261208-101500-1a2b/ingest
```

Example response while the transcript is indexing:

```json
{
  "session_id": "20261208-101500-1a2b",
  "enabled": true,
  "status": "in_progress",
  "artifacts": {
    "transcript": {
      "status": "in_progress",
      "reason": null,
      "error": null,
      "attempts": 0,
      "task_id": "0892f506-4087-4d7e-b890-21303145b4ee",
      "sha256": null,
      "ingested_at": null,
      "updated_at": "2026-12-08T10:16:00+00:00"
    },
    "summary": {
      "status": "pending",
      "reason": null,
      "error": null,
      "attempts": null,
      "task_id": null,
      "sha256": null,
      "ingested_at": null,
      "updated_at": null
    }
  }
}
```

`enabled` reflects whether workers are running, not merely the config value.
Artifact statuses are `pending`, `queued`, `in_progress`, `ready`, `failed`
and `skipped`. `reason`, `error`, `attempts`, `task_id`, `sha256`, `ingested_at`
and `updated_at` may be null. Disabled artifact types are omitted. See the
[flow guide](session-ingest-flow.md#status-and-scheduling) for aggregate status
precedence. Unknown sessions return HTTP `404`.

`GET /api/v1/sessions` returns `total` and `sessions`; each summary includes
`session_name`, `tags`, `ingest` and `ingest_status`. On Windows, optional
`limit`, `offset` and `ingested_only` parameters support the session picker;
Linux's list endpoint does not implement these filters. `GET /{id}/status`
returns session metadata, stage states and stored `ingest` records.

## Retry And Delete

```http
POST /api/v1/sessions/20261208-101500-1a2b/reingest
```

Example response: `{"session_id":"20261208-101500-1a2b","queued":["transcript","summary"]}`.
The array may be empty when no completed artifact can be newly queued. Ready
artifacts are checked for a missing index, not unconditionally re-embedded.
Unknown sessions return `404`; stopped or disabled ingest workers return `409`.

`DELETE /api/v1/sessions/{session_id}` returns `session_id`, `deleted`,
`files_removed` and `index_removed`. It returns `404` for an unknown session,
`409` while the session is running or an artifact is actively ingesting, and
`503` when required index cleanup cannot be confirmed. Prefer this endpoint for
deleting a session instead of deleting its Content Search artifacts directly.

## Content Search Artifact API

The app worker normally calls this endpoint; clients should not need to submit
session files themselves. `session_id` must match
`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, `artifact` must be `transcript` or
`summary`, and `text` must be nonempty and within `DOCUMENT_MAX_MB` (default
100 MiB). `meta` is optional. The service sets `source`, `session_id`,
`artifact` and document type in its metadata.

```http
POST /api/v1/object/ingest-session-artifact
Content-Type: application/json

{
  "session_id": "20261208-101500-1a2b",
  "artifact": "transcript",
  "text": "Today's lesson covers motion and acceleration.",
  "meta": {"session_name": "Physics_20261208-101500-1a2b", "tags": ["mechanics"]}
}
```

On success, `data` contains `task_id` and `status` (`QUEUED`, `PROCESSING` or
`COMPLETED` depending on reuse). A linked duplicate can also contain `linked_to`.
Empty or oversized text returns business code `40000`, an identical artifact
already indexed at its own key returns `40901`, and a conflicting active ingest
returns `40902`. The latter codes are delivered in the response envelope, not
necessarily as HTTP errors.

`GET /api/v1/task/query/{task_id}` returns `data.task_id`, `status`, `progress`
and `result`; terminal statuses are `COMPLETED` and `FAILED`. A nonexistent
task returns HTTP `404`. The endpoint currently reports `progress: 100` even
for nonterminal tasks, so use `status` to decide when to stop polling.

`GET /api/v1/object/sessions/{session_id}/artifacts` returns an envelope whose
`data.artifacts` maps each held artifact to `{"sha256":"...","indexed":true}`;
missing artifacts are omitted. Attached artifacts report the shared asset's hash
and index state. This is separate from main-app ingest status.

`DELETE /api/v1/object/sessions/{session_id}` returns counts including
`vectors_deleted`, `files_deleted`, `assets_deleted`, `tasks_deleted`,
`assets_handed_over` and `links_removed`. Nothing indexed returns HTTP `404`;
active tasks return business code `40902`. The topics-only DELETE returns
`session_id` and `vectors_deleted`; cleanup failures use business code `50003`.

## Questions And Search

```http
POST /api/v1/object/qa
Content-Type: application/json

{
  "question": "What did the class cover?",
  "history": [],
  "filter": {"session_id": ["20261208-101500-1a2b"]}
}
```

`filter.session_id` accepts a string or list. A scoped question with selected
sessions currently queued or processing in Content Search returns business code
`40902` with `data.pending_sessions`. An unscoped question can return an answer
and sources with `warning` and `pending_sessions`. This check does not include
work waiting only in the main app queue. `POST /api/v1/object/search` accepts a
query and filters, but does not return the same server-side pending warning.
See the [Content Search API](../Content_search_API.md) for general search and QA
details.