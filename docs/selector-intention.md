# selector-intention.md — Goal & design for centralized free-model selection

## Goal

A person with no Hermes/AI/coding experience installs `easy-hermes` and, with
nothing more than the API keys they already have (or none at all for local
Ollama/OpenRouter), ends up on a working, recent free model by default, with a
sensible fallback chain. Adding a new provider later must not require rewriting
the selector — just adding one poller that follows the contract below.

## Non-goals (for now)

- No auto-execution of paid models or spending. Free-tier only.
- No voice/UX polish of model answers (functionality first).
- No merging provider-specific quirks into one giant script.

## Core idea: two layers

1. **Pollers** (`pollers/poll_<provider>.py`) — *catalog only*. One file per
   provider, runnable standalone: list what the provider advertises as free (or
   free-tier usable), normalize to a uniform schema, never probe, never write
   config, never raise.
2. **Selector** (`selector/`, CLI facade `select-models.py`) — *validation +
   promotion*. Discover which providers are configured, call each poller, probe
   candidates with backoff and concurrency limits, apply the promotion gate, and
   write `model.default` + `fallback_providers`.

Pollers stay dumb and uniform; the selector stays smart and central. A new
provider is a poller plus one registry line — no selector rewrite.

## Uniform poller contract

- CLI: `python -m pollers.poll_<slug> --json` prints JSON and writes
  `out/<slug>.json`; `--out DIR` redirects it (refuses `..`); without `--json`
  a table is printed. Missing credentials → message on stderr and non-zero exit;
  one provider failing must not break the run.
- Module API: `poll(**kw) -> list[dict]`, never raises (`[]` on failure), plus
  the normalized record fields below.
- Normalized record: `id`, `display_name`, `context_window`, a release date,
  enough pricing/availability to decide free, and `notes` carrying the
  free-filter rule and caveats. `context_window` may be `null` when unknown but
  the key must not be omitted; approximate it from a bulk catalog when the
  provider does not expose it. Same for a missing release date: infer the year
  from the id and flag it as inferred.
- JSON envelope: `{source, count, models: [...]}`.
- Auth via env vars only, documented in `.env.example`; no hardcoded secrets.
- The free-only rule is explained in a code comment (pricing `== 0`, `:free`
  suffix, documented free quota, or "all listed are free-tier" with its caveat).

## Provider registry (`providers.py`)

Single source of truth per provider: slug, module, fetch function, required vs
optional env, whether it can be probed, probe base URL/kind/headers, and
`default_enabled`. The selector skips providers whose required env is missing
and reports the rest at the end of a run instead of failing.

Two entries are deliberately not default-enabled: local Ollama (most users lack
hardware; opt in with `--prefer-local`) and Cloudflare Workers AI
(account-scoped, no fixed probe URL; listed best-effort).

## Decisions already made

- One writer for `model.default` and `fallback_providers`: `select-models.py`.
  `hermes-model-selector.py` was deleted; do not add a second writer — last
  writer wins and the promotion gate can be bypassed.
- Local Ollama is opt-in, never the default.
- Free-tier only. A model that answers only after a retry is not clean and does
  not enter the chain. A listing-only model (no credential) is not a pass and
  never enters the chain or the default.
- Promotion gate: a margin of consecutive clean passes (2 by default), 7-day
  hysteresis on newer challengers, and emergency promotion only when the
  incumbent is measured failing. A virgin config bootstraps: with no incumbent
  there is nothing to protect, so the best available model becomes default even
  at margin 2.
- `model.default` unset is a failure, not a gap: the runtime silently falls back
  to the provider's paid model. The installer refuses to finish without one.
- Config writes are atomic, locked, and backed up; paths live in
  `selector.paths`, so tests patch that, not the `select-models.py` facade.
- One selector run per night (owned by the nightly task). The model review step
  reports and adjusts pinned jobs but never writes `config.yaml`.

## Success criteria

- A fresh install with only `OPENROUTER_API_KEY` set produces a working default
  and a fallback chain without manual intervention.
- Adding a provider needs only `pollers/poll_<slug>.py`, one `providers.py`
  line, tests, and a `.env.example` entry.
- `python -m pytest -q` passes offline and
  `python tools/check_repo_health.py` passes.