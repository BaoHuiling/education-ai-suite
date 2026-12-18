# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Settings: one address, ``sc_url``, for Smart Classroom's model and its sessions; one settings file
(``config/`` has the common ones)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from edu_agents.config import REPO_ROOT, Settings
from edu_agents.services import Services
from edu_agents.sources import ScHttp

pytestmark = pytest.mark.unit


def settings(tmp_path: Path, **data) -> Settings:
    return Settings.model_validate({"data_root": tmp_path / "data", **data})


def test_model_and_sessions_follow_sc_url(tmp_path):
    local = settings(tmp_path)
    assert local.llm_profiles["default"].base_url == "http://127.0.0.1:8000/v1"
    assert [(s.kind, s.sc_url) for s in local.session_sources] == [("sc_http", "http://127.0.0.1:8000")]
    remote = settings(tmp_path, sc_url="http://10.0.0.5:8000/")
    assert remote.llm_profiles["default"].base_url == "http://10.0.0.5:8000/v1"
    assert [(s.kind, s.sc_url) for s in remote.session_sources] == [("sc_http", "http://10.0.0.5:8000")]
    # what is written out stays as written
    own = settings(tmp_path, llm_profiles={"default": {"base_url": "http://proxy:9000/v1"}}, session_sources=[])
    assert own.llm_profiles["default"].base_url == "http://proxy:9000/v1" and own.session_sources == []


def test_a_local_session_folder_is_given_by_hand(tmp_path):
    for wrong in ({"kind": "sc_local_dir"}, {"root": "sessions"}):          # no kind = sc_http
        with pytest.raises(ValidationError, match="root is the session folder of sc_local_dir"):
            settings(tmp_path, session_sources=[wrong])
    s = settings(tmp_path, session_sources=[{"kind": "sc_local_dir", "root": str(tmp_path / "sessions")}])
    services = Services(s)
    try:
        assert services.health()["session_sources"]["sc_local_dir"]["reason"].startswith("session folder not found")
    finally:
        services.close()


def test_the_backend_reads_sessions_from_sc_url(tmp_path):
    services = Services(settings(tmp_path, sc_url="http://10.0.0.5:8000"))
    try:
        src = services.importer.sources["sc_http"]
        assert isinstance(src, ScHttp) and src.sc_url == "http://10.0.0.5:8000"
    finally:
        services.close()


def test_settings_come_from_one_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)                             # started from anywhere: paths start at edu-agents/
    dev = Settings.load()                                   # default: config/dev.yaml
    assert dev.data_root == REPO_ROOT / ".dev-data" / "data"
    assert [(x.kind, Path(x.root)) for x in dev.session_sources] == [
        ("sc_local_dir", REPO_ROOT.parent / "smart-classroom" / "Windows" / "storage" / "smart-classroom")]
    other = tmp_path / "other.yaml"
    other.write_text("port: 8200\n", encoding="utf-8")
    s = Settings.load(other, data_root=tmp_path)            # --config, --data-root
    assert (s.port, s.data_root, s.session_sources[0].kind) == (8200, tmp_path, "sc_http")


@pytest.mark.parametrize("name", ["sc-app", "dev", "dev-mock"])
def test_the_common_settings_files_load(name, monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    s = Settings.load(REPO_ROOT / "config" / f"{name}.yaml")
    assert (s.host, s.port) == ("127.0.0.1", 8100)
    if name == "sc-app" and os.name == "nt":                # inside SC's user data folder, removed with it
        assert s.data_root == tmp_path / "Local" / "SmartClassroom" / "edu-agents"
