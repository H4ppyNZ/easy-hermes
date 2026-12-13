"""Tests for select-models config writing (no network).

NOTE: config path state lives in ``selector.paths`` (the implementation reads
it from there), so tests patch ``selector.paths.CONFIG_PATH`` — not the
``select-models.py`` facade attribute.  Patching the facade attribute alone
does NOT redirect the write and would clobber the real Hermes config.
"""
import os
import sys
import tempfile

import pytest
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import importlib.util
_spec = importlib.util.spec_from_file_location("select_models", os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "select-models.py"))
sm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sm)

from selector import paths as sel_paths


@pytest.fixture(autouse=True)
def _isolated_last_resort(tmp_path, monkeypatch):
    """Keep pinned last-resort entries out of tests that don't opt in."""
    monkeypatch.setattr(sel_paths, "LAST_RESORT_PATH", tmp_path / "last_resort.json")


def _passing():
    return [
        {"id": "primary/model:free", "_provider": "openrouter", "_base_url": None,
         "_release_date": "2026-01-01", "_score": 0.5, "_reasoning": 0.0},
        {"id": "fallback/model:free", "_provider": "nous", "_base_url": None,
         "_release_date": None, "_score": 0.2, "_reasoning": 0.0},
    ]


def test_write_config_writes_default_and_fallbacks(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("model: {}\n", encoding="utf-8")
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)
    sm.write_config(_passing(), yaml)
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert data["model"]["default"] == "primary/model:free"
    assert data["model"]["provider"] == "openrouter"
    assert any(e.get("model") == "fallback/model:free" for e in data["fallback_providers"])


def test_write_config_merges_existing_fallbacks(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "model:\n  default: old\nfallback_providers:\n  - {provider: custom, model: existing}\n",
        encoding="utf-8")
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)
    sm.write_config(_passing(), yaml)
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    models = [e["model"] for e in data["fallback_providers"]]
    assert "existing" in models
    assert "fallback/model:free" in models


def test_write_config_empty_is_noop(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.yaml"
    original = "model:\n  default: keepme\n"
    cfg_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)
    sm.write_config([], yaml)
    assert cfg_path.read_text(encoding="utf-8") == original


def test_write_config_refuses_to_rewrite_malformed_config(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.yaml"
    original = (
        "providers:\n"
        "  openrouter:\n"
        "    api_key: sk-live-test\n"
        "memory:\n"
        "  enabled: true\n"
        "  prior: keep me\n"
        "agent:\n"
        "  reasoning_overrides:\n"
        "    x: y\n"
        "model:\n"
        "  default: old/model:free\n"
        "fallback_providers: []\n"
        "this is: not: valid: yaml: [\n"
    )
    cfg_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)

    assert sm.write_config(_passing(), yaml) is False
    # The live file must be untouched, and the backup must hold the invalid original.
    assert cfg_path.read_text(encoding="utf-8") == original
    bak = cfg_path.with_suffix(".yaml.bak")
    assert bak.exists()
    assert bak.read_text(encoding="utf-8") == original


def test_write_config_refuses_non_mapping_config(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.yaml"
    original = "- just\n- a list\n"
    cfg_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)

    assert sm.write_config(_passing(), yaml) is False
    assert cfg_path.read_text(encoding="utf-8") == original
