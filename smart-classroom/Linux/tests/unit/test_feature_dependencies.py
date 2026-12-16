# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Validate the feature dependency graph declared across model_manager/features.

model_manager/features/resolver.py auto-enables whatever a live feature depends
on, so every `depends_on` entry must name a real, registered feature.

The graph is read from source with no imports: model_manager/features/
asr_feature.py pulls in `pipeline` and `components.ffmpeg`, so importing REGISTRY
would drag OpenVINO into a unit test.
"""

import ast
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[2]
_FEATURES_DIR = _ROOT / "model_manager" / "features"


def _class_literal(node: ast.ClassDef, name: str):
    """A class-level `name: T = <literal>`, or None when absent."""
    for statement in node.body:
        target = getattr(statement, "target", None)
        if isinstance(statement, ast.AnnAssign) and isinstance(target, ast.Name) and target.id == name:
            return ast.literal_eval(statement.value)
    return None


def _python_graph() -> dict:
    graph = {}
    for source in sorted(_FEATURES_DIR.glob("*_feature.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            feature_id = _class_literal(node, "id")
            if feature_id is None:
                continue
            graph[feature_id] = sorted(_class_literal(node, "depends_on") or [])
    return graph


def test_every_dependency_is_a_known_feature():
    graph = _python_graph()
    for feature_id, dependencies in graph.items():
        unknown = [dep for dep in dependencies if dep not in graph]
        assert not unknown, f"{feature_id} depends on unregistered feature(s): {unknown}"


def test_config_has_enabled_flag_for_every_feature():
    features = yaml.safe_load((_ROOT / "config.yaml").read_text(encoding="utf-8-sig"))["features"]
    assert features.keys() == _python_graph().keys()
    for feature_id, settings in features.items():
        assert isinstance(settings["enabled"], bool), f"{feature_id} needs a boolean enabled flag"
