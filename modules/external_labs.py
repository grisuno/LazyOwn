"""External lab readiness rows for the listing surfaces.

The lazy_orchestrator configures lab install paths
(``orchestrator.environment.AD_LAB_INSTALL_PATH``,
``orchestrator.environment.GYM_INSTALL_PATH`` and the payload
``winbox_install_path``) that point at labs living outside the default
sessions tree — typically another disk. ``lab list`` and ``gym list``
consume :func:`rows` so every configured path appears with its readiness
state instead of silently disappearing from the listing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

_VM_DISK_SUFFIXES = (".vdi", ".vmdk", ".qcow2", ".qcow", ".raw", ".img", ".vhdx")


def _first_file(directory: Path, *suffixes: str) -> Path | None:
    """Return the first regular file with a matching suffix, else None.

    Args:
        directory: Directory to scan (non-recursive).
        suffixes: Lowercase suffixes to match; empty means any file.

    Returns:
        The first match, or ``None`` when the directory is missing or
        holds no match.
    """
    if not directory.is_dir():
        return None
    for entry in sorted(directory.iterdir()):
        if not entry.is_file():
            continue
        if not suffixes or entry.suffix.lower() in suffixes:
            return entry
    return None


def _ad_vm_row() -> dict[str, Any]:
    """Probe the configured VM-based AD training lab.

    Returns:
        One row dict with ``id``, ``path``, ``ready``, ``found`` details
        and a launch ``hint``.
    """
    from modules.orchestrator_config import ad_lab_install_path

    root = ad_lab_install_path()
    iso_dir = root / "iso"
    vm_dir = root / "vm"
    iso = _first_file(iso_dir, ".iso")
    disk = _first_file(vm_dir, *_VM_DISK_SUFFIXES)
    provision = _first_file(root, ".ps1", ".sh")
    ready = disk is not None
    found: list[str] = []
    if iso is not None:
        found.append(f"iso/{iso.name}")
    if disk is not None:
        found.append(f"vm/{disk.name}")
    if provision is not None:
        found.append(provision.name)
    hint = (
        "lab start ad-training-lab (or gym start ad-training-lab) boots DC01 plus the WS1 compatibility "
        "workstation headless; bind them with `assign rhost <guest-ip>` from the start output"
        if ready
        else "no VM disk found under vm/ — copy dc01-style disk here or point AD_LAB_INSTALL_PATH at the lab root"
    )
    return {
        "id": "ad-training-lab",
        "kind": "vm",
        "path": str(root),
        "ready": ready,
        "found": found,
        "hint": hint,
    }


def _gym_storage_row() -> dict[str, Any]:
    """Probe the configured gym export storage path.

    Returns:
        One row dict describing the shared gym storage (VoidBox export
        dir and friends) with the count of ingestible runs.
    """
    from modules.voidbox_gym import export_dir

    root = export_dir()
    runs = sorted(
        (p for p in root.glob("*") if p.is_dir() and (p / "report.json").is_file()),
        key=lambda p: p.name,
    )
    found = [f"{p.name}/report.json" for p in runs[:3]]
    if len(runs) > len(found):
        found.append(f"+{len(runs) - len(found)} more")
    return {
        "id": "gym-storage",
        "kind": "exports",
        "path": str(root),
        "ready": bool(runs),
        "found": found or ["empty — drop VoidBox report.json exports here"],
        "hint": "voidbox ingest --latest scores them; orchestrator.environment.GYM_INSTALL_PATH moves this directory",
    }


def _winbox_row() -> dict[str, Any]:
    """Probe the configured WinBox lab install path.

    Returns:
        One row dict describing the WinBox QEMU/libvirt lab, resolved
        from the payload ``winbox_install_path`` (or the built-in
        default). The probe is cheap: binary presence plus the installed
        repo directory; no virsh query runs during a listing.
    """
    from core.config import load_payload
    from modules import winbox_gym

    payload = load_payload() or {}
    install_path = str(payload.get("winbox_install_path", "") or "").strip()
    root = (
        Path(install_path)
        if install_path
        else winbox_gym.BASE_DIR / winbox_gym.INSTALL_PATH_DEFAULT
    )
    if not root.is_absolute():
        root = winbox_gym.BASE_DIR / root
    installed = (root / "pyproject.toml").is_file() or (root / "setup.py").is_file()
    binary = winbox_gym.binary_path()
    found: list[str] = []
    if binary:
        found.append(f"binary {binary}")
    if installed:
        found.append("installed (winbox status for VM state)")
    if not found:
        found.append("not built — winbox up performs the full idempotent bootstrap")
    return {
        "id": "winbox",
        "kind": "vm",
        "path": str(root),
        "ready": bool(binary) and installed,
        "found": found,
        "hint": "winbox up bootstraps, boots and binds the VM; winbox status shows readiness",
    }


def rows() -> list[dict[str, Any]]:
    """Return one readiness row per configured external lab path.

    Every row is self-contained: an ``id``, the resolved ``path``,
    ``ready``, short ``found`` evidence strings and a launch ``hint``.
    Individual probes fail soft — one broken path never hides the others.

    Returns:
        Rows for ``ad-training-lab``, ``gym-storage`` and ``winbox`` in
        that order.
    """
    out: list[dict[str, Any]] = []
    for label, probe in (
        ("ad-training-lab", _ad_vm_row),
        ("gym-storage", _gym_storage_row),
        ("winbox", _winbox_row),
    ):
        try:
            out.append(probe())
        except Exception as exc:  # noqa: BLE001 - listing never fails on one row
            out.append(
                {
                    "id": label,
                    "kind": "unknown",
                    "path": "",
                    "ready": False,
                    "found": [f"probe failed: {exc}"],
                    "hint": "",
                }
            )
    return out


def render() -> list[str]:
    """Render the external lab rows as listing lines.

    Returns:
        Lines describing every configured external lab path, prefixed
        with an ``[x]``/``[ ]`` readiness marker.
    """
    lines: list[str] = []
    for row in rows():
        marker = "[x]" if row.get("ready") else "[ ]"
        lines.append(f"  {marker} {row['id']:<18} ({row['kind']})  {row['path']}")
        for item in row.get("found", []):
            lines.append(f"  {'':20} - {item}")
        hint = str(row.get("hint", "") or "")
        if hint:
            lines.append(f"  {'':20} hint: {hint}")
    return lines


__all__ = ["rows", "render"]
