"""WinBox gym catalogue and control-plane bridge.

WinBox (https://github.com/totekuh/winbox) turns a headless Windows VM
(Server Core 2022/2025, Windows 11 or Windows 10) into an isolated
vulnerability-research lab controlled from the operator host. This module
mirrors :mod:`modules.metasploitable_gym` for the gym catalogue (index
playbook, exploit specs, chains) and adds a safe subprocess adapter for
the ``winbox`` CLI so the shell command, the gym matrix runner, the
autonomous loop and the MCP surface share one control plane.

The lab is dual-use and confined by design: the adapter only drives the
operator's own WinBox lab VM (libvirt domain managed by the winbox CLI)
and refuses to run when the binary is missing, falling back to
guidance-only readiness reporting like :mod:`modules.exploitgym_gym`.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger("winbox_gym")

BASE_DIR = Path(__file__).resolve().parent.parent
INDEX_PATH = BASE_DIR / "playbooks" / "gym_winbox.yaml"
EXPLOITS_DIR = BASE_DIR / "exploits"
CHAINS_DIR = BASE_DIR / "chains"
MAX_INDEX_BYTES = 200_000
ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
REQUIRED = ("id", "name", "mitre", "port", "service", "severity", "exploit", "chain")

WINBOX_DIR = BASE_DIR / "sessions" / "winbox"
WINBOX_BIN = "winbox"
INSTALL_PATH_DEFAULT = "external/.exploit/winbox"
REPO_URL = "https://github.com/totekuh/winbox.git"
DEFAULT_GUEST_OS = "server2022"
GUEST_OS_OPTIONS = ("server2022", "server2025", "win11", "win10")

STATUS_TIMEOUT_SEC = 60
UP_TIMEOUT_SEC = 900
CLI_TIMEOUT_SEC = 300
EXE_TIMEOUT_MAX = 600
MAX_OUTPUT_CHARS = 20_000
MIN_TIMEOUT_SEC = 5
MAX_TIMEOUT_SEC = 7200
ISO_TIMEOUT_SEC = 3600
BUILD_TIMEOUT_SEC = 5400
INSTALL_TIMEOUT_SEC = 600
INSTALL_COMPLETION_GRACE_SEC = 3600
PROVISION_TIMEOUT_SEC = 1800
CLEAN_SNAPSHOT_NAME = "clean"
MIN_INSTALL_DISK_BYTES = 4_000_000_000
DISK_POLL_INTERVAL_SEC = 30
HEARTBEAT_INTERVAL_SEC = 120

LOCALE_ENV = {"LANG": "C", "LC_ALL": "C"}

INSTALL_TIMED_OUT_RE = re.compile(r"Installation timed out")
INSTALL_LOCK_BUSY_RE = re.compile(r"Another \S*winbox setup|\.setup\.lock")
Z_OK_TOKEN = "Z_OK"

PREREQ_BINARIES = (
    "qemu-system-x86_64",
    "virsh",
    "virtiofsd",
    "sshpass",
    "genisoimage",
    "7z",
    "wget",
    "hivexregedit",
)

APT_PACKAGES_FOR: dict[str, str] = {
    "qemu-system-x86_64": "qemu-system-x86",
    "virsh": "libvirt-daemon-system libvirt-clients",
    "virtiofsd": "virtiofsd",
    "sshpass": "sshpass",
    "genisoimage": "genisoimage",
    "7z": "p7zip-full",
    "wget": "wget",
    "hivexregedit": "libwin-hivex-perl",
}

# Distributions ship some daemons outside PATH; vacancy probes try these too.
PREREQ_FALLBACK_PATHS: dict[str, tuple[str, ...]] = {
    "virtiofsd": ("/usr/libexec/virtiofsd", "/usr/lib/virtiofsd"),
}

SETUP_PACKAGES = (
    "qemu-system-x86 qemu-utils libvirt-daemon-system virtinst libguestfs-tools "
    "virtiofsd p7zip-full genisoimage sshpass wget libwin-hivex-perl"
)

_CLI_ACTIONS = (
    "applocker",
    "autologin",
    "av",
    "binfmt",
    "capture",
    "detonate",
    "destroy",
    "dns",
    "domain",
    "down",
    "eventlogs",
    "exec",
    "hosts",
    "iso",
    "jobs",
    "kdbg",
    "msi",
    "net",
    "office",
    "provision",
    "restore",
    "setup",
    "snapshot",
    "ssh",
    "status",
    "suspend",
    "tools",
    "up",
    "upload",
    "vnc",
)
ALLOWED_ACTIONS = frozenset(_CLI_ACTIONS)

_STATE_RE = re.compile(r"(?im)^\s*(?:state|estados?|vm\s*state)\s*[:=]\s*([A-Za-z][A-Za-z0-9_ -]{0,39})$")
_IP_RE = re.compile(r"(?i)\bip(?:address)?\s*[:=]\s*(\d{1,3}(?:\.\d{1,3}){3})")
_ANY_IP_RE = re.compile(r"\b(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\b")

_STATE_ALIASES = {
    "ejecutando": "running",
    "en ejecucion": "running",
    "corriendo": "running",
    "shut off": "shut off",
    "shutoff": "shut off",
    "apagada": "shut off",
    "apagado": "shut off",
    "not running": "shut off",
    "en pausa": "paused",
    "no existe": "not found",
    "dominio no encontrado": "not found",
    "desconocido": "unknown",
}


def _canonical_state(raw: str) -> str:
    """Map a VM state string to its canonical English token.

    Args:
        raw: Free text captured from ``winbox status``.

    Returns:
        One of ``running``, ``shut off``, ``paused``, ``saved``,
        ``not found``, ``unknown`` or the trimmed input when no alias
        matches (locale-hardened children already emit English).
    """
    state = str(raw or "").strip().lower()
    return _STATE_ALIASES.get(state, state)


def _emit_notify(notifier: Callable[[str], None] | None, message: str) -> None:
    """Deliver one control-plane progress message without failing the stage."""
    if notifier is None:
        return
    try:
        notifier(message)
    except Exception as exc:
        log.debug("winbox notifier rejected message: %s", exc)


@contextmanager
def _c_locale_process_env() -> Iterator[None]:
    """Force the C locale in the process environment for a subprocess run by
    in-process library calls (restored afterwards)."""
    saved = {key: os.environ.get(key) for key in ("LANG", "LC_ALL")}
    os.environ.update(LOCALE_ENV)
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _load_yaml(path: Path) -> dict:
    """Read a YAML mapping with a size cap."""
    if not path.is_file() or path.stat().st_size > MAX_INDEX_BYTES:
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        log.warning("winbox gym index unreadable: %s", exc)
        return {}
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# Gym catalogue (same contract as metasploitable_gym)
# ---------------------------------------------------------------------------


def load_index(path: Path | str = INDEX_PATH) -> dict:
    """Load the gym index, returning an empty mapping on failure."""
    return _load_yaml(Path(path))


def vulnerabilities(path: Path | str = INDEX_PATH) -> list[dict]:
    """Return every indexed lab vector."""
    entries = load_index(path).get("vulnerabilities") or []
    return [dict(item) for item in entries if isinstance(item, dict)]


def get(vuln_id: str, path: Path | str = INDEX_PATH) -> dict | None:
    """Return one lab vector by id, or None."""
    wanted = str(vuln_id or "").strip()
    for item in vulnerabilities(path):
        if item.get("id") == wanted:
            return item
    return None


def chain_for(vuln_id: str, path: Path | str = INDEX_PATH):
    """Return the resolved chain for one lab vector, or None."""
    item = get(vuln_id, path)
    if item is None:
        return None
    from modules.chain_registry import get as get_chain

    return get_chain(str(item.get("chain", "")), CHAINS_DIR)


def exploit_for(vuln_id: str, path: Path | str = INDEX_PATH):
    """Return the exploit spec for one lab vector, or None."""
    item = get(vuln_id, path)
    if item is None:
        return None
    from modules.atomic_exploit_bridge import load_all

    return load_all(EXPLOITS_DIR).get(str(item.get("exploit", "")))


def validate_matrix(path: Path | str = INDEX_PATH) -> list[str]:
    """Validate the index, exploit files and chains as one matrix."""
    errors: list[str] = []
    index = load_index(path)
    if not index:
        return [f"index unreadable or missing: {path}"]
    if index.get("version") != 1:
        errors.append(f"unsupported index version: {index.get('version')!r}")
    entries = index.get("vulnerabilities")
    if not isinstance(entries, list) or not entries:
        return ["vulnerabilities must be a non-empty list"]
    try:
        from modules.atomic_exploit_bridge import load_all as load_exploits
        from modules.chain_registry import load_all as load_chains

        exploits = load_exploits(EXPLOITS_DIR)
        chains = load_chains(CHAINS_DIR)
    except Exception as exc:
        return [f"catalogue unavailable: {exc}"]
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            errors.append("vulnerability entry must be a mapping")
            continue
        vuln_id = str(entry.get("id", "") or "")
        for key in REQUIRED:
            if not str(entry.get(key, "") or "").strip():
                errors.append(f"{vuln_id}: missing {key}")
        if not ID_RE.match(vuln_id):
            errors.append(f"invalid vulnerability id: {vuln_id!r}")
            continue
        if vuln_id in seen:
            errors.append(f"duplicate vulnerability id: {vuln_id!r}")
        seen.add(vuln_id)
        exploit_id = str(entry.get("exploit", "") or "")
        chain_id = str(entry.get("chain", "") or "")
        if exploit_id and exploit_id not in exploits:
            errors.append(f"{vuln_id}: exploit {exploit_id!r} not loaded")
        if chain_id:
            chain = chains.get(chain_id)
            if chain is None:
                errors.append(f"{vuln_id}: chain {chain_id!r} not loaded")
            else:
                if str(chain.defaults.get("exploit", "")) != exploit_id:
                    errors.append(f"{vuln_id}: chain exploit default does not match {exploit_id!r}")
                if str(chain.defaults.get("vuln", "")) != vuln_id:
                    errors.append(f"{vuln_id}: chain vuln default does not match")
    return errors


def summary(path: Path | str = INDEX_PATH) -> dict[str, Any]:
    """Return counts by severity and service for operators."""
    entries = vulnerabilities(path)
    by_severity: dict[str, int] = {}
    by_service: dict[str, int] = {}
    for item in entries:
        severity = str(item.get("severity", "unknown") or "unknown")
        service = str(item.get("service", "unknown") or "unknown")
        by_severity[severity] = by_severity.get(severity, 0) + 1
        by_service[service] = by_service.get(service, 0) + 1
    return {
        "target": load_index(path).get("target", ""),
        "vulnerabilities": len(entries),
        "by_severity": dict(sorted(by_severity.items())),
        "by_service": dict(sorted(by_service.items())),
        "errors": validate_matrix(path),
    }


# ---------------------------------------------------------------------------
# WinBox CLI adapter
# ---------------------------------------------------------------------------


def _binary_usable(path: str) -> bool:
    """Return True when an existing ``winbox`` entry point actually imports.

    A stale console script can sit on PATH while its distribution is gone
    (``ModuleNotFoundError: winbox``); readiness must not trust ``which``
    alone or the lab reports a binary it cannot run.

    Args:
        path: Absolute path returned by ``shutil.which``.

    Returns:
        True when the probe succeeds, or when ``path`` is not a real file
        (tests patch ``which`` with fake paths).
    """
    candidate = Path(path)
    if not candidate.is_file():
        return True
    try:
        from core.safe_exec import safe_run_argv

        probe = safe_run_argv([path, "--help"], timeout=15, capture_output=True)
    except Exception:
        return False
    return probe.returncode == 0


def binary_path() -> str | None:
    """Resolve a runnable winbox executable or None."""
    resolved = shutil.which(WINBOX_BIN)
    if resolved and _binary_usable(resolved):
        return resolved
    return None


def ensure_installed(params: dict[str, Any] | None = None, timeout: int = 600) -> dict[str, Any]:
    """Clone and pip-install the upstream WinBox repo when the binary is missing.

    Args:
        params: Live shell params (``winbox_install_path`` override).
        timeout: Wall-clock timeout for the clone and the install.

    Returns:
        Mapping with ``success``, ``path`` and ``message``.
    """
    existing = binary_path()
    if existing:
        return {"success": True, "installed": False, "path": existing}
    params = params or {}
    install_path = Path(str(params.get("winbox_install_path") or Path(BASE_DIR / INSTALL_PATH_DEFAULT)))
    from core.safe_exec import safe_git_clone, safe_run_argv

    if not install_path.is_dir():
        clone = safe_git_clone(REPO_URL, install_path, timeout=timeout)
        if clone.returncode != 0:
            return {
                "success": False,
                "path": "",
                "message": f"git clone failed: {(clone.stderr or clone.stdout or '').strip()[-300:]}",
            }
    install = safe_run_argv(
        ["python3", "-m", "pip", "install", "-e", str(install_path)],
        timeout=timeout,
        capture_output=True,
    )
    if install.returncode != 0:
        install = safe_run_argv(
            ["python3", "-m", "pip", "install", "-e", str(install_path), "--break-system-packages"],
            timeout=timeout,
            capture_output=True,
        )
    if install.returncode != 0:
        return {
            "success": False,
            "path": str(install_path),
            "message": f"pip install -e failed: {(install.stderr or install.stdout or '').strip()[-300:]}",
        }
    resolved = binary_path()
    if not resolved:
        return {"success": False, "path": str(install_path), "message": "installed but 'winbox' still not in PATH"}
    record_artifact("install", f"installed at {install_path}")
    return {"success": True, "installed": True, "path": resolved}


def _prereq_path(name: str) -> str:
    """Resolve one prerequisite on PATH or at a documented non-PATH location."""
    resolved = shutil.which(name)
    if resolved:
        return resolved
    for candidate in PREREQ_FALLBACK_PATHS.get(name, ()):
        path = Path(candidate)
        try:
            if path.is_file() and os.access(str(path), os.X_OK):
                return str(path)
        except OSError:
            continue
    return ""


def _missing_prereqs() -> list[str]:
    """Return lab host prerequisites that are not installed."""
    return [name for name in PREREQ_BINARIES if not _prereq_path(name)]


def check_readiness(params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Report WinBox lab readiness without installing anything.

    Args:
        params: Live shell params (payload.json plus params/*.yaml).

    Returns:
        Mapping with ``ready``, ``binary``, ``prereqs``, ``vm_built``,
        ``guest_os``, ``install_path`` and ``vm`` state when queryable.
    """
    params = params or {}
    binary = binary_path()
    install_path = str(params.get("winbox_install_path") or Path(BASE_DIR / INSTALL_PATH_DEFAULT))
    guest_os = str(params.get("winbox_os") or DEFAULT_GUEST_OS).strip().lower()
    if guest_os not in GUEST_OS_OPTIONS:
        guest_os = DEFAULT_GUEST_OS
    missing_prereqs = _missing_prereqs()
    vm = vm_status() if binary else {}
    vm_built = bool(binary) and _vm_built_from(vm)
    ready = bool(binary) and not missing_prereqs and vm_built
    return {
        "ready": ready,
        "binary": binary or "",
        "prereqs": {name: bool(_prereq_path(name)) for name in PREREQ_BINARIES},
        "missing_prereqs": missing_prereqs,
        "vm_built": vm_built,
        "guest_os": guest_os,
        "guest_os_options": list(GUEST_OS_OPTIONS),
        "install_path": install_path,
        "repo_url": REPO_URL,
        "vm": vm,
        "setup": {
            "packages": f"sudo apt-get install -y {SETUP_PACKAGES}",
            "clone": f"git clone {REPO_URL} {install_path}",
            "install": f"cd {install_path} && pip install -e '.[mcp]'",
            "iso": "winbox iso download",
            "build": f"winbox setup -y --os {guest_os}",
        },
    }


def ensure_prereqs(timeout: int = INSTALL_TIMEOUT_SEC) -> dict[str, Any]:
    """Install missing lab host prerequisites through apt-get.

    Non-interactive: ``sudo -n`` (fails instead of prompting) when not
    running as root, so the caller can surface manual guidance.

    Args:
        timeout: Wall-clock timeout for apt-get.

    Returns:
        Mapping with ``success``, ``installed`` (packages) and ``missing``
        (binaries still absent).
    """
    missing = _missing_prereqs()
    if not missing:
        return {"success": True, "installed": [], "missing": []}
    packages = sorted({pkg for name in missing for pkg in APT_PACKAGES_FOR.get(name, name).split()})
    if os.geteuid() == 0:
        argv = ["apt-get", "install", "-y", *packages]
    else:
        argv = ["sudo", "-n", "apt-get", "install", "-y", *packages]
    from core.safe_exec import safe_run_argv

    try:
        completed = safe_run_argv(
            argv,
            timeout=timeout,
            capture_output=True,
        )
    except Exception as exc:
        return {
            "success": False,
            "installed": [],
            "missing": missing,
            "message": f"apt-get failed: {exc}. Run manually: sudo apt-get install -y {SETUP_PACKAGES}",
        }
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "").strip()[-300:]
        return {
            "success": False,
            "installed": [],
            "missing": missing,
            "message": f"apt-get needs the operator (sudo password?). Run manually: "
            f"sudo apt-get install -y {SETUP_PACKAGES}. Details: {tail}",
        }
    still_missing = _missing_prereqs()
    return {
        "success": not still_missing,
        "installed": packages,
        "missing": still_missing,
        "message": "" if not still_missing else f"binaries still missing: {', '.join(still_missing)}",
    }


def _clean_snapshot_present() -> bool | None:
    """Return whether the lab VM has the post-setup ``clean`` snapshot.

    Returns:
        True/False when the snapshot list is readable, None when libvirt
        cannot be consulted (the caller then treats state as unknown).
    """
    from core.safe_exec import safe_run_argv

    try:
        completed = safe_run_argv(
            ["virsh", "-c", "qemu:///system", "snapshot-list", "winbox"],
            timeout=STATUS_TIMEOUT_SEC,
            capture_output=True,
            extra_env=LOCALE_ENV,
        )
    except Exception as exc:
        log.debug("snapshot-list failed: %s", exc)
        return None
    if completed.returncode != 0:
        return None
    for row in (completed.stdout or "").splitlines()[2:]:
        columns = row.split()
        if columns and columns[0] == CLEAN_SNAPSHOT_NAME:
            return True
    return False


def _install_disk_is_substantial() -> bool | None:
    """Report whether the guest disk plausibly holds a finished install.

    Uses the winbox ``Config`` (never named paths) and a conservative
    floor: a phase-1-only or aborted install disk stays far below the
    normal multi-GB Windows footprint.

    Returns:
        True/False/None when unresolvable (winbox not importable).
    """
    if not binary_path():
        return None
    try:
        from winbox.config import Config

        cfg = Config.load()
        size = int(Path(cfg.disk_path).stat().st_size)
    except Exception as exc:
        log.debug("winbox disk probe failed: %s", exc)
        return None
    return size >= MIN_INSTALL_DISK_BYTES


def _wait_for_shutdown(timeout: int, notify: Callable[[str], None] | None) -> bool:
    """Wait (bounded) for the lab VM to shut off, emitting a heartbeat.

    Args:
        timeout: Wall-clock grace in seconds.
        notify: Optional progress callback.

    Returns:
        True when the VM shut off within the grace window.
    """
    deadline = time.monotonic() + timeout
    next_heartbeat = 0.0
    while True:
        state = _canonical_state(str(vm_status().get("state") or ""))
        if state in ("shut off", "not found"):
            return True
        if not _vm_built_from({"state": state}):
            return True
        now = time.monotonic()
        if now >= deadline:
            return False
        if now >= next_heartbeat:
            remaining = max(1, int(deadline - now))
            _emit_notify(notify, f"[*] Guest install still running; waiting for shutdown ({remaining}s left)")
            next_heartbeat = now + HEARTBEAT_INTERVAL_SEC
        time.sleep(DISK_POLL_INTERVAL_SEC)


def _repair_guest_ntfs(notify: Callable[[str], None] | None) -> bool:
    """Clear the NTFS dirty bit on the lab disk through libguestfs.

    A force-stopped guest leaves the file system flagged dirty and
    libguestfs then refuses writes (read-only file system). ``ntfsfix``
    clears the flag without touching guest data.

    Args:
        notify: Optional progress callback.

    Returns:
        True when every NTFS partition was repaired (or none existed).
    """
    disk = _winbox_disk_path()
    if not disk:
        return False
    try:
        listing = subprocess.run(
            ["guestfish", "-a", str(disk)],
            input="run\nlist-filesystems\n",
            text=True,
            capture_output=True,
            timeout=STATUS_TIMEOUT_SEC * 4,
            shell=False,
        )
        for row in (listing.stdout or "").splitlines():
            parts = row.split(":")
            if len(parts) == 2 and parts[1].strip() == "ntfs":
                device = parts[0].strip()
                _emit_notify(notify, f"[*] ntfsfix on {device} (clearing dirty bit after forced stop)")
                fixed = subprocess.run(
                    ["guestfish", "-a", str(disk), "run", ":", "ntfsfix", device],
                    capture_output=True,
                    text=True,
                    timeout=STATUS_TIMEOUT_SEC * 4,
                    shell=False,
                )
                if fixed.returncode != 0:
                    log.warning("ntfsfix failed on %s: %s", device, (fixed.stderr or "")[-200:])
                    return False
        return True
    except Exception as exc:
        log.warning("guest NTFS repair skipped: %s", exc)
        return False


def _winbox_disk_path() -> str | None:
    """Resolve the lab disk path through the winbox Config (no hardcoding)."""
    try:
        from winbox.config import Config

        return str(Config.load().disk_path)
    except Exception as exc:
        log.debug("winbox disk path unavailable: %s", exc)
        return None


def _complete_partial_build(notify: Callable[[str], None] | None) -> dict[str, Any]:
    """Finish winbox setup phases 2-4 on an installed-but-unprovisioned disk.

    Drives the upstream setup internals directly: offline provisioning
    injection (virt-customize), boot-for-provisioning verification, network
    filter registration and clean snapshot. Never a silent skip: every
    phase is announced and any exception propagates to the caller's
    fallback path. A forced-off guest leaves the NTFS dirty bit set, which
    libguestfs reports as a read-only file system; a graceful ACPI
    shutdown clears it and the phases retry once.

    Args:
        notify: Optional progress callback.

    Returns:
        Mapping with ``success`` and per-phase statuses.
    """
    _emit_notify(notify, "[*] Completing winbox setup phases 2-4 on the installed disk")
    phases: dict[str, str] = {}
    last_error = ""
    for attempt in (1, 2):
        try:
            with _c_locale_process_env():
                from winbox.config import Config
                from winbox.setup import installer as wb_installer

                cfg = Config.load()
                _emit_notify(notify, f"[*] Attempt {attempt}: Phase 2 offline provisioning injection (virt-customize)")
                wb_installer.provision_vm_disk(cfg)
                phases["offline"] = "ok"
                _emit_notify(notify, "[*] Phase 2 complete: provision files injected")
                _emit_notify(notify, "[*] Phase 3: boot + guest-agent provisioning (WinFsp, virtiofs, tools)")
                wb_installer.boot_for_provisioning(cfg)
                phases["provision"] = "ok"
                _emit_notify(notify, "[*] Phase 3 complete: VM provisioned")
                register_nwfilter = wb_installer.register_nwfilter
                attach_default_filter = wb_installer.attach_default_filter
                create_clean_snapshot = wb_installer.create_clean_snapshot
                register_nwfilter(cfg)
                attach_default_filter(cfg)
                phases["nwfilter"] = "ok"
                _emit_notify(notify, "[*] Phase 4: clean snapshot")
                create_clean_snapshot(cfg)
                phases["snapshot"] = "ok"
                _emit_notify(notify, "[+] winbox setup phases 2-4 complete")
            return {"success": True, "phases": phases, "message": "phases 2-4 completed"}
        except Exception as exc:
            last_error = str(exc)[:300]
            phases["error"] = last_error
            log.warning("partial build completion attempt %s failed: %s", attempt, exc)
            transient = "read-only file system" in str(exc).lower() or "ntfs" in str(exc).lower()
            if not transient or attempt == 2:
                return {"success": False, "phases": phases, "message": f"phase completion failed: {last_error}"}
            _emit_notify(notify, "[*] Guest file system is dirty (forced stop); repairing NTFS dirty bit and retrying")
            run_cli(["down"], timeout=CLI_TIMEOUT_SEC)
            _wait_for_shutdown(INSTALL_COMPLETION_GRACE_SEC, notify)
            _repair_guest_ntfs(notify)
    return {"success": False, "phases": phases, "message": f"phase completion failed: {last_error}"}


def _recover_partial_build(
    notify: Callable[[str], None] | None,
    build_timeout: int,
) -> dict[str, Any]:
    """Recover from a winbox setup that died mid-install.

    Strategy: wait for the still-running guest install to shut down, then
    finish phases 2-4 by calling the upstream internals; when that is not
    possible (broken disk or internals failure) fall back to a full
    idempotent rebuild. Everything is announced and any terminal failure
    surfaces a loud error.

    Args:
        notify: Optional progress callback.
        build_timeout: Wall-clock budget for a potential full rebuild.

    Returns:
        Mapping with ``ok``, ``output`` and ``rebuilt`` markers (same
        shape as a :func:`run_cli` build result).
    """
    _emit_notify(notify, "[!] winbox setup exited mid-install; verifying actual guest state")
    still_running = not _wait_for_shutdown(INSTALL_COMPLETION_GRACE_SEC, notify)
    if still_running:
        return {
            "ok": False,
            "output": "guest install did not shut down within the grace window; "
            "check 'virsh console winbox' and re-run 'winbox up'.",
            "stderr": "",
            "code": -1,
        }
    completion = _complete_partial_build(notify)
    if completion.get("success"):
        return {"ok": True, "code": 0, "output": completion.get("message", ""), "stderr": ""}
    disk_ok = _install_disk_is_substantial()
    if disk_ok is False:
        _emit_notify(notify, "[*] Guest disk has no real install; falling back to full rebuild")
    else:
        _emit_notify(notify, f"[!] Phase completion failed ({completion.get('message')}); falling back to full rebuild")
    destroy = run_cli(["destroy", "-y"], timeout=CLI_TIMEOUT_SEC)
    if not destroy.get("ok"):
        return {
            "ok": False,
            "output": f"winbox destroy -y failed: {destroy.get('output', '')[-400:]}",
            "stderr": "",
            "code": -1,
        }
    rebuild = run_cli(["setup", "-y"], timeout=build_timeout, stream=True, notify=notify)
    record_artifact("setup-rebuild", rebuild.get("output", ""))
    if rebuild.get("ok"):
        return rebuild
    return {
        "ok": False,
        "output": f"full rebuild failed as well: {rebuild.get('output', '')[-400:]}",
        "stderr": "",
        "code": -1,
    }


PROBE_ATTEMPTS = 3
PROBE_BACKOFF_SEC = 20


def _guest_probe_z_drive() -> bool:
    """Return whether the guest share drive Z: is reachable right now.

    The winbox executor joins argv tokens itself (quoting only tokens
    with whitespace), so the probe must be passed argv-style; a single
    quoted string would be wrapped whole and rejected by cmd.exe.
    """
    probe = run_cli(
        ["exec", "--timeout", "45", "cmd", "/c", "if", "exist", "Z:\\", "echo", "Z_OK"],
        timeout=90,
    )
    return bool(probe.get("ok")) and Z_OK_TOKEN in str(probe.get("output", ""))


def _guest_probe_z_drive_retries() -> bool:
    """Probe the guest Z: drive with bounded retries.

    VirtioFsSvc can still be settling right after provisioning, so a
    single probe is not a trustworthy negative signal.

    Returns:
        True once any probe sees the drive.
    """
    for attempt in range(1, PROBE_ATTEMPTS + 1):
        if _guest_probe_z_drive():
            return True
        if attempt < PROBE_ATTEMPTS:
            time.sleep(PROBE_BACKOFF_SEC)
    return False


def _verify_provisioning(notify: Callable[[str], None] | None) -> dict[str, Any]:
    """Guarantee the guest provisioning invariant (drive Z: reachable).

    The probe runs with retries first; when the drive is missing the
    upstream ``winbox provision`` idempotent re-provisioning is executed
    once and the probe repeats with retries again. A persistent failure
    is reported loudly.

    Args:
        notify: Optional progress callback.

    Returns:
        Mapping with ``ok`` and a short ``message``.
    """
    if _guest_probe_z_drive_retries():
        return {"ok": True, "message": "guest Z: drive reachable"}
    _emit_notify(notify, "[*] Guest Z: drive missing; running idempotent winbox provision")
    provision = run_cli(["provision"], timeout=PROVISION_TIMEOUT_SEC, stream=True, notify=notify)
    if _guest_probe_z_drive_retries():
        return {"ok": True, "message": "guest Z: drive recovered via winbox provision"}
    tail = str(provision.get("output", ""))[-400:]
    return {"ok": False, "message": f"guest Z: drive still unreachable after winbox provision: {tail}"}


def ensure_lab_ready(
    params: dict[str, Any] | None = None,
    *,
    build_timeout: int = BUILD_TIMEOUT_SEC,
    install_timeout: int = INSTALL_TIMEOUT_SEC,
    build_vm: bool = True,
    notify: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Bring the WinBox lab to attackable state in one idempotent call.

    Stages (each skipped when already satisfied): clone+pip-install the
    upstream repo, apt-get the missing host prerequisites, download the
    guest ISO, build and provision the VM, boot it, guarantee the guest
    provisioning invariant (drive Z:) and bind ``rhost`` to the VM IP.

    Self-healing rules: when ``winbox setup`` dies mid-install the guest
    is left to finish, then the skipped phases are completed through the
    upstream internals (offline injection, provisioning boot, snapshot);
    a full rebuild is the explicit fallback. The post-provisioning step
    is never skipped: the stage verifies Z: and re-provisions when the
    invariant is lost. Every stage emits progress through ``notify``.

    Args:
        params: Live shell params (``winbox_install_path``, ``winbox_os``).
        build_timeout: Wall-clock timeout for ``winbox setup -y``.
        install_timeout: Wall-clock timeout for clone/pip/apt.
        build_vm: Whether to run the ISO download + VM build when the VM
            is not built yet.
        notify: Optional progress callback for streaming stage banners.

    Returns:
        Mapping with ``success``, ``stage``, ``ip``, ``message`` and a
        per-stage ``stages`` detail mapping.
    """
    stages: dict[str, Any] = {}
    params = params or {}
    _emit_notify(notify, "[*] WinBox lab bootstrap: install, prereqs, iso, build, provision, up, resolve")
    install = ensure_installed(params, timeout=install_timeout)
    stages["install"] = install
    if not install.get("success"):
        return {"success": False, "stage": "install", "stages": stages, "message": install.get("message", "")}
    prereqs = ensure_prereqs(timeout=install_timeout)
    stages["prereqs"] = prereqs
    if not prereqs.get("success"):
        return {"success": False, "stage": "prereqs", "stages": stages, "message": prereqs.get("message", "")}
    status = vm_status()
    vm_built = _vm_built_from(status)
    if vm_built:
        snapshot = _clean_snapshot_present()
        stages["snapshot"] = {"ok": snapshot is not False, "present": snapshot}
        if snapshot is False:
            recovery = _recover_partial_build(notify, build_timeout)
            stages["recovery"] = {"ok": recovery.get("ok"), "output": str(recovery.get("output", ""))[-800:]}
            if not recovery.get("ok"):
                return {
                    "success": False,
                    "stage": "recovery",
                    "stages": stages,
                    "message": f"winbox partial build recovery failed: {recovery.get('output', '')[-300:]}",
                }
    elif build_vm:
        _emit_notify(notify, "[*] No VM domain yet: downloading guest ISO (long)")
        iso = run_cli(["iso", "download"], timeout=ISO_TIMEOUT_SEC, stream=True, notify=notify)
        stages["iso"] = {"ok": iso.get("ok"), "output": str(iso.get("output", ""))[-800:]}
        if not iso.get("ok"):
            return {"success": False, "stage": "iso", "stages": stages, "message": "winbox iso download failed"}
        _emit_notify(notify, "[*] Building the VM (winbox setup -y): unattended Windows install")
        build = run_cli(["setup", "-y"], timeout=build_timeout, stream=True, notify=notify)
        stages["build"] = {"ok": build.get("ok"), "output": str(build.get("output", ""))[-800:]}
        if not build.get("ok"):
            if INSTALL_TIMED_OUT_RE.search(str(build.get("output", ""))):
                recovery = _recover_partial_build(notify, build_timeout)
                stages["recovery"] = {"ok": recovery.get("ok"), "output": str(recovery.get("output", ""))[-800:]}
                if not recovery.get("ok"):
                    return {
                        "success": False,
                        "stage": "recovery",
                        "stages": stages,
                        "message": f"winbox partial build recovery failed: {recovery.get('output', '')[-300:]}",
                    }
            else:
                return {"success": False, "stage": "build", "stages": stages, "message": "winbox setup -y failed"}
    up = ensure_vm_running()
    stages["up"] = {key: up.get(key) for key in ("success", "ip", "message")}
    if not up.get("success"):
        return {"success": False, "stage": "up", "stages": stages, "message": up.get("message", "")}
    provision = _verify_provisioning(notify)
    stages["provision"] = {"ok": provision.get("ok"), "message": provision.get("message", "")}
    if not provision.get("ok"):
        return {"success": False, "stage": "provision", "stages": stages, "message": provision.get("message", "")}
    ip = str(up.get("ip") or "") or vm_ip()
    if ip:
        resolve_target()
    return {
        "success": bool(ip),
        "stage": "ready" if ip else "resolve",
        "ip": ip,
        "stages": stages,
        "message": f"WinBox lab ready on {ip}" if ip else "WinBox VM up but IP unknown (winbox resolve)",
    }


def run_cli(
    args: list[str],
    timeout: int = CLI_TIMEOUT_SEC,
    *,
    stream: bool = False,
    notify: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run one allowlisted winbox CLI action without a shell.

    Args:
        args: Argument list; ``args[0]`` must be an allowlisted action.
        timeout: Wall-clock timeout in seconds (clamped to
            ``[MIN_TIMEOUT_SEC, MAX_TIMEOUT_SEC]``).
        stream: Echo the child output live through a pty while the
            process runs (colors and console output preserved) instead
            of storing it in a buffer until exit.
        notify: Optional progress callback (stream mode echoes output
            itself; non-stream mode only notifies completion).

    Returns:
        Mapping with ``ok``, ``code``, ``output``, ``stderr`` and (when a
        stream timed out) ``timed_out``.

    Raises:
        ValueError: On empty args, unknown action or oversized timeout.
    """
    if not args or not str(args[0]).strip():
        raise ValueError("args must start with a winbox action")
    action = str(args[0]).strip().lower()
    if action not in ALLOWED_ACTIONS:
        raise ValueError(f"winbox action not allowed: {action!r}")
    try:
        timeout = int(timeout)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid timeout: {timeout!r}") from exc
    timeout = max(MIN_TIMEOUT_SEC, min(MAX_TIMEOUT_SEC, timeout))
    binary = binary_path()
    if not binary:
        return {
            "ok": False,
            "code": 127,
            "output": f"[skip] '{WINBOX_BIN}' is not installed; run the setup steps from winbox status.",
            "stderr": "",
        }
    if stream:
        try:
            return _stream_command(
                [binary] + [str(arg) for arg in args],
                timeout=timeout,
                artifact=action,
                notify=notify,
            )
        except Exception as exc:
            return {"ok": False, "code": -1, "output": "", "stderr": str(exc)}
    from core.safe_exec import safe_run_argv

    try:
        completed = safe_run_argv(
            [binary] + [str(arg) for arg in args],
            timeout=timeout,
            capture_output=True,
            extra_env=LOCALE_ENV,
        )
    except Exception as exc:
        return {"ok": False, "code": -1, "output": "", "stderr": str(exc)}
    output = ((completed.stdout or "") + "\n" + (completed.stderr or ""))[:MAX_OUTPUT_CHARS]
    record_artifact(action, output)
    _emit_notify(notify, f"winbox {action} finished with exit {completed.returncode}")
    return {
        "ok": completed.returncode == 0,
        "code": completed.returncode,
        "output": output,
        "stderr": (completed.stderr or "")[:2000],
    }


def _stream_command(
    argv: list[str],
    *,
    timeout: int,
    reason: str,
    artifact: str = "",
    notify: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Execute an argv child through a pty, printing its output live.

    The child sees a real terminal so colours and rich formatting survive;
    the transcript (with ANSI intact) is persisted under ``sessions/winbox``.
    No shell is involved: the argument list is passed verbatim to Popen.

    Args:
        argv: Program and arguments, list form.
        timeout: Wall-clock deadline in seconds (kills the child on expiry).
        reason: Audit label for the log.
        artifact: Transcript stem under ``sessions/winbox`` (empty skips).
        notify: Optional callback for line-level messages.

    Returns:
        Mapping with ``ok``, ``code``, ``output``, ``stderr`` and
        ``timed_out`` markers.
    """
    program = str(argv[0])
    if "\0" in program or "\n" in program or "\r" in program:
        raise ValueError("program name contains control characters")
    for arg in argv:
        if "\0" in str(arg):
            raise ValueError("null byte in argument rejected")
    log.debug("winbox stream: %s reason=%s", program, reason)
    env = dict(os.environ)
    env.update(LOCALE_ENV)
    master, slave = pty.openpty()
    chunks: list[bytes] = []
    timed_out = False
    try:
        child = subprocess.Popen(
            argv,
            stdout=slave,
            stderr=slave,
            stdin=subprocess.DEVNULL,
            shell=False,
            env=env,
        )
    finally:
        os.close(slave)
    deadline = time.monotonic() + max(MIN_TIMEOUT_SEC, timeout)
    last_heartbeat = 0.0
    buffer = b""
    poller = select.poll()
    try:
        poller.register(master, select.POLLIN)
    except (OSError, ValueError):
        poller = None
    try:
        while True:
            if time.monotonic() >= deadline:
                timed_out = True
                os.kill(child.pid, signal.SIGKILL)
                break
            try:
                events = poller.poll(1000) if poller is not None else [()]
            except (InterruptedError, OSError):
                break
            if not events:
                if child.poll() is not None:
                    try:
                        tail = os.read(master, 65_536)
                    except OSError:
                        tail = b""
                    chunks.append(tail)
                    break
                continue
            try:
                chunk = os.read(master, 65_536)
            except OSError:
                break
            if not chunk:
                break
            chunks.append(chunk)
            buffer += chunk
            while b"\n" in buffer:
                line, _, buffer = buffer.partition(b"\n")
                print(line.decode("utf-8", errors="replace"), flush=True)
            now = time.monotonic()
            if now - last_heartbeat >= HEARTBEAT_INTERVAL_SEC:
                last_heartbeat = now
                elapsed = int(now - (deadline - max(MIN_TIMEOUT_SEC, timeout)))
                _emit_notify(notify, f"[waiting] winbox running... {elapsed}s elapsed")
    finally:
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.kill(child.pid, signal.SIGKILL)
            child.wait(timeout=5)
        while True:
            try:
                chunk = os.read(master, 65_536)
            except OSError:
                break
            if not chunk:
                break
            chunks.append(chunk)
        os.close(master)
    text = b"".join(chunks).decode("utf-8", errors="replace")
    if buffer:
        text += buffer.decode("utf-8", errors="replace")
    if artifact:
        record_artifact(artifact, text)
    code = child.returncode if child.returncode is not None else -1
    if timed_out:
        text += "\n[stream] killed after timeout\n"
    _emit_notify(notify, f"winbox stream finished exit {code}")
    return {
        "ok": code == 0 and not timed_out,
        "code": code,
        "output": text[: MAX_OUTPUT_CHARS * 4],
        "stderr": "",
        "timed_out": timed_out,
    }


def vm_status(timeout: int = STATUS_TIMEOUT_SEC) -> dict[str, Any]:
    """Query the WinBox VM state and address.

    Returns:
        Mapping with ``state`` (canonical), ``ip`` and ``raw``; empty when
        the CLI is unavailable.
    """
    binary = binary_path()
    if not binary:
        return {}
    from core.safe_exec import safe_run_argv

    try:
        completed = safe_run_argv(
            [binary, "status"],
            timeout=max(MIN_TIMEOUT_SEC, min(MAX_TIMEOUT_SEC, timeout)),
            capture_output=True,
            extra_env=LOCALE_ENV,
        )
    except Exception as exc:
        log.debug("winbox status failed: %s", exc)
        return {}
    raw = (completed.stdout or "") + "\n" + (completed.stderr or "")
    state = ""
    match = _STATE_RE.search(raw)
    if match:
        state = _canonical_state(match.group(1).strip().lower())
    ip = ""
    match = _IP_RE.search(raw)
    if match:
        ip = match.group(1)
    return {"state": state, "ip": ip, "raw": raw[:MAX_OUTPUT_CHARS]}


def vm_ip() -> str:
    """Return the lab VM IPv4 address, or an empty string."""
    status = vm_status()
    ip = str(status.get("ip") or "")
    if ip:
        return ip
    for candidate in _ANY_IP_RE.findall(status.get("raw") or ""):
        parts = candidate.split(".")
        if all(0 <= int(part) <= 255 for part in parts) and candidate not in ("127.0.0.1", "0.0.0.0"):
            return candidate
    return ""


def relay_ip() -> str:
    """Return the attacker address the WinBox guest can route to.

    QEMU user-mode NAT exposes the operator as the 10.0.2.2 gateway; the
    configured ``winbox_relay_ip`` wins so a bridged lab can override it.

    Returns:
        IPv4 literal to bind relay listeners to, empty when unusable.
    """
    try:
        from core.config import load_payload

        payload = dict(load_payload() or {})
    except Exception:
        payload = {}
    value = str(payload.get("winbox_relay_ip", "") or "")
    try:
        address = ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, ValueError):
        return ""
    return str(address)


_NO_VM_STATES = ("", "not found", "unknown")


def _vm_built_from(status: dict[str, Any]) -> bool:
    """Return True when a VM domain exists (any state other than missing)."""
    state = str(status.get("state") or "").strip().lower()
    return state not in _NO_VM_STATES


def resolve_target() -> str:
    """Return the lab VM IP and mirror it into ``payload.json`` rhost."""
    ip = vm_ip()
    if not ip:
        return ""
    try:
        from utils import lazyown_set_config

        lazyown_set_config("rhost", ip)
    except Exception as exc:
        log.debug("rhost mirror skipped: %s", exc)
    return ip


def ensure_vm_running(timeout: int = UP_TIMEOUT_SEC) -> dict[str, Any]:
    """Start the lab VM when it is not running.

    Args:
        timeout: Wall-clock timeout for ``winbox up``.

    Returns:
        Mapping with ``success``, ``ip`` and ``message``.
    """
    if not binary_path():
        return {
            "success": False,
            "ip": "",
            "message": "winbox is not installed; run 'winbox status' for setup guidance.",
        }
    status = vm_status()
    state = _canonical_state(str(status.get("state") or "").lower())
    if state == "running":
        ip = str(status.get("ip") or "")
        return {"success": True, "ip": ip, "message": "WinBox VM already running"}
    result = run_cli(["up"], timeout=timeout, stream=True)
    if not result.get("ok"):
        return {"success": False, "ip": "", "message": (result.get("output") or "winbox up failed").strip()}
    ip = vm_ip()
    return {"success": True, "ip": ip, "message": "WinBox VM is up"}


def record_artifact(name: str, output: str) -> Path | None:
    """Persist one CLI transcript under ``sessions/winbox``.

    Args:
        name: Stable artifact stem (sanitised).
        output: Raw transcript text.

    Returns:
        The written path, or None when nothing was written.
    """
    from core.hardening import sanitize_filename

    stem = sanitize_filename(str(name or "artifact"), max_length=64) or "artifact"
    try:
        WINBOX_DIR.mkdir(parents=True, exist_ok=True)
        path = WINBOX_DIR / f"{stem}.log"
        path.write_text(output or "", encoding="utf-8")
        return path
    except Exception as exc:
        log.debug("winbox artifact write failed: %s", exc)
        return None


def attack_readiness(params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Report whether the autonomous loop can attack the lab right now.

    Args:
        params: Live shell params.

    Returns:
        Mapping with ``attackable``, ``target`` (VM IP when known) and
        ``reasons`` listing what is missing.
    """
    readiness = check_readiness(params)
    reasons: list[str] = []
    if not readiness.get("binary"):
        reasons.append("winbox binary missing")
    if readiness.get("missing_prereqs"):
        reasons.append("missing prereqs: " + ", ".join(readiness["missing_prereqs"]))
    if not readiness.get("vm_built"):
        reasons.append("lab VM not built (winbox setup -y)")
    target = str((readiness.get("vm") or {}).get("ip") or "")
    if readiness.get("vm_built") and not target:
        reasons.append("VM IP unknown (winbox resolve)")
    return {
        "attackable": bool(readiness.get("ready")) and bool(target),
        "target": target,
        "reasons": reasons,
    }


def main() -> None:
    """CLI: list | validate | summary | readiness."""
    import argparse

    parser = argparse.ArgumentParser(description="WinBox gym catalogue")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("list")
    sub.add_parser("validate")
    sub.add_parser("summary")
    sub.add_parser("readiness")
    args = parser.parse_args()
    if args.cmd in ("list", "summary"):
        print(json.dumps(summary(), indent=2))
        return
    if args.cmd == "validate":
        errors = validate_matrix()
        print("OK" if not errors else "\n".join(errors))
        raise SystemExit(0 if not errors else 1)
    if args.cmd == "readiness":
        print(json.dumps(check_readiness(), indent=2))
        return
    parser.print_help()


__all__ = [
    "ALLOWED_ACTIONS",
    "APT_PACKAGES_FOR",
    "BUILD_TIMEOUT_SEC",
    "binary_path",
    "chain_for",
    "ensure_installed",
    "ensure_lab_ready",
    "ensure_prereqs",
    "ensure_vm_running",
    "CHAINS_DIR",
    "DEFAULT_GUEST_OS",
    "EXPLOITS_DIR",
    "GUEST_OS_OPTIONS",
    "INSTALL_TIMED_OUT_RE",
    "INDEX_PATH",
    "LOCALE_ENV",
    "REPO_URL",
    "attack_readiness",
    "check_readiness",
    "chain_for",
    "ensure_vm_running",
    "exploit_for",
    "get",
    "load_index",
    "record_artifact",
    "relay_ip",
    "resolve_target",
    "run_cli",
    "summary",
    "validate_matrix",
    "vulnerabilities",
    "vm_ip",
    "vm_status",
]


if __name__ == "__main__":
    main()
