"""Capability-proof operator commands.

Reads the ``capability`` blocks declared by lazyaddons, validates them
against the schema and the tests on disk, generates the capability matrix
and answers discovery queries for agents and operators.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import cmd2

from cli.commands._base import LazyOwnCommandSet, extract_flag
from utils import miscellaneous_category, print_error, print_msg, print_succ, print_warn

_USAGE = (
    "capabilities [matrix] | validate | show [--id ID] [--addon NAME] "
    "| discover [--permission P] [--platform OS] [--evidence E] [--scope FLAG] "
    "| export [--out PATH]"
)
_PREVIEW_LIMIT = 40


class CapabilitiesCommandSet(LazyOwnCommandSet):
    """Expose addon capability proofs and the generated matrix."""

    phase = "recon"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_capabilities(self, line):
        """Declare, validate and discover what each addon can actually do.

        Usage:
            capabilities
            capabilities validate
            capabilities show [--id ID] [--addon NAME]
            capabilities discover [--permission P] [--platform OS] [--evidence E] [--scope FLAG]
            capabilities export [--out PATH]

        Every lazyaddon may carry a ``capability`` block: id, permissions,
        platforms, dependencies, produced evidence, associated tests and
        scope restrictions. The matrix is generated from those contracts and
        checked against the repository, so agents can select tools by real
        capabilities instead of names.

        Args:
            line: Subcommand and its options.

        Returns:
            None.
        """
        try:
            args = shlex.split(line.strip()) if line.strip() else []
        except ValueError as exc:
            print_error(f"capabilities: {exc}")
            return
        action = args[0] if args else "matrix"
        rest = args[1:]
        handlers = {
            "matrix": self._matrix,
            "validate": self._validate,
            "show": self._show,
            "discover": self._discover,
            "export": self._export,
        }
        handler = handlers.get(action)
        if handler is None:
            print_error(f"unknown capabilities action: {action}")
            print_msg(_USAGE)
            return
        handler(rest)

    def _matrix(self, _args: list[str]) -> None:
        from modules import capability_manifest

        matrix = capability_manifest.build_matrix()
        print_msg(
            f"addons scanned: {matrix.get('addons_scanned', 0)}  "
            f"declared: {matrix.get('declared', 0)}  missing: {len(matrix.get('missing', []))}  "
            f"problems: {len(matrix.get('problems', []))}"
        )
        for entry in matrix.get("capabilities", [])[:_PREVIEW_LIMIT]:
            print_msg("  " + capability_manifest.render_matrix_line(entry))
        if len(matrix.get("capabilities", [])) > _PREVIEW_LIMIT:
            print_msg(f"  ... {len(matrix['capabilities']) - _PREVIEW_LIMIT} more (export for the full matrix)")

    def _validate(self, _args: list[str]) -> None:
        from modules import capability_manifest

        report = capability_manifest.validate()
        for error in report["errors"]:
            print_error(error)
        if report["ok"]:
            print_succ(
                f"all capability proofs valid ({report['declared']} declared, "
                f"{len(report['missing'])} addons without a proof)"
            )
        else:
            print_warn(f"{len(report['errors'])} capability problem(s)")

    def _show(self, args: list[str]) -> None:
        from modules import capability_manifest

        wanted_id = extract_flag(args, "--id") or ""
        wanted_addon = extract_flag(args, "--addon") or ""
        if not wanted_id and not wanted_addon:
            print_error("show requires --id ID or --addon NAME")
            return
        matrix = capability_manifest.build_matrix()
        rows = [
            entry
            for entry in matrix.get("capabilities", [])
            if (not wanted_id or entry.get("id") == wanted_id)
            and (not wanted_addon or entry.get("addon") == wanted_addon)
        ]
        if not rows:
            print_warn("no declared capability matches")
            return
        for entry in rows:
            print_msg(json.dumps(entry, indent=2, sort_keys=True))

    def _discover(self, args: list[str]) -> None:
        from modules import capability_manifest

        matrix = capability_manifest.build_matrix()
        rows = capability_manifest.discover(
            matrix,
            permission=extract_flag(args, "--permission") or "",
            platform=extract_flag(args, "--platform") or "",
            evidence=extract_flag(args, "--evidence") or "",
            scope=extract_flag(args, "--scope") or "",
        )
        if not rows:
            print_warn("no capability matches the constraints")
            return
        for entry in rows:
            print_msg(capability_manifest.render_matrix_line(entry))
        print_succ(f"{len(rows)} matching capability(ies)")

    def _export(self, args: list[str]) -> None:
        from modules import capability_manifest

        out = extract_flag(args, "--out") or ""
        path = capability_manifest.export_matrix(Path(out) if out else None)
        print_succ(f"capability matrix written to {path}")
