"""Base class for phase-scoped ``CommandSet`` modules.

``LazyOwnCommandSet`` extends :class:`cmd2.CommandSet` with the affordances
that the legacy ``do_*`` methods rely on when they are lifted out of
``LazyOwnShell`` and into per-phase modules under ``cli/commands/``.

Two design constraints shape this base class:

1. The migrated methods must execute verbatim. They reference shell
   attributes such as ``self.params``, ``self.scripts``, ``self.c2_url``
   and instance helpers like ``self.run_script``. Rewriting hundreds of
   call sites is unsafe; instead this base forwards unknown attribute
   reads to the bound shell once ``cmd2`` injects it through
   ``register_command_set``.

2. Forwarding must remain inert before registration. Tests instantiate
   sets directly to assert structure (method presence, decorators); those
   instances have no parent shell, so unknown attribute access must raise
   :class:`AttributeError` exactly as a plain class would.
"""

from __future__ import annotations

from typing import Any

from cmd2 import CommandSet
from cmd2.exceptions import CommandSetRegistrationError

from core.validators import require_lhost, require_lport, require_rhost, require_rport

SHELL_INJECTION_ATTRIBUTE = "_cmd"

_FORWARDED_WRITES = frozenset({"custom_prompt", "prompt"})


def extract_flag(args: list[str], flag: str) -> str | None:
    """Extract ``--flag <value>`` pair shared by CommandSets.

    Args:
        args: Tokenised argument list.
        flag: Flag name to locate.

    Returns:
        Value following flag, else None.
    """
    try:
        idx = args.index(flag)
        return args[idx + 1]
    except (ValueError, IndexError):
        return None


def consume_option(args: list[str], flag: str) -> str | None:
    """Remove one ``--flag value`` pair from tokenised arguments.

    A trailing flag without a value is removed and yields an empty string so
    callers can distinguish it from an absent flag.

    Args:
        args: Tokenised argument list, mutated in place.
        flag: Flag name with or without leading dashes.

    Returns:
        The value following the flag, an empty string for a trailing flag, or
        None when the flag is absent.
    """
    marker = flag if flag.startswith("-") else f"--{flag}"
    try:
        index = args.index(marker)
    except ValueError:
        return None
    if index + 1 < len(args):
        value = args[index + 1]
        del args[index : index + 2]
        return value
    args.pop(index)
    return ""


def consume_bool_flag(args: list[str], flag: str) -> bool:
    """Remove one boolean flag from tokenised arguments.

    Args:
        args: Tokenised argument list, mutated in place.
        flag: Flag name with or without leading dashes.

    Returns:
        True when the flag was present.
    """
    marker = flag if flag.startswith("-") else f"--{flag}"
    if marker in args:
        args.remove(marker)
        return True
    return False


class LazyOwnCommandSet(CommandSet):
    """Base class for every phase ``CommandSet`` defined under ``cli.commands``.

    Attributes:
        phase: Kill-chain phase identifier (``recon``, ``enum``, ...). Used
            by tooling such as ``lazyown_phase_guide`` and the autonomous
            daemon to filter commands by phase.
        category: cmd2 help category label. Defaults to a Title-Case form
            of ``phase`` when not set explicitly.
    """

    phase: str = ""
    category: str = ""

    def _resolve_shell(self) -> Any:
        """Return the bound parent shell, or ``None`` before registration.

        ``cmd2`` stores the parent shell in a name-mangled private attribute
        and exposes it through the :attr:`cmd2.CommandSet._cmd` property, which
        raises :class:`CommandSetRegistrationError` until the set is
        registered. This helper centralises that access so the migrated
        ``do_*`` methods can forward attribute reads without leaking the cmd2
        registration exception or depending on cmd2 internals.

        Returns:
            The parent ``LazyOwnShell`` instance once the set is registered,
            otherwise ``None``.
        """
        try:
            shell = self._cmd
        except CommandSetRegistrationError:
            return None
        return shell if shell is not self else None

    @property
    def headless(self) -> bool:
        """Return True when no operator can answer a prompt.

        Autonomous loop runs and non-TTY sessions (piped input, ``-c``)
        are headless: commands must take every parameter from their
        command line or defaults instead of blocking on a prompt.
        """
        import sys as _sys

        from core.autonomous import is_autonomous

        return is_autonomous() or not _sys.stdin.isatty()

    def _print_external_labs(self) -> None:
        """Show labs configured through orchestrator install paths."""
        from modules import external_labs
        from utils import print_msg, print_warn

        try:
            lines = external_labs.render()
        except Exception as exc:
            print_warn(f"External lab probe failed: {exc}")
            return
        if not lines:
            return
        print_msg("\nExternal labs (lazy_orchestrator install paths):\n")
        for line in lines:
            print_msg(line)
        print_msg("")

    def ask(self, label: str, default: str = "") -> str:
        """Prompt the operator once, honouring headless execution.

        Interactive sessions receive the raw ``label`` on stdin exactly like
        the legacy ``input()`` calls they replace. Non-interactive sessions
        (piped input, autonomous loops, ``-c`` execution) never block: the
        ``default`` is returned immediately, so migrated commands degrade to
        their canonical behaviour instead of hanging the loop.

        Args:
            label: Prompt text shown to the interactive operator.
            default: Value returned when headless or when the operator
                submits an empty line.

        Returns:
            The operator's stripped answer, or ``default``.
        """
        import sys as _sys

        if not _sys.stdin.isatty():
            return default
        try:
            value = input(label).strip()
        except (EOFError, KeyboardInterrupt):
            return default
        return value if value else default

    @property
    def params(self) -> dict[str, Any]:
        """Return the live ``params`` dict owned by the parent shell.

        Returns:
            The same dict object that ``LazyOwnShell.params`` exposes when
            the set is registered, or an empty dict when it is not.
        """
        shell = self._resolve_shell()
        return getattr(shell, "params", {}) if shell is not None else {}

    @property
    def payload(self) -> Any:
        """Return the parent shell's ``Config`` wrapper when available.

        Returns:
            ``LazyOwnShell.config`` when the shell publishes it, otherwise
            ``LazyOwnShell.params`` so callers always receive a mapping-
            like object. Falls back to an empty dict before registration.
        """
        shell = self._resolve_shell()
        if shell is None:
            return {}
        return getattr(shell, "config", None) or getattr(shell, "params", {})

    def __getattr__(self, name: str) -> Any:
        """Forward unknown attribute access to the bound shell or utils.

        ``cmd2`` binds the parent shell to ``self._cmd`` when the
        ``CommandSet`` is registered. Migrated methods reference shell
        state directly (``self.run_script``, ``self.c2_url``, ...) so this
        forwarder lets them execute unmodified once they are wired in.

        Migrated ``do_*`` methods also call single-underscore shell helpers
        that stayed on ``LazyOwnShell`` (``self._scope_save``,
        ``self._load_adversaries``, ``self._payload_factory``, ...). Those
        are forwarded to the bound shell as well; only dunder names and
        ``complete_*`` completion probes are refused outright, because
        forwarding them would leak Python/cmd2 machinery. Private names are
        never resolved from ``utils`` — a private helper only ever lives on
        the shell.

        When a public name is not on the shell, the forwarder falls back to
        the ``utils`` module namespace, giving migrated CommandSets access
        to every re-exported symbol (``os``, ``json``, ``glob``,
        ``getprompt``, category constants, etc.) without per-file import
        boilerplate.

        Args:
            name: Attribute name requested by the caller.

        Returns:
            The attribute value resolved on the bound shell or utils.

        Raises:
            AttributeError: When ``name`` is a dunder or ``complete_*``
                probe, when the shell is not yet bound (inert before
                registration), or when neither the shell nor ``utils``
                expose a public ``name``.
        """
        if name.startswith("__") or name.startswith("complete_"):
            raise AttributeError(name)
        shell = self._resolve_shell()
        if shell is not None:
            try:
                return getattr(shell, name)
            except AttributeError:
                pass
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            import utils as _utils

            return getattr(_utils, name)
        except AttributeError:
            raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        """Forward prompt attribute writes to the bound shell.

        The migrated ``do_*`` methods were written against ``LazyOwnShell``
        and assign ``self.custom_prompt`` / ``self.prompt`` expecting the
        shell to hold them. Without forwarding, those writes landed on the
        CommandSet and the Neon Box prompt never refreshed after ``assign``.
        Only the two prompt names are forwarded; every other attribute stays
        on the CommandSet so cmd2 internals remain untouched.

        Args:
            name: Attribute name being set.
            value: Attribute value.
        """
        if name in _FORWARDED_WRITES:
            shell = self._resolve_shell()
            if shell is not None:
                setattr(shell, name, value)
                return
        super().__setattr__(name, value)


__all__ = [
    "LazyOwnCommandSet",
    "SHELL_INJECTION_ATTRIBUTE",
    "consume_bool_flag",
    "consume_option",
    "extract_flag",
    "require_lhost",
    "require_lport",
    "require_rhost",
    "require_rport",
]
