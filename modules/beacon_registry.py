"""YAML-driven beaconing registry shared by CLI, C2 and the autonomous loop.

``config/beaconing.yaml`` is the single catalogue for every beacon family:
Go implants, the Windows C beacon, BlackSandBeacon, CompressLoader stages
and the diskless/fileless variant. Future families (Android/ARM) are
declared disabled with the same schema so the protocol, delivery and
mutation contracts stay uniform.

Surfaces consume this registry instead of hardcoding per-family paths:
``modules.beacon_creator`` (Flask API), ``modules.beacon_config_builder``
(runtime compilation config), ``modules.beacon_loop`` and the mutation
engine (target/recipe selection).
"""

from __future__ import annotations

import copy
import json
import logging
import re
from pathlib import Path
from typing import Any

import yaml

from core.network import is_unspecified_bind

log = logging.getLogger("beacon_registry")

BASE_DIR = Path(__file__).resolve().parent.parent
BEACONING_YAML_PATH = BASE_DIR / "config" / "beaconing.yaml"
MAX_CATALOG_BYTES = 200_000
BEACON_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")
PROTOCOL_MODES = ("hybrid_pq", "lazybeacon/2", "legacy")
DEFAULT_PROTOCOL_ID = "lazybeacon/2"
DEFAULT_KEM = "X25519+ML-KEM-768"
DEFAULT_CIPHER = "AES-256-GCM"
REQUIRED_BEACON_FIELDS = ("family", "platform", "builder", "delivery")
VALID_PLATFORMS = ("linux", "windows", "macos", "android", "ios", "freebsd", "arm")

FALLBACK_PROTOCOL: dict[str, Any] = {
    "id": DEFAULT_PROTOCOL_ID,
    "version": 2,
    "mode": "hybrid_pq",
    "kem": DEFAULT_KEM,
    "cipher": DEFAULT_CIPHER,
    "transcript_hash": "SHA-256",
    "allow_legacy_fallback": False,
    "replay_window": 1024,
}

FALLBACK_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "protocol": "hybrid_pq",
    "transport": "https",
    "route": "/",
    "sleep_sec": 6,
    "jitter_pct_min": 30,
    "jitter_pct_max": 60,
    "max_retries": 3,
    "request_timeout_sec": 30,
    "user_agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
    "stage_max_bytes": 67_108_864,
    "auto_loop": {"enabled": True, "rounds": 6, "require_full_itinerary": True},
    "mutation": {"enabled": True, "recipes_dir": "config/beacon_mutations", "allow_llm": True},
}


def _catalog_path(path: str | Path | None = None) -> Path:
    """Resolve the beaconing catalogue path."""
    return Path(path) if path is not None else BEACONING_YAML_PATH


def validate_catalog(data: Any) -> list[str]:
    """Validate one beaconing YAML document.

    Args:
        data: Parsed YAML object.

    Returns:
        Human-readable errors; empty means valid.
    """
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["beaconing catalogue must be a mapping"]
    version = data.get("version")
    if version != 1:
        errors.append(f"version must be 1, got {version!r}")
    protocol = data.get("protocol", {})
    if not isinstance(protocol, dict):
        errors.append("protocol must be a mapping")
    else:
        if str(protocol.get("id", DEFAULT_PROTOCOL_ID)) != DEFAULT_PROTOCOL_ID:
            errors.append(f"protocol.id must be {DEFAULT_PROTOCOL_ID!r}")
        if str(protocol.get("kem", "")) != DEFAULT_KEM:
            errors.append(f"protocol.kem must be {DEFAULT_KEM!r}")
        if str(protocol.get("cipher", "")) != DEFAULT_CIPHER:
            errors.append(f"protocol.cipher must be {DEFAULT_CIPHER!r}")
        if bool(protocol.get("allow_legacy_fallback", False)):
            errors.append("protocol.allow_legacy_fallback must stay false for unified deployments")
    defaults = data.get("defaults", {})
    if defaults is not None and not isinstance(defaults, dict):
        errors.append("defaults must be a mapping")
    beacons = data.get("beacons")
    if not isinstance(beacons, dict) or not beacons:
        errors.append("beacons must be a non-empty mapping")
        return errors
    for beacon_id, spec in beacons.items():
        if not isinstance(beacon_id, str) or not BEACON_ID_RE.match(beacon_id):
            errors.append(f"invalid beacon id: {beacon_id!r}")
            continue
        if not isinstance(spec, dict):
            errors.append(f"{beacon_id}: spec must be a mapping")
            continue
        for key in REQUIRED_BEACON_FIELDS:
            if not isinstance(spec.get(key), (str, dict)) or not spec.get(key):
                errors.append(f"{beacon_id}: missing {key}")
        platform = str(spec.get("platform", "") or "")
        if platform not in VALID_PLATFORMS:
            errors.append(f"{beacon_id}: unsupported platform {platform!r}")
        protocols = spec.get("supported_protocols", ["hybrid_pq"])
        if not isinstance(protocols, list) or "hybrid_pq" not in protocols:
            errors.append(f"{beacon_id}: supported_protocols must include hybrid_pq")
        builder = spec.get("builder")
        if isinstance(builder, dict):
            kind = str(builder.get("kind", "") or "")
            if not kind:
                errors.append(f"{beacon_id}: builder.kind is required")
            output = str(builder.get("output", "") or "")
            if ".." in output or output.startswith("/") or "\\" in output:
                errors.append(f"{beacon_id}: unsafe builder.output {output!r}")
    return errors


def load_catalog(path: str | Path | None = None) -> dict[str, Any]:
    """Load and normalize the beaconing catalogue from YAML.

    Args:
        path: Optional YAML path override (tests).

    Returns:
        Normalized catalogue with ``version``, ``protocol``, ``defaults``
        and ``beacons``. Unreadable or invalid files degrade to the
        fallback protocol/defaults and empty beacon map.

    Raises:
        None. Invalid catalogues are logged, never raised.
    """
    target = _catalog_path(path)
    try:
        if not target.is_file() or target.stat().st_size > MAX_CATALOG_BYTES:
            log.warning("beaconing catalogue missing or too large at %s", target)
            return {
                "version": 1,
                "protocol": dict(FALLBACK_PROTOCOL),
                "defaults": copy.deepcopy(FALLBACK_DEFAULTS),
                "beacons": {},
            }
        raw = yaml.safe_load(target.read_text(encoding="utf-8", errors="replace")) or {}
    except (OSError, yaml.YAMLError) as exc:
        log.warning("beaconing catalogue unreadable at %s: %s", target, exc)
        raw = {}
    errors = validate_catalog(raw)
    if errors:
        log.warning("beaconing catalogue invalid: %s", "; ".join(errors[:8]))
    protocol = dict(FALLBACK_PROTOCOL)
    if isinstance(raw, dict) and isinstance(raw.get("protocol"), dict):
        protocol.update(raw["protocol"])
    protocol["allow_legacy_fallback"] = False
    protocol["id"] = DEFAULT_PROTOCOL_ID
    protocol["kem"] = DEFAULT_KEM
    protocol["cipher"] = DEFAULT_CIPHER
    defaults = copy.deepcopy(FALLBACK_DEFAULTS)
    if isinstance(raw, dict) and isinstance(raw.get("defaults"), dict):
        defaults.update(copy.deepcopy(raw["defaults"]))
        for nested in ("auto_loop", "mutation"):
            if isinstance(raw["defaults"].get(nested), dict):
                merged = dict(FALLBACK_DEFAULTS[nested])
                merged.update(raw["defaults"][nested])
                defaults[nested] = merged
    beacons: dict[str, dict[str, Any]] = {}
    if isinstance(raw, dict) and isinstance(raw.get("beacons"), dict):
        for beacon_id, spec in raw["beacons"].items():
            if isinstance(spec, dict) and BEACON_ID_RE.match(str(beacon_id)):
                item = copy.deepcopy(spec)
                item.setdefault("enabled", True)
                item.setdefault("supported_protocols", ["hybrid_pq"])
                item.setdefault("mutation", {})
                beacons[str(beacon_id)] = item
    return {
        "version": 1,
        "protocol": protocol,
        "defaults": defaults,
        "beacons": beacons,
    }


def catalog() -> dict[str, Any]:
    """Return the normalized live beaconing catalogue."""
    return load_catalog()


def get_beacon(beacon_id: str, *, path: str | Path | None = None) -> dict[str, Any] | None:
    """Return one beacon spec by id, or None."""
    clean = str(beacon_id or "").strip()
    entry = load_catalog(path)["beacons"].get(clean)
    return copy.deepcopy(entry) if entry is not None else None


def list_beacons(*, enabled_only: bool = False, path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return every beacon spec sorted by id with its ``id`` injected."""
    rows: list[dict[str, Any]] = []
    for beacon_id, spec in sorted(load_catalog(path)["beacons"].items()):
        if enabled_only and not bool(spec.get("enabled", True)):
            continue
        row = copy.deepcopy(spec)
        row["id"] = beacon_id
        rows.append(row)
    return rows


def protocol_contract(path: str | Path | None = None) -> dict[str, Any]:
    """Return the unified protocol contract section."""
    return copy.deepcopy(load_catalog(path)["protocol"])


def _payload_section(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Return the payload orchestration/beaconing overrides."""
    if payload is None:
        try:
            from core.config import load_payload

            payload = load_payload() or {}
        except Exception:
            payload = {}
    section = dict(payload.get("orchestrator") or {})
    override = section.get("beaconing")
    if not isinstance(override, dict):
        override = payload.get("beaconing")
    return dict(override) if isinstance(override, dict) else {}


def resolve_beacon(
    beacon_id: str,
    *,
    payload: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    path: str | Path | None = None,
) -> dict[str, Any]:
    """Resolve defaults + beacon spec + payload/request overrides.

    Args:
        beacon_id: Beacon id from the catalogue.
        payload: Optional payload mapping (defaults to ``load_payload()``).
        overrides: Request-specific values such as ``client_id``.
        path: Optional catalogue path override.

    Returns:
        Normalized configuration mapping with ``beacon_id``, ``enabled``,
        ``family``, ``platform``, ``protocol``, ``builder``, ``delivery``,
        ``mutation`` and merged transport/timing defaults.

    Raises:
        KeyError: When the beacon id is unknown.
    """
    cat = load_catalog(path)
    spec = cat["beacons"].get(str(beacon_id or "").strip())
    if spec is None:
        raise KeyError(f"unknown beacon: {beacon_id!r}")
    merged: dict[str, Any] = copy.deepcopy(cat["defaults"])
    mutation = dict(merged.get("mutation") or {})
    mutation.update(copy.deepcopy(spec.get("mutation") or {}))
    merged.update(copy.deepcopy(spec))
    merged["mutation"] = mutation
    payload_data = payload if payload is not None else {}
    section = _payload_section(payload_data)
    if isinstance(section.get("defaults"), dict):
        merged.update(copy.deepcopy(section["defaults"]))
    merged.update(_payload_section(payload_data).get("overrides", {}) or {})
    if isinstance(overrides, dict):
        for key, value in overrides.items():
            if key in ("builder", "delivery", "mutation", "auto_loop") and isinstance(value, dict):
                base = dict(merged.get(key) or {})
                base.update(copy.deepcopy(value))
                merged[key] = base
            elif value is not None:
                merged[key] = value
    merged["beacon_id"] = str(beacon_id)
    protocol = dict(cat["protocol"])
    protocol_mode = str(merged.get("protocol", protocol.get("mode", "hybrid_pq")) or "").strip()
    if protocol_mode in ("hybrid_pq", DEFAULT_PROTOCOL_ID, "lazybeacon/2"):
        protocol["mode"] = "hybrid_pq"
        protocol["configured_mode"] = protocol_mode
    else:
        # The catalogue only builds unified v2 beacons; requesting legacy is
        # rejected instead of silently downgrading cryptography.
        protocol["mode"] = "hybrid_pq"
        protocol["configured_mode"] = protocol_mode
        protocol["downgrade_rejected"] = True
    if bool(section.get("allow_legacy_fallback", False)):
        protocol["allow_legacy_fallback"] = False
    merged["protocol"] = protocol
    if payload_data:
        lhost = str(payload_data.get("c2_bind_address") or payload_data.get("lhost") or "").strip()
        if is_unspecified_bind(lhost):
            lhost = str(payload_data.get("lhost") or "127.0.0.1").strip()
        merged["lhost"] = lhost or str(merged.get("lhost", "127.0.0.1"))
        merged["c2_port"] = int(payload_data.get("c2_port", merged.get("c2_port", 4444)) or 4444)
        merged["http_port"] = int(payload_data.get("http_port", merged.get("http_port", 8080)) or 8080)
        merged["route"] = str(payload_data.get("c2_malleable_route", merged.get("route", "/")) or "/")
    return merged


def catalog_for_api(path: str | Path | None = None) -> dict[str, Any]:
    """Return a JSON-safe catalogue view for the C2 API."""
    cat = load_catalog(path)
    return {
        "version": cat["version"],
        "protocol": cat["protocol"],
        "defaults": cat["defaults"],
        "beacons": list_beacons(path=path),
    }


def catalog_json(path: str | Path | None = None) -> str:
    """Serialize the catalogue deterministically."""
    return json.dumps(catalog_for_api(path), sort_keys=True, separators=(",", ":"))


__all__ = [
    "BEACONING_YAML_PATH",
    "BASE_DIR",
    "BEACON_ID_RE",
    "DEFAULT_CIPHER",
    "DEFAULT_KEM",
    "DEFAULT_PROTOCOL_ID",
    "FALLBACK_DEFAULTS",
    "FALLBACK_PROTOCOL",
    "PROTOCOL_MODES",
    "VALID_PLATFORMS",
    "catalog",
    "catalog_for_api",
    "catalog_json",
    "get_beacon",
    "list_beacons",
    "load_catalog",
    "protocol_contract",
    "resolve_beacon",
    "validate_catalog",
]
