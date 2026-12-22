# Session Auto-Ingest Flow

Session auto-ingest makes a class session's transcript and summary searchable in
Content Search without requiring a manual upload. Each artifact is queued when
its corresponding processing stage completes, so transcript indexing can start
before summary generation finishes.

This guide covers the Linux and Windows implementations. See the
[Session Ingest API](session-ingest-api.md) for request and response details.

## Processing Flow

1. A session is created or registered with its session metadata.
2. The transcription and summarization stages produce their respective files.
3. When a stage completes successfully, the stage tracker asks the session ingest
   service to queue the corresponding artifact.
4. Background workers submit artifacts to Content Search, where they are
   chunked, embedded, and indexed.
5. Per-artifact progress is stored with the session and exposed to clients.

The queue is in memory; session ingest status is persisted in the session store.
See the [session ingest service](../../../../Linux/services/session_ingest_service.py)
and [stage tracker](../../../../Linux/utils/stage_tracker.py) for the Linux
implementation.

```mermaid
sequenceDiagram
   participant Pipeline as Session pipeline
   participant Tracker as Stage tracker
   participant Worker as Ingest worker
   participant Store as Session store
   participant CS as Content Search
   Pipeline->>Tracker: transcribe or summarize completes
   Tracker->>Worker: on_stage_done(session_id, stage)
   Worker->>Store: record queued status
   Worker->>Worker: read artifact and check content hash
   Worker->>CS: submit artifact or verify existing index
   CS-->>Worker: task ID or existing content
   Worker->>CS: poll task until completed or failed
   Worker->>Store: record status, hash, task and error
```

The stage hook runs only for successful stages and cannot fail the stage itself.
It waits for pending storage writes before queueing. Finalization and the
orchestrator also call `enqueue_missing` as a safety net for completed stages.
Windows additionally checks for completed stages when deriving session state.
Only tracked sessions participate; a stage completion alone does not create one.

## Artifacts And Metadata

| Artifact | Stage | Session file | Content Search object key |
|---|---|---|---|
| Transcript | `transcribe` | `raw/transcription.txt` | `class-sessions/{session_id}/transcript.txt` |
| Summary | `summarize` | `result/summary.md` | `class-sessions/{session_id}/summary.md` |

Session files are relative to `<Project.location>/<Project.name>/<session_id>/`.
Content Search uses its chunked document ingest pipeline, not the single-vector
`ingest-text` path used by topic segmentation. Topic vectors are a separate
indexing flow; re-segmentation first removes old topic vectors and stops if that
cleanup cannot be confirmed.

The indexed metadata includes `source: class-session`, `session_id`,
`session_name`, project name, artifact type, tags and `ingested_at`. A supplied
name is stored as `{name}_{session_id}`; an empty name gets an ID and timestamp
label. Session IDs, not names, distinguish sessions. Names are trimmed, stripped
of control characters and limited to 128 characters; tags are trimmed,
deduplicated and limited to 20 tags of 64 characters each. The UI shows name and
tag fields when session ingest is enabled.

## Status And Scheduling

Each enabled artifact can report `pending`, `queued`, `in_progress`, `ready`,
`failed` or `skipped`. The session-level status is the first matching row:

| Order | Condition | Session status |
|---|---|---|
| 1 | Any artifact is queued or in progress | `in_progress` |
| 2 | Any artifact failed | `failed` |
| 3 | Any artifact has a recorded indexed hash | `ready` |
| 4 | All enabled artifacts are skipped | `skipped` |
| 5 | None of the above | `pending` |

Consequently, a session can be `ready` while another artifact is still pending,
and an unchanged artifact can be `skipped` while its retained hash makes the
session `ready`. Check individual artifacts when completeness matters. A stage
that was skipped or failed, or never produced an artifact before the session
became terminal, is reported as skipped with a reason.

Workers prioritize queued transcripts over summaries; already-running work is
not preempted. The default is one worker. Content Search also limits concurrent
session-artifact tasks. Workers poll submitted tasks every two seconds, with a
30-minute timeout. Failed attempts use exponential delays of 5, 10, 20 seconds,
etc., up to the configured retry count. A connection error or HTTP 502, 503 or
504 instead requeues after 30 seconds without consuming a retry. Other errors,
including task failures and business errors, follow the normal retry policy.

## Scenarios

| Scenario | Behavior |
|---|---|
| Transcript finishes before summary | Transcript indexing can begin immediately; the summary is queued independently on successful completion. |
| Stage skipped, failed or interrupted | The stage hook does not queue that artifact. Other successfully completed artifacts can still be indexed, including after a failed or aborted session. |
| Missing or empty file | The artifact is skipped with reason `missing` or `empty`. |
| Artifact disabled | Its switch prevents enqueueing and excludes it from the per-artifact status response. Disabling all artifacts leaves the aggregate `pending`. |
| Unchanged artifact | The worker compares its SHA-256 with the stored hash and verifies Content Search still has that hash indexed. If so, it skips with `unchanged`; otherwise it submits the artifact again. |
| Changed artifact | Content Search replaces the earlier index for that session's stable object key. |
| Identical content already indexed elsewhere | Content Search attaches the session to the existing asset and updates vector metadata so session and tag filters can find it without re-embedding. If that asset is still indexing, the request reports an indexing conflict. |
| Same artifact already in flight | Identical content reuses the active Content Search task; different content returns business code `40902` and the worker retries. |
| Content Search unavailable or task fails | The worker retries as described above. After ordinary retries are exhausted, the artifact is `failed`; use re-ingest to retry completed stages. |
| Application or Content Search restarts | The app requeues persisted `queued` and `in_progress` artifacts when workers start. Content Search marks its own interrupted queued or processing tasks failed at startup, allowing the app worker to retry. |
| Re-ingest requested | Finished stages not already queued or running are queued, including `ready` artifacts for an index-presence check. It does not force re-embedding unchanged content that is still indexed. |
| Scoped question during indexing | Content Search QA returns business code `40902` and pending session IDs for selected sessions with queued or processing Content Search tasks. Unscoped QA can answer with a warning and pending IDs. Search has no equivalent server-side pending signal; the UI performs its own check. |
| Delete session | The main API rejects a running or actively ingesting session. It requests index cleanup first and returns 503 if cleanup of recorded ingest cannot be confirmed. Content Search removes session and topic vectors, artifacts and task records, detaching or handing over shared assets as needed. |

QA's pending check sees Content Search tasks, not artifacts that are only
waiting in the main application's queue. Consult session ingest status as well
when deciding whether a result is complete. A queued main-app artifact is not by
itself the `in_progress` deletion guard; Content Search independently rejects
deletion when it has queued or processing tasks for the session.

## Configuration

Both platforms use the following settings under `content_search` in `config.yaml`:

| Setting | Default | Effect |
|---|---|---|
| `session_ingest.enabled` | `true` | Start session ingest workers when Content Search is enabled. |
| `session_ingest.transcript` / `summary` | `true` | Enable each artifact independently. |
| `session_ingest.max_inflight` | `1` | Number of concurrent app workers; minimum 1. |
| `session_ingest.retries` | `3` | Retries after the initial failure; minimum 0. |
| `session_ingest.defer_while_text_gen_busy` | `false` | Defer starting new jobs while text generation is busy. |
| `file_ingest.cpu_threads` | `4` in the shipped config | Cap ingest-server CPU threads; `0` disables the cap. |

Windows also has `session_ingest.defer_while_asr_busy` (default `true`): new
jobs wait while ASR is busy or a transcription stage is open. Deferral does not
pause a job already running. The app does not load a separate embedding model
for this feature; Content Search's ingest service handles embeddings.

For troubleshooting, inspect the session's per-artifact `reason`, `error`,
`attempts` and `task_id`, then query the Content Search task and logs. See the
[API reference](session-ingest-api.md) for endpoints and examples.