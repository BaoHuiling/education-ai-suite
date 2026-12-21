<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Course Preparation API Reference

Course Preparation is the before-class workflow. A teacher uploads course
materials (slides, PDFs, Word documents, text), the backend extracts their text,
finds the key topics, and uses the local text-generation model to draft a
**summary** and a **lesson plan**. The teacher edits the drafts and exports them.

> [!NOTE]
> **Platform:** Course Preparation is available on Windows and Linux. The API is the same on both.
> On Linux the generation model is served by OVMS (`models.text_gen.provider: ovms`), and
> the course data lives under `storage/course_prep` on the `STORAGE_DIR` volume of the app container.

The API is split in two parts that share one job engine:

| Part | Base path | Feature id | Purpose |
|---|---|---|---|
| Course workspace | `/api/v1/course-prep` | `course_prep` | Courses, materials, outline, drafts, edits and export. |
| Generation engine | `/api/v1/content-gen` | `content_gen` | Starts and tracks generation jobs. Also usable without a course (plain text or a class session as the source). |

Both are served by the main backend on port `8000`. See the
[API Reference](../api-reference.md) for the conventions shared by all endpoints.

## Contents

- [Availability and configuration](#availability-and-configuration)
- [Workflow](#workflow)
- [Concepts](#concepts)
- [Endpoint summary](#endpoint-summary)
- [General](#general)
- [Courses](#courses)
- [Materials](#materials)
- [Outline](#outline)
- [Outputs (drafts)](#outputs-drafts)
- [Export](#export)
- [Generation jobs](#generation-jobs)
- [Content data models](#content-data-models)
- [Error reference](#error-reference)
- [Data storage](#data-storage)

## Availability and configuration

| Item | Value |
|---|---|
| Feature switches | `features.course_prep.enabled` and `features.content_gen.enabled` in `config.yaml` (both `true` by default) |
| Dependencies | `course_prep` depends on `content_gen`. Both need the `text_gen` model. `course_prep` also loads the `ocr` model when `course_prep.ocr_enabled` is `true`. |
| When disabled | The routes are not mounted and return `404`. Check `GET /features` first. |

The `course_prep:` section of `config.yaml` controls the workspace. A missing
section or key falls back to the built-in value.

```yaml
course_prep:
  data_dir: ./storage/course_prep
  limits:
    max_files: 10          # files per course
    max_file_mb: 25        # per file
    max_total_mb: 250      # all files of one course
    max_pages: 300         # PDF pages + slides + docx pages per course
    max_chars: 400000      # extracted characters per course
  defaults:
    lesson_duration_min: 45
  ocr_enabled: true        # OCR scanned or handwritten pages at upload
```

| Key | Built-in fallback | Description |
|---|---|---|
| `data_dir` | `./storage/course_prep` | Where courses, drafts and jobs are stored. |
| `limits.max_files` | `10` | Files in one course. |
| `limits.max_file_mb` | `25` | Size of one file. |
| `limits.max_total_mb` | `250` | Combined size of the original files in one course. |
| `limits.max_pages` | `300` | PDF pages plus slides in one course. |
| `limits.max_chars` | `400000` | Extracted characters in one course. |
| `defaults.lesson_duration_min` | `45` | Lesson length used when a request does not set one. |
| `ocr_enabled` | `true` | Read scanned pages with the OCR model. `false` never runs OCR. |

`GET /api/v1/course-prep/capabilities` returns the values in effect.

## Workflow

```mermaid
sequenceDiagram
    participant C as Client
    participant API as Backend (:8000)
    C->>API: POST /course-prep/courses
    C->>API: POST /course-prep/courses/{id}/materials (files / text)
    C->>API: POST /content-gen/jobs {source: course, outputs}
    API-->>C: 202 {job_id}
    C->>API: GET /content-gen/jobs/{job_id}/events (NDJSON)
    API-->>C: step / progress / job events
    C->>API: GET /course-prep/courses/{id}/outputs/{kind}
    C->>API: PUT /course-prep/courses/{id}/outputs/{kind} (edit)
    C->>API: GET /course-prep/courses/{id}/outputs/{kind}/export?format=docx
```

1. Create a course (`POST /courses`).
2. Add materials (`POST /courses/{course_id}/materials`). Text is extracted at upload.
3. Start a job (`POST /api/v1/content-gen/jobs`) with `source.type: "course"`.
   The job extracts the key topics (the **outline**), then generates each requested output.
4. Follow progress with `GET /api/v1/content-gen/jobs/{job_id}/events`, or poll `GET .../jobs/{job_id}`.
5. Read the drafts (`GET /courses/{course_id}/outputs/{kind}`), edit them (`PUT`), or
   regenerate one (`POST .../regenerate`).
6. Export a draft or the whole course (`GET .../export`).

Optionally review and edit the outline between steps 2 and 3 (`GET` / `PUT .../outline`).
A job reuses an edited outline instead of extracting topics again.

## Concepts

### Course

A container for materials, one outline and up to one draft of each output type. It has a
`title`, a `language` (`en` or `zh`; unset means the `app.language` of `config.yaml`)
and an `audience` (free text, such as "Grade 8 biology").

### Material

One uploaded file or pasted text. The backend stores the original file and the text
extracted from it, split into **sections** (a PDF page, a slide, a paragraph block).

| Extension | Kind | Notes |
|---|---|---|
| `.txt`, `.md` | `text` | Plain text. |
| `.pdf` | `pdf` | Password-protected PDFs are rejected. Scanned pages are read with OCR when it is enabled. |
| `.pptx` | `pptx` | Slide text and notes. |
| `.docx` | `docx` | Body text. |

Legacy `.ppt` and `.doc` files are not supported.

### Source references

Generated content cites the material it came from with a reference of the form
`m<N>:<section>`, where `m<N>` is the position of the material in the course
(`m1` is the first) and the section is `p<page>` for a page, `s<slide>` for a slide, or
`para-<n>` for text. For example `m1:p3` is page 3 of the first material.
`GET .../outline` returns a `sources` map from each reference to a readable label such as
`photosynthesis.pptx slide 3`.

### Output types

| `kind` | Description | Export formats (first is the default) |
|---|---|---|
| `summary` | Overview, key points and glossary. | `docx`, `md`, `pdf` |
| `lesson_plan` | A full lesson plan with timed teaching phases. | `docx`, `md`, `pdf` |

PDF export converts the Word file with LibreOffice. Install LibreOffice and make sure
`soffice` is on `PATH`, otherwise the export fails with `pdf_unavailable`.

### Draft status

Each output of a course has a `status` and a `revision` number.

| `status` | Meaning |
|---|---|
| `none` | Never generated. Only returned by the output list. |
| `generating` | Reserved for a generation in progress. |
| `draft` | Generated by the model and not edited. |
| `edited` | Saved by the teacher with `PUT`. |
| `failed` | Generation failed and there is no earlier draft. `error_code` explains why. |
| `stale` | The materials or the outline changed after the draft was made. The content is still readable and exportable. Regenerate to refresh it. |

`revision` starts at `1` and increases on each generation, edit or revert. Edits use it
for conflict detection (see [Save an edited draft](#put-apiv1course-prepcoursescourse_idoutputskind)).

The original model output is always kept, so an edited draft can be reverted. A failed
regeneration does not discard an earlier draft: the draft keeps its content and
records `error_code` and `error_detail`.

### One job at a time

The backend runs one generation job at a time because the text-generation model is
shared. Starting a job while another is running returns `429` with code `job_running`.
While a job runs for a course, changes to that course (uploading or deleting materials,
editing the outline or a draft, reverting, deleting the course) return `409` with code
`job_running`.

### Errors

Errors from these endpoints have the body

```json
{ "detail": { "code": "too_many_files", "message": "A course holds at most 10 files." } }
```

`code` is stable and intended for programs; `message` is for display. Requests that do not
match the schema return the FastAPI `422` format. See the [Error reference](#error-reference).

## Endpoint summary

### Course workspace (`/api/v1/course-prep`)

| Method | Path | Description |
|---|---|---|
| GET | `/capabilities` | Supported formats, limits and defaults |
| POST | `/courses` | Create a course |
| GET | `/courses` | List courses |
| GET | `/courses/{course_id}` | Get a course with materials, outline state and outputs |
| PATCH | `/courses/{course_id}` | Update title, language or audience |
| DELETE | `/courses/{course_id}` | Delete a course and its files |
| POST | `/courses/{course_id}/materials` | Upload files and/or pasted text |
| GET | `/courses/{course_id}/materials` | List materials |
| GET | `/courses/{course_id}/materials/{material_id}/text` | Preview extracted text |
| DELETE | `/courses/{course_id}/materials/{material_id}` | Delete a material |
| GET | `/courses/{course_id}/outline` | Read the outline |
| PUT | `/courses/{course_id}/outline` | Save an edited outline |
| GET | `/courses/{course_id}/outputs` | List output status |
| GET | `/courses/{course_id}/outputs/{kind}` | Read a draft |
| PUT | `/courses/{course_id}/outputs/{kind}` | Save an edited draft |
| POST | `/courses/{course_id}/outputs/{kind}/revert` | Restore the original model output |
| POST | `/courses/{course_id}/outputs/{kind}/regenerate` | Regenerate one output (starts a job) |
| GET | `/courses/{course_id}/outputs/{kind}/export` | Download one output |
| GET | `/courses/{course_id}/export` | Download all outputs as a zip |

### Generation engine (`/api/v1/content-gen`)

| Method | Path | Description |
|---|---|---|
| GET | `/capabilities` | Same payload as the workspace capabilities |
| POST | `/jobs` | Start a generation job |
| GET | `/jobs/{job_id}` | Job status and steps |
| GET | `/jobs/{job_id}/events` | Progress as an NDJSON stream |
| POST | `/jobs/{job_id}/cancel` | Cancel a running job |

---

## General

### GET `/api/v1/course-prep/capabilities`

What this installation accepts and produces. Clients use it to build upload
validation and option controls. `GET /api/v1/content-gen/capabilities` returns the same payload.

**Response**

| Field | Type | Description |
|---|---|---|
| `schema_version` | int | Version of the stored data format (`1`). |
| `formats` | array | Accepted upload types: `{extension, kind}`. |
| `limits` | object | `max_files`, `max_file_mb`, `max_total_mb`, `max_pages`, `max_chars`. |
| `outputs` | array | Output types: `{id, export}` where `export` lists the export formats. |
| `defaults` | object | `language` and `lesson.duration_min`. |
| `languages` | array | `["en", "zh"]`. |
| `model` | object | The text-generation model: `name`, `device`, `weight_format`, `runs_locally` (always `true`). |
| `ocr_enabled` | bool | `true` when OCR is enabled in `config.yaml` and the OCR model is loaded. |

```json
{
  "schema_version": 1,
  "formats": [
    {"extension": ".docx", "kind": "docx"},
    {"extension": ".md", "kind": "text"},
    {"extension": ".pdf", "kind": "pdf"},
    {"extension": ".pptx", "kind": "pptx"},
    {"extension": ".txt", "kind": "text"}
  ],
  "limits": {"max_files": 10, "max_file_mb": 25, "max_total_mb": 250, "max_pages": 300, "max_chars": 400000},
  "outputs": [
    {"id": "summary", "export": ["docx", "md", "pdf"]},
    {"id": "lesson_plan", "export": ["docx", "md", "pdf"]}
  ],
  "defaults": {"language": "en", "lesson": {"duration_min": 45}},
  "languages": ["en", "zh"],
  "model": {"name": "<text_gen model name>", "device": "GPU", "weight_format": "int4", "runs_locally": true},
  "ocr_enabled": true
}
```

---

## Courses

### POST `/api/v1/course-prep/courses`

Create an empty course.

**Body** (JSON, all fields optional)

| Field | Type | Description |
|---|---|---|
| `title` | string | Up to 200 characters. Used in export file names. |
| `language` | `"en"` / `"zh"` | Language of generated content. Omit to use `app.language`. |
| `audience` | string | Up to 120 characters, for example `"Grade 8"`. |

**Response** `201`

```json
{
  "course_id": "3f2a9c1e5b7d4e8f9a0b1c2d3e4f5a6b",
  "title": "Photosynthesis",
  "language": "en",
  "audience": "Grade 8",
  "created_at": "2026-12-17T08:30:00.000000Z",
  "updated_at": "2026-12-17T08:30:00.000000Z"
}
```

`course_id` is a 32-character lowercase hex string. Any other value returns `404 not_found`.

### GET `/api/v1/course-prep/courses`

List courses, newest first.

**Response**

```json
{
  "courses": [
    {
      "course_id": "3f2a9c1e5b7d4e8f9a0b1c2d3e4f5a6b",
      "title": "Photosynthesis",
      "language": "en",
      "audience": "Grade 8",
      "created_at": "2026-12-17T08:30:00.000000Z",
      "updated_at": "2026-12-17T08:45:12.000000Z",
      "material_count": 2,
      "outputs": [
        {"type": "summary", "status": "draft", "revision": 1, "updated_at": "2026-12-17T08:45:12.000000Z", "error_code": null}
      ]
    }
  ]
}
```

`outputs` lists only the output types that have been generated at least once.

### GET `/api/v1/course-prep/courses/{course_id}`

The course with everything a workspace screen needs.

**Response** — the course fields, plus:

| Field | Type | Description |
|---|---|---|
| `outline` | object | `exists` (an outline with topics is stored) and `stale` (materials changed since it was made; always `false` when `exists` is `false`). |
| `materials` | array | [Material summaries](#material-summary). |
| `outputs` | array | `{type, status, revision, updated_at, error_code}` for each generated output. |
| `active_job_id` | string / null | The job running for this course, if any. |

**Errors:** `404 not_found`.

### PATCH `/api/v1/course-prep/courses/{course_id}`

Update the course. Send only the fields to change.

**Body** — `title`, `language`, `audience`, with the same limits as on create.

**Response** — the updated course. Changing `language` does not regenerate existing
drafts; regenerate them to apply the new language.

**Errors:** `404 not_found`.

### DELETE `/api/v1/course-prep/courses/{course_id}`

Delete the course with its materials, outline, drafts and exports.

**Response**

```json
{ "deleted": true, "course_id": "3f2a9c1e5b7d4e8f9a0b1c2d3e4f5a6b" }
```

**Errors:** `404 not_found`, `409 job_running` (a job is running for this course).

---

## Materials

### Material summary

Every endpoint that returns a material uses this shape.

| Field | Type | Description |
|---|---|---|
| `material_id` | string | 32-character hex ID. |
| `filename` | string | Sanitized display name. |
| `kind` | string | `text`, `pdf`, `pptx` or `docx`. |
| `pages` | int / null | Pages (PDF and Word). |
| `slides` | int / null | Slides (PowerPoint). |
| `chars` | int | Extracted characters. |
| `est_tokens` | int | Estimated token count of the extracted text. |
| `warnings` | array of strings | Extraction notes, for example that some pages were read with OCR. |

### POST `/api/v1/course-prep/courses/{course_id}/materials`

Add one or more files, pasted text, or both, in one request.

**Content-Type:** `multipart/form-data`

| Field | Type | Description |
|---|---|---|
| `files` | file, repeatable | Files with a [supported extension](#material). |
| `text` | string | Pasted text, stored as a text material. |
| `name` | string | Name for the pasted text. Default `pasted-text.txt`. |

Send at least one file or some non-blank text; otherwise the request fails with `400 no_input`.

Each file is checked and extracted on its own. A file that fails is reported in
`rejected` and does not stop the others.

**Response** `201` — when at least one item was accepted

| Field | Type | Description |
|---|---|---|
| `materials` | array | [Material summaries](#material-summary) of the accepted items. |
| `rejected` | array | `{filename, code, message, status}` for each rejected item. |
| `totals` | object | Course totals after the upload: `files`, `pages_or_slides`, `chars`, `est_tokens`. |

```json
{
  "materials": [
    {"material_id": "9c1d...", "filename": "photosynthesis.pptx", "kind": "pptx",
     "pages": null, "slides": 18, "chars": 9420, "est_tokens": 2600, "warnings": []}
  ],
  "rejected": [
    {"filename": "old.ppt", "code": "unsupported_type",
     "message": ".ppt is not supported. Supported types: .docx, .md, .pdf, .pptx, .txt.", "status": 415}
  ],
  "totals": {"files": 1, "pages_or_slides": 18, "chars": 9420, "est_tokens": 2600}
}
```

When **every** item is rejected, the response uses the HTTP status of the first rejection
and carries both the error and the full list:

```json
{
  "detail": {"code": "unsupported_type", "message": ".ppt is not supported. ..."},
  "rejected": [{"filename": "old.ppt", "code": "unsupported_type", "message": "...", "status": 415}]
}
```

Adding or deleting a material marks the outline as stale and every existing draft as `stale`.

**Errors:** `404 not_found`, `409 job_running`, `400 no_input`. Per-file codes:
`unsupported_type`, `file_too_large`, `empty_file`, `corrupt_file`, `encrypted_pdf`,
`unsafe_archive`, `too_many_files`, `course_too_large`, `too_many_pages`, `too_much_text`.

### GET `/api/v1/course-prep/courses/{course_id}/materials`

**Response**

```json
{ "materials": [ { "material_id": "9c1d...", "filename": "photosynthesis.pptx", "kind": "pptx", "pages": null, "slides": 18, "chars": 9420, "est_tokens": 2600, "warnings": [] } ] }
```

**Errors:** `404 not_found`.

### GET `/api/v1/course-prep/courses/{course_id}/materials/{material_id}/text`

Preview the extracted text, one block per section, each starting with its reference
(`[m1:s3] ...`). The preview stops at 200,000 characters.

**Response**

```json
{ "material_id": "9c1d...", "text": "[s1] Photosynthesis\n\n[s2] ...", "truncated": false }
```

`truncated` is `true` when the text was cut. In this preview a section reference has no
`m<N>:` prefix.

**Errors:** `404 not_found`.

### DELETE `/api/v1/course-prep/courses/{course_id}/materials/{material_id}`

**Response**

```json
{ "deleted": true, "material_id": "9c1d..." }
```

**Errors:** `404 not_found`, `409 job_running`.

---

## Outline

The outline is the list of key topics extracted from the materials. Every draft is
generated from it. A generation job creates it automatically; the endpoints below let
a teacher read and correct it first.

### GET `/api/v1/course-prep/courses/{course_id}/outline`

**Response**

| Field | Type | Description |
|---|---|---|
| `outline` | object | [Outline](#outline-object). |
| `stale` | bool | `true` when the materials changed after the outline was made (or when it was never confirmed). |
| `sources` | object | Map from a source reference (`m1:p3`) to a readable label. |

```json
{
  "outline": {
    "title": "Photosynthesis",
    "subject": "Biology",
    "learning_objectives": ["Explain how plants make glucose."],
    "topics": [
      {"id": "t1", "title": "Light reactions", "summary": "...", "key_points": ["..."],
       "keywords": ["chlorophyll"], "source_refs": ["m1:s3", "m1:s4"]}
    ]
  },
  "stale": false,
  "sources": {"m1:s3": "photosynthesis.pptx slide 3", "m1:s4": "photosynthesis.pptx slide 4"}
}
```

**Errors:** `404 not_found` (no outline has been generated yet).

### PUT `/api/v1/course-prep/courses/{course_id}/outline`

Save a corrected outline.

**Body** — an [Outline](#outline-object).

The backend cleans the outline before saving it:

- Topics with a blank title are dropped.
- Missing or duplicate topic IDs are replaced with new ones (`t1`, `t2`, ...).
- Source references that do not exist in the course are removed.
- An outline holds 1 to 12 topics, otherwise the request fails with `400 bad_outline`.

Saving clears the outline's `stale` flag and marks the existing drafts as `stale`. The
next job reuses this outline, unless it is started with `rebuild_outline: true`.

**Response**

```json
{ "outline": { "title": "...", "subject": "...", "learning_objectives": [], "topics": [ ... ] } }
```

**Errors:** `404 not_found`, `409 job_running`, `400 bad_outline`.

### Outline object

| Field | Type | Description |
|---|---|---|
| `title` | string | Course or unit title. |
| `subject` | string | Subject area. |
| `learning_objectives` | array of strings | Overall objectives. |
| `topics` | array | Topics (1 to 12). |

Topic fields:

| Field | Type | Description |
|---|---|---|
| `id` | string | Topic ID, such as `t1`. Assigned by the server when missing. |
| `title` | string | Topic title. Required. |
| `summary` | string | One-paragraph summary. |
| `key_points` | array of strings | Main points. |
| `keywords` | array of strings | Keywords. |
| `source_refs` | array of strings | References into the materials, such as `m1:s3`. |

---

## Outputs (drafts)

`{kind}` is `summary` or `lesson_plan`. Any other value returns `404 not_found`.

### Output view

Endpoints that return a draft use this shape.

| Field | Type | Description |
|---|---|---|
| `type` | string | The output type. |
| `status` | string | See [Draft status](#draft-status). |
| `revision` | int | Current revision. |
| `updated_at` | string | UTC timestamp. |
| `error_code` | string / null | Set when the last generation failed. |
| `error_detail` | string / null | Message of that failure. |
| `label` | string | The "AI-generated, review before use" notice in the course language. Show it with the draft. |
| `content` | object / null | The structured draft. See [Content data models](#content-data-models). `null` when generation failed and there is no earlier draft. |
| `markdown` | string | The same content rendered as Markdown, with source references replaced by readable labels. Empty when `content` is `null`. |
| `warnings` | array of strings | Checks that adjusted the model output, for example removed invalid references or corrected phase minutes. |

### GET `/api/v1/course-prep/courses/{course_id}/outputs`

Status of every output type, including those never generated.

**Response**

```json
{
  "outputs": [
    {"type": "summary", "status": "draft", "revision": 1, "updated_at": "2026-12-17T08:45:12.000000Z", "error_code": null},
    {"type": "lesson_plan", "status": "none", "revision": 0, "updated_at": null, "error_code": null}
  ]
}
```

The list is always in the order `summary`, `lesson_plan`.

**Errors:** `404 not_found`.

### GET `/api/v1/course-prep/courses/{course_id}/outputs/{kind}`

Read one draft. Returns the [Output view](#output-view).

**Errors:** `404 not_found` (unknown course or type, or the output was never generated).

### PUT `/api/v1/course-prep/courses/{course_id}/outputs/{kind}`

Save an edited draft. The new content replaces the working copy; the original model
output is kept for [revert](#post-apiv1course-prepcoursescourse_idoutputskindrevert).

**Body**

| Field | Type | Required | Description |
|---|---|---|---|
| `content` | object | yes | The complete content object for this output type (not a patch). |
| `base_revision` | int | yes | The `revision` the edit started from. |

If the stored `revision` differs from `base_revision`, someone else changed the draft
and the request fails with `409 stale_revision`. Reload the draft and apply the edit again.

**Response** — the [Output view](#output-view), with `status: "edited"` and `revision` increased by one.

**Errors:**

- `400 invalid_content` — the content does not match the output model. The body lists the problems:

  ```json
  {
    "detail": {
      "code": "invalid_content",
      "message": "The edited content is not valid.",
      "errors": [{"field": "overview", "message": "Field required"}]
    }
  }
  ```

- `404 not_found`, `409 job_running`, `409 stale_revision`.

### POST `/api/v1/course-prep/courses/{course_id}/outputs/{kind}/revert`

Restore the original model output, discarding the teacher's edits. No body.

**Response** — the [Output view](#output-view), with `status: "draft"` and `revision` increased by one.

**Errors:** `404 not_found` (including when there is no original output), `409 job_running`.

### POST `/api/v1/course-prep/courses/{course_id}/outputs/{kind}/regenerate`

Generate one output again. This starts a job, equivalent to
`POST /api/v1/content-gen/jobs` with `source: {type: "course", course_id}` and
`outputs: [kind]`. The new content replaces the working copy, including any edits.

**Body** (JSON, all fields optional)

| Field | Type | Description |
|---|---|---|
| `instructions` | string | Up to 1000 characters of extra guidance for the model, for example "Focus on lab safety". |
| `options` | object | [Generation options](#generation-options). |

**Response** `202`

```json
{ "job_id": "b1e4c0a97d2f4a6e8c35f1a2d3b4c5e6", "status": "queued" }
```

Follow the job with the [job endpoints](#generation-jobs).

**Errors:** `404 not_found`, `429 job_running`, `400 no_materials`.

---

## Export

Exports are generated from the working copy of the draft, including `stale` drafts.

### GET `/api/v1/course-prep/courses/{course_id}/outputs/{kind}/export`

Download one output as a file.

**Query params**

| Name | Description |
|---|---|
| `format` | `docx`, `md` or `pdf`. Default: `docx`. |

**Response** — the file, with the matching media type and a file name of the form
`<course-title>_<kind>.<format>`.

| Format | Media type |
|---|---|
| `docx` | `application/vnd.openxmlformats-officedocument.wordprocessingml.document` |
| `md` | `text/markdown; charset=utf-8` |
| `pdf` | `application/pdf` |

**Errors:** `404 not_found` (no content to export), `400 bad_format`,
`501 pdf_unavailable` (LibreOffice is not installed), `500 pdf_failed`.

### GET `/api/v1/course-prep/courses/{course_id}/export`

Download every available output of the course in its default format (`docx`), as one zip.
The zip is named `<first 8 characters of course_id>_all.zip`.

**Response** — `application/zip`.

**Errors:** `404 not_found` (the course has no outputs yet).

---

## Generation jobs

Generation runs as a background job. Create it, then follow it by polling or by
streaming events.

### POST `/api/v1/content-gen/jobs`

Start a job. The request returns at once with `202`.

**Body** — `JobRequest`

| Field | Type | Required | Description |
|---|---|---|---|
| `source` | object | yes | What to generate from. See [Source](#source). |
| `outputs` | array | yes | One or two of `"summary"`, `"lesson_plan"`. |
| `options` | object | no | [Generation options](#generation-options). |
| `instructions` | string | no | Up to 1000 characters of extra guidance for the model. |
| `rebuild_outline` | bool | no | `true` extracts the topics again, even when a confirmed outline exists. Default `false`. Only applies to `course` sources. |

Outputs are always produced in the order `summary`, `lesson_plan`, whatever order you send.

#### Source

| `source.type` | Required field | Behavior |
|---|---|---|
| `course` | `course_id` | Uses the materials of the course. Results are saved as drafts of the course. |
| `text` | `text` (up to 1,000,000 characters); optional `name` (up to 120) | Generates from one block of text. Nothing is saved in a course; the results are returned in the job (`results`). |
| `session` | `session_id` | Generates from the summary (or, if there is none, the transcript) of a class session. Results are returned in the job, as for `text`. |

The text of a `text` or `session` source must stay within the same `max_chars` and
`max_pages` limits as a course.

#### Generation options

| Field | Type | Default | Description |
|---|---|---|---|
| `language` | `"en"` / `"zh"` | course language, then `app.language` | Language of the generated content. |
| `audience` | string (up to 120) | course audience | Target learners. |
| `lesson.duration_min` | int, 10 to 240 | `course_prep.defaults.lesson_duration_min` | Lesson length. The phase minutes of the lesson plan add up to this. |

```json
{
  "source": { "type": "course", "course_id": "3f2a9c1e5b7d4e8f9a0b1c2d3e4f5a6b" },
  "outputs": ["summary", "lesson_plan"],
  "options": { "language": "en", "audience": "Grade 8", "lesson": { "duration_min": 45 } },
  "instructions": "Include a short lab-safety reminder.",
  "rebuild_outline": false
}
```

**Response** `202` — `JobAccepted`

```json
{ "job_id": "b1e4c0a97d2f4a6e8c35f1a2d3b4c5e6", "status": "queued" }
```

**Errors:** `422` (invalid body, for example a missing `course_id`), `404 not_found`,
`400` with one of `bad_source`, `no_outputs`, `bad_output`, `no_materials`, `empty_text`,
`bad_session`, and `429 job_running` (another job is running).

### GET `/api/v1/content-gen/jobs/{job_id}`

Current state of a job. Finished jobs are read from disk, so they remain available
after a restart.

**Response** — `Job`

| Field | Type | Description |
|---|---|---|
| `job_id` | string | Job ID. |
| `status` | string | See [Job status](#job-status). |
| `source` | object | The recorded source: `type` and `course_id`, `session_id`, or `name` and `chars`. The text itself is not stored. |
| `outputs` | array | Output types requested, in generation order. |
| `options` | object | Effective [options](#generation-options). |
| `instructions` | string / null | The extra guidance. |
| `rebuild_outline` | bool | As requested. |
| `steps` | array | Progress per step. See [Steps](#steps). |
| `created_at` / `finished_at` | string / null | UTC timestamps. |
| `error` | string / null | Message when the job failed as a whole. |
| `course_id` | string / null | Set for `course` sources. |
| `results` | object | For `text` and `session` sources only. See [Results](#results-for-text-and-session-sources). |

```json
{
  "job_id": "b1e4c0a97d2f4a6e8c35f1a2d3b4c5e6",
  "status": "running",
  "source": {"type": "course", "course_id": "3f2a9c1e5b7d4e8f9a0b1c2d3e4f5a6b"},
  "outputs": ["summary", "lesson_plan"],
  "options": {"language": "en", "audience": "Grade 8", "lesson": {"duration_min": 45}},
  "instructions": null,
  "rebuild_outline": false,
  "steps": [
    {"id": "ingest", "status": "done", "detail": "2 material(s)", "stage": null, "stage_detail": null,
     "error_code": null, "started_at": "2026-12-17T08:50:00.100000Z", "ended_at": "2026-12-17T08:50:00.200000Z"},
    {"id": "topics", "status": "running", "detail": null, "stage": "analyse", "stage_detail": "2/5",
     "error_code": null, "started_at": "2026-12-17T08:50:00.300000Z", "ended_at": null},
    {"id": "summary", "status": "pending", "detail": null, "stage": null, "stage_detail": null,
     "error_code": null, "started_at": null, "ended_at": null},
    {"id": "lesson_plan", "status": "pending", "detail": null, "stage": null, "stage_detail": null,
     "error_code": null, "started_at": null, "ended_at": null}
  ],
  "created_at": "2026-12-17T08:50:00.000000Z",
  "finished_at": null,
  "error": null,
  "course_id": "3f2a9c1e5b7d4e8f9a0b1c2d3e4f5a6b",
  "results": {}
}
```

**Errors:** `404 not_found`.

#### Job status

| `status` | Meaning |
|---|---|
| `queued` | Accepted, not started. |
| `running` | In progress. |
| `completed` | Every requested output was generated. |
| `partial` | Some outputs were generated and some failed. |
| `failed` | Nothing was generated (ingest or topic extraction failed, or every output failed). |
| `cancelled` | Cancelled by the client. |
| `interrupted` | The backend stopped while the job was running. Recorded on the next start. |

`completed`, `partial`, `failed`, `cancelled` and `interrupted` are final.

#### Steps

A job has the steps `ingest`, `topics`, and one step for each requested output
(`summary`, `lesson_plan`), in this order.

| Step | What it does |
|---|---|
| `ingest` | Loads the course materials (or reads the text). |
| `topics` | Extracts the outline, or reuses the confirmed one (`detail` is `reused`). While it runs, `stage` is `analyse` (with `stage_detail` such as `2/5` for the part being read), `merge`, then `save`. |
| `summary`, `lesson_plan` | Generates the output. When it finishes, `detail` reports the number of warnings. |

Step `status` is one of `pending`, `running`, `done`, `failed`, `skipped`, `cancelled`.
A failed step has an `error_code` and the `detail` message. A failed output does not stop
the other outputs; the job ends as `partial` or `failed`.

#### Results for text and session sources

`results` is empty for `course` sources, whose drafts are read from the course. For
`text` and `session` sources it holds:

| Key | Description |
|---|---|
| `outline` | The extracted [outline](#outline-object). |
| `warnings` | `{ "outline": [...] }` when topic extraction made adjustments. |
| `summary`, `lesson_plan` | `{content, warnings, markdown}` for each output that succeeded. |

### GET `/api/v1/content-gen/jobs/{job_id}/events`

Stream the progress of a job as **NDJSON** (`application/x-ndjson`): one JSON object per
line. Read it line by line. The stream ends after the final `job` event. If the job already finished, the
stream replays one `step` event for each step and the final `job` event, then ends.
A blank line is sent as a keep-alive when nothing changes for about 15 seconds; skip it.

Each event has an `event` field and a UTC `ts`.

| `event` | Fields | When |
|---|---|---|
| `job` | `status`, `error` | The job starts (`running`) and ends (a final status). |
| `step` | `id`, `status`, `detail`, `error_code` | A step starts or ends. |
| `progress` | `id`, `stage`, `detail` | A sub-stage of the `topics` step, for example `analyse` with `detail` `2/5`. Live only; not replayed. |

```
{"event": "job", "status": "running", "error": null, "ts": "2026-12-17T08:50:00.050000Z"}
{"event": "step", "id": "ingest", "status": "running", "detail": null, "error_code": null, "ts": "..."}
{"event": "step", "id": "ingest", "status": "done", "detail": "2 material(s)", "error_code": null, "ts": "..."}
{"event": "step", "id": "topics", "status": "running", "detail": null, "error_code": null, "ts": "..."}
{"event": "progress", "id": "topics", "stage": "analyse", "detail": "1/5", "ts": "..."}
{"event": "step", "id": "topics", "status": "done", "detail": "6 topics", "error_code": null, "ts": "..."}
{"event": "step", "id": "summary", "status": "running", "detail": null, "error_code": null, "ts": "..."}
{"event": "step", "id": "summary", "status": "done", "detail": null, "error_code": null, "ts": "..."}
{"event": "job", "status": "completed", "error": null, "ts": "..."}
```

Treat the job as finished only when you receive a `job` event whose `status` is final.
The `step` event of a step that ends in a failure carries the `error_code`.

**Errors:** `404 not_found`.

### POST `/api/v1/content-gen/jobs/{job_id}/cancel`

Ask a running job to stop. No body. The job stops at the next safe point, so it may keep
running for a short time. Poll the job or watch the event stream for the final `cancelled` status.

**Response** — the `Job` at the time of the request.

**Errors:** `404 not_found`, `409 job_finished` (the job is already finished, or it is not running in this backend process).

---

## Content data models

The `content` of an output is a JSON object. `PUT .../outputs/{kind}` validates the
object against the model below and returns `400 invalid_content` if it does not match.
Fields marked "required" must be present and non-empty; all other fields default to an
empty value.

### Summary (`summary`)

| Field | Type | Description |
|---|---|---|
| `overview` | string | Required. Short overview of the material. |
| `key_points` | array of strings | Main points. |
| `glossary` | array | `{term, definition}` entries. `term` is up to 120 characters; `definition` up to 600. Both required. |

### Lesson plan (`lesson_plan`)

| Field | Type | Description |
|---|---|---|
| `title` | string | Required. |
| `subject`, `grade`, `textbook`, `unit` | string | Course information. |
| `duration_min` | int | Required. 10 to 240. |
| `teaching_mode`, `prepared_by` | string | Delivery mode and author. |
| `curriculum` | object | `alignment`, `competencies`, `learning_domain`, `interdisciplinary`. |
| `learner` | object | `prior_knowledge`, `readiness`, `needs`, `engagement`. |
| `objectives` | array of strings | Learning objectives. |
| `teaching_focus`, `teaching_challenges` | string | Focus and difficult points. |
| `key_concepts` | array | `{topic, concepts}`. |
| `resources` | array of strings | Teaching resources. |
| `sections` | array | Required, at least one. The timed teaching phases. See below. |
| `engagement_activities` | array of strings | Student participation activities. |
| `assessment` | object | `formative`, `summative`, `criteria`. |
| `expected_outcomes` | array of strings | What students should be able to show. |
| `homework` | object | `core_assignment`, `extension_activity`, `additional_resources`. |
| `board_plan` | array of strings | Board or display plan. |
| `reflection` | array of strings | Teacher reflection prompts for after class. |

Each entry of `sections`:

| Field | Type | Description |
|---|---|---|
| `phase` | string | One of `introduction`, `concept_introduction`, `guided_learning`, `application`, `closure`. |
| `minutes` | int | Required. 1 to 240. |
| `title` | string | Required. |
| `objective` | string | Objective of the phase. |
| `teacher_activity` | string | What the teacher does and asks. |
| `student_activity` | string | What students do. |
| `source_refs` | array of strings | Source references, such as `m1:s3`. |

After generation, the backend removes references that do not exist and adjusts the
phase `minutes` so that they add up to `duration_min`. Each adjustment is reported in
`warnings`.

---

## Error reference

| HTTP | `code` | Meaning |
|---|---|---|
| 400 | `no_input` | A material upload carried no file and no text. |
| 400 | `no_materials` | The course has no materials to generate from. |
| 400 | `bad_outline` | The outline does not have 1 to 12 topics. |
| 400 | `bad_source`, `no_outputs`, `bad_output`, `empty_text`, `bad_session` | The job request is not valid. |
| 400 | `bad_format` | The output cannot be exported in the requested format. |
| 400 | `invalid_content` | An edited draft does not match the output model. `errors` lists the fields. |
| 400 | `empty_file`, `corrupt_file`, `too_many_files`, `too_many_pages`, `too_much_text` | A file is empty or unreadable, or the course exceeds a rule. See [Materials](#materials). `corrupt_file` is `415` when the content does not match the extension. |
| 404 | `not_found` | Unknown course, material, job, output type, or an ID that is not a valid 32-character hex string. Also returned when the output or outline does not exist yet. |
| 409 | `job_running` | A job is running for this course. Try again when it finishes. |
| 409 | `stale_revision` | The edit was based on an old `revision`. |
| 409 | `job_finished` | The job cannot be cancelled because it already finished. |
| 413 | `file_too_large`, `course_too_large` | A file or the course exceeds its size limit. |
| 415 | `unsupported_type` | The file extension is not supported. |
| 400 | `encrypted_pdf`, `unsafe_archive` | A password-protected PDF, or an Office file that expands to an unsafe size. |
| 429 | `job_running` | Another generation job is already running. |
| 500 | `pdf_failed` | LibreOffice could not create the PDF. |
| 501 | `pdf_unavailable` | PDF export needs LibreOffice on `PATH`. |
| 502 | `generation_failed` | The model did not return a usable result. Seen in a job step or draft (`error_code`), not as an HTTP response. |
| 503 | `model_busy` | The language model was busy. Seen in a job step or draft (`error_code`), not as an HTTP response. |
| – | `internal_error` | An unexpected failure in a job step. |
| – | `interrupted` | The backend stopped while the step was running. |

`job_running` is returned with `409` by endpoints that change a course and with `429`
by endpoints that start a job.

## Data storage

Everything is stored as files under `course_prep.data_dir` (default
`storage/course_prep` next to `main.py`). Nothing is sent to an external service: generation uses
the local text-generation model.

```
<data_dir>/
  <course_id>/
    course.json                 course fields and the outline's stale flag
    materials/<material_id>/
      original.<ext>            the uploaded file
      extracted.json            extracted sections
    outline.json                working copy of the outline
    outline.ai.json             outline as extracted by the model
    outputs/<kind>/
      ai.json                   original model output
      current.json              working copy (edited by the teacher)
      meta.json                 status, revision, warnings, error
    exports/                    generated Word, Markdown, PDF files and zips
  _jobs/<job_id>.json           job records
```

Deleting a course removes its whole folder. Job records of `text` and `session`
sources stay in `_jobs`.
