<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Developing edu-agents

For people who change the core, the reference UI or a pack. To install and use edu-agents, see the [README](../README.md). To write an agent, see the [pack guide](adding-a-agent-pack.md) and [adding a tool](adding-a-tool.md).

## Layout

```text
edu-agents/
  edu_agents/            core: runtime, API, store, tools, providers; pack_api.py is the only module packs may import
    runtime/             graph template + builder, node wrapper, runner, hooks interface
    tools/               ToolSpec, executor, built-in tools; materials.py: material_query/search/read for any type
    llm/                 provider interface, mock provider, Smart Classroom provider (sc_openai)
    sources.py           where SC sessions come from: sc_http (SC's API), sc_local_dir (SC's session folder)
    imports.py           import records, uploads (POST /materials)
    retrieval.py         search: SQLite FTS5 keyword index + SC content_search (semantic), RRF, background sync
    documents.py         DocxWriter for pack exporters (through pack_api)
    prompts/             core default prompts, e.g. item_writer for the shared content engine
  packs/homework/        #106 agent pack: manifest, schemas, prompts (zh-CN, en-US), hooks, exporters, tests
  types/core, types/sc   type packs: core.item, core.assessment, sc.session, with their extractors (text chunks)
  profiles/              example geo profiles; the live one is <data_root>/profile.yaml
  config/                settings files: sc-app.yaml (started by the SC app), dev.yaml, dev-mock.yaml (mock LLM + fixtures),
                         docker.yaml (the Linux container)
  Dockerfile, compose.yaml  Linux: the service image (backend + built UI) and its compose project
  docs/schemas/          JSON Schemas of pack and type manifests, for editor completion (checked by a test)
  docs/openapi.json      generated OpenAPI document (checked by a test)
  requirements.txt       pinned runtime dependencies (pyproject.toml keeps the ranges)
  tests/                 unit and contract tests; fixtures/sc_sessions holds synthetic SC session directories
  ui/                    reference UI: React pages (src/), standalone Electron window (electron/)
```

## Run from source

After the installation in the README, add the test tools:

```bash
.venv/Scripts/pip install pytest ruff
```

The backend against the SC you started (`config/dev.yaml`, the default), or with the mock LLM and the synthetic sessions in `tests/fixtures/sc_sessions` (`config/dev-mock.yaml`):

```bash
.venv/Scripts/python -m edu_agents
.venv/Scripts/python -m edu_agents --config config/dev-mock.yaml
```

To work on the pages, run the Vite dev server next to a backend on port 8100. It serves the pages at `http://127.0.0.1:5174/` and forwards `/api`:

```bash
cd ui
npm run dev            # pages only, in a browser
npm run electron:dev   # the desktop window on the dev server
```

`config/dev.yaml` expects SC run from its source folder next to edu-agents (`smart-classroom/Windows`; start it yourself, edu-agents never starts SC): the model at `http://127.0.0.1:8000/v1`, the classes read straight from `../smart-classroom/Windows/storage/smart-classroom`. If you changed `Project` in SC's `runtime_config.yaml`, change `root` to match. Without `session_sources`, classes come through SC's sessions API instead (`config/sc-app.yaml`), which needs SC newer than 2026.3.0 (#262, timestamped transcripts).

Semantic search uses SC's content_search at `content_search_url` (`http://127.0.0.1:9011` in `config/dev.yaml`). It runs only when SC's content search feature is on; otherwise `GET /api/v1/health` shows `retrieval.semantic: unavailable` and search is keyword only. The background worker sends each indexed material version to content_search (`ingest-text`, one call per chunk, bucket and `app` meta key `edu-agents`), polls the tasks, retries failures, and deletes older versions and deleted materials: one `POST /api/v1/object/delete-by-meta` call per version where SC has it (Linux first), else one `cleanup-task` call per chunk. Types whose manifest says `semantic: false` (`sc.session`: SC indexes its classes itself) stay keyword only. Each chunk also carries `store`, a hash of the data folder's path; a new database in a folder that had one first deletes what the old one left (`kv` row `content_search_purge` until done). `index_state` in the database has each version's state. A material imported before an index existed is indexed at the next start.

## Started by Smart Classroom

In a release, edu-agents ships inside the Smart Classroom installer as an optional feature, and SC's desktop app starts and stops the edu-agents service like its own services. edu-agents expects this from SC:

| What | Value |
|---|---|
| Command | `<edu-agents venv>\Scripts\python.exe -m edu_agents --config config/sc-app.yaml`, working directory `edu-agents/`. The venv is separate from SC's: the pinned versions of FastAPI, pydantic and uvicorn differ. |
| Settings | `config/sc-app.yaml`: port 8100, SC at `http://127.0.0.1:8000`, data in `%LOCALAPPDATA%\SmartClassroom\edu-agents` so SC's uninstaller removes it with SC's own data. If SC keeps its user data elsewhere (`SMART_CLASSROOM_USERDATA`), it adds `--data-root <user data>\edu-agents`. |
| What edu-agents uses of SC | SC's model (`/v1`) and sessions API (`/api/v1/sessions`), nothing else. |
| Ready | `GET http://127.0.0.1:8100/api/v1/health` answers 200 once the service runs, whether SC's model is up or not. |
| Pages | Served by the service at `http://127.0.0.1:8100/` (the `ui/dist` build, so build it before packaging). The pages call `window.eduAgents.saveFile(name, bytes)` for "save as" when a preload provides it (see `ui/electron/preload.cjs`); otherwise the browser downloads the file. |
| Stop | Ending the process is safe: missions that were running resume from their last checkpoint at the next start. |

The window in `ui/electron` stays for development and for running edu-agents without the SC app.

Notes on SC's chat endpoint, which the SC provider relies on, are at the top of `edu_agents/llm/sc_openai.py`.

## Tests

```bash
.venv/Scripts/python -m pytest          # unit, contract and pack tests
.venv/Scripts/ruff check .
cd ui && npm run typecheck && npm test  # reference UI: TypeScript check, vitest
```

`tests/contract` turns the M0 contracts into checks. A pack checks itself with the same kit: `edu_agents/testing.py` provides `validate_pack` and `DryRun`; see `packs/homework/tests/`.

## Generated files

Tests compare these with the code. Regenerate them after an intended change:

| File | After | Command |
|---|---|---|
| `docs/openapi.json` | an API change | `UPDATE_GOLDEN=1 .venv/Scripts/python -m pytest tests/contract/test_events_and_api.py` |
| `docs/schemas/*.schema.json` | a change to a manifest model | `.venv/Scripts/python -m edu_agents.schemas` |
| `requirements.txt` | a dependency change in `pyproject.toml` | as its header describes |
