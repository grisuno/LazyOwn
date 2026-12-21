"""macOS Go-beacon gym contract and cross-build helper.

Provides the lab descriptor for a future macOS VM gym and the build path for
the LazyOwn Go beacon targeted at ``darwin/arm64`` (or ``darwin/amd64``).
The helper renders the same tracked Go template used by ``c2_builder`` and
compiles it with ``CGO_ENABLED=0`` so no macOS cross compiler is needed.
VM boot is gated on an operator-supplied macOS image; without one the
module returns truthful readiness guidance instead of pretending to boot.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any

from core.config import load_payload
from core.safe_exec import safe_run_argv

BASE_DIR = Path(__file__).resolve().parent.parent
SCENARIO_ID = "macos-beacon"
GYM_ID = "macos_go_beacon"
DEFAULT_ARCH = "arm64"
SUPPORTED_ARCHES = ("arm64", "amd64")
DEFAULT_IMAGE_REL = "sessions/macos/macos.qcow2"
DEFAULT_QEMU = {
    "arm64": "qemu-system-aarch64",
    "amd64": "qemu-system-x86_64",
}


def config(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve macOS gym settings from payload ``macos_gym``."""
    data = dict(payload if payload is not None else (load_payload() or {}))
    section = dict(data.get("macos_gym") or {})
    arch = str(section.get("arch", DEFAULT_ARCH) or DEFAULT_ARCH).strip().lower()
    if arch not in SUPPORTED_ARCHES:
        arch = DEFAULT_ARCH
    image = str(section.get("image", "") or DEFAULT_IMAGE_REL).strip()
    image_path = Path(image)
    if not image_path.is_absolute():
        image_path = BASE_DIR / image_path
    return {
        "arch": arch,
        "image": str(image_path),
        "qemu": str(section.get("qemu", "") or DEFAULT_QEMU[arch]).strip(),
        "memory_mb": int(section.get("memory_mb", 4096) or 4096),
        "cpus": int(section.get("cpus", 4) or 4),
        "ssh_port": int(section.get("ssh_port", 2222) or 2222),
        "client_id": str(section.get("client_id", "macos_beacon") or "macos_beacon").strip(),
    }


def status(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return readiness for the macOS Go-beacon gym (no VM boot)."""
    cfg = config(payload)
    qemu = shutil.which(cfg["qemu"]) or ""
    image = Path(cfg["image"])
    image_ready = image.is_file() and image.stat().st_size > 0
    return {
        "gym": GYM_ID,
        "scenario": SCENARIO_ID,
        "arch": cfg["arch"],
        "qemu": qemu,
        "qemu_configured": cfg["qemu"],
        "image": str(image),
        "image_ready": image_ready,
        "ready": bool(qemu and image_ready),
        "hint": (
            "macOS gym ready: start the VM and run the Go beacon"
            if qemu and image_ready
            else (
                "install qemu for your arch and place a macOS image at "
                f"{cfg['image']} (or set macos_gym.image in payload.json); "
                "the Go beacon itself still cross-compiles without the VM"
            )
        ),
    }


def _render_context(payload: dict[str, Any], cfg: dict[str, Any]) -> dict[str, str]:
    from core.config import resolve_aes_key

    lhost = str(payload.get("lhost", "127.0.0.1") or "127.0.0.1")
    lport = str(payload.get("c2_port", 4444) or 4444)
    try:
        key = resolve_aes_key(payload, sessions_dir=str(BASE_DIR / "sessions")).hex()
    except Exception:
        key = "00" * 32
    user_agent = str(payload.get("user_agent_lin", "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)") or "")
    return {
        "protocol": "https",
        "lhost": lhost,
        "lport": lport,
        "line": cfg["client_id"],
        "username": str(payload.get("c2_user", "LazyOwn") or "LazyOwn"),
        "password": str(payload.get("c2_pass", "LazyOwn") or "LazyOwn"),
        "sleep": str(payload.get("sleep", 6) or 6),
        "maleable": str(payload.get("c2_malleable_route", "/") or "/"),
        "useragent": user_agent,
        "key": key,
        "rat_key": str(payload.get("rat_key", "") or ""),
        "reverse_shell_port": str(payload.get("reverse_shell_port", 5555) or 5555),
        "beacon_scan_ports": "22,80,443,445,3389,8080,8443",
        "sleep_jit_enabled": str(payload.get("sleep_jit_enabled", "True")),
        "sleep_jit_pct_min": str(payload.get("sleep_jit_pct_min", "30")),
        "sleep_jit_pct_max": str(payload.get("sleep_jit_pct_max", "60")),
        "sleep_activation_delay_min": str(payload.get("sleep_activation_delay_min", "0s")),
        "sleep_activation_delay_max": str(payload.get("sleep_activation_delay_max", "0s")),
        "persistence_cron_schedule": str(payload.get("persistence_cron_schedule", "*/5 * * * *")),
        "persistence_service_name": str(payload.get("persistence_service_name", "sysmaint")),
        "c2_cert_sha256": "",
        "user_agent_1": user_agent,
        "user_agent_2": user_agent,
        "user_agent_3": user_agent,
        "url_traffic_1": "https://www.apple.com",
        "url_traffic_2": "https://www.apple.com",
        "url_traffic_3": "https://www.apple.com",
        "c2_fallback_urls": '""',
    }


def build_go_beacon(
    payload: dict[str, Any] | None = None,
    *,
    sessions_dir: str | Path | None = None,
    client_id: str = "",
    arch: str = "",
) -> dict[str, Any]:
    """Cross-compile the Go beacon for macOS using the shared protocol descriptor.

    Args:
        payload: Optional payload mapping.
        sessions_dir: Sessions directory override.
        client_id: Beacon client id (defaults to ``macos_gym.client_id``).
        arch: ``arm64`` or ``amd64``.

    Returns:
        Result mapping with ``success``, ``binary``, ``sha256``, ``arch``,
        ``descriptor`` and ``error``.
    """
    from modules.beacon_creator import create_beacon
    from modules.c2_builder import _render_template

    data = dict(payload if payload is not None else (load_payload() or {}))
    cfg = config(data)
    if arch:
        cfg["arch"] = arch if arch in SUPPORTED_ARCHES else DEFAULT_ARCH
    if client_id:
        cfg["client_id"] = client_id
    base = Path(sessions_dir) if sessions_dir is not None else BASE_DIR / "sessions"
    work = base / "macos" / "work" / cfg["client_id"]
    work.mkdir(parents=True, exist_ok=True)
    descriptor = create_beacon(
        {"beacon_id": "go_macos", "client_id": cfg["client_id"], "lhost": data.get("lhost", "127.0.0.1")},
        payload=data,
        sessions_dir=base,
        persist=True,
    )
    source = BASE_DIR / "sessions" / "implant" / "implant_crypt.go"
    loader = BASE_DIR / "sessions" / "implant" / "loader_darwin.go"
    if not source.is_file() or not loader.is_file():
        return {"success": False, "error": "Go implant template/loader missing", "binary": "", "descriptor": descriptor}
    rendered = _render_template(source.read_text(encoding="utf-8"), _render_context(data, cfg))
    (work / "main.go").write_text(rendered, encoding="utf-8")
    shutil.copy2(loader, work / "loader_darwin.go")
    protocol = BASE_DIR / "sessions" / "implant" / "beacon_protocol.go"
    if protocol.is_file():
        shutil.copy2(protocol, work / "beacon_protocol.go")
    for name in ("go.mod", "go.sum"):
        candidate = BASE_DIR / "sessions" / "implant" / name
        if candidate.is_file():
            shutil.copy2(candidate, work / name)
    go_bin = shutil.which("go") or "go"
    out = base / "macos" / f"{cfg['client_id']}_{cfg['arch']}"
    try:
        result = safe_run_argv(
            [go_bin, "build", "-ldflags=-s -w", "-o", str(out), "main.go", "loader_darwin.go", "beacon_protocol.go"],
            cwd=str(work),
            extra_env={"GOOS": "darwin", "GOARCH": cfg["arch"], "CGO_ENABLED": "0"},
            timeout=180.0,
            check=False,
        )
    except Exception as exc:
        return {"success": False, "error": f"go build failed: {exc}", "binary": "", "descriptor": descriptor}
    if result.returncode != 0 or not out.is_file():
        return {
            "success": False,
            "error": (result.stderr or result.stdout or "go build failed")[-800:],
            "binary": "",
            "descriptor": descriptor,
        }
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    return {
        "success": True,
        "binary": str(out),
        "sha256": digest,
        "arch": cfg["arch"],
        "descriptor": descriptor,
        "error": "",
    }


def start(payload: dict[str, Any] | None = None, notify=None) -> dict[str, Any]:
    """Launch the macOS gym when a QEMU binary and image are configured."""
    cfg = config(payload)
    state = status(payload)
    if notify:
        notify(str(state["hint"]))
    if not state["ready"]:
        return {
            "success": False,
            "vm": "macos-beacon",
            "state": "unavailable",
            "ip": "",
            "error": str(state["hint"]),
            "message": str(state["hint"]),
        }
    # A bootable macOS image needs Apple hardware/KVM setup; keep this contract
    # explicit rather than spawning an unbounded qemu process from a CLI call.
    return {
        "success": False,
        "vm": "macos-beacon",
        "state": "image_present_boot_adapter_required",
        "ip": "",
        "error": "macOS image found but automatic boot is not enabled; use the provider's launch command",
        "message": "macOS image found; run the documented qemu command to boot the gym",
    }


def stop(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Report stop status for the macOS gym."""
    return {"success": True, "error": "", "message": "macOS gym has no managed VM process"}


__all__ = [
    "DEFAULT_ARCH",
    "DEFAULT_IMAGE_REL",
    "GYM_ID",
    "SCENARIO_ID",
    "SUPPORTED_ARCHES",
    "build_go_beacon",
    "config",
    "start",
    "status",
    "stop",
]
