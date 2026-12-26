"""Explicit audited registration of manually executed scan artifacts."""

from __future__ import annotations

import shlex

import cmd2

from cli.commands._base import LazyOwnCommandSet
from utils import print_error, print_msg, recon_category


def register_manual(
    line: str,
    *,
    sessions_dir: str | None = None,
) -> dict:
    """Parse one ``lazy_scan`` line and record the manual execution.

    Supported forms::

        lazy_scan register <artifact> [artifact...] [--target T] [--note N]
        lazy_scan --trust-manual <artifact> [--note N]

    Args:
        line: Shell command arguments.
        sessions_dir: Optional sessions directory override.

    Returns:
        ``{"ok", "execution_id", "artifacts", "detail"}``.
    """
    from modules import execution_integrity

    try:
        tokens = shlex.split(str(line or "").strip())
    except ValueError as exc:
        return {"ok": False, "execution_id": "", "artifacts": [], "detail": f"parse error: {exc}"}
    if not tokens:
        return {"ok": False, "execution_id": "", "artifacts": [], "detail": "usage: lazy_scan register <artifact>"}
    action = tokens[0].lower()
    trust_manual = False
    if action == "register":
        tokens = tokens[1:]
    elif action == "--trust-manual":
        trust_manual = True
        tokens = tokens[1:]
    elif action in ("help", "-h", "--help"):
        return {"ok": False, "execution_id": "", "artifacts": [], "detail": "usage: lazy_scan register <artifact>"}
    else:
        return {"ok": False, "execution_id": "", "artifacts": [], "detail": f"unknown action: {tokens[0]}"}
    artifacts: list[str] = []
    target = ""
    note = ""
    command = ""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in ("--target", "--note", "--command", "--tool") and index + 1 < len(tokens):
            value = tokens[index + 1]
            if token == "--target":
                target = value
            elif token == "--note":
                note = value
            elif token == "--command":
                command = value
            index += 2
            continue
        if token == "--trust-manual":
            trust_manual = True
            index += 1
            continue
        if token.startswith("--"):
            index += 1
            continue
        artifacts.append(token)
        index += 1
    if not artifacts:
        return {"ok": False, "execution_id": "", "artifacts": [], "detail": "no artifact supplied"}
    if trust_manual and not note:
        note = "operator attested manual execution (--trust-manual)"
    record = execution_integrity.record_manual_execution(
        artifacts,
        command=command or f"manual execution of {', '.join(artifacts[:3])}",
        target=target,
        note=note or "operator attested manual execution",
        sessions_dir=sessions_dir,
    )
    if record is None:
        return {
            "ok": False,
            "execution_id": "",
            "artifacts": artifacts,
            "detail": "artifact rejected (must exist inside sessions/ and be readable)",
        }
    return {
        "ok": True,
        "execution_id": str(record.get("id", "")),
        "artifacts": [str(item.get("path", "")) for item in record.get("artifacts") or []],
        "detail": "manual execution recorded in the provenance ledger",
    }


class LazyScanCommandSet(LazyOwnCommandSet):
    """Register manually executed scan artifacts without disabling provenance."""

    phase = "recon"
    category = recon_category

    @cmd2.with_category(recon_category)
    def do_lazy_scan(self, line):
        """Register a manually executed scan artifact in the provenance ledger.

        Use this instead of disabling ``LAZYOWN_FACT_PROVENANCE`` when you ran
        an external scan by hand and want its output admitted as fact evidence.

        Usage:
            lazy_scan register <artifact> [--target T] [--note TEXT]
            lazy_scan --trust-manual <artifact> [--note TEXT]
        """
        result = register_manual(line)
        if result.get("ok"):
            print_msg(
                f"manual execution #{result.get('execution_id')} registered for "
                f"{', '.join(result.get('artifacts') or []) or 'artifact'}"
            )
            return
        print_error(str(result.get("detail", "registration failed")))
