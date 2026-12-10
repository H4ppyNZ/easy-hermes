"""Tests for the generic model review chain (no network)."""
import io
import json
import urllib.error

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