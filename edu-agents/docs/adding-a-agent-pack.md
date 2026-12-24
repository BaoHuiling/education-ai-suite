<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Writing an agent pack

This guide shows how to add an agent to edu-agents. It is for developers who write a pack, such as the #104 courseware agent. You need Python, and some knowledge of the task the agent does. You do not need to know LangGraph.

The homework pack, [`packs/homework`](../packs/homework), is the full example. This guide refers to it throughout.

## 1. What a pack is

A pack is a directory under `packs/`:

```text
packs/<id>/
  manifest.yaml        what the agent takes, which tools it may use, how it is reviewed, what it outputs
  hooks.py             the agent's own logic: a subclass of DefaultHooks
  schemas/             JSON Schemas of the mission params and of the plan
  prompts/<locale>/    one folder per language: zh-CN, en-US
  tools.py             optional: the pack's own tools
  exporters.py         optional: export formats other than json
  tests/               the pack's tests, run with the core's test kit
```

Every pack runs on the same mission graph. The core owns it:

```text
admit → intake → ensure → [input_request] → planner ⇄ tools / ask_teacher  (or scripted_plan)
      → check_plan → [plan_review] → dispatch → write × N → collect → validate → [critic]
      → save_draft → output_review → finalize
```

A pack cannot add nodes or edges. It changes the graph only through the manifest switches in §3. It fills in the agent-specific part of each node through hooks (§4).

The core provides these for every agent. The pack does not write them:

- the call and time budgets;
- cancel and retry;
- restart recovery;
- the evidence check;
- the teacher review steps;
- the event stream the UI shows.

If your agent needs a flow the graph cannot express, ask for a template change in the core. Do not work around it inside a hook. See §12.

## 2. Start a pack

1. Copy `packs/homework` to `packs/<id>`, using lowercase letters, digits and `_` for the id.
2. Delete what you do not need.
3. In `manifest.yaml`, set:
   - `id` to the directory name;
   - `hooks` to `edu_agents_<id>.hooks:<YourHooks>`.

The pack's Python package is `edu_agents_<id>`, so `hooks.py` is the module `edu_agents_<id>.hooks`.

Check the pack:

```bash
cd edu-agents
.venv/Scripts/python -c "from pathlib import Path; from edu_agents.testing import validate_pack; print(validate_pack(Path('packs/<id>')))"
.venv/Scripts/python -m pytest packs/<id>
```

`validate_pack` returns a list of problems. An empty list means the pack loads. When the backend starts, a pack with problems is listed by `GET /api/v1/agents` with `available: false` and the reason. It does not affect the other packs.

## 3. manifest.yaml

### Editor help

The manifest has a JSON Schema at [`docs/schemas/pack-manifest.schema.json`](schemas/pack-manifest.schema.json). The schema is generated from the loader's own model, so it cannot drift from what the backend accepts. With it, the editor can:

- complete field names;
- list the allowed values;
- show each field's description on hover;
- mark mistakes before you run anything.

To use it:

- **VS Code:** install the Red Hat "YAML" extension (`redhat.vscode-yaml`). Keep this line at the top of the manifest; the homework manifest already has it:

  ```yaml
  # yaml-language-server: $schema=../../docs/schemas/pack-manifest.schema.json
  ```

- **JetBrains IDEs:** go to Settings → Languages & Frameworks → Schemas and DTDs → JSON Schema Mappings, and map the schema file to `packs/*/manifest.yaml`.

Material type manifests (`types/<pack>/<id>.yaml`) have their own schema, `docs/schemas/type-manifest.schema.json`.

### The switches that shape the graph

| Field | Values | Effect |
|---|---|---|
| `planner.kind` | `llm`, `scripted` | `llm`: an LLM reads the inputs with tools and submits a plan. `scripted`: your `scripted_plan` hook makes the plan with fixed tool calls. |
| `planner.fallback` | `scripted`, `none` | For `llm` only. `scripted` uses `scripted_plan` when the LLM planner fails, e.g. invalid replies or no budget left. |
| `planner.scripted_steps` | tool names | The tools `scripted_plan` may call. This is an allowlist; your hook chooses the arguments. |
| `review.plan_review` | `off`, `optional`, `required` | Stop for the teacher to check the plan. With `optional`, it stops only when the request sets `review_plan: true`. |
| `writes` | `true`, `false` | `true`: `dispatch` runs your work items through `write`, in parallel. `false`: `collect` builds the draft from tool results. |
| `critic` | `llm`, `code`, `off` | `code`: your `validate` hook only. `llm`: `validate`, then your `critique` hook. `off`: no check. |

The other fields are:

- `inputs`, `params_schema`, `plan_schema`, `tools`;
- `roles`: model settings per role;
- `budget`, `limits`;
- `outputs`: the material type and the export formats;
- `locales`, `privacy`.

The schema describes each one.

## 4. Hooks

`hooks.py` defines a subclass of `DefaultHooks` and overrides only what the agent needs. Every hook receives `ctx`, which gives:

- the request: `params`, `goal`, `locale`;
- the mission's materials: `materials(type)`, `read_derived`, `read_file`;
- the current `plan`;
- `call_tool(name, args)`;
- `chat(role, ChatRequest)`;
- `prompt(name)`;
- `log(message)`.

Import only from `edu_agents.pack_api` (see §10).

| Hook | Called in | Returns | Default |
|---|---|---|---|
| `intake(req, ctx)` | `intake` | `Start(work, goal)`: working state for later hooks | empty |
| `ensure(ctx)` | `ensure` | `list[Need]`: missing inputs (see §5.2) | nothing missing |
| `brief(ctx)` | `planner` | text that tells the LLM planner the task | params + goal |
| `planner_max_tokens(ctx)` | `planner` | the planner's reply limit for this mission; size it to the largest valid plan, so a runaway reply stops early | `roles.planner.max_tokens` |
| `planner_schema(schema, ctx)` | `planner` | the schema offered as `finish_plan`'s parameters, from a copy of the plan schema; narrow it to what this mission allows (the homework pack: no `"bank"` source without an item bank). Plans are still checked against the pack's plan schema | the plan schema |
| `scripted_plan(ctx)` | `scripted_plan` | the plan (a dict) | runs each `scripted_steps` tool with no arguments |
| `normalize_plan(plan, ctx)` | `check_plan`, first, for a plan the LLM planner submitted (not a teacher's edit) | `(plan, notes)`: the plan with mechanical slips fixed by code (the homework pack: citations reduced to IDs, item-bank slots without a bank, the slot count made equal to the question count, first with listed knowledge points no slot tests), and one step-log line per change | unchanged, no notes |
| `accept(plan, ctx)` | `check_plan` | `list[str]`: problems with the plan | none |
| `cited(plan)` | `check_plan` | the evidence IDs the plan cites | every string under an `evidence` key |
| `describe_plan(plan, ctx)` | `planner`, `scripted_plan` | `list[str]`: one line per part of the plan for the step log (`phase.finished` details). IDs, types and times only, no class text. Build each line with `say(code, text, **values)` so the reference UI can show it as a sentence in the teacher's language | slot id, type, difficulty, number of citations |
| `estimate_write_calls(plan, ctx)` | `planner`, review | LLM calls the write stage will need (reserved in the budget) | 1 |
| `work_items(plan, req, ctx)` | `dispatch` | `list[WorkItem]`: one per `write` call; each names its `targets` | one item for everything |
| `write(item, ctx)` | `write` (in parallel) | `WorkResult(outputs={target: …}, problems={target: […]})` | empty output |
| `merge(results, ctx)` | `collect` | `Candidate(content, targets, evidence)` | `{"results": …}` |
| `validate(cand, ctx)` | `validate` | `Critique` (see §5.4) | clean |
| `critique(cand, ctx)` | `critic` | `Critique` | clean |
| `edited(content, previous, ctx)` | `output_review` | the `Candidate` for the teacher's own edit, or `raise InvalidEdit(problems)` | keeps the targets and evidence |
| `artifact(cand, ctx)` | `save_draft` | `ArtifactDraft(type, title, fields, content, evidence)` | first output type |
| `finalize(artifact, ctx)` | after approval | nothing | nothing |

A target is the unit the teacher can revise, and the unit the core rewrites when a check fails: a question slot, a section, one output.

A `WorkRequest` tells `work_items` why it runs:

| `reason` | When |
|---|---|
| `plan` | the first write |
| `rewrite` | a check failed |
| `teacher_revise` | the teacher revised; `targets` and `feedback` are set |
| `teacher_regenerate` | the teacher asked to write everything again |

Write only the requested targets. On a rewrite or a revise, pass the previous version to the model, so it changes what was asked and keeps the rest.

## 5. Checks

The core always runs the checks below, in this order. You customize them with JSON Schemas and hooks. A check never needs a node of your own.

### 5.1 Params: when the mission starts

`params_schema` is a JSON Schema. `POST /missions` rejects params that do not match it with `400 invalid_params`, and the UI builds the start form from it. Put every range and every allowed value here. The homework pack uses it for `question_count` (1–10), `question_types` and `grade`. Labels for the form go next to each property: `"x-labels": {"zh-CN": …, "en-US": …}`, and for allowed values `"x-enum-labels": {value: {"zh-CN": …, "en-US": …}}`. Without them the UI shows the raw key.

### 5.2 Inputs: `ensure`

Return a `Need` for each thing that is missing:

- a fixable need, `fixable=True`, stops the mission and asks the teacher with an `input_request`, using your `prompt` per locale and `payload_schema`;
- a need that cannot be fixed, `fixable=False`, ends the mission with `input_missing` and your message.

```python
def ensure(self, ctx):
    if not self._segments(ctx):
        return [Need(id="transcript", prompt=MSG["no_transcript"], fixable=False)]
    if self._grade(ctx) is None:
        return [Need(id="grade", prompt=MSG["grade"],
                     payload_schema={"type": "integer", "minimum": 1, "maximum": 12})]
    return []
```

The teacher's answers are in `ctx.answers` when `ensure` runs again.

### 5.3 The plan: `check_plan`

The plan is checked in three layers:

1. **`plan_schema`**: the structure, enforced with JSON Schema.
2. **`accept(plan, ctx)`**: your rules, as a list of problem messages.

   ```python
   def accept(self, plan, ctx):
       problems = []
       n = int(ctx.params.get("question_count", 4))
       if len(plan["slots"]) != n:
           problems.append(f"the plan has {len(plan['slots'])} slots; the teacher asked for {n}")
       wanted = set(ctx.params.get("question_types") or [])
       problems += [f"slot {s['id']}: type {s['type']} was not requested"
                    for s in plan["slots"] if wanted and s["type"] not in wanted]
       return problems
   ```

3. **The evidence check**, which the core always runs. Every ID that `cited(plan)` returns must be the key of an evidence ref that a tool returned in this mission. A model cannot cite a segment it was never shown, and neither can a teacher's plan edit. Override `cited` if your plan keeps citations somewhere other than `evidence` keys. The homework pack adds `bank_item_id`.

What happens when the plan has problems:

- A plan from the LLM planner goes back to the planner with the problems, at most `limits.max_replans` times. After that the fixed-step plan takes over when `planner.fallback` is `scripted`; otherwise the mission stops with `plan_invalid`.
- A plan the teacher edited goes back to the teacher with the problems.

### 5.4 The draft: `validate` and `critique`

Both return a `Critique`:

| Field | Meaning | What the core does |
|---|---|---|
| `items: {target: [problems]}` | these targets are wrong | rewrites only those targets with the problems as feedback, at most `limits.max_rewrites` times; after that, shows them to the teacher as warnings |
| `general: [problems]` | the plan as a whole is wrong | `critique` with an LLM planner: plans again (`max_replans`); otherwise a warning |
| `warnings: [text]` | worth telling the teacher | shown at review; nothing is rewritten |

How to split the work between the two hooks:

- **`validate`** is code: structure, counts, answer keys, duplicates. It is cheap and runs after every write.
- **`critique`** may call the model. It runs only when `validate` is clean and the budget has a call left.

The homework critic is a blind solve: the model answers each question without the key, and code compares the answers.
The questions test what the class taught, so their answers need not be in the class: the critic uses its own subject
knowledge and the class segments only as a reference. For a short answer it judges the reference answer instead.
Only a wrong key on an objective question is rewritten. A short answer judged wrong, or a rewrite that comes back
unchanged, becomes a warning for the teacher. Each question is solved once per version, so after
a rewrite only the rewritten questions are solved again. The writer and the critic see each cited segment together with
what was said after it (up to 300 characters), because planners tend to cite the line where a point starts, such as
a teacher's question, and the teaching follows it.

```python
def validate(self, cand, ctx):
    problems = {}
    for it in cand.content["items"]:
        found = check_item(it)              # from pack_api: options, answer key, blanks
        if found:
            problems[it["slot_id"]] = found
    return Critique(items=problems)
```

Problems a `write` returns in `WorkResult.problems` are treated like `validate` items.

### 5.5 The teacher's own edit: `edited`

At `output_review` the teacher can edit the draft directly (action `edit`). The teacher's content goes to `edited(content, previous, ctx)`, where your pack decides what may change:

- Return a `Candidate` to accept the edit. It becomes the next version, without a model call and without using a teacher round.
- `raise InvalidEdit(["question 2: stem is empty", …])` to refuse it. The draft stays as it was, and the problems are shown to the teacher in `edit_problems`.

After `edited`, the core checks the evidence of the new candidate against the evidence pool. It then runs `validate` and shows any problems as warnings; the teacher's text is never rewritten. The homework pack:

- lets the teacher change, reorder and remove questions, but not add new ones;
- keeps the draft's citations;
- marks changed questions with `teacher_edited: true`.

## 6. Tools

The planner and your hooks reach materials and the model through tools. List the tools the pack may use in `tools`.

**Core tools:**

| Tool | Kind | What it does |
|---|---|---|
| `session_get_topics` | read | lists the session's topics; leave it out when your brief already lists them, or the model reads them twice |
| `session_get_summary` | read | reads the session summary; leave it out when your brief already holds the summary |
| `session_search_transcript` | read | searches the transcript |
| `session_get_segments` | read | reads transcript segments |
| `item_search` | read | searches approved items in the bank |
| `item_generate`, `item_revise` | model | the shared content engine: writes or revises items for slots from evidence |
| `assessment_validate` | compute | checks the structure of an assessment |
| `material_query` | read | lists the mission's inputs of any type, by type and field values, with handles such as `bank#2` |
| `material_search` | read | searches the text of the inputs, keyword and semantic; hits are evidence with a locator |
| `material_read` | read | reads an input's text from a chunk on, or one file or derived form, up to `max_chars` |

**Your own tools.** Put them in `tools.py`, which exports `TOOLS`, a list of `ToolSpec`, and list them in `tools`. Rules:

- the name starts with `<pack id>_`;
- the tool is private to the pack;
- its side effect is `read`, `compute` or `model`. Writing materials (`write`) and anything that leaves the device (`external`) stay in the core, behind its gates.

The planner sees `read` tools automatically; your hooks call any allowed tool with `ctx.call_tool(name, args)`. Adding a tool changes only `tools.py` and `manifest.yaml`, not the core. [Adding a tool](adding-a-tool.md) walks through an example and covers every `ToolSpec` field, what the executor checks for you, evidence refs, model calls and testing.

## 7. Prompts

`prompts/<locale>/<name>.md`, one per role or per output, loaded with `ctx.prompt(name)`. Rules:

- A leading licence comment (`<!-- … -->`) is removed before the model sees the prompt.
- Lookup order: a locale pack's override first, then the pack's own prompt, then the core default.
- The core provides `item_writer`, the prompt of `item_generate` and `item_revise`, so every agent that writes questions shares one engine and one prompt. The model sees each slot's evidence text but no evidence IDs, so it cannot write them into what students read; every item keeps the citations of its slot. Add `prompts/<locale>/item_writer.md` to your pack only if it really needs a different one.
- `planner.md` is required when `planner.kind` is `llm`.
- `critic.md` is required when `critic` is `llm`.

## 8. Outputs and exporters

`outputs[].type` is the material type of the draft. `artifact` builds it:

- `content` is stored as `content.json`;
- `fields` must match the type's `fields_schema`.

The stored JSON is canonical: keys are sorted. **Keep order in lists, not in dict keys.** For example, store `"order": ["lesson_plan", "quiz"]` beside the outputs dict.

`json` export is built in. For any other format, `exporters.py` exports `EXPORTERS = {"md": to_markdown}`, where:

```python
def to_markdown(content: dict, artifact: dict, locale: str) -> tuple[bytes, str, str]:
    return text.encode("utf-8"), "text/markdown", "md"        # data, MIME type, file extension
```

For Word, `pack_api` has `DocxWriter`, so the pack needs no library of its own (see `packs/homework/exporters.py`):

```python
from edu_agents.pack_api import DOCX_MIME, DocxWriter

def to_docx(content: dict, artifact: dict, locale: str) -> tuple[bytes, str, str]:
    doc = DocxWriter(locale)                  # zh-* locales get an East Asian font
    doc.heading(artifact["title"], level=0)
    doc.paragraph("What do leaves need?", lead="1.")
    return doc.to_bytes(), DOCX_MIME, "docx"
```

## 9. Material types

If the agent reads or writes a kind of material that does not exist yet, add a type pack under `types/<pack>/`:

- `<id>.yaml`, which has a schema for editor help;
- the fields schema;
- optionally an extractor, which parses the files into derived forms such as `segments` or `pages`, and into text chunks.

The chunks are what search finds (`material_search`, `GET /materials?q=`). Each is `{"chunk_id", "text", "locator"}`; the locator says where in the material the text is, in one of the type's `locators` kinds, so a hit can be cited. Without an extractor, materials of the type are stored but not searchable. With content search configured, the chunks are also sent to SC's content search for search by meaning; set `semantic: false` in the type manifest for content SC indexes itself, as `sc.session` does.

See `types/sc` for an extractor. Enable the type pack in the geo profile (`type_packs`).

## 10. Rules

- **Imports.** Import only `edu_agents.pack_api`, the standard library and `pydantic`. Everything else under `edu_agents` is internal and may change. A CI test rejects pack code that imports it, and the core never imports a pack by name.
- **Third-party libraries** such as python-pptx are not allowed yet. A way to declare them is planned; ask before you depend on one.
- **Calling the model.** Call the LLM only through `ctx.chat` or a model tool. Never call a model server directly.
- **Student data.** Do not put student names or other personal data in logs (`ctx.log`) or in error messages.
- **Licence header.** Every file starts with the SPDX header.

## 11. Testing

`edu_agents.testing` is the same kit the core uses:

- `validate_pack(pack_dir)`: static checks, covering the manifest, the tools, the schemas, the prompts, the hooks and the exporters.
- `DryRun(...)`: a backend with the mock LLM on a temporary data directory. Its methods:
  - `start`, `wait`, `resume`;
  - `run_to_end`, which approves every review;
  - `api` for any other call.

  `dry.mock.calls` records every model request.

```python
from edu_agents.testing import DryRun, validate_pack

def test_static_kit():
    assert validate_pack(PACK) == []

def test_dry_run():
    with DryRun(packs_dir=PACK.parent) as dry:
        m = dry.start("<id>", {"session": {"sc_session_id": "demo-math-7"}}, {...})
        m = dry.run_to_end(m)
        assert m["status"] == "succeeded"
```

The mock LLM plays the planner, the writer and the critic of the homework template. `behaviour={...}` switches in failure modes:

| Role | Behaviours |
|---|---|
| planner | `garbage`, `abstain`, `loop`, `reread` (keeps reading until reading tools are taken away), `by_topic` (reads segments by topic ID first), `ask`, `invent`, `bank` |
| writer | `bad_answer_first`, `same_question_first` (every first version asks the same question) |
| critic | `disagree_first` |
| any role | `infra_once: [role]`, `delay_s: {role: seconds}` |
| the provider | `offline: "<reason>"`: the provider reports itself down, so the agents are listed as unavailable |

A pack with other prompts can still run on the mock, but the content will not be meaningful. Test the pack's own logic, such as `accept`, `validate` and `edited`, as plain functions too.

The fixture sessions are in `tests/fixtures/sc_sessions`.

## 12. When the template does not fit

Hooks are for the agent's logic, not for flow. Ask for a core change if any of these is true:

- your hook would loop, wait for the teacher, or make several model calls that should each be visible and recoverable;
- the agent needs a second review step;
- the agent needs a conversation;
- the agent should run on a schedule (`mode: conversation` and `mode: triggered` are planned, not built).

The core then adds a node or a switch for every pack, and every pack's tests run against the change.
