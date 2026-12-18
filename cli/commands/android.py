"""Android Debug Bridge commands.

The adb client surface lives in :mod:`modules.adb_surface`: this command
set only parses the operator line, resolves ``adb_endpoint`` /
``adb_serial`` from ``payload.json`` and runs adb as an argv list through
the hardened subprocess helper (never a shell string).
"""

from __future__ import annotations

import shlex

import cmd2

from cli.commands._base import LazyOwnCommandSet
from modules.adb_surface import adb_argv, client_env
from utils import miscellaneous_category, print_error, print_msg

ADB_TIMEOUT_SEC = 120
ACTIONS = ("devices", "shell", "pull", "push", "install", "forward", "disconnect", "connect")


class AndroidCommandSet(LazyOwnCommandSet):
    """Drive an Android device or emulator through the adb client."""

    phase = "android"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_adb(self, line: str) -> None:
        """Android Debug Bridge client.

        Usage:
            adb devices
            adb connect <ip:port> | disconnect [ip:port]
            adb shell <command...>
            adb pull <remote> [local]
            adb push <local> <remote>
            adb install <apk>
            adb forward <local> <remote>

        The server endpoint and device serial come from ``adb_endpoint``
        and ``adb_serial`` in payload.json (or ADB_SERVER_SOCKET /
        ANDROID_SERIAL in the environment). Shell commands run as an argv
        list with a bounded timeout.
        """
        from core.hardening import safe_subprocess_run

        args = shlex.split(line) if line.strip() else []
        if not args or args[0] not in ACTIONS:
            print_error(f"Usage: adb <{'|'.join(ACTIONS)}> ...")
            return
        action, rest = args[0], args[1:]
        endpoint = str(self.params.get("adb_endpoint", "") or "")
        serial = str(self.params.get("adb_serial", "") or "")
        if action == "connect" and rest and not endpoint:
            endpoint = rest[0]
        try:
            argv = adb_argv(action, *rest, serial=serial)
            env = client_env(endpoint, serial)
        except ValueError as exc:
            print_error(str(exc))
            return
        if action == "shell" and not rest:
            print_error("Usage: adb shell <command...>")
            return
        print_msg(f"[*] $ {' '.join(shlex.quote(token) for token in argv)}")
        try:
            completed = safe_subprocess_run(
                argv,
                timeout=ADB_TIMEOUT_SEC,
                reason="android adb client",
                extra_env=env or None,
            )
        except (OSError, ValueError) as exc:
            print_error(f"adb unavailable: {exc}")
            return
        except Exception as exc:
            print_error(f"adb timed out or failed: {exc}")
            return
        output = (completed.stdout or "") + (completed.stderr or "")
        print_msg(output.strip() or f"[*] adb exited {completed.returncode}")


__all__ = ["AndroidCommandSet"]
