"""Tests for pinned last-resort fallback entries (no network)."""
import json
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from selector import paths as sel_paths
from selector.configio import (ConfigParseError, load_last_resort, parse_last_resort_spec,
                              save_last_resort, write_config, apply_last_resort_pin)


def _passing(model_id, provider):
    return {"id": model_id, "_provider": provider, "_base_url": None,
            "_release_date": "2026-01-01", "_score": 0.5, "_reasoning": 0.0}


def _write_config(tmp_path, fallbacks):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "model:\n  default: old\nfallback_providers:\n"
        + "".join(f'  - {{provider: "{p}", model: "{m}"}}\n' for p, m in fallbacks),
        encoding="utf-8")
    return cfg_path


def _chain(cfg_path):
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    return [(e.get("provider"), e.get("model")) for e in data.get("fallback_providers") or []]


def test_parse_splits_on_first_colon():
    assert parse_last_resort_spec("ollama-launch:inkling-mini-ab:big") == {
        "provider": "ollama-launch", "model": "inkling-mini-ab:big"}


@pytest.mark.parametrize("spec", ["nocolon", ":model", "provider:", ":"])
def test_parse_rejects_specs_without_provider_and_model(spec):
    with pytest.raises(ValueError):
        parse_last_resort_spec(spec)


def test_save_load_roundtrip_and_invalid_skip(tmp_path, monkeypatch):
    lr_path = tmp_path / "last_resort.json"
    monkeypatch.setattr(sel_paths, "LAST_RESORT_PATH", lr_path)

    save_last_resort([{"provider": "ollama-launch", "model": "inkling-mini-ab:big"}])
    assert load_last_resort() == [
        {"provider": "ollama-launch", "model": "inkling-mini-ab:big"}]

    # Invalid entries are skipped; the {"entries": [...]} wrapper is accepted.
    lr_path.write_text(json.dumps({"entries": [
        {"provider": "ollama-launch", "model": "inkling-mini-ab:big"},
        {"provider": "", "model": "nope"},
        {"model": "missing-provider"},
        "not-a-dict",
    ]}), encoding="utf-8")
    assert load_last_resort() == [
        {"provider": "ollama-launch", "model": "inkling-mini-ab:big"}]


def test_last_resort_moves_to_end_and_dedupes(tmp_path, monkeypatch):
    cfg_path = _write_config(tmp_path, [
        ("custom", "a"),
        ("ollama-launch", "inkling-mini-ab:big"),
        ("custom", "b"),
    ])
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(sel_paths, "LAST_RESORT_PATH", tmp_path / "last_resort.json")
    save_last_resort([{"provider": "ollama-launch", "model": "inkling-mini-ab:big"}])

    passing = [_passing("p1/model:free", "openrouter"), _passing("p2/model:free", "nous")]
    write_config(passing, yaml, chosen=None, current_default="old",
                 promote=True, probed_all=[])

    chain = _chain(cfg_path)
    assert chain[-1] == ("ollama-launch", "inkling-mini-ab:big")
    assert chain.count(("ollama-launch", "inkling-mini-ab:big")) == 1
    assert ("custom", "a") in chain and ("custom", "b") in chain


def test_apply_pin_moves_entry_without_touching_default(tmp_path, monkeypatch):
    cfg_path = _write_config(tmp_path, [
        ("custom", "a"),
        ("ollama-launch", "inkling-mini-ab:big"),
        ("custom", "b"),
    ])
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(sel_paths, "LAST_RESORT_PATH", tmp_path / "last_resort.json")
    save_last_resort([{"provider": "ollama-launch", "model": "inkling-mini-ab:big"}])

    assert apply_last_resort_pin() == 1
    chain = _chain(cfg_path)
    assert chain[-1] == ("ollama-launch", "inkling-mini-ab:big")
    assert chain.count(("ollama-launch", "inkling-mini-ab:big")) == 1
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert data["model"]["default"] == "old"


def test_apply_pin_is_noop_without_entries(tmp_path, monkeypatch):
    cfg_path = _write_config(tmp_path, [("custom", "a")])
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(sel_paths, "LAST_RESORT_PATH", tmp_path / "last_resort.json")

    assert apply_last_resort_pin() == 0
    assert _chain(cfg_path) == [("custom", "a")]


def test_apply_pin_refuses_to_rewrite_malformed_config(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.yaml"
    original = "model: {default: old\nfallback_providers: []\n"
    cfg_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(sel_paths, "LAST_RESORT_PATH", tmp_path / "last_resort.json")
    save_last_resort([{"provider": "nous", "model": "old/free"}])

    with pytest.raises(ConfigParseError):
        apply_last_resort_pin()
    assert cfg_path.read_text(encoding="utf-8") == original


def test_rebind_hermes_home_moves_last_resort_path(tmp_path):
    old_home = sel_paths.HERMES_HOME
    old_lr = sel_paths.LAST_RESORT_PATH
    try:
        sel_paths.rebind_hermes_home(tmp_path / "home")
        assert sel_paths.LAST_RESORT_PATH == tmp_path / "home" / "last_resort.json"
    finally:
        sel_paths.rebind_hermes_home(old_home)
        assert sel_paths.LAST_RESORT_PATH == old_lr


def test_last_resort_survives_failed_probe_prune(tmp_path, monkeypatch):
    cfg_path = _write_config(tmp_path, [("ollama-launch", "inkling-mini-ab:big")])
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(sel_paths, "LAST_RESORT_PATH", tmp_path / "last_resort.json")
    save_last_resort([{"provider": "ollama-launch", "model": "inkling-mini-ab:big"}])

    passing = [_passing("p1/model:free", "openrouter")]
    # The pinned model appears in this run's probe set and failed, so the
    # normal prune would drop it; it must come back at the end instead.
    probed_all = [{"id": "inkling-mini-ab:big", "model": "inkling-mini-ab:big",
                   "_provider": "ollama-launch"}]
    write_config(passing, yaml, chosen=None, current_default="old",
                 promote=True, probed_all=probed_all)

    chain = _chain(cfg_path)
    assert chain[-1] == ("ollama-launch", "inkling-mini-ab:big")
    assert chain.count(("ollama-launch", "inkling-mini-ab:big")) == 1
    assert ("openrouter", "p1/model:free") in chain