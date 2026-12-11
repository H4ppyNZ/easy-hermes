"""Tests for the end-to-end promise in docs/selector-intention.md:

    a single working free model + a fallback chain, and a challenger that
    must earn model.default with clean passes.

No network: passing models are constructed as dicts, exactly as
selector.runner._process_provider builds them after a successful probe.

NOTE: config path state lives in ``selector.paths`` (the implementation reads
it from there), so tests patch ``selector.paths.CONFIG_PATH`` — not the
``select-models.py`` facade attribute.  Patching the facade attribute alone
does NOT redirect the write and would clobber the real Hermes config.
"""
import argparse
import threading

import pytest
import yaml

from selector import paths as sel_paths
from selector import runner
from selector.configio import write_config
from selector.history import _model_id, choose_default
from selector.ranking import build_ranking_from_mr

import providers


@pytest.fixture(autouse=True)
def _isolated_last_resort(tmp_path, monkeypatch):
    """Keep the real last_resort.json out of temp configs."""
    monkeypatch.setattr(sel_paths, "LAST_RESORT_PATH", tmp_path / "last_resort.json")


def _model(mid, provider, release):
    """A passing model record, shaped the way the selector builds one."""
    return {
        "id": mid,
        "_provider": provider,
        "_base_url": None,
        "_release_date": release,
        "context_window": 8192,
        "_score": 0.5,
    }


def _config(tmp_path, monkeypatch, body="model: {}\n"):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(body, encoding="utf-8")
    monkeypatch.setattr(sel_paths, "CONFIG_PATH", cfg_path)
    return cfg_path


def _read(cfg_path):
    return yaml.safe_load(cfg_path.read_text(encoding="utf-8"))


def test_first_run_promotes_at_margin_one(tmp_path, monkeypatch):
    """Virgin config + one clean pass + margin 1 -> default and fallback written."""
    cfg_path = _config(tmp_path, monkeypatch)
    passing = [
        _model("newest/model:free", "openrouter", "2026-06-01"),
        _model("older/model:free", "nous", "2025-01-01"),
    ]

    chosen, reason = choose_default(passing, passing, {}, "", 1, 7)
    assert chosen is not None, reason
    assert _model_id(chosen) == "newest/model:free"

    write_config(passing, yaml, chosen=chosen, current_default="", promote=True)
    data = _read(cfg_path)
    assert data["model"]["default"] == "newest/model:free"
    assert {e["model"] for e in data["fallback_providers"]} == {"older/model:free"}


def test_virgin_config_bootstraps_even_at_margin_two(tmp_path, monkeypatch):
    """First run has no incumbent to protect, so the gate promotes the best
    available model even when the margin is 2.

    This is why the installer's `--promotion-margin 1` is redundant on a virgin
    config rather than load-bearing.  Pinned here so a future change to the
    bootstrap (or to hermes-setup.ps1's comment) is a visible test failure.
    """
    cfg_path = _config(tmp_path, monkeypatch)
    passing = [_model("only/model:free", "openrouter", "2026-01-01")]

    chosen, reason = choose_default(passing, passing, {}, "", 2, 7)
    assert chosen is not None, reason
    assert _model_id(chosen) == "only/model:free"
    assert "bootstrap" in reason

    write_config(passing, yaml, chosen=chosen, current_default="", promote=True)
    assert _read(cfg_path)["model"]["default"] == "only/model:free"


def test_incumbent_with_one_pass_is_not_promoted_at_margin_two(tmp_path, monkeypatch):
    """Incumbent on 1 clean pass vs margin 2 -> model.default stays put.

    This is the case that actually discriminates the margin: a virgin config
    bootstraps (see above), so a held incumbent is what the gate has to protect.
    """
    cfg_path = _config(
        tmp_path, monkeypatch,
        "model:\n  default: incumbent/model:free\nfallback_providers: []\n",
    )
    incumbent = _model("incumbent/model:free", "openrouter", "2026-01-01")
    challenger = _model("challenger/model:free", "nous", "2026-05-01")
    passing = [incumbent, challenger]
    history = {
        "incumbent/model:free": {"consecutive_clean_passes": 1},
        "challenger/model:free": {"consecutive_clean_passes": 1},
    }

    chosen, reason = choose_default(passing, passing, history, "incumbent/model:free", 2, 7)
    assert chosen is None, reason
    assert "no model has 2 clean passes" in reason

    write_config(passing, yaml, chosen=None,
                 current_default="incumbent/model:free", promote=True)
    data = _read(cfg_path)
    assert data["model"]["default"] == "incumbent/model:free"


def test_listing_only_unverified_never_enters_chain(monkeypatch):
    """No credential -> listing-only.  Unverified models go to probed_list only,
    never to passing_list, so they cannot reach model.default or the chain."""
    models = [
        {"id": "openrouter/free-a:free", "context_window": 8192,
         "pricing": {"prompt": "0", "completion": "0"}},
        {"id": "openrouter/free-b:free", "context_window": 16384,
         "pricing": {"prompt": "0", "completion": "0"}},
    ]
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(runner, "fetch_provider", lambda slug, cfg: (models, None))
    monkeypatch.setattr(runner, "load_boosted", lambda: set())

    args = argparse.Namespace(openrouter_top=None, refresh=False, full=False, poll_cooldown=0)
    passing, probed, summary = runner._process_provider(
        "openrouter",
        dict(providers.PROVIDERS["openrouter"]),
        ranking=build_ranking_from_mr({}),
        reasoning_mode=False,
        top_n=3,
        args=args,
        banned=set(),
        cache={},
        cache_lock=threading.Lock(),
        print_lock=threading.Lock(),
    )

    assert passing == [], "unverified models must not enter the passing list"
    assert summary["passed"] == 0
    assert {p["model"] for p in probed} == {m["id"] for m in models}
    assert all(p["test_passed"] is False for p in probed)
    assert all(p["clean_pass"] is False for p in probed)