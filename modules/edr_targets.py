"""Gym machine discovery and guest execution for EDR administration.

Resolves Windows lab machines (WinBox and the AD training lab) and Linux
Docker gym containers, exposing one transport-neutral surface for the EDR
catalogue and the beacon mutation oracle:

- ``winbox`` transport: WinBox CLI virtio-fs upload + guest-agent exec.
- ``winrm`` transport: netexec SMB put-file + WinRM exec for AD lab guests.
- ``docker`` transport: ``docker exec`` + ``docker cp`` for Linux gyms.

Discovery is read-only and never starts or stops a gym.
"""

from __future__ import annotations

import base64
import ipaddress
import re
import shlex
import shutil
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.network import is_unspecified_bind
from core.safe_exec import safe_run_argv

ACTIVE_STATES = frozenset({"running", "starting", "paused", "saved", "resuming"})
WINBOX_SCENARIO = "winbox"
AD_LAB_SCENARIO = "ad-training-lab"
DOCKER_TRANSPORT = "docker"
WINDOWS_PLATFORM = "windows"
LINUX_PLATFORM = "linux"
MACHINE_ALIAS_RE = re.compile(r"[^a-z0-9_.:-]+")
DOCKER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
NXC_TOOLS = ("nxc", "netexec")
MANUAL_DOCKER_GYMS = {"php2shell-target": "php2shell"}


@dataclass(frozen=True)
class EdrMachine:
    """One lab machine that can host an EDR or a beacon."""

    id: str
    name: str
    ip: str
    transport: str
    scenario: str = ""
    vm_name: str = ""
    role: str = ""
    state: str = ""
    running: bool = False
    active_gym: bool = False
    run_id: str = ""
    challenge_id: str = ""
    aliases: tuple[str, ...] = field(default_factory=tuple)
    platform: str = WINDOWS_PLATFORM
    container: str = ""

    def to_mapping(self) -> dict[str, Any]:
        """Serialize the machine description for CLI output."""
        return {
            "id": self.id,
            "name": self.name,
            "ip": self.ip,
            "transport": self.transport,
            "scenario": self.scenario,
            "vm_name": self.vm_name,
            "role": self.role,
            "state": self.state,
            "running": self.running,
            "active_gym": self.active_gym,
            "run_id": self.run_id,
            "challenge_id": self.challenge_id,
            "aliases": list(self.aliases),
            "platform": self.platform,
            "container": self.container,
        }


def _norm(value: str) -> str:
    return MACHINE_ALIAS_RE.sub("-", str(value or "").strip().lower()).strip("-")


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(str(value or "").strip())
        return True
    except ValueError:
        return False


def _safe_aliases(values: tuple[str, ...]) -> tuple[str, ...]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = _norm(value)
        if key and key not in seen:
            seen.add(key)
            cleaned.append(key)
    return tuple(cleaned)


def _winbox_machine() -> list[EdrMachine]:
    try:
        from modules import winbox_gym

        if not winbox_gym.binary_path():
            return []
        status = winbox_gym.vm_status() or {}
    except Exception:
        return []
    state = str(status.get("state", "") or "").strip().lower()
    ip = str(status.get("ip", "") or "").strip()
    running = state in ACTIVE_STATES
    if not state and not ip:
        return []
    aliases = _safe_aliases(("winbox", "winbox-vm", "winbox_vm", "winbox-windows"))
    return [
        EdrMachine(
            id="winbox",
            name="WinBox",
            ip=ip,
            transport="winbox",
            scenario=WINBOX_SCENARIO,
            vm_name="winbox",
            role="vm",
            state=state,
            running=running,
            aliases=aliases,
        )
    ]


def _ad_training_machines() -> list[EdrMachine]:
    try:
        from modules import ad_training_lab

        status = ad_training_lab.status()
    except Exception:
        return []
    rows: list[EdrMachine] = []
    for item in status.get("machines") or []:
        if not isinstance(item, dict):
            continue
        if item.get("enabled") is False:
            continue
        vm = str(item.get("vm", "") or item.get("vm_name", "") or "").strip()
        ip = str(item.get("ip", "") or "").strip()
        if not vm and not ip:
            continue
        role = str(item.get("role", "") or "").strip().lower()
        state = str(item.get("state", "") or "").strip().lower()
        running = bool(item.get("reachable")) or state in ACTIVE_STATES
        role_aliases = {
            "dc": ("dc01", "dc", "domain-controller", "dc.lazylab.local"),
            "ws1": ("ws1", "ws01", "workstation", "ws1.lazylab.local"),
        }.get(role, (role,))
        machine_id = (vm or ip or role or "ad-machine").lower()
        rows.append(
            EdrMachine(
                id=machine_id,
                name=vm or ip or role,
                ip=ip,
                transport="winrm",
                scenario=AD_LAB_SCENARIO,
                vm_name=vm,
                role=role,
                state=state,
                running=running,
                aliases=_safe_aliases((machine_id, vm, ip, role, *role_aliases)),
            )
        )
    return rows


def _docker_scenario(scenario: str) -> bool:
    """Return True when a gym scenario is backed by a Docker container."""
    name = str(scenario or "").strip()
    if not name:
        return False
    if name in MANUAL_DOCKER_GYMS:
        return True
    try:
        from modules import lab_runtime

        info = lab_runtime.LAB_SCENARIOS.get(name)
        if isinstance(info, dict) and not info.get("vm_backend"):
            return True
        if name in lab_runtime.RANGE_PROFILES:
            return True
    except Exception:
        return False
    return False


def _lab_scenario_for_container(container: str) -> str:
    """Map a running lab/range container name to its scenario key."""
    name = str(container or "").strip()
    for prefix in ("lazyown-lab-", "lazyown-range-"):
        if name.startswith(prefix) and len(name) > len(prefix):
            return name[len(prefix) :]
    return MANUAL_DOCKER_GYMS.get(name, "")


def _running_manual_docker_gyms() -> list[str]:
    """Return running manually launched Docker gym containers."""
    if not MANUAL_DOCKER_GYMS:
        return []
    try:
        result = safe_run_argv(
            ["docker", "ps", "--format", "{{.Names}}"],
            timeout=5,
            capture_output=True,
        )
    except Exception:
        return []
    if result.returncode != 0:
        return []
    names = {line.strip() for line in (result.stdout or "").splitlines() if line.strip()}
    return [name for name in MANUAL_DOCKER_GYMS if name in names]


def _container_for_scenario(scenario: str) -> str:
    """Return the known container name for a Docker gym scenario."""
    name = str(scenario or "").strip()
    if not name:
        return ""
    for container, mapped in MANUAL_DOCKER_GYMS.items():
        if mapped == name:
            return container
    try:
        from modules import lab_runtime

        info = lab_runtime.LAB_SCENARIOS.get(name)
        if isinstance(info, dict) and not info.get("vm_backend"):
            return lab_runtime.container_name(name)
    except Exception:
        return ""
    return ""


def _docker_machines() -> list[EdrMachine]:
    """Discover Linux Docker gym containers currently running."""
    try:
        from modules import lab_runtime

        containers = list(lab_runtime.running_containers()) + list(lab_runtime.running_range_containers())
    except Exception:
        containers = []
    containers.extend(_running_manual_docker_gyms())
    rows: list[EdrMachine] = []
    seen: set[str] = set()
    for container in containers:
        name = str(container or "").strip()
        if not name or name in seen or not DOCKER_NAME_RE.match(name):
            continue
        seen.add(name)
        scenario = _lab_scenario_for_container(name)
        if not scenario:
            continue
        try:
            from modules import lab_runtime

            ip = str(lab_runtime.container_ip(name) or "").strip()
        except Exception:
            ip = ""
        aliases = _safe_aliases(
            (
                name,
                scenario,
                f"docker:{scenario}",
                f"docker-{scenario}",
                *(("php2shell", "php2shell-docker") if name in MANUAL_DOCKER_GYMS else ()),
            )
        )
        rows.append(
            EdrMachine(
                id=name,
                name=f"{scenario} (docker)",
                ip=ip,
                transport=DOCKER_TRANSPORT,
                scenario=scenario,
                state="running",
                running=True,
                aliases=aliases,
                platform=LINUX_PLATFORM,
                container=name,
            )
        )
    return rows


def _active_gym_annotations(payload: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    try:
        from modules import gym_registry

        runs = gym_registry.get_active_runs()
        definitions = gym_registry.load_definitions()
    except Exception:
        return []
    rows: list[dict[str, Any]] = []
    for run in runs:
        challenge = str(run.get("challenge_id", "") or "")
        definition = definitions.get(challenge) or {}
        scenario = str(definition.get("scenario", "") or "")
        if scenario not in (WINBOX_SCENARIO, AD_LAB_SCENARIO) and not _docker_scenario(scenario):
            continue
        targets: list[str] = []
        try:
            targets = gym_registry.run_targets(run, payload=payload)
        except Exception:
            targets = []
        explicit = str(run.get("target", "") or "").strip()
        if explicit and explicit not in targets:
            targets.insert(0, explicit)
        rows.append(
            {
                "run_id": str(run.get("run_id", "") or ""),
                "challenge_id": challenge,
                "scenario": scenario,
                "targets": [value for value in targets if value],
            }
        )
    return rows


def _annotate(machines: list[EdrMachine], annotations: list[dict[str, Any]]) -> list[EdrMachine]:
    result: list[EdrMachine] = []
    by_ip = {machine.ip: machine for machine in machines if machine.ip}
    for machine in machines:
        active = [
            row
            for row in annotations
            if (machine.ip and machine.ip in set(row.get("targets") or ()))
            or (row.get("scenario") == machine.scenario and not row.get("targets"))
        ]
        if active:
            first = active[0]
            machine = EdrMachine(
                **{
                    **machine.to_mapping(),
                    "aliases": machine.aliases,
                    "active_gym": True,
                    "run_id": first["run_id"],
                    "challenge_id": first["challenge_id"],
                    "running": machine.running or machine.scenario == WINBOX_SCENARIO,
                }
            )
        result.append(machine)
    known_ips = {machine.ip for machine in result if machine.ip}
    for row in annotations:
        for target in row.get("targets") or ():
            if target in known_ips:
                continue
            if not _is_ip(target):
                continue
            scenario = str(row.get("scenario", "") or "")
            machine_id = f"{row['run_id']}:{target}"
            result.append(
                EdrMachine(
                    id=machine_id,
                    name=f"{row['challenge_id'] or scenario} ({target})",
                    ip=target,
                    transport="winbox" if scenario == WINBOX_SCENARIO else "winrm",
                    scenario=scenario,
                    state="running" if scenario == WINBOX_SCENARIO else "unknown",
                    running=True,
                    active_gym=True,
                    run_id=str(row.get("run_id", "") or ""),
                    challenge_id=str(row.get("challenge_id", "") or ""),
                    aliases=_safe_aliases((machine_id, target, row["run_id"], row["challenge_id"])),
                    platform=LINUX_PLATFORM if _docker_scenario(scenario) else WINDOWS_PLATFORM,
                    container=_container_for_scenario(scenario),
                )
            )
    return result


def discover(payload: dict[str, Any] | None = None) -> list[EdrMachine]:
    """Discover Windows and Linux Docker gym machines plus active run state.

    Args:
        payload: Optional payload mapping override for gym target resolution.

    Returns:
        Deduplicated machine rows; discovery errors degrade to an empty
        part without raising.
    """
    machines = _winbox_machine() + _ad_training_machines() + _docker_machines()
    machines = _annotate(machines, _active_gym_annotations(payload))
    deduped: list[EdrMachine] = []
    seen: set[str] = set()
    for machine in machines:
        key = f"{machine.transport}:{machine.id}:{machine.ip}"
        if key in seen:
            continue
        seen.add(key)
        deduped.append(machine)
    return deduped


def _matches(machine: EdrMachine, selector: str) -> bool:
    wanted = str(selector or "").strip().lower()
    if not wanted:
        return False
    wanted_norm = _norm(wanted)
    values = {
        str(machine.id),
        str(machine.name),
        str(machine.ip),
        str(machine.vm_name),
        str(machine.role),
        str(machine.run_id),
        str(machine.challenge_id),
        *machine.aliases,
    }
    normalized = {_norm(value) for value in values if str(value).strip()} | {value.lower() for value in values if value}
    return wanted.lower() in normalized or wanted_norm in normalized


def _platform_hint(payload: dict[str, Any] | None) -> str:
    value = str((payload or {}).get("_edr_platform", "") or "").strip().lower()
    return value if value in (WINDOWS_PLATFORM, LINUX_PLATFORM) else ""


def resolve_machine(selector: str = "", payload: dict[str, Any] | None = None) -> tuple[EdrMachine | None, str]:
    """Resolve one gym machine by alias, IP, VM name, container or active run.

    Args:
        selector: Machine alias/IP/VM/container/run id; empty selects the
            active or single running gym machine.
        payload: Optional payload mapping override; internal
            ``_edr_platform`` narrows selection to one platform.

    Returns:
        ``(machine, error)``; machine is None on ambiguity or no match.
    """
    hint = _platform_hint(payload)
    machines = discover(payload)
    if hint:
        machines = [machine for machine in machines if machine.platform == hint]
    label = hint or WINDOWS_PLATFORM
    wanted = str(selector or "").strip()
    if wanted:
        matches = [machine for machine in machines if _matches(machine, wanted)]
        if not matches:
            try:
                from modules import gym_registry

                runs = gym_registry.get_active_runs(selector=wanted)
            except Exception:
                runs = []
            run_ids = {str(run.get("run_id", "") or "") for run in runs}
            matches = [machine for machine in machines if machine.run_id and machine.run_id in run_ids]
        if len(matches) == 1:
            return matches[0], ""
        if len(matches) > 1:
            ids = ", ".join(machine.id for machine in matches)
            return None, f"multiple {label} gym machines match '{wanted}': {ids}; pass a machine id"
        if _is_ip(wanted):
            return (
                EdrMachine(
                    id=wanted,
                    name=wanted,
                    ip=wanted,
                    transport="winrm",
                    state="unknown",
                    running=True,
                    aliases=_safe_aliases((wanted,)),
                ),
                "",
            )
        return None, f"unknown {label} gym machine: {wanted}"
    active = [machine for machine in machines if machine.active_gym and machine.running]
    if len(active) == 1:
        return active[0], ""
    if len(active) > 1:
        ids = ", ".join(machine.id for machine in active)
        return None, f"multiple active {label} gym machines ({ids}); pass machine or --target"
    running = [machine for machine in machines if machine.running]
    if len(running) == 1:
        return running[0], ""
    if len(running) > 1:
        rhost = str((payload or {}).get("rhost", "") or "").strip()
        if rhost:
            by_rhost = [machine for machine in running if machine.ip == rhost]
            if len(by_rhost) == 1:
                return by_rhost[0], ""
        winbox_rows = [machine for machine in running if machine.transport == "winbox"]
        if len(winbox_rows) == 1:
            return winbox_rows[0], ""
        ids = ", ".join(machine.id for machine in running)
        return None, f"multiple {label} gym machines running ({ids}); pass machine or --target"
    if machines:
        ids = ", ".join(machine.id for machine in machines)
        return None, f"{label} gym machines are not running ({ids}); start the gym first"
    return None, f"no {label} gym machine found (WinBox, AD training lab or Docker gym)"


def resolve_for_target(target: str, payload: dict[str, Any] | None = None) -> EdrMachine | None:
    """Return the machine owning an IP/alias, or None when unknown."""
    wanted = str(target or "").strip()
    if not wanted:
        return None
    machine, _error = resolve_machine(wanted, payload)
    return machine


def _docker_container(machine: EdrMachine) -> str:
    """Return a validated Docker container name for one machine."""
    name = str(machine.container or machine.id or "").strip()
    return name if DOCKER_NAME_RE.match(name) else ""


def _docker_exec(container: str, command: str, timeout_s: int) -> tuple[bool, str]:
    """Run one shell command inside a Docker gym container."""
    try:
        result = safe_run_argv(
            ["docker", "exec", container, "sh", "-lc", str(command)],
            timeout=max(1, int(timeout_s)),
            capture_output=True,
        )
    except Exception as exc:
        return False, f"docker exec failed: {exc}"
    output = ((result.stdout or "") + (result.stderr or "")).strip()
    return result.returncode == 0, output


def guest_exec(
    machine: EdrMachine,
    command: str,
    timeout_s: int = 120,
    payload: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Run one command on a resolved gym machine.

    Args:
        machine: Target machine (Windows VM or Linux Docker gym).
        command: Windows command line or Linux shell command.
        timeout_s: Execution budget in seconds.
        payload: Payload mapping for WinRM credentials.

    Returns:
        ``(ok, output)``; failures return the captured error text.
    """
    if machine.transport == DOCKER_TRANSPORT:
        container = _docker_container(machine)
        if not container:
            return False, f"invalid Docker container for machine: {machine.id}"
        return _docker_exec(container, command, timeout_s)
    if machine.transport == "winbox":
        try:
            from modules import winbox_gym

            result = winbox_gym.run_cli(
                ["exec", "--timeout", str(int(timeout_s)), *winbox_command_argv(command)],
                timeout=min(winbox_gym.EXE_TIMEOUT_MAX, max(winbox_gym.MIN_TIMEOUT_SEC, int(timeout_s) + 30)),
            )
            return bool(result.get("ok")), str(result.get("output", "") or "")
        except Exception as exc:
            return False, f"winbox exec failed: {exc}"
    from modules.lazy_handoff import _winrm_exec, _winrm_exec_ps

    user, password = _winrm_credentials(payload, machine.ip)
    if not user or not password:
        return False, "WinRM credentials unavailable (set start_user/start_pass)"
    stripped = command.strip()
    if stripped.lower().startswith("powershell") or stripped.lower().startswith("pwsh"):
        return _winrm_exec_ps(machine.ip, user, password, stripped, timeout_s)
    return _winrm_exec(machine.ip, user, password, command, timeout_s)


def guest_upload(
    machine: EdrMachine,
    local: Path,
    guest_path: str,
    payload: dict[str, Any] | None = None,
    timeout_s: int = 300,
) -> tuple[bool, str]:
    """Upload one local file to a resolved gym machine.

    Args:
        machine: Target machine.
        local: Local file path.
        guest_path: Windows destination path.
        payload: Payload mapping for WinRM credentials.
        timeout_s: Upload budget in seconds.

    Returns:
        ``(ok, output)``.
    """
    path = Path(local)
    if not path.is_file():
        return False, f"local file missing: {path}"
    if machine.transport == DOCKER_TRANSPORT:
        container = _docker_container(machine)
        if not container:
            return False, f"invalid Docker container for machine: {machine.id}"
        target = str(guest_path or "").strip()
        if not target.startswith("/") or ":" in target:
            return False, f"docker upload requires an absolute container path: {guest_path}"
        try:
            result = safe_run_argv(
                ["docker", "cp", str(path), f"{container}:{target}"],
                timeout=max(1, int(timeout_s)),
                capture_output=True,
            )
        except Exception as exc:
            return False, f"docker cp failed: {exc}"
        output = ((result.stdout or "") + (result.stderr or "")).strip()
        return result.returncode == 0, output[-600:]
    if machine.transport == "winbox":
        try:
            from modules import winbox_gym

            result = winbox_gym.run_cli(["upload", str(path), guest_path], timeout=timeout_s)
            return bool(result.get("ok")), str(result.get("output", "") or "")
        except Exception as exc:
            return False, f"winbox upload failed: {exc}"
    from modules.lazy_handoff import _password_file, _resolve_handoff_credentials

    user, password = _resolve_handoff_credentials(payload or {}, machine.ip)
    if not user or not password:
        return False, "WinRM credentials unavailable (set start_user/start_pass)"
    binary = ""
    for tool in NXC_TOOLS:
        resolved = shutil.which(tool)
        if resolved:
            binary = resolved
            break
    if not binary:
        return False, "netexec/nxc is not installed; cannot upload over SMB"
    remote_path = str(guest_path or "")
    if re.match(r"^[A-Za-z]:[\\/]", remote_path):
        remote_path = remote_path[2:]
    if not remote_path.startswith("\\"):
        remote_path = "\\" + remote_path.lstrip("\\")
    try:
        with _password_file(password) as password_path:
            completed = safe_run_argv(
                [
                    binary,
                    "smb",
                    machine.ip,
                    "-u",
                    user,
                    "-p",
                    password_path,
                    "--share",
                    "C$",
                    "--put-file",
                    str(path),
                    remote_path,
                ],
                timeout=timeout_s,
                capture_output=True,
            )
    except Exception as exc:
        return False, f"nxc put-file failed: {exc}"
    output = (completed.stdout or "") + (completed.stderr or "")
    return completed.returncode == 0, output[-600:]


def _winrm_credentials(payload: dict[str, Any] | None, target: str = "") -> tuple[str, str]:
    from modules.lazy_handoff import _resolve_handoff_credentials

    return _resolve_handoff_credentials(payload or {}, str(target or ""))


def _encode_powershell(script: str) -> str:
    return base64.b64encode(str(script).encode("utf-16-le")).decode("ascii")


def winbox_powershell_argv(script: str) -> list[str]:
    """Return winbox exec arguments for one PowerShell script.

    ``winbox exec`` joins argv tokens without quoting, so ``-Command`` with
    pipes/redirection loses shell semantics. ``-EncodedCommand`` keeps the
    script as one unambiguous token.
    """
    return ["powershell", "-NoProfile", "-EncodedCommand", _encode_powershell(script)]


def winbox_command_argv(command: str) -> list[str]:
    """Convert a Windows command string into quote-safe winbox exec argv."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return [command]
    if not tokens:
        return []
    first = tokens[0].lower()
    if first in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
        lower = [token.lower() for token in tokens]
        if "-encodedcommand" in lower or "-enc" in lower or "-e" in lower:
            return tokens
        for flag in ("-command", "-c"):
            if flag in lower:
                index = lower.index(flag)
                script = " ".join(tokens[index + 1 :])
                return winbox_powershell_argv(script)
        return tokens
    return tokens


def guest_exec_powershell(
    machine: EdrMachine,
    script: str,
    timeout_s: int = 120,
    payload: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Run a PowerShell script on WinBox or WinRM without quoting loss."""
    if machine.transport == "winbox":
        try:
            from modules import winbox_gym

            result = winbox_gym.run_cli(
                ["exec", "--timeout", str(int(timeout_s)), *winbox_powershell_argv(script)],
                timeout=min(winbox_gym.EXE_TIMEOUT_MAX, max(winbox_gym.MIN_TIMEOUT_SEC, int(timeout_s) + 30)),
            )
            return bool(result.get("ok")), str(result.get("output", "") or "")
        except Exception as exc:
            return False, f"winbox exec failed: {exc}"
    from modules.lazy_handoff import _winrm_exec_ps

    user, password = _winrm_credentials(payload, machine.ip)
    if not user or not password:
        return False, "WinRM credentials unavailable (set start_user/start_pass)"
    return _winrm_exec_ps(machine.ip, user, password, script, timeout_s)


def _route_source_ip(target: str) -> str:
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.settimeout(1.0)
            probe.connect((target, 9))
            return str(probe.getsockname()[0])
        finally:
            probe.close()
    except OSError:
        return ""


def verified_running(profile: Any, ok: bool, output: str) -> bool:
    """Judge an EDR verify command output without trusting only exit status.

    Windows guest-agent execution often reports transport success even when
    ``sc query`` prints ``STOPPED``; Linux Docker checks print ``RUNNING``
    or ``STOPPED`` (or ``systemctl is-active`` output). A visible stopped or
    inactive state wins; a running/active state is positive and the
    transport flag is the fallback for custom verify scripts.
    """
    text = str(output or "")
    upper = text.upper()
    if "STOPPED" in upper and "RUNNING" not in upper:
        return False
    lowered = text.lower()
    if re.search(r"\bnot\s+running\b", lowered):
        return False
    negative = re.search(r"\b(stopped|inactive|dead|failed|unavailable)\b", lowered)
    positive = re.search(r"\b(running|active|started)\b", lowered)
    if positive:
        return True
    if negative:
        return False
    return bool(ok)


def prepare_payload_for_machine(machine: EdrMachine | None, payload: dict[str, Any]) -> dict[str, Any]:
    """Return a payload copy whose C2 host is reachable from the machine.

    When the configured C2 bind interface is on another subnet than the
    machine's route to the host, transparent TCP forwarders are started on
    the reachable host interface for the C2 and HTTP stage ports.
    """
    data = dict(payload or {})
    if machine is None or not machine.ip:
        return data
    bind_host = str(data.get("c2_bind_address", "") or "").strip()
    if is_unspecified_bind(bind_host):
        bind_host = str(data.get("lhost", "") or "").strip()
    if not bind_host:
        return data
    route_host = _route_source_ip(machine.ip)
    if not route_host or route_host == bind_host:
        return data
    from modules.c2_relay import ensure_forwarder

    upstream = "127.0.0.1" if is_unspecified_bind(bind_host) else bind_host
    ports = {
        int(data.get("c2_port", 4444) or 4444),
        int(data.get("http_port", 8080) or 8080),
    }
    for port in sorted(ports):
        if port > 0:
            ensure_forwarder(route_host, port, upstream, port)
    data["c2_bind_address"] = route_host
    return data


__all__ = [
    "AD_LAB_SCENARIO",
    "DOCKER_TRANSPORT",
    "EdrMachine",
    "LINUX_PLATFORM",
    "WINBOX_SCENARIO",
    "WINDOWS_PLATFORM",
    "discover",
    "guest_exec",
    "guest_exec_powershell",
    "guest_upload",
    "prepare_payload_for_machine",
    "resolve_for_target",
    "resolve_machine",
    "verified_running",
    "winbox_command_argv",
    "winbox_powershell_argv",
]
