"""No-regression contract for the ``do_* -> lazyaddons`` migration.

Every command moved from a ``cli/commands`` ``do_*`` method into a
``lazyaddons/*.yaml`` addon registers one golden case here. A golden case
pins the exact shell line the addon renders for a representative invocation
against the line the original ``do_*`` produced for the same inputs, so a
later edit to the YAML that silently changes behaviour fails the suite.

The suite also enforces the structural migration invariants:

- A fully converted command (``mode == "replace"``) has its addon YAML in
  place and no surviving ``do_<name>`` anywhere under ``cli/commands``.
- A dual-surface command (``mode == "headless"``) keeps the interactive
  ``do_<name>`` and adds a distinctly named headless addon.

Golden cases and the migration manifest start empty and grow one entry per
converted command as each migration batch lands.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml

from core.addon_args import render_command

REPO_ROOT = Path(__file__).resolve().parent.parent
ADDONS_DIR = REPO_ROOT / "lazyaddons"
COMMANDS_DIR = REPO_ROOT / "cli" / "commands"

MODE_REPLACE = "replace"
MODE_HEADLESS = "headless"


@dataclass(frozen=True)
class MigratedCommand:
    """One migrated command and how its original ``do_*`` was treated."""

    addon: str
    origin_command: str
    mode: str


@dataclass(frozen=True)
class GoldenCase:
    """One rendered-command assertion for a migrated addon."""

    addon: str
    params: dict[str, str]
    cli_args: dict[str, str]
    expected: str
    free_args: list[str] = field(default_factory=list)


MIGRATED_COMMANDS: list[MigratedCommand] = [
    MigratedCommand(addon="sshkey", origin_command="sshkey", mode=MODE_REPLACE),
    MigratedCommand(addon="sqli_headless", origin_command="sqli", mode=MODE_HEADLESS),
    MigratedCommand(addon="lazypwn", origin_command="lazypwn", mode=MODE_REPLACE),
    MigratedCommand(addon="mimikatzpy", origin_command="mimikatzpy", mode=MODE_REPLACE),
    MigratedCommand(addon="scavenger", origin_command="scavenger", mode=MODE_REPLACE),
    MigratedCommand(addon="follina", origin_command="follina", mode=MODE_REPLACE),
    MigratedCommand(addon="create_session_json", origin_command="create_session_json", mode=MODE_REPLACE),
    MigratedCommand(addon="ssh_headless", origin_command="ssh", mode=MODE_HEADLESS),
    MigratedCommand(addon="nc_headless", origin_command="nc", mode=MODE_HEADLESS),
    MigratedCommand(addon="nc_connect", origin_command="nc", mode=MODE_HEADLESS),
    MigratedCommand(addon="chisel_headless", origin_command="chisel", mode=MODE_HEADLESS),
    MigratedCommand(addon="chisel_client", origin_command="chisel", mode=MODE_HEADLESS),
    MigratedCommand(addon="ligolo_proxy_headless", origin_command="ligolo", mode=MODE_HEADLESS),
    MigratedCommand(addon="ligolo_agent_headless", origin_command="ligolo", mode=MODE_HEADLESS),
    MigratedCommand(addon="getadusers_headless", origin_command="getadusers", mode=MODE_HEADLESS),
    MigratedCommand(addon="evilwinrm_headless", origin_command="evilwinrm", mode=MODE_HEADLESS),
    MigratedCommand(addon="psexec_py_headless", origin_command="psexec_py", mode=MODE_HEADLESS),
    MigratedCommand(addon="adgetpass_headless", origin_command="adgetpass", mode=MODE_HEADLESS),
    MigratedCommand(addon="ad_ldap_enum_headless", origin_command="ad_ldap_enum", mode=MODE_HEADLESS),
    MigratedCommand(addon="cme_headless", origin_command="cme", mode=MODE_HEADLESS),
    MigratedCommand(addon="ldapsearch_headless", origin_command="ldapsearch", mode=MODE_HEADLESS),
]

GOLDEN_CASES: list[GoldenCase] = [
    GoldenCase(
        addon="sshkey",
        params={},
        cli_args={},
        expected="ssh-keygen -t rsa -b 4096 -f sessions/id_rsa -N ''",
    ),
    GoldenCase(addon="lazypwn", params={}, cli_args={}, expected="python3 modules/legacy/lazypwn.py"),
    GoldenCase(addon="mimikatzpy", params={}, cli_args={}, expected="python3 modules/mimikatz.py"),
    GoldenCase(addon="scavenger", params={}, cli_args={}, expected="python3 modules/scavenger.py"),
    GoldenCase(addon="follina", params={}, cli_args={}, expected="python3 modules/follina.py"),
    GoldenCase(addon="create_session_json", params={}, cli_args={}, expected="python3 modules/session_state.py"),
    GoldenCase(
        addon="ssh_headless",
        params={"rhost": "10.0.0.5"},
        cli_args={"arg1": "root", "arg2": "22"},
        expected=(
            "ssh -o HostKeyAlgorithms=+ssh-rsa,ssh-dss -o PubkeyAcceptedAlgorithms=+ssh-rsa,ssh-dss "
            "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null root@10.0.0.5 -p 22"
        ),
    ),
    GoldenCase(addon="nc_headless", params={"lport": "4444"}, cli_args={}, expected="nc -lvnp 4444"),
    GoldenCase(
        addon="nc_connect",
        params={"rhost": "10.0.0.5", "rport": "445"},
        cli_args={},
        expected="nc -vn 10.0.0.5 445",
    ),
    GoldenCase(
        addon="chisel_headless", params={"lport": "1080"}, cli_args={}, expected="chisel server -p 1080 --socks5"
    ),
    GoldenCase(
        addon="chisel_client",
        params={"lhost": "10.0.0.1", "lport": "1080"},
        cli_args={},
        expected="chisel client 10.0.0.1:1080 socks",
    ),
    GoldenCase(addon="ligolo_proxy_headless", params={}, cli_args={}, expected="ligolo-proxy -selfcert"),
    GoldenCase(
        addon="ligolo_agent_headless",
        params={"lhost": "10.0.0.1"},
        cli_args={},
        expected="ligolo-agent -connect 10.0.0.1:11601 -ignore-cert",
    ),
    GoldenCase(
        addon="sqli_headless",
        params={"url": "http://target/page.php?id=1"},
        cli_args={"arg1": "dbname", "arg2": "users", "arg3": "username,password"},
        expected=(
            "python3 modules/lazysqli.py --url 'http://target/page.php?id=1' "
            "--db dbname --table users --col username,password"
        ),
    ),
    GoldenCase(
        addon="getadusers_headless",
        params={
            "rhost": "10.0.0.10",
            "domain": "redlab.local",
            "username": "Administrator",
            "password": "DomainAdminPassword.",
        },
        cli_args={},
        expected="impacket-GetADUsers redlab.local/Administrator:DomainAdminPassword. -dc-ip 10.0.0.10 -all",
    ),
    GoldenCase(
        addon="evilwinrm_headless",
        params={
            "rhost": "10.0.0.20",
            "username": "Administrator",
            "password": "DomainAdminPassword.",
        },
        cli_args={"arg1": "whoami"},
        expected=("printf '%s\\nexit\\n' whoami | evil-winrm -i 10.0.0.20 -u Administrator -p DomainAdminPassword. -n"),
    ),
    GoldenCase(
        addon="psexec_py_headless",
        params={
            "rhost": "10.0.0.20",
            "domain": "redlab.local",
            "username": "Administrator",
            "password": "DomainAdminPassword.",
        },
        cli_args={"arg1": "cmd.exe /c whoami"},
        expected=("impacket-psexec redlab.local/Administrator:DomainAdminPassword.@10.0.0.20 'cmd.exe /c whoami'"),
    ),
    GoldenCase(
        addon="adgetpass_headless",
        params={"subdomain": "dc01"},
        cli_args={
            "arg1": "ADSync",
            "arg2": "1",
            "arg3": "11111111-2222-3333-4444-555555555555",
            "arg4": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        },
        expected=(
            "python3 -m modules.adconnect --server dc01 --database ADSync --keyset-id 1 "
            "--instance-id 11111111-2222-3333-4444-555555555555 "
            "--entropy aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee --output sessions/adconnect.ps1"
        ),
    ),
    GoldenCase(
        addon="ad_ldap_enum_headless",
        params={
            "rhost": "10.0.0.10",
            "domain": "redlab.local",
            "username": "Administrator",
            "password": "DomainAdminPassword.",
        },
        cli_args={},
        expected=(
            "python3 external/.exploit/ad_ldap_enum/ad-ldap-enum.py "
            "redlab.local/Administrator:DomainAdminPassword.@10.0.0.10 -o sessions/ad-ldap-enum_"
        ),
    ),
    GoldenCase(
        addon="cme_headless",
        params={
            "rhost": "10.0.0.20",
            "domain": "redlab.local",
            "username": "Administrator",
            "password": "DomainAdminPassword.",
        },
        cli_args={"arg1": "--shares"},
        expected=("nxc smb 10.0.0.20 -d redlab.local -u Administrator -p DomainAdminPassword. --shares"),
    ),
    GoldenCase(
        addon="ldapsearch_headless",
        params={
            "rhost": "10.0.0.10",
            "domain": "redlab.local",
            "username": "Administrator",
            "password": "DomainAdminPassword.",
        },
        cli_args={},
        expected=(
            "ldapsearch -x -LLL -H ldap://10.0.0.10 -D Administrator@redlab.local "
            "-w DomainAdminPassword. -b \"$(printf '%s' redlab.local | "
            "sed 's/\\./,dc=/g; s/^/dc=/')"
            "\" -s sub '(objectClass=user)' "
            "sAMAccountName > sessions/ldapsearch_10.0.0.10.txt"
        ),
    ),
]


def _load_addon(name: str) -> dict:
    """Return the parsed addon mapping for ``lazyaddons/<name>.yaml``."""
    path = ADDONS_DIR / f"{name}.yaml"
    assert path.exists(), f"addon not found: {path}"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _render(case: GoldenCase) -> str:
    """Render the addon ``execute_command`` the way the loader would."""
    addon = _load_addon(case.addon)
    template = addon["tool"]["execute_command"]
    rendered = render_command(
        template,
        case.params,
        case.cli_args,
        quote_classic=bool(addon.get("quote_classic", False)),
    ).strip()
    if case.free_args:
        rendered = f"{rendered} {' '.join(case.free_args)}"
    return rendered


def _surviving_do_methods(command: str) -> list[str]:
    """Return the command modules that still define ``do_<command>``."""
    pattern = re.compile(rf"^\s*def do_{re.escape(command)}\(", re.MULTILINE)
    hits: list[str] = []
    for path in COMMANDS_DIR.glob("*.py"):
        if pattern.search(path.read_text(encoding="utf-8", errors="ignore")):
            hits.append(path.name)
    return hits


@pytest.mark.parametrize("case", GOLDEN_CASES, ids=lambda case: case.addon)
def test_rendered_command_matches_original(case: GoldenCase) -> None:
    """The addon renders exactly the shell line the original command built."""
    assert _render(case) == case.expected


@pytest.mark.parametrize("migrated", MIGRATED_COMMANDS, ids=lambda migrated: migrated.addon)
def test_addon_present_with_required_keys(migrated: MigratedCommand) -> None:
    """Each migrated addon exists and carries the keys the loader needs."""
    addon = _load_addon(migrated.addon)
    assert addon.get("name") == migrated.addon
    assert addon.get("enabled") is True
    assert addon.get("category"), "migrated addon must keep its category"
    assert addon.get("tool", {}).get("execute_command"), "needs execute_command"


@pytest.mark.parametrize("migrated", MIGRATED_COMMANDS, ids=lambda migrated: migrated.addon)
def test_migration_mode_invariant(migrated: MigratedCommand) -> None:
    """Replaced commands drop their ``do_*``; headless ones keep it."""
    survivors = _surviving_do_methods(migrated.origin_command)
    if migrated.mode == MODE_REPLACE:
        assert not survivors, (
            f"do_{migrated.origin_command} still defined in {survivors}; "
            "a replaced command must no longer have a Python method"
        )
    elif migrated.mode == MODE_HEADLESS:
        assert survivors, (
            f"do_{migrated.origin_command} missing; a dual-surface command must keep its interactive method"
        )
        assert migrated.addon != migrated.origin_command, (
            "headless addon must use a distinct name to avoid trigger-only registration against the surviving built-in"
        )
    else:
        raise AssertionError(f"unknown migration mode: {migrated.mode}")


AUDIT_MODULE_PATH = REPO_ROOT / "scripts" / "addon_migration_audit.py"

SAMPLE_LOSSLESS = """
class DemoCommandSet:
    def do_single(self, line):
        self.cmd("tool --target 10.0.0.1")

    def do_two_runners(self, line):
        self.cmd("first")
        self.cmd("second")

    def do_with_guard(self, line):
        rhost = self.params["rhost"]
        if check_rhost(rhost):
            self.cmd(f"tool {rhost}")

    def do_with_print(self, line):
        print_msg("starting")
        self.cmd("tool")

    def do_uses_line(self, line):
        self.cmd(f"tool {line}")
"""


def _load_audit_module():
    """Import ``scripts/addon_migration_audit.py`` as a module for contract tests."""
    import importlib.util
    import sys

    name = "addon_migration_audit"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, AUDIT_MODULE_PATH)
    assert spec and spec.loader, f"cannot load {AUDIT_MODULE_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_audit_lossless_requires_a_single_bare_shellout(tmp_path: Path) -> None:
    """Given commands with guards, branches, prints, extra runners or raw line use,
    When the migration audit classifies them,
    Then only the one-statement single shell-out is marked lossless."""
    audit = _load_audit_module()
    source = tmp_path / "demo.py"
    source.write_text(SAMPLE_LOSSLESS, encoding="utf-8")
    records = {record.command: record for record in audit.audit_module(source, {})}
    assert records["single"].lossless_replace is True
    for command in ("two_runners", "with_guard", "with_print", "uses_line"):
        assert records[command].lossless_replace is False, command
