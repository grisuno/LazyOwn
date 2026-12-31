"""The LazyOwn programmatic facade (``Lazy``).

``Lazy`` is the single, stable, standalone entry point that a lazymode
script (Python in a subprocess, or Lua in a lupa runtime) imports to do
in one call what used to take many separate MCP tool round-trips. It
composes the lower layers (``core`` config and process primitives,
``modules`` parsers) behind a small typed surface:

    lazy.config   read and write payload.json with schema validation
    lazy.sessions read and list campaign artefacts, path-traversal safe
    lazy.recon    run and parse nmap against an in-scope target
    lazy.world    read-only prior engagement state (services, no credentials)
    lazy.creds    host-bound credentials (explicit lazymode script helper)
    lazy.bof      catalog, stage, run and collect Beacon Object Files
    lazy.sh       escape hatch: run one shell command on the operator host
    lazy.search_exploits   searchsploit lookup

The facade never imports the CLI shell or the Flask C2, so it boots in a
fresh subprocess without the cmd2/Flask startup cost. Offensive helpers
consult an injected ``scope_check`` callback so scope enforcement is not
bypassed; the command runner is injectable so the surface is testable
without touching the network.
"""

from __future__ import annotations

import logging
import os
import shlex
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from core import config as _core_config
from core.payload_schema import coerce_value, validate_value
from core.process import is_binary_present, run_command
from sdk.errors import ConfigValidationError, HostCommandBlocked, SessionPathError

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_PAYLOAD_PATH = _REPO_ROOT / "payload.json"
_DEFAULT_SESSIONS_DIR = _REPO_ROOT / "sessions"
_LOG = logging.getLogger("sdk.facade")

_DEFAULT_NMAP_FLAGS = "-sV -T4"
_DEFAULT_SH_TIMEOUT = 300.0
_DEFAULT_NMAP_TIMEOUT = 1800.0
_DEFAULT_SEARCH_TIMEOUT = 60.0
_DEFAULT_READ_MAX_BYTES = 10 * 1024 * 1024
_SCAN_ARTIFACT_TEMPLATE = "scan_{target}.nmap.xml"
_SAFE_NAME_EXTRA = "-_."
_LAZYMODE_DEADLINE_ENV = "LAZYOWN_LAZYMODE_DEADLINE_EPOCH"
_DEADLINE_MARGIN_SEC = 2.0


def _cap_timeout(timeout: float) -> float:
    """Cap one SDK command timeout to the enclosing lazymode deadline.

    Args:
        timeout: Requested per-command timeout in seconds.

    Returns:
        The requested timeout, narrowed to the remaining lazymode
        wall-clock budget.

    Raises:
        TimeoutError: When the enclosing lazymode deadline already passed.
    """
    try:
        requested = float(timeout)
    except (TypeError, ValueError):
        requested = 0.0
    raw_deadline = os.environ.get(_LAZYMODE_DEADLINE_ENV, "").strip()
    if not raw_deadline:
        return requested
    try:
        deadline = float(raw_deadline)
    except ValueError:
        return requested
    import time

    remaining = deadline - time.time() - _DEADLINE_MARGIN_SEC
    if remaining <= 0:
        raise TimeoutError("lazymode wall-clock deadline reached before command start")
    return max(1.0, min(requested, remaining))


def _known_ports(target: str, sessions_dir: Path) -> list[int]:
    """Return known world-model ports for *target*, sorted ascending."""
    try:
        from modules.world_model import read_state_dict

        raw = read_state_dict(sessions_dir / "world_model.json")
        entry = (raw.get("hosts", {}) or {}).get(str(target), {}) or {}
        services = entry.get("services") or {}
        rows = services.values() if isinstance(services, dict) else services
        ports: list[int] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                port = int(row.get("port", 0) or 0)
            except (TypeError, ValueError):
                port = 0
            if 0 < port < 65536 and port not in ports:
                ports.append(port)
        return sorted(ports)
    except Exception:
        return []


def _narrow_full_scan(target: str, flags: str, sessions_dir: Path) -> str:
    """Replace a full-port scan flag with the known ports for *target*."""
    known = _known_ports(target, sessions_dir)
    if not known:
        return flags
    port_list = ",".join(str(port) for port in known)
    value = str(flags or "")
    for token in ("-p-", "-p 0-65535", "-p 1-65535"):
        if token in value:
            value = value.replace(token, f"-p {port_list}")
            break
    return value


CommandRunner = Callable[[str, float | None], str]
ScopeCheck = Callable[[str, str], None]


def _safe_session_name(name: str, sessions_dir: Path) -> Path:
    """Resolve *name* to an absolute path confined to *sessions_dir*.

    Applies the mandatory two-layer defence. First every path segment is
    checked against a whitelist (alphanumerics plus ``-_.``) and rejected
    if it is a traversal token, so nested artefacts such as
    ``logs/beacon.log`` or ``10.0.0.1/80/http/out.txt`` are supported
    while ``..`` segments, absolute paths and backslashes are refused.
    Then an ``os.path.realpath`` prefix check confirms the resolved path
    stays inside the sessions directory.

    Args:
        name: Operator- or script-supplied artefact path, possibly nested.
        sessions_dir: The only directory session reads are allowed in.

    Returns:
        The validated absolute path inside *sessions_dir*.

    Raises:
        SessionPathError: When a segment is invalid or the resolved path
            escapes *sessions_dir*.
    """
    raw = str(name).strip()
    if not raw or raw.startswith("/") or "\\" in raw:
        raise SessionPathError("Invalid session artefact name")
    segments = [part for part in raw.split("/") if part not in ("", ".")]
    if not segments:
        raise SessionPathError("Invalid session artefact name")
    for part in segments:
        if part == ".." or any(c not in _SAFE_NAME_EXTRA and not c.isalnum() for c in part):
            raise SessionPathError("Invalid session artefact name")
    allowed = os.path.realpath(sessions_dir)
    candidate = os.path.realpath(os.path.join(allowed, *segments))
    if candidate != allowed and not candidate.startswith(allowed + os.sep):
        raise SessionPathError("Session path traversal blocked")
    return Path(candidate)


class ConfigApi:
    """Typed read and write access to ``payload.json``.

    Reads are always fresh so an operator edit made through the CLI while
    a lazymode script runs is observed. Writes are coerced and validated
    against the payload schema before they are persisted.
    """

    def __init__(self, payload_path: Path) -> None:
        """Bind the config API to a concrete payload file.

        Args:
            payload_path: Absolute path of the ``payload.json`` to serve.
        """
        self._payload_path = payload_path

    def all(self) -> dict[str, Any]:
        """Return the entire current payload as a fresh dict."""
        return _core_config.load_payload(self._payload_path)

    def get(self, key: str, default: Any = None) -> Any:
        """Return one payload value.

        Args:
            key: Payload key to read.
            default: Value returned when the key is absent.

        Returns:
            The stored value, or *default* when the key is missing.
        """
        return self.all().get(key, default)

    def set(self, key: str, value: Any) -> Any:
        """Coerce, validate and persist one payload value.

        Args:
            key: Payload key to write.
            value: Raw value; coerced to the key's schema kind first.

        Returns:
            The coerced value that was persisted.

        Raises:
            ConfigValidationError: When the coerced value fails schema
                validation for *key*.
        """
        coerced = coerce_value(key, value)
        issue = validate_value(key, coerced)
        if issue is not None:
            raise ConfigValidationError(f"{key}: {getattr(issue, 'message', issue)}")
        data = self.all()
        data[key] = coerced
        _core_config.save_payload(data, self._payload_path)
        return coerced


class SessionsApi:
    """Path-traversal-safe access to the ``sessions/`` campaign artefacts."""

    def __init__(self, sessions_dir: Path) -> None:
        """Bind the sessions API to the campaign-state directory.

        Args:
            sessions_dir: Absolute path of the ``sessions/`` directory.
        """
        self._sessions_dir = sessions_dir

    def list(self, pattern: str = "*") -> list[str]:
        """Return artefact names in the sessions directory.

        Args:
            pattern: Glob pattern matched against top-level entries.

        Returns:
            Sorted artefact names, empty when the directory is absent.
        """
        if not self._sessions_dir.is_dir():
            return []
        return sorted(p.name for p in self._sessions_dir.glob(pattern) if p.is_file())

    def path(self, name: str) -> str:
        """Return the validated absolute path of a session artefact.

        Args:
            name: Artefact name to resolve.

        Returns:
            The absolute path confined to the sessions directory.
        """
        return str(_safe_session_name(name, self._sessions_dir))

    def read(self, name: str, max_bytes: int = _DEFAULT_READ_MAX_BYTES) -> str:
        """Return the text content of a session artefact.

        Args:
            name: Artefact name to read.
            max_bytes: Upper bound on the number of bytes read.

        Returns:
            The decoded file content, empty when the artefact is absent.
        """
        target = _safe_session_name(name, self._sessions_dir)
        if not target.is_file():
            return ""
        with open(target, "rb") as handle:
            raw = handle.read(max_bytes)
        return raw.decode("utf-8", errors="replace")


class ReconApi:
    """Run and parse nmap against a scope-checked target."""

    def __init__(
        self,
        sessions_dir: Path,
        run: CommandRunner,
        scope_check: ScopeCheck,
        payload_path: Path | None = None,
    ) -> None:
        """Bind the recon API to its directory, runner and scope check.

        Args:
            sessions_dir: Directory scan artefacts are written to.
            run: Command runner returning combined captured output.
            scope_check: Callback raising when a target is out of scope.
            payload_path: Optional payload override for canonical commands.
        """
        self._sessions_dir = sessions_dir
        self._run = run
        self._scope_check = scope_check
        self._payload_path = payload_path

    def nmap(
        self,
        target: str,
        flags: str = _DEFAULT_NMAP_FLAGS,
        timeout: float = _DEFAULT_NMAP_TIMEOUT,
    ) -> list[dict[str, Any]]:
        """Scan *target*, persist the XML artefact and return services.

        Args:
            target: Host to scan; checked against the engagement scope.
            flags: nmap flags controlling the scan technique.
            timeout: Maximum scan runtime in seconds.

        Returns:
            Parsed service rows (port, protocol, service, product,
            version) for the scanned target.

        Raises:
            ScopeBlocked: When *target* is out of scope under enforcement.
            RuntimeError: When the nmap binary is not installed.
        """
        self._scope_check(f"nmap {flags}", target)
        if not is_binary_present("nmap"):
            raise RuntimeError("nmap binary not found")
        flags = _narrow_full_scan(target, flags, self._sessions_dir)
        timeout = _cap_timeout(timeout)
        self._sessions_dir.mkdir(parents=True, exist_ok=True)
        xml_path = _safe_session_name(_SCAN_ARTIFACT_TEMPLATE.format(target=target), self._sessions_dir)
        command = f"nmap {flags} -oX {shlex.quote(str(xml_path))} {shlex.quote(target)}"
        self._run(command, timeout)
        rows = self.ports(target)
        self._record_world_model(target, rows)
        return rows

    def bloodhound(self, target: str, timeout: float = 600.0) -> str:
        """Run canonical credentialed bloodhound-python and fuse new ZIPs.

        Args:
            target: In-scope Windows/AD target.
            timeout: Maximum collection runtime in seconds.

        Returns:
            Combined collector output plus any fusion summary lines.

        Raises:
            ScopeBlocked: When *target* is outside the scope.
            RuntimeError: When binary, domain or credentials are unavailable.
        """
        self._scope_check(f"bloodhound-python -ns {target}", target)
        if not is_binary_present("bloodhound-python"):
            raise RuntimeError("bloodhound-python binary not found")
        payload = _core_config.load_payload(self._payload_path) if self._payload_path else _core_config.load_payload()
        from modules.bloodhound_command import build_command

        canonical = build_command(
            target,
            payload=payload or {},
            sessions_dir=self._sessions_dir,
        )
        if not canonical:
            raise RuntimeError("bloodhound-python needs target, AD domain and usable credentials")
        from modules.bloodhound_ingest import ingest_changed_bloodhound_zips, snapshot_zip_state

        state = snapshot_zip_state(str(self._sessions_dir))
        output = self._run(
            f"cd {shlex.quote(str(self._sessions_dir))} && {canonical}",
            _cap_timeout(timeout),
        )
        notes = [output]
        try:
            for fusion in ingest_changed_bloodhound_zips(state, str(self._sessions_dir), target=target):
                if fusion.get("ok"):
                    notes.append(
                        f"BloodHound {fusion.get('path', '')}: "
                        f"{fusion.get('nodes', 0)} nodes, {fusion.get('edges', 0)} edges fused"
                    )
                else:
                    notes.append(f"BloodHound ingestion failed: {fusion.get('error', 'unknown error')}")
        except Exception as exc:
            _LOG.debug("bloodhound fusion failed: %s", type(exc).__name__)
        return "\n".join(part for part in notes if part)

    def _record_world_model(self, target: str, rows: list[dict[str, Any]]) -> None:
        """Persist parsed scan services into the engagement world model.

        Args:
            target: Scanned host address.
            rows: Parsed service mappings returned by :meth:`ports`.
        """
        if not rows:
            return
        try:
            from modules.world_model import WorldModel

            model = WorldModel(self._sessions_dir / "world_model.json")
            for row in rows:
                try:
                    port = int(row.get("port", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if port <= 0:
                    continue
                name = str(row.get("service", "") or row.get("name", "") or "")
                version = f"{row.get('product', '')} {row.get('version', '')}".strip()
                protocol = str(row.get("protocol", "") or "tcp")
                model.add_service(target, port=port, name=name, version=version, protocol=protocol)
        except Exception:
            return

    def ports(self, target: str) -> list[dict[str, Any]]:
        """Return parsed services from the freshest scan artefact.

        Args:
            target: Host whose scan artefact is parsed.

        Returns:
            Parsed service rows, empty when no scan artefact exists.
        """
        from modules.nmap_fingerprint import find_nmap_xml
        from modules.scan_brief import parse_nmap_services

        candidates: Iterable[str] = find_nmap_xml(target, str(self._sessions_dir))
        for candidate in candidates:
            rows = parse_nmap_services(candidate)
            if rows:
                return rows
        return []


class BofApi:
    """Catalog, stage, run and collect Beacon Object File operations.

    Offensive delivery calls pass the beacon client id through the injected
    scope check before any C2 interaction. Catalog reads and staging stay
    local to the sessions directory.
    """

    def __init__(self, sessions_dir: Path, scope_check: ScopeCheck) -> None:
        """Bind the BOF API to its sessions directory and scope check.

        Args:
            sessions_dir: Directory holding BOF staging and history state.
            scope_check: Callback raising when a target is out of scope.
        """
        self._sessions_dir = sessions_dir
        self._scope_check = scope_check

    def catalog(self, query: str = "", platform: str = "", category: str = "") -> list[dict[str, Any]]:
        """Return catalog BOFs filtered by query, platform or category.

        Args:
            query: Free-text search over name, description and technique.
            platform: Optional platform filter (``windows`` or ``linux``).
            category: Optional category filter.

        Returns:
            Catalog rows with metadata and install status.
        """
        from modules.bof_registry import BofMarketplace

        rows = BofMarketplace(sessions_dir=str(self._sessions_dir)).search(query)
        wanted_platform = str(platform or "").strip().lower()
        wanted_category = str(category or "").strip().lower()
        return [
            row
            for row in rows
            if (not wanted_platform or str(row.get("platform", "")).lower() == wanted_platform)
            and (not wanted_category or str(row.get("category", "")).lower() == wanted_category)
        ]

    def info(self, name: str) -> dict[str, Any]:
        """Return catalog metadata and install state for one BOF.

        Args:
            name: Catalog BOF name.

        Returns:
            Catalog and install details, or an error mapping when unknown.
        """
        from modules.bof_registry import BofMarketplace

        return BofMarketplace(sessions_dir=str(self._sessions_dir)).info(name)

    def stage(self, name: str) -> str | None:
        """Stage one catalog BOF for delivery through its beacon client.

        Args:
            name: Catalog BOF name.

        Returns:
            The staged artifact path, or None when no compiled object exists.
        """
        from modules.bof_delivery import BofDeliveryConfig, stage_bof

        return stage_bof(name, BofDeliveryConfig(sessions_dir=self._sessions_dir))

    def run(
        self,
        name: str,
        client_id: str,
        args: list[str] | None = None,
        wait: float = 0.0,
    ) -> dict[str, Any]:
        """Queue one BOF on a live beacon and optionally wait for output.

        Args:
            name: Catalog BOF name.
            client_id: Target beacon client id, checked against scope.
            args: Argument list joined for the BOF argument contract.
            wait: Seconds to await a result record (0 = fire and forget).

        Returns:
            Delivery outcome with command and optional result record.
        """
        self._scope_check(f"bof_run {name}", client_id)
        from modules.bof_delivery import BofDeliveryConfig, run_bof

        return run_bof(name, client_id, args=args, wait=wait, config=BofDeliveryConfig(sessions_dir=self._sessions_dir))

    def results(self, client_id: str, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent BOF execution records for one beacon client.

        Args:
            client_id: Beacon client id to read.
            limit: Maximum records to return.

        Returns:
            Newest-first BOF history records.
        """
        from modules.bof_delivery import BofDeliveryConfig, bof_results

        return bof_results(client_id, limit=limit, config=BofDeliveryConfig(sessions_dir=self._sessions_dir))


class WorldApi:
    """Read-only access to the persisted engagement world model.

    Exposes only per-host state and services; the model's separate
    credential list is never returned to a script or a prompt.
    """

    def __init__(self, sessions_dir: Path) -> None:
        """Bind the world API to the campaign-state directory.

        Args:
            sessions_dir: Directory holding ``world_model.json``.
        """
        self._sessions_dir = sessions_dir

    def host(self, target: str) -> dict[str, Any]:
        """Return the persisted world-model entry for *target*.

        Args:
            target: Host address to look up.

        Returns:
            The host mapping (state, os_hint, services, notes,
            cloud_metadata, last_updated), or an empty mapping.
        """
        try:
            from modules.world_model import read_state_dict

            raw = read_state_dict(self._sessions_dir / "world_model.json")
            hosts = raw.get("hosts", {}) or {}
            entry = hosts.get(str(target), {}) if isinstance(hosts, dict) else {}
            return dict(entry) if isinstance(entry, dict) else {}
        except Exception:
            return {}

    def services(self, target: str) -> list[dict[str, Any]]:
        """Return the known services for *target*, sorted by port.

        Args:
            target: Host address to look up.

        Returns:
            Service mappings ordered by ascending port.
        """
        raw = self.host(target).get("services") or {}
        if isinstance(raw, dict):
            rows = [row for row in raw.values() if isinstance(row, dict)]
        elif isinstance(raw, (list, tuple)):
            rows = [row for row in raw if isinstance(row, dict)]
        else:
            rows = []

        def _port(row: dict[str, Any]) -> int:
            try:
                return int(row.get("port", 0) or 0)
            except (TypeError, ValueError):
                return 0

        return sorted(rows, key=_port)


class CredsApi:
    """Explicit host-bound credential helper for lazymode scripts.

    Secrets are never exposed through ``lazy.world``; a script obtains the
    same canonical resolver used by auto_pwn and the loop through
    :meth:`for_host`, which is scope-checked and bound to one target.
    """

    def __init__(self, payload_path: Path, sessions_dir: Path, scope_check: ScopeCheck) -> None:
        """Bind the credential helper to the payload, sessions and scope.

        Args:
            payload_path: Payload file to resolve operator credentials from.
            sessions_dir: Sessions directory holding the world model.
            scope_check: Callback refusing out-of-scope hostile targets.
        """
        self._payload_path = payload_path
        self._sessions_dir = sessions_dir
        self._scope_check = scope_check

    def for_host(self, target: str, limit: int = 5) -> list[dict[str, Any]]:
        """Return host-bound credentials for *target*.

        Args:
            target: Host IP or name; must be in engagement scope.
            limit: Maximum credential rows returned.

        Returns:
            Mappings with ``username``, ``password``, ``hash``, ``source``,
            ``service`` and ``confirmed`` for *target* only.
        """
        from core.credential_source import resolve_for_host

        host = str(target or "").strip()
        if not host:
            return []
        self._scope_check("credentials", host)
        payload = _core_config.load_payload(self._payload_path) or {}
        rows = resolve_for_host(
            host,
            payload=payload,
            sessions_dir=self._sessions_dir,
            limit=max(1, min(20, int(limit or 5))),
        )
        return [row.as_dict() for row in rows]


class Lazy:
    """The LazyOwn programmatic facade.

    Instantiate once per lazymode script and reach the framework through
    its namespaces. All offensive helpers are scope-checked; the command
    runner and scope check are injectable so the surface is testable and
    so a runner can enforce the operator's scope posture.
    """

    def __init__(
        self,
        payload_path: str | os.PathLike[str] | None = None,
        sessions_dir: str | os.PathLike[str] | None = None,
        scope_check: ScopeCheck | None = None,
        command_runner: CommandRunner | None = None,
    ) -> None:
        """Build the facade and its namespaces.

        Args:
            payload_path: Override for the ``payload.json`` path.
            sessions_dir: Override for the ``sessions/`` directory.
            scope_check: Callback raising ``ScopeBlocked`` for out-of-scope
                targets; when omitted the scope guard is dormant.
            command_runner: Runner returning combined captured output;
                defaults to the shared ``core.process.run_command``.
        """
        self._payload_path = Path(payload_path) if payload_path else _DEFAULT_PAYLOAD_PATH
        self._sessions_dir = Path(sessions_dir) if sessions_dir else _DEFAULT_SESSIONS_DIR
        self._scope_check: ScopeCheck = scope_check or (lambda command, target: None)
        self._run: CommandRunner = command_runner or run_command
        self.config = ConfigApi(self._payload_path)
        self.sessions = SessionsApi(self._sessions_dir)
        self.recon = ReconApi(self._sessions_dir, self._run, self._scope_check, self._payload_path)
        self.world = WorldApi(self._sessions_dir)
        self.creds = CredsApi(self._payload_path, self._sessions_dir, self._scope_check)
        self.bof = BofApi(self._sessions_dir, self._scope_check)

    def sh(self, command: str, timeout: float | None = _DEFAULT_SH_TIMEOUT) -> str:
        """Run one shell command on the operator host and return its output.

        This is the local attack-tooling escape hatch, not a remote target
        shell: ``whoami``/``tasklist``/``ipconfig`` here describe the
        operator workstation and are refused. The command is passed through
        the scope check with an empty target; under ``enforce`` posture
        network tools and opaque interpreter wrappers with no resolvable
        target are refused (deny-by-default) and a child-side egress sandbox
        bounds direct sockets.

        Args:
            command: Shell command line to execute.
            timeout: Optional per-command timeout in seconds.

        Returns:
            The combined stdout and stderr output.

        Raises:
            HostCommandBlocked: When the line is a target-native command
                that must go through a remote execution channel instead.
        """
        payload: dict[str, Any] = {}
        try:
            payload = _core_config.load_payload(self._payload_path) or {}
        except Exception:
            payload = {}
        try:
            from modules.bloodhound_command import repair_command

            repaired = repair_command(
                command,
                payload=payload,
                sessions_dir=self._sessions_dir,
            )
            if repaired[0]:
                command = repaired[0]
        except Exception as exc:
            _LOG.debug("bloodhound command repair skipped: %s", type(exc).__name__)
        try:
            from modules import lazy_osinfer
            from modules.loop.host_command_guard import local_command_refusal

            target = str(payload.get("rhost") or payload.get("target") or "").strip()
            host_os = lazy_osinfer.host_os_for_target(target) if target else ""
            refusal = local_command_refusal(command, host_os, remote_target=bool(target), target=target)
            if refusal:
                raise HostCommandBlocked(refusal)
        except HostCommandBlocked:
            raise
        except Exception as exc:
            _LOG.debug("host command guard skipped: %s", type(exc).__name__)
        self._scope_check(command, "")
        bounded = _cap_timeout(timeout) if timeout is not None else None
        return self._run(command, bounded)

    def search_exploits(self, query: str, timeout: float = _DEFAULT_SEARCH_TIMEOUT) -> str:
        """Return searchsploit results for *query*.

        Args:
            query: Service and version text to search for.
            timeout: Maximum search runtime in seconds.

        Returns:
            The searchsploit output, or a notice when the binary is
            absent.
        """
        if not is_binary_present("searchsploit"):
            return "searchsploit binary not found"
        return self._run(f"searchsploit {shlex.quote(query)}", timeout)
