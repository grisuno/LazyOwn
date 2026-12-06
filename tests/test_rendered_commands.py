"""Render/snapshot gate for every exploit catalogue entry.

Contract: every ``exploits/*.yaml`` loads exactly once, renders through
``build_commands`` with schema defaults, leaves no unresolved placeholder,
keeps per-command timeouts positive, and preserves probe contracts. POSIX
commands split cleanly unless they are PowerShell/WinRM payloads whose nested
quotes are intentional; PowerShell bodies are parsed by ``pwsh`` when present.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
import yaml

from modules.atomic_exploit.executor import build_commands
from modules.atomic_exploit.parser import EXPLOITS_DIR, ExploitSpec, load_all, validate_spec

TARGET_HOST = "10.10.10.10"
ATTACKER_HOST = "10.10.10.11"
ATTACKER_PORT = "4444"
TARGET_PORT = "445"

DEFAULT_PAYLOAD = {
    "domain": "lazylab.local",
    "ruserlogin": "administrator",
    "rpassword": "LazyOwnLabPass!42",
    "dc_ip": TARGET_HOST,
    "ca_name": "lazy-ca",
    "template_name": "DomainController",
    "device": "eth0",
}

_PLACEHOLDER_RE = re.compile(r"(?<!%)\{[A-Za-z_][A-Za-z0-9_]*\}")
_POWERSHELL_RE = re.compile(r"\b(?:powershell|pwsh)\b", re.IGNORECASE)
_PWSH_PARSER_SCRIPT = r"""
$jobs = [Console]::In.ReadToEnd() | ConvertFrom-Json
$failed = $false
foreach ($job in $jobs) {
    $tokens = $null
    $errors = $null
    [void][System.Management.Automation.Language.Parser]::ParseInput([string]$job.body, [ref]$tokens, [ref]$errors)
    foreach ($error in $errors) {
        Write-Output ("{0}: {1}" -f $job.id, $error.Message)
        $failed = $true
    }
}
if ($failed) { exit 1 }
"""

_SOURCE_CACHE: dict[str, list[str]] = {}


@pytest.fixture(autouse=True)
def _static_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep command rendering off the live payload file during the gate."""
    import core.config

    monkeypatch.setattr(core.config, "load_payload", lambda *args, **kwargs: dict(DEFAULT_PAYLOAD))


@pytest.fixture(scope="module")
def exploit_specs() -> dict[str, ExploitSpec]:
    """Load the exploit catalogue once for every gate check."""
    return load_all()


@pytest.fixture(scope="module")
def exploit_documents() -> list[tuple[Path, dict[str, Any]]]:
    """Return every raw YAML document with its source path."""
    documents: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(Path(EXPLOITS_DIR).glob("*.yaml")):
        documents.append((path, yaml.safe_load(path.read_text(encoding="utf-8"))))
    return documents


def _render_commands(spec: ExploitSpec) -> list[tuple[str, int]]:
    """Render a spec's commands with the gate's schema defaults."""
    return build_commands(
        spec,
        rhost=TARGET_HOST,
        lhost=ATTACKER_HOST,
        lport=ATTACKER_PORT,
        port=TARGET_PORT,
    )


def _source_line(source: str, token: str) -> int:
    """Return the first source line containing token, or zero when unknown."""
    lines = _SOURCE_CACHE.get(source)
    if lines is None:
        try:
            lines = Path(source).read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        _SOURCE_CACHE[source] = lines
    for number, line in enumerate(lines, 1):
        if token in line:
            return number
    return 0


def _is_intentional_nested_payload(command: str) -> bool:
    """Return True for PowerShell/WinRM payloads whose quoting is deliberate."""
    lowered = command.lower()
    return bool(_POWERSHELL_RE.search(command)) or any(
        marker in lowered for marker in ("winrm", "netexec", "crackmapexec")
    )


def _powershell_body(command: str) -> str | None:
    """Return the PowerShell body passed after -Command, or None."""
    if not _POWERSHELL_RE.search(command):
        return None
    try:
        tokens = shlex.split(command)
    except ValueError:
        match = re.search(r"(?:powershell|pwsh)\b.*?-Command\s+(.+)", command, re.IGNORECASE | re.DOTALL)
        return match.group(1).strip() if match else None
    lowered = [token.lower() for token in tokens]
    try:
        start = next(index for index, token in enumerate(lowered) if token in {"powershell", "pwsh"})
    except StopIteration:
        return None
    for index in range(start + 1, len(tokens)):
        if lowered[index] in {"-command", "-c"}:
            body = " ".join(tokens[index + 1 :]).strip()
            return body or None
    return None


def test_rendered_commands_have_no_unresolved_placeholders(exploit_specs: dict[str, ExploitSpec]) -> None:
    """Every rendered command resolves all schema placeholders."""
    unresolved: list[str] = []
    affected: set[str] = set()
    tokens: Counter[str] = Counter()
    for spec in exploit_specs.values():
        for index, (command, _timeout) in enumerate(_render_commands(spec), 1):
            for token in sorted(set(_PLACEHOLDER_RE.findall(command))):
                line = _source_line(spec.source, token)
                unresolved.append(f"{spec.source}:{line} command {index}: {token}")
                affected.add(spec.source)
                tokens[token] += 1
    summary = f"{len(unresolved)} unresolved occurrences in {len(affected)} files: {dict(tokens)}"
    assert not unresolved, summary + "\n" + "\n".join(unresolved[:40])


def test_rendered_shell_commands_split_with_shlex(exploit_specs: dict[str, ExploitSpec]) -> None:
    """POSIX command lines split without unterminated quotes."""
    failures: list[str] = []
    for spec in exploit_specs.values():
        for index, (command, _timeout) in enumerate(_render_commands(spec), 1):
            if _is_intentional_nested_payload(command):
                continue
            try:
                shlex.split(command)
            except ValueError as exc:
                failures.append(f"{spec.source} command {index}: {exc}: {command[:120]}")
    assert not failures, "commands failed shlex.split:\n" + "\n".join(failures)


def test_every_command_has_positive_timeout(exploit_specs: dict[str, ExploitSpec]) -> None:
    """Every catalogue command carries a positive timeout."""
    failures = [
        f"{spec.source}: command {index} timeout={step.timeout}"
        for spec in exploit_specs.values()
        for index, step in enumerate(spec.commands, 1)
        if step.timeout <= 0
    ]
    assert not failures, "non-positive command timeouts:\n" + "\n".join(failures)


def test_spec_ids_are_unique(exploit_documents: list[tuple[Path, dict[str, Any]]]) -> None:
    """Each exploit id appears exactly once across the raw catalogue."""
    counts = Counter(
        str(document.get("id", "")) if isinstance(document, dict) else "" for _path, document in exploit_documents
    )
    duplicates = sorted(spec_id for spec_id, count in counts.items() if count > 1)
    assert not duplicates, f"duplicate exploit ids: {duplicates}"


def test_every_exploit_yaml_validates(exploit_documents: list[tuple[Path, dict[str, Any]]]) -> None:
    """Every raw catalogue document passes the parser schema."""
    failures = []
    for path, document in exploit_documents:
        errors = validate_spec(document, filename=path.stem)
        if errors:
            failures.append(f"{path}: {'; '.join(errors)}")
    assert not failures, "invalid exploit YAML:\n" + "\n".join(failures)


def test_catalogue_loads_every_enabled_spec_once(
    exploit_documents: list[tuple[Path, dict[str, Any]]],
    exploit_specs: dict[str, ExploitSpec],
) -> None:
    """The loaded catalogue matches every enabled file one-to-one."""
    enabled = {
        str(document["id"])
        for _path, document in exploit_documents
        if isinstance(document, dict) and document.get("enabled", True)
    }
    loaded = Counter(spec.id for spec in exploit_specs.values())
    missing = sorted(enabled - set(loaded))
    extra = sorted(set(loaded) - enabled)
    duplicates = sorted(spec_id for spec_id, count in loaded.items() if count > 1)
    duplicate_sources = len({spec.source for spec in exploit_specs.values()}) != len(exploit_specs)
    assert not (missing or extra or duplicates or duplicate_sources), (
        f"catalogue mismatch missing={missing} extra={extra} duplicates={duplicates} "
        f"duplicate_sources={duplicate_sources}"
    )


def test_probe_specs_keep_probe_contracts(exploit_specs: dict[str, ExploitSpec]) -> None:
    """Probe-only specs declare at least one probe indicator."""
    failures = [
        f"{spec.source}: probe_only without probe_indicators"
        for spec in exploit_specs.values()
        if spec.probe_only and not spec.probe_indicators
    ]
    assert not failures, "probe contract violations:\n" + "\n".join(failures)


def test_powershell_bodies_parse_with_pwsh(exploit_specs: dict[str, ExploitSpec]) -> None:
    """PowerShell command bodies parse with the installed pwsh parser."""
    bodies = [
        {"id": spec.id, "body": body}
        for spec in exploit_specs.values()
        for command, _timeout in _render_commands(spec)
        if (body := _powershell_body(command))
    ]
    if not bodies:
        pytest.skip("no PowerShell command bodies in the catalogue")
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("pwsh is not installed")
    completed = subprocess.run(
        [pwsh, "-NoProfile", "-NonInteractive", "-Command", _PWSH_PARSER_SCRIPT],
        input=json.dumps(bodies),
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_alpc_probe_build_line_is_well_formed(exploit_specs):
    """Regression: the PowerShell build probe must keep a valid [version] cast."""
    spec = exploit_specs["win_alpc_2026_privesc"]
    rendered = "\n".join(command for command, _timeout in _render_commands(spec))
    assert '$b=[version]("$($v.CurrentBuild).$($v.UBR)")' in rendered
    assert "$b=version" not in rendered
