"""Capability proofs for addons: what a tool can actually do, declared and checked.

Each lazyaddon may carry a ``capability`` block: a machine-readable claim of
its identifier, required permissions, supported platforms, dependencies,
produced evidence, associated tests and scope restrictions. This module is
the single home for the schema, its validation and the generated matrix that
MCP agents query to discover tools by real capabilities instead of names.

Everything is opt-in: an addon without a capability block still registers,
and ``orchestrator.capabilities.require_declaration`` turns the gap into a
validation error for operators who want full coverage.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.atomic_store import save_json
from core.platforms import ALLOWED_OS_VALUES
from modules.consequence import CLASSES as CONSEQUENCE_CLASSES

SCHEMA_CAPABILITY = "capability-proof/v1"
SCHEMA_MATRIX = "capability-matrix/v1"

CAPABILITY_ID_RE = re.compile(r"\A[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*\Z")
DEPENDENCY_RE = re.compile(r"\A([a-z]+):([^:\s]+)\Z")

PERMISSIONS: frozenset[str] = frozenset(
    {
        "network_egress",
        "dns_queries",
        "http_client",
        "raw_socket",
        "local_exec",
        "file_read",
        "file_write",
        "credential_use",
        "privilege_escalation",
        "c2_channel",
        "cloud_api",
        "database_access",
        "smb",
        "ldap",
        "kerberos",
        "active_directory",
        "packet_capture",
    }
)

EVIDENCE_KINDS: frozenset[str] = frozenset(
    {
        "hosts",
        "ports",
        "services",
        "versions",
        "os_fingerprint",
        "subdomains",
        "dns_records",
        "urls",
        "shares",
        "users",
        "groups",
        "acls",
        "certificates",
        "credentials",
        "hashes",
        "tokens",
        "sessions",
        "shell",
        "files",
        "findings",
        "vulnerabilities",
        "screenshots",
        "cloud_assets",
        "network_flows",
        "logs",
    }
)

DEPENDENCY_KINDS: frozenset[str] = frozenset({"binary", "package", "python", "service", "credential", "hardware"})

SCOPE_KEYS: frozenset[str] = frozenset(
    {"requires_target", "touches_network", "destructive", "privileged", "requires_credentials"}
)

_MATRIX_PATH_PARTS: tuple[str, ...] = ("sessions", "capabilities", "matrix.json")
_MAX_FIELD_CHARS = 200


@dataclass(frozen=True)
class Capability:
    """One addon's declared capability proof.

    Attributes:
        addon: Registered command name.
        id: Dotted capability identifier.
        permissions: Required permission tokens.
        platforms: Supported target platforms.
        dependencies: ``kind:name`` requirement tokens.
        evidence: Evidence kinds the tool can produce.
        tests: Repository-relative test paths backing the claim.
        scope: Scope restriction flags.
        source: Addon file the proof was read from.
        category: Addon palette category.
        module_type: Addon module type, empty when undeclared.
        description: One-line addon description.
        consequence_class: Optional consequence taxonomy class.
    """

    addon: str
    id: str
    permissions: tuple[str, ...] = ()
    platforms: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    scope: Mapping[str, Any] = field(default_factory=dict)
    source: str = ""
    category: str = ""
    module_type: str = ""
    description: str = ""
    consequence_class: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view."""
        return {
            "schema": SCHEMA_CAPABILITY,
            "addon": self.addon,
            "id": self.id,
            "permissions": list(self.permissions),
            "platforms": list(self.platforms),
            "dependencies": list(self.dependencies),
            "evidence": list(self.evidence),
            "tests": list(self.tests),
            "scope": dict(self.scope),
            "source": self.source,
            "category": self.category,
            "module_type": self.module_type,
            "description": self.description,
            "consequence_class": self.consequence_class,
        }


def capabilities_config() -> dict[str, Any]:
    """Return the resolved capability-proof settings.

    Returns:
        Mapping with ``enabled``, ``require_declaration``, ``matrix_path``,
        ``extra_permissions`` and ``extra_evidence``.
    """
    try:
        from modules import orchestrator_config
    except ImportError:
        return {
            "enabled": True,
            "require_declaration": False,
            "matrix_path": "",
            "extra_permissions": [],
            "extra_evidence": [],
        }
    return orchestrator_config.capabilities_config()


def matrix_path() -> Path:
    """Return the destination of the generated capability matrix."""
    configured = str(capabilities_config().get("matrix_path", "") or "").strip()
    from modules.external_assets import REPO_ROOT

    if configured:
        path = Path(configured).expanduser()
        return path if path.is_absolute() else REPO_ROOT / path
    return REPO_ROOT.joinpath(*_MATRIX_PATH_PARTS)


def _known_permissions() -> frozenset[str]:
    return PERMISSIONS | frozenset(str(item) for item in capabilities_config().get("extra_permissions", []) or [])


def _known_evidence() -> frozenset[str]:
    return EVIDENCE_KINDS | frozenset(str(item) for item in capabilities_config().get("extra_evidence", []) or [])


def _addon_paths(dirs: Sequence[Path] | None = None) -> list[Path]:
    """Return addon YAML files in load order, integrity-checked."""
    if dirs is None:
        from modules.external_assets import addon_dirs as _dirs

        dirs = _dirs()
    try:
        from modules.external_assets import checksum_policy, integrity_ok
    except ImportError:
        checksum_policy = None
    policy = checksum_policy() if checksum_policy is not None else {}
    paths: list[Path] = []
    seen: set[str] = set()
    for directory in dirs:
        try:
            candidates = sorted(Path(directory).glob("*.yaml"))
        except OSError:
            continue
        for path in candidates:
            if policy and not integrity_ok(path, policy):
                continue
            key = path.name
            if key in seen:
                continue
            seen.add(key)
            paths.append(path)
    return paths


def _read_addon(path: Path) -> dict[str, Any]:
    try:
        import yaml
    except ImportError:
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _coerce_capability(addon: str, data: Mapping[str, Any], source: str) -> Capability | None:
    raw = data.get("capability")
    if not isinstance(raw, Mapping):
        return None
    scope_raw = raw.get("scope")
    scope = dict(scope_raw) if isinstance(scope_raw, Mapping) else {}
    platforms = _string_list(raw.get("platforms"))
    if not platforms:
        addon_os = str(data.get("os", "") or "").strip().lower()
        platforms = [addon_os] if addon_os in ALLOWED_OS_VALUES else []
    return Capability(
        addon=addon,
        id=str(raw.get("id", "") or "").strip(),
        permissions=tuple(_string_list(raw.get("permissions"))),
        platforms=tuple(platforms),
        dependencies=tuple(_string_list(raw.get("dependencies"))),
        evidence=tuple(_string_list(raw.get("evidence"))),
        tests=tuple(_string_list(raw.get("tests"))),
        scope=scope,
        source=source,
        category=str(data.get("category", "") or ""),
        module_type=str(data.get("module_type", "") or ""),
        description=str(data.get("description", "") or "").strip().splitlines()[0][:_MAX_FIELD_CHARS]
        if str(data.get("description", "") or "").strip()
        else "",
        consequence_class=str(raw.get("consequence_class", "") or "").strip().lower(),
    )


def _repo_root() -> Path:
    from modules.external_assets import REPO_ROOT

    return REPO_ROOT


def _test_path_errors(test_path: str) -> list[str]:
    root = _repo_root()
    candidate = (root / test_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return [f"test path escapes the repository: {test_path}"]
    if not candidate.is_file():
        return [f"test path does not exist: {test_path}"]
    return []


def validate_capability(capability: Capability) -> list[str]:
    """Return every schema error for one declared capability proof.

    Args:
        capability: Parsed proof.

    Returns:
        Human-readable errors; empty when the proof is valid.
    """
    errors: list[str] = []
    label = f"{capability.addon}: capability"
    if not capability.id:
        errors.append(f"{label} id is required")
    elif not CAPABILITY_ID_RE.match(capability.id):
        errors.append(f"{label} id {capability.id!r} must be dotted lower-case tokens")
    unknown_permissions = sorted(set(capability.permissions) - _known_permissions())
    if unknown_permissions:
        errors.append(f"{label} unknown permissions: {', '.join(unknown_permissions)}")
    unknown_platforms = sorted(set(capability.platforms) - ALLOWED_OS_VALUES)
    if unknown_platforms:
        errors.append(f"{label} unknown platforms: {', '.join(unknown_platforms)}")
    for dependency in capability.dependencies:
        match = DEPENDENCY_RE.match(dependency)
        if not match or match.group(1) not in DEPENDENCY_KINDS:
            errors.append(
                f"{label} dependency {dependency!r} must be kind:name with kind in {sorted(DEPENDENCY_KINDS)}"
            )
    unknown_evidence = sorted(set(capability.evidence) - _known_evidence())
    if unknown_evidence:
        errors.append(f"{label} unknown evidence kinds: {', '.join(unknown_evidence)}")
    if capability.consequence_class and capability.consequence_class not in CONSEQUENCE_CLASSES:
        errors.append(
            f"{label} unknown consequence_class {capability.consequence_class!r}; "
            f"expected one of {', '.join(CONSEQUENCE_CLASSES)}"
        )
    unknown_scope = sorted(set(capability.scope) - SCOPE_KEYS)
    if unknown_scope:
        errors.append(f"{label} unknown scope keys: {', '.join(unknown_scope)}")
    for key, value in capability.scope.items():
        if not isinstance(value, bool):
            errors.append(f"{label} scope.{key} must be a boolean")
    for test_path in capability.tests:
        errors.extend(f"{label} {error}" for error in _test_path_errors(test_path))
    return errors


def load_capabilities(dirs: Sequence[Path] | None = None) -> tuple[list[Capability], list[dict[str, str]]]:
    """Load every declared capability proof from the addon catalogue.

    Args:
        dirs: Addon directories override; the configured search path
            when omitted.

    Returns:
        ``(capabilities, problems)`` where problems carry ``addon``,
        ``source`` and ``error`` keys.
    """
    entries: list[Capability] = []
    problems: list[dict[str, str]] = []
    for path in _addon_paths(dirs):
        data = _read_addon(path)
        if not data:
            continue
        addon = str(data.get("name") or path.stem).strip()
        capability = _coerce_capability(addon, data, str(path))
        if capability is None:
            continue
        for error in validate_capability(capability):
            problems.append({"addon": addon, "source": str(path), "error": error})
        entries.append(capability)
    counts: dict[str, int] = {}
    for capability in entries:
        counts[capability.id] = counts.get(capability.id, 0) + 1
    for capability_id, count in sorted(counts.items()):
        if capability_id and count > 1:
            problems.append(
                {
                    "addon": "",
                    "source": "",
                    "error": f"capability id {capability_id!r} is declared by {count} addons",
                }
            )
    return entries, problems


def build_matrix(dirs: Sequence[Path] | None = None) -> dict[str, Any]:
    """Generate the capability matrix from declared proofs.

    Args:
        dirs: Addon directories override.

    Returns:
        ``capability-matrix/v1`` document with every proof, problems and
        coverage counters.
    """
    settings = capabilities_config()
    if not settings.get("enabled", True):
        return {"schema": SCHEMA_MATRIX, "enabled": False, "capabilities": [], "problems": []}
    paths = _addon_paths(dirs)
    entries, problems = load_capabilities(dirs)
    declared_addons = {entry.addon for entry in entries}
    missing: list[str] = []
    for path in paths:
        data = _read_addon(path)
        addon = str(data.get("name") or path.stem).strip()
        if addon and addon not in declared_addons:
            missing.append(addon)
    if settings.get("require_declaration", False):
        for addon in missing:
            problems.append({"addon": addon, "source": "", "error": "addon has no capability proof"})
    permissions = sorted({item for entry in entries for item in entry.permissions})
    evidence = sorted({item for entry in entries for item in entry.evidence})
    return {
        "schema": SCHEMA_MATRIX,
        "enabled": True,
        "generated": time.time(),
        "addons_scanned": len(paths),
        "declared": len(entries),
        "missing": sorted(missing),
        "permissions": permissions,
        "evidence": evidence,
        "capabilities": [entry.to_dict() for entry in entries],
        "problems": problems,
    }


def validate(dirs: Sequence[Path] | None = None) -> dict[str, Any]:
    """Validate every declared proof plus the declaration-coverage policy.

    Args:
        dirs: Addon directories override.

    Returns:
        Mapping with ``ok``, ``errors`` and the coverage counters.
    """
    matrix = build_matrix(dirs)
    errors = [problem["error"] for problem in matrix.get("problems", [])]
    return {
        "ok": not errors,
        "errors": errors,
        "addons_scanned": matrix.get("addons_scanned", 0),
        "declared": matrix.get("declared", 0),
        "missing": matrix.get("missing", []),
    }


def discover(
    matrix: Mapping[str, Any],
    permission: str = "",
    platform: str = "",
    evidence: str = "",
    scope: str = "",
    consequence_class: str = "",
) -> list[dict[str, Any]]:
    """Return the capabilities matching every given constraint.

    Args:
        matrix: Generated matrix document.
        permission: Required permission token.
        platform: Required platform.
        evidence: Required evidence kind.
        scope: Required scope flag that must be true (``destructive``,
            ``touches_network``, ...).
        consequence_class: Required consequence taxonomy class.

    Returns:
        Matching capability mappings in declaration order.
    """
    out: list[dict[str, Any]] = []
    for entry in matrix.get("capabilities", []) or []:
        if permission and permission not in (entry.get("permissions") or []):
            continue
        if platform and platform not in (entry.get("platforms") or []):
            continue
        if evidence and evidence not in (entry.get("evidence") or []):
            continue
        if scope and not (entry.get("scope") or {}).get(scope):
            continue
        if consequence_class and str(entry.get("consequence_class", "")) != str(consequence_class):
            continue
        out.append(dict(entry))
    return out


def export_matrix(path: Path | None = None, dirs: Sequence[Path] | None = None) -> Path:
    """Generate and persist the capability matrix atomically.

    Args:
        path: Destination override; the configured path when omitted.
        dirs: Addon directories override.

    Returns:
        The written path.
    """
    destination = Path(path) if path is not None else matrix_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    save_json(destination, build_matrix(dirs))
    return destination


def render_matrix_line(entry: Mapping[str, Any]) -> str:
    """Render one capability as a compact operator line."""
    scope = entry.get("scope") or {}
    flags = ",".join(sorted(key for key, value in scope.items() if value is True)) or "-"
    return (
        f"{entry.get('addon', '')}: {entry.get('id', '')} "
        f"[{', '.join(entry.get('platforms') or [])}] "
        f"perm={','.join(entry.get('permissions') or []) or '-'} "
        f"evidence={','.join(entry.get('evidence') or []) or '-'} scope={flags}"
    )


__all__ = [
    "CAPABILITY_ID_RE",
    "CONSEQUENCE_CLASSES",
    "DEPENDENCY_KINDS",
    "EVIDENCE_KINDS",
    "PERMISSIONS",
    "SCOPE_KEYS",
    "SCHEMA_CAPABILITY",
    "SCHEMA_MATRIX",
    "Capability",
    "build_matrix",
    "capabilities_config",
    "discover",
    "export_matrix",
    "load_capabilities",
    "matrix_path",
    "render_matrix_line",
    "validate",
    "validate_capability",
]
