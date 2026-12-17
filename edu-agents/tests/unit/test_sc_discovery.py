# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""``sc_local_dir`` finds SC's session directory the way SC does, so it needs no path in the settings."""

from __future__ import annotations

from pathlib import Path

import pytest

from edu_agents.config import Settings
from edu_agents.sources import ScLocalDir

pytestmark = pytest.mark.unit


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for var in ("SMART_CLASSROOM_USERDATA", "LOCALAPPDATA", "EDU_AGENTS_CONFIG", "EDU_AGENTS_SC_HOME",
                "EDU_AGENTS_DATA_ROOT", "EDU_AGENTS_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_sc_home_uses_its_runtime_config(tmp_path: Path, clean_env: pytest.MonkeyPatch) -> None:
    home = tmp_path / "sc"
    (home / "data" / "myclass" / "20261214-090000-abcd").mkdir(parents=True)
    (home / "runtime_config.yaml").write_text('"Project":\n  "name": "myclass"\n  "location": "data/"\n', encoding="utf-8")
    src = ScLocalDir("sc", None, "http://sc", sc_home=home, suite_root=tmp_path / "none")
    assert src.root == home / "data/" / "myclass" and src.health() is None
    assert [s.session_id for s in src.list_sessions()] == ["20261214-090000-abcd"]


def test_desktop_app_data_dir(tmp_path: Path, clean_env: pytest.MonkeyPatch) -> None:
    (tmp_path / "SmartClassroom" / "storage" / "smart-classroom").mkdir(parents=True)
    clean_env.setenv("LOCALAPPDATA", str(tmp_path))
    src = ScLocalDir("sc", None, "http://sc", suite_root=tmp_path / "none")
    assert src.found_by == "installed SC desktop app" and src.health() is None
    clean_env.setenv("SMART_CLASSROOM_USERDATA", str(tmp_path / "custom"))
    (tmp_path / "custom" / "storage" / "smart-classroom").mkdir(parents=True)
    assert ScLocalDir("sc", None, "http://sc", suite_root=tmp_path / "none").found_by == "SMART_CLASSROOM_USERDATA"


def test_source_checkout_in_the_same_suite(tmp_path: Path, clean_env: pytest.MonkeyPatch) -> None:
    sc = tmp_path / "smart-classroom" / "Windows"
    (sc / "storage" / "smart-classroom").mkdir(parents=True)
    src = ScLocalDir("sc", None, "http://sc", suite_root=tmp_path)
    assert src.found_by.startswith("SC source checkout") and src.health() is None


def test_not_found_says_where_it_looked(tmp_path: Path, clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("LOCALAPPDATA", str(tmp_path))
    src = ScLocalDir("sc", None, "http://sc", suite_root=tmp_path / "none")
    assert src.found_by == "not found" and "SmartClassroom" in (src.health() or "")


def test_settings_add_the_local_sc_source_by_default(clean_env: pytest.MonkeyPatch) -> None:
    assert [s.kind for s in Settings.load(env_file=None).session_sources] == ["sc_local_dir"]
    assert Settings.load(env_file=None).session_sources[0].root is None
    assert Settings.load(env_file=None, session_sources=[]).session_sources == []


def test_sc_home_from_the_env_file_beats_the_search(tmp_path: Path, clean_env: pytest.MonkeyPatch) -> None:
    sc = tmp_path / "sc-src"
    (sc / "storage" / "smart-classroom").mkdir(parents=True)
    (tmp_path / "SmartClassroom" / "storage" / "smart-classroom").mkdir(parents=True)
    clean_env.setenv("LOCALAPPDATA", str(tmp_path))                 # an installed app exists too
    env = tmp_path / ".env"
    env.write_text(f'# developer settings\nEDU_AGENTS_SC_HOME="{sc}"\nEDU_AGENTS_DATA_ROOT={tmp_path / "d"}\n',
                   encoding="utf-8")
    settings = Settings.load(env_file=env)
    assert settings.session_sources[0].sc_home == str(sc) and settings.data_root == tmp_path / "d"
    src = ScLocalDir("sc", None, "http://sc", sc_home=Path(settings.session_sources[0].sc_home))
    assert src.found_by.startswith("sc_home") and src.root == sc / "./storage" / "smart-classroom"

    clean_env.setenv("EDU_AGENTS_SC_HOME", str(tmp_path / "other"))   # the environment wins over the file
    assert Settings.load(env_file=env).session_sources[0].sc_home == str(tmp_path / "other")
    explicit = Settings.load(env_file=env, session_sources=[{"kind": "sc_local_dir", "root": "x"}])
    assert explicit.session_sources[0].sc_home is None                 # a configured root is left alone
