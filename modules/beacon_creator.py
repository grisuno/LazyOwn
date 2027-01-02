"""Beacon creation contract for CLI and the C2 Flask API.

Turns a validated operator request into a uniform creation descriptor:
selected family from ``config/beaconing.yaml``, unified LazyBeacon/2
protocol parameters, compile-time Go/C build plan, delivery one-liner and
runtime configuration. It never interpolates untrusted shell text and
never executes a build; callers that can execute a build consume the
structured ``build.argv`` / ``build.env`` fields explicitly.

Contracts:
    - ``create_beacon`` validates request fields, renders a safe delivery
      template and optionally persists the descriptor under
      ``sessions/beacon_creator/`` with mode 0600.
    - ``catalog_view`` is the read-only catalogue consumed by the Flask
      blueprint and the orchestrator UI.
"""

from __future__ import annotations

import base64
import copy
import json
import os
import re
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.errors import SecurityViolation
from core.paths import realpath_within_base
from modules.beacon_registry import catalog_for_api, load_catalog, resolve_beacon
from modules.beacon_registry import list_beacons as registry_list_beacons

BASE_DIR = Path(__file__).resolve().parent.parent
MAX_REQUEST_TEXT = 512
MAX_ONE_LINER_CHARS = 16384
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:_-]{0,252}$")
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_]\w*)\}")
_FORBIDDEN_PROTOCOLS = frozenset({"legacy", "legacy_aes", "aes-cfb", "none"})
_FORBIDDEN_PATH_TOKENS = ("..", "\x00", "\n", "\r")


class BeaconCreationError(ValueError):
    """Raised when a beacon creation request violates the contract."""


def _text(value: object, field: str, *, required: bool = False) -> str:
    """Validate one request string field."""
    text = str(value or "").strip()
    if len(text) > MAX_REQUEST_TEXT:
        raise BeaconCreationError(f"{field} is too long")
    if required and not text:
        raise BeaconCreationError(f"{field} is required")
    if any(token in text for token in _FORBIDDEN_PATH_TOKENS):
        raise BeaconCreationError(f"{field} contains forbidden characters")
    return text


def _port(value: object, field: str, default: int) -> int:
    """Validate one port."""
    if value in (None, ""):
        return default
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise BeaconCreationError(f"{field} must be an integer") from exc
    if not 1 <= port <= 65535:
        raise BeaconCreationError(f"{field} must be between 1 and 65535")
    return port


def _client_id(value: object, payload: Mapping[str, Any]) -> str:
    """Validate or mint a safe beacon client id."""
    raw = str(value or payload.get("beacon_client_id") or "").strip()
    if not raw:
        raw = f"beacon_{secrets.token_hex(4)}"
    if not CLIENT_ID_RE.fullmatch(raw):
        raise BeaconCreationError("client_id must match [A-Za-z0-9_-]{1,128}")
    return raw


def _catalog_path() -> Path:
    """Return the resolved catalogue path from orchestrator config."""
    try:
        from modules import orchestrator_config as oc

        return Path(oc.beaconing_config().get("catalogue") or (BASE_DIR / "config" / "beaconing.yaml"))
    except Exception:
        return BASE_DIR / "config" / "beaconing.yaml"


def catalog_view() -> dict[str, Any]:
    """Return the catalogue plus live orchestrator beaconing defaults."""
    view = catalog_for_api(_catalog_path())
    try:
        from modules import orchestrator_config as oc

        view["orchestrator"] = {
            key: value
            for key, value in oc.beaconing_config().items()
            if key != "catalogue"
        }
    except Exception:
        view["orchestrator"] = {}
    return view


def _choose_beacon(
    request: Mapping[str, Any],
    cat: dict[str, Any],
    default_beacon: str,
) -> tuple[str, dict[str, Any]]:
    """Resolve the requested beacon id from id/family/platform selectors."""
    raw_id = str(request.get("beacon_id") or request.get("id") or "").strip()
    if raw_id:
        if raw_id not in cat["beacons"]:
            raise BeaconCreationError(f"unknown beacon_id: {raw_id}")
        return raw_id, cat["beacons"][raw_id]
    family = str(request.get("family") or "").strip()
    platform = str(request.get("platform") or "").strip().lower()
    if family or platform:
        matches = [
            (bid, spec)
            for bid, spec in cat["beacons"].items()
            if (not family or str(spec.get("family", "")) == family)
            and (not platform or str(spec.get("platform", "")) == platform)
        ]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise BeaconCreationError(f"no beacon matches family={family!r} platform={platform!r}")
        raise BeaconCreationError("ambiguous beacon selection; pass beacon_id")
    if default_beacon and default_beacon in cat["beacons"]:
        return default_beacon, cat["beacons"][default_beacon]
    for bid, spec in sorted(cat["beacons"].items()):
        if bool(spec.get("enabled", True)):
            return bid, spec
    raise BeaconCreationError("beaconing catalogue has no enabled beacon")


def _render(template: str, context: Mapping[str, Any]) -> str:
    """Replace known ``{placeholder}`` tokens without executing formatting."""
    def _repl(match: re.Match[str]) -> str:
        key = match.group(1)
        return str(context[key]) if key in context else match.group(0)

    return _PLACEHOLDER_RE.sub(_repl, str(template or ""))


def _output_name(builder: Mapping[str, Any], client_id: str) -> str:
    """Render the builder output filename safely."""
    template = str(builder.get("output", "{client_id}") or "{client_id}")
    name = _render(template, {"client_id": client_id}).strip()
    if not name or "/" in name or "\\" in name or ".." in name or "\x00" in name:
        raise BeaconCreationError(f"unsafe builder output: {name!r}")
    return name


def _build_plan(
    spec: Mapping[str, Any],
    *,
    client_id: str,
    lhost: str,
    c2_port: int,
    http_port: int,
    binary: str,
) -> dict[str, Any]:
    """Build the structured compile plan for one family."""
    builder = dict(spec.get("builder") or {})
    kind = str(builder.get("kind", "") or "")
    plan: dict[str, Any] = {
        "kind": kind,
        "source": str(builder.get("source", "") or ""),
        "output": binary,
        "argv": [],
        "env": {},
        "note": str(builder.get("note", "") or ""),
    }
    target = str(builder.get("target", "") or "")
    artifact = str(builder.get("artifact", "") or "")
    cwd = str(builder.get("cwd", "") or "")
    plan["cwd"] = cwd
    plan["target"] = target
    plan["artifact"] = artifact
    if kind == "go":
        source = str(builder.get("source") or "sessions/implant/implant_crypt.go")
        loader = str(builder.get("loader") or "loader_linux.go")
        goos = str(builder.get("goos") or "linux")
        goarch = str(builder.get("goarch") or "amd64")
        cgo = int(builder.get("cgo", 0) or 0)
        plan["argv"] = [
            "go",
            "build",
            "-ldflags=-s -w",
            "-o",
            binary,
            source,
            loader,
            "sessions/implant/beacon_protocol.go",
        ]
        plan["env"] = {"GOOS": goos, "GOARCH": goarch, "CGO_ENABLED": str(cgo)}
        compiler = str(builder.get("compiler") or "")
        if compiler and cgo:
            plan["env"]["CC"] = compiler
        plan["loader"] = loader
        plan["artifact"] = artifact or binary
    elif kind == "c_beacon":
        source = str(builder.get("source") or "")
        plan["argv"] = ["make", "-C", source, target or "windows"]
        plan["source"] = source
        plan["artifact"] = artifact or binary
    elif kind == "c_elf":
        source = str(builder.get("source") or "")
        plan["argv"] = ["make", "-C", source, target or "beacon"]
        plan["source"] = source
        plan["artifact"] = artifact or "build/beacon"
    elif kind == "compressloader":
        source = str(builder.get("source") or "")
        stage = str(builder.get("stage") or "payload.bin")
        plan["argv"] = ["make", "-C", source, target or "loader4.exe"]
        plan["source"] = source
        plan["stage"] = stage
        plan["artifact"] = artifact or "loader4.exe"
        plan["env"] = {"LHOST": lhost, "LPORT": str(c2_port), "STAGE_PORT": str(http_port)}
    elif kind == "fileless":
        source = str(builder.get("source") or "")
        plan["argv"] = ["make", "-C", source, target or "beacon"]
        plan["source"] = source
        plan["stage"] = "beacon"
        plan["artifact"] = artifact or "build/beacon"
    else:
        plan["note"] = plan["note"] or "future family: build adapter not implemented yet"
    plan["endpoint"] = f"https://{lhost}:{c2_port}"
    return plan


def _runtime_config(
    payload: dict[str, Any],
    *,
    client_id: str,
    host: str,
    c2_port: int,
    spec: Mapping[str, Any],
    sessions_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Build runtime configuration through the shared config builder."""
    merged = dict(payload)
    merged["lhost"] = host
    merged["c2_port"] = c2_port
    merged["rhost"] = payload.get("rhost", host)
    merged["line"] = client_id
    if sessions_dir is not None:
        merged["sessions_dir"] = str(sessions_dir)
    server_pubkey_hex = ""
    try:
        from modules.beacon_config_builder import BeaconConfigBuilder

        cfg = BeaconConfigBuilder(merged).build(name=client_id)
        server_pubkey_hex = str(cfg.server_pubkey_hex or "")
        runtime = cfg.to_config_json()
        runtime["name"] = cfg.name
        runtime["client_id"] = client_id
        runtime["c2_url"] = cfg.c2_url
        runtime["malleable_route"] = cfg.malleable_route
    except Exception:
        runtime = {
            "name": client_id,
            "client_id": client_id,
            "rhost": payload.get("rhost", host),
            "reverse_shell_port": int(payload.get("reverse_shell_port", 5555) or 5555),
        }
    protocol = spec.get("protocol") or {}
    runtime["protocol"] = {
        "id": str(protocol.get("id", "lazybeacon/2")),
        "mode": str(protocol.get("mode", "hybrid_pq")),
        "kem": str(protocol.get("kem", "X25519+ML-KEM-768")),
        "cipher": str(protocol.get("cipher", "AES-256-GCM")),
        "server_pubkey": server_pubkey_hex,
    }
    runtime["server_pubkey"] = server_pubkey_hex
    runtime["beacon_family"] = str(spec.get("family", ""))
    runtime["platform"] = str(spec.get("platform", ""))
    return runtime


def _stage_payload_b64() -> str:
    """Return the upstream fileless stager script as base64, or empty text."""
    path = BASE_DIR / "external" / ".exploit" / "blacksandbeacon" / "c2" / "stage_payload.py"
    try:
        return base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError:
        return ""


def create_beacon(
    request: Mapping[str, Any] | None = None,
    *,
    payload: dict[str, Any] | None = None,
    sessions_dir: str | Path | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Create one beacon descriptor from a validated request.

    Args:
        request: Operator request mapping (``beacon_id`` or family/platform,
            ``client_id``, ``lhost``, ports, optional protocol/timing overrides).
        payload: Optional payload mapping (defaults to ``load_payload()``).
        sessions_dir: Optional sessions directory override.
        persist: Write the descriptor JSON under ``sessions/beacon_creator``.

    Returns:
        Descriptor with build plan, delivery one-liner, mutation target,
        unified protocol parameters and runtime configuration.

    Raises:
        BeaconCreationError: When validation fails or legacy crypto is requested.
    """
    body = dict(request or {})
    if payload is None:
        try:
            from core.config import load_payload

            payload = dict(load_payload() or {})
        except Exception:
            payload = {}
    payload = dict(payload)
    cat = load_catalog(_catalog_path())
    default_beacon = ""
    try:
        from modules import orchestrator_config as oc

        default_beacon = str(oc.beaconing_config().get("default_beacon", "") or "")
    except Exception:
        pass
    beacon_id, raw_spec = _choose_beacon(body, cat, default_beacon)
    if not bool(raw_spec.get("enabled", True)):
        raise BeaconCreationError(f"beacon {beacon_id!r} is disabled")
    requested_protocol = str(body.get("protocol") or "").strip().lower()
    if requested_protocol in _FORBIDDEN_PROTOCOLS:
        raise BeaconCreationError("legacy/custom crypto is not allowed; use hybrid_pq")
    if requested_protocol and requested_protocol not in ("hybrid_pq", "lazybeacon/2"):
        raise BeaconCreationError(f"unsupported protocol: {requested_protocol}")

    client_id = _client_id(body.get("client_id"), payload)
    lhost = _text(
        body.get("lhost")
        or payload.get("c2_bind_address")
        or payload.get("lhost")
        or "127.0.0.1",
        "lhost",
        required=True,
    )
    if not HOST_RE.fullmatch(lhost):
        raise BeaconCreationError("lhost must be a valid host or IP literal")
    c2_port = _port(body.get("c2_port", payload.get("c2_port")), "c2_port", 4444)
    http_port = _port(body.get("http_port", payload.get("http_port")), "http_port", 8080)

    overrides: dict[str, Any] = {"client_id": client_id}
    for key in ("sleep_sec", "jitter_pct_min", "jitter_pct_max", "max_retries", "request_timeout_sec", "route"):
        if key in body and body[key] not in (None, ""):
            if key in ("active_after_hours",):
                continue
            overrides[key] = body[key]
    if requested_protocol:
        overrides["protocol"] = requested_protocol
    resolved = resolve_beacon(beacon_id, payload=payload, overrides=overrides, path=_catalog_path())
    resolved["lhost"] = lhost
    resolved["c2_port"] = c2_port
    resolved["http_port"] = http_port
    builder = dict(resolved.get("builder") or {})
    binary = _output_name(builder, client_id)
    stage_token = _text(body.get("stage_token") or secrets.token_hex(16), "stage_token", required=True)
    delivery_tpl = str((resolved.get("delivery") or {}).get("template", "") or "")
    context = {
        "lhost": lhost,
        "c2_port": c2_port,
        "http_port": http_port,
        "client_id": client_id,
        "binary": binary,
        "stage_token": stage_token,
        "route": str(resolved.get("route", "/") or "/"),
        "stage_payload_b64": _stage_payload_b64(),
    }
    one_liner = _render(delivery_tpl, context)
    if len(one_liner) > MAX_ONE_LINER_CHARS:
        raise BeaconCreationError("rendered one-liner is too long")
    runtime = _runtime_config(
        payload, client_id=client_id, host=lhost, c2_port=c2_port, spec=resolved, sessions_dir=sessions_dir
    )
    descriptor: dict[str, Any] = {
        "ok": True,
        "beacon_id": beacon_id,
        "client_id": client_id,
        "family": str(resolved.get("family", "")),
        "platform": str(resolved.get("platform", "")),
        "os": str(resolved.get("os", "")),
        "protocol": dict(resolved.get("protocol") or {}),
        "endpoint": f"https://{lhost}:{c2_port}",
        "build": _build_plan(
            resolved,
            client_id=client_id,
            lhost=lhost,
            c2_port=c2_port,
            http_port=http_port,
            binary=binary,
        ),
        "delivery": {
            "kind": str((resolved.get("delivery") or {}).get("kind", "")),
            "template": delivery_tpl,
            "one_liner": one_liner,
            "chain": str((resolved.get("delivery") or {}).get("chain", "") or ""),
        },
        "mutation": copy.deepcopy(dict(resolved.get("mutation") or {})),
        "supported_protocols": list(resolved.get("supported_protocols") or []),
        "capabilities": list(resolved.get("capabilities") or []),
        "runtime_config": runtime,
        "created_at": datetime.now(UTC).isoformat(),
    }
    if persist:
        base = Path(sessions_dir) if sessions_dir is not None else BASE_DIR / "sessions"
        try:
            out_dir = Path(realpath_within_base(str(base), "beacon_creator"))
        except SecurityViolation as exc:
            raise BeaconCreationError("descriptor path escaped sessions directory") from exc
        out_dir.mkdir(parents=True, exist_ok=True)
        allowed = os.path.realpath(str(out_dir))
        candidate = os.path.realpath(os.path.join(allowed, f"{beacon_id}_{client_id}.json"))
        if not candidate.startswith(allowed + os.sep):
            raise BeaconCreationError("descriptor path escaped sessions directory")
        target = Path(candidate)
        try:
            from core.atomic_store import write_text_atomic

            write_text_atomic(target, json.dumps(descriptor, indent=2, sort_keys=True) + "\n")
            try:
                target.chmod(0o600)
            except OSError:
                pass
            descriptor["descriptor_path"] = str(target)
        except Exception as exc:
            raise BeaconCreationError(f"descriptor could not be persisted: {exc}") from exc
    return descriptor


def available_families() -> list[str]:
    """Return enabled family labels for UI selectors."""
    return sorted({str(spec.get("family", "")) for spec in registry_list_beacons(enabled_only=True, path=_catalog_path())})


_DESCRIPTOR_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}_[A-Za-z0-9_-]{1,128}\.json$")


def _descriptor_dir(sessions_dir: str | Path | None = None) -> Path:
    base = Path(sessions_dir) if sessions_dir is not None else BASE_DIR / "sessions"
    return (base / "beacon_creator").resolve()


def _safe_descriptor(name: str) -> str:
    filename = Path(str(name or "")).name
    if not _DESCRIPTOR_NAME_RE.fullmatch(filename):
        raise BeaconCreationError("invalid descriptor filename")
    return filename


def _descriptor_path(name: str, sessions_dir: str | Path | None = None) -> Path:
    """Resolve a descriptor filename strictly inside the descriptor directory.

    Args:
        name: Operator-supplied descriptor filename or path.
        sessions_dir: Optional sessions root override.

    Returns:
        Absolute path contained by the descriptor directory.

    Raises:
        BeaconCreationError: When the filename is invalid or resolves
            outside the descriptor directory.
    """
    filename = _safe_descriptor(name)
    root = _descriptor_dir(sessions_dir)
    try:
        # codeql[py/path-injection] realpath_within_base enforces containment under the descriptor dir
        return Path(realpath_within_base(str(root), filename))
    except SecurityViolation as exc:
        raise BeaconCreationError("descriptor path escaped descriptor directory") from exc


def list_descriptors(sessions_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """List persisted creation descriptors, newest first."""
    root = _descriptor_dir(sessions_dir)
    if not root.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        if not _DESCRIPTOR_NAME_RE.fullmatch(path.name):
            continue
        try:
            # codeql[py/path-injection] path comes from the descriptor directory glob
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        rows.append(
            {
                "file": path.name,
                "beacon_id": str(data.get("beacon_id", "")),
                "client_id": str(data.get("client_id", "")),
                "family": str(data.get("family", "")),
                "platform": str(data.get("platform", "")),
                "protocol": dict(data.get("protocol") or {}),
                "created_at": str(data.get("created_at", "")),
            }
        )
    return rows


def load_descriptor(name: str, sessions_dir: str | Path | None = None) -> dict[str, Any] | None:
    """Return one persisted descriptor by safe filename or None."""
    try:
        path = _descriptor_path(name, sessions_dir)
    except BeaconCreationError:
        return None
    try:
        # codeql[py/path-injection] _descriptor_path enforces containment under sessions_dir
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def delete_descriptor(name: str, sessions_dir: str | Path | None = None) -> bool:
    """Delete one persisted descriptor by safe filename."""
    try:
        path = _descriptor_path(name, sessions_dir)
    except BeaconCreationError:
        return False
    if not path.is_file():
        return False
    try:
        # codeql[py/path-injection] _descriptor_path enforces containment under sessions_dir
        path.unlink()
        return True
    except OSError:
        return False


__all__ = [
    "BeaconCreationError",
    "available_families",
    "catalog_view",
    "create_beacon",
    "delete_descriptor",
    "list_descriptors",
    "load_descriptor",
]
