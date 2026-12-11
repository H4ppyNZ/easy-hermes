# Model review job

`review_models.py` is a generic, model-agnostic review/selection job for Hermes
cron jobs and the nightly task's step 5. It contains no model names: every model comes from `config.yaml`,
`cron/jobs.json`, or the status file. The same script works for any chain, any
provider, and any number of fallbacks.

## What it reviews

For a job with a pin, the order is:

1. the job's pinned model (`preferred_model`/`preferred_provider`, or the status
   file's `pinned_model`/`pinned_provider` after the first run)
2. the global default/primary (`config.yaml` -> `model.default` / `model.provider`)
3. every `fallback_providers` entry, in list order

For a job without a pin, the global primary and all fallbacks are reported; the
job is not modified. A job's effective model is its `model`/`provider`. Its pin
is `preferred_model`/`preferred_provider` when present, otherwise the job's own
model/provider (or the status pin from an earlier run).

The script probes each unique model once with a tiny 1-token chat completion.
For a pinned job it selects the first available model:

- pin available -> switch the job back to the pin ("jumps up")
- pin down, some fallback available -> switch to the first available fallback
- nothing available -> leave the current model and mark the job
  `all_unavailable` in the report/status

Unpinned jobs are reported from the global chain but are not modified. The
review job itself is unpinned and skipped; it reports the global chain.

## Modes

| Command | Behavior |
|---|---|
| `python review_models.py` | select the first available model for pinned jobs (default) |
| `--report-only` | do not change jobs; report the desired model |
| `--scope all` | report primary + all fallbacks + pins (default) |
| `--scope primary` | report only the global primary |
| `--scope fallback` | report only the fallback list, in order |
| `--scope pinned` | report only pinned model(s) |
| `--json` | emit JSON instead of the human report |
| `--hermes-home PATH` | use a different Hermes home |
| `--status PATH` | use a different status file |
| `--timeout SECONDS` | per-probe timeout (default 20) |
| `--delay SECONDS` | delay between probes (default 0.2) |

`--report-only --scope primary` (etc.) probes only that slice; job selection is
not evaluated in a scoped report-only run. The nightly step 5 and the optional
standalone cron use `all` and selection.

## Nightly integration / optional standalone cron

The nightly task runs the review as step 5, after the gateway restart and extras:
`NightlyRestartTask.ps1` calls `review_models.py` with the same venv/home and
`--select`. It reviews the primary/all fallbacks/pinned jobs, selects/restores
pins, writes `cron/model_review_status.json`, and never writes `config.yaml`;
the nightly `select-models.py` remains the sole owner of the global chain. The
report is logged to the Event Log/task output; the 7:20 monitor reads it.

`Set-ModelReviewTask.ps1` is optional: it copies the script/options and can
create a separate no-agent cron at 7:25 if you want a Discord-delivered report:

```powershell
.\Set-ModelReviewTask.ps1 -Schedule '25 7 * * *' -Deliver 'discord:CHAT_ID'
```

Re-running the registrar updates the existing job rather than creating a
duplicate. Use `-ReportOnly` to register a report-only job, or
`-Scope primary|fallback|pinned` to change the report scope. The nightly step 5
and the optional cron use `all` and selection by default.

The optional job is no-agent: its stdout is the report, delivered directly. It
does not run an LLM per probe.

## Status

`%HERMES_HOME%\cron\model_review_status.json` records:

- the global chain and each model's result
- per managed job: pin, effective model, desired model, health (`ok`,
  `unavailable`, `all_unavailable`, `error`, `not_managed`), whether it changed
  or would change, and the last check

The job's `model`/`provider` is the effective model. The pin lives in the status
file after the first run; `preferred_model`/`preferred_provider` in the job
record is read as a legacy/migration source. The status file is the authoritative
pin once written.

## Credentials and rate limits

Each probe is one tiny chat completion. The nightly step 5 runs once daily (and
the optional standalone cron defaults to once daily), so each chain entry costs
one tiny probe per day plus any pins, sequential with a small delay. A 404/400/401/403/429/5xx is recorded as unavailable with the
provider reason and retried on the next run; a 429 is not treated as a permanent
rejection. The script suppresses repeated credential warnings from the Hermes
resolver and compacts error bodies to one line. With --prune, a separate pass
classifies each failure and removes only explicit retirement signals (410, or a
404 body saying no longer available / end of life / free period ended);
transient 5xx/429/timeouts, auth failures, and unprobed entries are kept.

The review (nightly step 5 or standalone job) prunes only fallback_providers
entries with a definitive retirement signal, never changes the global default,
and never removes an entry it did not probe as retired. The nightly
`select-models.py` remains the single owner of default promotions and chain
rebuilds; the review also adjusts individual cron jobs' effective models and
reports the chain.

## Tests

```powershell
python -m pytest tests/test_review_models.py -q
```

No network: the tests use synthetic models and monkeypatched probes. They cover
chain order/dedup, pin-first selection, fallback selection, jump-back, status
round-trips, secret redaction, the HTTP probe path, and prune classification,
planning, backup/verification, and restore-on-failure.

## Migration from an ad-hoc watchdog

The old pinned-model watchdog can be removed once the nightly step 5 (or the
optional standalone job) has run successfully. The review script reads
`preferred_model` from the job record as a legacy pin, so an existing pinned job
is picked up without manual edits; its effective model is preserved until the
first review decides otherwise. Delete the old cron job and script after the
new review has run successfully.