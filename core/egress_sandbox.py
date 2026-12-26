"""Kernel-enforced egress isolation helpers for code-mode execution.

The code-mode sandbox prefers a network namespace (``unshare --user
--map-root-user --net`` or ``bwrap --unshare-net``) so the script can reach
the parent broker over AF_UNIX but has no network interface or route. When
user namespaces are unavailable the fallback installs a seccomp BPF filter
(``no_new_privs``) that blocks ``socket(2)`` for every domain except
AF_UNIX, plus io_uring socket creation paths. If neither mechanism can be
used the caller fails closed instead of running with host egress.
"""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
from collections.abc import Sequence
from functools import lru_cache

ISOLATION_ENV = "LAZYOWN_EGRESS_ISOLATION"
SANDBOX_MODE_ENV = "LAZYOWN_SANDBOX_MODE"
BROKER_ENV = "LAZYOWN_BROKER_SOCKET"
SANDBOX_MODES = ("netns", "seccomp", "none")

_AF_UNIX = 1
_SECCOMP_MODE_FILTER = 2
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_PR_GET_SECCOMP = 21
_SECCOMP_RET_ALLOW = 0x7FFF0000
_SECCOMP_RET_ERRNO = 0x00050000
_EPERM = 1
_EACCES = 13

_ARCH_CONFIG = {
    "x86_64": {"audit_arch": 0xC000003E, "socket": 41, "io_uring_setup": 425, "io_uring_enter": 426},
    "amd64": {"audit_arch": 0xC000003E, "socket": 41, "io_uring_setup": 425, "io_uring_enter": 426},
    "aarch64": {"audit_arch": 0xC00000B7, "socket": 198, "io_uring_setup": 425, "io_uring_enter": 426},
    "arm64": {"audit_arch": 0xC00000B7, "socket": 198, "io_uring_setup": 425, "io_uring_enter": 426},
}
_BPF_LD_W_ABS = 0x20
_BPF_JMP_JEQ_K = 0x15
_BPF_RET_K = 0x06


def _forced_mode() -> str:
    """Return the operator-forced isolation mode, or ``auto``."""
    value = str(os.environ.get(ISOLATION_ENV, "") or "").strip().lower()
    return value if value in ("auto", "netns", "seccomp", "none") else "auto"


def _netns_prefix() -> list[str] | None:
    """Return the argv prefix that isolates a child in a fresh netns."""
    unshare = shutil.which("unshare")
    if unshare:
        return [unshare, "--user", "--map-root-user", "--net"]
    bwrap = shutil.which("bwrap")
    if bwrap:
        return [bwrap, "--unshare-net", "--bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    return None


@lru_cache(maxsize=1)
def _probe_netns() -> bool:
    """Return whether a network namespace can be created in this environment."""
    prefix = _netns_prefix()
    if not prefix:
        return False
    try:
        from core.safe_exec import safe_run_argv

        result = safe_run_argv([*prefix, "true"], timeout=5)
        return result.returncode == 0
    except Exception:
        return False


def _supported_arch() -> dict[str, int] | None:
    """Return seccomp syscall/arch constants for this machine, or None."""
    return _ARCH_CONFIG.get(platform.machine().lower())


@lru_cache(maxsize=1)
def _probe_seccomp() -> bool:
    """Return whether a seccomp filter can be installed on this kernel."""
    if platform.system().lower() != "linux" or not _supported_arch():
        return False
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        libc.prctl.restype = ctypes.c_int
        return int(libc.prctl(_PR_GET_SECCOMP, 0, 0, 0, 0)) >= 0
    except Exception:
        return False


def reset_probe_cache() -> None:
    """Clear cached capability probes (tests and runtime re-evaluation)."""
    _probe_netns.cache_clear()
    _probe_seccomp.cache_clear()


def detect_isolation() -> dict[str, object]:
    """Select the strongest available egress isolation mode.

    Returns:
        Mapping with ``mode`` (``netns``/``seccomp``/``none``), ``prefix``
        (argv prefix, empty for seccomp/none), ``forced`` and ``detail``.
    """
    forced = _forced_mode()
    if forced == "none":
        return {"mode": "none", "prefix": [], "forced": True, "detail": "forced none"}
    if forced == "netns":
        if _probe_netns():
            return {"mode": "netns", "prefix": _netns_prefix() or [], "forced": True, "detail": "forced netns"}
        return {"mode": "none", "prefix": [], "forced": True, "detail": "netns forced but unavailable"}
    if forced == "seccomp":
        if _probe_seccomp():
            return {"mode": "seccomp", "prefix": [], "forced": True, "detail": "forced seccomp"}
        return {"mode": "none", "prefix": [], "forced": True, "detail": "seccomp forced but unavailable"}
    if _probe_netns():
        return {"mode": "netns", "prefix": _netns_prefix() or [], "forced": False, "detail": "auto netns"}
    if _probe_seccomp():
        return {"mode": "seccomp", "prefix": [], "forced": False, "detail": "auto seccomp"}
    return {"mode": "none", "prefix": [], "forced": False, "detail": "no isolation mechanism available"}


def netns_prefix() -> list[str]:
    """Return the network-namespace argv prefix for this environment."""
    return list(detect_isolation().get("prefix") or []) if detect_isolation().get("mode") == "netns" else []


def _assemble_bpf(arch_cfg: dict[str, int]) -> list[tuple[int, int, int, int]]:
    """Assemble the seccomp filter allowing only AF_UNIX sockets."""
    codes: list[tuple[int, int, int, int]] = []
    labels: dict[str, int] = {}
    fixups: list[tuple[int, str, str]] = []

    def emit(code: int, jump_true: int = 0, jump_false: int = 0, k: int = 0) -> int:
        codes.append([code, jump_true, jump_false, k])
        return len(codes) - 1

    def label(name: str) -> None:
        labels[name] = len(codes)

    def jump(kind: str, k: int, on_true: str, on_false: str) -> None:
        index = emit(kind, 0, 0, k)
        fixups.append((index, "jt", on_true))
        fixups.append((index, "jf", on_false))

    emit(_BPF_LD_W_ABS, 0, 0, 4)
    jump(_BPF_JMP_JEQ_K, arch_cfg["audit_arch"], "arch_ok", "arch_bad")
    label("arch_ok")
    emit(_BPF_LD_W_ABS, 0, 0, 0)
    jump(_BPF_JMP_JEQ_K, arch_cfg["socket"], "check_socket", "check_uring")
    label("check_socket")
    emit(_BPF_LD_W_ABS, 0, 0, 16)
    jump(_BPF_JMP_JEQ_K, _AF_UNIX, "allow", "deny_socket")
    label("check_uring")
    jump(_BPF_JMP_JEQ_K, arch_cfg["io_uring_setup"], "deny_socket", "check_enter")
    label("check_enter")
    jump(_BPF_JMP_JEQ_K, arch_cfg["io_uring_enter"], "deny_socket", "allow")
    label("deny_socket")
    emit(_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO | _EACCES)
    label("allow")
    emit(_BPF_RET_K, 0, 0, _SECCOMP_RET_ALLOW)
    label("arch_bad")
    emit(_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO | _EPERM)
    for index, slot, target in fixups:
        offset = labels[target] - (index + 1)
        if offset < 0 or offset > 255:
            raise ValueError("seccomp jump offset out of range")
        codes[index][1 if slot == "jt" else 2] = offset
    return [(int(code), int(jt), int(jf), int(k)) for code, jt, jf, k in codes]


def install_seccomp_egress_filter() -> None:
    """Install the no-network-socket seccomp filter on the current process.

    Must be called in the sandbox child before any user script runs. Sets
    ``no_new_privs`` so the filter cannot be escaped by privilege gain.

    Raises:
        OSError: When ``prctl`` rejects the filter.
        RuntimeError: When the architecture has no filter configuration.
    """
    arch_cfg = _supported_arch()
    if not arch_cfg:
        raise RuntimeError(f"unsupported architecture for seccomp egress filter: {platform.machine()}")
    import struct

    program = _assemble_bpf(arch_cfg)
    raw = b"".join(struct.pack("=HBBI", code, jt, jf, k) for code, jt, jf, k in program)
    buffer = ctypes.create_string_buffer(raw, len(raw))

    class _SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]

    filt = _SockFprog(len(program), ctypes.cast(buffer, ctypes.c_void_p))
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    libc.prctl.restype = ctypes.c_int
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))
    pointer = ctypes.cast(ctypes.byref(filt), ctypes.c_void_p).value or 0
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, pointer, 0, 0) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, f"seccomp filter install failed: {os.strerror(errno)}")


def isolation_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of *env* with the sandbox mode marker set."""
    result = dict(env if env is not None else os.environ)
    mode = str(detect_isolation().get("mode", "none"))
    result[SANDBOX_MODE_ENV] = mode
    return result


def argv_with_isolation(argv: Sequence[str], mode: str) -> list[str]:
    """Prefix *argv* with the isolation wrapper for *mode*."""
    base = [str(item) for item in argv]
    if mode == "netns":
        prefix = _netns_prefix() or []
        return [*prefix, *base]
    return base


__all__ = [
    "BROKER_ENV",
    "ISOLATION_ENV",
    "SANDBOX_MODE_ENV",
    "SANDBOX_MODES",
    "argv_with_isolation",
    "detect_isolation",
    "install_seccomp_egress_filter",
    "isolation_env",
    "netns_prefix",
    "reset_probe_cache",
]
