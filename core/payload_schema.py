"""Declarative schema and validation for ``payload.json``.

``payload.json`` is the single source of runtime configuration for every
component of LazyOwn (CLI, C2, MCP, autonomous daemon). Historically it has
been a free-form dictionary: any key/value was accepted at load time, and
each consumer rediscovered the right type with ad-hoc casts. Typos in keys
silently degraded features instead of surfacing as errors, and string
values that needed to be integers (``"5555"`` vs ``5555``) caused failures
deep inside subprocess calls.

This module introduces a thin, additive validation layer:

* :class:`FieldSpec` declares the expected type, default, and human-readable
  documentation for every well-known payload key.
* :func:`validate_value` checks a single value against its spec.
* :func:`validate_payload` returns the full list of issues without raising,
  so backwards compatibility is preserved — callers decide whether to warn
  or block.
* :func:`coerce_value` performs safe, well-defined coercions (e.g. parsing
  ``"5555"`` into ``5555`` when the field is declared as an integer port).

The schema is the source of truth for the setup wizard as well — every
prompt label, default, validator and example value comes from here so a
new field is defined in exactly one place.

Design rules:

- Adding a new well-known key means adding a :class:`FieldSpec` here; no
  other module needs to change to surface the documentation.
- Keys that several addons share do NOT belong here: declare them once in
  the operator registry (``params/operator.yaml``, see
  :mod:`core.param_registry`) and the schema picks them up automatically.
  Hardcoding them here would re-introduce one payload key per addon.
- Validation is intentionally non-fatal: unknown keys are warnings (so
  operator-private extensions keep working), and bad values are warnings
  by default. Callers that need hard failures (e.g. the wizard) inspect
  :class:`ValidationIssue.severity`.
- No external dependencies. Pydantic et al. would impose an install
  burden that would break ``./run`` on fresh boxes.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

BACKEND_GROQ = "groq"
BACKEND_OLLAMA = "ollama"
BACKEND_OPENAI = "openai"
BACKEND_ANTHROPIC = "anthropic"
BACKEND_DEEPSEEK = "deepseek"
BACKEND_OPENCODE = "opencode"
BACKEND_LLAMACPP = "llamacpp"
BACKEND_OPENAI_RESPONSES = "openai-responses"
BACKEND_AUTO = "auto"

SUPPORTED_BACKENDS = (
    BACKEND_GROQ,
    BACKEND_OLLAMA,
    BACKEND_OPENAI,
    BACKEND_ANTHROPIC,
    BACKEND_DEEPSEEK,
    BACKEND_OPENCODE,
    BACKEND_LLAMACPP,
    BACKEND_OPENAI_RESPONSES,
    BACKEND_AUTO,
)

DEFAULT_BACKEND = BACKEND_AUTO
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_OLLAMA_MODEL = "deepseek-r1:1.5b"
DEFAULT_OLLAMA_HOST = "http://localhost:11434"
DEFAULT_OPENAI_MODEL = "gpt-4o"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-20250514"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"
DEFAULT_OPENCODE_MODEL = "grok-code"
DEFAULT_OPENCODE_BASE_URL = "https://opencode.ai/zen/v1"
DEFAULT_LLAMACPP_MODEL = "local-model"
DEFAULT_LLAMACPP_HOST = "http://127.0.0.1:8080"

IPV4_REGEX = re.compile(r"\A((25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(25[0-5]|2[0-4]\d|[01]?\d\d?)\Z")
INTERFACE_REGEX = re.compile(r"\A[A-Za-z0-9._@:-]{1,32}\Z")
HOSTNAME_REGEX = re.compile(
    r"\A(?=.{1,253}\Z)"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
    r"\.?\Z"
)
URL_REGEX = re.compile(r"\Ahttps?://[\w\-.:/?#\[\]@!$&'()*+,;=%]+\Z")
HEX_REGEX = re.compile(r"\A[0-9a-fA-F]+\Z")
PORT_MIN = 1
PORT_MAX = 65535


class FieldKind(StrEnum):
    """Categorical type of a payload field used by validators and the wizard."""

    STRING = "string"
    INT = "int"
    PORT = "port"
    BOOL = "bool"
    IP = "ip"
    HOSTNAME = "hostname"
    URL = "url"
    PATH = "path"
    INTERFACE = "interface"
    HEX = "hex"
    OS_ID = "os_id"
    JSON_BLOB = "json_blob"
    LIST = "list"
    OPAQUE = "opaque"


class Severity(StrEnum):
    """Severity of a :class:`ValidationIssue`."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True)
class FieldSpec:
    """Declarative description of a payload field.

    Attributes:
        name: Key as it appears in ``payload.json``.
        kind: Categorical :class:`FieldKind` controlling validation and
            coercion behaviour.
        default: Value used when bootstrapping a brand new payload.
        description: One-line plain-language explanation suitable for
            help text and wizard tooltips.
        long_help: Multi-line explanation used by the wizard's tutorial
            mode. Newlines are preserved verbatim.
        example: Concrete example value shown to novices.
        category: Logical grouping (``network``, ``c2``, ``recon``, ``ai``,
            ``credentials``, ``wordlists``, ``email``, ``misc``).
        sensitive: When ``True`` the wizard masks the value in summaries.
        required: When ``True`` an empty/missing value is reported as an
            error rather than a warning.
        allowed: Optional whitelist of acceptable values for enum-like fields.
        min_value: Optional inclusive lower bound for numeric fields.
        max_value: Optional inclusive upper bound for numeric fields.
        custom_validator: Optional callable returning ``None`` when the
            value is valid or a string message when it is not. Runs after
            the kind-based validator.
    """

    name: str
    kind: FieldKind
    default: Any
    description: str
    long_help: str = ""
    example: str = ""
    category: str = "misc"
    sensitive: bool = False
    required: bool = False
    allowed: tuple[Any, ...] | None = None
    min_value: int | None = None
    max_value: int | None = None
    custom_validator: Callable[[Any], str | None] | None = None


@dataclass(frozen=True)
class ValidationIssue:
    """Structured outcome of a single validation check.

    Issues are returned as a list so consumers can render them as a table,
    emit a single warning, or short-circuit on the first error. The
    :attr:`severity` field makes it explicit which issues are advisory and
    which must be addressed before the value can be used.

    Attributes:
        key: Name of the offending field.
        message: Human-readable explanation of the problem.
        severity: One of :class:`Severity`. Callers should treat warnings
            as advisory and errors as blocking.
        value: The raw value that produced the issue. Sensitive fields are
            masked by :func:`format_issue` so logs do not leak credentials.
    """

    key: str
    message: str
    severity: Severity = Severity.WARNING
    value: Any = None


def _validate_string(value: Any) -> str | None:
    if not isinstance(value, str):
        return f"expected string, got {type(value).__name__}"
    return None


def _validate_int(value: Any) -> str | None:
    if isinstance(value, bool):
        return "expected int, got bool"
    if isinstance(value, int):
        return None
    if isinstance(value, str):
        try:
            int(value, 10)
        except ValueError:
            return f"expected integer, got non-numeric string {value!r}"
        return None
    return f"expected int, got {type(value).__name__}"


def _validate_port(value: Any) -> str | None:
    error = _validate_int(value)
    if error:
        return error
    numeric = int(value)
    if not (PORT_MIN <= numeric <= PORT_MAX):
        return f"port must be between {PORT_MIN} and {PORT_MAX}, got {numeric}"
    return None


def _validate_bool(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().lower() in {
        "true",
        "false",
        "yes",
        "no",
        "1",
        "0",
        "on",
        "off",
    }:
        return None
    return f"expected boolean-like value, got {value!r}"


def _validate_ip(value: Any) -> str | None:
    if not isinstance(value, str):
        return f"expected IPv4 string, got {type(value).__name__}"
    if not IPV4_REGEX.match(value):
        return f"{value!r} is not a valid IPv4 address"
    return None


def _validate_hostname(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return f"expected non-empty hostname, got {value!r}"
    if value == "localhost":
        return None
    if IPV4_REGEX.match(value):
        return None
    if not HOSTNAME_REGEX.match(value):
        return f"{value!r} is not a valid hostname"
    return None


def _validate_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return f"expected URL string, got {type(value).__name__}"
    if not URL_REGEX.match(value):
        return f"{value!r} is not a well-formed http(s) URL"
    return None


def _validate_path(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return f"expected non-empty filesystem path, got {value!r}"
    return None


def _validate_interface(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return f"expected non-empty interface name, got {value!r}"
    if not INTERFACE_REGEX.match(value):
        return f"{value!r} is not a valid interface name"
    return None


def _value_preview(value: Any, limit: int = 16) -> str:
    rendered = repr(value)
    return rendered if len(rendered) <= limit else f"{rendered[:limit]}..."


def _validate_hex(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return f"expected hex string, got {_value_preview(value)}"
    if not HEX_REGEX.match(value):
        return f"{_value_preview(value)} is not a hex string ({len(value)} chars)"
    return None


def _validate_os_id(value: Any) -> str | None:
    if str(value).strip() in {"1", "2"}:
        return None
    return f"os_id must be '1' (Linux) or '2' (Windows), got {value!r}"


def _validate_json_blob(value: Any) -> str | None:
    import json

    if not isinstance(value, str):
        return f"expected JSON string, got {type(value).__name__}"
    try:
        json.loads(value)
    except json.JSONDecodeError as exc:
        return f"value is not valid JSON: {exc.msg}"
    return None


def _validate_list(value: Any) -> str | None:
    """Accept a native list or a JSON string encoding one.

    Args:
        value: Raw payload value for the field.

    Returns:
        ``None`` when the value is a well-formed list, otherwise a
        human-readable error message.
    """
    import json

    if isinstance(value, list):
        return None
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return f"expected list or JSON-encoded list, got non-JSON string {value[:60]!r}"
        if isinstance(parsed, list):
            return None
        return f"expected list, got JSON {type(parsed).__name__}"
    return f"expected list, got {type(value).__name__}"


def _coerce_list(raw: Any) -> Any:
    """Normalise a JSON-encoded list string into a native list."""
    import json

    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return raw
        if isinstance(parsed, list):
            return parsed
    return raw


def _validate_opaque(_value: Any) -> str | None:
    return None


def _validate_fraction(value: Any) -> str | None:
    """Validate a probability-like number in the [0, 1] range.

    Args:
        value: Raw payload value (string or number).

    Returns:
        ``None`` when the value parses to a float between 0 and 1,
        otherwise a human-readable message.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return f"expected a number between 0 and 1, got {value!r}"
    if not 0.0 <= number <= 1.0:
        return f"expected a number between 0 and 1, got {value!r}"
    return None


def _validate_c2_tls_verify(value: Any) -> str | None:
    """Validate the ``c2_tls_verify`` mode accepted by ``lazyown``.

    Args:
        value: Raw payload value (bool, or string mode / CA path).

    Returns:
        ``None`` when valid, otherwise a human-readable message.
    """
    if isinstance(value, bool):
        return None
    if not isinstance(value, str):
        return f"expected string mode or bool, got {type(value).__name__}"
    if value.strip().lower() in {"", "auto", "true", "false"}:
        return None
    import os

    if os.path.isfile(value):
        return None
    return f"{value!r} is not auto, true, false, or an existing CA bundle path"


_KIND_VALIDATORS: Mapping[FieldKind, Callable[[Any], str | None]] = {
    FieldKind.STRING: _validate_string,
    FieldKind.INT: _validate_int,
    FieldKind.PORT: _validate_port,
    FieldKind.BOOL: _validate_bool,
    FieldKind.IP: _validate_ip,
    FieldKind.HOSTNAME: _validate_hostname,
    FieldKind.URL: _validate_url,
    FieldKind.PATH: _validate_path,
    FieldKind.INTERFACE: _validate_interface,
    FieldKind.HEX: _validate_hex,
    FieldKind.OS_ID: _validate_os_id,
    FieldKind.JSON_BLOB: _validate_json_blob,
    FieldKind.LIST: _validate_list,
    FieldKind.OPAQUE: _validate_opaque,
}


def _coerce_int(raw: Any) -> Any:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped and (stripped[0] in "+-" and stripped[1:].isdigit() or stripped.isdigit()):
            try:
                return int(stripped, 10)
            except ValueError:
                return raw
    return raw


def _coerce_bool(raw: Any) -> Any:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in {"true", "yes", "on", "1"}:
            return True
        if lowered in {"false", "no", "off", "0"}:
            return False
    return raw


_KIND_COERCERS: Mapping[FieldKind, Callable[[Any], Any]] = {
    FieldKind.INT: _coerce_int,
    FieldKind.PORT: _coerce_int,
    FieldKind.BOOL: _coerce_bool,
    FieldKind.LIST: _coerce_list,
}


def _spec(
    name: str,
    kind: FieldKind,
    default: Any,
    description: str,
    *,
    long_help: str = "",
    example: str = "",
    category: str = "misc",
    sensitive: bool = False,
    required: bool = False,
    allowed: Iterable[Any] | None = None,
    min_value: int | None = None,
    max_value: int | None = None,
    custom_validator: Callable[[Any], str | None] | None = None,
) -> FieldSpec:
    return FieldSpec(
        name=name,
        kind=kind,
        default=default,
        description=description,
        long_help=long_help.strip(),
        example=example,
        category=category,
        sensitive=sensitive,
        required=required,
        allowed=tuple(allowed) if allowed is not None else None,
        min_value=min_value,
        max_value=max_value,
        custom_validator=custom_validator,
    )


SCHEMA: dict[str, FieldSpec] = {
    spec.name: spec
    for spec in (
        _spec(
            "rhost",
            FieldKind.IP,
            "10.0.0.1",
            "Target IP address (the machine you are testing).",
            long_help=(
                "Every recon, exploit and credential command reads rhost as the "
                "default target. You can override it per-command with --target, "
                "but setting it here once saves a lot of typing. Examples include "
                "HackTheBox addresses like 10.10.11.5 or a local lab 192.168.56.10."
            ),
            example="10.10.11.5",
            category="network",
            required=True,
        ),
        _spec(
            "lhost",
            FieldKind.IP,
            "127.0.0.1",
            "Your attacker IP on the target network (tun0/eth0).",
            long_help=(
                "Used as the listener address for reverse shells, the C2 server "
                "bind address, and as the source IP for some scans. On a VPN "
                "engagement this is your tun0 address; on a local lab it is the "
                "interface that can reach the target."
            ),
            example="10.10.14.20",
            category="network",
            required=True,
        ),
        _spec(
            "rport",
            FieldKind.PORT,
            5555,
            "Default target port (rare; most commands derive it from scans).",
            category="network",
        ),
        _spec(
            "lport",
            FieldKind.PORT,
            5555,
            "Default listener port for reverse shells.",
            example="9001",
            category="network",
        ),
        _spec(
            "listener", FieldKind.PORT, 7777, "Auxiliary listener port (file delivery, ad-hoc nc).", category="network"
        ),
        _spec(
            "reverse_shell_port",
            FieldKind.PORT,
            6666,
            "Default reverse-shell port for payload generators.",
            category="network",
        ),
        _spec("proxy_port", FieldKind.PORT, 8888, "Local HTTP proxy port (Burp/ZAP integration).", category="network"),
        _spec(
            "stage_token",
            FieldKind.STRING,
            "",
            "Diskless staging token for the BlackSandBeacon /stage/ endpoints (Bearer auth).",
            long_help=(
                "Shared secret the fileless stager presents to pull the "
                "beacon ELF and its runtime config from the C2 staging "
                "channel. Shipped empty: bsb_stage generates and persists "
                "a random token on first use. Anyone holding it can fetch "
                "the staged implant, so rotate it per engagement."
            ),
            category="c2",
            sensitive=True,
        ),
        _spec(
            "device",
            FieldKind.INTERFACE,
            "wlan0",
            "Network interface facing the target.",
            example="tun0",
            category="network",
        ),
        _spec(
            "spoof_ip", FieldKind.IP, "185.199.110.153", "Spoofed source IP for decoy/idle scans.", category="network"
        ),
        _spec(
            "startip",
            FieldKind.IP,
            "10.10.11.1",
            "Inclusive lower bound of the network discovery range.",
            category="network",
        ),
        _spec(
            "endip",
            FieldKind.IP,
            "10.10.11.255",
            "Inclusive upper bound of the network discovery range.",
            category="network",
        ),
        _spec(
            "targets",
            FieldKind.LIST,
            [],
            "Active target list (hosts or CIDRs) shared by the CLI and the MCP tools.",
            long_help=(
                "Each entry is a host, an IP or a CIDR the operator authorized. "
                "The daemon focus tools, the MCP target pickers and the "
                "session-state sync read it; scope enforcement still gates "
                "every offensive command."
            ),
            category="network",
        ),
        _spec(
            "domain",
            FieldKind.HOSTNAME,
            "localhost",
            "Target virtual host / DNS name.",
            long_help=(
                "Needed when the web application uses Host-header routing, when "
                "you are kerberos-roasting against an Active Directory domain, "
                "and by every command that emits HTTP requests."
            ),
            example="target.htb",
            category="network",
        ),
        _spec(
            "subdomain", FieldKind.STRING, "dc01", "Target subdomain (DC name or web subdomain).", category="network"
        ),
        _spec("url", FieldKind.URL, "http://VariaType.htb", "Base URL for HTTP-centric commands.", category="network"),
        _spec(
            "method",
            FieldKind.STRING,
            "POST",
            "Default HTTP verb for crafted requests.",
            allowed=("GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"),
            category="network",
        ),
        _spec(
            "headers",
            FieldKind.JSON_BLOB,
            '{"Content-Type": "application/json"}',
            "Default request headers (JSON string).",
            category="network",
        ),
        _spec(
            "params",
            FieldKind.JSON_BLOB,
            '{"param1": "LAZYFUZZ"}',
            "Default query-string params (JSON string).",
            category="network",
        ),
        _spec(
            "data",
            FieldKind.JSON_BLOB,
            '{"key": "LAZYFUZZ"}',
            "Default form-encoded body (JSON string).",
            category="network",
        ),
        _spec(
            "json_data",
            FieldKind.JSON_BLOB,
            '{"json_key": "json_value"}',
            "Default JSON request body (JSON string).",
            category="network",
        ),
        _spec(
            "headers_file", FieldKind.PATH, "modules/headers.json", "Optional headers payload file.", category="network"
        ),
        _spec("data_file", FieldKind.PATH, "modules/data.json", "Optional body payload file.", category="network"),
        _spec(
            "params_file", FieldKind.PATH, "modules/params.json", "Optional params payload file.", category="network"
        ),
        _spec(
            "json_data_file",
            FieldKind.PATH,
            "modules/json_data.json",
            "Optional JSON body payload file.",
            category="network",
        ),
        _spec(
            "hide_code",
            FieldKind.INT,
            404,
            "HTTP status code to hide in fuzzing output.",
            min_value=100,
            max_value=599,
            category="network",
        ),
        _spec("field", FieldKind.STRING, "page", "Default form field name for fuzzers.", category="network"),
        _spec(
            "os_id",
            FieldKind.OS_ID,
            "1",
            "Target operating system: 1 = Linux, 2 = Windows.",
            long_help=(
                "Drives which post-exploitation tools the framework suggests. "
                "Set automatically by `ping` based on TTL; you only need to set "
                "it manually if you are skipping the ping step."
            ),
            example="1",
            allowed=("1", "2"),
            category="recon",
            required=True,
        ),
        _spec(
            "c2_port",
            FieldKind.PORT,
            4444,
            "TCP port the C2 listener binds to.",
            example="4444",
            category="c2",
        ),
        _spec(
            "http_port",
            FieldKind.PORT,
            8080,
            "TCP port for the plain-HTTP C2 lab listener (stage file delivery).",
            example="8080",
            category="c2",
        ),
        _spec(
            "c2_user",
            FieldKind.STRING,
            "LazyOwn",
            "C2 operator username (HTTP basic auth).",
            category="c2",
            sensitive=True,
        ),
        _spec(
            "c2_pass",
            FieldKind.STRING,
            "LazyOwn",
            "C2 operator password (HTTP basic auth).",
            category="c2",
            sensitive=True,
        ),
        _spec(
            "rotate_c2_creds_on_boot",
            FieldKind.BOOL,
            False,
            "Generate fresh C2 operator credentials on each C2 boot.",
            long_help=(
                "When true, lazyc2 regenerates the operator basic-auth "
                "credentials (c2_user and c2_pass) every time the C2 starts, "
                "so a leaked or reused password never persists across runs. "
                "When false the configured credentials are kept unchanged."
            ),
            example="true",
            category="c2",
        ),
        _spec(
            "c2_malleable_route",
            FieldKind.STRING,
            "/api/v1/",
            "URI prefix used by beacons when polling the C2 server.",
            long_help=(
                "Beacons append a per-host id to this prefix. Change it to "
                "match a malleable profile if you need to blend into a "
                "specific environment's traffic."
            ),
            example="/api/v2/sessions/",
            category="c2",
        ),
        _spec("user_agent_win", FieldKind.STRING, "", "User-Agent string for Windows beacons.", category="c2"),
        _spec("user_agent_lin", FieldKind.STRING, "", "User-Agent string for Linux beacons.", category="c2"),
        _spec("user_agent_1", FieldKind.STRING, "", "Decoy User-Agent slot 1.", category="c2"),
        _spec("user_agent_2", FieldKind.STRING, "", "Decoy User-Agent slot 2.", category="c2"),
        _spec("user_agent_3", FieldKind.STRING, "", "Decoy User-Agent slot 3.", category="c2"),
        _spec("url_traffic_1", FieldKind.URL, "https://www.youtube.com", "Decoy traffic URL slot 1.", category="c2"),
        _spec("url_traffic_2", FieldKind.URL, "https://www.youtube.com", "Decoy traffic URL slot 2.", category="c2"),
        _spec("url_traffic_3", FieldKind.URL, "https://www.youtube.com", "Decoy traffic URL slot 3.", category="c2"),
        _spec(
            "sleep",
            FieldKind.INT,
            6,
            "Seconds between beacon check-ins.",
            min_value=1,
            max_value=3600,
            category="c2",
        ),
        _spec(
            "sleep_start",
            FieldKind.INT,
            333,
            "Seconds the autonomous loop waits before its first action.",
            long_help=(
                "Gives the C2 listener and scanners time to boot before the "
                "autonomous loop fires its first recommendation. Lowering this "
                "below 60 may cause the daemon to act before nmap returns."
            ),
            min_value=10,
            max_value=86400,
            category="c2",
        ),
        _spec(
            "rat_key",
            FieldKind.HEX,
            "",
            "Beacon HMAC signing key (X-Signature) shared with the rebuilt implant.",
            long_help=(
                "Must be 64 hex characters (32 bytes). Shipped empty: the "
                "framework generates and persists a random key the first "
                "time the C2 or the implant builder needs it, so beacons "
                "are never signed with a secret that is public knowledge."
            ),
            category="c2",
            sensitive=True,
        ),
        _spec("enable_c2_implant_debug", FieldKind.BOOL, "True", "Verbose beacon logging.", category="c2"),
        _spec("enable_c2_debug", FieldKind.BOOL, False, "Run the C2 dashboard with debug logging.", category="c2"),
        _spec(
            "loop_triage_enabled",
            FieldKind.BOOL,
            False,
            "Order the multi-target loop queue easy-first with stop-loss.",
            long_help=(
                "When true, LazyLoopEngine.drain_queue uses the difficulty "
                "triage scheduler (modules.loop.triage_scheduler): targets are "
                "drained easy-first, partial solves are salvaged first near a "
                "deadline, and targets that exhaust their attempt budget "
                "without progress are abandoned (stop-loss). Default keeps "
                "plain FIFO draining."
            ),
            category="ai",
        ),
        _spec(
            "loop_blindspot_enabled",
            FieldKind.BOOL,
            False,
            "Review graph blindspots into planner hints when the loop stalls.",
            long_help=(
                "When true, LazyLoopEngine.run_round runs the blindspot "
                "review (modules.lazy_blindspot) whenever the planner "
                "proposed no new intents, at most once every ten rounds. "
                "The review is one LLM pass over the task goal and graph "
                "context that asks what the campaign is overlooking; every "
                "finding becomes a hint the planner reads next round. "
                "Default keeps the review off."
            ),
            category="ai",
        ),
        _spec(
            "c2_daily_limit", FieldKind.STRING, "1000 per day", "C2 auth brute-force daily threshold.", category="c2"
        ),
        _spec(
            "c2_hour_limit", FieldKind.STRING, "200 per hour", "C2 auth brute-force hourly threshold.", category="c2"
        ),
        _spec(
            "c2_login_limit",
            FieldKind.STRING,
            "10 per minute",
            "Flask-Limiter rate applied to C2 login failures.",
            long_help=(
                "Same syntax as c2_daily_limit/c2_hour_limit: a "
                "flask-limiter rate string such as '10 per minute'. The "
                "login endpoint consumes it directly; it is not a bare "
                "counter."
            ),
            example="10 per minute",
            category="c2",
        ),
        _spec(
            "beacon_scan_ports",
            FieldKind.LIST,
            [22, 80, 443, 445, 3389, 8080, 8443],
            "Ports the beacon scans when it collects the target posture.",
            category="c2",
        ),
        _spec(
            "c2_tls_verify",
            FieldKind.STRING,
            "auto",
            "CLI-to-C2 HTTPS verification mode for operator channels.",
            long_help=(
                "auto (default) pins the repository cert.pem as the trust "
                "anchor for every CLI-to-C2 HTTPS request. true uses the "
                "system CA store, false disables verification, and any "
                "other value is treated as the path to a CA bundle."
            ),
            example="auto",
            category="c2",
            custom_validator=_validate_c2_tls_verify,
        ),
        _spec(
            "c2_metrics_token",
            FieldKind.STRING,
            "",
            "Bearer token required to scrape /metrics from a remote Prometheus.",
            long_help=(
                "When empty, /metrics only answers requests from loopback "
                "or authenticated operators. Set a token to let a remote "
                "Prometheus scrape it with "
                "'Authorization: Bearer <c2_metrics_token>'."
            ),
            example="opaque-random-32-hex",
            category="c2",
            sensitive=True,
        ),
        _spec(
            "run_in_memory",
            FieldKind.BOOL,
            False,
            "Execute implant loaders without dropping artifacts to disk.",
            category="evasion",
        ),
        _spec(
            "enable_chainmode",
            FieldKind.BOOL,
            False,
            "Allow the interactive chain-mode menu in the CLI.",
            category="cli",
        ),
        _spec(
            "debug",
            FieldKind.BOOL,
            False,
            "Enable DEBUG-level logging so silently swallowed UX failures are visible.",
            long_help=(
                "When enabled, exceptions swallowed by post-command hooks, "
                "first-run setup, and auto-crypto are written to the session "
                "log files with full tracebacks."
            ),
            example="False",
            category="cli",
        ),
        _spec(
            "enable_cloudflare", FieldKind.BOOL, False, "Route C2 traffic through Cloudflare redirector.", category="c2"
        ),
        _spec("enable_telegram_c2", FieldKind.BOOL, False, "Enable the Telegram C2 bot channel.", category="c2"),
        _spec("enable_discord_c2", FieldKind.BOOL, False, "Enable the Discord C2 bot channel.", category="c2"),
        _spec(
            "telegram_token",
            FieldKind.STRING,
            "",
            "Telegram bot token for the Telegram C2 channel.",
            example="123456789:AA*************************************************",
            category="c2",
            sensitive=True,
        ),
        _spec(
            "discord_token",
            FieldKind.STRING,
            "",
            "Discord bot token for the Discord C2 channel.",
            example="********.***************.*******************",
            category="c2",
            sensitive=True,
        ),
        _spec("enable_ia", FieldKind.BOOL, False, "Let the C2 bot channels answer with LLM assistance.", category="ai"),
        _spec("enable_deepseek", FieldKind.BOOL, False, "Prefer the DeepSeek backend for the AI stack.", category="ai"),
        _spec(
            "enable_nc", FieldKind.BOOL, False, "Treat `nc` usage flags in the banner tips as enabled.", category="cli"
        ),
        _spec(
            "c2_fallback_urls",
            FieldKind.STRING,
            "",
            "Comma-separated disposable redirector URLs injected into the Go beacon fallback list.",
            example="https://abc.trycloudflare.com,https://xyz.trycloudflare.com",
            category="c2",
        ),
        _spec(
            "sandboxed",
            FieldKind.BOOL,
            False,
            "Run LazyOwn inside a Docker sandbox (set to true for air-gapped or isolated environments).",
            category="infrastructure",
        ),
        _spec("binary_name", FieldKind.STRING, "curl", "Stub binary name produced by build helpers.", category="c2"),
        _spec(
            "aes_key",
            FieldKind.HEX,
            "",
            "AES-256 key used to encrypt C2 traffic and beacon payloads.",
            long_help=(
                "Must be exactly 64 hex characters (32 bytes after decode). "
                "When empty, the framework loads or generates one under "
                "sessions/key.aes. The resolved value is exposed as "
                "self.params['aes_key'] and self.aes_key for use throughout "
                "the framework (CLI, C2, MCP, and lazyaddons via {{aes_key}} "
                "template substitution)."
            ),
            example="82e672ae054aa4de6f042c888111686a82e672ae054aa4de6f042c888111686a",
            category="c2",
            sensitive=True,
            min_value=0,
            max_value=0,
            custom_validator=lambda v: (
                None
                if (
                    isinstance(v, str) and (v == "" or (len(v) == 64 and all(c in "0123456789abcdefABCDEF" for c in v)))
                )
                else "aes_key must be 64 hex characters (32 bytes) or empty"
            ),
        ),
        _spec(
            "c2_allowed_origins",
            FieldKind.STRING,
            "",
            "Comma-separated list of origins allowed to talk to the C2 web layer.",
            long_help=(
                "In PROD, the C2 web layer refuses to start when this is empty. "
                "In DEV, the framework falls back to https://{lhost}. The "
                "wildcard '*' is never accepted; the token is dropped from "
                "any CSV value before resolution."
            ),
            example="https://c2.example,https://ops.example",
            category="c2",
        ),
        _spec(
            "c2_csrf_enabled",
            FieldKind.BOOL,
            "True",
            "Require a CSRF token on every mutating operator request.",
            category="c2",
        ),
        _spec(
            "c2_register_limit",
            FieldKind.STRING,
            "5 per minute",
            "Flask-Limiter rate applied to the /register endpoint.",
            category="c2",
        ),
        _spec(
            "c2_open_registration",
            FieldKind.BOOL,
            "False",
            "Allow new operator accounts to self-register on the C2 web UI.",
            long_help=(
                "Disabled by default: new operators are created by an admin "
                "through the user management panel. When enabled, new "
                "registrants always get the default viewer role (read-only; "
                "an admin promotes them)."
            ),
            example="False",
            category="c2",
        ),
        _spec(
            "c2_decoy_mode",
            FieldKind.STRING,
            "page",
            "Behaviour for requests coming from non-operator IPs: page, deny or off.",
            long_help=(
                "page (default) serves a fake decoy page, deny returns HTTP "
                "403, off disables the check entirely so operators can reach "
                "the dashboard from any machine."
            ),
            example="page",
            category="c2",
        ),
        _spec(
            "c2_require_beacon_hmac",
            FieldKind.BOOL,
            "True",
            "Require a valid HMAC (X-Signature) on every beacon poll and result POST.",
            long_help=(
                "When enabled, /command/<client_id> GET polls and result "
                "POSTs without a valid X-Signature header derived from "
                "rat_key are rejected, preventing command-queue spoofing "
                "and result forgery from hosts that reach the C2. Becons "
                "rebuilt without a signing key fail until the operator "
                "explicitly sets c2_require_beacon_hmac=false."
            ),
            example="True",
            category="c2",
        ),
        _spec(
            "c2_token_auth_enabled",
            FieldKind.BOOL,
            "False",
            "Require the backend-issued session token on operator API requests (estorides-style gate).",
            long_help=(
                "Second factor on top of Basic auth: the C2 mints a random "
                "session token at boot (memory-only, rotated every "
                "restart, TTL 12h), operators exchange credentials for it "
                "once via POST /api/auth/token or the c2token command, "
                "and gated requests must present it as "
                "Authorization: Bearer, X-LazyOwn-Token or the "
                "lazyown_c2_session cookie. Beacon transports (HMAC "
                "signed), the login flow and static assets stay exempt, "
                "so a leaked .c2_credentials.txt alone cannot reach the "
                "API without a fresh exchange."
            ),
            example="False",
            category="c2",
        ),
        _spec(
            "cloud_exfil",
            FieldKind.OPAQUE,
            {},
            "Cloud exfiltration section (provider, tokens, queue directory).",
            long_help=(
                "Free-form section managed by the cloud exfil provider "
                "surfaces: enabled, provider (dropbox, gdrive, onedrive), "
                "per-provider tokens and queue_dir. Tokens are operator "
                "supplied and never hardcoded; the queue drains to the "
                "configured provider when it is reachable."
            ),
            example='{"enabled": false, "provider": "dropbox", "queue_dir": "sessions/exfil_queue"}',
            category="exfil",
        ),
        _spec(
            "auto_privesc_on_checkin",
            FieldKind.BOOL,
            "False",
            "Queue the OS-appropriate linpeas/winpeas one-liner on the first beacon check-in.",
            long_help=(
                "Disabled by default so the beacon cadence stays "
                "operator-paced. When enabled the C2 queues the privesc "
                "scan command for a beacon the first time it polls."
            ),
            example="False",
            category="c2",
        ),
        _spec(
            "auto_pwn_stealth",
            FieldKind.STRING,
            "low",
            "Default stealth level for auto_pwn runs: low, medium, high or paranoid.",
            long_help=(
                "Read by the autonomous exploitation engine and the auto_pwn "
                "command when --stealth is not passed on the command line. "
                "Each level trades speed for noise: low scans fast with no "
                "delays, paranoid rate-limits probes and fragments packets."
            ),
            example="low",
            allowed=("low", "medium", "high", "paranoid"),
            category="exploit",
        ),
        _spec(
            "auto_pwn_enable_pivot",
            FieldKind.BOOL,
            "False",
            "Auto-pivot after a successful auto_pwn exploitation.",
            long_help=(
                "Equivalent to passing --pivot on every auto_pwn run. When a "
                "foothold is obtained the engine enumerates the target's "
                "subnets and builds the pivot routing chain."
            ),
            example="False",
            category="exploit",
        ),
        _spec(
            "auto_pwn_enable_privesc",
            FieldKind.BOOL,
            "False",
            "Attempt privilege escalation after a successful auto_pwn foothold.",
            long_help=(
                "Equivalent to passing --privesc on every auto_pwn run. The "
                "engine chains local privesc techniques against the first "
                "shell session obtained."
            ),
            example="False",
            category="exploit",
        ),
        _spec(
            "auto_pwn_cover_all",
            FieldKind.BOOL,
            "False",
            "Run auto_pwn in coverage mode: attempt every ranked vector.",
            long_help=(
                "Equivalent to passing --all on every auto_pwn run. In "
                "coverage mode the engine does not stop at the first shell: "
                "it exercises and records every vector up to "
                "auto_pwn_coverage_max_vectors so gyms learn all paths."
            ),
            example="False",
            category="exploit",
        ),
        _spec(
            "auto_pwn_foothold_cap",
            FieldKind.INT,
            8,
            "Max exploit attempts auto_pwn makes in foothold mode.",
            long_help=(
                "Caps the ranked candidates attempted when coverage mode is "
                "off, before a shell is obtained. Raise it for noisy targets "
                "with many services."
            ),
            example="8",
            min_value=1,
            max_value=200,
            category="exploit",
        ),
        _spec(
            "auto_pwn_coverage_max_vectors",
            FieldKind.INT,
            80,
            "Max exploit vectors auto_pwn attempts in coverage mode (--all).",
            long_help=(
                "Hard ceiling for a coverage run so a gym matrix cannot run "
                "forever against a target with an unusually rich surface."
            ),
            example="80",
            min_value=1,
            max_value=500,
            category="exploit",
        ),
        _spec(
            "auto_pwn_vector_timeout_sec",
            FieldKind.INT,
            45,
            "Wall-clock timeout (seconds) per exploit vector in coverage mode.",
            long_help=(
                "A vector that blocks (a reverse-shell trigger waiting on a "
                "callback that never arrives) is abandoned after this many "
                "seconds so the traversal continues to the remaining paths."
            ),
            example="45",
            min_value=5,
            max_value=3600,
            category="exploit",
        ),
        _spec(
            "auto_pwn_retry_budget_sec",
            FieldKind.INT,
            180,
            "Wall-clock budget (seconds) for the credential-aware exploit retry.",
            long_help=(
                "Bounds re-exploitation with captured credentials so a long "
                "spray cannot hang the post-exploitation stage."
            ),
            example="180",
            min_value=10,
            max_value=86400,
            category="exploit",
        ),
        _spec(
            "auto_pwn_confidence_floor",
            FieldKind.OPAQUE,
            "0.65",
            "Minimum confidence (0-1) a curated atomic vector needs to rank.",
            long_help=(
                "Curated exploits/*.yaml vectors matched by service name start "
                "at this confidence when the spec declares none of its own."
            ),
            example="0.65",
            custom_validator=_validate_fraction,
            category="exploit",
        ),
        _spec(
            "auto_pwn_port_confidence",
            FieldKind.OPAQUE,
            "0.9",
            "Confidence (0-1) granted to curated vectors matched by open port.",
            long_help=(
                "Port-matched bind-shell/backdoor vectors (exec_shell_port) "
                "start at this confidence when the spec declares none."
            ),
            example="0.9",
            custom_validator=_validate_fraction,
            category="exploit",
        ),
        _spec(
            "auto_discover_on_checkin",
            FieldKind.BOOL,
            "False",
            "Queue one discover: sweep on the first beacon check-in.",
            long_help=(
                "Disabled by default so the beacon cadence stays "
                "operator-paced. When enabled the C2 queues a single "
                "discover: sweep per beacon on its first check-in."
            ),
            example="False",
            category="c2",
        ),
        _spec(
            "session_magic",
            FieldKind.OPAQUE,
            "",
            "Session activation string baked into rebuilt implants (rotated per session).",
            long_help=(
                "Replaces the fixed author-identifying magic string in the "
                "listeners and the lab agent. Shipped empty: it is "
                "generated randomly at C2 boot and rotated by clean, so it "
                "is never a reusable signature."
            ),
            category="c2",
            sensitive=True,
        ),
        _spec(
            "rotate_keys_on_boot",
            FieldKind.BOOL,
            "True",
            "Rotate aes_key, rat_key and session_magic on every C2 boot and clean.",
            long_help=(
                "Session-scoped secrets: every engagement gets fresh "
                "random keys, artifacts built in the session stop working "
                "after a rotation and must be rebuilt, matching the "
                "operational assumption that old implants are burned."
            ),
            example="True",
            category="c2",
        ),
        _spec(
            "proxy_autostart",
            FieldKind.BOOL,
            "True",
            "Start the recorder proxy automatically with auto_loop.",
            long_help=(
                "When enabled the LazyProxy instance starts alongside the "
                "autonomous loop and the proxy dashboard, so traffic "
                "recording never has to be started by hand."
            ),
            example="True",
            category="c2",
        ),
        _spec(
            "sudo_graphical",
            FieldKind.BOOL,
            "True",
            "Ask for the sudo password through a graphical dialog with LazyNmap.",
            long_help=(
                "When enabled and no passwordless sudo is available, LazyNmap "
                "prompts for the sudo password through an askpass helper "
                "(ksshaskpass, ssh-askpass, zenity or yad) instead of the "
                "terminal. Ignored by the unattended loop."
            ),
            example="True",
            category="c2",
        ),
        _spec(
            "proxy_gc_days",
            FieldKind.INT,
            30,
            "Days after which recorded proxy sessions are garbage collected.",
            long_help=("Recorded proxy sessions older than this many days are compacted out during proxy startup."),
            example="30",
            category="c2",
            min_value=1,
            max_value=365,
        ),
        _spec(
            "proxy_upstream",
            FieldKind.URL,
            "",
            "Optional upstream proxy the recorder proxy forwards through.",
            long_help=(
                "When set, the recorder proxy chains every request through "
                "this upstream HTTP(S) proxy instead of reaching the "
                "target network directly."
            ),
            example="http://127.0.0.1:8118",
            category="c2",
        ),
        _spec(
            "browser_sync_enabled",
            FieldKind.BOOL,
            "True",
            "Start the browser cookie sync receiver alongside the loop.",
            long_help=(
                "The receiver accepts cookie and fingerprint pushes from the "
                "LazyOwn browser extension (browser_sync_extension/) on a "
                "loopback port with a runtime token, so the recorder proxy "
                "can replay the operator's real browser session."
            ),
            example="True",
            category="c2",
        ),
        _spec(
            "browser_sync_port",
            FieldKind.INT,
            8898,
            "Loopback port of the browser cookie sync receiver.",
            long_help=(
                "Local port where the extension pushes the cookie store; "
                "binds only on 127.0.0.1 and requires the runtime token."
            ),
            example="8898",
            category="c2",
            min_value=1,
            max_value=65535,
        ),
        _spec(
            "browser_sync_inject",
            FieldKind.BOOL,
            "True",
            "Inject synced browser cookies and fingerprint headers into proxied traffic.",
            long_help=(
                "When enabled every request forwarded by the recorder proxy "
                "(auto_loop, apt_chain, auto_pwn and anything routed through "
                "it) carries the synced cookies, User-Agent and client hints, "
                "plus the Burp-style Match and Replace rules from "
                "sessions/browser_sync/rules.json."
            ),
            example="True",
            category="c2",
        ),
        _spec(
            "max_concurrent",
            FieldKind.INT,
            0,
            "Maximum distinct targets the autonomous loop works at once.",
            long_help=(
                "0 disables admission control (one target at a time); any "
                "positive value caps the number of concurrently worked "
                "targets in the loop."
            ),
            example="0",
            category="c2",
            min_value=0,
            max_value=64,
        ),
        _spec(
            "gym_cleanup_on_exit",
            FieldKind.BOOL,
            "True",
            "Stop lab and range containers when the shell exits.",
            long_help=(
                "When enabled, an atexit hook stops every running lab "
                "scenario and cyber range container so no vulnerable "
                "machines are left running after the session."
            ),
            example="True",
            category="c2",
        ),
        _spec(
            "sleep_jit_enabled",
            FieldKind.BOOL,
            "True",
            "Enable random jitter on beacon sleep intervals in the implant.",
            long_help=(
                "When enabled, the implant applies a random jitter "
                "percentage taken between sleep_jit_pct_min and "
                "sleep_jit_pct_max to every beacon sleep."
            ),
            example="True",
            category="c2",
        ),
        _spec(
            "sleep_jit_pct_min",
            FieldKind.INT,
            30,
            "Lower bound of the random beacon jitter percentage.",
            long_help=(
                "Lower bound (percent) for the randomized jitter applied "
                "to each sleep interval when sleep_jit_enabled is true."
            ),
            example="30",
            category="c2",
            min_value=0,
            max_value=95,
        ),
        _spec(
            "sleep_jit_pct_max",
            FieldKind.INT,
            60,
            "Upper bound of the random beacon jitter percentage.",
            long_help=(
                "Upper bound (percent) for the randomized jitter applied "
                "to each sleep interval when sleep_jit_enabled is true."
            ),
            example="60",
            category="c2",
            min_value=0,
            max_value=100,
        ),
        _spec(
            "sleep_activation_delay_min",
            FieldKind.STRING,
            "0s",
            "Minimum random activation delay before the first beacon poll.",
            long_help=(
                "Go duration between 1ms and 20h (for example 5m, 2h30m, "
                "20h). The implant waits a random duration between min and "
                "max before its first poll so artifacts do not light up "
                "the moment they land."
            ),
            example="0s",
            category="c2",
        ),
        _spec(
            "sleep_activation_delay_max",
            FieldKind.STRING,
            "0s",
            "Maximum random activation delay before the first beacon poll.",
            long_help=(
                "Go duration between 1ms and 20h. Must be greater than or "
                "equal to sleep_activation_delay_min. Use it to spread the "
                "first contact of a deployed fleet across hours."
            ),
            example="0s",
            category="c2",
        ),
        _spec(
            "persistence_cron_schedule",
            FieldKind.STRING,
            "*/5 * * * *",
            "crontab schedule the persist: verb installs on Linux targets.",
            long_help=(
                "Five-field cron expression. The old hard-coded every-minute "
                "schedule was a detection giveaway; pick a cadence that "
                "matches the environment (for example */15 * * * * or "
                "0 */4 * * *)."
            ),
            example="*/5 * * * *",
            category="c2",
        ),
        _spec(
            "persistence_service_name",
            FieldKind.STRING,
            "sysmaint",
            "systemd/LaunchAgent service name the persist: verb installs.",
            long_help=(
                "Bland name for the persistence unit. Avoid anything that "
                "reads as a compromise; match the naming style of the "
                "target environment."
            ),
            example="sysmaint",
            category="c2",
        ),
        _spec(
            "c2_api_command_allowlist",
            FieldKind.STRING,
            "ping,set,show,help,status,sessions,sitrep,gets,get,downloader,getosession,osession,setar,getar,session,clean",
            "Comma-separated first-token allowlist for /api/run.",
            long_help=(
                "Every command reaching the LazyOwn shell through /api/run "
                "must start with one of these tokens; shell metacharacters "
                "are always rejected regardless of the allowlist."
            ),
            example="ping,set,show,status",
            category="c2",
        ),
        _spec(
            "c2_trusted_proxy_count",
            FieldKind.INT,
            0,
            "Number of trusted reverse proxies in front of the C2.",
            long_help=(
                "When greater than zero, the C2 parses X-Forwarded-For "
                "right-to-left and skips this many hops before trusting the "
                "leftmost address. Zero disables header parsing entirely."
            ),
            min_value=0,
            max_value=8,
            category="c2",
        ),
        _spec(
            "c2_operator_ip_allowlist",
            FieldKind.STRING,
            "127.0.0.1",
            "Comma-separated IPs allowed to access operator-only routes.",
            category="c2",
        ),
        _spec(
            "c2_reverse_shell_password",
            FieldKind.STRING,
            "",
            "Password required to trigger the /lazyos reverse shell.",
            long_help=(
                "Must be at least 12 characters when set. When empty, the "
                "framework generates a cryptographically random 32-char hex "
                "token at startup and logs a WARNING. "
                "Set this in payload.json to silence the warning and use a "
                "persistent password."
            ),
            example="please-change-me-12+chars",
            category="c2",
            sensitive=True,
        ),
        _spec(
            "c2_max_upload_size_mb",
            FieldKind.INT,
            10,
            "Maximum upload size in megabytes enforced by the C2 web layer.",
            min_value=1,
            max_value=1024,
            category="c2",
        ),
        _spec(
            "beacon_http_transport",
            FieldKind.BOOL,
            "False",
            "Bootstrap Linux beacons over the C2 HTTP listener (legacy labs).",
            long_help=(
                "Metasploitable 2 ships an OpenSSL that cannot negotiate the "
                "C2 TLS listener. The same Flask app also listens on "
                "http_port; enabling this stages the Linux beacon config and "
                "fallback one-liner on that plaintext listener. Operator API "
                "calls remain on HTTPS. Default off."
            ),
            category="c2",
        ),
        _spec(
            "c2_legacy_tls",
            FieldKind.BOOL,
            "False",
            "Accept TLS 1.0/1.1 clients (legacy lab targets only).",
            long_help=(
                "Metasploitable 2 and similarly old guests ship an OpenSSL "
                "that cannot negotiate TLS 1.2. Enable this only for an "
                "isolated engagement lab; it lowers the listener TLS floor "
                "to TLS 1.0 with security level 0. Default off."
            ),
            category="c2",
        ),
        _spec(
            "c2_https_redirect",
            FieldKind.BOOL,
            "True",
            "Force HTTP -> HTTPS redirect in PROD (no-op in DEV).",
            category="c2",
        ),
        _spec(
            "api_key",
            FieldKind.STRING,
            "your_api_key_here",
            "Groq API key (free tier available at console.groq.com).",
            long_help=(
                "Key slot used by the groq backend and by the cloud leg of "
                "the auto backend. Enables AI-powered command suggestions, "
                "the phishing copy generator, and the vulnerability analyst. "
                "The framework degrades gracefully when missing — only "
                "cloud AI features turn off."
            ),
            example="gsk_********************************",
            category="ai",
            sensitive=True,
        ),
        _spec(
            "llm_backend",
            FieldKind.STRING,
            DEFAULT_BACKEND,
            "LLM provider used by every AI assistant in the framework.",
            long_help=(
                "Single source of truth for provider selection. Every bot "
                "(C2 dashboard, Slack, Telegram, Discord) and the ai CLI "
                "command resolve their backend through "
                "modules.llm_factory from this key. Use auto to try the "
                "cloud provider first and fall back to local Ollama."
            ),
            example="ollama",
            category="ai",
            allowed=tuple(SUPPORTED_BACKENDS),
        ),
        _spec(
            "llm_key_pool",
            FieldKind.OPAQUE,
            [],
            "Extra LLM API keys rotated round-robin on quota exhaustion.",
            long_help=(
                "A flat list of extra keys for the default cloud backend "
                "(groq), or a mapping {backend: [keys, ...]}. The backend's "
                "primary key (api_key/openai_api_key/...) is always tried "
                "first; core.llm_key_pool rotates to the next key when a "
                "provider returns an explicit quota/credit error. Empty keeps "
                "single-key behaviour."
            ),
            example='["gsk_second_key", "gsk_third_key"]',
            category="ai",
            sensitive=True,
        ),
        _spec(
            "llm_model_groq",
            FieldKind.STRING,
            DEFAULT_GROQ_MODEL,
            "Model identifier used by the groq backend.",
            example=DEFAULT_GROQ_MODEL,
            category="ai",
        ),
        _spec(
            "llm_model_ollama",
            FieldKind.STRING,
            DEFAULT_OLLAMA_MODEL,
            "Model identifier used by the ollama backend.",
            example=DEFAULT_OLLAMA_MODEL,
            category="ai",
        ),
        _spec(
            "loop_deterministic",
            FieldKind.BOOL,
            False,
            "Run the autonomous loop in fully reproducible mode.",
            long_help=(
                "When enabled, the worker prefers its heuristic, evidence-based "
                "steps and consults the LLM only when the deterministic layer "
                "produced nothing (missing scope), so an identical engagement "
                "state replays the same primary action with no model variance. "
                "Pairs with loop_planner_temperature=0.0 and the decision "
                "ledger in sessions/decisions.jsonl. Off by default so the loop "
                "keeps its LLM-augmented exploration."
            ),
            category="ai",
        ),
        _spec(
            "loop_lazymode_first",
            FieldKind.BOOL,
            True,
            "Try one model-authored code-mode SDK script before the agent.",
            long_help=(
                "When enabled, the worker's first option for an intent is code "
                "mode: the model writes ONE Python script against the lazy SDK "
                "facade and it runs through sdk.lazymode.run in a bounded "
                "subprocess, so one model call replaces the many tool "
                "round-trips of the agent loop and the intermediate output "
                "never costs tokens. The script owns the intent only on real "
                "progress (shell evidence for exploitation, a non-trivial "
                "result otherwise); otherwise the worker falls back to the "
                "tool-calling agent and then the auto_pwn engine, so the kill "
                "chain is unchanged. On by default."
            ),
            category="ai",
        ),
        _spec(
            "loop_lazymode_max_tokens",
            FieldKind.INT,
            1200,
            "Output-token cap for the code-mode script-authoring call.",
            long_help=(
                "Bounds how many tokens the model may spend writing the single "
                "lazymode script. The script then executes with no further "
                "model tokens, which is the whole point of code mode."
            ),
            example="1200",
            category="ai",
            min_value=1,
        ),
        _spec(
            "loop_lazymode_timeout",
            FieldKind.INT,
            180,
            "Wall-clock timeout for the code-mode subprocess in seconds.",
            long_help=(
                "The bounded subprocess that runs the model's lazymode script "
                "is killed after this many seconds so a runaway script never "
                "stalls the worker; the intent then falls back to the agent."
            ),
            example="180",
            category="ai",
            min_value=1,
        ),
        _spec(
            "loop_lazymode_repair_attempts",
            FieldKind.INT,
            3,
            "Model-driven repair rounds for a failed code-mode script.",
            long_help=(
                "When the lazymode runner returns a syntax or runtime error, "
                "the worker sends the real error and the failed script back "
                "to the model and asks for a corrected complete script. This "
                "knob controls how many repair rounds follow the initial call "
                "(default 3, bounded 0..8). Each resolved repair is recorded "
                "in the sessions/lazy code-mode cheat sheet and injected into "
                "future code-mode prompts."
            ),
            example="3",
            category="ai",
            min_value=0,
        ),
        _spec(
            "loop_lazymode_creds_in_prompt",
            FieldKind.BOOL,
            False,
            "Pass host-bound credentials in loop/lazymode prompts.",
            long_help=(
                "Off by default. When enabled, the loop, planner and code-mode "
                "prompts receive the host-bound credentials resolved from the "
                "operator payload and world model for the task target only "
                "(fenced as untrusted data). When off, prompts show only "
                "usernames and secret availability while lazymode scripts "
                "obtain secrets through lazy.creds.for_host(target)."
            ),
            example="false",
            category="ai",
        ),
        _spec(
            "loop_lazymode_max_vectors",
            FieldKind.INT,
            4,
            "Maximum ranked vectors one lazymode script may exercise.",
            long_help=(
                "Upper bound on the number of exploit vectors the loop "
                "exercises per lazymode script, keeping code-mode sweeps "
                "bounded in time and in noise."
            ),
            example="4",
            category="ai",
            min_value=1,
        ),
        _spec(
            "loop_c2_autostart",
            FieldKind.BOOL,
            False,
            "Spawn the C2 dashboard when the loop needs the beacon channel.",
            long_help=(
                "When enabled the autonomous loop spawns lazyc2.py detached "
                "on c2_bind_address:c2_port whenever the beacon handoff "
                "needs a live listener and none is answering, so foothold "
                "beacons always find a C2 to check in against."
            ),
            category="c2",
        ),
        _spec(
            "beacon_docker_escape",
            FieldKind.BOOL,
            False,
            "Add a container-escape step to the autonomous beacon loop.",
            long_help=(
                "When enabled, every beacon-loop run probes for a mounted "
                "/var/run/docker.sock and, when the socket is reachable, "
                "stages scripts/docker_escape.sh through the C2 /s/ "
                "endpoint and runs it: a privileged helper container with "
                "the host rootfs mounted at /host copies /etc/shadow into "
                "the shared /tmp. Operators can also arm the phase per "
                "run with a goal that mentions docker, escape, container "
                "or host."
            ),
            category="c2",
        ),
        _spec(
            "loop_beacon_handoff",
            FieldKind.BOOL,
            False,
            "Deploy a beacon and start the beacon loop on every foothold.",
            long_help=(
                "When any shell producer (loop, auto_pwn, chain runner, "
                "php2shell HTTP RCE) publishes a shell-confirmed outcome, "
                "the handoff deploys the black sand beacon through the "
                "executing primitive and drives it with the beacon-loop "
                "playbook (awareness, discovery, docker escape, "
                "privilege escalation, exfiltration). Kill switch: "
                "LAZYOWN_BEACON_HANDOFF=0."
            ),
            category="c2",
        ),
        _spec(
            "loop_windows_hyperloader",
            FieldKind.BOOL,
            False,
            "Probe the WHvP isolated execution environment after the Windows beacon deploys.",
            long_help=(
                "When the Windows foothold handoff deploys the stage-1/2 "
                "beacon over the WinBox guest agent, the handoff also runs "
                "the winbox_hyperloader_whvp atomic spec: HyperLoader is "
                "cross-compiled with mingw, staged through the shared "
                "folder and executed on the lab guest, where its Stardust "
                "shellcode runs inside a hypervisor-isolated vCPU "
                "(Windows Hypervisor Platform) that no userland EDR hook "
                "can instrument. Lab-only: the guest needs nested "
                "Hyper-V enabled for WHvCreatePartition to succeed."
            ),
            category="c2",
        ),
        _spec(
            "c2_bind_address",
            FieldKind.IP,
            "0.0.0.0",
            "Address the C2 dashboard and beacon channel bind to.",
            long_help=(
                "Loopback binds keep the C2 private to the operator host; "
                "a Docker bridge IP exposes it to lab containers so their "
                "beacons can check in."
            ),
            example="172.17.0.1",
            category="c2",
        ),
        _spec(
            "autonomous",
            FieldKind.STRING,
            "0",
            "Legacy enable flag for autonomous mode.",
            example="1",
            category="misc",
        ),
        _spec(
            "dir",
            FieldKind.PATH,
            "",
            "Generic working directory knob shared by addons and aliases.",
            example="/tmp/own",
            category="misc",
        ),
        _spec(
            "loop_technique_deterministic",
            FieldKind.BOOL,
            True,
            "Resolve MITRE-technique intents with a headless atomic_tests.",
            long_help=(
                "When enabled, an intent that emulates a MITRE technique "
                "(for example 'Review T1105: ...' or a 'run action: "
                "atomic_tests T1059 ...' line) is resolved deterministically "
                "through the step loop as a non-interactive atomic_tests run, "
                "skipping the tool-calling agent so the loop stops spending "
                "model turns on technique emulation. Exploitation-class "
                "intents are unaffected (they use the code-mode vectors and "
                "the auto_pwn fallback). On by default."
            ),
            category="ai",
        ),
        _spec(
            "loop_planner_temperature",
            FieldKind.STRING,
            "0.0",
            "Sampling temperature for the autonomous loop planner.",
            long_help=(
                "Pins the temperature the autonomous planner passes to every "
                "LLM leg so the same engagement state yields the same next "
                "action, which is the premise of the reproducible decision "
                "ledger in sessions/decisions.jsonl. The greedy default (0.0) "
                "maximises determinism; raise it only to trade reproducibility "
                "for exploration. Non-planner AI assistants keep their own "
                "backend defaults."
            ),
            example="0.0",
            category="ai",
        ),
        _spec(
            "loop_wire_capture",
            FieldKind.BOOL,
            True,
            "Preserve each exchange's full raw output for byte-exact replay.",
            long_help=(
                "When enabled, any traffic exchange whose output exceeds the "
                "inline cutoff is snapshotted in full to sessions/wire/ keyed by "
                "its traffic digest, so a finding bound to that digest can be "
                "reproduced to the byte long after the traffic ledger has "
                "rotated. On by default; turn it off to trade reproducibility "
                "for disk, leaving only the truncated inline preview."
            ),
            category="ai",
        ),
        _spec(
            "loop_guard_rules",
            FieldKind.STRING,
            "",
            "Extra seeded guard rules the planner must never propose.",
            long_help=(
                "Augments the built-in safety floor that arms the autonomous "
                "planner's filter from the first round, before failure "
                "attribution has demoted anything. Accepts a JSON object with "
                "'verbs' and 'patterns' lists, a JSON list of patterns, or a "
                "comma-separated list of substrings; every entry is unioned with "
                "the built-in floor and persisted to sessions/guard_rules.json. "
                "A malformed value can only ever add safety, never remove it."
            ),
            example='{"patterns": ["curl http://evil"]}',
            category="ai",
        ),
        _spec(
            "llm_model_openai",
            FieldKind.STRING,
            DEFAULT_OPENAI_MODEL,
            "Model identifier used by the openai backend.",
            example=DEFAULT_OPENAI_MODEL,
            category="ai",
        ),
        _spec(
            "llm_model_anthropic",
            FieldKind.STRING,
            DEFAULT_ANTHROPIC_MODEL,
            "Model identifier used by the anthropic backend.",
            example=DEFAULT_ANTHROPIC_MODEL,
            category="ai",
        ),
        _spec(
            "llm_model_deepseek",
            FieldKind.STRING,
            DEFAULT_DEEPSEEK_MODEL,
            "Model identifier used by the deepseek backend.",
            example=DEFAULT_DEEPSEEK_MODEL,
            category="ai",
        ),
        _spec(
            "openai_api_key",
            FieldKind.STRING,
            "",
            "OpenAI API key used by the openai backend.",
            example="sk-********************************",
            category="ai",
            sensitive=True,
        ),
        _spec(
            "anthropic_api_key",
            FieldKind.STRING,
            "",
            "Anthropic API key used by the anthropic backend.",
            example="sk-ant-********************************",
            category="ai",
            sensitive=True,
        ),
        _spec(
            "deepseek_api_key",
            FieldKind.STRING,
            "",
            "DeepSeek API key used by the deepseek backend.",
            example="sk-********************************",
            category="ai",
            sensitive=True,
        ),
        _spec(
            "llm_model_opencode",
            FieldKind.STRING,
            DEFAULT_OPENCODE_MODEL,
            "Model identifier used by the opencode backend.",
            long_help=(
                "OpenCode Zen proxies many upstream models behind one key. "
                "Confirm the live identifier against the gateway's "
                "/zen/v1/models endpoint before relying on a default."
            ),
            example=DEFAULT_OPENCODE_MODEL,
            category="ai",
        ),
        _spec(
            "opencode_api_key",
            FieldKind.STRING,
            "",
            "OpenCode Zen API key used by the opencode backend.",
            example="sk-********************************",
            category="ai",
            sensitive=True,
        ),
        _spec(
            "opencode_base_url",
            FieldKind.STRING,
            DEFAULT_OPENCODE_BASE_URL,
            "Base URL of the OpenAI-compatible OpenCode Zen gateway.",
            example=DEFAULT_OPENCODE_BASE_URL,
            category="ai",
        ),
        _spec(
            "ollama_host",
            FieldKind.STRING,
            DEFAULT_OLLAMA_HOST,
            "Base URL of the local Ollama daemon.",
            example=DEFAULT_OLLAMA_HOST,
            category="ai",
        ),
        _spec(
            "prompt",
            FieldKind.STRING,
            "Presentate como Lazy OWN OneLiner assistant",
            "Default system prompt for the LLM agents.",
            category="ai",
        ),
        _spec(
            "ad_training_lab",
            FieldKind.OPAQUE,
            {},
            "VirtualBox AD training lab settings consumed by modules.ad_training_lab.",
            long_help=(
                "vm_name, guest_ip, host_interface, disk, iso, provision, "
                "start_type and stop_mode for the disposable AD training VM."
            ),
            category="lab",
        ),
        _spec(
            "orchestrator",
            FieldKind.OPAQUE,
            {},
            "Autonomous loop overrides (stages, auto verbs, full_cli, installer).",
            long_help=(
                "Free-form section managed by lazy_verb, lazy_stage and the "
                "orchestrator console. The loop reads stages, auto_verbs, "
                "full_cli and installer from here; hand-editing is never needed."
            ),
            category="ai",
        ),
        _spec(
            "anti_analysis",
            FieldKind.OPAQUE,
            {},
            "Beacon and CompressLoader anti-analysis contract (skip checks, jitter, VM build).",
            long_help=(
                "Single configuration home for the beacon stub and CompressLoader "
                "checks: skip_debugger, skip_bios, skip_uptime, skip_ram, "
                "pre_stage_jitter_sec, bios_blacklist, allow_vm_build and "
                "lab_insecure_tls. The beacon addon build exports the AA_* knobs "
                "into gen_beacon.sh; caller env wins over payload."
            ),
            category="c2",
        ),
        _spec(
            "local_llm",
            FieldKind.STRING,
            "none",
            "Local LLM pane for fast_run (ollama, llamacpp, both, none).",
            long_help=(
                "fast_run_as_r00t.sh reads this to decide which local model "
                "panes to open: ollama (deepseek via ollama run), llamacpp "
                "(the lazy_llamacpp addon server) or both side by side."
            ),
            example="llamacpp",
            allowed=("ollama", "llamacpp", "both", "none"),
            category="ai",
        ),
        _spec(
            "llamacpp_host",
            FieldKind.STRING,
            DEFAULT_LLAMACPP_HOST,
            "Base URL of the local llama.cpp server.",
            example=DEFAULT_LLAMACPP_HOST,
            category="ai",
        ),
        _spec(
            "llm_model_llamacpp",
            FieldKind.STRING,
            DEFAULT_LLAMACPP_MODEL,
            "Model alias served by the local llama.cpp server.",
            example=DEFAULT_LLAMACPP_MODEL,
            category="ai",
        ),
        _spec(
            "llm_per_call_token_cap",
            FieldKind.INT,
            8000,
            "Maximum input tokens allowed in a single LLM call.",
            long_help=(
                "The budget proxy rejects any prompt whose estimated input "
                "token count exceeds this cap before the request leaves the "
                "framework. Cloud backends keep it low to bound cost. A local "
                "llama.cpp or Ollama server is free, so raise it toward the "
                "server context window to let the planner reason over more "
                "recon output and knowledge in a single call."
            ),
            example="16000",
            min_value=256,
            max_value=200000,
            category="ai",
        ),
        _spec(
            "agent_model_timeout",
            FieldKind.INT,
            300,
            "Hard per-turn timeout (seconds) for agentic model calls.",
            long_help=(
                "Past this budget the turn raises into the pool failover "
                "instead of hanging the worker. Floor is 60 seconds."
            ),
            example="300",
            min_value=60,
            max_value=3600,
            category="ai",
        ),
        _spec(
            "wordlist",
            FieldKind.PATH,
            "/usr/share/wordlists/rockyou.txt",
            "Primary password wordlist.",
            example="/usr/share/wordlists/rockyou.txt",
            category="wordlists",
        ),
        _spec(
            "dirwordlist",
            FieldKind.PATH,
            "/usr/share/wordlists/SecLists-master/Discovery/Web-Content/directory-list-2.3-medium.txt",
            "Directory brute-force wordlist (gobuster/ffuf/feroxbuster).",
            category="wordlists",
        ),
        _spec(
            "usrwordlist",
            FieldKind.PATH,
            "/usr/share/wordlists/SecLists-master/Usernames/xato-net-10-million-usernames.txt",
            "Username brute-force wordlist.",
            category="wordlists",
        ),
        _spec(
            "dnswordlist",
            FieldKind.PATH,
            "/usr/share/wordlists/SecLists-master/Discovery/DNS/subdomains-top1million-110000.txt",
            "DNS subdomain enumeration wordlist.",
            category="wordlists",
        ),
        _spec("iiswordlist", FieldKind.PATH, "", "IIS-specific content discovery wordlist.", category="wordlists"),
        _spec(
            "exploitdb",
            FieldKind.PATH,
            "/usr/share/exploitdb/exploits/",
            "Local Exploit-DB exploits/ root.",
            category="recon",
        ),
        _spec(
            "start_user",
            FieldKind.STRING,
            "",
            "Initial username discovered against the target.",
            long_help=(
                "Auto-populated by the credentials engine when the first "
                "valid login is found. You can also set it manually if you "
                "already have credentials from the brief."
            ),
            example="alice",
            category="credentials",
            sensitive=True,
        ),
        _spec(
            "start_pass",
            FieldKind.STRING,
            "",
            "Initial password matching start_user.",
            category="credentials",
            sensitive=True,
        ),
        _spec(
            "backdoor_username",
            FieldKind.STRING,
            "CHANGE_ME",
            "Username for persistent backdoor accounts.",
            category="credentials",
            sensitive=True,
        ),
        _spec(
            "backdoor_password",
            FieldKind.STRING,
            "CHANGE_ME",
            "Password for persistent backdoor accounts.",
            category="credentials",
            sensitive=True,
        ),
        _spec(
            "backdoor_linux_home",
            FieldKind.STRING,
            "/home/.lazyown",
            "Home directory path for Linux backdoor implants.",
            category="persistence",
        ),
        _spec(
            "backdoor_win_home",
            FieldKind.STRING,
            "C:/Users/lazyown/Documents",
            "Home directory path for Windows backdoor implants.",
            category="persistence",
        ),
        _spec(
            "backdoor_win_service_path",
            FieldKind.STRING,
            "C:/Users/lazyown/Documents",
            "Service path for Windows backdoor persistence.",
            category="persistence",
        ),
        _spec(
            "file",
            FieldKind.STRING,
            "file_to_operate.ext",
            "Default file name used by file-centric commands.",
            category="misc",
        ),
        _spec("path", FieldKind.STRING, "/home/$USER", "Default working path used by some templates.", category="misc"),
        _spec(
            "mode",
            FieldKind.STRING,
            "attack",
            "Framework mode (informational; tools may read this).",
            allowed=("attack", "defense", "audit", "ctf"),
            category="misc",
        ),
        _spec(
            "email_from",
            FieldKind.STRING,
            "",
            "Default From: address for phishing campaigns.",
            category="email",
            sensitive=True,
        ),
        _spec(
            "email_to",
            FieldKind.STRING,
            "",
            "Default recipient for testing phishing campaigns.",
            category="email",
            sensitive=True,
        ),
        _spec("email_username", FieldKind.STRING, "", "SMTP username.", category="email", sensitive=True),
        _spec("email_password", FieldKind.STRING, "", "SMTP password.", category="email", sensitive=True),
        _spec("smtp_server", FieldKind.HOSTNAME, "smtp.gmail.com", "SMTP server hostname.", category="email"),
        _spec("smtp_port", FieldKind.PORT, 587, "SMTP server port.", category="email"),
        _spec(
            "enable_toasts",
            FieldKind.BOOL,
            True,
            "Render unseen events from sessions/*.jsonl as dim toast lines after each command.",
            long_help=(
                "Toasts are non-blocking and replay only events emitted since the previous prompt. "
                "Disable when running scripted batches where additional output noise is unwanted."
            ),
            category="misc",
        ),
        _spec(
            "toast_max_per_tick",
            FieldKind.INT,
            5,
            "Maximum number of toast lines shown per command.",
            min_value=1,
            max_value=50,
            category="misc",
        ),
        _spec(
            "reactive_semantic_enabled",
            FieldKind.BOOL,
            True,
            "Allow reactive_engine to emit semantic suggestions from SessionRAG.",
            long_help=(
                "When enabled, the reactive engine queries the SessionRAG index "
                "(keyword fallback) for past sessions whose output "
                "resembles the current one and emits a priority-5 suggest_next "
                "decision pointing at the originating command. Regex-based "
                "matchers always outrank these hints; disable to keep the "
                "engine strictly rule-driven."
            ),
            category="misc",
        ),
        _spec(
            "hint_evidence",
            FieldKind.BOOL,
            True,
            "Show inline next-step hints with their justification and confidence.",
            long_help=(
                "When enabled, the post-command hint fuses every 'what next' signal "
                "(recon plan, kill-chain gaps, graph proximity, learned policy) and "
                "renders each suggestion with a one-line reason and a 0-100 confidence "
                "instead of a bare list of command names. Disable to fall back to the "
                "terse name-only hints."
            ),
            category="misc",
        ),
        _spec(
            "enable_operator_presence",
            FieldKind.BOOL,
            False,
            "Show the count of active collaboration operators in the status bar.",
            long_help=(
                "Reads sessions/operators.json (written by collab_bp) and appends ops:<n> to the status line. "
                "Disabled by default so single-operator sessions keep the current bar format."
            ),
            category="c2",
        ),
        _spec(
            "tui_theme",
            FieldKind.STRING,
            "default",
            "Colour theme for the TUI overlays (default, dim, bright, colorblind).",
            allowed=("default", "dim", "bright", "colorblind"),
            category="misc",
        ),
        _spec(
            "ui_hints",
            FieldKind.STRING,
            "on",
            "Ambient coaching level: on (all surfaces), minimal (autosuggest only), off (professional mode).",
            long_help=(
                "Master switch for every post-command guidance surface. "
                "'on' keeps toasts, inline hints, protips, autosuggest and engagement flavour. "
                "'minimal' keeps only the autosuggest accelerator (press '.' to accept). "
                "'off' silences all of them; notifications from display_toastr degrade to "
                "single plain lines so no information is lost."
            ),
            allowed=("on", "minimal", "off"),
            category="misc",
        ),
        _spec(
            "scope",
            FieldKind.OPAQUE,
            [],
            "Authorized engagement scope as a list of CIDR/IP/hostname entries.",
            long_help=(
                "The scope guard blocks (in enforce mode) or warns (in warn mode) "
                "when an offensive command targets a host outside this list. "
                "Entries may be CIDR networks (10.10.11.0/24), bare addresses "
                "(10.10.11.5) or hostnames (corp.local, *.corp.local). An empty "
                "scope disables the guard, so existing campaigns are unaffected "
                "until a scope is defined. Manage it with the scope command."
            ),
            example='["10.10.11.0/24", "dc.corp.local"]',
            category="security",
        ),
        _spec(
            "scope_enforcement",
            FieldKind.STRING,
            "warn",
            "Scope guard posture: off (disabled), warn (annotate), enforce (block).",
            long_help=(
                "off disables the guard entirely. warn allows out-of-scope "
                "offensive commands but prints a warning. enforce blocks them "
                "pending interactive confirmation; in non-interactive sessions "
                "enforce blocks outright. The guard only ever acts when a scope "
                "is defined, so warn is a safe default."
            ),
            allowed=("off", "warn", "enforce"),
            category="security",
        ),
        _spec(
            "target",
            FieldKind.STRING,
            "",
            "Free-form target label (e.g. company name or hostname).",
            category="metadata",
        ),
        _spec(
            "cloud_provider",
            FieldKind.STRING,
            "aws",
            "Cloud provider for cloud-specific commands (aws, azure, gcp).",
            category="infrastructure",
            allowed=("aws", "azure", "gcp"),
        ),
        _spec(
            "cloud_region",
            FieldKind.STRING,
            "us-east-1",
            "Cloud region for cloud-specific commands.",
            category="infrastructure",
        ),
        _spec(
            "region",
            FieldKind.STRING,
            "us-east-1",
            "Geographic region identifier.",
            category="infrastructure",
        ),
        _spec(
            "scan_type",
            FieldKind.STRING,
            "fs",
            "Nmap scan profile: fs (full scan), qs (quick scan), vs (vuln scan).",
            category="network",
            allowed=("fs", "qs", "vs"),
        ),
        _spec(
            "report_output_path",
            FieldKind.STRING,
            "",
            "Path for the generated report file.",
            category="reporting",
        ),
        _spec(
            "auto_report_on_finish",
            FieldKind.BOOL,
            "True",
            "Auto-generate the engagement report when an auto_loop or apt_chain run finishes.",
            long_help=(
                "When enabled, the session report JSON is refreshed and a "
                "client-ready report (modules.professional_report) is written to "
                "report_output_path (or 'reports/') at the end of every "
                "auto_loop and apt_chain run."
            ),
            category="reporting",
        ),
        _spec(
            "auto_report_formats",
            FieldKind.STRING,
            "html,md,json",
            "Comma-separated report formats emitted by auto-report-on-finish (html, pdf, md, json).",
            category="reporting",
        ),
        _spec(
            "topoexploit_path",
            FieldKind.PATH,
            "external/.exploit/TopoExploit",
            "TopoExploit repo root used by the lazyexploit addon.",
            category="infrastructure",
        ),
        _spec(
            "topoexploit_port",
            FieldKind.PORT,
            8800,
            "TopoExploit OpenAI-compatible API port.",
            example="8800",
            category="network",
        ),
        _spec(
            "username",
            FieldKind.STRING,
            "",
            "Default username for authenticated operations (e.g. ADCS attacks).",
            category="credentials",
        ),
        _spec(
            "password",
            FieldKind.STRING,
            "",
            "Default password for authenticated operations.",
            category="credentials",
            sensitive=True,
        ),
        _spec(
            "dc_ip",
            FieldKind.IP,
            "",
            "Domain controller IP address for AD operations.",
            category="network",
        ),
        _spec(
            "ca_name",
            FieldKind.STRING,
            "",
            "Target certificate authority name for ADCS operations.",
            category="credentials",
        ),
        _spec(
            "template_name",
            FieldKind.STRING,
            "",
            "Vulnerable certificate template name for ADCS operations.",
            category="credentials",
        ),
        _spec(
            "target_path",
            FieldKind.PATH,
            "",
            "File or directory path consumed by scanner addons (e.g. YARA).",
            category="reporting",
        ),
        _spec(
            "cloud_prefix",
            FieldKind.STRING,
            "",
            "Company prefix for cloud bucket name generation.",
            category="infrastructure",
        ),
        _spec(
            "exploitgym_path",
            FieldKind.PATH,
            "external/.exploit/exploitgym",
            "ExploitGym repo root used by the exploitgym addon.",
            category="infrastructure",
        ),
        _spec(
            "winbox_os",
            FieldKind.STRING,
            "server2022",
            "Guest OS built by the WinBox lab: server2022, server2025, win11 or win10.",
            category="infrastructure",
            allowed=("server2022", "server2025", "win11", "win10"),
        ),
        _spec(
            "winbox_install_path",
            FieldKind.PATH,
            "external/.exploit/winbox",
            "WinBox repo root used by the winbox gym.",
            category="infrastructure",
        ),
        _spec(
            "pwntomate_tool_timeout_sec",
            FieldKind.INT,
            120,
            "Per-tool timeout for pwntomate auto-jobs; bounds hung enum/spray tools so loops finish.",
            long_help=(
                "auto_pwn and pyautomate spawn pwntomate, which runs tool templates in "
                "parallel. A hung tool (for example enum4linux/polenum) previously kept "
                "the worker alive past the loop budget and suppressed the final summary."
            ),
            example="120",
            category="infrastructure",
        ),
        _spec(
            "winbox_relay_ip",
            FieldKind.IP,
            "10.0.2.2",
            "Attacker address the WinBox guest can route to during relay chains.",
            long_help=(
                "With QEMU user-mode NAT the guest reaches the operator through "
                "the 10.0.2.2 gateway, not the operator's VPN or loopback address. "
                "Relay chains bind ntlmrelayx to this address and aim coercion at it."
            ),
            example="10.0.2.2",
            category="infrastructure",
        ),
        _spec(
            "exploitgym_model",
            FieldKind.STRING,
            "",
            "LLM model used by the ExploitGym harness.",
            category="infrastructure",
        ),
        _spec(
            "exploitgym_openai_key",
            FieldKind.STRING,
            "",
            "OpenAI key for the ExploitGym harness.",
            category="infrastructure",
            sensitive=True,
        ),
        _spec(
            "exploitgym_anthropic_key",
            FieldKind.STRING,
            "",
            "Anthropic key for the ExploitGym harness.",
            category="infrastructure",
            sensitive=True,
        ),
        _spec(
            "exploitgym_admin_key",
            FieldKind.STRING,
            "",
            "Admin key guarding the ExploitGym task server.",
            category="infrastructure",
            sensitive=True,
        ),
        _spec(
            "exploitgym_server_salt",
            FieldKind.STRING,
            "",
            "Salt used by the ExploitGym server for flag derivation.",
            category="infrastructure",
            sensitive=True,
        ),
        _spec(
            "exploitgym_flag_seed",
            FieldKind.STRING,
            "",
            "Seed used by the ExploitGym server for flag generation.",
            category="infrastructure",
            sensitive=True,
        ),
        _spec(
            "exploitgym_server_api_key",
            FieldKind.STRING,
            "",
            "API key clients present to the ExploitGym task server.",
            category="infrastructure",
            sensitive=True,
        ),
        _spec(
            "cert_pass",
            FieldKind.STRING,
            "CHANGE_ME",
            "Password protecting the C2 TLS certificate private key.",
            category="credentials",
            sensitive=True,
        ),
        _spec(
            "entropia_src",
            FieldKind.STRING,
            "examples/bof_pslist.etpy",
            "Entropia source file for shellcode/BOF builds.",
            category="misc",
        ),
        _spec(
            "entropia_type",
            FieldKind.STRING,
            "bof",
            "Entropia build kind: standard, bof or coff.",
            category="misc",
        ),
        _spec(
            "entropia_opsec",
            FieldKind.STRING,
            "all",
            "Entropia OPSEC pass list applied at compile time.",
            category="misc",
        ),
        _spec(
            "entropia_seed",
            FieldKind.STRING,
            "random",
            "RNG seed driving Entropia randomised passes.",
            category="misc",
        ),
        _spec(
            "entropia_out",
            FieldKind.STRING,
            "entropia_shellcode.bin",
            "Entropia output artefact path.",
            category="misc",
        ),
        _spec(
            "entropia_artifact",
            FieldKind.STRING,
            "entropia_bof.x64.o",
            "Entropia expected build artefact for verification.",
            category="misc",
        ),
        _spec(
            "entropia_kind",
            FieldKind.STRING,
            "bof",
            "Entropia project kind for new sources.",
            category="misc",
        ),
        _spec(
            "entropia_name",
            FieldKind.STRING,
            "demo_task",
            "Entropia project/task name.",
            category="misc",
        ),
        _spec(
            "entropia_seed_a",
            FieldKind.STRING,
            "7",
            "First RNG seed for Entropia differential builds.",
            category="misc",
        ),
        _spec(
            "entropia_seed_b",
            FieldKind.STRING,
            "77",
            "Second RNG seed for Entropia differential builds.",
            category="misc",
        ),
        _spec(
            "entropia_harness_args",
            FieldKind.STRING,
            "--zarg operator",
            "Extra arguments for the Entropia test harness.",
            category="misc",
        ),
        _spec(
            "donut_arch",
            FieldKind.STRING,
            "x64",
            "Donut target architecture: x86, x64, x86+x64 or any.",
            allowed=("x86", "x64", "x86+x64", "any"),
            category="misc",
        ),
        _spec(
            "donut_format",
            FieldKind.STRING,
            "bin",
            "Donut output module format: bin, exe, dll or raw.",
            allowed=("bin", "exe", "dll", "raw"),
            category="misc",
        ),
        _spec(
            "donut_class_name",
            FieldKind.STRING,
            "",
            "Donut .NET class name (empty for native binaries).",
            category="misc",
        ),
        _spec(
            "donut_namespace",
            FieldKind.STRING,
            "",
            "Donut .NET namespace (empty for native binaries).",
            category="misc",
        ),
        _spec(
            "donut_bypass",
            FieldKind.BOOL,
            True,
            "Donut bypasses AMSI/WLDP/CLR hooking.",
            category="misc",
        ),
        _spec(
            "donut_compress",
            FieldKind.BOOL,
            True,
            "Donut compresses the input module with aPLib.",
            category="misc",
        ),
        _spec(
            "donut_exit_opt",
            FieldKind.STRING,
            "thread",
            "Donut exit technique: thread, process or none.",
            allowed=("thread", "process", "none"),
            category="misc",
        ),
        _spec(
            "donut_thread",
            FieldKind.BOOL,
            False,
            "Donut runs the module in a new thread instead of the main one.",
            category="misc",
        ),
        _spec(
            "donut_out",
            FieldKind.PATH,
            "sessions/shellcode.bin",
            "Donut output shellcode artefact path.",
            category="misc",
        ),
        _spec(
            "garble_level",
            FieldKind.STRING,
            "standard",
            "Garble obfuscation level: minimal, standard or max.",
            allowed=("minimal", "standard", "max"),
            category="misc",
        ),
        _spec(
            "garble_seed",
            FieldKind.STRING,
            "random",
            "Garble seed: random or a fixed hex seed for reproducible builds.",
            category="misc",
        ),
        _spec(
            "garble_lit",
            FieldKind.BOOL,
            False,
            "Garble literal obfuscation (-literals).",
            category="misc",
        ),
        _spec(
            "garble_tiny",
            FieldKind.BOOL,
            False,
            "Garble tiny mode (smaller binaries, weaker obfuscation).",
            category="misc",
        ),
        _spec(
            "garble_out",
            FieldKind.PATH,
            "sessions/garble_build",
            "Garble output directory for the obfuscated build.",
            category="misc",
        ),
        _spec(
            "ghidra_plugin_url",
            FieldKind.URL,
            "http://localhost:8089",
            "URL of the Ghidra-side plugin HTTP endpoint.",
            example="http://localhost:8089",
            category="network",
        ),
        _spec(
            "mcp_host",
            FieldKind.STRING,
            "localhost",
            "Bind host for the Ghidra MCP bridge.",
            category="network",
        ),
        _spec(
            "mcp_port",
            FieldKind.PORT,
            "8081",
            "Bind port for the Ghidra MCP bridge.",
            category="network",
        ),
        _spec(
            "grype_target",
            FieldKind.STRING,
            ".",
            "Grype scan target: image, directory or SBOM file.",
            category="recon",
        ),
        _spec(
            "ghidra_server",
            FieldKind.URL,
            "http://127.0.0.1:8080/",
            "URL of the GhidraMCP HTTP server inside Ghidra.",
            example="http://127.0.0.1:8080/",
            category="network",
        ),
        _spec(
            "trivy_scan_type",
            FieldKind.STRING,
            "fs",
            "Trivy scan subcommand: image, fs, repo, config or sbom.",
            allowed=("image", "fs", "repo", "config", "sbom"),
            category="network",
        ),
        _spec(
            "trivy_target",
            FieldKind.STRING,
            ".",
            "Trivy scan target: image name, path, repo URL or config dir.",
            category="network",
        ),
        _spec(
            "android_serial",
            FieldKind.STRING,
            "",
            "ADB serial of the Android device driven by the mobile addons.",
            long_help=(
                "Serial reported by 'adb devices'. Leave empty to target the only "
                "connected device, otherwise set it with 'assign android_serial "
                "<serial>' before running a device-scoped addon."
            ),
            example="R5CT30ABCDE",
            category="misc",
        ),
        _spec(
            "dirtyinit_device_path",
            FieldKind.STRING,
            "/data/local/tmp/dirtyinit",
            "Device path where the dirtyinit init-namespace client is staged.",
            example="/data/local/tmp/dirtyinit",
            category="misc",
        ),
        _spec(
            "wifi_ssid",
            FieldKind.STRING,
            "",
            "SSID of the wireless access point targeted by the radio tooling.",
            long_help=(
                "Exact SSID the wireless fingerprinters look for on the air. "
                "Set it with 'assign wifi_ssid <ssid>' before running a radio "
                "scanner so the target access point is unambiguous."
            ),
            example="MyAccessPoint",
            category="network",
        ),
        _spec(
            "action",
            FieldKind.STRING,
            "search",
            "Addon subcommand selector (ttpscope/atomic tooling).",
            category="general",
        ),
        _spec(
            "query",
            FieldKind.STRING,
            "",
            "Free-text search query for research addons.",
            category="general",
        ),
        _spec(
            "technique_id",
            FieldKind.STRING,
            "",
            "MITRE ATT&CK object ID (T1059.001, G0016, ...).",
            category="general",
        ),
        _spec(
            "platform",
            FieldKind.STRING,
            "",
            "Platform filter (Windows, Linux, macOS) for research addons.",
            category="general",
        ),
        _spec(
            "note_text",
            FieldKind.STRING,
            "",
            "Research note body for note-taking addons.",
            category="general",
        ),
    )
}

# Snapshot of the hardcoded specs. Runtime-registered operator parameters
# never override a builtin key.
_BUILTIN_SPECS: frozenset[str] = frozenset(SCHEMA)


def register_specs(specs: Mapping[str, FieldSpec]) -> int:
    """Register (or replace) field specs at runtime.

    The operator parameter registry (``core.param_registry``) declares
    parameters as data, so the schema has to learn about them without a
    source edit. Builtin specs always win: an operator entry never
    overrides a hardcoded key.

    Args:
        specs: Mapping of payload key to its spec.

    Returns:
        Number of specs actually registered.
    """
    registered = 0
    for key, spec in specs.items():
        if key in _BUILTIN_SPECS:
            continue
        SCHEMA[key] = spec
        registered += 1
    return registered


def unregister_specs(keys: Iterable[str]) -> int:
    """Remove runtime-registered specs from the schema.

    Args:
        keys: Payload keys to drop.

    Returns:
        Number of specs actually removed.
    """
    removed = 0
    for key in list(keys):
        if key in _BUILTIN_SPECS:
            continue
        if SCHEMA.pop(key, None) is not None:
            removed += 1
    return removed


def field_for(key: str) -> FieldSpec | None:
    """Return the :class:`FieldSpec` for ``key`` or ``None`` if it is unknown."""
    return SCHEMA.get(key)


def coerce_value(key: str, raw: Any) -> Any:
    """Return ``raw`` coerced to the canonical type declared for ``key``.

    Unknown keys and values that already satisfy the schema are returned
    unchanged. Coercion is intentionally narrow: only ``int``/``port`` and
    boolean-like strings are converted. This keeps the function safe for
    use inside the ``assign`` command without surprising operators.

    Args:
        key: Payload key as written in ``payload.json``.
        raw: Value about to be assigned.

    Returns:
        The coerced value, or ``raw`` unchanged when no coercion is
        defined for the field's kind.
    """
    spec = SCHEMA.get(key)
    if spec is None:
        return raw
    coercer = _KIND_COERCERS.get(spec.kind)
    return coercer(raw) if coercer is not None else raw


def validate_value(key: str, value: Any) -> ValidationIssue | None:
    """Validate ``value`` against the schema entry for ``key``.

    Returns:
        ``None`` when the value is acceptable; otherwise a
        :class:`ValidationIssue` whose severity is ``ERROR`` when the
        field is declared as required and either missing or invalid, and
        ``WARNING`` for soft constraints (out-of-range integers, bad
        format on optional fields). Unknown keys produce a warning so the
        caller knows the value will not be type-checked.
    """
    spec = SCHEMA.get(key)
    if spec is None:
        return ValidationIssue(
            key=key,
            message=f"{key!r} is not a known payload key; value will not be validated",
            severity=Severity.INFO,
            value=value,
        )

    if value is None or (isinstance(value, str) and value == ""):
        if spec.required:
            return ValidationIssue(
                key=key,
                message=f"{key!r} is required (example: {spec.example or spec.default!r})",
                severity=Severity.ERROR,
                value=value,
            )
        return None

    coerced = coerce_value(key, value)
    validator = _KIND_VALIDATORS.get(spec.kind, _validate_opaque)
    message = validator(coerced)
    if message is not None:
        severity = Severity.ERROR if spec.required else Severity.WARNING
        return ValidationIssue(key=key, message=message, severity=severity, value=value)

    if (
        spec.allowed is not None
        and coerced not in spec.allowed
        and str(coerced) not in {str(item) for item in spec.allowed}
    ):
        return ValidationIssue(
            key=key,
            message=f"{key!r} must be one of {list(spec.allowed)}, got {value!r}",
            severity=Severity.WARNING,
            value=value,
        )

    if isinstance(coerced, int) and not isinstance(coerced, bool):
        if spec.min_value is not None and coerced < spec.min_value:
            return ValidationIssue(
                key=key,
                message=f"{key!r} must be >= {spec.min_value}, got {coerced}",
                severity=Severity.WARNING,
                value=value,
            )
        if spec.max_value is not None and coerced > spec.max_value:
            return ValidationIssue(
                key=key,
                message=f"{key!r} must be <= {spec.max_value}, got {coerced}",
                severity=Severity.WARNING,
                value=value,
            )

    if spec.custom_validator is not None:
        message = spec.custom_validator(coerced)
        if message:
            severity = Severity.ERROR if spec.required else Severity.WARNING
            return ValidationIssue(key=key, message=message, severity=severity, value=value)

    return None


def validate_payload(payload: Mapping[str, Any]) -> list[ValidationIssue]:
    """Validate an entire payload dictionary and return all issues found.

    The check is intentionally exhaustive — it returns issues for every
    key, including unknown ones, so callers can decide which severity
    levels to surface. No exception is ever raised, which preserves the
    historical contract that loading ``payload.json`` must never crash
    the framework just because a field is malformed.

    Args:
        payload: Dictionary loaded from ``payload.json``.

    Returns:
        Possibly empty list of :class:`ValidationIssue`. Required fields
        that are missing from the payload entirely are reported with
        :class:`Severity.ERROR`.
    """
    issues: list[ValidationIssue] = []
    for spec in SCHEMA.values():
        if spec.required and spec.name not in payload:
            issues.append(
                ValidationIssue(
                    key=spec.name,
                    message=f"{spec.name!r} is required but missing from payload",
                    severity=Severity.ERROR,
                    value=None,
                )
            )
    for key, value in payload.items():
        issue = validate_value(key, value)
        if issue is not None:
            issues.append(issue)
    return issues


def format_issue(issue: ValidationIssue) -> str:
    """Render a :class:`ValidationIssue` as a single human-readable line.

    Sensitive fields have their value redacted so log scrapers do not
    expose credentials. The format intentionally mirrors GCC-style
    diagnostics (``key: severity: message``) so it grep-friendly.
    """
    spec = SCHEMA.get(issue.key)
    display: str
    if spec is not None and spec.sensitive:
        display = "<redacted>"
    else:
        raw = "" if issue.value is None else str(issue.value)
        display = raw if len(raw) <= 64 else raw[:61] + "..."
    suffix = f" (value={display!r})" if display else ""
    return f"{issue.key}: {issue.severity.value}: {issue.message}{suffix}"


def default_payload() -> dict[str, Any]:
    """Return a freshly built payload dict populated from the schema defaults.

    Useful for tests and for the wizard when no ``payload.json`` exists.
    """
    return {spec.name: spec.default for spec in SCHEMA.values()}


def categories() -> dict[str, list[FieldSpec]]:
    """Return schema entries grouped by :attr:`FieldSpec.category`.

    Used by the wizard to render category-aware tables and by future
    documentation generators.
    """
    grouped: dict[str, list[FieldSpec]] = {}
    for spec in SCHEMA.values():
        grouped.setdefault(spec.category, []).append(spec)
    return grouped


def _load_operator_specs() -> int:
    """Register the parameters declared in ``params/operator.yaml``.

    The operator registry stores parameters as data, so the schema learns
    about them at import time without a source edit. A missing or broken
    registry file is not an error: the builtin schema stays authoritative.

    Returns:
        Number of operator parameters registered.
    """
    try:
        from core.param_registry import apply_to_schema

        return apply_to_schema()
    except Exception:  # pragma: no cover - defensive: never break the import
        return 0


_load_operator_specs()


__all__ = [
    "FieldKind",
    "FieldSpec",
    "Severity",
    "SCHEMA",
    "ValidationIssue",
    "categories",
    "coerce_value",
    "default_payload",
    "field_for",
    "format_issue",
    "register_specs",
    "unregister_specs",
    "validate_payload",
    "validate_value",
]
