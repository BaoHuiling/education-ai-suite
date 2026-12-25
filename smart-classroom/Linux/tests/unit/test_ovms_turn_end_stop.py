# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json

import pytest

from utils import ovms_provision
from utils.ovms_provision import ensure_turn_end_stop


def _model(tmp_path, eos_ids, eos_token="<|im_end|>"):
    (tmp_path / "generation_config.json").write_text(json.dumps({"eos_token_id": eos_ids, "use_cache": True}))
    (tmp_path / "tokenizer_config.json").write_text(json.dumps({"eos_token": eos_token}))
    (tmp_path / "tokenizer.json").write_text(json.dumps({"added_tokens": [
        {"id": 248044, "content": "<|endoftext|>"}, {"id": 248046, "content": "<|im_end|>"}]}))
    return tmp_path


def _eos(model_dir):
    return json.loads((model_dir / "generation_config.json").read_text())["eos_token_id"]


def test_adds_the_tokenizer_eos_qwen35_lacks(tmp_path):
    model = _model(tmp_path, 248044)
    assert ensure_turn_end_stop(model) is True
    assert _eos(model) == [248044, 248046]
    assert json.loads((model / "generation_config.json").read_text())["use_cache"] is True
    assert ensure_turn_end_stop(model) is False      # idempotent


@pytest.mark.parametrize("eos_ids", [[248044, 248046], 248046])
def test_leaves_a_config_that_already_stops_at_the_turn_end(tmp_path, eos_ids):
    model = _model(tmp_path, eos_ids)
    assert ensure_turn_end_stop(model) is False
    assert _eos(model) == eos_ids


def test_reads_an_eos_given_as_a_token_object(tmp_path):
    model = _model(tmp_path, 248044, eos_token={"content": "<|im_end|>", "special": True})
    assert ensure_turn_end_stop(model) is True
    assert _eos(model) == [248044, 248046]


@pytest.mark.parametrize("missing", ["generation_config.json", "tokenizer_config.json", "tokenizer.json"])
def test_skips_a_model_without_the_files(tmp_path, missing):
    model = _model(tmp_path, 248044)
    (model / missing).unlink()
    assert ensure_turn_end_stop(model) is False


def test_provisioning_fixes_the_text_gen_model_before_writing_the_config(tmp_path, monkeypatch):
    model = _model(tmp_path, 248044)
    calls = []
    monkeypatch.setattr(ovms_provision, "wait_for_downloader_jobs", lambda: None)
    monkeypatch.setattr(ovms_provision, "text_gen_servable_dir", lambda: model)
    monkeypatch.setattr(ovms_provision, "write_config_json", lambda specs: calls.append(_eos(model)))
    ovms_provision.provision_ovms_models(specs=[])
    assert calls == [[248044, 248046]]
