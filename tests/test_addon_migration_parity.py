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
]

GOLDEN_CASES: list[GoldenCase] = [
    GoldenCase(
        addon="sshkey",
        params={},
        cli_args={},
        expected="ssh-keygen -t rsa -b 4096 -f sessions/id_rsa -N ''",
    ),
    GoldenCase(
        addon="sqli_headless",
        params={
            "url": "http://target/page.php?id=1",
            "db": "dbname",
            "table": "users",
            "col": "username,password",
        },
        cli_args={},
        expected=(
            "python3 modules/lazysqli.py --url http://target/page.php?id=1 "
            "--db dbname --table users --col username,password"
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
    rendered = render_command(template, case.params, case.cli_args).strip()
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


@pytest.mark.parametrize(
    "migrated", MIGRATED_COMMANDS, ids=lambda migrated: migrated.addon
)
def test_addon_present_with_required_keys(migrated: MigratedCommand) -> None:
    """Each migrated addon exists and carries the keys the loader needs."""
    addon = _load_addon(migrated.addon)
    assert addon.get("name") == migrated.addon
    assert addon.get("enabled") is True
    assert addon.get("category"), "migrated addon must keep its category"
    assert addon.get("tool", {}).get("execute_command"), "needs execute_command"


@pytest.mark.parametrize(
    "migrated", MIGRATED_COMMANDS, ids=lambda migrated: migrated.addon
)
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
            f"do_{migrated.origin_command} missing; a dual-surface command "
            "must keep its interactive method"
        )
        assert migrated.addon != migrated.origin_command, (
            "headless addon must use a distinct name to avoid trigger-only "
            "registration against the surviving built-in"
        )
    else:
        raise AssertionError(f"unknown migration mode: {migrated.mode}")
