"""Prompt-pack commands: reversible, marker-delimited memory injections.

Thin CLI over :mod:`modules.lazy_promptpacks` (the single implementation
shared with the C2 blueprint). Every mutation is idempotent and the
original file is backed up once for exact-byte restore.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import cmd2

from cli.commands._base import LazyOwnCommandSet
from utils import miscellaneous_category, print_error, print_msg, print_warn

_USAGE = (
    "Usage: lazypack status | list <target> | apply <target> <pack-file> [name] | "
    "remove <target> <name> | verify <target> <name> | restore <target>"
)


def _manager():
    from modules.lazy_promptpacks import default_manager

    return default_manager()


class PromptPackCommandSet(LazyOwnCommandSet):
    """Manage reversible prompt packs in AI-client memory files."""

    phase = "misc"
    category = "12. Miscellaneous"

    @cmd2.with_category(miscellaneous_category)
    def do_lazypack(self, line):
        """Manage reversible prompt packs (AGENTS.md/CLAUDE.md memory blocks).

        Usage:
            lazypack status
            lazypack list <target>
            lazypack apply <target> <pack-file> [name]
            lazypack remove <target> <name>
            lazypack verify <target> <name>
            lazypack restore <target>

        Packs are wrapped in LAZYOWN-PACK:BEGIN/END markers, so re-applying
        replaces instead of stacking, and `restore` returns the exact
        original bytes from the one-time backup (<target>.lazyown.bak).
        """
        args = shlex.split(line.strip())
        if not args:
            print_error(_USAGE)
            return
        action, rest = args[0], args[1:]
        mgr = _manager()
        try:
            if action == "status":
                rows = mgr.status()
                if not rows:
                    print_msg("No managed targets yet (lazypack apply <target> <pack-file>).")
                    return
                for row in rows:
                    blocks = ", ".join(row["blocks"]) or "-"
                    legacy = ", ".join(row["legacy"]) or "-"
                    print_msg(f"{row['target']}  blocks=[{blocks}] backup={row['backup'] or '-'} legacy=[{legacy}]")
                return
            if action == "list":
                if not rest:
                    print_error(_USAGE)
                    return
                target = Path(rest[0]).expanduser()
                if not target.exists():
                    print_error(f"target not found: {target}")
                    return
                from modules.lazy_promptpacks import block_names

                names = block_names(target.read_text(encoding="utf-8", errors="replace"))
                print_msg(", ".join(names) if names else "no pack blocks")
                return
            if action == "apply":
                if len(rest) < 2:
                    print_error(_USAGE)
                    return
                target, pack_file = Path(rest[0]).expanduser(), Path(rest[1]).expanduser()
                if not pack_file.is_file():
                    print_error(f"pack file not found: {pack_file}")
                    return
                name = rest[2] if len(rest) > 2 else pack_file.stem
                result = mgr.apply(target, name, pack_file.read_text(encoding="utf-8", errors="replace"))
                print_msg(
                    f"{result['action']} {result['name']} -> {result['target']} "
                    f"(verified={result['verified']}, backup={result['backup'] or '-'})"
                )
                return
            if action == "remove":
                if len(rest) < 2:
                    print_error(_USAGE)
                    return
                removed = mgr.remove(Path(rest[0]).expanduser(), rest[1])
                print_msg("removed" if removed else "nothing removed")
                return
            if action == "verify":
                if len(rest) < 2:
                    print_error(_USAGE)
                    return
                ok = mgr.verify(Path(rest[0]).expanduser(), rest[1])
                (print_msg if ok else print_warn)(f"{rest[1]}: {'verified' if ok else 'MISSING or malformed'}")
                return
            if action == "restore":
                if not rest:
                    print_error(_USAGE)
                    return
                result = mgr.restore(Path(rest[0]).expanduser())
                print_msg(f"restored {result['target']}" if result["restored"] else "no backup to restore")
                return
        except ValueError as exc:
            print_error(str(exc))
            return
        print_error(_USAGE)
