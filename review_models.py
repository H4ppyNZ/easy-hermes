#!/usr/bin/env python3
"""Review (and optionally select) Hermes cron job models from the live chain.

The review order is generic and comes from config.yaml / cron/jobs.json:

  * a job's pinned model (preferred_model/preferred_provider, or the job's own
    model/provider when there is no separate pin)
  * the global default/primary (config.yaml model.default/provider)
  * every fallback_providers entry, in list order

For a job with a pin, the script probes the pin first, then the global primary
and every fallback, and selects the first available model. When the pin
recovers, the job is switched back to it ("jumps up"). Jobs without a pin are
reported from the global chain but not modified.

All model names come from the config, the job records, or the status file.
This file intentionally contains no model names.

Status: <HERMES_HOME>/cron/model_review_status.json
Options: <HERMES_HOME>/cron/model_review.json (scope, report_only, timeout,
delay); CLI flags override the options file.

Exit codes: 0 = review completed (even if some models are unavailable), 1 =
could not read config/jobs or the Hermes cron API.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

STATUS_VERSION = 1
DEFAULT_TIMEOUT = 20.0
DEFAULT_DELAY = 0.2
SCOPES = ("all", "primary", "fallback", "pinned")
REVIEW_SCRIPT = "review_models.py"


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat()


def default_hermes_home() -> Path:
    explicit = os.environ.get("HERMES_HOME")
    if explicit:
        return Path(explicit).expanduser()
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local).expanduser() if local else Path.home() / "AppData" / "Local"
    return base / "hermes"


def read_json(path: Path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json_atomic(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def load_config(hermes_home: Path) -> dict:
    try:
        import yaml
    except Exception:
        return {}
    path = Path(hermes_home) / "config.yaml"
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def load_jobs(hermes_home: Path) -> list[dict]:
    data = read_json(Path(hermes_home) / "cron" / "jobs.json", {})
    if not isinstance(data, dict):
        return []
    jobs = data.get("jobs")
    return jobs if isinstance(jobs, list) else []


def load_status(path: Path) -> dict:
    data = read_json(path, {})
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        return {"version": STATUS_VERSION, "jobs": {}}
    return data


def make_ref(provider: str, model: str, display: str = "", base_url: str | None = None) -> dict:
    return {
        "provider": str(provider),
        "model": str(model),
        "display": str(display or ""),
        "base_url": base_url,
    }


def ref_key(ref: dict) -> tuple[str, str]:
    return (str(ref.get("provider") or ""), str(ref.get("model") or ""))


def ref_label(ref: dict) -> str:
    provider = ref.get("display") or ref.get("provider_display") or ref.get("provider") or "?"
    return f"{provider}/{ref.get('model') or '?'}"


def dedup_refs(refs: list[dict]) -> list[dict]:
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        provider = ref.get("provider")
        model = ref.get("model")
        if not provider or not model:
            continue
        item = make_ref(provider, model, ref.get("display") or ref.get("provider_display") or "", ref.get("base_url"))
        if ref_key(item) in seen:
            continue
        seen.add(ref_key(item))
        out.append(item)
    return out


def parse_config_chain(config: dict) -> tuple[list[dict], dict | None, list[dict]]:
    """Return (primary + fallbacks in order, primary, fallbacks) from config.yaml data."""
    model_cfg = config.get("model") or {}
    primary = None
    if isinstance(model_cfg, str):
        primary = make_ref("nous", model_cfg)
    elif isinstance(model_cfg, dict):
        model = model_cfg.get("default") or model_cfg.get("model")
        provider = model_cfg.get("provider") or "nous"
        if model:
            primary = make_ref(provider, model, model_cfg.get("provider_display") or "")

    fallbacks: list[dict] = []
    for entry in config.get("fallback_providers") or []:
        if isinstance(entry, str):
            if ":" in entry:
                provider, model = entry.split(":", 1)
                fallbacks.append(make_ref(provider, model))
            continue
        if not isinstance(entry, dict):
            continue
        model = entry.get("model")
        provider = entry.get("provider")
        if not model or not provider:
            continue
        fallbacks.append(
            make_ref(
                provider,
                model,
                entry.get("provider_display") or "",
                entry.get("base_url"),
            )
        )

    fallbacks = dedup_refs(fallbacks)
    if primary is not None:
        fallbacks = [r for r in fallbacks if ref_key(r) != ref_key(primary)]
    chain = dedup_refs(([primary] if primary else []) + fallbacks)
    return chain, primary, fallbacks


def job_pin(job: dict, status_entry: dict | None) -> dict | None:
    status_entry = status_entry or {}
    if status_entry.get("pinned_model"):
        return make_ref(
            status_entry.get("pinned_provider") or "nous",
            status_entry["pinned_model"],
            status_entry.get("pinned_display") or "",
        )
    if job.get("preferred_model"):
        return make_ref(
            job.get("preferred_provider") or "nous",
            job["preferred_model"],
            job.get("preferred_display") or "",
        )
    if job.get("model"):
        return make_ref(job.get("provider") or "nous", job["model"], job.get("model_display") or "")
    return None


def job_effective(job: dict) -> dict | None:
    if job.get("model") and job.get("provider"):
        return make_ref(job["provider"], job["model"], job.get("model_display") or "")
    return None


def build_job_chain(
    job: dict,
    status_entry: dict | None,
    global_chain: list[dict],
) -> tuple[list[dict], dict | None, dict | None]:
    pin = job_pin(job, status_entry)
    effective = job_effective(job)
    if pin is None and effective is None:
        return [], None, None
    chain: list[dict] = []
    if pin is not None:
        chain.append(pin)
    chain.extend(global_chain)
    if effective is not None and ref_key(effective) not in {ref_key(r) for r in chain}:
        chain.append(effective)
    return dedup_refs(chain), pin, effective


def choose_desired(
    chain: list[dict],
    results: list[tuple[dict, bool, str]],
    pin: dict | None,
) -> tuple[dict | None, bool, dict | None]:
    """Return (desired model, pin_ok, first available).

    The pin has priority; the first available fallback is used when the pin is
    down. If nothing is available, desired is None.
    """
    if not chain:
        return None, False, None
    pin_ok = bool(pin) and any(
        ok and ref_key(ref) == ref_key(pin) for ref, ok, _ in results
    )
    first_ok = next((ref for ref, ok, _ in results if ok), None)
    desired = pin if pin_ok else first_ok
    return desired, pin_ok, first_ok


def redact(text: str) -> str:
    if not text:
        return text
    text = re.sub(
        r"(?i)(api[_-]?key|authorization|bearer|token)[\"']?\s*[:=]\s*[\"']?([^\s,\"'}]+)",
        r"\1=***",
        text,
    )
    text = re.sub(r"\b(sk-[A-Za-z0-9_-]{8,})\b", "sk-***", text)
    return text


def compact(text: str, limit: int = 300) -> str:
    """Collapse newlines/indentation so probe reasons stay one line."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _prepare_hermes_path(hermes_home: Path) -> Path:
    """Put the Hermes install first and drop the script's own directory.

    Running the script from the repo root puts the repo's providers.py on
    sys.path[0], which shadows the Hermes install's providers module and breaks
    the runtime resolver. The script has no local imports, so dropping its
    directory is safe.
    """
    install = Path(hermes_home) / "hermes-agent"
    script_dir = Path(__file__).resolve().parent
    cleaned: list[str] = []
    for entry in sys.path:
        if not entry:
            continue
        try:
            if Path(entry).resolve() == script_dir:
                continue
        except Exception:
            pass
        cleaned.append(entry)
    sys.path[:] = cleaned
    if str(install) not in sys.path:
        sys.path.insert(0, str(install))
    return install


def load_runtime_resolver(hermes_home: Path):
    _prepare_hermes_path(hermes_home)
    try:
        from hermes_cli.runtime_provider import resolve_runtime_provider

        return resolve_runtime_provider
    except Exception:
        install = Path(hermes_home) / "hermes-agent"
        if str(install) not in sys.path:
            sys.path.insert(0, str(install))
        from hermes_cli.runtime_provider import resolve_runtime_provider

        return resolve_runtime_provider


def load_update_job(hermes_home: Path):
    _prepare_hermes_path(hermes_home)
    try:
        from cron.jobs import update_job

        return update_job
    except Exception:
        install = Path(hermes_home) / "hermes-agent"
        if str(install) not in sys.path:
            sys.path.insert(0, str(install))
        from cron.jobs import update_job

        return update_job


def probe_ref(
    ref: dict,
    timeout: float,
    resolve_runtime_provider,
) -> tuple[bool, str]:
    provider = ref.get("provider")
    model = ref.get("model")
    if not provider or not model:
        return False, "missing provider/model"
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            runtime = resolve_runtime_provider(requested=provider, target_model=model)
    except Exception as exc:
        return False, f"resolve: {compact(redact(str(exc)))}"
    api_mode = str(runtime.get("api_mode") or "").lower()
    if api_mode not in ("", "openai", "openai_compat", "chat_completions"):
        return False, f"unsupported api_mode {api_mode!r}"
    base_url = runtime.get("base_url")
    api_key = runtime.get("api_key")
    if not base_url or not api_key:
        return False, "no base_url/api_key for runtime"
    url = str(base_url).rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "temperature": 0,
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read()
        return True, "ok"
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:500]
        return False, f"HTTP {exc.code}: {compact(redact(body))}"
    except Exception as exc:
        return False, compact(redact(str(exc))) or type(exc).__name__


def load_options(hermes_home: Path) -> dict:
    data = read_json(Path(hermes_home) / "cron" / "model_review.json", {})
    return data if isinstance(data, dict) else {}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Review Hermes cron job models from the primary/fallback/pinned chain."
    )
    parser.add_argument("--hermes-home", default=None, help="Hermes home (default: HERMES_HOME or the LOCALAPPDATA/hermes folder)")
    parser.add_argument("--status", default=None, help="status JSON path (default: <home>/cron/model_review_status.json)")
    parser.add_argument("--scope", choices=SCOPES, default=None, help="report scope (default: options file or all)")
    parser.add_argument(
        "--report-only",
        dest="report_only",
        action="store_true",
        default=None,
        help="report health without changing any job",
    )
    parser.add_argument(
        "--select",
        dest="report_only",
        action="store_false",
        default=None,
        help="select the first available model for pinned jobs (default)",
    )
    parser.add_argument("--timeout", type=float, default=None, help="per-probe timeout in seconds")
    parser.add_argument("--delay", type=float, default=None, help="delay between probes in seconds")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of a human report")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        home = Path(args.hermes_home).expanduser() if args.hermes_home else default_hermes_home()
        options = load_options(home)
        if not args.hermes_home and options.get("hermes_home"):
            home = Path(options["hermes_home"]).expanduser()
    except Exception:
        home = default_hermes_home()
        options = {}
    scope = args.scope or options.get("scope") or "all"
    if scope not in SCOPES:
        scope = "all"
    report_only = args.report_only if args.report_only is not None else bool(options.get("report_only", False))
    timeout = args.timeout if args.timeout is not None else (
        float(options["timeout"]) if options.get("timeout") is not None else DEFAULT_TIMEOUT
    )
    delay = args.delay if args.delay is not None else (
        float(options["delay"]) if options.get("delay") is not None else DEFAULT_DELAY
    )
    status_path = Path(args.status).expanduser() if args.status else Path(options.get("status_path") or (home / "cron" / "model_review_status.json"))

    config = load_config(home)
    global_chain, primary, fallbacks = parse_config_chain(config)
    jobs = load_jobs(home)
    status = load_status(status_path)
    status.setdefault("jobs", {})

    try:
        resolve_runtime_provider = load_runtime_resolver(home)
        update_job = load_update_job(home)
    except Exception as exc:
        print(f"model review: cannot load Hermes runtime/cron API: {redact(str(exc))}", file=sys.stderr)
        return 1

    cache: dict[tuple[str, str], tuple[bool, str]] = {}

    def ensure(ref: dict) -> tuple[bool, str]:
        k = ref_key(ref)
        if k not in cache:
            cache[k] = probe_ref(ref, timeout, resolve_runtime_provider)
            if delay > 0:
                time.sleep(delay)
        return cache[k]

    # For report-only scoped runs, probe only the requested slice. For
    # selection, the full chain is needed for every pinned job.
    if report_only:
        if scope == "primary":
            review_refs = [primary] if primary else []
        elif scope == "fallback":
            review_refs = fallbacks
        elif scope == "pinned":
            review_refs = []
            for job in jobs:
                if job.get("script") == REVIEW_SCRIPT:
                    continue
                entry = status["jobs"].get(job.get("id"), {})
                pin = job_pin(job, entry)
                if pin is not None:
                    review_refs.append(pin)
            review_refs = dedup_refs(review_refs)
        else:
            review_refs = global_chain
        for ref in review_refs:
            ensure(ref)
    else:
        for ref in global_chain:
            ensure(ref)

    job_reports: list[dict] = []
    managed_jobs = 0
    unpinned_jobs = 0
    changed_jobs = 0
    would_change_jobs = 0
    scoped_report = report_only and scope != "all"
    for job in jobs:
        if not job.get("enabled", True):
            continue
        if job.get("script") == REVIEW_SCRIPT:
            continue
        job_id = job.get("id")
        if not job_id:
            continue
        status_entry = status["jobs"].get(job_id, {})
        chain, pin, effective = build_job_chain(job, status_entry, global_chain)
        if pin is None and effective is None:
            unpinned_jobs += 1
            continue
        managed_jobs += 1
        if not scoped_report:
            for ref in chain:
                ensure(ref)
        results = [(ref, *cache.get(ref_key(ref), (False, "not probed"))) for ref in chain]
        desired, pin_ok, first_ok = choose_desired(chain, results, pin)
        desired_ref = None
        if desired is not None:
            desired_ref = make_ref(desired["provider"], desired["model"], desired.get("display") or "", desired.get("base_url"))
        health = "not_managed"
        changed = False
        error = ""
        if scoped_report:
            pin_probed = pin is not None and ref_key(pin) in cache
            if pin is None:
                health = "not_managed"
            elif not pin_probed:
                health = "not_probed"
            else:
                health = "ok" if pin_ok else "unavailable"
            desired_ref = pin if pin_ok else None
        elif pin is None:
            health = "not_managed"
        elif desired_ref is None:
            health = "all_unavailable"
        else:
            if effective is None or ref_key(desired_ref) != ref_key(effective):
                if report_only:
                    health = "ok" if pin_ok else "unavailable"
                else:
                    try:
                        update_job(
                            job_id,
                            {
                                "model": desired_ref["model"],
                                "provider": desired_ref["provider"],
                            },
                        )
                        job = dict(job, model=desired_ref["model"], provider=desired_ref["provider"])
                        effective = desired_ref
                        changed = True
                        health = "ok" if pin_ok else "unavailable"
                    except Exception as exc:
                        health = "error"
                        error = redact(str(exc))
            else:
                health = "ok" if pin_ok else "unavailable"
        if changed:
            changed_jobs += 1
        would_change = desired_ref is not None and (effective is None or ref_key(desired_ref) != ref_key(effective))
        if would_change:
            would_change_jobs += 1
        status["jobs"][job_id] = {
            "name": job.get("name") or job_id,
            "pinned_model": pin["model"] if pin else None,
            "pinned_provider": pin["provider"] if pin else None,
            "pinned_display": (pin.get("display") or "") if pin else "",
            "effective_model": effective["model"] if effective else None,
            "effective_provider": effective["provider"] if effective else None,
            "desired_model": desired_ref["model"] if desired_ref else None,
            "desired_provider": desired_ref["provider"] if desired_ref else None,
            "health": health,
            "changed": changed,
            "would_change": would_change,
            "last_check": now_iso(),
            "error": error,
        }
        job_reports.append(
            {
                "id": job_id,
                "name": job.get("name") or job_id,
                "managed": pin is not None,
                "scoped": scoped_report,
                "pin": pin,
                "effective": effective,
                "desired": desired_ref,
                "health": health,
                "changed": changed,
                "would_change": would_change,
                "error": error,
                "chain": [
                    {"provider": ref["provider"], "model": ref["model"], "display": ref.get("display") or "", "ok": ok, "reason": reason}
                    for ref, ok, reason in results
                ],
            }
        )

    # Drop status entries for jobs that no longer exist.
    alive = {job.get("id") for job in jobs if job.get("id")}
    status["jobs"] = {jid: entry for jid, entry in status["jobs"].items() if jid in alive}
    status.update(
        {
            "version": STATUS_VERSION,
            "mode": "report-only" if report_only else "select",
            "scope": scope,
            "global": {
                "primary": primary,
                "fallbacks": fallbacks,
                "results": [
                    {"provider": ref["provider"], "model": ref["model"], "display": ref.get("display") or "", "ok": cache.get(ref_key(ref), (False, "not probed"))[0], "reason": cache.get(ref_key(ref), (False, "not probed"))[1]}
                    for ref in global_chain
                ],
            },
        }
    )
    write_json_atomic(status_path, status)

    pinned_refs: list[dict] = []
    for job in jobs:
        if job.get("script") == REVIEW_SCRIPT:
            continue
        entry = status["jobs"].get(job.get("id"), {})
        pin = job_pin(job, entry)
        if pin is not None:
            pinned_refs.append(pin)
    pinned_refs = dedup_refs(pinned_refs)

    unavailable = sum(1 for ok, _ in cache.values() if not ok)
    checked = len(cache)
    summary = {
        "checked": checked,
        "unavailable": unavailable,
        "managed_jobs": managed_jobs,
        "unpinned_jobs": unpinned_jobs,
        "changed_jobs": changed_jobs,
        "would_change_jobs": would_change_jobs,
        "report_only": report_only,
        "scope": scope,
    }

    if args.json:
        print(
            json.dumps(
                {
                    "timestamp": now_iso(),
                    "mode": "report-only" if report_only else "select",
                    "scope": scope,
                    "global": {
                        "primary": primary,
                        "fallbacks": fallbacks,
                        "results": [
                            {"provider": ref["provider"], "model": ref["model"], "display": ref.get("display") or "", "ok": cache.get(ref_key(ref), (False, "not probed"))[0], "reason": cache.get(ref_key(ref), (False, "not probed"))[1]}
                            for ref in global_chain
                        ],
                    },
                    "pinned": pinned_refs,
                    "jobs": job_reports,
                    "summary": summary,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0

    lines: list[str] = [
        f"Model review {now_iso()} - mode={'report-only' if report_only else 'select'} scope={scope}",
        "",
    ]
    if scope == "primary":
        title, refs = "Primary", ([primary] if primary else [])
    elif scope == "fallback":
        title, refs = "Fallbacks (in order)", fallbacks
    elif scope == "pinned":
        title, refs = "Pinned models", pinned_refs
    else:
        title, refs = "Primary + fallbacks (in order)", global_chain
    lines.append(title + ":")
    if not refs:
        lines.append("  (none configured)")
    for index, ref in enumerate(refs, 1):
        ok, reason = cache.get(ref_key(ref), (False, "not probed"))
        lines.append(f"  {index:2}. {ref_label(ref)} - {'OK' if ok else 'FAIL'} ({reason})")
    lines.append("")
    lines.append("Jobs:")
    if not job_reports:
        lines.append("  (no pinned jobs)")
    for report in job_reports:
        if not report["managed"]:
            continue
        pin_text = ref_label(report["pin"]) if report["pin"] else "none"
        effective_text = ref_label(report["effective"]) if report["effective"] else "none"
        desired_text = ref_label(report["desired"]) if report["desired"] else "none"
        suffix = ""
        if report["scoped"]:
            suffix = " [scoped]"
        elif report["changed"]:
            suffix = " (changed)"
        elif report_only and report["would_change"]:
            suffix = " (would change)"
        error_text = f" error={report['error']}" if report["error"] else ""
        lines.append(
            f"  {report['id']} {report['name']}: pin {pin_text} -> {report['health']}; "
            f"effective {effective_text}; desired {desired_text}{suffix}{error_text}"
        )
    lines.append("")
    if report_only:
        lines.append(
            f"Summary: {checked} checked, {unavailable} unavailable, "
            f"{managed_jobs} managed, {unpinned_jobs} unpinned, "
            f"{would_change_jobs} would change (report-only)"
        )
    else:
        lines.append(
            f"Summary: {checked} checked, {unavailable} unavailable, "
            f"{managed_jobs} managed, {unpinned_jobs} unpinned, {changed_jobs} changed"
        )
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())