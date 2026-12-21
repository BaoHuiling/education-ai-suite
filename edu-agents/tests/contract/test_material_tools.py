# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""material_query / material_search / material_read (contracts §4.5) over a mission's inputs."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from edu_agents.models import MaterialDraft, MaterialRef, Source
from edu_agents.retrieval import ReadOnlyRetrieval
from edu_agents.testing import DryRun
from edu_agents.tools import ReadOnlyStore, ToolContext, ToolResult

TOPICS = ["photosynthesis in the leaves", "water moving up the stem", "roots taking in minerals",
          "seeds and germination", "pollination by insects"]


def transcript() -> bytes:
    lines = []
    for n in range(40):
        topic = TOPICS[n // 8]
        lines.append(f"[{n * 15}-{n * 15 + 15}] TEACHER: Part {n + 1} of the class talks about {topic} in some detail "
                     f"so that every student can follow the idea.")
    return "\n".join(lines).encode()


@pytest.fixture
def inputs(dry: DryRun, tmp_path: Path) -> dict[str, list[MaterialRef]]:
    path = tmp_path / "biology.txt"
    path.write_bytes(transcript())
    r = dry.api("POST", "/materials", json={"type": "sc.session", "files": {"transcript_ts": str(path)},
                                            "fields": {"sc_session_id": "bio-1"}})
    iid = r.json()["import_id"]
    for _ in range(200):
        rec = dry.api("GET", f"/imports/{iid}").json()
        if rec["status"] != "running":
            break
        time.sleep(0.05)
    assert rec["status"] == "done", rec
    session = dry.services.store.get(rec["material_id"])
    bank = []
    for stem, qtype, kps in [("What do leaves need for photosynthesis?", "short_answer", ["photosynthesis"]),
                             ("Roots take in minerals.", "true_false", ["roots", "minerals"])]:
        m = dry.services.store.put(MaterialDraft(type="core.item", title=stem, source=Source(kind="upload"), fields={
            "stem": stem, "type": qtype, "answer": "true", "knowledge_points": kps, "status": "approved"}))
        dry.services.retrieval.index(m)
        bank.append(m.ref())
    return {"session": [session.ref()], "bank": bank}


def run(dry: DryRun, inputs: dict[str, list[MaterialRef]], tool: str, **args: Any) -> ToolResult:
    ctx = ToolContext(mission_id="msn_test", locale="en-US", params={}, inputs=inputs,
                      store=ReadOnlyStore(dry.services.store), llm=lambda role, req: None, prompt=lambda name: "",
                      capabilities=lambda role: None, retrieval=ReadOnlyRetrieval(dry.services.retrieval))
    spec = dry.services.tools[tool]
    return spec.run(ctx, spec.args.model_validate(args))


def test_tools_are_offered_to_models(dry: DryRun) -> None:
    for name in ("material_query", "material_search", "material_read"):
        spec = dry.services.tools[name]
        assert spec.side_effect == "read" and json.dumps(spec.openai())


def test_material_query_lists_inputs_by_handle(dry: DryRun, inputs: dict[str, list[MaterialRef]]) -> None:
    r = run(dry, inputs, "material_query")
    assert r.data["materials"] == ["session#1", "bank#1", "bank#2"] and r.refs == []
    assert run(dry, inputs, "material_query", type="core.item").data["materials"] == ["bank#1", "bank#2"]
    assert run(dry, inputs, "material_query", fields={"type": "true_false"}).data["materials"] == ["bank#2"]
    assert run(dry, inputs, "material_query", fields={"knowledge_points": "minerals"}).data["materials"] == ["bank#2"]
    nothing = run(dry, inputs, "material_query", type="core.assessment")
    assert nothing.ok and nothing.progress is False


def test_material_search_returns_citable_passages(dry: DryRun, inputs: dict[str, list[MaterialRef]]) -> None:
    r = run(dry, inputs, "material_search", query="germination of seeds", k=3)
    assert r.ok and r.data["mode"] == "keyword"
    top = r.data["hits"][0]
    assert top["material"] == "session#1" and top["locator"]["kind"] == "range"
    assert "seeds and germination" in r.observation.splitlines()[0]
    session = inputs["session"][0]
    assert (r.refs[0].material_id, r.refs[0].version, r.refs[0].sha256) == (session.material_id, session.version,
                                                                            session.sha256)
    assert r.refs[0].locator.kind == "range" and r.refs[0].locator.key().startswith("s")

    items = run(dry, inputs, "material_search", query="photosynthesis", types=["core.item"])
    assert [h["material"] for h in items.data["hits"]] == ["bank#1"]
    missing = run(dry, inputs, "material_search", query="volcano")
    assert missing.ok and missing.progress is False and missing.refs == []


def test_material_read_text_and_parts(dry: DryRun, inputs: dict[str, list[MaterialRef]]) -> None:
    first = run(dry, inputs, "material_read", material="session#1", max_chars=1000)
    assert first.observation.startswith("[c0001 s0001–") and first.data["next_chunk"] == "c0002"
    assert all(ref.locator.kind == "range" for ref in first.refs)
    later = run(dry, inputs, "material_read", material="session#1", chunk_id=first.data["next_chunk"])
    assert later.observation.startswith("[c0002 ")

    seg = run(dry, inputs, "material_read", material="session#1", part="segments", max_chars=300)
    assert seg.observation.startswith('[{"end_s": 15.0') and "more characters" in seg.observation
    assert seg.refs[0].locator.kind == "whole"
    raw = run(dry, inputs, "material_read", material="session#1", part="transcript_ts", max_chars=200)
    assert raw.observation.startswith("[0-15] TEACHER: Part 1")

    item = run(dry, inputs, "material_read", material="bank#2")
    assert item.observation.startswith("[c0001]\nRoots take in minerals.")

    def code(r: ToolResult) -> str:
        return r.error.code if r.error else ""
    assert code(run(dry, inputs, "material_read", material="bank#9")) == "unknown_material"
    assert code(run(dry, inputs, "material_read", material="session#1", part="slides")) == "unknown_part"
    assert code(run(dry, inputs, "material_read", material="session#1", chunk_id="c0999")) == "unknown_chunk"
