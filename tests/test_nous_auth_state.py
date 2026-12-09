"""Tests for the Nous credential expiry guard in selector.runner.

The nightly selector loads the Nous access token straight out of
``<HERMES_HOME>/auth.json``. While that token is expired, every probe result is
stale: ``providers.validate_key`` does not reject a 429, so a benched/expired
token used to be probed anyway and the run reported only cached pass/fail lines.

These tests exercise ``_nous_cred_state``, ``_nous_cooldown_until`` and
``_nous_stale_lines`` directly (no auth.json, no network). The expiry guard
prints its verdict from ``_nous_stale_lines``, which is what the cron monitor
greps for; ``test_main_prints_stale_marker`` checks that wiring with
``paths.HERMES_HOME`` patched at the ``selector.paths`` level.
"""

import datetime as dt
import importlib.util
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from selector import paths  # noqa: E402


def _load_runner():
    """Load selector/runner.py as a module without executing main()."""
    path = os.path.join(REPO, "selector", "runner.py")
    spec = importlib.util.spec_from_file_location("selector_runner_under_test", path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"could not build an import spec for {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


runner = _load_runner()
_nous_cred_state = runner._nous_cred_state
NOW = dt.datetime(2026, 11, 16, 12, 0, 0, tzinfo=dt.timezone.utc)


def test_live_token_is_ok():
    cred = {"access_token": "x", "expires_at": "2026-11-16T13:00:00+00:00"}
    state, note = _nous_cred_state(cred, now=NOW)
    assert state == "ok", note


def test_expired_token_is_reported():
    cred = {"access_token": "x", "expires_at": "2026-11-16T11:00:00+00:00"}
    state, note = _nous_cred_state(cred, now=NOW)
    assert state == "expired"
    assert "11:00" in note


def test_naive_timestamp_is_treated_as_utc():
    cred = {"expires_at": "2026-11-16T11:00:00"}  # no tz offset
    assert _nous_cred_state(cred, now=NOW)[0] == "expired"


def test_missing_expires_at_does_not_block_the_provider():
    assert _nous_cred_state({}, now=NOW)[0] == "ok"
    assert _nous_cred_state({"expires_at": None}, now=NOW)[0] == "ok"


def test_unparseable_expires_at_is_usable_not_fatal():
    state, note = _nous_cred_state({"expires_at": "not-a-date"}, now=NOW)
    assert state == "ok"
    assert "unparseable" in note


def test_rate_limit_cooldown_alone_does_not_skip_probing():
    """A 429 cooldown must NOT skip probes: the cache still holds live data."""
    cred = {
        "expires_at": "2026-11-16T13:00:00+00:00",
        "failure_reason": "rate_limit",
        "last_error_reset_at": "2026-11-16T14:00:00+00:00",
    }
    state, note = _nous_cred_state(cred, now=NOW)
    assert state == "ok", note


_nous_cooldown_until = runner._nous_cooldown_until
_nous_stale_lines = runner._nous_stale_lines


def test_cooldown_marker_reports_until_and_keeps_state_ok():
    cred = {
        "access_token": "***",
        "expires_at": "2026-11-16T13:00:00+00:00",
        "failure_reason": "rate_limit",
        "last_error_reset_at": "2026-11-16T14:00:00+00:00",
    }
    assert _nous_cooldown_until(cred, now=NOW) == "2026-11-16T14:00:00+00:00"
    lines = _nous_stale_lines(cred, now=NOW)
    assert len(lines) == 1
    assert lines[0].startswith(
        "nous: auth-stale reason=rate-limit until=2026-11-16T14:00:00+00:00"
    )
    assert "probes use cached results" in lines[0]


def test_expired_marker_lists_three_lines_and_no_skip_claim():
    cred = {"access_token": "***", "expires_at": "2026-11-16T11:00:00+00:00"}
    lines = _nous_stale_lines(cred, now=NOW)
    assert len(lines) == 3
    assert lines[0] == "nous: expired -- token expired at 2026-11-16T11:00:00+00:00"
    assert "skipping probes" not in lines[1]
    assert "hermes auth refresh nous" in lines[2]


def test_healthy_credential_emits_no_marker():
    cred = {"access_token": "***", "expires_at": "2026-11-16T13:00:00+00:00"}
    assert _nous_stale_lines(cred, now=NOW) == []


def test_cooldown_after_its_window_has_no_marker():
    cred = {
        "access_token": "***",
        "expires_at": "2026-11-16T22:00:00+00:00",
        "last_error_reset_at": "2026-11-16T14:00:00+00:00",
    }
    later = dt.datetime(2026, 11, 16, 21, 0, tzinfo=dt.timezone.utc)
    assert _nous_cooldown_until(cred, now=later) is None
    assert _nous_stale_lines(cred, now=later) == []


def test_unparseable_cooldown_has_no_marker():
    cred = {
        "access_token": "***",
        "expires_at": "2026-11-16T13:00:00+00:00",
        "last_error_reset_at": "tomorrow",
    }
    assert _nous_cooldown_until(cred, now=NOW) is None
    assert _nous_stale_lines(cred, now=NOW) == []


def test_main_prints_stale_marker(monkeypatch, tmp_path, capsys):
    """main() must surface the cooldown/expiry on stdout, not just internally."""
    home = tmp_path / "hermes"
    (home / "cache").mkdir(parents=True)
    reset = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)
    exp = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)
    cred = {
        "access_token": "smoke-tok",
        "expires_at": exp.isoformat(),
        "failure_reason": "rate_limit",
        "last_error_reset_at": reset.isoformat(),
    }
    (home / "auth.json").write_text(json.dumps({"credential_pool": {"nous": [cred]}}), encoding="utf-8")

    monkeypatch.delenv("NOUS_API_KEY", raising=False)
    monkeypatch.setattr(paths, "HERMES_HOME", home)
    monkeypatch.setattr(sys, "argv", ["runner", "--list-banned"])

    try:
        runner.main()
    except SystemExit:
        pass

    out = capsys.readouterr().out
    assert f"nous: auth-stale reason=rate-limit until={reset.isoformat()}" in out
    assert "Banned models:" in out
