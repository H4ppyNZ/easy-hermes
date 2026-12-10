"""Tests for the installer's no-model.default hard stop.

The guard lives in hermes-setup.ps1.  These tests extract the functions and run
them under Windows PowerShell 5.1, the same way
test_installer_distribution.py extracts Resolve-ScriptBaseDir, so a future edit
that breaks the guidance or drops the failure is a test failure rather than a
surprise at install time.
"""
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SETUP_PS1 = REPO / "hermes-setup.ps1"


def _extract(name):
    """Return the text of a top-level function from hermes-setup.ps1."""
    src = SETUP_PS1.read_text(encoding="utf-8").replace("\r\n", "\n")
    start = src.index(f"function {name} ")
    end = src.index("\n}\n", start) + len("\n}\n")
    return src[start:end]


def _probe(body):
    """Run PowerShell with the installer helpers loaded plus $body."""
    helpers = "\n".join([
        "function Write-Ok($m) { Write-Host \"ok: $m\" }",
        "function Write-Warn($m) { Write-Host \"warn: $m\" }",
        _extract("Get-ProviderLabel"),
        _extract("Format-NoDefaultGuidance"),
        _extract("Assert-HasDefault"),
    ])
    script = helpers + "\n" + textwrap.dedent(body)
    return subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, timeout=120,
    )


def test_guidance_names_providers_that_need_a_key():
    r = _probe("""
$summary = @(
  [pscustomobject]@{ provider='nvidia'; passed=0; error='missing required API key'; listing_only=$false; key_set=$false },
  [pscustomobject]@{ provider='openrouter'; passed=0; error=$null; listing_only=$true; key_set=$false }
)
Write-Host (Format-NoDefaultGuidance -Summary $summary)
""")
    assert r.returncode == 0, r.stderr
    assert "Needs an API key: NVIDIA NIM" in r.stdout
    assert "No API key (listing only, so unverified): OpenRouter" in r.stdout
    assert "-SkipInstall" in r.stdout
    assert "no nightly task was registered" in r.stdout


def test_guidance_lists_fetch_failures():
    r = _probe("""
$summary = @([pscustomobject]@{ provider='novita'; passed=0; error='connection reset'; listing_only=$false; key_set=$true })
Write-Host (Format-NoDefaultGuidance -Summary $summary)
""")
    assert r.returncode == 0, r.stderr
    assert "Could not run: Novita AI (connection reset)" in r.stdout


def test_guidance_falls_back_when_summary_is_empty():
    r = _probe("Write-Host (Format-NoDefaultGuidance -Summary @())")
    assert r.returncode == 0, r.stderr
    assert "No free model answered the probe cleanly." in r.stdout


def test_assert_has_default_passes_when_default_is_set():
    r = _probe("Assert-HasDefault -CurrentDefault 'openai/gpt-4o-mini' -SelectorRan $true -Summary @()")
    assert r.returncode == 0, r.stderr
    assert "ok: model.default -> openai/gpt-4o-mini" in r.stdout
    assert "THREW" not in r.stdout


def test_assert_has_default_warns_when_selector_declined():
    r = _probe("""
try {
  Assert-HasDefault -CurrentDefault '' -SelectorRan $false -Summary @()
  Write-Host "NO-THROW"
} catch {
  Write-Host "THREW"
}
""")
    assert r.returncode == 0, r.stderr
    assert "NO-THROW" in r.stdout
    assert "declined" in r.stdout
    assert "THREW" not in r.stdout


def test_assert_has_default_throws_with_guidance_when_selector_ran():
    r = _probe("""
try {
  Assert-HasDefault -CurrentDefault '' -SelectorRan $true -Summary @(
    [pscustomobject]@{ provider='gemini'; passed=0; error='missing required API key'; listing_only=$false; key_set=$false }
  )
  Write-Host "NO-THROW"
} catch {
  Write-Host "THREW: $_"
}
""")
    assert r.returncode == 0, r.stderr
    assert "THREW" in r.stdout
    assert "NO-THROW" not in r.stdout
    assert "Google AI Studio" in r.stdout
    assert "-SkipInstall" in r.stdout


def test_installer_wires_summary_into_the_guard():
    src = SETUP_PS1.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "--json-out" in src, "installer no longer asks the selector for a machine-readable summary"
    assert "Assert-HasDefault -CurrentDefault" in src, "guard is not wired to the installer's check"
    assert 'throw "model.default is still unset after the selector ran -- refusing' not in src, \
        "old inline throw is still in place"


def test_selector_json_out_writes_per_provider_summary(monkeypatch, tmp_path):
    """--json-out gives the installer the per-provider summary it diagnoses from."""
    import json
    import subprocess
    import sys

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    out = tmp_path / "selection.json"
    r = subprocess.run(
        [sys.executable, "select-models.py", "--hermes-home", str(tmp_path / "home"),
         "--providers", "openrouter", "--list-only", "--dry-run",
         "--json-out", str(out)],
        cwd=str(REPO), capture_output=True, text=True, timeout=300,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert out.exists(), "selector did not write --json-out"
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert isinstance(payload.get("summary"), list) and payload["summary"]
    for entry in payload["summary"]:
        assert "key_set" in entry, entry
        assert "listing_only" in entry, entry