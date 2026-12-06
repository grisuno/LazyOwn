"""VirtualBox lifecycle for the external AD training lab.

The lab is a registered VirtualBox Windows Server domain controller on the
operator's host-only network, not a Docker scenario. This module is the
single control plane used by ``lab start``, ``lab stop``, ``lab status``
and ``gym start``; every child process runs in argv form through
:func:`core.safe_exec.safe_run_argv` and no shell is involved.
"""

from __future__ import annotations

import ipaddress
import re
import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml

from core.config import load_payload
from core.safe_exec import safe_run_argv

LAB_ID = "ad-training-lab"
CONFIG_KEY = "ad_training_lab"
REPO_URL = "https://github.com/brmkit/ad-training-lab.git"
SOURCE_DIR = "src"
LUDUS_CONFIG_REL = Path("ludus") / "config.yml"
LUDUS_HOSTS_REL = Path("ludus") / "hosts.yml"
VM_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
VMSTATE_RE = re.compile(r'^VMState="([^"]+)"', re.MULTILINE)

VBOXMANAGE_CANDIDATES = (
    "VBoxManage",
    "/usr/bin/VBoxManage",
    "/usr/local/bin/VBoxManage",
)

DEFAULT_VM_NAME = "brmkit-dc01"
DEFAULT_GUEST_IP = "192.168.56.10"
DEFAULT_HOST_INTERFACE = "vboxnet0"
DEFAULT_DISK_REL = "vm/dc01.vdi"
DEFAULT_ISO_REL = "iso/autounattend.iso"
DEFAULT_PROVISION_REL = "provision-dc01.ps1"
DEFAULT_START_TYPE = "headless"
DEFAULT_STOP_MODE = "acpi"

VBOX_TIMEOUT_SEC = 60.0
START_SETTLE_TIMEOUT_SEC = 120.0
STOP_SETTLE_TIMEOUT_SEC = 90.0
SETTLE_POLL_SEC = 3.0
GUEST_PROBE_TIMEOUT_SEC = 2.0
GUEST_PROBE_PORTS = (445, 389)

RUNNING_STATES = frozenset({"running", "starting"})
ACTIVE_STATES = RUNNING_STATES | frozenset({"paused", "saved", "stopping", "resuming"})
STOPPED_STATES = frozenset({"poweroff", "aborted"})

Runner = Callable[[list[str], float], subprocess.CompletedProcess[str]]
Notify = Callable[[str], None]
Probe = Callable[[str], bool]


def _default_runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Run one argv through the shared safe execution primitive.

    Args:
        argv: Program and arguments.
        timeout: Wall-clock timeout in seconds.

    Returns:
        The completed process.
    """
    return safe_run_argv(argv, timeout=timeout)


def config(payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Resolve the AD training lab configuration from ``payload.json``.

    Args:
        payload: Optional injected payload mapping (tests and callers that
            already loaded the config).

    Returns:
        Mapping with ``vm_name``, ``guest_ip``, ``host_interface``,
        ``disk``, ``iso``, ``provision``, ``start_type`` and ``stop_mode``.

    Raises:
        ValueError: If the configured VM name is not a safe identifier.
    """
    data = dict(payload if payload is not None else (load_payload() or {}))
    section = dict(data.get(CONFIG_KEY) or {})
    vm_name = str(section.get("vm_name", "") or DEFAULT_VM_NAME).strip()
    if not VM_NAME_RE.fullmatch(vm_name):
        raise ValueError(f"invalid ad_training_lab.vm_name: {vm_name!r}")
    return {
        "vm_name": vm_name,
        "guest_ip": str(section.get("guest_ip", "") or DEFAULT_GUEST_IP).strip(),
        "host_interface": str(section.get("host_interface", "") or DEFAULT_HOST_INTERFACE).strip(),
        "disk": str(section.get("disk", "") or DEFAULT_DISK_REL).strip(),
        "iso": str(section.get("iso", "") or DEFAULT_ISO_REL).strip(),
        "provision": str(section.get("provision", "") or DEFAULT_PROVISION_REL).strip(),
        "start_type": str(section.get("start_type", "") or DEFAULT_START_TYPE).strip(),
        "stop_mode": str(section.get("stop_mode", "") or DEFAULT_STOP_MODE).strip().lower(),
    }


def root() -> Path:
    """Return the configured external lab root directory."""
    from modules.orchestrator_config import ad_lab_install_path

    return Path(ad_lab_install_path()).expanduser()


def repo_url() -> str:
    """Return the upstream GitHub repository for the training lab."""
    return REPO_URL


def source_root(lab_root: Path | None = None) -> Path:
    """Return the directory the GitHub lab source is cloned into."""
    return Path(lab_root or root()) / SOURCE_DIR


def source_present(lab_root: Path | None = None) -> bool:
    """Return True when the cloned lab source (ludus config/hosts) exists."""
    base = source_root(lab_root)
    return (base / LUDUS_CONFIG_REL).is_file() or (base / LUDUS_HOSTS_REL).is_file()


def machines(lab_root: Path | None = None) -> list[dict[str, Any]]:
    """Return the lab machine inventory from the cloned GitHub source.

    Reads ``<root>/src/ludus/config.yml`` (preferred) or ``hosts.yml``. The
    upstream range addresses use a ``LUDUSRANGENUMBER`` placeholder; callers
    resolve concrete addresses with :func:`machine_addresses`.

    Args:
        lab_root: Optional lab root override (tests).

    Returns:
        One dict per machine with ``vm_name``, ``hostname``, ``template``,
        ``vlan``, ``ip_last_octet``, ``group`` and ``ansible_host`` keys.
    """
    base = source_root(lab_root)
    config_path = base / LUDUS_CONFIG_REL
    if config_path.is_file():
        try:
            data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            data = {}
        rows: list[dict[str, Any]] = []
        for item in data.get("ludus") or []:
            if not isinstance(item, Mapping):
                continue
            rows.append(
                {
                    "vm_name": str(item.get("vm_name", "") or ""),
                    "hostname": str(item.get("hostname", "") or ""),
                    "template": str(item.get("template", "") or ""),
                    "vlan": item.get("vlan"),
                    "ip_last_octet": item.get("ip_last_octet"),
                    "group": "linux" if item.get("linux") else "windows",
                    "ansible_host": "",
                }
            )
        if rows:
            return rows
    hosts_path = base / LUDUS_HOSTS_REL
    if not hosts_path.is_file():
        return []
    try:
        data = yaml.safe_load(hosts_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    rows = []
    for group in ("windows", "ubuntu"):
        section = data.get(group) or {}
        for name, entry in (section.get("hosts") or {}).items():
            entry = entry if isinstance(entry, Mapping) else {}
            rows.append(
                {
                    "vm_name": str(name),
                    "hostname": str(entry.get("dns_domain", name) or name),
                    "template": "",
                    "vlan": 10,
                    "ip_last_octet": None,
                    "group": group,
                    "ansible_host": str(entry.get("ansible_host", "") or ""),
                }
            )
    return rows


def machine_addresses(subnet: str = "", lab_root: Path | None = None) -> list[str]:
    """Resolve concrete machine addresses from the inventory.

    Args:
        subnet: Optional IPv4 network (``192.168.56.0/24``). When given, each
            machine's ``ip_last_octet`` is placed in that network.
        lab_root: Optional lab root override.

    Returns:
        Deduplicated IPv4 literals; entries the inventory cannot resolve are
        skipped.
    """
    network = None
    if subnet:
        try:
            network = ipaddress.ip_network(subnet, strict=False)
        except ValueError:
            network = None
    addresses: list[str] = []
    for machine in machines(lab_root):
        candidate = ""
        host = str(machine.get("ansible_host") or "")
        if host and "LUDUSRANGENUMBER" not in host:
            candidate = host
        elif network is not None and machine.get("ip_last_octet") is not None:
            try:
                candidate = str(network.network_address + int(machine["ip_last_octet"]))
            except (TypeError, ValueError):
                candidate = ""
        if not candidate:
            continue
        try:
            ipaddress.ip_address(candidate)
        except ValueError:
            continue
        if candidate not in addresses:
            addresses.append(candidate)
    return addresses


def artifacts(cfg: Mapping[str, Any], lab_root: Path | None = None) -> dict[str, Path]:
    """Resolve the VM artefacts relative to the lab root.

    Args:
        cfg: Configuration mapping from :func:`config`.
        lab_root: Optional root override (tests).

    Returns:
        Mapping of ``disk``, ``iso`` and ``provision`` to absolute paths.
    """
    base = Path(lab_root or root())
    return {
        "disk": base / str(cfg.get("disk") or DEFAULT_DISK_REL),
        "iso": base / str(cfg.get("iso") or DEFAULT_ISO_REL),
        "provision": base / str(cfg.get("provision") or DEFAULT_PROVISION_REL),
    }


def binary_path() -> str:
    """Return the VBoxManage binary path, or an empty string when absent."""
    found = shutil.which("VBoxManage")
    if found:
        return found
    for candidate in VBOXMANAGE_CANDIDATES[1:]:
        if Path(candidate).is_file():
            return candidate
    return ""


def vm_state(vm_name: str = "", runner: Runner | None = None) -> str:
    """Read the VM's normalized lifecycle state.

    Args:
        vm_name: Registered VirtualBox VM name; empty uses the config.
        runner: Optional injected command runner.

    Returns:
        Lowercase state string (``running``, ``poweroff``, ...), or empty
        when the VM cannot be queried.
    """
    try:
        name = vm_name or config()["vm_name"]
    except ValueError:
        return ""
    binary = binary_path()
    if not binary:
        return ""
    run = runner or _default_runner
    try:
        result = run([binary, "showvminfo", name, "--machinereadable"], VBOX_TIMEOUT_SEC)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    match = VMSTATE_RE.search(result.stdout or "")
    return match.group(1).strip().lower() if match else ""


def _reachable(ip: str, ports: tuple[int, ...] = GUEST_PROBE_PORTS) -> bool:
    """Return whether any guest service port accepts a TCP connection.

    Args:
        ip: Guest IP address.
        ports: Ports to probe in order.

    Returns:
        True on the first successful connection.
    """
    for port in ports:
        try:
            with socket.create_connection((ip, port), timeout=GUEST_PROBE_TIMEOUT_SEC):
                return True
        except OSError:
            continue
    return False


def _settle_state(name: str, wanted: frozenset[str], timeout: float, run: Runner, notify: Notify | None) -> str:
    """Poll the VM state until it enters ``wanted`` or the deadline passes.

    Args:
        name: VM name.
        wanted: Acceptable state set.
        timeout: Deadline in seconds.
        run: Command runner.
        notify: Optional progress callback.

    Returns:
        Last observed state.
    """
    deadline = time.monotonic() + timeout
    state = ""
    while time.monotonic() < deadline:
        state = vm_state(name, run)
        if state in wanted:
            return state
        if notify:
            notify(f"VM '{name}' state: {state or 'unknown'}")
        time.sleep(SETTLE_POLL_SEC)
    return state


def _provision_artifacts(notify: Notify | None = None) -> dict[str, Any]:
    """Fetch missing lab artefacts through the shared provisioner.

    Args:
        notify: Optional progress callback forwarded to the downloader.

    Returns:
        A stage mapping with ``ok`` and ``detail`` keys; never raises.
    """
    try:
        from modules import lab_artifacts

        report = lab_artifacts.provision("ad-training-lab", root=root(), notify=notify)
        detail = lab_artifacts.summarize(report)
        return {"ok": bool(report.get("success")), "detail": detail, "output": detail}
    except Exception as exc:
        detail = f"artefact provisioning failed: {exc}"
        return {"ok": False, "detail": detail, "output": detail}


def start(
    notify: Notify | None = None,
    runner: Runner | None = None,
    probe: Probe | None = None,
) -> dict[str, Any]:
    """Boot the AD training lab VM headlessly.

    Idempotent: an already running VM is reported without a second start.
    The original VDI is never modified; the registered VM's own disk
    chain is used. Missing artefacts or VBoxManage fail the start with a
    concrete message instead of a silent guidance-only success.

    Args:
        notify: Optional progress callback for long stages.
        runner: Optional injected command runner.
        probe: Optional guest reachability probe.

    Returns:
        Mapping with ``success``, ``already``, ``vm``, ``state``, ``ip``,
        ``message``, ``error`` and ``stages`` keys.
    """
    stages: dict[str, Any] = {}
    try:
        cfg = config()
    except ValueError as exc:
        return {"success": False, "vm": "", "state": "", "ip": "", "message": "", "error": str(exc), "stages": stages}
    name = str(cfg["vm_name"])
    ip = str(cfg["guest_ip"])
    binary = binary_path()
    if not binary:
        return {
            "success": False,
            "vm": name,
            "state": "",
            "ip": ip,
            "message": "",
            "error": "VBoxManage not found; install VirtualBox to start the AD training lab",
            "stages": stages,
        }
    run = runner or _default_runner
    paths = artifacts(cfg)
    missing = [label for label, path in paths.items() if not path.is_file()]
    if missing:
        provision = _provision_artifacts(notify)
        stages["artifacts_provision"] = provision
        if provision.get("ok"):
            paths = artifacts(cfg)
            missing = [label for label, path in paths.items() if not path.is_file()]
    stages["artifacts"] = {"ok": not missing, "detail": ", ".join(missing) or "disk, iso and provision script found"}
    if missing:
        return {
            "success": False,
            "vm": name,
            "state": "",
            "ip": ip,
            "message": "",
            "error": f"missing lab artefacts under {root()}: {', '.join(missing)}",
            "stages": stages,
        }
    state = vm_state(name, run)
    if state in RUNNING_STATES:
        stages["vm"] = {"ok": True, "detail": f"already {state}"}
        return {
            "success": True,
            "already": True,
            "vm": name,
            "state": state,
            "ip": ip,
            "message": f"VM '{name}' already running on {ip}. Assign it with: assign rhost {ip}",
            "error": "",
            "stages": stages,
        }
    if state and state not in STOPPED_STATES:
        return {
            "success": False,
            "vm": name,
            "state": state,
            "ip": ip,
            "message": "",
            "error": f"VM '{name}' is {state}; stop or save it before starting",
            "stages": stages,
        }
    try:
        result = run([binary, "startvm", name, "--type", str(cfg["start_type"])], VBOX_TIMEOUT_SEC)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {
            "success": False,
            "vm": name,
            "state": state,
            "ip": ip,
            "message": "",
            "error": f"startvm failed: {exc}",
            "stages": stages,
        }
    stages["vm"] = {"ok": result.returncode == 0, "detail": (result.stderr or result.stdout or "").strip()[-300:]}
    if result.returncode != 0:
        return {
            "success": False,
            "vm": name,
            "state": state,
            "ip": ip,
            "message": "",
            "error": f"startvm failed: {(result.stderr or result.stdout or '').strip()[-300:]}",
            "stages": stages,
        }
    if notify:
        notify(f"VM '{name}' started, waiting for guest state ...")
    state = _settle_state(name, RUNNING_STATES, START_SETTLE_TIMEOUT_SEC, run, notify)
    stages["settle"] = {"ok": state in RUNNING_STATES, "detail": state or "unknown"}
    if state not in RUNNING_STATES:
        return {
            "success": False,
            "vm": name,
            "state": state,
            "ip": ip,
            "message": "",
            "error": f"VM '{name}' did not reach running state (last: {state or 'unknown'})",
            "stages": stages,
        }
    check = probe or _reachable
    online = check(ip)
    stages["guest"] = {"ok": online, "detail": f"tcp probe on {ip}"}
    message = (
        f"VM '{name}' is up on {ip}. Assign it with: assign rhost {ip}"
        if online
        else f"VM '{name}' is up; guest services on {ip} are not answering yet (first boot may still be provisioning)"
    )
    return {
        "success": True,
        "already": False,
        "vm": name,
        "state": state,
        "ip": ip,
        "message": message,
        "error": "",
        "stages": stages,
    }


def stop(
    runner: Runner | None = None,
    notify: Notify | None = None,
) -> dict[str, Any]:
    """Stop the AD training lab VM.

    The default ``acpi`` mode asks Windows for a clean shutdown and falls
    back to a hard poweroff when the guest does not settle in time.

    Args:
        runner: Optional injected command runner.
        notify: Optional progress callback.

    Returns:
        Mapping with ``success``, ``vm``, ``state``, ``message``, ``error``
        and ``stages`` keys.
    """
    stages: dict[str, Any] = {}
    try:
        cfg = config()
    except ValueError as exc:
        return {"success": False, "vm": "", "state": "", "message": "", "error": str(exc), "stages": stages}
    name = str(cfg["vm_name"])
    binary = binary_path()
    if not binary:
        return {
            "success": False,
            "vm": name,
            "state": "",
            "message": "",
            "error": "VBoxManage not found; install VirtualBox to stop the AD training lab",
            "stages": stages,
        }
    run = runner or _default_runner
    state = vm_state(name, run)
    if not state or state in STOPPED_STATES:
        return {
            "success": False,
            "vm": name,
            "state": state,
            "message": "",
            "error": f"VM '{name}' is not running",
            "stages": stages,
        }
    mode = str(cfg["stop_mode"])
    if mode not in ("acpi", "poweroff", "savestate"):
        mode = DEFAULT_STOP_MODE
    action = {"acpi": "acpipowerbutton", "poweroff": "poweroff", "savestate": "savestate"}[mode]
    try:
        result = run([binary, "controlvm", name, action], VBOX_TIMEOUT_SEC)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {
            "success": False,
            "vm": name,
            "state": state,
            "message": "",
            "error": f"controlvm {action} failed: {exc}",
            "stages": stages,
        }
    stages["shutdown"] = {"ok": result.returncode == 0, "detail": (result.stderr or result.stdout or "").strip()[-300:]}
    if result.returncode != 0:
        return {
            "success": False,
            "vm": name,
            "state": state,
            "message": "",
            "error": f"controlvm {action} failed: {(result.stderr or result.stdout or '').strip()[-300:]}",
            "stages": stages,
        }
    if notify:
        notify(f"VM '{name}' shutdown requested ({action})")
    wanted = frozenset({"poweroff", "saved"})
    state = _settle_state(name, wanted, STOP_SETTLE_TIMEOUT_SEC, run, notify)
    if state not in wanted and mode == "acpi":
        forced = run([binary, "controlvm", name, "poweroff"], VBOX_TIMEOUT_SEC)
        stages["force"] = {"ok": forced.returncode == 0, "detail": "acpi shutdown timed out"}
        state = _settle_state(name, frozenset({"poweroff"}), STOP_SETTLE_TIMEOUT_SEC, run, notify)
    ok = state in wanted
    return {
        "success": ok,
        "vm": name,
        "state": state,
        "message": f"VM '{name}' stopped ({state or 'unknown'})" if ok else "",
        "error": "" if ok else f"VM '{name}' did not stop (last: {state or 'unknown'})",
        "stages": stages,
    }


def status(probe: Probe | None = None) -> dict[str, Any]:
    """Return the readiness row for the AD training lab VM.

    Args:
        probe: Optional guest reachability probe.

    Returns:
        Mapping with ``id``, ``vm``, ``state``, ``running``, ``ip``,
        ``reachable`` and ``root`` keys.
    """
    try:
        cfg = config()
    except ValueError:
        cfg = {}
    name = str(cfg.get("vm_name") or DEFAULT_VM_NAME)
    ip = str(cfg.get("guest_ip") or DEFAULT_GUEST_IP)
    state = vm_state(name)
    running = state in ACTIVE_STATES
    check = probe or _reachable
    return {
        "id": LAB_ID,
        "vm": name,
        "state": state,
        "running": running,
        "ip": ip,
        "reachable": bool(check(ip)) if running else False,
        "root": str(root()),
    }


__all__ = [
    "LAB_ID",
    "ACTIVE_STATES",
    "RUNNING_STATES",
    "STOPPED_STATES",
    "artifacts",
    "binary_path",
    "config",
    "root",
    "start",
    "status",
    "stop",
    "vm_state",
]
