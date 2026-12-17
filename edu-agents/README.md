<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# edu-agents

edu-agents runs teaching agents on top of Smart Classroom (SC). An agent takes SC class sessions and other materials, plans with an LLM, writes a draft, checks it, and hands it to the teacher for review. The first agent is **#106 homework / quiz**.

This directory holds the **M1 backend core**:

- the LangGraph mission runtime;
- the Mission API and Material API;
- the material store;
- the tool executor;
- the pack loader;
- the homework pack.

It runs end to end with a mock LLM. The SC LLM provider, `sc_http` and the reference UI come next (see [Status](#status)).

## Layout

```text
edu-agents/
  edu_agents/            core: runtime, API, store, tools, providers; pack_api.py is the only module packs may import
    runtime/             graph template + builder, node wrapper, runner, hooks interface
    tools/               ToolSpec, executor, built-in tools
    llm/                 provider interface, mock provider
    prompts/             core default prompts, e.g. item_writer for the shared content engine
  packs/homework/        #106 agent pack: manifest, schemas, prompts (zh-CN, en-US), hooks, exporters, tests
  types/core, types/sc   type packs: core.item, core.assessment, sc.session (+ transcript extractor)
  profiles/              example geo profiles; the live one is <data_root>/profile.yaml
  config/dev-mock.yaml   development settings: mock LLM + fixture sessions
  docs/pack-guide.md     how to write an agent pack, including custom checks
  docs/adding-a-tool.md  how to add a tool to a pack (or, rarely, to the core)
  docs/schemas/          JSON Schemas of pack and type manifests, for editor completion (checked by a test)
  docs/openapi.json      generated OpenAPI document (checked by a test)
  requirements.txt       pinned runtime dependencies (pyproject.toml keeps the ranges)
  tests/                 unit and contract tests; fixtures/sc_sessions holds synthetic SC session directories
```

## Run it locally

Python 3.11 or later. edu-agents has its own venv; it does not share Smart Classroom's.

```bash
cd edu-agents
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt      # Linux: .venv/bin/pip
.venv/Scripts/pip install --no-deps -e .
.venv/Scripts/pip install pytest ruff              # for development
.venv/Scripts/python -m edu_agents --config config/dev-mock.yaml --data-root .dev-data
```

`config/dev-mock.yaml` uses the synthetic sample sessions in `tests/fixtures/sc_sessions`. Without `session_sources` in the config, the backend reads the sessions of the Smart Classroom on this machine. It finds SC's session directory the way SC does, so no path is configured. It looks in this order:

1. `SMART_CLASSROOM_USERDATA`;
2. the installed desktop app (`%LOCALAPPDATA%\SmartClassroom`);
3. the SC source checkout in this suite.

`GET /api/v1/health` shows which directory was found.

To pick a different SC, for example your SC source checkout while the desktop app is also installed:

1. copy `.env.example` to `.env`;
2. set `EDU_AGENTS_SC_HOME` to the folder that holds SC's `runtime_config.yaml`.

`.env` is not committed, and a variable set in the environment wins over it. The other `EDU_AGENTS_*` settings can go there too.

**With Smart Classroom's model.** Start SC first. Without `--config`, the backend calls SC's text model at `http://127.0.0.1:8000/v1` and reads SC's sessions:

```bash
.venv/Scripts/python -m edu_agents --data-root .dev-data
```

At startup the provider sends SC one short tool call to learn whether its model does native tool calling. `GET /api/v1/health` shows the answer and the model name. The provider's notes on SC's endpoint are in `edu_agents/llm/sc_openai.py`.

The API is at `http://127.0.0.1:8100/api/v1`. Start a homework mission from a fixture session, then follow it:

```bash
curl -X POST http://127.0.0.1:8100/api/v1/missions -H "Content-Type: application/json" \
  -d '{"agent": "homework", "inputs": {"session": {"sc_session_id": "demo-math-7"}}, "params": {"question_count": 4, "grade": 7}}'
curl -N http://127.0.0.1:8100/api/v1/missions/<id>/events      # SSE; or GET /missions/<id>
```

The mission stops at `output_review`. Answer it with `POST /missions/<id>/resume` and one of these actions:

- `approve` with `artifact_version`;
- `edit` with `{"content": {...}}`: the teacher's own text becomes the next version, with no model call;
- `revise` with `{"targets": ["q2"], "feedback": {...}}`;
- `regenerate`;
- `redirect` with `{"comment": ...}`;
- `reject`.

`data_root` defaults to `%ProgramData%\edu-agents\data` on Windows and `/var/lib/edu-agents` on Linux. It holds:

- `db/edu-agents.sqlite`;
- `db/checkpoints.sqlite`;
- `blobs/`;
- `exports/`;
- `profile.yaml`.

## Tests

```bash
.venv/Scripts/python -m pytest          # unit, contract and pack tests
.venv/Scripts/ruff check .
```

`tests/contract` turns the M0 contracts into checks:

- Mission API flows for every resume action, including the stale-version 409 and the closed-interrupt 409;
- cancel and retry;
- event replay from `Last-Event-ID`;
- the stored OpenAPI document;
- store versioning, dedup, soft delete and access checks;
- the pack test kit;
- the isolation rules: packs import only `edu_agents.pack_api`, and the core never imports a pack by name;
- restart recovery.

After an intended API change, regenerate the OpenAPI document with `UPDATE_GOLDEN=1 pytest tests/contract/test_events_and_api.py`.

A pack checks itself with the same kit. See `edu_agents/testing.py`, which provides `validate_pack` and `DryRun`, and `packs/homework/tests/`.

Two more generated files are checked by tests:

- after changing a manifest model, regenerate the manifest schemas with `python -m edu_agents.schemas`;
- after changing dependencies, regenerate `requirements.txt` as its header describes.

## Adding an agent

See [docs/pack-guide.md](docs/pack-guide.md). In short, copy the layout of `packs/homework`:

1. `manifest.yaml` declares the inputs, the params schema, the tools, the planner kind, the review rules, the outputs and the locales. With the Red Hat YAML extension, VS Code completes it from `docs/schemas/`.
2. `hooks.py` subclasses `DefaultHooks` and overrides only what the agent needs, including its checks.
3. Add prompts for each locale, and optionally `tools.py` and `exporters.py`.

The runtime builds the graph from the manifest switches (`planner.kind`, `planner.fallback`, `review.plan_review`, `writes`, `critic`). A pack does not add nodes or edges.

## Status

Built in this slice:

| Area | State |
|---|---|
| Mission graph | All 19 template nodes, manifest switches, `Send` fan-out, the three interrupt kinds, teacher rounds and direct teacher edits, budget reservation, the degradation order (including a partial draft when time runs out during writing), planner fallback, the evidence-pool guard |
| Runner | Queue with N slots, interrupts, resume, cancel, retry from a checkpoint, recovery at startup, expiry of waiting missions, call ledger |
| Mission API | All endpoints in contracts §2.1; `/route` uses keyword matching |
| Material API | SC session import (the local SC session directory is found automatically), query, read, blobs, soft delete, types |
| Store | SQLite + content-addressed blobs, immutable versions, PII policy, scope checks |
| Packs | Built-in `packs/`, `types/` and `locales/`, geo profile; a broken pack is listed as unavailable; a pack's own tools (`tools.py`); manifest schemas for editors; [pack guide](docs/pack-guide.md) |
| Tools | Session read tools, `item_search`, `item_generate` / `item_revise` with a core prompt, `assessment_validate`; tools see a read-only store |
| LLM | SC provider (`sc_openai`): startup capability probe, 503/429 retry within the mission's deadline, invalid tool calls counted as invalid outputs, history sent in a form both SC platforms keep. Native tool calls and the JSON protocol are tested with the mock provider and with a fake SC; not yet run against a live SC |

Next:

- a live run of #106 against SC's model on Windows, then on the PTL machine;
- a way for packs to declare third-party dependencies, e.g. python-pptx for a PPTX exporter (to be decided at review);
- the `sc_http` session source (SC's sessions API);
- retrieval through content_search, then `material_search`;
- `POST /materials` upload;
- docx export;
- the Electron reference UI;
- a CI workflow and CODEOWNERS entries for `edu-agents/`.

### Differences from the M0 documents

None at the moment. The M0 documents (`M0-contracts.md`, `M0-runtime.md`) were aligned with this implementation on 2026-12-16. When the implementation departs from them again, list the difference here until the documents are updated.
