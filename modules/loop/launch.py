"""Unified launch schema for the autonomous loop.

One declarative table of option specs is the single source of truth for
CLI parsing (``lazy_runner.parse_loop_line``), web option validation
(``loop_manager.validate_loop_options``), argv rendering
(``loop_manager._loop_command``) and the ``/api/loop/options`` catalogue
read by the Flask console, the GUI and the TUIs.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import os
import re
import shlex
import signal
import socket
import ssl
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from core.console import print_warn
from modules.loop_limits import DEFAULT_ROUNDS, DEFAULT_WORKERS

SCHEMA_LAUNCH = "loop-launch/v1"
ENGAGEMENT_MODES = ("pentest", "redteam", "ctf")
MODE_HINT = "pentest stops the loop when exploitability is proven; redteam keeps compromising; ctf chases flags"

BUDGET_KEYS = ("rounds", "toolcalls", "findings", "timeout_sec")
BUDGET_MINIMUMS = {"rounds": 1, "toolcalls": 1, "findings": 1, "timeout_sec": 60.0}
BUDGET_TO_ENGINE = {
    "rounds": "max_rounds",
    "toolcalls": "max_toolcalls",
    "findings": "max_findings",
}

SKILL_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
LAB_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
EXPERIMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
MAX_SKILLS = 16


@dataclass(frozen=True)
class OptionSpec:
    """One launch option accepted by the loop commands and the web API."""

    key: str
    flag: str
    description: str
    group: str = "general"
    kind: str = "value"
    value_kind: str = "str"
    default: Any = None
    metavar: str = ""
    aliases: tuple[str, ...] = ()
    choices: tuple[str, ...] = ()
    optional_value: bool = False
    set_value: Any = None
    web: bool = True

    def as_dict(self) -> dict[str, Any]:
        """Return the JSON-safe description served by the options API."""
        data = asdict(self)
        data["choices"] = list(self.choices)
        data["aliases"] = list(self.aliases)
        return data


LOOP_OPTIONS: tuple[OptionSpec, ...] = (
    OptionSpec("target", "--target", "Target IP bound for the run", "scope", metavar="IP"),
    OptionSpec("task_id", "--task", "Continue an existing loop task", "scope", metavar="TASK"),
    OptionSpec("profile", "--profile", "Orchestrator profile name", "scope", metavar="NAME"),
    OptionSpec("rounds", "--rounds", "Maximum rounds", "limits", "value", "int", DEFAULT_ROUNDS, "N", ("--max-steps",)),
    OptionSpec("workers", "--workers", "Worker pool size", "limits", "value", "int", DEFAULT_WORKERS, "N"),
    OptionSpec("timeout", "--timeout", "Wall-clock timeout seconds (0 = none)", "limits", "value", "float", 0.0, "SEC"),
    OptionSpec(
        "step_delay", "--step-delay", "Minimum debounce between worker steps", "limits", "value", "float", 0.0, "SEC"
    ),
    OptionSpec("budget", "--budget", "Per-task budget caps (key=N,...)", "limits", "value", "budget", {}, "CAPS"),
    OptionSpec("max_concurrent", "--max-concurrent", "Target concurrency cap", "limits", "value", "int", 0, "N"),
    OptionSpec(
        "targets_file", "--targets-from-file", "File with one target per line", "scope", "value", "path", "", "FILE"
    ),
    OptionSpec(
        "mode",
        "--mode",
        "Engagement mode",
        "policy",
        "value",
        "enum",
        "",
        "MODE",
        choices=ENGAGEMENT_MODES,
    ),
    OptionSpec(
        "sandbox",
        "--sandbox",
        "Run routable shell verbs inside the task Docker sandbox",
        "policy",
        "value",
        "sandbox",
        "",
        "IMAGE",
        optional_value=True,
    ),
    OptionSpec("no_bootstrap", "--no-bootstrap", "Skip the initial bootstrap probe", "flow", "flag", set_value=True),
    OptionSpec("no_preflight", "--no-preflight", "Skip loop preflight checks", "flow", "flag", set_value=True),
    OptionSpec(
        "progress",
        "--no-progress",
        "Disable the live progress panel",
        "flow",
        "unflag",
        default=True,
        aliases=("--plain",),
        set_value=False,
    ),
    OptionSpec("view", "--view", "Open the live Textual monitor", "flow", "flag", set_value=True),
    OptionSpec("budget_confirm", "--budget-confirm", "Ask before applying budget caps", "flow", "flag", set_value=True),
    OptionSpec(
        "phishing_fallback", "--fallback-phish", "Enable the phishing fallback path", "flow", "flag", set_value=True
    ),
    OptionSpec("turbo", "--turbo", "Enable turbo approvals for this task", "flow", "flag", set_value=True),
    OptionSpec("coverage", "--coverage", "Enable coverage-first planning", "flow", "flag", set_value=True),
    OptionSpec("dreamer", "--dreamer", "Enable dreamer consolidation", "flow", "flag", set_value=True),
    OptionSpec(
        "skills",
        "--skills",
        "Comma-separated loop skill pack ids (default: enabled packs)",
        "skills",
        "value",
        "csv",
        (),
        "IDS",
    ),
    OptionSpec(
        "lab",
        "--lab",
        "Lab or gym scenario bound to the run",
        "skills",
        "value",
        "slug",
        "",
        "NAME",
        aliases=("--gym",),
    ),
    OptionSpec(
        "experiment", "--experiment", "Experiment tag recorded on the task", "research", "value", "slug", "", "TAG"
    ),
    OptionSpec(
        "persona", "--persona", "Bind one APT persona to this loop task", "research", "value", "slug", "", "NAME"
    ),
    OptionSpec(
        "personas",
        "--personas",
        "Run a parallel APT persona campaign (comma list or 'all')",
        "research",
        "value",
        "csv",
        (),
        "LIST",
    ),
    OptionSpec(
        "campaign",
        "--campaign",
        "Shorthand for --personas all (parallel APT persona campaign)",
        "research",
        "flag",
        set_value=True,
    ),
    OptionSpec(
        "beacon_client_id",
        "--beacon",
        "Run the complete beacon_loop itinerary for a connected beacon",
        "beacon",
        "value",
        "id",
        "",
        "CLIENT",
    ),
    OptionSpec(
        "beacon_platform",
        "--beacon-platform",
        "Override the beacon platform (linux/windows/macos)",
        "beacon",
        "value",
        "slug",
        "",
        "OS",
    ),
    OptionSpec(
        "dry_run",
        "--dry-run",
        "Plan and print the launch without executing",
        "flow",
        "flag",
        default=False,
        set_value=True,
    ),
    OptionSpec(
        "confirm_destructive",
        "--confirm-destructive",
        "Force destructive-action confirmation on for this run",
        "policy",
        "flag",
        set_value=True,
    ),
    OptionSpec(
        "confirm_destructive",
        "--no-confirm-destructive",
        "Skip destructive-action confirmation for this run",
        "policy",
        "unflag",
        set_value=False,
    ),
)

_BY_FLAG: dict[str, OptionSpec] = {}
for _spec in LOOP_OPTIONS:
    _BY_FLAG[_spec.flag] = _spec
    for _alias in _spec.aliases:
        _BY_FLAG[_alias] = _spec


@dataclass
class ParsedLaunch:
    """Result of parsing one launch command line."""

    options: dict[str, Any]
    goal: str = ""


def default_options() -> dict[str, Any]:
    """Return every option default keyed by canonical option name."""
    out: dict[str, Any] = {}
    for spec in LOOP_OPTIONS:
        out[spec.key] = list(spec.default) if isinstance(spec.default, tuple) else spec.default
    out["budget"] = {}
    out["skills"] = []
    return out


def _parse_budget(raw: str) -> dict[str, float]:
    """Parse ``key=N,...`` budget caps with the shared floor clamp."""
    budget: dict[str, float] = {}
    for chunk in str(raw).split(","):
        key, _, raw_value = chunk.strip().partition("=")
        if key not in BUDGET_KEYS or raw_value in ("", None):
            raise ValueError(f"--budget accepts {'/'.join(BUDGET_KEYS)}=N pairs (got {chunk!r})")
        try:
            parsed = float(raw_value)
        except ValueError as exc:
            raise ValueError(f"--budget accepts {'/'.join(BUDGET_KEYS)}=N pairs (got {chunk!r})") from exc
        clamped = max(BUDGET_MINIMUMS[key], parsed)
        if clamped != parsed:
            print_warn(f"[!] budget {key}={parsed:g} below the usable floor; clamped to {clamped:g}")
        budget[key] = clamped
    return budget


def _parse_csv(raw: str) -> tuple[str, ...]:
    """Split a comma-separated list into unique non-empty lowercase tokens."""
    out: list[str] = []
    for token in str(raw or "").split(","):
        value = token.strip().lower()
        if value and value not in out:
            out.append(value)
    return tuple(out)


def _coerce_value(spec: OptionSpec, raw: str, flag: str) -> Any:
    """Coerce one raw flag value for the spec's value kind."""
    kind = spec.value_kind
    if kind == "int":
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            return 0
    if kind == "float":
        try:
            return float(str(raw).strip())
        except (TypeError, ValueError):
            return 0.0
    if kind == "budget":
        return _parse_budget(raw)
    if kind == "enum":
        known = str(raw or "").strip().lower()
        if known not in spec.choices:
            raise ValueError(f"{flag} accepts {'/'.join(spec.choices)} ({MODE_HINT})")
        return known
    if kind == "csv":
        values = _parse_csv(raw)
        bad = [item for item in values if not SKILL_TOKEN_RE.match(item)]
        if bad:
            raise ValueError(f"{flag} has invalid skill id(s): {', '.join(bad)}")
        if len(values) > MAX_SKILLS:
            raise ValueError(f"{flag} accepts at most {MAX_SKILLS} skills")
        return values
    if kind == "slug":
        return str(raw or "").strip()
    return raw


def parse_launch_args(line: str) -> ParsedLaunch:
    """Parse a loop command line using :data:`LOOP_OPTIONS`.

    Args:
        line: Raw command line after the loop verb.

    Returns:
        Parsed options (explicit keys only) and joined positional goal.

    Raises:
        ValueError: Empty line, unknown flag, missing value or bad value.
    """
    raw = (line or "").strip()
    if not raw:
        raise ValueError("usage")
    try:
        parts = shlex.split(raw)
    except ValueError as exc:
        raise ValueError(f"unbalanced quotes: {exc}") from exc
    options: dict[str, Any] = {}
    goal_parts: list[str] = []
    idx = 0
    while idx < len(parts):
        token = parts[idx]
        spec = _BY_FLAG.get(token)
        if spec is None:
            if token.startswith("--"):
                raise ValueError(f"unknown flag: {token}")
            goal_parts.append(token)
            idx += 1
            continue
        if spec.kind in ("flag", "unflag"):
            options[spec.key] = spec.set_value
            idx += 1
            continue
        if spec.optional_value:
            nxt = parts[idx + 1] if idx + 1 < len(parts) else ""
            if nxt and not nxt.startswith("--"):
                options[spec.key] = str(nxt)
                idx += 2
            else:
                options[spec.key] = "default"
                idx += 1
            continue
        if idx + 1 >= len(parts):
            raise ValueError(f"missing value for {token}")
        options[spec.key] = _coerce_value(spec, parts[idx + 1], token)
        idx += 2
    if "skills" in options:
        options["skills"] = list(options["skills"])
    if str(options.get("lab") or "").strip():
        lab = str(options["lab"]).strip()
        if not LAB_SLUG_RE.match(lab):
            raise ValueError("--lab has an invalid shape")
        options["lab"] = lab
    elif "lab" in options:
        options.pop("lab")
    experiment = str(options.get("experiment") or "").strip()
    if experiment:
        if not EXPERIMENT_RE.match(experiment):
            raise ValueError("--experiment has an invalid shape")
        options["experiment"] = experiment
    elif "experiment" in options:
        options.pop("experiment")
    return ParsedLaunch(options=options, goal=" ".join(goal_parts))


def render_option_tokens(options: dict[str, Any]) -> list[str]:
    """Render the newer launch options as shell-safe argv tokens.

    Only the additive options are rendered here (``skills``, ``lab``,
    ``experiment``, ``dry_run``, ``confirm_destructive``); the historical
    flags keep their explicit rendering in ``loop_manager._loop_command``.
    """
    tokens: list[str] = []
    skills = options.get("skills")
    if isinstance(skills, (list, tuple)) and skills:
        tokens.extend(["--skills", shlex.quote(",".join(str(item) for item in skills))])
    lab = str(options.get("lab") or "").strip()
    if lab:
        tokens.extend(["--lab", shlex.quote(lab)])
    experiment = str(options.get("experiment") or "").strip()
    if experiment:
        tokens.extend(["--experiment", shlex.quote(experiment)])
    persona = str(options.get("persona") or "").strip()
    if persona:
        tokens.extend(["--persona", shlex.quote(persona)])
    personas = options.get("personas")
    if isinstance(personas, (list, tuple)) and personas:
        tokens.extend(["--personas", shlex.quote(",".join(str(item) for item in personas))])
    if options.get("campaign"):
        tokens.append("--campaign")
    if options.get("dry_run"):
        tokens.append("--dry-run")
    override = options.get("confirm_destructive")
    if override is True:
        tokens.append("--confirm-destructive")
    elif override is False:
        tokens.append("--no-confirm-destructive")
    return tokens


def normalize_web_options(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize the additive web options.

    Args:
        raw: Untrusted option mapping from the HTTP request.

    Returns:
        A dict carrying only the additive options that were supplied.

    Raises:
        ValueError: One of the values is malformed.
    """
    out: dict[str, Any] = {}
    skills = raw.get("skills")
    if skills not in (None, "", [], ()):
        if isinstance(skills, str):
            tokens = _parse_csv(skills)
        elif isinstance(skills, (list, tuple)):
            tokens = tuple(str(item).strip().lower() for item in skills if str(item).strip())
        else:
            raise ValueError("skills must be a list or comma-separated string")
        bad = [item for item in tokens if not SKILL_TOKEN_RE.match(item)]
        if bad:
            raise ValueError(f"skills has invalid id(s): {', '.join(bad)}")
        if len(tokens) > MAX_SKILLS:
            raise ValueError(f"skills accepts at most {MAX_SKILLS} entries")
        if tokens:
            out["skills"] = list(dict.fromkeys(tokens))
    lab = str(raw.get("lab") or raw.get("gym") or "").strip()
    if lab:
        if not LAB_SLUG_RE.match(lab):
            raise ValueError("lab has an invalid shape")
        out["lab"] = lab
    experiment = str(raw.get("experiment") or "").strip()
    if experiment:
        if not EXPERIMENT_RE.match(experiment):
            raise ValueError("experiment has an invalid shape")
        out["experiment"] = experiment
    persona = str(raw.get("persona") or "").strip()
    if persona:
        if not LAB_SLUG_RE.match(persona):
            raise ValueError("persona has an invalid shape")
        out["persona"] = persona
    personas = raw.get("personas")
    if personas not in (None, "", [], ()):
        if isinstance(personas, str):
            values = list(_parse_csv(personas))
        elif isinstance(personas, (list, tuple)):
            values = [str(item).strip().lower() for item in personas if str(item).strip()]
        else:
            raise ValueError("personas must be a list or comma-separated string")
        if len(values) > MAX_SKILLS:
            raise ValueError(f"personas accepts at most {MAX_SKILLS} entries")
        if values:
            out["personas"] = list(dict.fromkeys(values))
    if _truthy(raw.get("campaign")):
        out["campaign"] = True
    if _truthy(raw.get("dry_run")):
        out["dry_run"] = True
    if "confirm_destructive" in raw and raw.get("confirm_destructive") is not None:
        out["confirm_destructive"] = _truthy(raw.get("confirm_destructive"))
    return out


def _truthy(raw: Any) -> bool:
    """Interpret a web boolean; falsey strings are False."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw != 0
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def options_catalog() -> dict[str, Any]:
    """Return the JSON catalogue of launch options for operator surfaces."""
    defaults = default_options()
    try:
        from modules import orchestrator_config

        defaults["confirm_destructive"] = bool(orchestrator_config.confirm_destructive())
    except Exception:
        defaults["confirm_destructive"] = True
    return {
        "schema": SCHEMA_LAUNCH,
        "options": [spec.as_dict() for spec in LOOP_OPTIONS],
        "defaults": defaults,
        "groups": sorted({spec.group for spec in LOOP_OPTIONS}),
        "modes": list(ENGAGEMENT_MODES),
        "budget_keys": list(BUDGET_KEYS),
    }


__all__ = [
    "BUDGET_KEYS",
    "ENGAGEMENT_MODES",
    "LOOP_OPTIONS",
    "OptionSpec",
    "ParsedLaunch",
    "default_options",
    "normalize_web_options",
    "options_catalog",
    "parse_launch_args",
    "render_option_tokens",
]


C2_PORT_FALLBACK = 4444
C2_PROBE_TIMEOUT_SEC = 2.0
C2_RESTART_GRACE_S = 10.0
C2_HEALTH_MARKERS = ('"status"', '"checks"', '"daemon"')
_C2_WILDCARD_HOSTS = ("", "0.0.0.0", "::", "*", "::/0")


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
