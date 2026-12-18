import types

import pytest

from components.content_gen.limits import Settings
from model_manager.features import course_prep_feature
from model_manager.features.builtins import register_builtin_features
from model_manager.features.registry import REGISTRY
from model_manager.features import resolve


def _feature(monkeypatch, ocr_enabled: bool):
    monkeypatch.setattr(course_prep_feature, "load_settings", lambda: Settings(ocr_enabled=ocr_enabled))
    return course_prep_feature.CoursePrepFeature()


def test_course_prep_requests_ocr_when_enabled(monkeypatch):
    assert _feature(monkeypatch, True).requires == ["text_gen", "ocr"]


def test_course_prep_does_not_request_ocr_when_disabled(monkeypatch):
    assert _feature(monkeypatch, False).requires == ["text_gen"]


def test_the_default_requirement_is_not_shared_between_instances(monkeypatch):
    _feature(monkeypatch, True)
    assert course_prep_feature.CoursePrepFeature.requires == ["text_gen"]


@pytest.mark.parametrize("ocr_enabled,expected", [(True, True), (False, False)])
def test_ocr_is_a_required_capability_without_content_search(monkeypatch, ocr_enabled, expected):
    register_builtin_features()
    monkeypatch.setitem(REGISTRY, "course_prep", _with_requires(_feature(monkeypatch, ocr_enabled)))
    effective = resolve({"course_prep": True})
    assert effective.needs_capability("ocr") is expected
    assert effective.needs_capability("text_gen")


def _with_requires(feature):
    # The registry entry carries the catalog's label, dependencies and stage.
    original = REGISTRY["course_prep"]
    feature.label, feature.depends_on, feature.stage = original.label, original.depends_on, original.stage
    return feature


def test_make_ocr_fn_follows_the_capability():
    from components.content_gen.ocr_hook import make_ocr_fn

    with_ocr = types.SimpleNamespace(features=types.SimpleNamespace(needs_capability=lambda c: c == "ocr"))
    without = types.SimpleNamespace(features=types.SimpleNamespace(needs_capability=lambda c: False))
    assert make_ocr_fn(with_ocr) is not None
    assert make_ocr_fn(without) is None
    assert make_ocr_fn(types.SimpleNamespace()) is None
