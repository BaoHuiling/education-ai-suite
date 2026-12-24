# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Pack contract (contracts §5, §12): the test kit on every built-in pack, isolation rules, graph switches."""

from __future__ import annotations

import ast
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from edu_agents.config import REPO_ROOT
from edu_agents.testing import DryRun, validate_pack

pytestmark = pytest.mark.contract

PACK_DIRS = sorted(p for p in (REPO_ROOT / "packs").iterdir() if p.is_dir() and not p.name.startswith((".", "_")))
STDLIB = set(sys.stdlib_module_names)
THIRD_PARTY_ALLOWED = {"pydantic"}


@pytest.mark.parametrize("pack_dir", PACK_DIRS, ids=lambda p: p.name)
def test_every_pack_passes_the_static_kit(pack_dir: Path) -> None:
    assert validate_pack(pack_dir) == []


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.append(node.module)
    return out


def _pack_code() -> list[tuple[str, Path]]:
    files = []
    for kind in ("packs", "types"):
        for d in (REPO_ROOT / kind).iterdir():
            if d.is_dir():
                files += [(d.name, f) for f in d.rglob("*.py") if "tests" not in f.relative_to(d).parts]
    return files


@pytest.mark.parametrize("pack,path", _pack_code(), ids=lambda x: x if isinstance(x, str) else x.name)
def test_packs_import_only_the_public_pack_api(pack: str, path: Path) -> None:
    for name in _imports(path):
        root = name.split(".")[0]
        if root in STDLIB or root in THIRD_PARTY_ALLOWED or root == "__future__":
            continue
        if name == "edu_agents.pack_api":
            continue
        own = {f"edu_agents_{pack}", f"edu_agents_types_{pack}".replace("-", "_")}
        assert root in own, f"{path.relative_to(REPO_ROOT)} imports {name}"


def test_core_never_imports_a_pack_by_name() -> None:
    for path in (REPO_ROOT / "edu_agents").rglob("*.py"):
        for name in _imports(path):
            assert not name.startswith("edu_agents_"), f"{path.relative_to(REPO_ROOT)} imports {name}"
        text = path.read_text(encoding="utf-8")
        for pack in PACK_DIRS:
            assert f"edu_agents_{pack.name}" not in text, f"{path.name} names pack {pack.name}"


def test_isolation_check_catches_a_violation(tmp_path: Path) -> None:
    bad = tmp_path / "hooks.py"
    bad.write_text("from edu_agents.store import SqliteMaterialStore\nimport edu_agents_other\n", encoding="utf-8")
    assert _imports(bad) == ["edu_agents.store", "edu_agents_other"]


# --- a broken pack never breaks the others ------------------------------------------------------

def copy_pack(root: Path, name: str, edit: Callable[[dict[str, Any]], None] | None = None,
              hooks: str | None = None) -> None:
    shutil.copytree(REPO_ROOT / "packs" / "homework", root / name, ignore=shutil.ignore_patterns("__pycache__", "tests"))
    path = root / name / "manifest.yaml"
    m = yaml.safe_load(path.read_text(encoding="utf-8"))
    m["id"] = name
    m["hooks"] = f"edu_agents_{name}.hooks:HomeworkHooks"
    if edit:
        edit(m)
    path.write_text(yaml.safe_dump(m, allow_unicode=True), encoding="utf-8")
    if hooks is not None:
        (root / name / "hooks.py").write_text(hooks, encoding="utf-8")


def test_broken_packs_are_listed_unavailable(backend: Callable[..., DryRun], tmp_path: Path) -> None:
    root = tmp_path / "packs"
    copy_pack(root, "homework")
    copy_pack(root, "badtool", lambda m: m["tools"].append("no_such_tool"))
    copy_pack(root, "badhooks", hooks="raise RuntimeError('boom')\n")
    copy_pack(root, "badprompt")
    (root / "badprompt" / "prompts" / "en-US" / "critic.md").unlink()
    copy_pack(root, "badplan")
    (root / "badplan" / "schemas" / "plan.json").write_text('{"type": "array"}', encoding="utf-8")
    dry = backend(packs_dir=root)
    agents = {a["id"]: a for a in dry.api("GET", "/agents").json()}
    assert agents["homework"]["available"] is True
    assert "no_such_tool does not exist" in agents["badtool"]["unavailable_reason"]
    assert "RuntimeError" in agents["badhooks"]["unavailable_reason"]
    assert "critic.md is missing" in agents["badprompt"]["unavailable_reason"]
    assert "a plan is an object" in agents["badplan"]["unavailable_reason"]
    m = dry.wait(dry.start("homework", {"session": {"sc_session_id": "demo-math-7"}},
                           {"question_count": 2, "grade": 7})["id"])
    assert m["status"] == "waiting"


# --- a pack's own tools (tools.py) ----------------------------------------------------------------

PACK_TOOLS = '''
from pydantic import BaseModel

from edu_agents.pack_api import Cost, ToolResult, ToolSpec


class NoArgs(BaseModel):
    pass


def count(ctx, args):
    m = ctx.first("sc.session")
    n = len(ctx.store.read_derived(m.ref(), "segments")) if m else 0
    assert not hasattr(ctx.store, "put")          # tools get a read-only store
    return ToolResult(True, f"{n} segments", f"The session has {n} transcript segments.", {"count": n})


def spec(name, side_effect="read"):
    return ToolSpec(name, "1.0.0", "Count the transcript segments of the session.",
                    {"zh-CN": "统计片段", "en-US": "Count segments"}, NoArgs, None, side_effect, Cost(), count)


TOOLS = [spec("NAME_segment_count")] + EXTRA
'''


OWN_HOOKS = """

class OwnHooks(HomeworkHooks):
    def intake(self, req, ctx):
        start = super().intake(req, ctx)
        start.work["segments"] = ctx.call_tool("own_segment_count", {}).data["count"]
        return start
"""


def test_a_pack_can_bring_its_own_tools(backend: Callable[..., DryRun], tmp_path: Path) -> None:
    root = tmp_path / "packs"
    for name, extra in (("own", "[]"), ("badname", '[spec("segment_count2")]'),
                        ("badeffect", '[spec("badeffect_send", "external")]')):
        copy_pack(root, name, lambda m, n=name: m["tools"].append(f"{n}_segment_count"))
        (root / name / "tools.py").write_text(PACK_TOOLS.replace("NAME", name).replace("EXTRA", extra), encoding="utf-8")
    copy_pack(root, "other", lambda m: m["tools"].append("own_segment_count"))
    hooks = root / "own" / "hooks.py"
    hooks.write_text(hooks.read_text(encoding="utf-8") + OWN_HOOKS, encoding="utf-8")
    manifest = root / "own" / "manifest.yaml"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace(":HomeworkHooks", ":OwnHooks"), encoding="utf-8")

    dry = backend(packs_dir=root)
    agents = {a["id"]: a for a in dry.api("GET", "/agents").json()}
    assert agents["own"]["available"] is True
    assert "named badname_<name>" in agents["badname"]["unavailable_reason"]
    assert "side effect external is reserved" in agents["badeffect"]["unavailable_reason"]
    assert "own_segment_count does not exist" in agents["other"]["unavailable_reason"]   # private to its pack

    m = dry.wait(dry.start("own", {"session": {"sc_session_id": "demo-math-7"}}, {"question_count": 2, "grade": 7})["id"])
    assert m["status"] == "waiting"
    offered = {t["function"]["name"] for t in dry.mock.calls[0].tools or []}
    assert "own_segment_count" in offered                           # the planner sees it like a core tool
    events = dry.api("GET", f"/missions/{m['id']}/events", headers={"Accept": "application/json"}).json()["events"]
    ran = [e["data"] for e in events if e["type"] == "tool.result" and e["data"]["tool"] == "own_segment_count"]
    assert ran and ran[0]["ok"] and ran[0]["summary"] == "18 segments"   # the hook called it; the store was read-only


# --- manifest switches change the graph, not the runtime (runtime §9) ---------------------------

def test_scripted_pack_uses_the_same_template(backend: Callable[..., DryRun], tmp_path: Path) -> None:
    """The #104 / #106-ext shape: scripted planner, no plan review, code critic."""
    root = tmp_path / "packs"

    def scripted(m: dict[str, Any]) -> None:
        m["planner"] = {"kind": "scripted", "scripted_steps": ["session_get_segments"]}
        m["review"] = {"plan_review": "off", "output_review": "required"}
        m["critic"] = "code"

    copy_pack(root, "fixed", scripted)
    (root / "fixed" / "prompts" / "zh-CN" / "planner.md").unlink()
    (root / "fixed" / "prompts" / "en-US" / "critic.md").unlink()
    dry = backend(packs_dir=root)
    graph = dry.services.graph(dry.services.packs.get("fixed")).get_graph()
    nodes = set(graph.nodes)
    assert {"planner", "tools", "ask_teacher", "plan_review", "critic"}.isdisjoint(nodes)
    assert {"scripted_plan", "check_plan", "dispatch", "write", "validate", "save_draft", "output_review"} <= nodes
    m = dry.wait(dry.start("fixed", {"session": {"sc_session_id": "demo-math-7"}}, {"question_count": 3, "grade": 7})["id"])
    assert m["status"] == "waiting" and m["plan_source"] == "scripted"
    assert m["budget"]["llm_calls"]["used"] == 2                # two writes; no planner, no critic call
    assert dry.mock.calls and all(not c.caller.endswith("/planner") for c in dry.mock.calls)


def test_full_template_graph_has_the_expected_nodes(dry: DryRun) -> None:
    graph = dry.services.graph(dry.services.packs.get("homework")).get_graph()
    assert set(graph.nodes) - {"__start__", "__end__"} == {
        "admit", "intake", "ensure", "input_request", "planner", "tools", "ask_teacher", "scripted_plan",
        "check_plan", "plan_review", "dispatch", "write", "collect", "validate", "critic", "save_draft",
        "output_review", "finalize", "stop"}


# --- the shared content engine's prompt ---------------------------------------------------------------

def test_item_writer_prompt_comes_from_the_core_unless_the_pack_overrides_it(backend: Callable[..., DryRun],
                                                                            tmp_path: Path) -> None:
    root = tmp_path / "packs"
    copy_pack(root, "homework")
    copy_pack(root, "custom")
    (root / "custom" / "prompts" / "zh-CN" / "item_writer.md").write_text("CUSTOM ITEM WRITER", encoding="utf-8")
    dry = backend(packs_dir=root)

    def writer_system(agent: str) -> str:
        start = len(dry.mock.calls)
        m = dry.start(agent, {"session": {"sc_session_id": "demo-math-7"}}, {"question_count": 2, "grade": 7})
        assert dry.wait(m["id"])["status"] == "waiting"
        calls = [c for c in dry.mock.calls[start:] if c.caller.endswith("/writer")]
        return calls[0].messages[0]["content"]

    assert writer_system("homework").startswith("你为老师编写题目")       # core default, licence header stripped
    assert writer_system("custom") == "CUSTOM ITEM WRITER"
