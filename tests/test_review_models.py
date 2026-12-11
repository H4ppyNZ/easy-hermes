"""Tests for the generic model review chain (no network)."""
import io
import json
import urllib.error

import yaml

import review_models as rm


def test_parse_config_chain_order_dedup_and_strings():
    cfg = {
        "model": {"default": "primary", "provider": "p"},
        "fallback_providers": [
            {"provider": "p", "model": "fb1"},
            {"provider": "q", "model": "fb2"},
            {"provider": "p", "model": "primary"},
            "p:fb3",
        ],
    }
    chain, primary, fallbacks = rm.parse_config_chain(cfg)
    assert rm.ref_key(primary) == ("p", "primary")
    assert [rm.ref_key(r) for r in chain] == [
        ("p", "primary"),
        ("p", "fb1"),
        ("q", "fb2"),
        ("p", "fb3"),
    ]
    assert [rm.ref_key(r) for r in fallbacks] == [
        ("p", "fb1"),
        ("q", "fb2"),
        ("p", "fb3"),
    ]


def test_parse_config_chain_edge_cases():
    chain, primary, fallbacks = rm.parse_config_chain({})
    assert chain == [] and primary is None and fallbacks == []

    chain, primary, fallbacks = rm.parse_config_chain({"model": "only-model"})
    assert rm.ref_key(primary) == ("nous", "only-model")
    assert [rm.ref_key(r) for r in chain] == [("nous", "only-model")]
    assert fallbacks == []

    chain, _, _ = rm.parse_config_chain(
        {
            "model": {"default": "p1", "provider": "p"},
            "fallback_providers": [
                {"model": "missing-provider"},
                "not-a-pair",
                42,
                None,
            ],
        }
    )
    assert [rm.ref_key(r) for r in chain] == [("p", "p1")]


def test_build_job_chain_pin_first_then_global():
    chain, _, _ = rm.parse_config_chain(
        {
            "model": {"default": "primary", "provider": "p"},
            "fallback_providers": [{"provider": "p", "model": "fb1"}],
        }
    )
    job = {
        "id": "j1",
        "model": "primary",
        "provider": "p",
        "preferred_model": "pin",
        "preferred_provider": "q",
    }
    job_chain, pin, effective = rm.build_job_chain(job, {}, chain)
    assert rm.ref_key(pin) == ("q", "pin")
    assert rm.ref_key(effective) == ("p", "primary")
    assert [rm.ref_key(r) for r in job_chain] == [
        ("q", "pin"),
        ("p", "primary"),
        ("p", "fb1"),
    ]


def test_build_job_chain_status_pin_and_unknown_effective():
    job = {"id": "j1", "model": "local-model", "provider": "local"}
    status_entry = {"pinned_model": "pin", "pinned_provider": "q"}
    chain, pin, effective = rm.build_job_chain(
        job,
        status_entry,
        [rm.make_ref("p", "primary")],
    )
    assert rm.ref_key(pin) == ("q", "pin")
    assert rm.ref_key(effective) == ("local", "local-model")
    assert [rm.ref_key(r) for r in chain] == [
        ("q", "pin"),
        ("p", "primary"),
        ("local", "local-model"),
    ]


def test_choose_desired_pin_then_first_available_then_none():
    chain = [
        rm.make_ref("p", "pin"),
        rm.make_ref("p", "fb1"),
        rm.make_ref("p", "fb2"),
    ]
    down = [
        (chain[0], False, "down"),
        (chain[1], True, "ok"),
        (chain[2], True, "ok"),
    ]
    desired, pin_ok, first_ok = rm.choose_desired(chain, down, chain[0])
    assert desired is chain[1]
    assert pin_ok is False
    assert first_ok is chain[1]

    up = [
        (chain[0], True, "ok"),
        (chain[1], True, "ok"),
        (chain[2], True, "ok"),
    ]
    desired2, pin_ok2, _ = rm.choose_desired(chain, up, chain[0])
    assert desired2 is chain[0]
    assert pin_ok2 is True

    none = [(ref, False, "down") for ref in chain]
    desired3, pin_ok3, first_ok3 = rm.choose_desired(chain, none, chain[0])
    assert desired3 is None
    assert pin_ok3 is False
    assert first_ok3 is None


def test_status_round_trip(tmp_path):
    path = tmp_path / "status.json"
    rm.write_json_atomic(path, {"version": 1, "jobs": {"j1": {"pinned_model": "m"}}})
    loaded = rm.load_status(path)
    assert loaded["jobs"]["j1"]["pinned_model"] == "m"
    assert rm.load_status(tmp_path / "missing.json")["jobs"] == {}


def test_redact_secrets():
    text = "authorization: Bearer sk-abcdefghijklmnop api_key=supersecret"
    out = rm.redact(text)
    assert "sk-abcdefghijklmnop" not in out
    assert "supersecret" not in out


def test_probe_ref_success(monkeypatch):
    class Response:
        def read(self):
            return b"ok"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data)
        return Response()

    monkeypatch.setattr(rm.urllib.request, "urlopen", fake_urlopen)
    ok, reason = rm.probe_ref(
        rm.make_ref("p", "m"),
        5,
        lambda **kwargs: {
            "base_url": "http://example.test/v1",
            "api_key": "secret",
            "api_mode": "openai",
        },
    )
    assert ok is True and reason == "ok"
    assert captured["url"] == "http://example.test/v1/chat/completions"
    assert captured["body"]["model"] == "m"
    assert captured["body"]["max_tokens"] == 1


def test_probe_ref_http_error(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            404,
            "Not Found",
            {},
            io.BytesIO(b'{"message":"no longer available"}'),
        )

    monkeypatch.setattr(rm.urllib.request, "urlopen", fake_urlopen)
    ok, reason = rm.probe_ref(
        rm.make_ref("p", "m"),
        5,
        lambda **kwargs: {
            "base_url": "http://x",
            "api_key": "k",
            "api_mode": "openai",
        },
    )
    assert ok is False
    assert reason.startswith("HTTP 404")
    assert "no longer available" in reason


def test_chain_uses_only_configured_models():
    cfg = {
        "model": {"default": "only-primary", "provider": "p"},
        "fallback_providers": [{"provider": "q", "model": "only-fb"}],
    }
    chain, _, _ = rm.parse_config_chain(cfg)
    assert {rm.ref_key(r) for r in chain} == {
        ("p", "only-primary"),
        ("q", "only-fb"),
    }


def test_main_selects_fallback_and_restores_pin(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    (home / "cron").mkdir(parents=True)
    (home / "config.yaml").write_text(
        "model:\n"
        "  default: primary\n"
        "  provider: p\n"
        "fallback_providers:\n"
        "  - provider: p\n"
        "    model: fb1\n"
        "  - provider: p\n"
        "    model: fb2\n",
        encoding="utf-8",
    )
    jobs = {
        "jobs": [
            {
                "id": "j1",
                "name": "job",
                "enabled": True,
                "model": "old",
                "provider": "p",
                "preferred_model": "pin",
                "preferred_provider": "q",
            }
        ]
    }
    jobs_path = home / "cron" / "jobs.json"
    jobs_path.write_text(json.dumps(jobs), encoding="utf-8")
    status_path = home / "cron" / "model_review_status.json"

    state = {"pin_ok": False}

    def fake_resolve(**kwargs):
        return {
            "base_url": "http://example.test/v1",
            "api_key": "k",
            "api_mode": "openai",
        }

    def fake_probe(ref, timeout, resolver):
        if ref["model"] == "pin":
            return state["pin_ok"], "ok" if state["pin_ok"] else "down"
        if ref["model"] == "fb1":
            return True, "ok"
        return False, "down"

    def fake_update(job_id, changes):
        data = json.loads(jobs_path.read_text(encoding="utf-8"))
        for job in data["jobs"]:
            if job["id"] == job_id:
                job["model"] = changes["model"]
                job["provider"] = changes["provider"]
        jobs_path.write_text(json.dumps(data), encoding="utf-8")

    monkeypatch.setattr(rm, "load_runtime_resolver", lambda home: fake_resolve)
    monkeypatch.setattr(rm, "load_update_job", lambda home: fake_update)
    monkeypatch.setattr(rm, "probe_ref", fake_probe)

    rc = rm.main(
        ["--hermes-home", str(home), "--delay", "0", "--status", str(status_path)]
    )
    assert rc == 0
    job = json.loads(jobs_path.read_text(encoding="utf-8"))["jobs"][0]
    assert (job["model"], job["provider"]) == ("fb1", "p")
    status = json.loads(status_path.read_text(encoding="utf-8"))
    assert status["jobs"]["j1"]["pinned_model"] == "pin"
    assert status["jobs"]["j1"]["effective_model"] == "fb1"
    assert status["jobs"]["j1"]["health"] == "unavailable"

    state["pin_ok"] = True
    rc = rm.main(
        ["--hermes-home", str(home), "--delay", "0", "--status", str(status_path)]
    )
    assert rc == 0
    job = json.loads(jobs_path.read_text(encoding="utf-8"))["jobs"][0]
    assert (job["model"], job["provider"]) == ("pin", "q")
    status = json.loads(status_path.read_text(encoding="utf-8"))
    assert status["jobs"]["j1"]["effective_model"] == "pin"
    assert status["jobs"]["j1"]["health"] == "ok"


def test_classify_probe_retired_vs_transient():
    assert rm.classify_probe(410, "{}") == "retired"
    assert rm.classify_probe(404, '{"error":"This model is no longer available."}') == "retired"
    assert rm.classify_probe(404, "free period has ended; switch to x") == "retired"
    assert rm.classify_probe(404, '{"error":"model not found"}') == "suspect"
    assert rm.classify_probe(401, '{"error":"bad key"}') == "auth"
    assert rm.classify_probe(429, "") == "transient"
    assert rm.classify_probe(503, "") == "transient"
    assert rm.classify_probe(400, "") == "suspect"


def test_probe_ref_detail_classifies_retired_404(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            404,
            "Not Found",
            {},
            io.BytesIO(b'{"message":"This model is no longer available."}'),
        )

    monkeypatch.setattr(rm.urllib.request, "urlopen", fake_urlopen)
    detail = rm.probe_ref_detail(
        rm.make_ref("p", "m"),
        5,
        lambda **kwargs: {
            "base_url": "http://example.test/v1",
            "api_key": "k",
            "api_mode": "openai",
        },
    )
    assert detail["ok"] is False
    assert detail["status"] == 404
    assert detail["category"] == "retired"
    assert "no longer available" in detail["reason"]


def test_plan_prune_removes_only_retired_and_never_primary():
    config = {
        "model": {"default": "good-primary", "provider": "p"},
        "fallback_providers": [
            {"provider": "p", "model": "dead-404"},
            {"provider": "p", "model": "gone-410"},
            {"provider": "p", "model": "flaky-503"},
            {"provider": "p", "model": "no-key"},
            {"provider": "p", "model": "good-primary"},
            {"provider": "p", "model": "good"},
        ],
    }
    details = {
        ("p", "dead-404"): {"ok": False, "category": "retired", "reason": "HTTP 404"},
        ("p", "gone-410"): {"ok": False, "category": "retired", "reason": "HTTP 410"},
        ("p", "flaky-503"): {"ok": False, "category": "transient", "reason": "HTTP 503"},
        ("p", "no-key"): {"ok": False, "category": "unresolved", "reason": "no base_url/api_key"},
        ("p", "good-primary"): {"ok": True, "category": "ok", "reason": "ok"},
        ("p", "good"): {"ok": True, "category": "ok", "reason": "ok"},
    }
    remove, keep = rm.plan_prune(config, rm.make_ref("p", "good-primary"), details)
    assert [entry["model"] for entry, _ in remove] == ["dead-404", "gone-410"]
    assert [entry["model"] for entry, _, _ in keep] == [
        "flaky-503",
        "no-key",
        "good-primary",
        "good",
    ]
    assert all(entry["model"] != "good-primary" for entry, _ in remove)


def test_build_and_verify_pruned_config():
    config = {
        "model": {"default": "p1", "provider": "p"},
        "fallback_providers": [
            {"provider": "p", "model": "dead"},
            {"provider": "p", "model": "good"},
        ],
        "agent": {"x": 1},
    }
    keep = [{"provider": "p", "model": "good"}]
    new = rm.build_pruned_config(config, keep)
    assert new["fallback_providers"] == keep
    assert new["agent"] == config["agent"]
    assert rm.verify_pruned_config(config, new, keep) == (True, "ok")

    bad = dict(new)
    bad["agent"] = {"x": 2}
    assert rm.verify_pruned_config(config, bad, keep)[0] is False

    left = dict(new)
    left["fallback_providers"] = new["fallback_providers"] + [{"provider": "p", "model": "dead"}]
    assert rm.verify_pruned_config(config, left, keep)[0] is False


def test_apply_prune_writes_backup_and_verifies(tmp_path):
    config_path = tmp_path / "config.yaml"
    old = {
        "model": {"default": "p1", "provider": "p"},
        "fallback_providers": [
            {"provider": "p", "model": "dead"},
            {"provider": "p", "model": "good"},
        ],
        "agent": {"x": 1},
    }
    config_path.write_text(yaml.safe_dump(old), encoding="utf-8")
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    keep = [{"provider": "p", "model": "good"}]

    def writer(path, new_state):
        path.write_text(yaml.safe_dump(new_state), encoding="utf-8")

    ok, message, backup = rm.apply_prune(config_path, loaded, keep, writer=writer)
    assert ok is True and message == "ok"
    assert backup is not None and backup.exists()
    written = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert written["fallback_providers"] == keep
    assert written["model"] == old["model"]
    assert written["agent"] == old["agent"]


def test_apply_prune_restores_backup_on_verification_failure(tmp_path):
    config_path = tmp_path / "config.yaml"
    old = {
        "model": {"default": "p1", "provider": "p"},
        "fallback_providers": [
            {"provider": "p", "model": "dead"},
            {"provider": "p", "model": "good"},
        ],
        "agent": {"x": 1},
    }
    config_path.write_text(yaml.safe_dump(old), encoding="utf-8")
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    keep = [{"provider": "p", "model": "good"}]

    def writer(path, new_state):
        broken = dict(new_state)
        broken["agent"] = {"x": 2}
        path.write_text(yaml.safe_dump(broken), encoding="utf-8")

    ok, message, backup = rm.apply_prune(config_path, loaded, keep, writer=writer)
    assert ok is False
    assert "restored backup" in message
    assert backup is not None and backup.exists()
    assert yaml.safe_load(config_path.read_text(encoding="utf-8")) == loaded


def _prune_fixture(tmp_path):
    home = tmp_path / "hermes"
    (home / "cron").mkdir(parents=True)
    config_text = (
        "model:\n"
        "  default: primary\n"
        "  provider: p\n"
        "fallback_providers:\n"
        "  - provider: p\n"
        "    model: dead\n"
        "  - provider: p\n"
        "    model: good\n"
    )
    (home / "config.yaml").write_text(config_text, encoding="utf-8")
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": []}), encoding="utf-8")
    return home, config_text


def test_main_prune_dry_run_does_not_write_config(monkeypatch, tmp_path):
    home, config_before = _prune_fixture(tmp_path)
    status_path = home / "cron" / "model_review_status.json"

    monkeypatch.setattr(
        rm,
        "load_runtime_resolver",
        lambda home: lambda **kwargs: {
            "base_url": "http://example.test/v1",
            "api_key": "k",
            "api_mode": "openai",
        },
    )
    monkeypatch.setattr(rm, "load_update_job", lambda home: lambda job_id, changes: None)

    def fake_detail(ref, timeout, resolver):
        if ref["model"] == "dead":
            return {
                "ok": False,
                "reason": "HTTP 404: no longer available",
                "status": 404,
                "body": "no longer available",
                "error": None,
                "category": "retired",
            }
        return {
            "ok": True,
            "reason": "ok",
            "status": None,
            "body": "",
            "error": None,
            "category": "ok",
        }

    monkeypatch.setattr(rm, "probe_ref_detail", fake_detail)

    rc = rm.main(
        [
            "--hermes-home",
            str(home),
            "--delay",
            "0",
            "--status",
            str(status_path),
            "--prune",
            "--report-only",
        ]
    )
    assert rc == 0
    assert (home / "config.yaml").read_text(encoding="utf-8") == config_before
    assert not list(home.glob("config.yaml.pre-prune-*.bak"))
    status = json.loads(status_path.read_text(encoding="utf-8"))
    assert status["prune"]["enabled"] is True
    assert status["prune"]["dry_run"] is True
    assert [item["model"] for item in status["prune"]["removed"]] == ["dead"]
    assert status["prune"]["verified"] is False


def test_main_prune_writes_config(monkeypatch, tmp_path):
    home, _ = _prune_fixture(tmp_path)
    status_path = home / "cron" / "model_review_status.json"
    calls = {}

    def fake_apply(path, old_config, keep_entries, protected=frozenset()):
        calls["keep"] = keep_entries
        new_state = dict(old_config)
        new_state["fallback_providers"] = keep_entries
        path.write_text(yaml.safe_dump(new_state), encoding="utf-8")
        return True, "ok", path.with_name(path.name + ".bak")

    monkeypatch.setattr(rm, "apply_prune", fake_apply)
    monkeypatch.setattr(
        rm,
        "load_runtime_resolver",
        lambda home: lambda **kwargs: {
            "base_url": "http://example.test/v1",
            "api_key": "k",
            "api_mode": "openai",
        },
    )
    monkeypatch.setattr(rm, "load_update_job", lambda home: lambda job_id, changes: None)

    def fake_detail(ref, timeout, resolver):
        if ref["model"] == "dead":
            return {
                "ok": False,
                "reason": "HTTP 404: no longer available",
                "status": 404,
                "body": "no longer available",
                "error": None,
                "category": "retired",
            }
        return {
            "ok": True,
            "reason": "ok",
            "status": None,
            "body": "",
            "error": None,
            "category": "ok",
        }

    monkeypatch.setattr(rm, "probe_ref_detail", fake_detail)

    rc = rm.main(["--hermes-home", str(home), "--delay", "0", "--status", str(status_path), "--prune"])
    assert rc == 0
    assert calls["keep"] == [{"provider": "p", "model": "good"}]
    written = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert [entry["model"] for entry in written["fallback_providers"]] == ["good"]
