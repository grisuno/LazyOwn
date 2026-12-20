"""EDR catalogue for stealth testing: one YAML per free-tier or trial EDR.

Contract: every ``edrs/<name>.yaml`` describing a deployable EDR is
discovered by :func:`load_catalog` with zero code changes. A profile
carries the manager deployment (Docker image for the operator host), the
guest installer and the service/process fingerprints the stealth layer
needs to reason about detection surfaces. Pure file reads: nothing here
executes, downloads or contacts anything.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any

import yaml

from modules.beacon_mutation.matrix import MEASUREMENT_CATALOGUE, MEASUREMENT_CLASSES

EDRS_DIR = Path("edrs")
_VALID_PLATFORMS = frozenset({"windows", "linux"})
DEFAULT_MEASUREMENT_CLASS = MEASUREMENT_CATALOGUE
_TENANT_PLACEHOLDER_RE = re.compile(
    r"<paste-[^>]*>|<your[^>]*>|your-(?:tenant|trial-console|epo-server)|placeholder",
    re.IGNORECASE,
)
_REQUIRED_FIELDS = (
    "name",
    "agent_url",
    "agent_installer",
    "install_cmd",
    "service",
    "verify_cmd",
    "uninstall_cmd",
)


@dataclasses.dataclass(frozen=True)
class EdrProfile:
    """One deployable EDR entry from ``edrs/<name>.yaml``.

    Attributes:
        name: Catalogue key (must match the file stem).
        description: Operator-facing summary.
        platform: Guest platform (``windows`` or ``linux``).
        agent_url: Direct download URL for the guest installer.
        agent_installer: Local filename for the downloaded installer.
        install_cmd: Guest-side silent install command (``{manager_host}``
            placeholder supported).
        service: Guest service name used by ``verify_cmd``.
        verify_cmd: Guest-side command proving the EDR is running.
        uninstall_cmd: Guest-side silent uninstall command.
        manager_image: Docker image for the manager (empty = hosted SaaS).
        manager_container: Container name for the manager deployment.
        manager_ports: Host port mappings for the manager container.
        processes: Guest process names the EDR runs.
        free_tier: True when no paid licence is required.
        notes: Operator notes (detection visibility, rotation hints).
        version: Catalogue version string from the YAML profile.
        policy: Detection policy or rule pack label used for matrix rows.
        cloud_connectivity: How the EDR reaches its console (local/saas/hybrid).
        detect_cmd: Optional guest command that returns recent EDR/AV alerts.
        detect_patterns: Optional extra alert regex patterns for this EDR.
        block_patterns: Optional regex patterns that identify prevention/block events.
        telemetry_cmd: Optional raw telemetry query (events, not only alerts).
        telemetry_patterns: Optional regex patterns marking raw telemetry events.
        telemetry_health_cmd: Optional pipeline liveness check (rules/publisher/manager).
        telemetry_health_patterns: Patterns proving the health check is live.
        canary_cmd: Optional positive-control command; built-in EICAR canary when empty.
        canary_patterns: Optional regex patterns proving the canary was observed.
        canary_mode: ``detect`` (blocked/alerted) or ``telemetry`` (event observed).
        canary_cleanup_cmd: Optional command that removes positive-control artefacts.
        ground_truth_cmd: Optional independent sensor query for the candidate execution.
        ground_truth_patterns: Patterns proving the independent sensor saw execution.
        rules: Optional detection/audit rules shipped with the profile.
        matrix: Optional matrix metadata mapping (technique/sensor qualifiers).
        measurement_class: ``catalogue`` by default; only an
            ``oracle_measured`` row may be published as measured coverage.
    """

    name: str
    description: str
    platform: str
    agent_url: str
    agent_installer: str
    install_cmd: str
    service: str
    verify_cmd: str
    uninstall_cmd: str
    manager_image: str = ""
    manager_container: str = ""
    manager_ports: tuple[str, ...] = ()
    processes: tuple[str, ...] = ()
    free_tier: bool = True
    notes: str = ""
    detect_cmd: str = ""
    detect_patterns: tuple[str, ...] = ()
    version: str = ""
    policy: str = "default"
    cloud_connectivity: str = "unknown"
    block_patterns: tuple[str, ...] = ()
    telemetry_cmd: str = ""
    telemetry_patterns: tuple[str, ...] = ()
    telemetry_health_cmd: str = ""
    telemetry_health_patterns: tuple[str, ...] = ()
    canary_cmd: str = ""
    canary_patterns: tuple[str, ...] = ()
    canary_mode: str = "detect"
    canary_cleanup_cmd: str = ""
    ground_truth_cmd: str = ""
    ground_truth_patterns: tuple[str, ...] = ()
    rules: tuple[str, ...] = ()
    matrix: dict[str, str] = dataclasses.field(default_factory=dict)
    measurement_class: str = DEFAULT_MEASUREMENT_CLASS

    def has_unresolved_placeholders(self) -> bool:
        """Return True when install fields still need operator tenant data."""
        text = " ".join((self.agent_url, self.install_cmd, self.uninstall_cmd))
        return bool(_TENANT_PLACEHOLDER_RE.search(text))


def _text_tuple(value: Any) -> tuple[str, ...]:
    """Normalize a YAML string or list into a tuple of non-empty strings."""
    if value is None:
        return ()
    raw = [value] if isinstance(value, str) else value
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(str(item).strip() for item in raw if str(item).strip())


def _text_mapping(value: Any) -> dict[str, str]:
    """Normalize a YAML mapping into string key/value pairs."""
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items() if str(item)}


def _parse_entry(name: str, data: Any) -> tuple[str, EdrProfile | None]:
    """Parse one catalogue entry.

    Args:
        name: File stem used as the catalogue key.
        data: Raw YAML document (any type).

    Returns:
        Tuple of ``(name, profile)`` where profile is ``None`` when the
        entry is disabled, malformed or missing required fields.
    """
    if not isinstance(data, dict):
        return name, None
    if not data.get("enabled", True):
        return name, None
    missing = [field for field in _REQUIRED_FIELDS if not str(data.get(field, "") or "").strip()]
    if missing:
        return name, None
    platform = str(data.get("platform", "windows") or "windows").strip().lower()
    if platform not in _VALID_PLATFORMS:
        return name, None
    processes = data.get("processes") or []
    raw_canary_mode = str(data.get("canary_mode", "detect") or "detect").strip().lower()
    canary_mode = raw_canary_mode if raw_canary_mode in ("detect", "telemetry") else "detect"
    matrix = _text_mapping(data.get("matrix"))
    raw_class = str(data.get("measurement_class", DEFAULT_MEASUREMENT_CLASS) or "").strip().lower()
    measurement_class = raw_class if raw_class in MEASUREMENT_CLASSES else DEFAULT_MEASUREMENT_CLASS
    profile = EdrProfile(
        name=str(data["name"]),
        description=str(data.get("description", "") or ""),
        platform=platform,
        agent_url=str(data["agent_url"]),
        agent_installer=str(data["agent_installer"]),
        install_cmd=str(data["install_cmd"]),
        service=str(data["service"]),
        verify_cmd=str(data["verify_cmd"]),
        uninstall_cmd=str(data["uninstall_cmd"]),
        manager_image=str(data.get("manager", {}).get("image", "") or "")
        if isinstance(data.get("manager"), dict)
        else "",
        manager_container=(
            str(data.get("manager", {}).get("container_name", "") or "")
            if isinstance(data.get("manager"), dict)
            else ""
        ),
        manager_ports=tuple(
            str(port)
            for port in (
                data.get("manager_ports")
                or (data.get("manager", {}).get("ports") if isinstance(data.get("manager"), dict) else [])
                or []
            )
        ),
        processes=tuple(str(proc) for proc in processes),
        free_tier=bool(data.get("free_tier", True)),
        notes=str(data.get("notes", "") or ""),
        detect_cmd=str(data.get("detect_cmd", "") or ""),
        detect_patterns=_text_tuple(data.get("detect_patterns")),
        version=str(data.get("version", "") or ""),
        policy=str(data.get("policy", "default") or "default"),
        cloud_connectivity=str(data.get("cloud_connectivity", "unknown") or "unknown"),
        block_patterns=_text_tuple(data.get("block_patterns")),
        telemetry_cmd=str(data.get("telemetry_cmd", "") or ""),
        telemetry_patterns=_text_tuple(data.get("telemetry_patterns")),
        telemetry_health_cmd=str(data.get("telemetry_health_cmd", "") or ""),
        telemetry_health_patterns=_text_tuple(data.get("telemetry_health_patterns")),
        canary_cmd=str(data.get("canary_cmd", "") or ""),
        canary_patterns=_text_tuple(data.get("canary_patterns")),
        canary_mode=canary_mode,
        canary_cleanup_cmd=str(data.get("canary_cleanup_cmd", "") or ""),
        ground_truth_cmd=str(data.get("ground_truth_cmd", "") or ""),
        ground_truth_patterns=_text_tuple(data.get("ground_truth_patterns")),
        rules=_text_tuple(data.get("rules")),
        matrix=matrix,
        measurement_class=measurement_class,
    )
    return name, profile


def load_catalog(directory: Path | None = None) -> dict[str, EdrProfile]:
    """Load every enabled EDR profile from the catalogue directory.

    Args:
        directory: Catalogue directory (defaults to ``edrs/``).

    Returns:
        Mapping of profile name to :class:`EdrProfile`; malformed or
        disabled entries are skipped silently so one bad file never
        breaks the catalogue.
    """
    root = Path(directory) if directory else EDRS_DIR
    catalog: dict[str, EdrProfile] = {}
    if not root.is_dir():
        return catalog
    for path in sorted(root.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        name, profile = _parse_entry(path.stem, data)
        if profile is not None:
            catalog[name] = profile
    return catalog


def get(name: str, directory: Path | None = None) -> EdrProfile | None:
    """Return one EDR profile by catalogue name.

    Args:
        name: Catalogue key (file stem).
        directory: Catalogue directory (defaults to ``edrs/``).

    Returns:
        The profile, or ``None`` when unknown or disabled.
    """
    return load_catalog(directory).get(str(name or "").strip().lower())


def render_install(profile: EdrProfile, manager_host: str) -> str:
    """Render the guest install command with the manager host bound.

    Args:
        profile: Catalogue entry to render.
        manager_host: IP/hostname the guest agent enrols against.

    Returns:
        The install command with ``{manager_host}`` substituted.
    """
    return profile.install_cmd.replace("{manager_host}", str(manager_host or "").strip())
