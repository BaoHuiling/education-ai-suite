# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Geo profile rules (contracts §9)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from edu_agents.config import REPO_ROOT, GeoProfile, ProfileError, Settings, load_profile
from edu_agents.services import Services

pytestmark = pytest.mark.unit


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    profile, warnings = load_profile(tmp_path)
    assert profile.id == "default" and warnings
    assert profile.default_locale == "zh-CN"
    assert profile.type_packs == ["core", "sc"]
    assert profile.privacy.pii_types_allowed == ["sc.session"]
    assert profile.privacy.external_tools == "off"
    assert profile.missions.waiting_expires_after is None
    assert profile.ui.sc_entry is False


@pytest.mark.parametrize("text", [
    "api_version: 1\nid: cn\nunknown_field: 1\n",
    "api_version: 1\nid: cn\nlocales: [fr-FR]\n",
    "api_version: 1\nid: cn\nprivacy: {retention_default: 180 days}\n",
    "api_version: 1\nid: cn\ndefault_locale: en-US\nlocales: [zh-CN]\n",
    "api_version: 2\nid: cn\n",
    "not: [valid",
])
def test_invalid_file_stops_the_backend(tmp_path: Path, text: str) -> None:
    (tmp_path / "profile.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ProfileError):
        load_profile(tmp_path)


def test_example_profiles_are_valid() -> None:
    paths = list((REPO_ROOT / "profiles").glob("*.yaml"))
    assert paths
    for path in paths:
        GeoProfile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def test_yaml_on_off_is_read_as_text() -> None:
    p = GeoProfile.model_validate(yaml.safe_load("api_version: 1\nid: cn\nprivacy: {external_tools: off}\n"))
    assert p.privacy.external_tools == "off"


def test_unknown_pack_ids_are_reported_not_fatal(tmp_path: Path) -> None:
    profile = GeoProfile(api_version=1, id="x", agents=["homework", "nope"], type_packs=["core", "sc", "ghost"],
                         locale_packs=["missing"])
    svc = Services(Settings(data_root=tmp_path, llm_profiles={"default": {"provider": "mock"}}), profile)
    try:
        assert "homework" in svc.packs.packs
        notices = " ".join(svc.notices)
        assert "nope" in notices and "ghost" in notices and "missing" in notices
        assert svc.health()["notices"] == svc.notices
    finally:
        svc.close()


def test_profile_hides_agents_that_are_not_enabled(tmp_path: Path) -> None:
    svc = Services(Settings(data_root=tmp_path, llm_profiles={"default": {"provider": "mock"}}),
                   GeoProfile(api_version=1, id="x", agents=[]))
    try:
        assert svc.packs.packs == {} and "homework" in svc.packs.disabled
    finally:
        svc.close()
