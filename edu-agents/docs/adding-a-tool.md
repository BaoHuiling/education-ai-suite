<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Adding a tool

A tool is how the planner model and your hooks reach materials and the model. This page shows how to add one. For the rest of a pack, see the [pack guide](adding-a-agent-pack.md).

## 1. Pack tool or core tool

Most new tools belong to the pack that needs them.

| The tool… | Put it in | What you change |
|---|---|---|
| is used by one agent, and only reads, computes or calls the model | the pack: `packs/<id>/tools.py` | `tools.py` and `manifest.yaml` in your pack; no core change |
| is useful to several agents | the core: `edu_agents/tools/builtin.py` | the core, reviewed by the core owners |
| writes materials (`write`) or sends data off the device (`external`) | the core only | the core, reviewed by the core owners; design it with them first |

A pack tool never needs a change to the graph, the Mission API, the database or the UI.

## 2. Add a pack tool

The example adds `homework_teacher_questions` to the homework pack. It lists the questions the teacher asked the class.

### Step 1: write `tools.py`

`packs/homework/tools.py` exports `TOOLS`, a list of `ToolSpec`:

```python
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The homework pack's own tools."""

from pydantic import BaseModel, ConfigDict, Field

from edu_agents.pack_api import Cost, EvidenceRef, Locator, ToolResult, ToolSpec

SESSION = "sc.session"


class TeacherQuestionsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=10, ge=1, le=30, description="How many questions to return.")


def teacher_questions(ctx, args):
    m = ctx.first(SESSION)                                   # needs_types guarantees there is one
    segs = ctx.store.read_derived(m.ref(), "segments")
    asked = [s for s in segs if s["role"] == "teacher" and ("?" in s["text"] or "？" in s["text"])]
    asked = asked[: args.limit]
    if not asked:
        return ToolResult(True, "no questions", "The teacher asked the class no questions.",
                          {"seg_ids": []}, progress=False)
    observation = "\n".join(f"{s['seg_id']}: {s['text'][:160]}" for s in asked)
    refs = [EvidenceRef(material_id=m.id, version=m.version, sha256=m.content_sha256,
                        locator=Locator(kind="segment", seg_id=s["seg_id"], start_s=s["start_s"], end_s=s["end_s"]))
            for s in asked]
    return ToolResult(True, f"{len(asked)} questions", observation,
                      {"seg_ids": [s["seg_id"] for s in asked]}, refs)


TOOLS = [
    ToolSpec("homework_teacher_questions", "1.0.0",
             "List the questions the teacher asked the class, with their segment IDs.",
             {"zh-CN": "读取老师的课堂提问", "en-US": "Read the teacher's questions"},
             TeacherQuestionsArgs, None, "read", Cost(), teacher_questions,
             needs_types=(SESSION,), reads_pii=True),
]
```

Import only from `edu_agents.pack_api`. CI rejects a pack that imports other core modules.

### Step 2: allow it in `manifest.yaml`

```yaml
tools: [session_search_transcript, session_get_segments, item_search, item_generate, item_revise,
        assessment_validate, homework_teacher_questions]
```

`tools` is the allowlist. A tool that is not listed cannot be called, not even by your own hooks. If the pack uses `planner.kind: scripted`, also add the tool to `planner.scripted_steps` when `scripted_plan` should call it.

### Step 3: decide who calls it

| Side effect | Planner model | Your hooks |
|---|---|---|
| `read` | sees it automatically: its description and the JSON Schema of its arguments | can call it |
| `compute`, `model` | does not see it | call it with `ctx.call_tool(name, args)` |

The planner prompt does not need to name the tool. If the model should prefer it in some situations, add a sentence to the pack's `planner.md`.

Calling it from a hook:

```python
class HomeworkHooks(DefaultHooks):
    def intake(self, req, ctx):
        start = super().intake(req, ctx)
        result = ctx.call_tool("homework_teacher_questions", {"limit": 5})
        start.work["asked"] = result.data["seg_ids"] if result.ok else []
        return start
```

The evidence refs a tool returns join the mission's evidence pool, whether the planner or a hook made the call.

### Step 4: test it

`validate_pack` checks the declaration, so the pack's existing `test_static_kit` covers it:

- `TOOLS` is a list of `ToolSpec`;
- the name starts with `<pack id>_` and does not clash with a core tool;
- the side effect is `read`, `compute` or `model`;
- every name in `tools` exists.

Add a behaviour test to `packs/<id>/tests/`. A `read` tool, for example, should be offered to the planner and return what you expect:

```python
def test_teacher_questions_is_offered_to_the_planner() -> None:
    with DryRun() as dry:
        m = dry.wait(dry.start("homework", {"session": {"sc_session_id": "demo-math-7"}},
                               {"question_count": 2, "grade": 7})["id"])
        offered = {t["function"]["name"] for t in dry.mock.calls[0].tools or []}
        assert "homework_teacher_questions" in offered
```

To check what the tool returned, read the mission's `tool.result` events from `GET /missions/<id>/events`.

## 3. ToolSpec fields

Positional, in this order:

| Field | Meaning |
|---|---|
| `name` | `<pack id>_<verb or noun>` for a pack tool. The model sees it. |
| `version` | Bump it when the behaviour changes. The M1 runtime does not read it yet. |
| `description` | One sentence for the model: what the tool returns and when to use it. |
| `label` | The name a UI shows, in `zh-CN` and `en-US`. |
| `args` | A pydantic model. Its JSON Schema is what the model fills in. Use `extra="forbid"`, bounds (`ge`, `le`, `max_length`) and a `description` on each field. |
| `result` | An optional pydantic model of `data`, as documentation. Pass `None` if you have none. |
| `side_effect` | `read`, `compute` or `model` for a pack tool. |
| `cost` | `Cost(llm_calls=n)`: the most model calls one run can make. The `seconds` field is not used yet. |
| `run` | `run(ctx, args) -> ToolResult`. `ctx` is a `ToolContext`; `args` is an instance of your `args` model. |

Keyword fields, all optional:

| Field | Default | Meaning |
|---|---|---|
| `needs_types` | `()` | Material types the tool needs, e.g. `("sc.session",)`. Without such an input, the tool is hidden from the planner, and a call fails with `tool_unavailable`. |
| `available` | always | `available(ctx) -> str \| None`: return a reason to hide the tool for this mission. |
| `precondition` | always | `precondition(ctx, args) -> str \| None`: return a reason to refuse these arguments. The model sees it as `precondition_failed`. |
| `idempotent` | `True` | Same arguments, same result within a mission. Set it to `False` if the result can change, so repeat calls are not served from the cache. |
| `timeout_s` | `30` | Time limit of a `read` or `compute` run. A `model` tool is bounded by the LLM provider's timeout instead. |
| `max_observation` | `2000` | The observation is cut to this many characters. |
| `reads_pii` | `False` | Declare `True` if the tool reads student data, such as a transcript. The M1 runtime records it but does not act on it yet. |
| `display` | empty: the step log shows only the tool name | `display(args) -> str`: what the step log shows of a call, built from the validated arguments, e.g. `topics t2, t3`. IDs, counts and types only: never text from the class or text the model wrote (a query can echo a student's words). It goes into the `tool.called` event, cut to 200 characters; an exception in it is ignored. Return `say(code, text, **values)` (from `pack_api`) to give the reference UI a message code to show as a sentence in the teacher's language; the same works for `ToolResult.summary`. |

## 4. What the executor does for you

Every call, from the planner or from a hook, goes through the executor, in this order:

1. **Allowlist and availability.** The tool must be in the manifest's `tools` and pass `needs_types` and `available`. An `external` tool also needs the geo profile to allow external tools.
2. **Arguments.** They are validated against `args`. Errors go back to the model as `invalid_args`.
3. **Precondition.**
4. **Budget.** If fewer model calls are left than `cost.llm_calls`, the call is refused and the mission degrades (contracts §4.3).
5. **Repeat calls.** A `read` or `compute` tool with `idempotent=True` runs once per mission for the same arguments. A repeat gets the stored result with `progress=False`. Model tools always run again, so a teacher's "regenerate" gets a new answer.
6. **Run.** It runs with the time limit. An exception in your code becomes `tool_failed` for the model and is logged; it does not crash the mission. The observation is cut to `max_observation`.
7. **Events.** Every call emits `tool.called` (with your `display`) and `tool.result` (with your `summary`).

Don't repeat these checks in your tool.

## 5. Writing `run`

- **`ToolResult(ok, summary, observation, data, refs, progress=True)`.**
  - `summary`: a few words for the event log and the UI, e.g. `"3 questions"`.
  - `observation`: the text the planner model reads. Keep it short and give IDs the model can cite.
  - `data`: structured output for hooks.
  - `refs`: evidence refs.
  - `progress`: return `False` when the call found nothing new. After a few such turns in a row, the runtime makes the planner finish.
- **Evidence refs.** If the observation shows the model any content, return an `EvidenceRef` for each piece: the material, its version and sha256, and a locator. Locator kinds are `segment`, `page`, `slide`, `item`, `row`, `range` and `whole`. A plan or draft may cite only IDs that some tool returned in this mission, so content without refs cannot be cited.
- **Reading materials.** Use `ctx.first(type)` or `ctx.materials(type)` for the mission's inputs, and `ctx.store` for the rest. The store is read-only: `get`, `versions`, `query`, `find_by_source`, `read_file` and `read_derived`. Saving is the runtime's job.
- **Calling the model** (`side_effect="model"`). Call it only through `ctx.chat(role, ChatRequest(...))`, with a role from the manifest's `roles` (`planner`, `writer` or `critic`). The call is then counted in the budget, recorded in the call ledger and replayed, not repeated, after a crash. Load prompts with `ctx.prompt(name)`, which reads `prompts/<locale>/<name>.md`; add the file for every locale. Use `ctx.capabilities(role).structured_output` to decide whether to send a `response_schema`. Set `cost=Cost(llm_calls=…)` to the most calls one run makes.
- **Failures.** Return `failed(code, message)` for a failure the model can react to, e.g. `failed("not_found", "no slide 12")`. Raise only for bugs.
- **No side doors.** No network access, no model server called directly, no writes to disk. Keep student data out of logs and error messages.

## 6. Add a core tool

Only for a tool that several agents use, or one that writes or leaves the device:

1. Add the function, its argument model and its `ToolSpec` to `edu_agents/tools/builtin.py`, and return it from `builtin_tools()`. A core tool's name has no pack prefix.
2. Add a row to the core tool table in the [pack guide, section 6](adding-a-agent-pack.md#6-tools).
3. Add tests under `tests/`.
4. Packs list it in `manifest.yaml` to use it.

There is no `write` or `external` tool yet. Agree on the design with the core owners before adding one: such a tool needs a gate, e.g. teacher approval or the geo profile's `external_tools` switch.

## 7. Checklist

- [ ] The name is `<pack id>_…`, and the description tells the model when to use the tool.
- [ ] `args` has bounds and field descriptions, and forbids extra keys.
- [ ] The side effect and `Cost` are right; a model tool goes through `ctx.chat`.
- [ ] Content shown to the model comes with evidence refs.
- [ ] The tool is listed in `manifest.yaml` (and in `scripted_steps` if a scripted plan calls it).
- [ ] Every locale has its prompt, if the tool loads one.
- [ ] `validate_pack` passes, and a behaviour test exists.
