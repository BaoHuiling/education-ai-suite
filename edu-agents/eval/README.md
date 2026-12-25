<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Evaluation harness

Runs the evaluation set (three class recordings) through edu-agents and writes one results file per run: the
measurements per mission and a rating of every question by an independent Claude reviewer. Every M2 change to the
homework agent is judged by comparing two such files.

| File | What it does |
|---|---|
| `dataset.yaml` | the recordings: path under a data root, language, subject, length, mission locale and params, SC session id per platform |
| `process.py` | puts the recordings through Smart Classroom once per platform and writes the session ids into `dataset.yaml` |
| `run.py` | one homework mission per recording against a running edu-agents: follows it to the draft, approves, exports, saves everything, writes `results.json` |
| `capture.py` | the recording proxy `run.py` runs for edu-agents' model calls |
| `measure.py` | the measurements of one mission from its saved files; `python eval/measure.py <results folder>` re-measures a run |
| `review.py`, `rubric.md` | rates every question with a separate `claude -p` run per question, and draws the audit sample |
| `report.py` | the Markdown report of a run, or two runs side by side |
| `edu-agents.yaml` | edu-agents settings for a run: classes through SC's sessions API, model calls through the proxy |
| `tests/` | offline tests (no SC, no network): `pytest eval/tests`. `tests/make_fixture.py` turns a saved mission into a fixture without class content |

Results hold class content (questions, transcript segments, prompts): keep them outside the repository.

## Measurements

Per mission, from its events, draft and model calls, up to the draft (the first teacher review):

| Field | Meaning |
|---|---|
| `wall_s` | request to draft, from the mission's event times (`runtime_wall_s`: the runtime's own count); empty without a draft, `ended_s` then has the time to the last event |
| `llm` | model calls by role (calls, seconds, tokens) and finish reasons |
| `plan_source`, `fallback` | `llm` or the fixed-step plan, and the reason for the fallback |
| `invalid_outputs` | planner replies that were not a valid tool call; writer replies that gave no item |
| `writer_json_repairs` | writer replies that strict JSON parsing rejects (edu-agents then uses json-repair); only with captures |
| `rewrites` | rewrite rounds sent back by the structural check and by the critic, and the questions in them |
| `critic` | per critic pass: its summary and the questions it flagged |
| `warnings` | the warnings shown to the teacher with the draft |
| `class_span` | first and last second the questions cite, the class length and the share between them |
| `done_criterion` | recordings of 60 minutes or more: draft within 600 s (`met` is null for shorter ones) |

`results.json` also records what was under test: the edu-agents and SC code (commit, uncommitted changes), the
edu-agents version, SC's health, the model, the platform, and whether edu-agents' data folder was new.

## Run on Windows

1. Smart Classroom from the sibling `smart-classroom/Windows`, with `models.text_gen.vlm_name: Qwen/Qwen3.5-9B`
   (M2 validates no other model) and `app.language` matching the recordings: SC transcribes in that language.
   From Git Bash, start it without the msys folders on `PATH` (otherwise SC's File Ingest hangs).
2. Once per platform, the zh recordings with SC on `app.language: zh`, then the en one with `en`:

   ```bash
   .venv/Scripts/python eval/process.py --platform windows --data-root "C:/Users/<you>/Desktop/test documents" --language zh
   ```

   Each recording takes SC's transcript, summary, mind map and topic stages (`POST /api/v1/sessions/process`);
   the video's audio track is extracted with ffmpeg first, because SC takes audio files only.
3. edu-agents with a new data folder per run, so that runs stay apart (a mission's tools read only its own inputs,
   so the drafts approved earlier in the same run do not reach the next mission):

   ```bash
   .venv/Scripts/python -m edu_agents --config eval/edu-agents.yaml --data-root <results folder>/ea-data
   ```

4. The run, in a new results folder:

   ```bash
   .venv/Scripts/python eval/run.py --platform windows --out <results folder>
   ```

   `run.py` records the code under test from `--edu-agents-dir` and `--sc-dir` (default: this checkout and the
   sibling `smart-classroom/Windows`) and prints them: point them at the folders the running services were started
   from. It starts the capture proxy first and then waits until edu-agents reports the homework agent available:
   edu-agents' model calls, its startup check of SC's tool calling included, go through the proxy. If port 8100 is
   taken, start edu-agents with `--port <port>` and give `run.py --api http://127.0.0.1:<port>`. With
   `run.py --no-capture` there is no proxy: edu-agents then needs settings without the `llm` block of
   `edu-agents.yaml`, and the JSON repairs are not counted.
5. Rating and report (needs the `claude` CLI, logged in; `CLAUDE_BIN` if it is not on `PATH`):

   ```bash
   .venv/Scripts/python eval/review.py <results folder>
   .venv/Scripts/python eval/report.py <results folder>
   ```

## Rating, report and audit

`review.py` starts one headless `claude -p` run per mission, without tools, user settings or MCP servers, in an
empty folder, on a pinned model (`--model opus`; without user settings the CLI's default model differs). It rates
the mission's questions still to rate in that one call, which sends the class transcript once. It sees only the whole
class transcript (in lines of about a minute), `rubric.md`, and per question its key, the text of the segments it
cites and the requested type and difficulty (plus the mission's other questions, for duplicates), never the
writer's or the critic's prompts or other outputs. It answers pass or fail with one line each: `taught` (the
knowledge point the question tests is taught somewhere in the class; citing the wrong segments is not a failure),
`key_correct` (the key is correct by subject knowledge and contradicts nothing the class says; the answer need not be
in the class, as for edu-agents' critic), `lesson_content` (not class routine), `type_difficulty` (matches the
requested type and difficulty) and `not_duplicate`. No criterion depends on the cited segments alone. Each rating
records the `--model` asked for, the model that answered and the SHA-256 of the reviewer prompt (system prompt,
rubric and layout); a rating made with another prompt or another `--model` is made again, `--again` rates all again.
The tokens and cost of the calls behind a mission's ratings go into its `review_usage`, the run's total into
`review.usage`; the report shows the total. The exit code is 1 while a question is unrated (a reply that stayed
unreadable after one retry, or a reviewer run that failed): run it again; only the unrated questions are sent.

Once every question is rated it draws the audit sample: 10 % of the questions, at least 2, with a seed recorded in
`results.json`. `report.py` lists the sample with the cited segments, the other questions and the reviewer's
verdicts. Write the verdicts you disagree with into `audit.yaml` beside `results.json`, with the sample id the
report prints (unlisted criteria count as agreed; `disagree: []` if you agree with all), and run `report.py` again
for the agreement rate. The id covers the sampled questions and their pass/fail verdicts: after the questions are
rated again, an earlier `audit.yaml` is not counted. Unknown questions or criteria are listed.

```yaml
sample: "3f2a9c81d07e"
disagree:
  - {question: chemistry/q02, criteria: [taught], note: the point is taught in s0123, which it cites}
```

Results rated with an earlier rubric (before 2026-12-25: `answerable` instead of `taught` and `key_correct`) stay
readable: the report and the audit use the criteria the counted ratings carry, and a comparison of two runs rated
with different prompts says so. `review.py` rates such a run again with the current rubric, because the prompt hash
changed.

`report.py <A> <B>` puts two runs side by side per recording (tuning A/B) and writes `compare.md` into `<A>`.

## Run on the PTL box

Same steps on the box, with the edu-agents and SC code copied there (`git archive`; write the commit into
`edu-agents/.source-commit` and `smart-classroom/Windows/.source-commit` so the results name both) and the
recordings copied to a data root on the box. A process started with `Start-Process` dies when its SSH session ends:
run SC, edu-agents, `process.py` and `run.py` each in the foreground of an `ssh` session that the dev box keeps open
in the background; their output comes back over SSH. Copy the session ids `process.py` prints into `dataset.yaml` in
the repository, and the results folder back.

## Linux

`--platform linux` is accepted; the runs wait until the Linux SC runs Qwen3.5-9B and has the sessions API.

## What it replaces

The scripts copied between the run folders of M1:

| Old | Now |
|---|---|
| `follow.py` (start and follow a mission) | `run.py` |
| `finish.py` (approve, export) | `run.py` |
| `proxy.py` (record model calls) | `capture.py`, run by `run.py` |
| `batch_summary.py` (one row per mission) | `measure.py`, `results.json` |
| `timeline.py`, `critic_stats.py` (calls, phases, critic verdicts) | `measure.py` for the counts; the step-by-step view stays a debugging tool |
| `show.py` (print the draft) | the questions in `results.json`, the audit sample in `report.py` |

`replay.py`, `checks.py` and the `probe_*.py` scripts are debugging tools and stay out of the harness.
