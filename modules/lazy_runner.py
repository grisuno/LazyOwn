"""Single execution path for ``lazy_loop`` and ``auto_loop``.

Both commands are the same engine by contract; this module owns the one
runner so their behavior cannot drift again. Command sets only parse
arguments into a :class:`LoopRunConfig` — everything operational lives
here: terminal safety, autonomous prompt suppression, live worker
streaming, the Rich milestone panel, cancellation and the final
summary.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import io
import json
import os
import queue
import re
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from core.autonomous import autonomous_mode
from core.terminal_guard import TerminalGuard
from modules.loop.launch import (
    BUDGET_KEYS as _BUDGET_KEYS_SPEC,
)
from modules.loop.launch import (
    BUDGET_TO_ENGINE as _BUDGET_TO_ENGINE,
)
from modules.loop.launch import (
    ENGAGEMENT_MODES,
    parse_launch_args,
    render_option_tokens,
)
from modules.loop_limits import DEFAULT_ROUNDS, DEFAULT_WORKERS, MAX_ROUNDS, MAX_WORKERS
from utils import print_error, print_msg, print_warn

SESSIONS_DIR = "sessions"
HEARTBEAT_SEC = 15.0
DEFAULT_VERB_TIMEOUT_SEC = 300.0
POLL_SEC = 0.5
WORKER_JOIN_SEC = 5.0
TRANSCRIPT_DRAIN_CAP = 500
STALL_WARN_SEC = 45.0
STALL_DUMP_SEC = 120.0
DEFAULT_TARGET_CONCURRENCY = 3
_MAX_BATCH_TARGETS = 16
AUTO_PWN_MIN_TIMEOUT_SEC = 900.0
AUTONOMOUS_ENV = "LAZYOWN_AUTONOMOUS"
LOOP_WORKSPACE_ENV = "LAZYOWN_LOOP_WORKSPACE"
LOOP_RESULT_FILENAME = "result.json"
SUCCESS_LOOP_STATUSES = ("done", "pentest_proven")
EXIT_LOOP_ERROR = 1
EXIT_LOOP_QUEUED = 3
EXIT_LOOP_TIMEOUT = 4
C2_AUTOSTART_FLAG = "loop_c2_autostart"
C2_AUTOSTART_TIMEOUT_FLAG = "c2_autostart_timeout"
C2_AUTOSTART_TIMEOUT_S = 45.0
C2_AUTOSTART_POLL_S = 1.0
C2_AUTOSTART_LOGFILE = "c2_autostart.log"
C2_PORT_FALLBACK = 4444
C2_PROBE_TIMEOUT_SEC = 2.0
C2_RESTART_GRACE_S = 10.0
C2_HEALTH_MARKERS = ('"status"', '"checks"', '"daemon"')
_C2_WILDCARD_HOSTS = ("", "0.0.0.0", "::", "*", "::/0")
_c2_autostart_lock = threading.Lock()


class ThreadStdoutRouter(io.TextIOBase):
    """stdout proxy: main thread keeps the real stream, workers spool.

    A plain ``redirect_stdout`` is process-global: a cancelled
    orchestrator thread that outlives the command keeps ``sys.stdout``
    pointed at an abandoned queue, leaving the shell apparently hung.
    This router only captures non-main threads, so restoring the real
    stream from the main thread always leaves a working shell.
    """

    def __init__(self, main_stream, spool: queue.Queue) -> None:
        """Bind the real stream and the worker spool queue."""
        super().__init__()
        self._main_stream = main_stream
        self._spool = spool

    def write(self, data: str) -> int:
        """Route main-thread writes to the terminal, worker writes to spool."""
        text = str(data)
        if threading.current_thread() is threading.main_thread():
            try:
                return self._main_stream.write(text)
            except Exception:
                return len(text)
        self._spool.put(text)
        return len(text)

    def flush(self) -> None:
        """Flush the real stream; the spool needs no flushing."""
        try:
            self._main_stream.flush()
        except Exception:
            pass

    @property
    def encoding(self) -> str:
        """Report the real stream encoding."""
        return str(getattr(self._main_stream, "encoding", "utf-8") or "utf-8")

    def isatty(self) -> bool:
        """Report whether the real stream is a terminal."""
        probe = getattr(self._main_stream, "isatty", None)
        try:
            return bool(probe()) if callable(probe) else False
        except Exception:
            return False


@dataclass
class LoopRunConfig:
    """Everything one loop invocation needs, parsed by the command sets."""

    goal: str = ""
    task_id: str = ""
    target: str = ""
    rounds: int = DEFAULT_ROUNDS
    workers: int = DEFAULT_WORKERS
    timeout: float = 0.0
    step_delay: float = 0.0
    sandbox: str = ""
    no_bootstrap: bool = False
    progress: bool = True
    view: bool = False
    verb_timeout: float = DEFAULT_VERB_TIMEOUT_SEC
    profile: str = ""
    rounds_set: bool = True
    workers_set: bool = True
    budget: dict = field(default_factory=dict)
    budget_confirm: bool = False
    phishing_fallback: bool = False
    no_preflight: bool = False
    audit: object = field(default=None, compare=False)
    extra: dict = field(default_factory=dict)
    targets_file: str = ""
    max_concurrent: int = 0
    mode: str = ""
    turbo: bool = False
    coverage: bool = False
    dreamer: bool = False
    replay: bool = False
    replay_index: str = ""
    replay_executor: object = field(default=None, compare=False, repr=False)
    skills: tuple[str, ...] = ()
    lab: str = ""
    experiment: str = ""
    dry_run: bool = False
    confirm_destructive: bool | None = None
    beacon_client_id: str = ""
    beacon_platform: str = ""

    def clamped(self) -> LoopRunConfig:
        """Clamp numeric knobs to the supported operating range."""
        self.rounds = max(1, min(MAX_ROUNDS, int(self.rounds or DEFAULT_ROUNDS)))
        self.workers = max(1, min(MAX_WORKERS, int(self.workers or DEFAULT_WORKERS)))
        self.timeout = max(0.0, float(self.timeout or 0.0))
        self.step_delay = max(0.0, float(self.step_delay or 0.0))
        self.verb_timeout = max(30.0, float(self.verb_timeout or DEFAULT_VERB_TIMEOUT_SEC))
        self.max_concurrent = max(0, int(self.max_concurrent or 0))
        known = str(self.mode or "").strip().lower()
        if known and known not in ENGAGEMENT_MODES:
            known = ""
        self.mode = known or self.mode
        return self


FLAG_VALUES = (
    "--target",
    "--task",
    "--profile",
    "--rounds",
    "--max-steps",
    "--workers",
    "--timeout",
    "--step-delay",
    "--budget",
    "--targets-from-file",
    "--max-concurrent",
    "--mode",
    "--skills",
    "--lab",
    "--gym",
    "--experiment",
    "--beacon",
    "--beacon-platform",
)
FLAG_TOGGLES = (
    "--no-bootstrap",
    "--view",
    "--plain",
    "--no-progress",
    "--budget-confirm",
    "--fallback-phish",
    "--no-preflight",
    "--turbo",
    "--coverage",
    "--dreamer",
    "--dry-run",
    "--confirm-destructive",
    "--no-confirm-destructive",
)
_BUDGET_KEYS = _BUDGET_KEYS_SPEC
_BUDGET_TO_ENGINE = _BUDGET_TO_ENGINE


def _to_int(raw: str, default: int) -> int:
    """Parse an integer flag value, falling back to the default."""
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _to_float(raw: str, default: float) -> float:
    """Parse a float flag value, falling back to the default."""
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return default


def parse_loop_line(line: str) -> LoopRunConfig:
    """Parse one loop command line into a :class:`LoopRunConfig`.

    Shared by ``lazy_loop`` and ``auto_loop`` so both accept the exact
    same flags and defaults. The declarative table lives in
    :mod:`modules.loop.launch`.

    Args:
        line: Raw command line after the verb.

    Returns:
        Parsed configuration.

    Raises:
        ValueError: Empty line, unknown flag value or unbalanced quotes.
    """
    parsed = parse_launch_args(line)
    options = parsed.options
    return LoopRunConfig(
        goal=parsed.goal,
        task_id=str(options.get("task_id", "") or ""),
        beacon_client_id=str(options.get("beacon_client_id", "") or "").strip(),
        beacon_platform=str(options.get("beacon_platform", "") or "").strip().lower(),
        target=str(options.get("target", "") or ""),
        profile=str(options.get("profile", "") or ""),
        rounds=int(options.get("rounds", DEFAULT_ROUNDS) or DEFAULT_ROUNDS),
        workers=int(options.get("workers", DEFAULT_WORKERS) or DEFAULT_WORKERS),
        rounds_set="rounds" in options,
        workers_set="workers" in options,
        timeout=float(options.get("timeout", 0.0) or 0.0),
        step_delay=float(options.get("step_delay", 0.0) or 0.0),
        sandbox=str(options.get("sandbox", "") or ""),
        no_bootstrap=bool(options.get("no_bootstrap", False)),
        no_preflight=bool(options.get("no_preflight", False)),
        progress=bool(options.get("progress", True)),
        view=bool(options.get("view", False)),
        budget=dict(options.get("budget", {}) or {}),
        budget_confirm=bool(options.get("budget_confirm", False)),
        phishing_fallback=bool(options.get("phishing_fallback", False)),
        targets_file=str(options.get("targets_file", "") or ""),
        max_concurrent=int(options.get("max_concurrent", 0) or 0),
        mode=str(options.get("mode", "") or ""),
        turbo=bool(options.get("turbo", False)),
        coverage=bool(options.get("coverage", False)),
        dreamer=bool(options.get("dreamer", False)),
        skills=tuple(options.get("skills", ()) or ()),
        lab=str(options.get("lab", "") or ""),
        experiment=str(options.get("experiment", "") or ""),
        dry_run=bool(options.get("dry_run", False)),
        confirm_destructive=options.get("confirm_destructive"),
    )


def resolve_loop_defaults(config: LoopRunConfig) -> LoopRunConfig:
    """Fill unset rounds and workers from the selected orchestrator profile.

    Args:
        config: Parsed invocation; explicit flags stay untouched.

    Returns:
        The same configuration with profile defaults applied.
    """
    from modules import orchestrator_config

    name = config.profile or orchestrator_config.active_profile()
    try:
        profile = orchestrator_config.profile_config(name)
    except Exception:
        profile = orchestrator_config.profile_config()
        name = orchestrator_config.active_profile()
    limits = dict(profile.get("limits") or {})
    config.profile = name
    if not config.rounds_set:
        try:
            config.rounds = int(limits.get("rounds", config.rounds) or config.rounds)
        except (TypeError, ValueError):
            pass
    if not config.workers_set:
        try:
            config.workers = int(limits.get("workers", config.workers) or config.workers)
        except (TypeError, ValueError):
            pass
    try:
        config.verb_timeout = float(limits.get("verb_timeout_sec", config.verb_timeout) or config.verb_timeout)
    except (TypeError, ValueError):
        pass
    return config


def build_executor(
    shell,
    config: LoopRunConfig,
    stream: Callable[[str], None],
    cancelled: dict,
    sandbox_task_id: str = "",
    sandbox_image: str = "",
    audit=None,
) -> Callable[[str], str]:
    """Build the worker executor: shell verbs, custom tools, safe bash.

    Every branch is stdin-detached: shell verbs cannot prompt (input is
    suppressed by the autonomous context), custom tools run through the
    streaming runner, raw bash goes through ``execute_streaming`` and the
    model-chosen ``shell`` surface runs validated argv with ``shell=False``
    and its own process group so Ctrl+C and time limits always kill the
    child, never the operator's terminal.

    Sudo availability is gated once, in worker gating
    (``modules.loop.worker_gating``), before a command reaches this
    executor — so the probe never runs twice per command.

    When ``sandbox_task_id`` is set, routable shell verbs run inside the
    per-task Docker container (``modules.lazy_sandbox``) instead of the
    operator host; custom tools and raw bash stay local.

    When ``audit`` is provided, every dispatched command is recorded in
    the loop audit timeline with its duration and outcome.
    """

    def _resolve_alias(command: str) -> str:
        from utils import resolve_alias

        return resolve_alias(shell, command)

    from modules.loop.executor_surface import ExecutorSurface

    dispatcher = ExecutorSurface(
        shell,
        stream=stream,
        cancelled=cancelled,
        verb_timeout=config.verb_timeout,
        auto_pwn_timeout=max(
            config.verb_timeout,
            AUTO_PWN_MIN_TIMEOUT_SEC,
            config.timeout if config.timeout > 0 else 0.0,
        ),
        resolve_alias=_resolve_alias,
        sandbox_task_id=sandbox_task_id,
        sandbox_image=sandbox_image,
    )

    def _dispatch(command: str, surface: str = "") -> str:
        return dispatcher.dispatch(command, surface)

    guard_on = _spray_guard_enabled()

    def _run_guarded(command: str, surface: str = "") -> str:
        started = time.monotonic()
        if not guard_on:
            try:
                outcome = _dispatch(command, surface)
            except Exception as exc:
                outcome = f"execution failed: {exc}"
        else:
            allowed, note = _spray_guard(command)
            if allowed:
                try:
                    outcome = _dispatch(command, surface)
                except Exception as exc:
                    outcome = f"execution failed: {exc}"
                _spray_observe(command, outcome)
            else:
                outcome = note
                if audit is not None:
                    try:
                        audit.blocked("spray_guard", note, command=command)
                    except Exception:
                        pass
        if audit is not None:
            try:
                audit.record_command(command, outcome, time.monotonic() - started)
            except Exception:
                pass
        return outcome

    def _executor(command: str) -> str:
        return _run_guarded(command)

    def _execute_surface(command: str, surface: str = "auto") -> str:
        return _run_guarded(command, surface)

    _executor.execute_surface = _execute_surface
    return _executor


_SPRAY_LIMITER = None
_SPRAY_LIMITER_LOCK = threading.Lock()


def _spray_guard_enabled() -> bool:
    """Return whether the spray burst cap is opted in for this run.

    The cap is off by default so ordinary enumeration that happens to use
    the same tools as a spray (``rpcclient``, ``netexec``, ``sshpass`` and
    friends) is never throttled or permanently locked out. Operators arm it
    with ``orchestrator.limits.spray_guard_enabled``.
    """
    try:
        from modules.orchestrator_config import limits

        return bool((limits() or {}).get("spray_guard_enabled", False))
    except Exception:
        return False


def _spray_limiter():
    """Return the process-wide spray limiter configured from payload limits."""
    global _SPRAY_LIMITER
    with _SPRAY_LIMITER_LOCK:
        if _SPRAY_LIMITER is None:
            from modules.loop_guardrails import (
                DEFAULT_SPRAY_MAX_ATTEMPTS,
                DEFAULT_SPRAY_WINDOW_SEC,
                SprayBurstLimiter,
            )

            try:
                from modules.orchestrator_config import limits

                settings = limits()
            except ImportError:
                settings = {}
            max_attempts = settings.get("spray_max_attempts", DEFAULT_SPRAY_MAX_ATTEMPTS)
            window_sec = settings.get("spray_window_sec", DEFAULT_SPRAY_WINDOW_SEC)
            _SPRAY_LIMITER = SprayBurstLimiter(
                max_attempts=int(max_attempts or DEFAULT_SPRAY_MAX_ATTEMPTS),
                window_sec=float(window_sec or DEFAULT_SPRAY_WINDOW_SEC),
            )
        return _SPRAY_LIMITER


def configure_spray_limiter(limiter) -> None:
    """Replace the process-wide spray limiter (tests and profiles).

    Args:
        limiter: A :class:`modules.loop_guardrails.SprayBurstLimiter` or None
            to force a fresh default on next use.
    """
    global _SPRAY_LIMITER
    with _SPRAY_LIMITER_LOCK:
        _SPRAY_LIMITER = limiter


def _spray_guard(command: str) -> tuple[bool, str]:
    """Apply the burst cap to one spray-like command.

    Args:
        command: Command line about to run.

    Returns:
        ``(allowed, note)``: note is the refusal text when not allowed.
    """
    try:
        from modules.loop_guardrails import is_spray_command
    except ImportError:
        return True, ""
    if not is_spray_command(command):
        return True, ""
    limiter = _spray_limiter()
    key = limiter.key_for(command)
    decision, wait = limiter.check_and_record(key)
    if decision == "deny":
        return False, "execution failed: spray blocked after account lockout"
    if decision == "throttle":
        return False, f"execution failed: spray rate limited ({wait}s window)"
    return True, ""


def _spray_observe(command: str, output: str) -> None:
    """Lock a target out for good when the output reports an account lockout.

    Args:
        command: Executed command.
        output: Captured output.
    """
    try:
        from modules.failure_verdict import FailureClass, classify_failure
        from modules.loop_guardrails import is_spray_command
    except ImportError:
        return
    if not is_spray_command(command):
        return
    verdict = classify_failure(command, output)
    if verdict.failure_class == FailureClass.LOCKOUT:
        limiter = _spray_limiter()
        limiter.note_lockout(limiter.key_for(command))


def _wrap_replay_executor(executor, audit):
    """Record replay-served commands in the loop audit timeline.

    The normal executor is built by :func:`build_executor`, which owns the
    audit wrapper. A recorded executor is injected instead, so without this
    wrapper the benchmark audit would miss every command and the metrics
    would read zero.

    Args:
        executor: Recorded executor callable.
        audit: Active loop audit handle, or None.

    Returns:
        A callable with the same contract that also records each command.
    """

    def _wrapped(command: str) -> str:
        import time as _time

        started = _time.monotonic()
        try:
            outcome = executor(command)
        except Exception as exc:
            outcome = f"execution failed: {exc}"
        if audit is not None:
            try:
                audit.record_command(command, outcome, _time.monotonic() - started)
            except Exception:
                pass
        return outcome

    return _wrapped


def _abort_run(engine, task_id: str, reason: str) -> None:
    """Cancel streaming children, abort the runtime and pause the task."""
    try:
        from modules.auto_registry import cancel_running_commands

        cancel_running_commands()
    except Exception:
        pass
    if task_id:
        try:
            engine.runtime.abort(task_id, "user", reason)
        except Exception:
            pass
        try:
            engine.store.pause(task_id)
        except Exception:
            pass


def _prepare_engine(engine, shell, config: LoopRunConfig, params: dict) -> None:
    """Bind shell and apply payload-driven tuning to the engine."""
    try:
        engine.bind_shell(shell)
    except Exception:
        pass
    if config.step_delay:
        engine.debounce_sec = max(float(getattr(engine, "debounce_sec", 0.0) or 0.0), config.step_delay)
    known = str(config.mode or "").strip().lower()
    if known in ENGAGEMENT_MODES:
        try:
            engine.engagement_mode = known
        except Exception:
            pass
    try:
        engine.set_concurrency(int((params or {}).get("max_concurrent", 0) or 0))
    except (TypeError, ValueError):
        pass
    try:
        from modules.loop_ai_bridge import seed_planner_priors

        seed_planner_priors()
    except Exception as exc:
        print_warn(f"planner prior seeding skipped: {exc}")


def _start_proxy(engine, params: dict) -> None:
    """Start the recording proxy when payload asks for it (fail-soft)."""
    if not bool((params or {}).get("proxy_autostart", True)):
        return
    port_raw = (params or {}).get("proxy_port", 0)
    try:
        proxy_port = int(port_raw or 0)
    except (TypeError, ValueError):
        proxy_port = 0
    try:
        engine.proxy_gc_days = max(0, int((params or {}).get("proxy_gc_days", 30) or 30))
    except (TypeError, ValueError):
        pass
    try:
        status = engine.proxy_start(port=proxy_port, upstream=str((params or {}).get("proxy_upstream", "") or ""))
        trust = status.get("trust") or {}
        print_msg(
            f"[*] recorder proxy {status['host']}:{status['port']} "
            f"CA={'trusted' if trust.get('installed') else 'pending'} "
            f"exchanges={status['exchanges']}"
        )
    except Exception as exc:
        print_warn(f"proxy autostart skipped: {exc}")


def _start_browser_sync(params: dict) -> None:
    """Start the browser cookie sync receiver when payload asks for it."""
    if not bool((params or {}).get("browser_sync_enabled", True)):
        return
    try:
        port = int((params or {}).get("browser_sync_port", 8898) or 8898)
    except (TypeError, ValueError):
        port = 8898
    try:
        from modules import browser_sync

        status = browser_sync.start_receiver(port=port)
        if status.get("running"):
            inject = bool((params or {}).get("browser_sync_inject", True))
            print_msg(
                f"[*] browser sync {status['host']}:{status['port']} "
                f"cookies={status.get('cookies', 0)} inject={'on' if inject else 'off'}"
            )
    except Exception as exc:
        print_warn(f"browser sync autostart skipped: {exc}")


def _c2_endpoint(params: dict) -> tuple[str, int]:
    """Resolve the C2 bind host and port from the payload mapping.

    Args:
        params: Payload mapping.

    Returns:
        ``(host, port)`` where the host falls back to ``lhost`` and then
        loopback, and the port falls back to ``C2_PORT_FALLBACK``.
    """
    params = params or {}
    host = str(params.get("c2_bind_address", "") or params.get("lhost", "") or "").strip()
    if host in _C2_WILDCARD_HOSTS:
        host = "127.0.0.1"
    try:
        port = int(float(params.get("c2_port", C2_PORT_FALLBACK) or C2_PORT_FALLBACK))
    except (TypeError, ValueError):
        port = C2_PORT_FALLBACK
    return host, port


def _c2_tcp_open(host: str, port: int) -> bool:
    """Report whether anything accepts TCP on the C2 endpoint.

    Args:
        host: Bind host to probe.
        port: Port to probe.

    Returns:
        True when a connection was accepted within the probe timeout.
    """
    try:
        with socket.create_connection((host, port), timeout=C2_PROBE_TIMEOUT_SEC):
            return True
    except OSError:
        return False


def _c2_probe_context() -> ssl.SSLContext:
    """Return a TLS client context able to handshake with a masqueraded C2.

    The C2 can serve its listener through a fake-stack TLS profile whose
    cipher list needs a lower OpenSSL security level than the Python
    default. The health probe is local and reads only the unauthenticated
    ``/health`` body, so relaxing the security level for this one client is
    safe and prevents a healthy C2 from being mistaken for a non-C2 service.

    Returns:
        A verifying-disabled client context with the permissive cipher list.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        context.set_ciphers("DEFAULT:@SECLEVEL=0")
    except ssl.SSLError:
        pass
    return context


def _c2_http_alive(host: str, port: int) -> bool:
    """Report whether the endpoint answers with a LazyOwn C2 health body.

    A bare TCP connect is not enough: another service on the port made
    earlier runs claim the C2 was already up. The health route is
    unauthenticated and returns a small JSON body even when the daemon
    is stopped, so a JSON marker proves the dashboard itself answered.

    Args:
        host: Bind host to probe.
        port: Port to probe.

    Returns:
        True when HTTPS or plain HTTP returned a C2 health JSON body.
    """
    context = _c2_probe_context()
    for connection in (
        http.client.HTTPSConnection(host, port, timeout=C2_PROBE_TIMEOUT_SEC, context=context),
        http.client.HTTPConnection(host, port, timeout=C2_PROBE_TIMEOUT_SEC),
    ):
        try:
            with contextlib.closing(connection):
                connection.request("GET", "/health")
                response = connection.getresponse()
                body = response.read(4096).decode("utf-8", "ignore")
        except (OSError, http.client.HTTPException, ValueError):
            continue
        if any(marker in body for marker in C2_HEALTH_MARKERS):
            return True
    return False


def _c2_http_request(
    host: str,
    port: int,
    path: str,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    """Fetch one C2 HTTP response over HTTPS, falling back to plain HTTP.

    Args:
        host: C2 host.
        port: C2 port.
        path: Request path.
        headers: Optional request headers.

    Returns:
        ``(status, lower-cased response headers, body)``; status 0 when
        both transport attempts fail.
    """
    context = _c2_probe_context()
    for connection in (
        http.client.HTTPSConnection(host, port, timeout=C2_PROBE_TIMEOUT_SEC, context=context),
        http.client.HTTPConnection(host, port, timeout=C2_PROBE_TIMEOUT_SEC),
    ):
        try:
            with contextlib.closing(connection):
                connection.request("GET", path, headers=headers or {})
                response = connection.getresponse()
                status = int(getattr(response, "status", 200) or 0)
                body = response.read(4096).decode("utf-8", "ignore")
                response_headers: dict[str, str] = {}
                getheaders = getattr(response, "getheaders", None)
                if callable(getheaders):
                    for key, value in getheaders():
                        response_headers[str(key).lower()] = str(value)
                return status, response_headers, body
        except (OSError, http.client.HTTPException, ValueError):
            continue
    return 0, {}, ""


def _c2_auth_status(host: str, port: int, params: dict) -> str:
    """Probe whether the live C2 accepts the current operator credentials.

    Args:
        host: C2 host.
        port: C2 port.
        params: Payload mapping used as fallback before the first boot.

    Returns:
        ``valid`` on HTTP 200, ``invalid`` on HTTP 401, else ``unknown``.
    """
    from modules.c2_credentials import resolve_credentials

    user, password = resolve_credentials(params)
    if not user or not password:
        return "unknown"
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    status, _headers, _body = _c2_http_request(
        host,
        port,
        "/api/dashboard",
        {"Authorization": f"Basic {token}"},
    )
    if status == 200:
        return "valid"
    if status == 401:
        return "invalid"
    return "unknown"


def _c2_build_status(host: str, port: int) -> str:
    """Compare the running C2 build header with the current checkout.

    Args:
        host: C2 host.
        port: C2 port.

    Returns:
        ``current`` when the header matches the disk fingerprint,
        ``missing`` when the process predates the header, ``stale`` when
        it reports a different build, and ``unknown`` when the probe
        could not answer.
    """
    from modules.c2_build import BUILD_HEADER, compute_build_id

    status, headers, _body = _c2_http_request(host, port, "/health")
    if status == 0:
        return "unknown"
    served = str(headers.get(BUILD_HEADER.lower(), "") or "").strip()
    if not served:
        return "missing"
    if served == compute_build_id():
        return "current"
    return "stale"


def _c2_listen_inodes_from_text(text: str, port: int) -> set[str]:
    """Extract listening socket inodes for one port from ``/proc/net/tcp``.

    Args:
        text: Contents of ``/proc/net/tcp`` or ``/proc/net/tcp6``.
        port: TCP port to match.

    Returns:
        Socket inode strings in LISTEN state on ``port``.
    """
    inodes: set[str] = set()
    for line in str(text or "").splitlines()[1:]:
        fields = line.split()
        if len(fields) < 10 or fields[3] != "0A":
            continue
        try:
            local_port = int(fields[1].rsplit(":", 1)[1], 16)
        except (IndexError, ValueError):
            continue
        if local_port == int(port):
            inodes.add(fields[9])
    return inodes


def _c2_pid_is_lazyc2(pid: int) -> bool:
    """Return True when ``pid`` runs the lazyc2 entry point."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    args = [part.decode("utf-8", "ignore") for part in raw.split(b"\0") if part]
    return any(Path(arg).name == "lazyc2.py" or "lazyc2.py" in arg for arg in args)


def _c2_listener_pids(port: int) -> list[int]:
    """Return PIDs of lazyc2 processes listening on ``port``.

    Args:
        port: TCP port.

    Returns:
        Sorted listener PIDs; empty when none are identifiable.
    """
    inodes: set[str] = set()
    for name in ("tcp", "tcp6"):
        try:
            text = Path(f"/proc/net/{name}").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        inodes.update(_c2_listen_inodes_from_text(text, port))
    if not inodes:
        return []
    pids: set[int] = set()
    current = os.getpid()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == current:
            continue
        fd_dir = Path(f"/proc/{pid}/fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        matched = False
        for fd in fds:
            try:
                target = os.readlink(fd_dir / fd)
            except OSError:
                continue
            if target.startswith("socket:[") and target[8:-1] in inodes:
                matched = True
                break
        if matched and _c2_pid_is_lazyc2(pid):
            pids.add(pid)
    return sorted(pids)


def _c2_pid_alive(pid: int) -> bool:
    """Return True while ``pid`` exists (permission counts as alive)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _c2_terminate_listeners(port: int, hosts: list[str], timeout: float = C2_RESTART_GRACE_S) -> bool:
    """Stop lazyc2 listener processes for ``port`` and wait for release.

    Args:
        port: TCP port.
        hosts: Host candidates to check for the listener going away.
        timeout: Seconds before escalating from SIGTERM to SIGKILL.

    Returns:
        True when the listener processes are gone and the port is free;
        False when no safe target was found or it survived.
    """
    pids = _c2_listener_pids(port)
    if not pids:
        return False
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue
        except OSError:
            return False
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if not any(_c2_pid_alive(pid) for pid in pids) and not any(_c2_tcp_open(h, port) for h in hosts):
            return True
        time.sleep(0.2)
    for pid in pids:
        if _c2_pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    time.sleep(0.3)
    return not any(_c2_pid_alive(pid) for pid in pids) and not any(_c2_tcp_open(h, port) for h in hosts)


def _c2_host_candidates(params: dict) -> list[str]:
    """Return every host that may be serving the C2 for duplicate detection.

    The primary bind address from ``_c2_endpoint`` is not enough: a live
    C2 may be bound to ``c2_bind_address``, a stale ``lhost`` interface or
    loopback. Probing all of them keeps the autostart from spawning a
    duplicate that then fails to bind and exits.

    Args:
        params: Payload mapping.

    Returns:
        Deduplicated host list, loopback last.
    """
    params = params or {}
    primary, _ = _c2_endpoint(params)
    hosts = [primary]
    for key in ("c2_bind_address", "lhost"):
        value = str(params.get(key, "") or "").strip()
        if value and value not in _C2_WILDCARD_HOSTS and value not in hosts:
            hosts.append(value)
    if "127.0.0.1" not in hosts:
        hosts.append("127.0.0.1")
    return hosts


def _c2_port_alive(host: str, port: int) -> bool:
    """Report whether the real LazyOwn C2 is already listening.

    Args:
        host: Bind host to probe.
        port: Port to probe.

    Returns:
        True only when the port is open and the health route answers.
    """
    if not _c2_tcp_open(host, port):
        return False
    for _attempt in range(5):
        if _c2_http_alive(host, port):
            return True
        time.sleep(1.0)
    return False


def _c2_argv(params: dict, port: int) -> list[str]:
    """Build the detached C2 launch command from the payload mapping.

    Mirrors the operator's canonical invocation
    ``python lazyc2.py <port> <user> <pass>``, reusing the exact
    ``c2_user``/``c2_pass`` pair the beacon channel authenticates with.

    Args:
        params: Payload mapping.
        port: Resolved C2 port.

    Returns:
        Argument vector for ``subprocess.Popen``.
    """
    params = params or {}
    from modules.c2_credentials import resolve_credentials

    user, password = resolve_credentials(params)
    return [sys.executable, "-u", "lazyc2.py", str(port), user or "LazyOwn", password or "LazyOwn"]


def _maybe_start_c2(params: dict, force: bool = False) -> bool:
    """Spawn the C2 dashboard when the payload asks for it (fail-soft).

    Gated on ``loop_c2_autostart`` in payload.json so the foothold
    beacon handoff always finds a live C2 able to queue its check-in
    probe. A live C2 health route on ``c2_bind_address``/``lhost``:``c2_port``
    is probed with the current operator credentials and source build
    fingerprint: old/rotated credentials or stale code trigger a safe
    restart of the lazyc2 listener instead of silently reusing it. A bare
    TCP listener is reported as an occupied port rather than a dashboard.
    Otherwise ``lazyc2.py`` runs detached with output in
    ``sessions/c2_autostart.log`` and the runner waits up to
    ``c2_autostart_timeout`` seconds for the port to open. Never raises
    and never blocks the loop beyond that timeout.

    Args:
        params: Payload mapping.
        force: Start the C2 even when ``loop_c2_autostart`` is off. The
            beacon handoff uses this because a foothold without a live
            C2 can never check in.

    Returns:
        True when the C2 endpoint is accepting connections.
    """
    params = params or {}
    if not force and not bool(params.get(C2_AUTOSTART_FLAG)):
        return False
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    host, port = _c2_endpoint(params)
    hosts = _c2_host_candidates(params)
    try:
        raw_timeout = float(params.get(C2_AUTOSTART_TIMEOUT_FLAG, C2_AUTOSTART_TIMEOUT_S) or C2_AUTOSTART_TIMEOUT_S)
        timeout = max(5.0, min(300.0, raw_timeout))
    except (TypeError, ValueError):
        timeout = C2_AUTOSTART_TIMEOUT_S
    root = Path(__file__).resolve().parent.parent
    with _c2_autostart_lock:
        alive_host = next((candidate for candidate in hosts if _c2_port_alive(candidate, port)), "")
        if alive_host:
            auth = _c2_auth_status(alive_host, port, params)
            build = _c2_build_status(alive_host, port) if auth == "valid" else "unknown"
            restart_reason = ""
            if auth == "invalid":
                restart_reason = "active credentials rejected (stale process or rotated credentials)"
            elif build in ("missing", "stale"):
                restart_reason = "running C2 code is stale relative to the checkout"
            if not restart_reason:
                print_msg(f"[*] c2 already listening on {host}:{port}")
                return _c2_autostart_tip(params)
            print_warn(f"[!] c2 at {alive_host}:{port}: {restart_reason}; restarting")
            if not _c2_terminate_listeners(port, hosts):
                print_warn(f"[!] c2 restart failed: could not safely stop the lazyc2 listener on port {port}")
                return False
        if any(_c2_tcp_open(candidate, port) for candidate in hosts):
            print_warn(f"[!] {host}:{port} is occupied by a non-C2 service; not claiming the dashboard is up")
            return False
        env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
        env["NO_PROXY"] = "*"
        env["no_proxy"] = "*"
        try:
            log_path = root / SESSIONS_DIR / C2_AUTOSTART_LOGFILE
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "ab", buffering=0) as log_file:
                subprocess.Popen(
                    _c2_argv(params, port),
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    cwd=str(root),
                    env=env,
                    start_new_session=True,
                )
        except OSError as exc:
            print_warn(f"[!] c2 autostart failed to spawn: {exc}")
            return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(_c2_port_alive(candidate, port) for candidate in hosts):
            print_msg(f"[*] c2 autostart: listening on {host}:{port} (sessions/{C2_AUTOSTART_LOGFILE})")
            return _c2_autostart_tip(params)
        time.sleep(C2_AUTOSTART_POLL_S)
    print_warn(
        f"[!] c2 autostart: not listening on {host}:{port} after {timeout:.0f}s; check sessions/{C2_AUTOSTART_LOGFILE}"
    )
    return False


def _c2_autostart_tip(params: dict) -> bool:
    """Print the beacon-capture hint when the handoff flag is off.

    Args:
        params: Payload mapping.

    Returns:
        True, so callers can return the alive status directly.
    """
    if not bool((params or {}).get("loop_beacon_handoff")):
        print_msg("[*] tip: set loop_beacon_handoff true to capture beacons on foothold")
    return True


def _maybe_phishing_fallback(result: dict, config: LoopRunConfig, params: dict) -> dict:
    """Append the phishing handoff when the run ended without a foothold.

    Gated behind the explicit ``--fallback-phish`` operator flag. The
    fallback consults the live fact-store access token: when ANY session
    access already exists the handoff is skipped; otherwise
    :func:`modules.lazypoophish.run_fallback` stages the campaign (offline
    previews unless SMTP lives in ``payload.json``) and writes the
    handoff artefact. Never raises and never mutates ``result`` shape
    beyond the ``fallback`` key.

    Args:
        result: Final loop summary.
        config: Parsed loop invocation.
        params: Payload mapping.

    Returns:
        The same summary with a ``fallback`` key attached.
    """
    if not config.phishing_fallback or "fallback" in result:
        return result
    if result.get("cancelled") and not result.get("task_id"):
        return result
    target = str(config.target or "")
    if not target:
        return result
    try:
        from modules import lazypoophish

        if not lazypoophish.fallback_ready(target):
            result["fallback"] = {"ok": False, "skipped": "foothold already present"}
            return result
        summary = lazypoophish.run_fallback(target, params)
        result["fallback"] = summary
        if summary.get("ok"):
            print_msg(f"[*] phishing fallback staged: {summary.get('campaign_id', '')}")
            if summary.get("short_url"):
                print_msg(f"[*] short lure URL: {summary['short_url']}")
            print_msg(f"[*] handoff artefact: {summary.get('artifact', '')}")
        else:
            print_warn(f"[!] phishing fallback skipped: {summary.get('error', 'unknown error')}")
    except Exception as exc:
        print_warn(f"[!] phishing fallback unavailable: {exc}")
    return result


def loop_exit_code(result: dict) -> int:
    """Map one loop summary to an honest process exit code.

    A loop that only exhausted its rounds, timed out or stopped in a
    handoff is not a success: the dashboard marks loops on exit code, so
    this mapping keeps the finished/failed distinction truthful. The one
    promotion: when the independent verdict is ``achieved`` with
    verified evidence (a confirmed shell, captured credential), the run
    counts as success even if the engine merely exhausted its rounds.

    Args:
        result: Orchestrator summary.

    Returns:
        ``0`` when the run reached a success status or proven achieved
        evidence; ``3`` when admission queued it for a later slot; ``4``
        on timeout and ``1`` for every other ending.
    """
    if not isinstance(result, dict):
        return EXIT_LOOP_ERROR
    if result.get("error"):
        return EXIT_LOOP_ERROR
    if result.get("cancelled"):
        return EXIT_LOOP_ERROR
    if str(result.get("status", "") or "") == "queued":
        return EXIT_LOOP_QUEUED
    if str(result.get("mode", "") or "") == "multi-target":
        return 0 if int(result.get("failed", 0) or 0) == 0 else EXIT_LOOP_ERROR
    status = str(result.get("status", "") or "")
    verdict = result.get("verdict") if isinstance(result.get("verdict"), dict) else {}
    if (
        str(verdict.get("verdict", "") or "") == "achieved"
        and bool(verdict.get("evidence_verified"))
        and status not in ("failed", "")
    ):
        return 0
    if status == "timeout":
        return EXIT_LOOP_TIMEOUT
    if status in SUCCESS_LOOP_STATUSES:
        verdict_text = str(verdict.get("verdict", "") or "")
        if verdict_text in ("", "achieved"):
            return 0
        return EXIT_LOOP_ERROR
    return EXIT_LOOP_ERROR


def autonomous_exit_gate(result: dict) -> None:
    """Convert a non-success loop ending into a non-zero process exit.

    Only active under the autonomous environment (C2-managed loop
    subprocesses): an interactive shell must survive a finished loop so
    the operator keeps working, while a dashboard loop must never look
    FINISHED when the goal was not achieved.

    Args:
        result: Orchestrator summary.

    Raises:
        SystemExit: When running autonomously and the outcome is not a
            success.
    """
    if os.environ.get(AUTONOMOUS_ENV, "") != "1":
        return
    code = loop_exit_code(result)
    if code == 0:
        return
    status = str(result.get("status", "") or "")
    if code == EXIT_LOOP_QUEUED:
        print_msg(f"[loop] queued for a later admission slot (task {result.get('task_id', '')}); not a failure")
        raise SystemExit(code)
    print_warn(
        f"[loop] exit code {code}: loop ended without achieving the goal "
        f"(status={status or 'error'}) — inspect: loop_audit {result.get('task_id', '')}"
    )
    raise SystemExit(code)


def _loop_outcome(result: dict, goal: str = "") -> dict:
    """Project one loop summary into the durable outcome file payload."""
    verdict = result.get("verdict") if isinstance(result.get("verdict"), dict) else {}
    overview = result.get("overview") or {}
    return {
        "task_id": str(result.get("task_id", "") or ""),
        "status": str(result.get("status", "") or ("cancelled" if result.get("cancelled") else "")),
        "success": loop_exit_code(result) == 0,
        "verdict": str(verdict.get("verdict", "") or ""),
        "completion_reason": str(verdict.get("completion_reason", "") or ""),
        "evidence_verified": bool(verdict.get("evidence_verified")) if verdict else False,
        "rounds": int(result.get("rounds", 0) or 0),
        "facts": int(overview.get("facts", 0) or 0),
        "findings": int(overview.get("findings", 0) or 0),
        "goal": str(result.get("goal", "") or goal or ""),
        "error": str(result.get("error", "") or ""),
        "cancelled": bool(result.get("cancelled")),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def write_loop_result(config: LoopRunConfig, result: dict) -> None:
    """Persist the final loop outcome for the dashboard and the operator.

    The C2 loop manager cannot read the engine's internal status from a
    subprocess; it reads this file instead (workspace of the loop when
    running under the dashboard, ``sessions/loop_result_<task>.json``
    otherwise). Never raises.

    Args:
        config: Parsed run configuration.
        result: Orchestrator summary.
    """
    if not isinstance(result, dict) or not result:
        return
    outcome = _loop_outcome(result, goal=str(getattr(config, "goal", "") or ""))
    workspace = os.environ.get(LOOP_WORKSPACE_ENV, "")
    try:
        if workspace:
            path = Path(workspace) / LOOP_RESULT_FILENAME
        elif outcome.get("task_id"):
            path = Path(SESSIONS_DIR) / f"loop_result_{outcome['task_id']}.json"
        else:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(outcome, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, TypeError, ValueError):
        pass


def report_result(result: dict) -> None:
    """Print the final outcome of one loop run.

    Failed, cancelled or incomplete endings carry a retry offer so the
    operator can resume the exact task with user-varied flags, or arm
    the elevated ``--sudo`` mode when the failure was a sudo gate. The
    durable ledger handoff (states, confirmed evidence, discarded
    vectors, next decision) prints when present, and the independent
    goal verdict prints whenever the evaluator produced one, so a
    finished badge is never the only success claim.
    """
    if result.get("error"):
        print_error(f"lazy_loop failed: {result['error']}")
        task_id = str(result.get("task_id", "") or "")
        if task_id:
            print_warn(
                f"retry offer: retry loop {task_id} [--rounds N --target T] "
                "--sudo (elevated reruns prompt with a destructive-steps warning)"
            )
        return
    if result.get("cancelled"):
        print_warn(
            "lazy_loop cancelled by operator; partial state saved "
            f"({result.get('task_id') or 'no task'}). "
            "Inspect: lazy_status / lazy_trace"
        )
        task_id = str(result.get("task_id", "") or "")
        if task_id:
            print_warn(f"retry offer: retry loop {task_id} --sudo")
        return
    task_id = result.get("task_id", "")
    overview = result.get("overview", {}) or {}
    print_msg(
        f"[+] {task_id} [{result.get('status', '')}] rounds={result.get('rounds', 0)} "
        f"intents={len(overview.get('intents', []))} "
        f"facts={overview.get('facts', 0)} "
        f"findings={overview.get('findings', 0)}"
    )
    verdict = result.get("verdict") if isinstance(result.get("verdict"), dict) else {}
    if verdict:
        detail = str(verdict.get("completion_reason", "") or "")
        print_msg(
            f"[verdict] {verdict.get('verdict', '')} "
            f"coverage={verdict.get('coverage_pct', 0)}% "
            f"confirmed={verdict.get('confirmed', 0)}" + (f" ({detail})" if detail else "")
        )
        if verdict.get("path"):
            print_msg(f"[verdict] report: {verdict['path']}")
    _print_handoff(result.get("handoff") or {})
    if overview.get("findings"):
        print_warn(f"Findings present — inspect with: lazy_findings {task_id} / lazy_trace {task_id} list")
    if str(result.get("status", "")) in ("failed", "timeout", "exhausted", "handoff"):
        print_warn(
            f"retry offer: retry loop {task_id} [--sudo] (elevated reruns prompt with a destructive-steps warning)"
        )


def _print_handoff(handoff: dict) -> None:
    """Render the durable-ledger handoff block for the operator.

    Args:
        handoff: ``build_handoff`` result from the findings ledger.
    """
    if not isinstance(handoff, dict) or not handoff:
        return
    states = handoff.get("states") or {}
    if not any(states.values()):
        return
    print_msg("[handoff] states: " + " ".join(f"{name}={count}" for name, count in states.items()))
    for item in handoff.get("confirmed") or []:
        technique = str(item.get("technique_id") or "")
        print_msg(f"[handoff] confirmed: {str(item.get('title', ''))[:120]}" + (f" [{technique}]" if technique else ""))
    for reason in handoff.get("discarded_vectors") or []:
        print_msg(f"[handoff] discarded: {str(reason)[:140]}")
    decision = str(handoff.get("next_decision", "") or "")
    if decision:
        print_msg(f"[handoff] next decision: {decision}")


def _bootstrap(scan_target: str, executor: Callable[[str], str]) -> None:
    """Ingest an existing nmap XML and stage the exposure report before round 1."""
    scan = Path(SESSIONS_DIR) / f"scan_{scan_target}.nmap.xml"
    if scan.exists():
        print_msg(f"[*] bootstrap: ingesting {scan.name} via auto_populate")
        started = time.monotonic()
        result = executor(f"auto_populate {scan_target}")
        if str(result).startswith("TIMEOUT"):
            print_warn(f"[!] bootstrap timed out after {int(time.monotonic() - started)}s; continuing")
        else:
            print_msg(f"[*] bootstrap done in {time.monotonic() - started:.1f}s")
    try:
        from modules.scan_brief import focus_summary, write_brief

        brief_path = write_brief(scan_target)
        if brief_path:
            from modules.scan_brief import load_brief

            print_msg(f"[*] bootstrap: scan brief staged at {brief_path} ({focus_summary(load_brief(brief_path))})")
    except Exception as exc:
        print_warn(f"[!] bootstrap scan brief skipped: {exc}")
    try:
        from modules.lazy_exposure import ensure_report

        path = ensure_report(scan_target, allow_network=False)
        if path:
            print_msg(f"[*] bootstrap: exposure report staged at {path} (cache-only)")
        else:
            print_msg("[*] bootstrap: exposure report deferred (no cached intel; live feeds on demand)")
    except Exception as exc:
        print_warn(f"[!] bootstrap intel report skipped: {exc}")
    try:
        from modules.lazy_hebb import shared_hebb

        stats = shared_hebb().stats()
        print_msg(f"[*] lazyhebb: {stats['memories']} memories, {stats['edges']} edges ({stats['db']})")
    except Exception as exc:
        print_warn(f"[!] lazyhebb unavailable: {exc}")


def _dry_run_summary(config: LoopRunConfig) -> dict:
    """Return the launch preview for ``--dry-run`` without executing.

    Args:
        config: Parsed run configuration.

    Returns:
        Machine-readable dry-run summary plus printed operator lines.
    """
    from modules.loop import skills as loop_skills

    enabled = list(config.skills) or list(loop_skills.enabled_skill_ids(lab=config.lab))
    print_msg("[*] dry-run: no command will execute")
    print_msg(
        f"[*] target={config.target or '-'} goal={config.goal[:120] or '-'} "
        f"rounds={config.rounds} workers={config.workers} timeout={config.timeout:g}"
    )
    print_msg(f"[*] skills={','.join(enabled) or '-'} lab={config.lab or '-'} experiment={config.experiment or '-'}")
    flags = render_option_tokens(
        {
            "skills": list(config.skills),
            "lab": config.lab,
            "experiment": config.experiment,
            "dry_run": False,
            "confirm_destructive": config.confirm_destructive,
        }
    )
    if flags:
        print_msg("[*] additive flags: " + " ".join(flags))
    return {
        "task_id": config.task_id,
        "dry_run": True,
        "cancelled": False,
        "target": config.target,
        "goal": config.goal,
        "skills": enabled,
        "lab": config.lab,
        "experiment": config.experiment,
        "rounds": config.rounds,
        "workers": config.workers,
        "mode": config.mode,
    }


def _apply_budget(engine, task_id: str, budget: dict) -> None:
    """Persist per-task budget caps before orchestration begins.

    The CLI budget vocabulary (``rounds/toolcalls/findings``) maps onto the
    engine budget keys (``max_rounds/max_toolcalls/max_findings``); without
    the mapping ``set_limits`` silently drops the rounds cap and the engine
    keeps its default while the operator believes one round was requested.

    Args:
        engine: Running engine with a task store.
        task_id: Task to cap.
        budget: Parsed ``--budget`` pairs (CLI vocabulary).
    """
    if not task_id or not budget:
        return
    mapped = {_BUDGET_TO_ENGINE.get(key, key): value for key, value in budget.items()}
    try:
        from modules.lazy_loop import Budget as _EngineBudget

        _EngineBudget(getattr(engine, "store", None)).set_limits(task_id, **mapped)
        print_msg(f"[*] budget caps: {mapped}")
    except Exception as exc:
        print_warn(f"[!] budget not applied: {exc}")


def _apply_task_switches(engine, task_id: str, config: LoopRunConfig) -> None:
    """Apply the per-task turbo and coverage switches before the loop starts.

    Args:
        engine: Running engine with a task store.
        task_id: Task to switch.
        config: Parsed run configuration.
    """
    if not task_id:
        return
    if config.turbo:
        try:
            engine.store.set_turbo(task_id, True)
            print_msg("[*] turbo approvals enabled for this task (audit records decided_by=turbo)")
        except Exception as exc:
            print_warn(f"[!] turbo not applied: {exc}")
    if config.coverage:
        try:
            engine.store.set_coverage_mode(task_id, True)
            print_msg("[*] coverage-first mode enabled for this task")
        except Exception as exc:
            print_warn(f"[!] coverage mode not applied: {exc}")
    if config.dreamer:
        try:
            engine.store.set_dreamer(task_id, True)
            print_msg("[*] dreamer consolidation enabled for this task")
        except Exception as exc:
            print_warn(f"[!] dreamer not applied: {exc}")
    context = {
        key: value
        for key, value in {
            "skills": list(config.skills),
            "lab": config.lab,
            "experiment": config.experiment,
            "confirm_destructive": config.confirm_destructive,
        }.items()
        if value not in (None, "", [])
    }
    if context:
        try:
            engine.store.set_launch_context(task_id, context)
        except Exception as exc:
            print_warn(f"[!] launch context not persisted: {exc}")


def _budget_declined(config: LoopRunConfig) -> bool:
    """Interactive confirm-gate for budget-constrained runs."""
    if not (config.budget and config.budget_confirm):
        return False
    if os.environ.get("LAZYOWN_AUTONOMOUS", "") == "1":
        return False
    try:
        reply = input(f"[*] budget caps {config.budget} will apply. Proceed? [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        reply = "n"
    if reply in ("y", "yes"):
        return False
    print_warn("budget run aborted at your request")
    return True


def _heartbeat_call(label: str, fn, interval: float = 15.0):
    """Run a slow bootstrap call, printing a liveness line while it blocks.

    Task decomposition (the goals agent) and the preflight gate run before
    the milestone panel starts, and a cold local model can take minutes of
    silent LLM turns. This keeps the operator informed instead of leaving
    the console frozen after the orchestrator banner.

    Args:
        label: Human-readable phase name.
        fn: Zero-argument callable performing the slow work.
        interval: Seconds between heartbeat lines.

    Returns:
        Whatever ``fn`` returned.
    """
    import threading as _threading
    import time as _time

    stop = _threading.Event()
    started = _time.monotonic()

    def _beat() -> None:
        while not stop.wait(interval):
            print_msg(f"[*] {label}… {int(_time.monotonic() - started)}s elapsed")

    thread = _threading.Thread(target=_beat, daemon=True)
    thread.start()
    try:
        return fn()
    finally:
        stop.set()


def _run_with_progress(engine, config: LoopRunConfig) -> dict:
    """Run orchestration behind the Rich milestone panel.

    Bootstrap (``auto_populate`` over an existing nmap XML) runs inside
    the same streamed thread as the orchestrator, so its transcript is
    visible in the panel instead of disappearing behind the redirect.
    """
    from modules.loop_progress import LoopProgress

    transcript: queue.Queue = queue.Queue()
    live_sink: dict = {"emit": None}
    cancelled = {"flag": False}
    outcome: dict = {}
    task_id = config.task_id

    def stream(text: str) -> None:
        sink = live_sink.get("emit")
        if sink is None:
            print(text, end="" if str(text).endswith("\n") else "\n", flush=True)
            return
        try:
            sink(text if str(text).endswith("\n") else str(text) + "\n")
        except Exception:
            pass

    import sys as _sys

    real_stdout = _sys.stdout if _sys.stdout is not None else _sys.stderr
    router = ThreadStdoutRouter(real_stdout, transcript)
    if config.sandbox:
        record = engine.store.get(task_id) if task_id else None
        if record is None:
            task_id = engine.create_task(config.goal or f"engage {config.target or 'target'}")["task_id"]
            if config.target:
                engine.ensure_target(task_id, config.target, "loop target")
            config.task_id = task_id
            stream(f"[*] sandbox task {task_id} bound to container\n")
    sandbox_image = "" if config.sandbox in ("", "default") else config.sandbox
    executor = config.replay_executor
    if executor is None:
        executor = build_executor(
            engine.shell,
            config,
            stream,
            cancelled,
            sandbox_task_id=task_id if config.sandbox else "",
            sandbox_image=sandbox_image,
            audit=config.audit,
        )
    else:
        executor = _wrap_replay_executor(executor, config.audit)
    progress = LoopProgress(goal=config.goal, target=config.target)
    progress.start()
    live_sink["emit"] = transcript.put
    progress.emit(
        f"[*] task {task_id} running (rounds<={config.rounds}, "
        f"workers={config.workers}) — tool calls stream below; "
        "audit: lazy_view / lazy_trace; Ctrl+C cancels"
    )

    def _run() -> None:
        try:
            if config.target and not config.no_bootstrap and not config.replay:
                _bootstrap(config.target, executor)
            outcome["result"] = engine.orchestrate(
                goal=config.goal,
                task_id=task_id,
                target=config.target,
                max_rounds=config.rounds,
                workers=config.workers,
                timeout_sec=config.timeout,
                executor=executor,
            )
        except BaseException as exc:  # noqa: BLE001 - reported by caller
            outcome["error"] = exc

    worker = threading.Thread(target=_run, daemon=True)
    try:
        with contextlib.redirect_stdout(router):
            worker.start()
            try:
                _poll_progress(engine, config, progress, transcript, worker)
            except (KeyboardInterrupt, SystemExit, EOFError):
                cancelled["flag"] = True
                progress.emit("operator interrupt received; cancelling running commands...")
                _abort_run(engine, task_id, "operator interrupt (Ctrl+C/Ctrl+D)")
                worker.join(timeout=WORKER_JOIN_SEC)
                if worker.is_alive():
                    progress.emit(
                        "[!] orchestrator thread still winding down in the background; "
                        "state is saved and the shell stays responsive — "
                        f"inspect with: lazy_status {task_id}"
                    )
    finally:
        progress.stop()
    if "error" in outcome:
        return {
            "task_id": task_id,
            "error": str(outcome["error"]),
            "cancelled": cancelled["flag"],
            "overview": _overview(task_id),
        }
    if "result" not in outcome:
        return {
            "task_id": task_id,
            "cancelled": cancelled["flag"],
            "error": "" if cancelled["flag"] else "orchestrator produced no result",
            "overview": _overview(task_id),
        }
    result = outcome["result"]
    result["cancelled"] = cancelled["flag"]
    return result


def _overview(task_id: str) -> dict:
    """Best-effort graph overview for partial results."""
    try:
        from modules.lazy_loop import ExplorationGraph

        return ExplorationGraph(task_id).overview()
    except Exception:
        return {}


def _format_activity(record: dict) -> str:
    """Render one activity record as a compact operator line."""
    from modules.loop_progress import format_activity

    return format_activity(record)


def _last_task_commands(task_id: str, limit: int = 5) -> list[str]:
    """Return the most recent commands the loop executed, oldest last.

    The stall dump must answer which command the loop was running when
    it froze, so the traffic ledger is the source of truth.

    Args:
        task_id: Task whose traffic ledger is read.
        limit: Maximum commands to include.

    Returns:
        Compact command strings (may be empty on any failure).
    """
    if not task_id:
        return []
    try:
        from modules.lazy_loop import TrafficLog

        rows = TrafficLog(task_id).read(limit=max(1, limit))
    except Exception:
        return []
    out: list[str] = []
    for row in rows:
        command = " ".join(str(row.get("command", "")).split())
        if not command:
            continue
        out.append(f"{command[:160]} ({row.get('kind', 'bash')})")
    return out


def _dump_thread_stacks(task_id: str = "", target=None) -> None:
    """Dump all thread stacks to stderr so a stuck loop is identifiable.

    When a task id is given the last executed commands are printed first,
    in plain English and without emojis, so the operator knows exactly
    which command was in flight (or timed out) before the stack dump.

    Args:
        task_id: Task whose recent commands precede the dump.
        target: Writable stream override (tests); defaults to the real
            stderr so redirected shells cannot swallow the dump.
    """
    import faulthandler
    import sys

    if target is None:
        target = getattr(sys, "__stderr__", None) or sys.stderr
    try:
        target.write("\n[stall] no loop activity; dumping all thread stacks:\n")
        for line in _last_task_commands(task_id):
            target.write(f"[stall] last command: {line}\n")
        target.flush()
        faulthandler.dump_traceback(file=target, all_threads=True)
        target.flush()
    except Exception:
        pass


def _stall_thresholds(verb_timeout: float) -> tuple[float, float]:
    """Return warning and dump thresholds for a command timeout.

    A legitimate nmap run can exceed the fixed 45s/120s defaults. Tie the
    thresholds to the configured verb timeout so a long-but-bounded tool
    run never looks like a dead loop; the executor still kills the child
    at ``verb_timeout``.
    """
    timeout = max(30.0, float(verb_timeout or 300.0))
    warn_after = max(STALL_WARN_SEC, min(180.0, timeout * 0.5))
    dump_after = max(STALL_DUMP_SEC, timeout + 30.0)
    return warn_after, dump_after


def _poll_progress(engine, config: LoopRunConfig, progress, transcript, worker: threading.Thread) -> None:
    """Drain live output into the panel until the orchestrator finishes.

    Two streams feed the operator: the executor transcript (tool calls
    and raw output) and the task activity log (every engine step). A
    stall watchdog warns and dumps thread stacks when neither moves.
    """
    import modules.lazy_loop as _loop
    from modules.jsonl_tail import JsonlTail
    from modules.lazy_loop import ActivityLog, ExplorationGraph
    from modules.loop_progress import snapshot_from_overview

    task_id = config.task_id
    graph = ExplorationGraph(task_id)
    activity = ActivityLog(task_id)
    tail = JsonlTail(_loop._store_path(f"activity_{task_id}.jsonl"))
    started = time.monotonic()
    last_beat = started
    last_event = started
    last_stall_dump = 0.0
    last_stall_warn = 0.0
    last_line = ""
    pending_line = ""
    warn_after, dump_after = _stall_thresholds(float(getattr(config, "verb_timeout", 300.0) or 300.0))
    while worker.is_alive():
        for _ in range(TRANSCRIPT_DRAIN_CAP):
            try:
                chunk = transcript.get_nowait()
            except queue.Empty:
                break
            pending_line += str(chunk)
            while "\n" in pending_line:
                line, pending_line = pending_line.split("\n", 1)
                progress.emit(line)
                last_line = line
                last_event = time.monotonic()
        for record in tail.read_new(limit=200):
            line = _format_activity(record)
            progress.emit_record(record)
            last_line = line
            last_event = time.monotonic()
        try:
            graph.reload()
            overview = graph.overview()
        except Exception:
            overview = {}
        try:
            record = engine.store.get(task_id) or {}
        except Exception:
            record = {}
        entries = []
        try:
            entries = activity.read(limit=60) or []
        except Exception:
            entries = []
        tools = sum(1 for e in entries if e.get("kind") == "tool")
        results = sum(1 for e in entries if e.get("kind") == "result")
        last = str(entries[-1].get("text", "") if entries else "")
        now = time.monotonic()
        snap = snapshot_from_overview(overview, record, activity_tail=last, elapsed_sec=now - started)
        snap.tool_calls = tools
        snap.results = results
        progress.refresh(snap)
        idle = now - last_event
        if idle >= warn_after and now - last_stall_warn >= warn_after:
            last_stall_warn = now
            progress.emit(
                f"[stall] no loop activity for {int(idle)}s; last step: "
                f"{last_line[:160] or 'none'} (Ctrl+C cancels and saves state)"
            )
        if idle >= dump_after and now - last_stall_dump >= dump_after:
            last_stall_dump = now
            progress.emit(f"[stall] still idle after {int(idle)}s; dumping all thread stacks to stderr")
            _dump_thread_stacks(task_id)
        if now - last_beat >= HEARTBEAT_SEC:
            last_beat = now
            progress.emit(
                f"[hb] {int(now - started)}s alive: tools={tools} results={results} idle={int(idle)}s "
                f"last={last[:80] or 'idle'}"
            )
        worker.join(timeout=POLL_SEC)
    while True:
        try:
            chunk = transcript.get_nowait()
        except queue.Empty:
            break
        pending_line += str(chunk)
    while "\n" in pending_line:
        line, pending_line = pending_line.split("\n", 1)
        progress.emit(line)
    if pending_line.strip():
        progress.emit(pending_line)
    for record in tail.read_new(limit=2000):
        progress.emit_record(record)


def _terminal_stream():
    """Return a stream writer bound to the *real* stdout.

    Shell verbs run with ``stdout`` redirected into their capture
    buffer; observers that print through ``sys.stdout`` would write into
    that buffer instead of the terminal. ``sys.__stdout__`` bypasses the
    redirect, so live output stays visible without feedback loops.
    """
    import sys

    target = getattr(sys, "__stdout__", None) or sys.stderr

    def _write(text: str) -> None:
        try:
            target.write(text if str(text).endswith("\n") else str(text) + "\n")
            target.flush()
        except Exception:
            pass

    return _write


def _run_plain(engine, config: LoopRunConfig) -> dict:
    """Run orchestration without the live panel (plain transcript)."""
    cancelled = {"flag": False}
    if config.sandbox:
        record = engine.store.get(config.task_id) if config.task_id else None
        if record is None:
            config.task_id = engine.create_task(config.goal or f"engage {config.target or 'target'}")["task_id"]
            if config.target:
                engine.ensure_target(config.task_id, config.target, "loop target")
    sandbox_image = "" if config.sandbox in ("", "default") else config.sandbox
    executor = config.replay_executor
    if executor is None:
        executor = build_executor(
            engine.shell,
            config,
            _terminal_stream(),
            cancelled,
            sandbox_task_id=config.task_id if config.sandbox else "",
            sandbox_image=sandbox_image,
            audit=config.audit,
        )
    else:
        executor = _wrap_replay_executor(executor, config.audit)
    try:
        if config.target and not config.no_bootstrap and not config.replay:
            _bootstrap(config.target, executor)
        result = engine.orchestrate(
            goal=config.goal,
            task_id=config.task_id,
            target=config.target,
            max_rounds=config.rounds,
            workers=config.workers,
            timeout_sec=config.timeout,
            executor=executor,
        )
        result["cancelled"] = False
        return result
    except (KeyboardInterrupt, SystemExit, EOFError):
        cancelled["flag"] = True
        _abort_run(engine, config.task_id, "operator interrupt (Ctrl+C/Ctrl+D)")
        return {"task_id": config.task_id, "cancelled": True, "overview": _overview(config.task_id)}


def bind_target_authority(shell, targets: list[str]) -> dict:
    """Make the run's target(s) authoritative over payload rhost and scope.

    The loop binds a target to the task, but offensive verbs and the scope
    guard read ``rhost`` and ``scope`` from ``payload.json``. When those
    are stale, a run can act against a host the operator never named: a
    verb falls back to a stale ``rhost`` or the planner wanders onto a
    stale but still-in-scope host. This binds ``rhost`` to the primary
    target and replaces the authorized scope with exactly the run's
    targets, so the loop can only touch what was requested. Writes go
    through the shell's single payload writer; the enforcement posture is
    left untouched.

    Args:
        shell: The live LazyOwn shell whose params back the payload.
        targets: The validated run target(s); the first is the primary
            ``rhost`` and the full list becomes the authorized scope.

    Returns:
        A summary mapping (``bound``, ``rhost``, ``scope``, and the prior
        values) or ``{"bound": False}`` when there is nothing to bind.
    """
    clean: list[str] = []
    for item in targets or []:
        value = str(item or "").strip()
        if value and value not in clean:
            clean.append(value)
    params = getattr(shell, "params", None)
    if not clean or not isinstance(params, dict):
        return {"bound": False}
    primary = clean[0]
    previous_rhost = params.get("rhost")
    previous_scope = list(params.get("scope") or [])
    if str(previous_rhost or "") == primary and previous_scope == clean:
        return {"bound": False}
    params["rhost"] = primary
    try:
        if hasattr(shell, "_scope_save"):
            shell._scope_save(entries=list(clean))
        else:
            from core.config import save_payload

            params["scope"] = list(clean)
            save_payload(params)
    except Exception as exc:
        print_warn(f"[!] target authority bind failed: {exc}")
        return {"bound": False, "error": str(exc)}
    print_msg(
        f"[*] target authority: rhost={primary} scope={clean} "
        f"(was rhost={previous_rhost!r} scope={previous_scope or '[]'})"
    )
    return {
        "bound": True,
        "rhost": primary,
        "scope": list(clean),
        "previous_rhost": previous_rhost,
        "previous_scope": previous_scope,
    }


def load_targets_file(path: str) -> list[str]:
    """Read and validate one target per line from a scope file.

    Numeric dotted entries must parse as real IPs (``999.999.1.1`` is
    rejected even though the hostname regex would accept it); anything
    else goes through the shared host policy.

    Args:
        path: Plain-text file; blank lines and ``#`` comments skipped.

    Returns:
        Deduplicated valid hosts or CIDR blocks, capped at
        ``_MAX_BATCH_TARGETS``.

    Raises:
        ValueError: Missing file or no valid target inside.
    """
    import ipaddress

    from core.hardening import validate_host

    file_path = Path(str(path or "").strip())
    if not file_path.is_file():
        raise ValueError(f"targets file not found: {file_path}")
    targets: list[str] = []
    for raw_line in file_path.read_text(encoding="utf-8", errors="replace").splitlines():
        candidate = raw_line.strip()
        if not candidate or candidate.startswith("#"):
            continue
        host = candidate.split()[0]
        numeric = all(re.fullmatch(r"[\d.]+(?:/\d{1,2})?", token) for token in host.split("/"))
        valid = False
        if numeric and host[:1].isdigit():
            for parser in (ipaddress.ip_address, lambda value: ipaddress.ip_network(value, strict=False)):
                try:
                    parser(host)
                    valid = True
                    break
                except ValueError:
                    continue
        else:
            valid = validate_host(host)
        if not valid:
            print_warn(f"[!] targets file skipped invalid entry: {candidate[:60]}")
            continue
        if host not in targets:
            targets.append(host)
        if len(targets) >= _MAX_BATCH_TARGETS:
            print_warn(f"[!] targets file capped at {_MAX_BATCH_TARGETS} targets")
            break
    if not targets:
        raise ValueError(f"no valid targets in file: {file_path}")
    return targets


def run_loop(shell, params: dict, config: LoopRunConfig) -> dict:
    """Execute one loop under its configured process-environment contract.

    Args:
        shell: Live LazyOwn shell (workers route verbs through it).
        params: Payload mapping (proxy/concurrency/verb timeout).
        config: Parsed command invocation.

    Returns:
        Orchestrator summary from the configured run.
    """
    from modules.loop.gym_context import apply_active_gym_context
    from modules.orchestrator_config import applied_environment

    apply_active_gym_context(config, params)
    with applied_environment(config.profile):
        return _run_loop(shell, params, config)


def _arm_honeytokens() -> list:
    """Plant and watch honeytokens for the duration of a loop.

    Honeytokens protect the operator host during an engagement: whenever
    ``orchestrator.honeytokens.enabled`` is set, every loop entry point
    (auto_loop, lazy_loop, MCP) plants the configured canary artefacts and
    starts the shared watcher before any target work begins. Disabled by
    default, so no test or engagement is affected unless it opts in.

    Returns:
        The planted token rows (empty when disabled or on any error).
    """
    try:
        from modules.orchestrator_config import honeytokens_config

        cfg = honeytokens_config()
        if not cfg.get("enabled"):
            return []
        from modules import honeytokens

        planted = honeytokens.plant(cfg)
        if cfg.get("watch", True):
            honeytokens.shared_watcher().start()
        return planted
    except Exception:
        return []


def _run_loop(shell, params: dict, config: LoopRunConfig) -> dict:
    """Execute one complete loop run and return its summary.

    Args:
        shell: Live LazyOwn shell (workers route verbs through it).
        params: Payload mapping (proxy/concurrency/verb timeout).
        config: Parsed command invocation.

    Returns:
        Orchestrator summary with ``cancelled``/``error`` keys added.
    """
    resolve_loop_defaults(config)
    config.clamped()
    _arm_honeytokens()
    if config.replay:
        config.no_bootstrap = True
        config.no_preflight = True
        config.progress = False
    if config.beacon_client_id:
        from modules.loop.beacon_itinerary import run_beacon_itinerary

        return run_beacon_itinerary(
            params,
            config,
            print_msg=print_msg,
            report_result=report_result,
            sessions_dir=SESSIONS_DIR,
        )
    if config.targets_file and not config.task_id:
        return _run_targets_file(shell, params, config)
    raw_verb_timeout = (params or {}).get("verb_timeout", 0)
    try:
        if raw_verb_timeout:
            config.verb_timeout = max(30.0, float(raw_verb_timeout))
    except (TypeError, ValueError):
        pass
    if not config.goal and config.target:
        config.goal = f"gain initial access on {config.target}"
    try:
        from modules.lazy_engine import LazyEngine
    except Exception as exc:
        print_error(f"lazy_loop: engine unavailable ({exc})")
        return {"task_id": config.task_id, "error": str(exc)}

    engine = LazyEngine()
    try:
        engine.apply_profile(config.profile)
    except Exception:
        pass
    _prepare_engine(engine, shell, config, params)
    if config.dry_run:
        return _dry_run_summary(config)
    if not config.replay:
        _start_proxy(engine, params)
        _start_browser_sync(params)
        _maybe_start_c2(params)
    print_msg(f"[*] orchestrator chain: {'/'.join(engine.ORCHESTRATOR_CHAIN)}")
    if _budget_declined(config):
        return {"task_id": config.task_id, "cancelled": True, "error": "budget declined"}
    if config.budget and not config.task_id:
        try:
            created = engine.create_task(config.goal or f"engage {config.target or 'target'}")
            config.task_id = str(created.get("task_id", ""))
            if config.target:
                engine.ensure_target(config.task_id, config.target, "loop target")
        except Exception as exc:
            print_warn(f"[!] pre-task budget failed: {exc}")
    if config.budget:
        _apply_budget(engine, config.task_id, config.budget)
    _apply_task_switches(engine, config.task_id, config)

    import signal as _signal

    previous_sigint = None
    if threading.current_thread() is threading.main_thread():
        try:
            previous_sigint = _signal.getsignal(_signal.SIGINT)
            _signal.signal(_signal.SIGINT, _signal.default_int_handler)
        except (ValueError, OSError, RuntimeError):
            previous_sigint = None
    result: dict = {}
    audit = None
    try:
        with TerminalGuard(), autonomous_mode():
            try:
                if config.view and _tty_available():
                    try:
                        from cli.lazy_monitor import run_monitor_session

                        result = run_monitor_session(engine, config, params)
                        result.setdefault("goal", config.goal)
                        report_result(result)
                    except Exception as exc:
                        print_warn(f"view unavailable ({exc}); falling back to the panel")
                if not result:
                    if not config.task_id:
                        print_msg("[*] creating task — decomposing the goal into objectives (LLM; may take minutes)")
                        created = _heartbeat_call(
                            "decomposing goal",
                            lambda: engine.create_task(config.goal or f"engage {config.target or 'target'}"),
                        )
                        config.task_id = str(created.get("task_id", ""))
                        _apply_task_switches(engine, config.task_id, config)
                        print_msg(f"[*] task {config.task_id} ready; starting the campaign")
                    else:
                        print_msg(f"[*] resuming task {config.task_id}")
                    try:
                        from modules import loop_audit

                        audit = loop_audit.start(config.task_id)
                        config.audit = audit
                    except Exception:
                        audit = None
                    if audit is not None:
                        try:
                            from modules.loop_audit import resolve_rng_seed

                            seed = resolve_rng_seed(params if isinstance(params, dict) else None)
                            audit.run_start(
                                goal=config.goal,
                                target=config.target,
                                rounds=config.rounds,
                                workers=config.workers,
                                mode=str(config.mode or getattr(engine, "engagement_mode", "") or ""),
                                profile=str(config.profile or ""),
                                rng_seed=seed,
                            )
                        except Exception:
                            pass
                    preflight_failed = False
                    if config.target and not config.no_preflight:
                        print_msg(f"[*] preflight: checking {config.target} liveness and lab state")
                        failure = _heartbeat_call(
                            "preflight",
                            lambda: _preflight_gate(engine, config, audit),
                            interval=10.0,
                        )
                        if failure:
                            result = failure
                            preflight_failed = True
                            report_result(result)
                    if not result:
                        print_msg(
                            f"[*] orchestrator: rounds<={config.rounds} "
                            f"workers={config.workers} — auto-invokes "
                            f"{'/'.join(engine.ORCHESTRATOR_CHAIN)}"
                        )
                        if config.progress and config.task_id:
                            result = _run_with_progress(engine, config)
                            result.setdefault("goal", config.goal)
                        else:
                            result = _run_plain(engine, config)
                        result = _maybe_phishing_fallback(result, config, params)
                        report_result(result)
                        if audit is not None and not preflight_failed:
                            try:
                                if result.get("verdict"):
                                    audit.verdict(result.get("verdict") or {})
                                audit.run_end(
                                    status=str(
                                        result.get("status", "") or ("cancelled" if result.get("cancelled") else "")
                                    ),
                                    rounds=int(result.get("rounds", 0) or 0),
                                    verdict=result.get("verdict") or {},
                                    error=str(result.get("error", "") or ""),
                                )
                            except Exception:
                                pass
            except (KeyboardInterrupt, SystemExit, EOFError):
                _abort_run(engine, config.task_id, "operator interrupt (Ctrl+C/Ctrl+D)")
                result = {"task_id": config.task_id, "cancelled": True, "overview": _overview(config.task_id)}
                report_result(result)
                if audit is not None:
                    try:
                        audit.run_end(status="cancelled", rounds=0, error="operator interrupt")
                    except Exception:
                        pass
    finally:
        if previous_sigint is not None:
            try:
                _signal.signal(_signal.SIGINT, previous_sigint)
            except (ValueError, OSError, RuntimeError):
                pass
    write_loop_result(config, result)
    if not config.replay:
        _autogenerate_report(result)
        autonomous_exit_gate(result)
    return result


def _autogenerate_report(result: dict) -> None:
    """Emit the engagement report when a loop run finishes.

    Refreshes the session report rendered by ``/report`` and, when
    ``auto_report_on_finish`` is enabled, writes the client-ready report
    artifacts. Best-effort: a dry-run, cancelled or failed run still
    refreshes so the operator sees current state, and nothing here can
    fail the loop. Skipped for preflight-failed runs (no work happened).

    Args:
        result: The orchestrator summary returned by the run.
    """
    if not isinstance(result, dict) or not result:
        return
    if result.get("preflight_failed") or str(result.get("status", "")) == "preflight_failed":
        return
    try:
        from modules.replay_harness import replay_active

        if replay_active():
            return
    except Exception:
        pass
    try:
        from modules.report_autogen import generate_campaign_report

        generate_campaign_report(reason=f"auto_loop:{result.get('status', '') or 'end'}")
    except Exception:
        pass


def _preflight_gate(engine, config: LoopRunConfig, audit) -> dict:
    """Validate the target before spending a single round on it.

    Args:
        engine: The live loop engine (task store access).
        config: Parsed run configuration with the task already bound.
        audit: Active audit handle for the preflight event.

    Returns:
        A failed summary when the target is unreachable or its lab
        scenario is down; empty dict when the run may proceed.
    """
    from modules import loop_preflight

    outcome = loop_preflight.check_target(config.target)
    if audit is not None:
        try:
            audit.preflight(outcome)
        except Exception:
            pass
    if outcome.get("ok"):
        print_msg(f"[*] preflight: {outcome.get('reason', '')}")
        return {}
    hint = loop_preflight.recovery_hint(outcome)
    print_error(f"[preflight] refusing to run: {outcome.get('reason', '')}")
    if hint:
        print_warn(f"[preflight] {hint}")
    try:
        engine.store.set_status(config.task_id, "preflight_failed")
    except Exception:
        pass
    if audit is not None:
        try:
            audit.run_end(status="preflight_failed", rounds=0, error=outcome.get("reason", ""))
        except Exception:
            pass
    return {
        "task_id": config.task_id,
        "status": "preflight_failed",
        "error": str(outcome.get("reason", "")),
        "verdict": {},
        "rounds": 0,
        "overview": {},
        "goal": config.goal,
    }


def _tty_available() -> bool:
    """Return True when a real terminal is attached to this process."""
    import sys

    for stream in (sys.stdin, sys.stdout):
        try:
            if stream is not None and stream.isatty():
                return True
        except Exception:
            continue
    return False


def _run_targets_file(shell, params: dict, config: LoopRunConfig) -> dict:
    """Run one loop per target from a scope file with a concurrency cap.

    Each target gets its own task and worker pool; the semaphore shared
    through :class:`~modules.loop_guardrails.TargetLimiter` keeps at
    most ``--max-concurrent`` (default 3) targets active at once so the
    operator uplink is never saturated.
    """
    try:
        targets = load_targets_file(config.targets_file)
    except ValueError as exc:
        print_error(f"lazy_loop: {exc}")
        return {"error": str(exc)}
    from dataclasses import replace

    from modules.loop_guardrails import TargetLimiter

    max_concurrent = config.max_concurrent or DEFAULT_TARGET_CONCURRENCY
    limiter = TargetLimiter(max_concurrent=max_concurrent)
    print_msg(f"[*] multi-target run: {len(targets)} target(s), max {max_concurrent} concurrent")
    results: dict[str, dict] = {}
    lock = threading.Lock()

    def _work_one(target: str) -> None:
        single = replace(config, targets_file="", target=target, task_id="")

        def _limited() -> dict:
            with limiter.slot(target):
                return run_loop(shell, params, single)

        try:
            summary = _limited()
        except Exception as exc:
            summary = {"target": target, "error": str(exc)}
        with lock:
            results[target] = summary

    threads = [threading.Thread(target=_work_one, args=(target,), daemon=True) for target in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    ok = sum(1 for summary in results.values() if summary.get("task_id") and not summary.get("error"))  # type: ignore[union-attr]
    return {
        "mode": "multi-target",
        "targets": targets,
        "ok": ok,
        "failed": len(results) - ok,
        "results": results,
    }


_LOOP_USAGE = (
    "Usage: {verb} [--target T] [--task T] [--rounds N] [--workers N] "
    "[--timeout S] [--targets-from-file F] [--max-concurrent N] [--step-delay S] "
    "[--budget rounds=N,toolcalls=N,findings=N,timeout_sec=N] [--budget-confirm] "
    "[--no-bootstrap] [--fallback-phish] [--turbo] [--coverage] [--dreamer] [--sandbox [image]] [--profile P] "
    "[--mode pentest|redteam|ctf] [--view|--plain] [<goal>]"
)


def run_loop_command(shell, params: dict, line: str, verb: str) -> dict:
    """Parse one loop command line and execute it through the shared runner.

    Single implementation behind the ``auto_loop`` and ``lazy_loop`` verbs
    (and the MCP ``lazyown_auto_loop`` tool) so their behavior cannot drift.

    Args:
        shell: Live LazyOwn shell (workers route verbs through it).
        params: Payload mapping (defaults to an empty mapping).
        line: Raw command line after the verb.
        verb: Verb name used in error strings.

    Returns:
        Runner summary from :func:`run_loop`, or an error mapping
        (``{"error": ...}``) when parsing or target binding failed.
    """
    try:
        config = parse_loop_line(line)
    except ValueError as exc:
        if str(exc) != "usage":
            print_error(f"{verb}: {exc}")
        else:
            print_error(_LOOP_USAGE.format(verb=verb))
        return {"error": str(exc)}
    if config.skills:
        from modules.loop import skills as loop_skills

        unknown = [item for item in config.skills if item not in loop_skills.skill_ids()]
        if unknown:
            print_error(f"{verb}: unknown skill(s): {', '.join(unknown)}")
            return {"error": f"unknown skill(s): {', '.join(unknown)}"}
    explicit_targets: list[str] = []
    if config.targets_file:
        try:
            explicit_targets = load_targets_file(config.targets_file)
        except ValueError as exc:
            print_error(f"{verb}: {exc}")
            return {"error": str(exc)}
    elif config.target:
        explicit_targets = [config.target]
    if not config.target:
        config.target = str((params or {}).get("rhost", "") or "")
    if not config.goal and not config.task_id and not config.target and not config.beacon_client_id:
        print_error(f"Usage: {verb} [--target T] <goal>")
        return {"error": "no goal, task or target"}
    if explicit_targets:
        bind_target_authority(shell, explicit_targets)
    from modules.loop import skills as loop_skills
    from modules.loop.gym_context import apply_active_gym_context

    apply_active_gym_context(config, params)

    with loop_skills.run_scope(skills=config.skills, lab=config.lab, experiment=config.experiment):
        return run_loop(shell, dict(params or {}), config)


__all__ = [
    "AUTONOMOUS_ENV",
    "ENGAGEMENT_MODES",
    "LOOP_RESULT_FILENAME",
    "LoopRunConfig",
    "autonomous_exit_gate",
    "build_executor",
    "bind_target_authority",
    "load_targets_file",
    "loop_exit_code",
    "parse_loop_line",
    "report_result",
    "resolve_loop_defaults",
    "run_loop",
    "run_loop_command",
    "write_loop_result",
]
