"""Tests for hermes-ollama-selector.py config handling (no network)."""
import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ollama_selector_under_test", REPO / "hermes-ollama-selector.py")
assert SPEC is not None


@pytest.fixture
def ollama_mod(monkeypatch):
    mod = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(mod)
    monkeypatch.setattr(mod, "fetch_models", lambda base_url: [{
        "name": "llama3:latest", "size": None, "context_length": None,
        "parameter_size": "8B", "capabilities": [],
    }])
    monkeypatch.setattr(mod, "_post_chat", lambda *a, **k: (
        "ok", {"choices": [{"message": {"content": "2"}, "finish_reason": "stop"}]},
        200, 10))
    return mod


def _run_apply(mod, tmp_path):
    old_argv = sys.argv
    sys.argv = ["hermes-ollama-selector.py", "--hermes-home", str(tmp_path),
                "--apply", "--base-url", "http://localhost:11434"]
    try:
        mod.main()
        return 0
    except SystemExit as e:
        return e.code if e.code is not None else 0
    finally:
        sys.argv = old_argv


def test_ollama_load_config_refuses_malformed(ollama_mod, tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    original = "model: {default: old\nfallback_providers: []\n"
    cfg.write_text(original, encoding="utf-8")
    monkeypatch.setattr(ollama_mod, "CONFIG_PATH", cfg)

    with pytest.raises(ollama_mod.ConfigParseError):
        ollama_mod.load_config()
    assert cfg.read_text(encoding="utf-8") == original


def test_ollama_load_config_refuses_non_mapping(ollama_mod, tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    original = "- just\n- a list\n"
    cfg.write_text(original, encoding="utf-8")
    monkeypatch.setattr(ollama_mod, "CONFIG_PATH", cfg)

    with pytest.raises(ollama_mod.ConfigParseError):
        ollama_mod.load_config()
    assert cfg.read_text(encoding="utf-8") == original


def test_ollama_backup_and_write_preserves_original(ollama_mod, tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    original = "model:\n  default: old\nfallback_providers: []\n"
    cfg.write_text(original, encoding="utf-8")
    monkeypatch.setattr(ollama_mod, "CONFIG_PATH", cfg)

    bak = ollama_mod.backup_config()
    assert bak is not None and bak.read_text(encoding="utf-8") == original

    merged = {
        "model": {"default": "old"},
        "fallback_providers": [{"provider": "custom", "model": "new",
                                "base_url": "http://localhost:11434/v1"}],
    }
    ollama_mod.write_merged_config(merged, yaml)

    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert data["fallback_providers"][0]["model"] == "new"
    assert bak.read_text(encoding="utf-8") == original


def test_ollama_apply_backs_up_before_write(ollama_mod, tmp_path):
    cfg = tmp_path / "config.yaml"
    original = "model:\n  default: old\nfallback_providers: []\n"
    cfg.write_text(original, encoding="utf-8")

    assert _run_apply(ollama_mod, tmp_path) == 0

    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert any(e.get("model") == "llama3:latest" for e in data["fallback_providers"])
    bak = cfg.with_suffix(".yaml.bak")
    assert bak.read_text(encoding="utf-8") == original


def test_ollama_apply_refuses_malformed_config(ollama_mod, tmp_path):
    cfg = tmp_path / "config.yaml"
    original = "model: {default: old\nfallback_providers: []\n"
    cfg.write_text(original, encoding="utf-8")

    assert _run_apply(ollama_mod, tmp_path) == 1
    assert cfg.read_text(encoding="utf-8") == original
    assert not (cfg.with_suffix(".yaml.bak")).exists()