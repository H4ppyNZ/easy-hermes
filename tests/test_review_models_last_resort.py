"""Tests: pinned last-resort entries survive review_models.py pruning."""
import json
import os
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import review_models as rm


def _entry(provider, model):
    return {"provider": provider, "model": model}


def _config(*entries):
    return {"model": {"default": "p/m"}, "fallback_providers": list(entries)}


def test_load_last_resort_reads_and_validates(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "last_resort.json").write_text(json.dumps({"entries": [
        {"provider": "ollama-launch", "model": "inkling-mini-ab:big"},
        {"provider": "", "model": "bad"},
        {"model": "missing-provider"},
        "not-a-dict",
    ]}), encoding="utf-8")

    refs = rm.load_last_resort(home)
    assert [(r["provider"], r["model"]) for r in refs] == [
        ("ollama-launch", "inkling-mini-ab:big")]
    assert rm.load_last_resort(tmp_path / "missing") == []


def test_plan_prune_never_removes_protected_entry():
    config = _config(
        _entry("a", "retired-model"),
        _entry("ollama-launch", "inkling-mini-ab:big"),
        _entry("b", "alive"),
    )
    details = {
        ("a", "retired-model"): {"category": "retired", "reason": "410 gone"},
        # Would also be retired, but protection must win.
        ("ollama-launch", "inkling-mini-ab:big"): {"category": "retired", "reason": "410 gone"},
        ("b", "alive"): {"category": "ok", "reason": ""},
    }
    remove, keep = rm.plan_prune(
        config, None, details, protected={("ollama-launch", "inkling-mini-ab:big")})

    assert [e for e, _ in remove] == [_entry("a", "retired-model")]
    kept = {(e["provider"], e["model"]): (cat, reason) for e, cat, reason in keep}
    assert kept[("ollama-launch", "inkling-mini-ab:big")][0] == "last-resort"
    assert kept[("b", "alive")][0] == "ok"


def test_apply_prune_moves_protected_to_end_and_verifies(tmp_path):
    config_path = tmp_path / "config.yaml"
    original = _config(
        _entry("a", "retired-model"),
        _entry("ollama-launch", "inkling-mini-ab:big"),
        _entry("b", "alive"),
    )
    config_path.write_text(yaml.safe_dump(original), encoding="utf-8")

    # What plan_prune would return after dropping the retired entry.
    keep = [_entry("ollama-launch", "inkling-mini-ab:big"), _entry("b", "alive")]

    def writer(path, state):
        path.write_text(yaml.safe_dump(state), encoding="utf-8")

    ok, message, backup = rm.apply_prune(
        config_path, original, keep,
        writer=writer,
        protected={("ollama-launch", "inkling-mini-ab:big")},
    )
    assert ok, message
    assert backup is not None and backup.exists()

    written = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    chain = [(e["provider"], e["model"]) for e in written["fallback_providers"]]
    # Retired entry gone; protected entry kept and forced to the end.
    assert chain == [("b", "alive"), ("ollama-launch", "inkling-mini-ab:big")]


def test_apply_prune_without_protection_keeps_order(tmp_path):
    config_path = tmp_path / "config.yaml"
    original = _config(_entry("a", "one"), _entry("b", "two"))
    config_path.write_text(yaml.safe_dump(original), encoding="utf-8")

    ok, message, _ = rm.apply_prune(
        config_path, original, [_entry("b", "two"), _entry("a", "one")], writer=lambda p, s: p.write_text(yaml.safe_dump(s), encoding="utf-8")
    )
    assert ok, message
    written = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert [(e["provider"], e["model"]) for e in written["fallback_providers"]] == [
        ("b", "two"), ("a", "one")]