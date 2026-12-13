# TODO

## 1. Handle Nous auth expiry / cooldown (RESOLVED 2026-11-16, never marked done here)

Symptom (seen 2026-11-16): `hermes auth list` shows nous rate-limited (429) with a
cooldown timer, and Hermes itself reports "no API key or login was found for it. Add one
with 'hermes auth add nous' or pick a connected provider in /model." The selector's
`--full` run still listed 3 candidates from the metadata cache but every probe came back
`[cache] ok/fail`, so no model is re-verified while the token is benched.

Implemented and committed (`57630a5` and follow-ups; tree clean):
- `selector/runner.py::_nous_cred_state()` skips probing when the pooled access token is
  expired (`expires_at` in the past), prints the reason plus the recovery command, and
  does not report stale cache as live results. Rate-limit cooldowns deliberately do NOT
  skip probing (the cache still holds real pass/fail data).
- `NightlyRestartTask.ps1` step 2 runs `hermes auth refresh nous` before the selector; a
  non-zero exit or timeout is logged as a warning and the run continues, since other
  providers may still pass.
- `cron/nightly-monitor-prompt.txt` reports a healthy Nous token plus a wall of
  `[cache] ok/fail` (or `nous: expired` / a cooldown marker) as ONE auth-staleness item,
  not as individual model failures.
- Tests: `tests/test_nous_auth_state.py` (13 tests).

Remaining caveat: an expired token is skipped, but a 429 cooldown is not; that is
intentional so the selector can still use cached pass/fail data. `hermes auth refresh nous`
is the manual recovery.

## 2. check/build/test process to "tidy up" easy-hermes (PARTLY DONE, COMMITTED)

Committed on `main` (`57630a5` and follow-ups; tree clean):
- `tools/check_repo_health.py` added: asserts every .ps1 is pure ASCII and parses under
  Windows PowerShell 5.1, MANIFEST.json covers every `providers.py` registry module plus
  the spec-loaded `hermes-ollama-selector.py`, README one-liners carry no stale `?v=N`
  (the query is optional), and `$ScriptVersion` == VERSION. Run it with
  `python tools/check_repo_health.py` before every push.
- `NightlyRestartTask.ps1`: replaced two U+2500 box-drawing comment rules with ASCII `--`
  (the repo's own rule is ASCII-only .ps1 source; 381 non-ASCII bytes were present).
- `README.md`: one-liners bumped `?v=4` -> `?v=5`; test count updated to 152.
- `AGENTS.md`, `docs/select-models.md`, `docs/selector-intention.md`: test count 69 -> 87
  (historical log; the suite has grown since, current count 152).
- Nous auth expiry guard added: `selector/runner.py` `_nous_cred_state()` skips probing when
  the pooled access token is expired, prints the reason plus the recovery command, and no
  longer reports a stale cache as live results. Rate-limit cooldowns deliberately do NOT
  skip probing (the cache still holds real pass/fail data). Tests:
  `tests/test_nous_auth_state.py` (13 tests; suite now 152).

Still open under this item:
- Resolved 2026-11-16: `Set-ModelSelectorTask.ps1` deleted, with its `MANIFEST.json`
  entry, the `AGENTS.md`/`README.md`/`docs/ollama-selector.md` rows and the generated
  `Run-ModelSelectorTask.ps1` `.gitignore` entry; `tools/Configure-FreeModelFallbacks.ps1`
  deleted; the stale `ReviewNightlyTask.ps1` comment in `hermes-setup.ps1` reworded.
- Resolved 2026-11-16: the three `work-*` clones under Documents/repos (gemini, novita,
  ollama-cloud) deleted, the five merged/superseded local branches deleted, and the six
  merged origin feature branches pruned. Only `main` remains locally and on origin.
- "Omega" is undefined in this repo. If it means a named review/tidy pass (capability,
  performance/cost, observability/ux, accessibility, compliance axes from README), say which
  axes are in scope before starting.

## 3. Config parse-error could gut config.yaml (DONE 2026-12-13)

`selector/configio.py::load_config` returned `{}` on ANY exception, including YAML parse
errors, and `write_config` merged into that empty dict and rewrote the file with only
`model`, `fallback_providers`, and `model_ranking` -- dropping `providers`, `memory`,
`agent`, connectors, etc. The rolling `config.yaml.bak` was overwritten by the next run.

Fixed:
- Added `ConfigParseError` and `load_config_strict()`. Write paths (`write_config`,
  `apply_last_resort_pin`, and the `--set-weight/--set-priority` path in `runner.py`)
  refuse to write and exit non-zero when the existing config is not a valid YAML mapping,
  leaving it untouched. Missing/empty configs still load as `{}`.
- `load_config()` remains lenient for read-only commands (show ranking/history), but no
  write path uses it.
- Regression tests: `test_write_config_refuses_to_rewrite_malformed_config`,
  `test_write_config_refuses_non_mapping_config`,
  `test_apply_pin_refuses_to_rewrite_malformed_config`. Suite: 152 tests.

## 4. Stale docs / gate / plan (DONE 2026-12-13)

- Removed the `agent.reasoning_overrides` claims from `docs/installer-safety.md` and the
  `hermes-setup.ps1` selector comment; nothing in the repo writes that key (it is
  Hermes's own). The README had already been corrected in `aa0d140`.
- `tools/check_repo_health.py` now parses every `.ps1` with the Windows PowerShell 5.1
  parser (skips when `powershell.exe` is unavailable); the manual snippet in the README
  is still there as a standalone check.
- Updated test counts (152) and the gate description in `tools/README.md` and the README.
  `AGENTS.md` is protected from writes in this session and still says 129; update that
  count by hand.
- The 2026-10-10 installer design plan is marked SUPERSEDED with a current-state addendum
  (it described the base64-embedded selector and local-file hosting, both since changed).

## 5. Harden hermes-ollama-selector.py (DONE 2026-12-13)

The standalone Ollama selector had no config backup before a valid rewrite, and its
loader did not validate the top-level YAML type. Fixed:
- Added `ConfigParseError`/`load_config()`: a malformed or non-mapping `config.yaml`
  now raises, and the write path exits 1 with `CONFIG NOT MODIFIED` before touching it.
- Added `backup_config()` (atomic `config.yaml.bak`) and `write_merged_config()`; the
  write path backs up the original immediately before replacing it, so a failed write
  leaves the original intact and the backup available.
- Fixed a latent probe bug: `_post_chat` returns a 4-tuple
  (status, body, code, elapsed_ms) but `probe_model` unpacked 3, so every probe raised
  `ValueError: too many values to unpack`. Both call sites now unpack 4.
- Tests: `tests/test_ollama_selector.py` (5 tests: malformed/non-mapping load refusal,
  backup+write, full apply with backup, full apply refuses malformed). Suite: 152 tests.
