"""Single source of truth for host-bound credentials.

Every offline consumer resolves credentials through :func:`resolve_for_host`
so auto_pwn (SSH/WinRM/atomic tokens), the terminal fallback, the handoff
delivery and the loop/lazymode SDK read the same operator payload and
world-model evidence. World-model rows are considered only for their exact
host; gateway-wide harvest noise and placeholder values are excluded.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("credential_source")

DEFAULT_LIMIT = 8
_PROMPT_LIMIT = 5
_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_SESSIONS_DIR = _REPO_ROOT / "sessions"
_GATEWAY_NOISE_THRESHOLD = 20
_PLACEHOLDER_TOKENS = frozenset(
    {
        "change_me",
        "changeme",
        "your_api_key_here",
        "your_api_key",
        "placeholder",
        "example",
    }
)
_WEAK_CREDENTIALS = frozenset(
    {
        "admin",
        "root",
        "password",
        "pass",
        "test",
        "guest",
        "anonymous",
    }
)


@dataclass(frozen=True)
class CredentialRecord:
    """One host-bound credential usable by an offline consumer.

    Attributes:
        host: Target host the credential is valid for.
        username: Account name.
        password: Plaintext password, empty for hash-only records.
        secret_hash: Hash value, empty for password records.
        source: Provenance (``payload`` or ``world_model``).
        service: Service the credential was discovered on.
        confirmed: Whether a prior authentication validated it.
        found_at: World-model discovery timestamp.
    """

    host: str
    username: str
    password: str = ""
    secret_hash: str = ""
    source: str = "payload"
    service: str = ""
    confirmed: bool = False
    found_at: str = ""

    @property
    def secret(self) -> str:
        """Return the authenticating secret (password first, then hash)."""
        return self.password or self.secret_hash

    @property
    def kind(self) -> str:
        """Return ``password``, ``hash`` or empty for a secret-less record."""
        if self.password:
            return "password"
        if self.secret_hash:
            return "hash"
        return ""

    @property
    def usable(self) -> bool:
        """Return True when the record can authenticate (user + secret)."""
        return bool(self.username and self.secret)

    @property
    def value(self) -> str:
        """Return the canonical ``user:secret`` value for legacy callers."""
        return f"{self.username}:{self.secret}" if self.usable else ""

    def as_dict(self) -> dict[str, Any]:
        """Return the mapping expected by exploit engines and planners."""
        return {
            "username": self.username,
            "password": self.password,
            "hash": self.secret_hash,
            "value": self.value,
            "host": self.host,
            "service": self.service,
            "source": self.source,
            "confirmed": self.confirmed,
            "found_at": self.found_at,
        }

    def public_dict(self) -> dict[str, Any]:
        """Return metadata without the secret for logs and prompts when off."""
        return {
            "username": self.username,
            "host": self.host,
            "service": self.service,
            "source": self.source,
            "confirmed": self.confirmed,
            "has_password": bool(self.password),
            "has_hash": bool(self.secret_hash),
        }


def _unseal(value: Any) -> str:
    """Return a plaintext value, degrading to empty for undecryptable seals."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        from core.credential_vault import unseal_value

        return str(unseal_value(text) or "").strip()
    except Exception as exc:
        log.debug("credential_source: sealed value could not be decrypted (%s)", type(exc).__name__)
        return ""


def _is_placeholder(user: str, secret: str, raw: str = "") -> bool:
    """Return True for empty, marker, or obvious factory placeholder values."""
    if not user or not secret:
        return True
    user_lower = user.lower().strip()
    secret_lower = secret.lower().strip()
    for token in (user_lower, secret_lower):
        if token in _PLACEHOLDER_TOKENS:
            return True
        if "CHANGE_ME" in token.upper() or "CHANGEME" in token.upper():
            return True
    if user_lower in _WEAK_CREDENTIALS and secret_lower in _WEAK_CREDENTIALS:
        return True
    raw_upper = raw.upper()
    if raw and any(marker in raw_upper for marker in ("CHANGE_ME", "CHANGEME", "YOUR_API_KEY")):
        return True
    return False


def _load_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    if payload is not None:
        return dict(payload)
    try:
        from core.config import load_payload

        return dict(load_payload() or {})
    except Exception:
        return {}


_WORLD_MODEL_LOADER: Callable[[Path], dict[str, Any]] | None = None


def register_world_model_loader(loader: Callable[[Path], dict[str, Any]]) -> None:
    """Register the upper-layer encrypted world-model reader.

    The core layer cannot import ``modules``; an upper layer installs its
    authenticated reader here when imported. Without one, a plain JSON
    ``world_model.json`` is still read directly.

    Args:
        loader: Callable returning the world-model mapping for one path.
    """
    global _WORLD_MODEL_LOADER
    _WORLD_MODEL_LOADER = loader


def _load_world_model(
    world_model: dict[str, Any] | None,
    sessions_dir: str | Path | None = None,
) -> dict[str, Any]:
    if world_model is not None:
        return dict(world_model)
    path = Path(sessions_dir) if sessions_dir else _DEFAULT_SESSIONS_DIR
    target = path / "world_model.json"
    loader = _WORLD_MODEL_LOADER
    if loader is not None:
        try:
            loaded = loader(target)
            return dict(loaded) if isinstance(loaded, dict) else {}
        except Exception:
            return {}
    try:
        parsed = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def _payload_records(target: str, payload: dict[str, Any]) -> list[CredentialRecord]:
    """Parse operator payload credentials into host-bound records."""
    rows: list[CredentialRecord] = []
    pairs = (
        ("start_user", "start_pass"),
        ("username", "password"),
        ("ruserlogin", "rpassword"),
    )
    seen: set[tuple[str, str]] = set()
    seen_users: set[str] = set()
    for user_key, pass_key in pairs:
        user = _unseal(payload.get(user_key, "")) or str(payload.get(user_key, "") or "").strip()
        secret = _unseal(payload.get(pass_key, ""))
        if not user or not secret or _is_placeholder(user, secret, str(payload.get(pass_key, ""))):
            continue
        key = (user, secret)
        if key in seen or user.lower() in seen_users:
            continue
        seen.add(key)
        seen_users.add(user.lower())
        rows.append(
            CredentialRecord(
                host=target,
                username=user,
                password=secret,
                source="payload",
                service="payload",
                confirmed=True,
            )
        )
    secret_hash = str(payload.get("hash", "") or "").strip()
    user = str(payload.get("username", "") or payload.get("start_user", "") or "").strip()
    if secret_hash and user and not _is_placeholder(user, secret_hash, secret_hash):
        key = (user, secret_hash)
        if key not in seen and not any(row.secret_hash == secret_hash for row in rows):
            rows.append(
                CredentialRecord(
                    host=target,
                    username=user,
                    secret_hash=secret_hash,
                    source="payload",
                    service="payload",
                    confirmed=True,
                )
            )
    return rows


def _world_records(target: str, world_model: dict[str, Any]) -> list[CredentialRecord]:
    """Parse exactly host-bound world-model credentials, dropping gateway noise."""
    raw_rows = world_model.get("credentials") or []
    if not isinstance(raw_rows, (list, tuple)):
        return []
    host_rows: list[dict[str, Any]] = []
    for item in raw_rows:
        if not isinstance(item, dict):
            continue
        if str(item.get("host", "") or "").strip() != target:
            continue
        host_rows.append(item)
    noisy_host = len(host_rows) > _GATEWAY_NOISE_THRESHOLD
    rows: list[CredentialRecord] = []
    seen: set[tuple[str, str]] = set()
    for item in host_rows:
        confirmed = bool(item.get("confirmed"))
        if noisy_host and not confirmed:
            continue
        value = _unseal(item.get("value", ""))
        user, separator, secret = value.partition(":")
        user = user.strip()
        secret = secret.strip()
        if not separator or not user or not secret:
            continue
        if _is_placeholder(user, secret, value):
            continue
        key = (user, secret)
        if key in seen:
            continue
        seen.add(key)
        is_hash = len(secret) >= 32 and all(char in "0123456789abcdefABCDEF" for char in secret)
        rows.append(
            CredentialRecord(
                host=target,
                username=user,
                password="" if is_hash else secret,
                secret_hash=secret if is_hash else "",
                source="world_model",
                service=str(item.get("service", "") or "").strip(),
                confirmed=confirmed,
                found_at=str(item.get("found_at", "") or ""),
            )
        )
    return rows


def resolve_for_host(
    target: str,
    *,
    payload: dict[str, Any] | None = None,
    world_model: dict[str, Any] | None = None,
    sessions_dir: str | Path | None = None,
    purpose: str = "",
    limit: int = DEFAULT_LIMIT,
    include_payload: bool = True,
) -> list[CredentialRecord]:
    """Resolve credentials valid for one target host.

    Args:
        target: Host IP or name. Empty returns no credentials.
        payload: Optional payload mapping (loaded from ``payload.json`` if None).
        world_model: Optional world-model mapping (read from sessions if None).
        sessions_dir: Sessions directory when ``world_model`` is None.
        purpose: Optional service hint (``ssh``, ``winrm``, ``smb``).
        limit: Maximum records returned.
        include_payload: When False skip operator payload credentials.

    Returns:
        Deduplicated records for ``target`` only, most trusted first.
    """
    host = str(target or "").strip()
    if not host:
        return []
    payload_data = _load_payload(payload) if include_payload else {}
    world_data = _load_world_model(world_model, sessions_dir)
    record_map: dict[tuple[str, str], CredentialRecord] = {}
    rows: list[CredentialRecord] = []
    if include_payload:
        rows.extend(_payload_records(host, payload_data))
    rows.extend(_world_records(host, world_data))
    for row in rows:
        if not row.usable:
            continue
        key = (row.username.lower(), row.secret)
        previous = record_map.get(key)
        if previous is None or (row.confirmed and not previous.confirmed):
            record_map[key] = row
    ordered = list(record_map.values())
    purpose_key = str(purpose or "").strip().lower()

    def _score(row: CredentialRecord) -> tuple[int, int, int, int, int]:
        service_match = int(bool(purpose_key) and row.service.lower() == purpose_key)
        password_ok = int(bool(row.password))
        payload_first = int(row.source == "payload")
        confirmed = int(row.confirmed)
        return (confirmed, service_match, payload_first, password_ok, len(row.found_at))

    ordered.sort(key=_score, reverse=True)
    return ordered[: max(1, int(limit or DEFAULT_LIMIT))]


def preferred_credential(
    target: str,
    *,
    payload: dict[str, Any] | None = None,
    world_model: dict[str, Any] | None = None,
    sessions_dir: str | Path | None = None,
    purpose: str = "",
    require_password: bool = True,
) -> CredentialRecord | None:
    """Return the highest-priority host-bound credential record for *target*.

    Args:
        target: Host IP or name.
        payload: Optional payload mapping.
        world_model: Optional world-model mapping.
        sessions_dir: Sessions directory when ``world_model`` is None.
        purpose: Optional service hint.
        require_password: Skip hash-only records when True.

    Returns:
        The :class:`CredentialRecord` (inspect ``kind`` for ``password`` vs
        ``hash``), or ``None`` when unavailable.
    """
    for row in resolve_for_host(
        target,
        payload=payload,
        world_model=world_model,
        sessions_dir=sessions_dir,
        purpose=purpose,
    ):
        if require_password and not row.password:
            continue
        if row.usable:
            return row
    return None


def preferred_pair(
    target: str,
    *,
    payload: dict[str, Any] | None = None,
    world_model: dict[str, Any] | None = None,
    sessions_dir: str | Path | None = None,
    purpose: str = "",
    require_password: bool = True,
) -> tuple[str, str]:
    """Return the highest-priority ``(user, secret)`` for *target*.

    Compatibility wrapper around :func:`preferred_credential`: when
    ``require_password`` is False a hash-only record returns
    ``(user, hash)`` instead of an ambiguous ``(user, "")``.

    Args:
        target: Host IP or name.
        payload: Optional payload mapping.
        world_model: Optional world-model mapping.
        sessions_dir: Sessions directory when ``world_model`` is None.
        purpose: Optional service hint.
        require_password: Skip hash-only records when True.

    Returns:
        ``(user, secret)`` or ``("", "")`` when unavailable.
    """
    row = preferred_credential(
        target,
        payload=payload,
        world_model=world_model,
        sessions_dir=sessions_dir,
        purpose=purpose,
        require_password=require_password,
    )
    return (row.username, row.secret) if row is not None else ("", "")


def summarize_for_prompt(
    target: str,
    *,
    include_secrets: bool = False,
    payload: dict[str, Any] | None = None,
    world_model: dict[str, Any] | None = None,
    sessions_dir: str | Path | None = None,
    purpose: str = "",
    limit: int = _PROMPT_LIMIT,
) -> list[str]:
    """Render bounded target-only credential lines for an LLM prompt.

    Args:
        target: Host whose credentials are summarized.
        include_secrets: Include plaintext secrets when True; otherwise
            only usernames and availability metadata.
        payload: Optional payload mapping.
        world_model: Optional world-model mapping.
        sessions_dir: Sessions directory when ``world_model`` is None.
        purpose: Optional service hint.
        limit: Maximum lines.

    Returns:
        Prompt lines, empty when no target credential exists.
    """
    rows = resolve_for_host(
        target,
        payload=payload,
        world_model=world_model,
        sessions_dir=sessions_dir,
        purpose=purpose,
        limit=limit,
    )
    lines: list[str] = []
    for row in rows[: max(1, int(limit or _PROMPT_LIMIT))]:
        trust = "confirmed" if row.confirmed else "unconfirmed"
        service = f" service={row.service}" if row.service and row.service != "payload" else ""
        if include_secrets:
            kind = "password" if row.password else "hash"
            lines.append(f"- user={row.username} {kind}={row.secret} source={row.source} {trust}{service}")
        else:
            kinds = ",".join(filter(None, ["password" if row.password else "", "hash" if row.secret_hash else ""]))
            lines.append(f"- user={row.username} secret_available={kinds or 'no'} source={row.source} {trust}{service}")
    return lines


def redact_values(text: str, credentials: list[CredentialRecord] | tuple[CredentialRecord, ...] = ()) -> str:
    """Replace any credential secret in *text* with a fixed marker.

    Args:
        text: Prompt, command or log text to sanitize.
        credentials: Records whose secrets must be masked.

    Returns:
        Text with every matching secret replaced by ``<redacted>``.
    """
    value = str(text or "")
    for row in credentials or ():
        for secret in (row.password, row.secret_hash):
            if secret and len(secret) >= 3 and secret in value:
                value = value.replace(secret, "<redacted>")
    return value


def redact_known_text(
    text: str,
    *,
    payload: dict[str, Any] | None = None,
    sessions_dir: str | Path | None = None,
) -> str:
    """Mask configured and world-model credential secrets in *text*.

    Args:
        text: Prompt, reply or log text to sanitize.
        payload: Optional payload mapping.
        sessions_dir: Sessions directory holding the world model.

    Returns:
        Text with known credential secrets replaced by ``<redacted>``.
    """
    out = str(text or "")
    secrets: set[str] = set()
    data = _load_payload(payload)
    for key in ("start_pass", "password", "rpassword", "start_user_pass", "hash", "api_key", "c2_pass"):
        value = _unseal(data.get(key, ""))
        if value and len(value) >= 3:
            secrets.add(value)
    for user_key, pass_key in (("start_user", "start_pass"), ("username", "password"), ("ruserlogin", "rpassword")):
        user = str(data.get(user_key, "") or "").strip()
        secret = _unseal(data.get(pass_key, ""))
        if user and secret and len(secret) >= 3:
            secrets.add(f"{user}:{secret}")
    world = _load_world_model(None, sessions_dir)
    for item in world.get("credentials", []) or []:
        if not isinstance(item, dict):
            continue
        value = _unseal(item.get("value", ""))
        if not value:
            continue
        _, _, secret = value.partition(":")
        for candidate in (value, secret):
            if candidate and len(candidate) >= 3:
                secrets.add(candidate)
    for secret in sorted(secrets, key=len, reverse=True):
        if secret in out:
            out = out.replace(secret, "<redacted>")
    return out


__all__ = [
    "CredentialRecord",
    "DEFAULT_LIMIT",
    "preferred_credential",
    "preferred_pair",
    "register_world_model_loader",
    "redact_known_text",
    "redact_values",
    "resolve_for_host",
    "summarize_for_prompt",
]
