#!/usr/bin/env python3
"""
modules/world_model.py
=======================
Unified engagement world model for LazyOwn autonomous operations.

Tracks the state of every discovered host through a formal state machine,
aggregates credentials and vulnerabilities, derives the current engagement
phase, and produces a compact context string for LLM consumption.

Design principles
-----------------
- Single Responsibility : each class owns exactly one domain concept
- Open/Closed           : new host states or finding types via extension only
- Dependency Inversion  : depends on Finding abstraction, not ObsParser directly
- Thread-safe           : RLock guards all mutations; safe for Flask + MCP threads
- Persistent            : auto-saves to sessions/world_model.json on every mutation

Usage
-----
    from modules.world_model import WorldModel, HostState

    wm = WorldModel()
    wm.add_host("10.10.11.78")
    wm.advance_host(  "10.10.11.78", HostState.SCANNED)
    wm.add_service(   "10.10.11.78", port=80, name="http", version="Apache 2.4.49")
    wm.add_credential("administrator:P@ssw0rd!", host="10.10.11.78")

    print(wm.get_phase().value)       # -> "exploitation"
    print(wm.to_context_string())     # compact summary for LLM prompt

    # Called automatically after ObsParser runs:
    wm.update_from_findings(obs.findings)
"""

from __future__ import annotations

import base64
import copy
import functools
import json
import logging
import os
import secrets
import shutil
import threading
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

log = logging.getLogger("world_model")

_BASE_DIR = Path(__file__).parent.parent
_SESSIONS_DIR = _BASE_DIR / "sessions"
_DEFAULT_PATH = _SESSIONS_DIR / "world_model.json"

WORLD_MODEL_PATH = _DEFAULT_PATH
ENCRYPTED_SUFFIX: str = ".encrypted"
_FERNET_TOKEN_PREFIX: str = "gAAAAA"
_MAX_TOKEN_WRAP_DEPTH: int = 3
_DECRYPT_WARNED: set[str] = set()
_UNREADABLE_WARNED: set[str] = set()
_UNREADABLE_ARCHIVED: set[str] = set()
_SALT_RELATIVE: str = ".auto_crypto_salt"
_RESTRICTED_FILE_MODE: int = 0o600

PASSTHROUGH_KEYS: tuple[str, ...] = (
    "completed_phases",
    "phase",
    "current_phase",
    "notes",
    "gyms",
    "target",
    "phase_updated_at",
    "bloodhound",
    "osint",
)


def _derive_crypto_key(password: str, salt: bytes, iterations: int | None = None) -> bytes:
    """Derive a Fernet key from a password and salt (PBKDF2HMAC/SHA256).

    Args:
        password: Key material password.
        salt: Persisted PBKDF2 salt.
        iterations: KDF iteration count; defaults to the shared hardening
            constant from ``core.crypto``.

    Returns:
        Base64-encoded Fernet key bytes.
    """
    from core.crypto import _PBKDF2_ITERATIONS

    resolved_iterations = int(iterations or _PBKDF2_ITERATIONS)
    return _derive_cached_key(password, bytes(salt), resolved_iterations)


@functools.lru_cache(maxsize=32)
def _derive_cached_key(password: str, salt: bytes, iterations: int) -> bytes:
    """Return the cached PBKDF2-derived Fernet key for one parameter set."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return base64.urlsafe_b64encode(kdf.derive(password.encode()))


def _machine_password() -> str | None:
    """Return a device-bound secret used as at-rest key material of last resort.

    Delegates to :func:`core.crypto.machine_secret`, which creates/reads the
    random ``sessions/.state_secret`` (mode 0o600) and refuses a file with
    unsafe permissions. The secret is never derived from a predictable value,
    and the on-disk format is shared with the auto-crypto engine so either
    writer's output stays decryptable by the other.

    Returns:
        Hex-encoded secret string, or None when the secret file cannot be
        created, read, or has the wrong mode.
    """
    from core.crypto import machine_secret

    return machine_secret(_SESSIONS_DIR)


def _master_password() -> str | None:
    """Return the shared master password for state-at-rest protection.

    Delegates to :func:`core.crypto.resolve_master_password`, which resolves
    ``LAZYOWN_MASTER_PASSWORD`` env, then the device-bound
    ``sessions/.state_secret`` secret, then the OS keyring, then ``None``. The predictable
    ``lazyown:<operator>`` scheme has been removed from write resolution and
    survives only as a READ-only fallback (see :func:`_legacy_master_password`).
    This order is identical to the auto-crypto engine, so either writer's output
    stays decryptable by the other.

    Returns None only when no credential source is available, which means
    ``write_state_dict`` must refuse to persist sensitive state.
    """
    from core.crypto import machine_secret, resolve_master_password

    stable = machine_secret(str(_SESSIONS_DIR))
    if stable:
        return stable
    return resolve_master_password(str(_SESSIONS_DIR))


def _legacy_master_password() -> str | None:
    """Return the deprecated ``lazyown:<operator>`` key for READ compatibility.

    Returns:
        ``"lazyown:<operator>"`` for the authenticated CLI operator, used only
        to decrypt state written by the removed predictable scheme, else None.
    """
    from core.crypto import legacy_master_password

    try:
        from modules.cli_auth import get_current_operator

        return legacy_master_password(get_current_operator())
    except Exception:
        return None


def _load_or_create_salt(salt_path: Path) -> bytes:
    """Read a persisted 16-byte salt or create one with restricted mode.

    Mirrors ``cli.auto_crypto.AutoCryptoEngine._load_or_create_salt`` so
    both writers derive keys from the same material. An ephemeral salt that
    never reaches disk would seal state under an unrecoverable key, so
    persistence failures raise instead of degrading silently.

    Args:
        salt_path: Destination of the salt bytes.

    Returns:
        Salt bytes (at least 16 bytes).

    Raises:
        OSError: When the salt cannot be durably read or created.
    """
    salt_path = Path(salt_path)
    try:
        raw = salt_path.read_bytes()
        if len(raw) >= 16:
            return raw[:16]
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise OSError(f"world_model: cannot read salt: {exc}") from exc
    salt = secrets.token_bytes(16)
    try:
        salt_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(salt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _RESTRICTED_FILE_MODE)
        try:
            os.write(fd, salt)
        finally:
            os.close(fd)
        return salt
    except FileExistsError:
        try:
            raw = salt_path.read_bytes()
            if len(raw) >= 16:
                return raw[:16]
        except OSError as exc:
            raise OSError(f"world_model: cannot re-read salt: {exc}") from exc
        return salt
    except OSError as exc:
        raise OSError(f"world_model: cannot write salt: {exc}") from exc


def _encrypt_payload(payload: bytes, password: str, salt: bytes) -> str:
    """Encrypt one JSON payload with Fernet under a PBKDF2-derived key.

    Args:
        payload: Serialized document bytes.
        password: Key material password.
        salt: PBKDF2 salt.

    Returns:
        A Fernet token string.

    Raises:
        Exception: when Fernet encryption fails.
    """
    from cryptography.fernet import Fernet

    cipher = Fernet(_derive_crypto_key(password, salt))
    return cipher.encrypt(payload).decode("ascii")


def _decrypt_payload_text(text: str, password: str, salt: bytes, passwords: list[str] | None = None) -> dict | None:
    """Decrypt one Fernet token and parse the JSON document inside.

    Nested tokens are unwrapped up to ``_MAX_TOKEN_WRAP_DEPTH`` levels so
    documents re-encrypted in place by an external engine (auto-crypto)
    remain transparently readable. Every candidate password is tried, so a
    token re-encrypted under a new key still reveals the old-key payload.

    Args:
        text: Fernet token string.
        password: Preferred key material password.
        salt: PBKDF2 salt.
        passwords: Alternate candidates for nested tokens.

    Returns:
        The decoded document, or ``None`` on any failure.
    """
    keys: list[str] = [password]
    for candidate in passwords or []:
        if candidate and candidate not in keys:
            keys.append(candidate)
    current = text
    for _ in range(_MAX_TOKEN_WRAP_DEPTH):
        decrypted = None
        for key in keys:
            try:
                from cryptography.fernet import Fernet, InvalidToken

                from core.crypto import PBKDF2_LEGACY_ITERATIONS

                cipher = Fernet(_derive_crypto_key(key, salt))
                try:
                    decrypted = cipher.decrypt(current.encode("ascii"))
                except InvalidToken:
                    legacy = Fernet(_derive_crypto_key(key, salt, PBKDF2_LEGACY_ITERATIONS))
                    decrypted = legacy.decrypt(current.encode("ascii"))
                break
            except Exception:
                continue
        if decrypted is None:
            if current not in _DECRYPT_WARNED:
                _DECRYPT_WARNED.add(current)
                log.warning(
                    "world_model: state sealed under a different secret; preserving the sealed file",
                )
            else:
                log.debug("world_model: failed to decrypt state with every candidate")
            return None
        try:
            parsed = json.loads(decrypted.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            candidate_text = decrypted.decode("utf-8", errors="replace")
            if candidate_text.startswith(_FERNET_TOKEN_PREFIX):
                current = candidate_text
                continue
            log.warning("world_model: decrypted payload is neither JSON nor a nested token")
            return None
        return parsed if isinstance(parsed, dict) else None
    log.warning("world_model: exceeded nested token depth")
    return None


def _read_encrypted_dict(path: Path) -> dict | None:
    """Decrypt an at-rest encrypted state document as ``read_state_dict``.

    The plain file containing a Fernet token takes priority, while the
    sibling with ``ENCRYPTED_SUFFIX`` is honoured for files written by the
    auto-crypto engine. Failure returns an empty dict.

    Args:
        path: Base path (without ``ENCRYPTED_SUFFIX`` generally).

    Returns:
        The decoded document dict, or ``None`` when no key authenticates it.
    """
    from core.crypto import candidate_master_passwords

    candidates = candidate_master_passwords(_SESSIONS_DIR)
    if not candidates:
        log.warning("world_model: %s encrypted but no key material available", path)
        return None
    try:
        salt = _load_or_create_salt(path.parent / _SALT_RELATIVE)
    except OSError as exc:
        log.warning("world_model: %s", exc)
        return None
    if not salt:
        log.warning("world_model: no salt available to decrypt state %s", path)
        return None
    for attempt, candidate_password in enumerate(candidates):
        for candidate in (path, Path(str(path) + ENCRYPTED_SUFFIX)):
            try:
                if not candidate.is_file():
                    continue
                document = _decrypt_payload_text(
                    candidate.read_text(encoding="ascii", errors="strict"),
                    candidate_password,
                    salt,
                    candidates,
                )
                if document is not None:
                    if attempt > 0:
                        log.warning(
                            "world_model: %s was sealed under an alternate at-rest key; "
                            "it will migrate to the current key on next save.",
                            candidate,
                        )
                    return document
            except Exception:
                continue
    return None


def _archive_unreadable(path: Path) -> Path | None:
    """Copy an undecryptable state file aside so a later save cannot destroy it."""
    source = path if path.is_file() else Path(str(path) + ENCRYPTED_SUFFIX)
    key = str(source)
    if key in _UNREADABLE_ARCHIVED or not source.is_file():
        return None
    _UNREADABLE_ARCHIVED.add(key)
    archive_dir = path.parent / "archive"
    try:
        archive_dir.mkdir(parents=True, exist_ok=True)
        target = archive_dir / f"{source.name}.unreadable.{datetime.now().strftime('%Y%m%dT%H%M%S')}"
        shutil.copy2(source, target)
        os.chmod(target, _RESTRICTED_FILE_MODE)
        log.warning("world_model: preserved undecryptable state at %s", target)
        return target
    except OSError as exc:
        log.warning("world_model: could not archive undecryptable state %s: %s", source, exc)
        return None


def read_state_dict_status(path: str | Path) -> tuple[dict, bool]:
    """Read state and report whether the on-disk document was authenticated."""
    plain = Path(path)
    if plain.exists():
        try:
            return json.loads(plain.read_text(encoding="utf-8")), True
        except Exception:
            document = _read_encrypted_dict(plain)
            if document is not None:
                return document, True
            _archive_unreadable(plain)
            if str(plain) not in _UNREADABLE_WARNED:
                _UNREADABLE_WARNED.add(str(plain))
                log.warning(
                    "world_model.read_state_dict: unreadable state %s; refusing to overwrite it",
                    plain,
                )
            return {}, False
    encrypted = Path(str(plain) + ENCRYPTED_SUFFIX)
    if encrypted.is_file():
        document = _read_encrypted_dict(plain)
        if document is not None:
            return document, True
        _archive_unreadable(plain)
        return {}, False
    return {}, True


def read_state_dict(path: str | Path) -> dict:
    """Read a world-model state dict, transparently decrypting at rest.

    Priority:
        1. Plain ``world_model.json`` (legacy clear-text JSON).
        2. Plain ``world_model.json`` holding a Fernet token.
        3. ``world_model.json.encrypted`` written by the auto-crypto engine.

    An undecryptable document is archived under ``sessions/archive/`` and the
    caller receives an empty dict; the original file is never overwritten by a
    later start-empty save.

    Args:
        path: Path to the plain state file.

    Returns:
        The decoded JSON document as a dict.
    """
    return read_state_dict_status(path)[0]


def write_state_dict(path: str | Path, data: dict) -> bool:
    """Atomically write a world-model state dict encrypted at rest.

    Every write is Fernet-encrypted (PBKDF2/SHA256 over master password
    material and the persisted ``.auto_crypto_salt``). Key resolution
    mirrors ``_master_password``: env password, CLI operator, device
    secret. When no key material is available the write fails closed so
    sensitive findings are never persisted in clear text.

    Args:
        path: Destination plain state file path.
        data: State document to serialise.

    Returns:
        True when the encrypted write succeeded, False otherwise.
    """
    plain = Path(path)
    password = _master_password()
    tmp = plain.with_suffix(".json.tmp")
    try:
        if plain.is_file():
            try:
                shutil.copy2(plain, plain.with_name(plain.name + ".bak"))
            except OSError:
                pass
        if not password:
            log.warning("world_model.write_state_dict: refusing clear-text persist of sensitive state at %s", plain)
            return False
        payload = json.dumps(data, indent=2).encode("utf-8")
        token = _encrypt_payload(payload, password, _load_or_create_salt(plain.parent / _SALT_RELATIVE))
        plain.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(token, encoding="ascii")
        os.chmod(tmp, _RESTRICTED_FILE_MODE)
        tmp.replace(plain)
        os.chmod(plain, _RESTRICTED_FILE_MODE)
        return True
    except Exception as exc:
        log.warning("world_model.write_state_dict: %s", exc)
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return False


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


class HostState(StrEnum):
    """Ordered engagement states for a single host."""

    UNSCANNED = "unscanned"
    SCANNED = "scanned"  # nmap completed
    ENUMERATED = "enumerated"  # services enumerated (gobuster, smb, ldap…)
    EXPLOITED = "exploited"  # initial foothold obtained
    OWNED = "owned"  # privilege escalation successful

    def rank(self) -> int:
        return list(HostState).index(self)

    def can_advance_to(self, next_state: HostState) -> bool:
        return next_state.rank() == self.rank() + 1


class EngagementPhase(StrEnum):
    """Derived from the aggregate host state across all targets."""

    RECON = "recon"
    SCANNING = "scanning"
    ENUMERATION = "enumeration"
    EXPLOITATION = "exploitation"
    POST_EXPLOITATION = "post_exploitation"
    COMPLETE = "complete"


@dataclass
class ServiceInfo:
    port: int
    protocol: str = "tcp"
    name: str = ""
    version: str = ""
    state: str = "open"


@dataclass
class CredentialEntry:
    value: str  # "user:pass" or hash
    host: str = ""
    service: str = ""
    confirmed: bool = False
    found_at: str = field(default_factory=lambda: datetime.now().isoformat())


@dataclass
class VulnerabilityEntry:
    description: str
    host: str = ""
    cve: str = ""
    severity: str = "UNKNOWN"
    found_at: str = field(default_factory=lambda: datetime.now().isoformat())


@dataclass
class EmailEntry:
    address: str
    host: str = ""
    context: str = ""
    found_at: str = field(default_factory=lambda: datetime.now().isoformat())


@dataclass
class DomainEntry:
    domain: str
    host: str = ""
    context: str = ""
    found_at: str = field(default_factory=lambda: datetime.now().isoformat())


@dataclass
class NetworkRelation:
    """A directed, typed relationship between two network nodes.

    Node naming convention:
        host:<ip>          — a discovered host
        user:<username>    — a user account
        service:<name>     — a running service (e.g. service:smb)
        cred:<hash>        — a captured credential (first 12 chars)
    """

    source: str
    target: str
    relation: str  # e.g. has_session, runs_service, shares_cred_with
    weight: float = 1.0
    attributes: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Network graph (Graph-based reasoning layer)
# ---------------------------------------------------------------------------


class NetworkGraph:
    """
    Lightweight directed graph for network topology and lateral movement reasoning.

    Tracks typed relationships between hosts, users, services, and credentials
    and exposes degree-centrality analysis to identify pivot points without
    requiring an external graph library.

    Design
    ------
    - Single Responsibility : graph structure + centrality only; no I/O
    - Open/Closed           : new relation types added as data, not code
    - Thread-safe           : caller (WorldModel) holds its own RLock

    Centrality algorithm
    --------------------
    Normalized degree centrality:
        C(v) = (in_degree(v) + out_degree(v)) / (2 * (N - 1))

    A node with high centrality is reachable by and can reach many others —
    an ideal pivot candidate for lateral movement.
    """

    def __init__(self) -> None:
        # adjacency[source][target] = [NetworkRelation, ...]
        self._adjacency: dict[str, dict[str, list[NetworkRelation]]] = {}
        self._nodes: set = set()

    # ── Mutations ─────────────────────────────────────────────────────────────

    def add_relation(self, relation: NetworkRelation) -> None:
        """Add a directed edge. Duplicate edges accumulate (multi-graph)."""
        self._nodes.add(relation.source)
        self._nodes.add(relation.target)
        self._adjacency.setdefault(relation.source, {}).setdefault(relation.target, []).append(relation)

    # ── Queries ───────────────────────────────────────────────────────────────

    def neighbors(self, node: str) -> list[str]:
        """Return nodes reachable from *node* in one outbound hop."""
        return list(self._adjacency.get(node, {}).keys())

    def in_degree(self, node: str) -> int:
        """Count edges pointing INTO *node*."""
        return sum(1 for targets in self._adjacency.values() if node in targets)

    def out_degree(self, node: str) -> int:
        """Count edges leaving *node*."""
        return len(self._adjacency.get(node, {}))

    def degree_centrality(self) -> list[tuple]:
        """
        Return (node, centrality_score) pairs sorted descending by score.
        Score is normalized to [0.0, 1.0] over all discovered nodes.
        """
        n = len(self._nodes)
        if n <= 1:
            return [(node, 0.0) for node in self._nodes]
        denominator = 2.0 * (n - 1)
        scores: dict[str, float] = {}
        for node in self._nodes:
            total = self.in_degree(node) + self.out_degree(node)
            scores[node] = round(total / denominator, 4)
        return sorted(scores.items(), key=lambda kv: -kv[1])

    def pivot_candidates(self, top_k: int = 5) -> list[dict]:
        """
        Return the *top_k* highest-centrality nodes as pivot candidates.
        The returned list is suitable for injection into an LLM prompt as
        strategic network context.
        """
        centrality = dict(self.degree_centrality())
        candidates: list[dict] = []
        for node, score in sorted(centrality.items(), key=lambda kv: -kv[1])[:top_k]:
            candidates.append(
                {
                    "node": node,
                    "centrality": score,
                    "out_degree": self.out_degree(node),
                    "in_degree": self.in_degree(node),
                    "neighbors": self.neighbors(node)[:8],
                }
            )
        return candidates

    # ── Serialization ─────────────────────────────────────────────────────────

    def to_dict(self) -> dict:
        relations: list[dict] = []
        for _src, targets in self._adjacency.items():
            for _tgt, rels in targets.items():
                for r in rels:
                    relations.append(
                        {
                            "source": r.source,
                            "target": r.target,
                            "relation": r.relation,
                            "weight": r.weight,
                            "attributes": r.attributes,
                        }
                    )
        return {"nodes": list(self._nodes), "relations": relations}

    @classmethod
    def from_dict(cls, data: dict) -> NetworkGraph:
        g = cls()
        for r in data.get("relations", []):
            g.add_relation(
                NetworkRelation(
                    source=r["source"],
                    target=r["target"],
                    relation=r["relation"],
                    weight=r.get("weight", 1.0),
                    attributes=r.get("attributes", {}),
                )
            )
        return g


@dataclass
class HostEntry:
    ip: str
    state: HostState = HostState.UNSCANNED
    os_hint: str = ""
    services: dict[int, ServiceInfo] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    cloud_metadata: dict[str, str] = field(default_factory=dict)
    last_updated: str = field(default_factory=lambda: datetime.now().isoformat())

    def add_service(self, svc: ServiceInfo) -> None:
        self.services[svc.port] = svc
        self.last_updated = datetime.now().isoformat()

    def advance(self, new_state: HostState) -> bool:
        """Advance state only if new_state is the next valid step. Returns True if changed."""
        if new_state.rank() > self.state.rank():
            self.state = new_state
            self.last_updated = datetime.now().isoformat()
            return True
        return False

    def to_dict(self) -> dict:
        return {
            "ip": self.ip,
            "state": self.state.value,
            "os_hint": self.os_hint,
            "services": {str(p): vars(s) for p, s in self.services.items()},
            "notes": self.notes,
            "cloud_metadata": self.cloud_metadata,
            "last_updated": self.last_updated,
        }

    @classmethod
    def from_dict(cls, d: dict) -> HostEntry:
        raw_state = str(d.get("state", "")).strip().lower()
        if raw_state not in {item.value for item in HostState}:
            raw_state = HostState.UNSCANNED.value
        h = cls(
            ip=d["ip"],
            state=HostState(raw_state),
            os_hint=d.get("os_hint", ""),
            notes=d.get("notes", []),
            cloud_metadata=d.get("cloud_metadata", {}),
            last_updated=d.get("last_updated", ""),
        )
        service_fields = {f.name for f in dataclass_fields(ServiceInfo)}
        for port_str, svc in d.get("services", {}).items():
            h.services[int(port_str)] = ServiceInfo(**{k: v for k, v in svc.items() if k in service_fields})
        return h


# ---------------------------------------------------------------------------
# Phase derivation
# ---------------------------------------------------------------------------


class _PhaseDeriver:
    """
    Derives the current EngagementPhase from the aggregate host states.
    Keeps the derivation logic isolated so it can be swapped or extended.
    """

    _STATE_TO_PHASE: dict[str, EngagementPhase] = {
        HostState.UNSCANNED.value: EngagementPhase.RECON,
        HostState.SCANNED.value: EngagementPhase.SCANNING,
        HostState.ENUMERATED.value: EngagementPhase.ENUMERATION,
        HostState.EXPLOITED.value: EngagementPhase.EXPLOITATION,
        HostState.OWNED.value: EngagementPhase.POST_EXPLOITATION,
    }

    def derive(self, hosts: dict[str, HostEntry]) -> EngagementPhase:
        if not hosts:
            return EngagementPhase.RECON
        if all(h.state == HostState.OWNED for h in hosts.values()):
            return EngagementPhase.COMPLETE
        max_state = max(hosts.values(), key=lambda h: h.state.rank()).state
        return self._STATE_TO_PHASE.get(max_state.value, EngagementPhase.RECON)


# ---------------------------------------------------------------------------
# MITRE tactic → phase mapping
# ---------------------------------------------------------------------------

PHASE_TO_MITRE_TACTICS: dict[EngagementPhase, list[str]] = {
    EngagementPhase.RECON: ["TA0043 - Reconnaissance"],
    EngagementPhase.SCANNING: ["TA0007 - Discovery"],
    EngagementPhase.ENUMERATION: ["TA0007 - Discovery", "TA0006 - Credential Access"],
    EngagementPhase.EXPLOITATION: ["TA0001 - Initial Access", "TA0002 - Execution"],
    EngagementPhase.POST_EXPLOITATION: [
        "TA0004 - Privilege Escalation",
        "TA0008 - Lateral Movement",
        "TA0010 - Exfiltration",
        "TA0003 - Persistence",
    ],
    EngagementPhase.COMPLETE: ["TA0040 - Impact", "TA0003 - Persistence", "TA0010 - Exfiltration"],
}

# Phase → MCP tool names that are most relevant
PHASE_TO_TOOLS: dict[EngagementPhase, list[str]] = {
    EngagementPhase.RECON: [
        "lazyown_tool_dig_any",
        "lazyown_tool_dig_reverse",
        "lazyown_tool_gobuster_dns",
        "lazyown_tool_dnsrecon_axfr",
        "entra_attack",
        "saas_enum",
        "opsec_score",
    ],
    EngagementPhase.SCANNING: [
        "lazyown_tool_enum_smb",
        "lazyown_tool_enum4linux_tool",
        "lazyown_tool_ffuf_tool",
        "lazyown_tool_nikto_host",
        "lazyown_tool_showmount_tool",
        "lazyown_tool_enum_rpcbind",
        "aws_privesc",
        "gcp_privesc",
        "k8s_attack",
        "cross_cloud",
    ],
    EngagementPhase.ENUMERATION: [
        "lazyown_tool_ldapsearch_tool",
        "lazyown_tool_smbclient_list",
        "lazyown_tool_kerbrute_tool_user",
        "lazyown_tool_nxc_ldap",
        "lazyown_tool_gobuster_web",
        "delegation_enum",
        "delegation_attack",
        "kerberoast",
        "dacl_abuse",
        "gpo_abuse",
        "adcs_check",
    ],
    EngagementPhase.EXPLOITATION: [
        "lazyown_tool_evil_winrm_tool",
        "lazyown_tool_hydrardp_tool",
        "lazyown_tool_kerberoasting_tool",
        "lazyown_tool_asrep_roast",
        "lazyown_plugin_generate_reverse_shell",
        "kerberos_ticket",
        "dotnet_payload",
        "staged_delivery",
        "polymorphic",
        "macos_payload",
        "linux_advanced_payload",
    ],
    EngagementPhase.POST_EXPLOITATION: [
        "lazyown_c2_command",
        "lazyown_c2_adversary",
        "lazyown_tool_bloodhound-python",
        "lazyown_tool_crackmapexec_smb",
        "opsec_score",
        "log_tamper",
        "forensic_clean",
        "timestomp",
        "memory_clean",
        "network_opsec",
        "kerberos_ticket",
        "dacl_abuse",
        "gpo_abuse",
    ],
    EngagementPhase.COMPLETE: [
        "opsec_score",
        "log_tamper",
        "forensic_clean",
        "timestomp",
        "memory_clean",
        "network_opsec",
        "sitrep",
        "note",
        "encrypt",
        "report",
    ],
}


# ---------------------------------------------------------------------------
# WorldModel
# ---------------------------------------------------------------------------


class WorldModel:
    """
    Thread-safe, persistent engagement world model.

    Maintains hosts, credentials, vulnerabilities, and the derived phase.
    Persists state to sessions/world_model.json on every mutation.
    """

    def __init__(self, path: str | Path = _DEFAULT_PATH) -> None:

        self._path: Path = Path(path)
        self._lock: threading.RLock = threading.RLock()
        self._hosts: dict[str, HostEntry] = {}
        self._creds: list[CredentialEntry] = []
        self._vulns: list[VulnerabilityEntry] = []
        self._emails: list[EmailEntry] = []
        self._domains: list[DomainEntry] = []
        self._graph: NetworkGraph = NetworkGraph()
        self._deriver: _PhaseDeriver = _PhaseDeriver()
        self._passthrough: dict[str, Any] = {}
        self._load_failed: bool = False
        self._save_blocked_warned: bool = False
        self._load()

    # ── Host management ───────────────────────────────────────────────────────

    def add_host(self, ip: str) -> HostEntry:
        """Register a host key, rejecting non-host slugs before persistence.

        The host map accepts IP literals and dotted hostnames only. A bare
        slug (beacon client id, ``sandbox``, a task id) or a malformed
        numeric quad is logged and returned detached so it is never
        persisted nor pollutes the surface diff.

        Args:
            ip: Candidate host key.

        Returns:
            The stored entry, or a detached entry when the key was rejected.
        """
        key = str(ip or "").strip()
        try:
            from core.host_policy import is_world_host

            valid = is_world_host(key)
        except Exception:
            valid = bool(key)
        if not valid:
            log.warning("WorldModel: rejected invalid host key %r", ip)
            return HostEntry(ip=key)
        with self._lock:
            if key not in self._hosts:
                self._hosts[key] = HostEntry(ip=key)
                log.debug("WorldModel: new host %s", key)
                self._save()
            return self._hosts[key]

    def reset_host(self, ip: str) -> None:
        """Clear a single host's state back to UNSCANNED for a fresh scan. Retains other hosts.

        Args:
            ip: Target host IP address.
        """
        with self._lock:
            self._hosts[ip] = HostEntry(ip=ip)
            self._save()

    def remove_host(self, ip: str) -> bool:
        """Remove one host from the model and persist the change.

        Args:
            ip: Host address to remove.

        Returns:
            True when the host existed and was removed.
        """
        with self._lock:
            if ip not in self._hosts:
                return False
            self._hosts.pop(ip, None)
            self._save()
            return True

    def advance_host(self, ip: str, new_state: HostState) -> bool:
        with self._lock:
            host = self._hosts.get(ip) or self.add_host(ip)
            changed = host.advance(new_state)
            if changed:
                log.info("WorldModel: %s -> %s", ip, new_state.value)
                self._save()
            return changed

    def add_service(self, ip: str, port: int, name: str = "", version: str = "", protocol: str = "tcp") -> None:
        with self._lock:
            host = self._hosts.get(ip) or self.add_host(ip)
            host.add_service(ServiceInfo(port=port, name=name, version=version, protocol=protocol))
            if host.state == HostState.UNSCANNED:
                host.advance(HostState.SCANNED)
            if name:
                self._graph.add_relation(
                    NetworkRelation(
                        source=f"host:{ip}",
                        target=f"service:{name}",
                        relation="runs_service",
                        attributes={"port": str(port), "version": version},
                    )
                )
            self._save()

    def add_note(self, ip: str, note: str) -> None:
        with self._lock:
            host = self._hosts.get(ip) or self.add_host(ip)
            if note not in host.notes:
                host.notes.append(note)
                self._save()

    def set_os_hint(self, ip: str, os_hint: str) -> None:
        """Set the operating system hint for a host.

        Args:
            ip: Target host IP address.
            os_hint: OS name hint (``"linux"``, ``"windows"``, or ``""``).
        """
        with self._lock:
            host = self._hosts.get(ip) or self.add_host(ip)
            if host.os_hint != os_hint:
                host.os_hint = os_hint
                host.last_updated = datetime.now().isoformat()
                self._save()

    def get_host(self, ip: str) -> HostEntry | None:
        """Return a host entry by IP, or None if not found.

        Args:
            ip: Target host IP address.

        Returns:
            :class:`HostEntry` if found, otherwise ``None``.
        """
        with self._lock:
            return self._hosts.get(ip)

    def get_hosts_summary(self) -> dict[str, str]:
        """Return a mapping of IP -> state for all tracked hosts.

        Returns:
            Dict of ``{ip: state_value}`` for every host in the model.
        """
        with self._lock:
            return {ip: h.state.value for ip, h in self._hosts.items()}

    # ── Credential / vulnerability tracking ───────────────────────────────────

    def add_credential(self, value: str, host: str = "", service: str = "") -> None:
        _PLACEHOLDER_TOKENS = ("CHANGE_ME", "CHANGEME", "YOUR_API_KEY_HERE", "YOUR_API_KEY")
        upper_value = value.upper()
        if any(t.upper() in upper_value for t in _PLACEHOLDER_TOKENS):
            return
        with self._lock:
            if not any(c.value == value for c in self._creds):
                self._creds.append(CredentialEntry(value=value, host=host, service=service))
                log.info("WorldModel: credential captured for %s", host or "unknown")
                cred_node = f"cred:{value[:12]}"
                if host:
                    self._graph.add_relation(
                        NetworkRelation(
                            source=f"host:{host}",
                            target=cred_node,
                            relation="exposes_credential",
                            attributes={"service": service},
                        )
                    )
                    # Credential potentially grants access to other hosts
                    for other_ip in self._hosts:
                        if other_ip != host:
                            self._graph.add_relation(
                                NetworkRelation(
                                    source=cred_node,
                                    target=f"host:{other_ip}",
                                    relation="may_authenticate_to",
                                    weight=0.5,
                                )
                            )
                self._save()

    def link_credential_to_success(self, value: str, host: str) -> None:
        """
        Mark a credential as working for a specific host in the graph.
        """
        with self._lock:
            cred_node = f"cred:{value[:12]}"
            host_node = f"host:{host}"
            self._graph.add_relation(
                NetworkRelation(
                    source=cred_node,
                    target=host_node,
                    relation="authenticates_to",
                    weight=1.0,
                )
            )
            # Also find the CredentialEntry and mark as confirmed
            for c in self._creds:
                if c.value == value:
                    c.confirmed = True
            self._save()

    def link_credential_to_failure(self, value: str, host: str) -> None:
        """Mark a credential as rejected by a specific host in the graph.

        Records the negative outcome of an authentication attempt so the
        cred-graph view and reuse ranking can skip credentials already
        proven not to work against a host.

        Args:
            value: The credential value ("user:pass" or hash) that failed.
            host: The host that rejected the credential.

        Returns:
            None.
        """
        with self._lock:
            cred_node = f"cred:{value[:12]}"
            host_node = f"host:{host}"
            self._graph.add_relation(
                NetworkRelation(
                    source=cred_node,
                    target=host_node,
                    relation="rejected_by",
                    weight=0.0,
                )
            )
            for c in self._creds:
                if c.value == value:
                    c.confirmed = False
            self._save()

    def add_vulnerability(self, description: str, host: str = "", cve: str = "", severity: str = "UNKNOWN") -> None:
        with self._lock:
            entry = VulnerabilityEntry(description=description, host=host, cve=cve, severity=severity)
            self._vulns.append(entry)
            self._save()

    def add_email(self, address: str, host: str = "", context: str = "") -> None:
        with self._lock:
            if not any(e.address == address for e in self._emails):
                self._emails.append(EmailEntry(address=address, host=host, context=context))
                self._save()

    def add_domain(self, domain: str, host: str = "", context: str = "") -> None:
        with self._lock:
            if not any(d.domain == domain for d in self._domains):
                self._domains.append(DomainEntry(domain=domain, host=host, context=context))
                if host:
                    existing = self._hosts.get(host)
                    if existing:
                        note = f"domain: {domain}" + (f" ({context})" if context else "")
                        if note not in existing.notes:
                            existing.notes.append(note)
                self._save()

    # ── Finding integration ───────────────────────────────────────────────────

    def update_from_findings(self, findings: list) -> None:
        """
        Integrate a list of Finding objects (from obs_parser.ObsParser).
        Each finding updates the relevant part of the world model.
        """
        for f in findings:
            ftype = getattr(f, "type", "")
            value = getattr(f, "value", "")

            host = getattr(f, "host", "")
            meta = getattr(f, "metadata", {}) or {}
            if not value:
                continue
            try:
                if ftype == "ip":
                    self.add_host(value)
                elif ftype == "credential":
                    self.add_credential(value, host=host)
                elif ftype == "service_version":
                    if host:
                        name, _, version = value.partition(" ")
                        port = meta.get("port", 0)
                        protocol = meta.get("protocol", "tcp")
                        self.add_service(
                            host,
                            port=int(port) if port else 0,
                            name=name.strip(),
                            version=version.strip(),
                            protocol=str(protocol),
                        )
                elif ftype == "cve":
                    self.add_vulnerability(value, host=host, cve=value)
                elif ftype == "hash":
                    self.add_credential(value, host=host, service="hash")
                elif ftype == "path":
                    if host:
                        self.add_note(host, f"path: {value}")
                elif ftype == "username":
                    if host:
                        self.add_note(host, f"user: {value}")
                elif ftype == "domain":
                    if host:
                        self.add_domain(value, host=host)
                    else:
                        self.add_domain(value)
                elif ftype == "email":
                    if host:
                        self.add_email(value, host=host)
                    else:
                        self.add_email(value)
                elif ftype == "error":
                    if host:
                        self.add_note(host, f"error: {value}")
                    else:
                        self.add_note("0.0.0.0", f"global_error: {value}")
                elif ftype == "cloud_role":
                    if host:
                        h = self._hosts.get(host) or self.add_host(host)
                        h.cloud_metadata["iam_role"] = value
                        self._graph.add_relation(
                            NetworkRelation(
                                source=f"host:{host}",
                                target=f"cloud:{value}",
                                relation="has_role",
                            )
                        )
                elif ftype == "k8s_resource":
                    if host:
                        h = self._hosts.get(host) or self.add_host(host)
                        h.cloud_metadata["k8s_resource"] = value
            except Exception as exc:
                log.debug("WorldModel.update_from_findings: %s", exc)

    def consume_policy_facts(self, facts_path: str | Path | None = None, *, require_provenance: bool = False) -> int:
        """Ingest structured facts from FactStore's ``policy_facts.json``.

        Reads hosts, services, credentials, and vulnerabilities discovered by
        the FactStore parser and merges them into the world model. Returns the
        total number of new facts ingested.

        Args:
            facts_path: Path to ``policy_facts.json``. Defaults to
                ``sessions/policy_facts.json``.
            require_provenance: When True, reject the file unless its
                provenance sidecar and every source digest verify against
                the execution ledger.

        Returns:
            Count of newly ingested fact entries.
        """
        if facts_path is None:
            facts_path = _SESSIONS_DIR / "policy_facts.json"
        facts_file = Path(facts_path)
        if not facts_file.exists():
            log.debug("consume_policy_facts: %s not found", facts_file)
            return 0
        if require_provenance:
            try:
                from modules import execution_integrity

                ok, reason = execution_integrity.verify_fact_store(
                    facts_file,
                    sessions_dir=facts_file.parent,
                )
            except Exception as exc:
                ok, reason = False, str(exc)
            if not ok:
                log.warning("consume_policy_facts rejected by provenance guard: %s", reason)
                return 0

        try:
            data = json.loads(facts_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("consume_policy_facts: failed to read %s: %s", facts_file, exc)
            return 0

        try:
            from modules.factsio import canonical_policy_facts

            hosts_cell = canonical_policy_facts(data)
        except ImportError:
            legacy_hosts = data.get("hosts") if isinstance(data, dict) else None
            legacy_hosts = legacy_hosts if isinstance(legacy_hosts, dict) else {}
            hosts_cell = legacy_hosts or {
                key: value for key, value in (data.items() if isinstance(data, dict) else []) if isinstance(value, dict)
            }
        legacy_credentials = data.get("credentials", []) if isinstance(data, dict) else []
        legacy_credentials = legacy_credentials if isinstance(legacy_credentials, list) else []

        ingested = 0
        with self._lock:
            for host_ip, host_data in hosts_cell.items():
                self.add_host(host_ip)

                for svc in host_data.get("services", []):
                    if isinstance(svc, dict):
                        self.add_service(
                            ip=host_ip,
                            port=int(svc.get("port", 0)),
                            name=str(svc.get("service", "") or svc.get("name", "")),
                            version=str(svc.get("version", "")),
                            protocol=str(svc.get("protocol", "tcp")),
                        )
                        ingested += 1

                if host_data.get("os_hint"):
                    self.set_os_hint(host_ip, str(host_data["os_hint"]))

                for cred in host_data.get("credentials", []):
                    if isinstance(cred, dict) and self._cred_value(cred):
                        self.add_credential(
                            value=self._cred_value(cred),
                            host=str(cred.get("host", "") or host_ip),
                            service=str(cred.get("service", "")),
                        )
                        ingested += 1

                for vuln in host_data.get("vulnerabilities", []):
                    if isinstance(vuln, dict) and (vuln.get("vuln_id") or vuln.get("description")):
                        self.add_vulnerability(
                            description=str(vuln.get("title") or vuln.get("description") or vuln.get("vuln_id", "")),
                            host=str(vuln.get("host", "") or host_ip),
                            cve=str(vuln.get("vuln_id", "") or vuln.get("cve", "")),
                            severity=str(vuln.get("severity", "UNKNOWN")),
                        )
                        ingested += 1

            for cred in legacy_credentials:
                if isinstance(cred, dict) and cred.get("value"):
                    self.add_credential(
                        value=str(cred["value"]),
                        host=str(cred.get("host", "")),
                        service=str(cred.get("service", "")),
                    )
                    ingested += 1

            for domain in data.get("domains", []):
                if isinstance(domain, dict) and domain.get("domain"):
                    self.add_domain(
                        domain=str(domain["domain"]),
                        host=str(domain.get("host", "")),
                    )
                    ingested += 1
                elif isinstance(domain, str):
                    self.add_domain(domain)
                    ingested += 1

            for vuln in data.get("vulnerabilities", []):
                if isinstance(vuln, dict) and (vuln.get("vuln_id") or vuln.get("description")):
                    self.add_vulnerability(
                        description=str(vuln.get("title") or vuln.get("description") or vuln.get("vuln_id", "")),
                        host=str(vuln.get("host", "")),
                        cve=str(vuln.get("vuln_id", "") or vuln.get("cve", "")),
                        severity=str(vuln.get("severity", "UNKNOWN")),
                    )
                    ingested += 1

            for email in data.get("emails", []):
                if isinstance(email, dict) and email.get("address"):
                    self.add_email(
                        address=str(email["address"]),
                        host=str(email.get("host", "")),
                    )
                    ingested += 1
                elif isinstance(email, str):
                    self.add_email(email)
                    ingested += 1

        log.info("consume_policy_facts: ingested %d facts from %s", ingested, facts_file)
        return ingested

    @staticmethod
    def _cred_value(cred: dict) -> str:
        username = str(cred.get("username", "") or "")
        password = str(cred.get("password", "") or "")
        hash_value = str(cred.get("hash_value", "") or "")
        if password:
            return f"{username}:{password}"
        if hash_value:
            return hash_value
        return username

    # ── Network graph ─────────────────────────────────────────────────────────

    def add_relation(
        self,
        source: str,
        target: str,
        relation: str,
        weight: float = 1.0,
        **attributes: str,
    ) -> None:
        """Add an arbitrary directed relationship to the network graph."""
        with self._lock:
            self._graph.add_relation(
                NetworkRelation(
                    source=source,
                    target=target,
                    relation=relation,
                    weight=weight,
                    attributes=dict(attributes),
                )
            )
            self._save()

    def merge_relations(self, relations: list[NetworkRelation]) -> int:
        """Merge new graph relations in one persistence operation.

        Relation identity is ``(source, target, relation)``. Existing edges
        and duplicates inside the input are ignored, which makes repeated
        intelligence imports idempotent without changing ``add_relation``'s
        multi-graph behavior for interactive callers.

        Args:
            relations: Typed relations to add to the network graph.

        Returns:
            Number of relations actually inserted.
        """
        with self._lock:
            existing = {
                (row["source"], row["target"], row["relation"]) for row in self._graph.to_dict().get("relations", [])
            }
            added = 0
            for relation in relations:
                key = (relation.source, relation.target, relation.relation)
                if key in existing:
                    continue
                self._graph.add_relation(relation)
                existing.add(key)
                added += 1
            if added:
                self._save()
            return added

    def pivot_candidates(self, top_k: int = 5) -> list[dict]:
        """
        Return the top_k highest-centrality nodes as pivot candidates.
        Uses normalized degree centrality over the full network graph.
        """
        with self._lock:
            return self._graph.pivot_candidates(top_k=top_k)

    def graph_snapshot(self) -> dict:
        """Return the full network graph as a serialisable dict."""
        with self._lock:
            return self._graph.to_dict()

    # ── Phase and context ─────────────────────────────────────────────────────

    def get_phase(self) -> EngagementPhase:
        with self._lock:
            return self._deriver.derive(self._hosts)

    def get_suggested_tools(self) -> list[str]:
        return PHASE_TO_TOOLS.get(self.get_phase(), [])

    def to_context_string(self) -> str:
        """
        Compact, LLM-readable summary of the current engagement state.
        Designed to fit in a prompt without consuming excessive tokens.
        """
        with self._lock:
            phase = self._deriver.derive(self._hosts)
            lines: list[str] = [
                f"Phase: {phase.value}",
                f"Hosts: {len(self._hosts)}  "
                f"Credentials: {len(self._creds)}  "
                f"Vulnerabilities: {len(self._vulns)}  "
                f"Emails: {len(self._emails)}  "
                f"Domains: {len(self._domains)}",
                "",
            ]
            for ip, host in self._hosts.items():
                svc_summary = ", ".join(f"{p}/{s.name}" for p, s in sorted(host.services.items())) or "no services"
                lines.append(f"  [{host.state.value:11s}] {ip}  {host.os_hint or ''}  | {svc_summary}")
                for note in host.notes[-3:]:  # last 3 notes per host
                    lines.append(f"             note: {note}")

            if self._creds:
                lines.append("\nCredentials (latest 5):")
                for c in self._creds[-5:]:
                    lines.append(f"  {c.host or 'unknown'}: {c.value[:60]}")

            if self._vulns:
                lines.append("\nVulnerabilities (latest 5):")
                for v in self._vulns[-5:]:
                    sev = f"[{v.severity}]" if v.severity != "UNKNOWN" else ""
                    lines.append(f"  {v.host or 'unknown'} {sev} {v.cve or ''} {v.description[:80]}")

            if self._emails:
                lines.append("\nDiscovered emails (latest 5):")
                for e in self._emails[-5:]:
                    lines.append(f"  {e.address}  host={e.host or 'unknown'}")

            if self._domains:
                lines.append("\nDiscovered domains (latest 10):")
                for d in self._domains[-10:]:
                    lines.append(f"  {d.domain}  host={d.host or 'unknown'}")

            lines.append(
                f"\nSuggested tools for {phase.value}: " + ", ".join(self.get_suggested_tools()[:5] or ["(any)"])
            )

            pivots = self._graph.pivot_candidates(top_k=3)
            if pivots:
                lines.append("\nTop pivot candidates (by network centrality):")
                for p in pivots:
                    lines.append(
                        f"  {p['node']}  centrality={p['centrality']:.3f}  out={p['out_degree']} in={p['in_degree']}"
                    )

            return "\n".join(lines)

    # ── Serialization ─────────────────────────────────────────────────────────

    def _save(self) -> None:
        """Write state to disk. Caller must hold _lock."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._load_failed and self._path.exists():
            if not self._save_blocked_warned:
                self._save_blocked_warned = True
                log.warning("WorldModel: refusing to overwrite unreadable state %s", self._path)
            return
        try:
            data = {
                "hosts": {ip: h.to_dict() for ip, h in self._hosts.items()},
                "credentials": [vars(c) for c in self._creds],
                "vulnerabilities": [vars(v) for v in self._vulns],
                "emails": [vars(e) for e in self._emails],
                "domains": [vars(d) for d in self._domains],
                "network_graph": self._graph.to_dict(),
                "saved_at": datetime.now().isoformat(),
            }
            if self._passthrough:
                data.update(self._passthrough)
            write_state_dict(self._path, data)
        except Exception as exc:
            log.warning("WorldModel._save failed: %s", exc)

    def _load(self) -> None:
        if not self._path.exists() and not Path(str(self._path) + ENCRYPTED_SUFFIX).is_file():
            return
        try:
            data, readable = read_state_dict_status(self._path)
            self._load_failed = not readable
            if not readable:
                return
            from core.host_policy import is_world_host as _is_world_host

            loaded_hosts = {ip: HostEntry.from_dict(h) for ip, h in data.get("hosts", {}).items()}
            rejected = [key for key in loaded_hosts if not _is_world_host(key)]
            for key in rejected:
                loaded_hosts.pop(key, None)
            if rejected:
                log.warning("WorldModel: dropped %d invalid host key(s): %s", len(rejected), rejected[:8])
            self._hosts = loaded_hosts
            self._creds = [CredentialEntry(**c) for c in data.get("credentials", [])]
            self._vulns = [VulnerabilityEntry(**v) for v in data.get("vulnerabilities", [])]
            self._emails = [EmailEntry(**e) for e in data.get("emails", [])]
            self._domains = [DomainEntry(**d) for d in data.get("domains", [])]
            if "network_graph" in data:
                self._graph = NetworkGraph.from_dict(data["network_graph"])

            self._passthrough = {}
            for key in PASSTHROUGH_KEYS:
                if key in data:
                    self._passthrough[key] = data[key]
            log.info(
                "WorldModel: loaded %d hosts, %d creds, %d emails, %d domains from %s",
                len(self._hosts),
                len(self._creds),
                len(self._emails),
                len(self._domains),
                self._path,
            )
        except Exception as exc:
            log.warning("WorldModel._load failed: %s — starting fresh", exc)

    # ── Convenience ───────────────────────────────────────────────────────────

    def reload(self) -> None:
        """Discard in-memory state and re-read from the persisted file.

        Safe to call from any thread. Acquires the write lock during the
        load to guarantee a consistent snapshot.
        """
        with self._lock:
            self._hosts.clear()
            self._creds.clear()
            self._vulns.clear()
            self._emails.clear()
            self._domains.clear()
            self._graph = NetworkGraph()
            self._passthrough = {}
            self._load_failed = False
            self._save_blocked_warned = False
            self._load()

    def reset(self) -> None:
        """Clear all state and delete the persisted file."""
        with self._lock:
            self._hosts.clear()
            self._creds.clear()
            self._vulns.clear()
            self._emails.clear()
            self._domains.clear()
            self._load_failed = False
            self._save_blocked_warned = False
            for candidate in (self._path, Path(str(self._path) + ENCRYPTED_SUFFIX)):
                if candidate.exists():
                    candidate.unlink()

    def snapshot(self) -> dict:
        """Return a plain-dict snapshot (for JSON serialisation)."""
        with self._lock:
            return {
                "phase": self.get_phase().value,
                "hosts": {ip: h.to_dict() for ip, h in self._hosts.items()},
                "credentials": [vars(c) for c in self._creds],
                "vulnerabilities": [vars(v) for v in self._vulns],
                "emails": [vars(e) for e in self._emails],
                "domains": [vars(d) for d in self._domains],
                "pivot_candidates": self._graph.pivot_candidates(top_k=5),
                "sections": {key: copy.deepcopy(value) for key, value in self._passthrough.items()},
            }

    # ── Generic allowlisted sections ─────────────────────────────────────────

    def read_section(self, key: str) -> Any:
        """Return one allowlisted passthrough section.

        Args:
            key: Section name from :data:`PASSTHROUGH_KEYS`.

        Returns:
            A deep copy of the stored value, or ``None``.

        Raises:
            KeyError: The section is not allowlisted.
        """
        if key not in PASSTHROUGH_KEYS:
            raise KeyError(f"section not allowed: {key!r}")
        with self._lock:
            return copy.deepcopy(self._passthrough.get(key))

    def write_section(self, key: str, value: Any) -> bool:
        """Persist one allowlisted passthrough section atomically.

        Args:
            key: Section name from :data:`PASSTHROUGH_KEYS`.
            value: JSON-serializable value.

        Returns:
            True when the state was written.

        Raises:
            KeyError: The section is not allowlisted.
        """
        if key not in PASSTHROUGH_KEYS:
            raise KeyError(f"section not allowed: {key!r}")
        with self._lock:
            self._passthrough[key] = copy.deepcopy(value)
            self._save()
            return True


def _credential_world_loader(path: Path) -> dict:
    """Expose the authenticated state reader to the core credential layer."""
    return read_state_dict(path)


def _register_credential_world_loader() -> None:
    try:
        from core import credential_source

        credential_source.register_world_model_loader(_credential_world_loader)
    except Exception:
        pass


_register_credential_world_loader()


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_default_wm: WorldModel | None = None


def get_world_model(path: str | Path | None = None) -> WorldModel:
    """Return (or create) the module-level singleton WorldModel.

    ``path`` defaults to the module's live :data:`_DEFAULT_PATH` at call
    time rather than a captured import-time value, so callers (and tests)
    that reassign ``_DEFAULT_PATH`` to redirect state get the redirect.
    """
    global _default_wm
    if _default_wm is None:
        _default_wm = WorldModel(path=path if path is not None else _DEFAULT_PATH)
    return _default_wm


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse
    import logging

    logging.basicConfig(level=logging.INFO)

    p = argparse.ArgumentParser(description="LazyOwn World Model CLI")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("show", help="Print current world model context")
    sub.add_parser("reset", help="Clear world model")
    add_p = sub.add_parser("add-host", help="Add a host")
    add_p.add_argument("ip")
    add_p.add_argument("--state", default="scanned")
    reset_host_p = sub.add_parser("reset-host", help="Reset one host to UNSCANNED")
    reset_host_p.add_argument("ip")
    remove_p = sub.add_parser("remove-host", help="Remove one host from the model")
    remove_p.add_argument("ip")

    args = p.parse_args()
    wm = WorldModel()

    if args.cmd == "show" or args.cmd is None:
        print(wm.to_context_string())
        print(f"\nPhase: {wm.get_phase().value}")
    elif args.cmd == "reset":
        wm.reset()
        print("World model reset.")
    elif args.cmd == "add-host":
        wm.add_host(args.ip)
        wm.advance_host(args.ip, HostState(args.state))
        print(wm.to_context_string())
    elif args.cmd == "reset-host":
        wm.reset_host(args.ip)
        print(f"Host {args.ip} reset to unscanned.")
    elif args.cmd == "remove-host":
        removed = wm.remove_host(args.ip)
        print(f"Host {args.ip} removed." if removed else f"Host {args.ip} not found.")
