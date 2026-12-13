# Fix two easy-hermes defects found in the 2026-11-16 review.
#
# 1. NightlyRestartTask.ps1 carried U+2500 box-drawing characters in two
#    comments (381 non-ASCII bytes). The repo's own rule is "keep .ps1 source
#    ASCII-only": iex / Get-Content -Encoding default decodes a BOM-less file
#    as CP1252, and a mangled multi-byte char can terminate a string literal.
#    Already fixed by hand in the working tree; keep it that way.
# 2. README.md advertised ?v=4 one-liners while $ScriptVersion / VERSION /
#    MANIFEST.json all say 5 -- a tester following the README hit a cached older
#    installer. Now: a ?v=N query is optional (the README uses a bare URL), but
#    one that IS present must match VERSION, so the stale-pinned case still fails.

import hashlib
import os
import pathlib
import re
import sys

# Derive the repo root from this file so the pre-push gate works from any
# checkout, not just the author's Documents\repos path.
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_bytes(rel):
    with open(os.path.join(REPO, rel), "rb") as fh:
        return fh.read()


def write_bytes(rel, data):
    with open(os.path.join(REPO, rel), "wb") as fh:
        fh.write(data)


def crlf_of(data):
    return b"\r\n" if data.count(b"\r\n") else b"\n"


def check_ps1_ascii():
    offenders = []
    for root, _dirs, files in os.walk(REPO):
        if ".git" in root or "__pycache__" in root:
            continue
        for name in files:
            if not name.endswith(".ps1"):
                continue
            path = os.path.join(root, name)
            raw = open(path, "rb").read()
            non_ascii = [b for b in raw if b > 127]
            if non_ascii:
                offenders.append((os.path.relpath(path, REPO), len(non_ascii)))
    return offenders


def check_manifest_covers_registry():
    """providers.py names pollers as strings; they must all be in MANIFEST.json."""
    import ast
    import json

    src = open(os.path.join(REPO, "providers.py"), encoding="utf-8").read()
    mods = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Dict):
            for key, val in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant) and key.value == "module"
                        and isinstance(val, ast.Constant) and isinstance(val.value, str)):
                    mods.add(val.value)
    manifest = json.load(open(os.path.join(REPO, "MANIFEST.json"), encoding="utf-8"))
    listed = {f for group in ("python", "powershell", "data") for f in manifest[group]}
    missing = sorted(m for m in mods if m.replace(".", "/") + ".py" not in listed)
    extra_paths = ["hermes-ollama-selector.py"]  # loaded via spec_from_file_location
    missing += [p for p in extra_paths if p not in listed]
    return missing


def check_no_host_paths():
    """Shipped files must not bake in the author's absolute profile path."""
    import json

    manifest = json.load(open(os.path.join(REPO, "MANIFEST.json"), encoding="utf-8"))
    offenders = []
    pattern = re.compile(r"(?i)[a-z]:[\\/]+users[\\/]+mattw[\\/]+")
    for rel in manifest["python"] + manifest["powershell"] + manifest["data"]:
        text = read_bytes(rel).decode("utf-8", errors="replace")
        if pattern.search(text):
            offenders.append(rel)
    return offenders


def check_ps1_parses():
    """Parse every .ps1 with the Windows PowerShell 5.1 parser.

    5.1 is what iex uses; pwsh 7 passing proves nothing. Returns a list of
    failures, or None when powershell.exe is unavailable (non-Windows run).
    """
    import shutil
    import subprocess
    import tempfile

    exe = shutil.which("powershell.exe")
    if not exe:
        print("[skip] PowerShell 5.1 parser not found (needs Windows)")
        return None

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="eh-parse-"))
    checker = tmp / "_parse.ps1"
    checker.write_text(
        "param([string]$Path)\n"
        "$err = $null\n"
        "$null = [System.Management.Automation.Language.Parser]::ParseFile($Path, [ref]$null, [ref]$err)\n"
        "if ($err.Count -eq 0) { exit 0 }\n"
        "$err | ForEach-Object { [Console]::Error.WriteLine($_.Message) }\n"
        "exit 1\n",
        encoding="ascii", newline="",
    )
    # 5.1 rejects LF-only scripts; the checker itself must be CRLF.
    checker.write_bytes(checker.read_bytes().replace(b"\n", b"\r\n"))

    failures = []
    try:
        for root, _dirs, files in os.walk(REPO):
            if ".git" in root or "__pycache__" in root:
                continue
            for name in sorted(files):
                if not name.endswith(".ps1"):
                    continue
                ps1 = pathlib.Path(root) / name
                r = subprocess.run(
                    [exe, "-NoProfile", "-ExecutionPolicy", "Bypass",
                     "-File", str(checker), str(ps1)],
                    capture_output=True, text=True,
                )
                if r.returncode != 0:
                    detail = (r.stderr or r.stdout).strip()
                    failures.append(f"{ps1.relative_to(REPO)}: {detail}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return failures


def main():
    failures = []

    offenders = check_ps1_ascii()
    if offenders:
        failures.append(f"non-ASCII bytes in .ps1: {offenders}")
    else:
        print("[ok] every .ps1 is pure ASCII")

    parse_failures = check_ps1_parses()
    if parse_failures is None:
        pass  # already reported the skip
    elif parse_failures:
        failures.append("PS 5.1 parse errors:\n  - " + "\n  - ".join(parse_failures))
    else:
        print("[ok] every .ps1 parses under Windows PowerShell 5.1")

    missing = check_manifest_covers_registry()
    if missing:
        failures.append(f"registry modules / computed-path files missing from MANIFEST.json: {missing}")
    else:
        print("[ok] MANIFEST.json covers every providers.py module + hermes-ollama-selector.py")

    host_paths = check_no_host_paths()
    if host_paths:
        failures.append(f"host-specific profile paths in shipped files: {host_paths}")
    else:
        print("[ok] no author-specific profile paths in shipped files")

    version = read_bytes("VERSION").decode().strip()
    readme = read_bytes("README.md").decode("utf-8")
    # Relaxed: a version query is optional (the current README uses a bare URL so
    # it always resolves to current main), but a query that IS present must not
    # contradict VERSION -- that is the stale-?v=5 failure this check exists for.
    pinned = sorted(set(re.findall(r"hermes-setup\.ps1\?v=(\d+)", readme)))
    stale = [v for v in pinned if v != version]
    if stale:
        failures.append("README.md pins stale ?v=%s (VERSION is %s)" % (stale, version))
    elif pinned:
        print("[ok] README.md ?v=%s matches VERSION" % version)
    else:
        print("[ok] README.md one-liners are unversioned (always current main)")

    script = read_bytes("hermes-setup.ps1").decode("utf-8")
    m = re.search(r"\$ScriptVersion\s*=\s*'(\d+)'", script)
    if not m or m.group(1) != version:
        failures.append(f"$ScriptVersion ({m.group(1) if m else '?'}) != VERSION ({version})")
    else:
        print(f"[ok] $ScriptVersion matches VERSION ({version})")

    import subprocess
    for pattern, label in ((r"\b69 tests\b", "stale '69 tests'"),
                           (r"\b69, pure", "stale '69,' test count")):
        for rel in ("README.md", "AGENTS.md", "docs/select-models.md", "docs/selector-intention.md"):
            text = read_bytes(rel).decode("utf-8")
            if re.search(pattern, text):
                failures.append(f"{rel}: {label}")

    if failures:
        print("\nFAILED:")
        for f in failures:
            print("  -", f)
        return 1
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
