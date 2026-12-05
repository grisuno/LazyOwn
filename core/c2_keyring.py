"""Encrypted SQLite key history and per-beacon key affinity.

The current AES key stays in ``sessions/key.aes``. Every retired key is
archived in the engagement SQLite database (``sessions/db/lazyown.db``)
encrypted with AES-256-GCM under a stable at-rest key, so a rotation never
orphans a live beacon. The key that decrypted a beacon's last report is
pinned by id, letting the C2 sign replies with exactly the key that beacon
still owns.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import sqlite3
import threading
from pathlib import Path

from core.crypto import AESdecrypt, AESencrypt, resolve_master_password

KEY_BYTES = 32
KEY_ID_CHARS = 24
MAX_KEYS = 128
VAULT_SECRET_FILENAME = ".c2_key_vault"
SCRYPT_SALT_FILENAME = ".c2_key_salt"
SCRYPT_SALT_BYTES = 16
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
DB_RELATIVE_PATH = Path("db") / "lazyown.db"
_FILE_MODE = 0o600

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS c2_keyring (
    key_id TEXT PRIMARY KEY,
    ciphertext TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS c2_client_keys (
    client_id TEXT PRIMARY KEY,
    key_id TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_c2_keyring_created ON c2_keyring(created_at);
"""

_lock = threading.Lock()
_log = logging.getLogger(__name__)


def _sessions_dir(sessions_dir: str | os.PathLike[str] | None) -> Path:
    """Resolve the sessions directory.

    Args:
        sessions_dir: Optional explicit sessions directory.

    Returns:
        The sessions directory path.
    """
    return Path(sessions_dir) if sessions_dir is not None else Path("sessions")


def _db_path(sessions_dir: str | os.PathLike[str] | None) -> Path:
    """Resolve the engagement SQLite database path.

    Args:
        sessions_dir: Optional explicit sessions directory.

    Returns:
        The SQLite database path.
    """
    return _sessions_dir(sessions_dir) / DB_RELATIVE_PATH


def _connect(sessions_dir: str | os.PathLike[str] | None) -> sqlite3.Connection:
    """Open the engagement database with the key archive schema.

    Args:
        sessions_dir: Optional explicit sessions directory.

    Returns:
        A configured SQLite connection.

    Raises:
        OSError: When the database directory/file cannot be created.
    """
    path = _db_path(sessions_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(_SCHEMA_SQL)
    connection.commit()
    try:
        os.chmod(path, _FILE_MODE)
    except OSError:
        pass
    return connection


def _vault_salt(sessions_dir: str | os.PathLike[str] | None) -> bytes:
    """Return the persistent KDF salt, creating it atomically on first use.

    Args:
        sessions_dir: Optional explicit sessions directory.

    Returns:
        The salt bytes stored in ``<sessions>/.c2_key_salt``.

    Raises:
        OSError: When the salt file cannot be created or read.
        ValueError: When the existing salt is too short.
    """
    directory = _sessions_dir(sessions_dir)
    salt_path = directory / SCRYPT_SALT_FILENAME
    try:
        raw = salt_path.read_bytes()
    except FileNotFoundError:
        directory.mkdir(parents=True, exist_ok=True)
        fresh = os.urandom(SCRYPT_SALT_BYTES)
        try:
            descriptor = os.open(salt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _FILE_MODE)
        except FileExistsError:
            raw = salt_path.read_bytes()
        else:
            try:
                os.write(descriptor, fresh)
            finally:
                os.close(descriptor)
            os.chmod(salt_path, _FILE_MODE)
            raw = fresh
    if len(raw) < SCRYPT_SALT_BYTES:
        raise ValueError(f"{salt_path} is not a valid KDF salt")
    return raw


def _scrypt_key(password: str, salt: bytes) -> bytes:
    """Derive the primary vault key with salted scrypt.

    Args:
        password: Resolved master password.
        salt: Persistent random salt.

    Returns:
        A 32-byte key-encryption key.
    """
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=KEY_BYTES,
    )


def _legacy_key(password: str) -> bytes:
    """Derive the legacy unsalted SHA-256 vault key for read compatibility.

    Args:
        password: Resolved master password.

    Returns:
        A 32-byte key-encryption key.
    """
    return hashlib.sha256(password.encode("utf-8")).digest()


def _raw_vault_key(directory: Path) -> bytes:
    """Return the random file-based vault key used when no password exists.

    Args:
        directory: Resolved sessions directory.

    Returns:
        A 32-byte key-encryption key.

    Raises:
        OSError: When the secret cannot be created or read.
    """
    secret_path = directory / VAULT_SECRET_FILENAME
    if secret_path.is_file():
        raw = secret_path.read_bytes()
        if len(raw) == KEY_BYTES:
            return raw
        raise ValueError(f"{secret_path} is not a {KEY_BYTES}-byte secret")
    directory.mkdir(parents=True, exist_ok=True)
    raw = os.urandom(KEY_BYTES)
    descriptor = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _FILE_MODE)
    try:
        os.write(descriptor, raw)
    finally:
        os.close(descriptor)
    os.chmod(secret_path, _FILE_MODE)
    return raw


def _vault_keys(
    sessions_dir: str | os.PathLike[str] | None,
) -> list[tuple[str, bytes]]:
    """Return ordered vault-key candidates for archive reads and writes.

    The scrypt-derived key comes first so new writes use it; the legacy
    unsalted SHA-256 key follows so archives sealed by older releases stay
    readable.

    Args:
        sessions_dir: Optional explicit sessions directory.

    Returns:
        Ordered ``(source, key)`` pairs, primary first.

    Raises:
        OSError: When no stable secret can be created or read.
    """
    directory = _sessions_dir(sessions_dir)
    password = resolve_master_password(directory, create=True)
    if not password:
        return [("secret", _raw_vault_key(directory))]
    candidates: list[tuple[str, bytes]] = []
    try:
        primary = _scrypt_key(password, _vault_salt(directory))
    except (OSError, ValueError) as exc:
        _log.warning("c2 keyring scrypt salt unavailable: %s", exc)
    else:
        candidates.append(("scrypt", primary))
    legacy = _legacy_key(password)
    if not candidates or candidates[0][1] != legacy:
        candidates.append(("legacy", legacy))
    return candidates


def _vault_key(sessions_dir: str | os.PathLike[str] | None) -> bytes:
    """Return the primary key-encryption key for the key archive.

    Args:
        sessions_dir: Optional explicit sessions directory.

    Returns:
        A 32-byte key-encryption key, scrypt-derived when possible.

    Raises:
        OSError: When no stable secret can be created or read.
    """
    return _vault_keys(sessions_dir)[0][1]


def key_id(key: bytes) -> str:
    """Return the stable public identifier for one AES key.

    Args:
        key: Raw 32-byte key.

    Returns:
        Truncated SHA-256 hex id.
    """
    return hashlib.sha256(bytes(key)).hexdigest()[:KEY_ID_CHARS]


def _seal_key(key: bytes, vault: bytes) -> str:
    """Encrypt one AES key for at-rest storage.

    Args:
        key: Raw 32-byte AES key.
        vault: Key-encryption key.

    Returns:
        Base64 AES-256-GCM ciphertext.
    """
    ciphertext, _ = AESencrypt(bytes(key), vault)
    return base64.b64encode(ciphertext).decode("ascii")


def _open_key(ciphertext: str, vault: bytes) -> bytes | None:
    """Decrypt one archived AES key.

    Args:
        ciphertext: Base64 AES-256-GCM ciphertext.
        vault: Key-encryption key.

    Returns:
        The raw 32-byte key, or ``None`` when it cannot be authenticated.
    """
    try:
        raw = AESdecrypt(base64.b64decode(ciphertext, validate=True), vault)
    except Exception:
        return None
    return raw if len(raw) == KEY_BYTES else None


def _open_key_with(
    ciphertext: str, vaults: list[tuple[str, bytes]]
) -> tuple[bytes | None, str | None]:
    """Decrypt one archived key, reporting which vault key authenticated it.

    Args:
        ciphertext: Base64 AES-256-GCM ciphertext.
        vaults: Ordered ``(source, key)`` candidates.

    Returns:
        ``(raw_key, source)``; both ``None`` when no candidate authenticates.
    """
    for source, vault in vaults:
        raw = _open_key(ciphertext, vault)
        if raw is not None:
            return raw, source
    return None, None


def _reseal_rows(
    rows: list[tuple[str, bytes]],
    vault: bytes,
    sessions_dir: str | os.PathLike[str] | None,
) -> None:
    """Re-encrypt archived keys with the primary vault key.

    Args:
        rows: ``(key_id, raw_key)`` pairs to migrate.
        vault: Primary key-encryption key.
        sessions_dir: Optional explicit sessions directory.
    """
    if not rows:
        return
    try:
        with _lock:
            connection = _connect(sessions_dir)
            try:
                for row_id, raw in rows:
                    connection.execute(
                        "UPDATE c2_keyring SET ciphertext = ? WHERE key_id = ?",
                        (_seal_key(raw, vault), row_id),
                    )
                connection.commit()
            finally:
                connection.close()
    except Exception as exc:
        _log.warning("c2 keyring re-seal skipped: %s", exc)


def remember_key(key: bytes, sessions_dir: str | os.PathLike[str] | None = None) -> None:
    """Archive one AES key in the encrypted SQLite keyring.

    Args:
        key: Raw 32-byte key.
        sessions_dir: Optional explicit sessions directory.
    """
    if not isinstance(key, (bytes, bytearray)) or len(key) != KEY_BYTES:
        return
    raw = bytes(key)
    vault = None
    try:
        vault = _vault_key(sessions_dir)
        sealed = _seal_key(raw, vault)
        with _lock:
            connection = _connect(sessions_dir)
            try:
                connection.execute(
                    """
                    INSERT INTO c2_keyring (key_id, ciphertext) VALUES (?, ?)
                    ON CONFLICT(key_id) DO UPDATE SET ciphertext = excluded.ciphertext
                    """,
                    (key_id(raw), sealed),
                )
                connection.execute(
                    """
                    DELETE FROM c2_keyring
                    WHERE key_id NOT IN (
                        SELECT key_id FROM c2_keyring ORDER BY created_at DESC, rowid DESC LIMIT ?
                    )
                      AND key_id NOT IN (SELECT key_id FROM c2_client_keys)
                    """,
                    (MAX_KEYS,),
                )
                connection.commit()
            finally:
                connection.close()
    except Exception as exc:
        _log.warning("c2 keyring archive skipped: %s", exc)


def candidate_keys(
    current_key: bytes | None,
    sessions_dir: str | os.PathLike[str] | None = None,
    extra_keys: list[bytes] | None = None,
) -> list[bytes]:
    """Return every AES key that may decrypt a live beacon report.

    Args:
        current_key: The current ``sessions/key.aes`` value.
        sessions_dir: Optional explicit sessions directory.
        extra_keys: Additional raw keys (for example the lab snapshot).

    Returns:
        Deduplicated raw keys, current key first, then newest archived keys.
    """
    raw_keys: list[bytes] = []
    if isinstance(current_key, (bytes, bytearray)) and len(current_key) == KEY_BYTES:
        raw_keys.append(bytes(current_key))
    for key in extra_keys or []:
        if isinstance(key, (bytes, bytearray)) and len(key) == KEY_BYTES:
            raw_keys.append(bytes(key))
    try:
        vaults = _vault_keys(sessions_dir)
        primary_source, primary_vault = vaults[0]
        with _lock:
            connection = _connect(sessions_dir)
            try:
                rows = connection.execute(
                    "SELECT key_id, ciphertext FROM c2_keyring "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (MAX_KEYS,),
                ).fetchall()
            finally:
                connection.close()
        migrate: list[tuple[str, bytes]] = []
        for row in rows:
            opened, source = _open_key_with(str(row["ciphertext"]), vaults)
            if opened is None:
                continue
            raw_keys.append(opened)
            if source == "legacy" and primary_source == "scrypt":
                migrate.append((str(row["key_id"]), opened))
        _reseal_rows(migrate, primary_vault, sessions_dir)
    except Exception as exc:
        _log.warning("c2 keyring read skipped: %s", exc)
    seen: set[bytes] = set()
    result: list[bytes] = []
    for key in raw_keys:
        if key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


def remember_client_key(
    client_id: str,
    key: bytes,
    sessions_dir: str | os.PathLike[str] | None = None,
) -> None:
    """Pin the AES key that decrypted one client's latest report.

    Args:
        client_id: Sanitized beacon id.
        key: Raw 32-byte key.
        sessions_dir: Optional explicit sessions directory.
    """
    clean = str(client_id or "").strip()
    if not clean or not isinstance(key, (bytes, bytearray)) or len(key) != KEY_BYTES:
        return
    remember_key(key, sessions_dir)
    try:
        with _lock:
            connection = _connect(sessions_dir)
            try:
                connection.execute(
                    """
                    INSERT INTO c2_client_keys (client_id, key_id) VALUES (?, ?)
                    ON CONFLICT(client_id) DO UPDATE SET
                        key_id = excluded.key_id,
                        updated_at = datetime('now')
                    """,
                    (clean, key_id(bytes(key))),
                )
                connection.commit()
            finally:
                connection.close()
    except Exception as exc:
        _log.warning("c2 client key pin skipped: %s", exc)


def client_key(
    client_id: str,
    sessions_dir: str | os.PathLike[str] | None = None,
) -> bytes | None:
    """Return the AES key pinned for one client.

    Args:
        client_id: Sanitized beacon id.
        sessions_dir: Optional explicit sessions directory.

    Returns:
        The pinned raw key, or ``None`` when the client is unknown or its
        archived key cannot be authenticated.
    """
    clean = str(client_id or "").strip()
    if not clean:
        return None
    try:
        vaults = _vault_keys(sessions_dir)
        primary_source, primary_vault = vaults[0]
        with _lock:
            connection = _connect(sessions_dir)
            try:
                row = connection.execute(
                    """
                    SELECT k.key_id AS key_id, k.ciphertext AS ciphertext
                    FROM c2_client_keys c
                    JOIN c2_keyring k ON k.key_id = c.key_id
                    WHERE c.client_id = ?
                    """,
                    (clean,),
                ).fetchone()
            finally:
                connection.close()
        if row is None:
            return None
        opened, source = _open_key_with(str(row["ciphertext"]), vaults)
        if opened is not None and source == "legacy" and primary_source == "scrypt":
            _reseal_rows([(str(row["key_id"]), opened)], primary_vault, sessions_dir)
        return opened
    except Exception as exc:
        _log.warning("c2 client key read skipped: %s", exc)
        return None


def forget_client_key(
    client_id: str,
    sessions_dir: str | os.PathLike[str] | None = None,
) -> None:
    """Forget the key pinned to one client before a deliberate replacement.

    Args:
        client_id: Sanitized beacon id.
        sessions_dir: Optional explicit sessions directory.
    """
    clean = str(client_id or "").strip()
    if not clean:
        return
    try:
        with _lock:
            connection = _connect(sessions_dir)
            try:
                connection.execute("DELETE FROM c2_client_keys WHERE client_id = ?", (clean,))
                connection.commit()
            finally:
                connection.close()
    except Exception as exc:
        _log.warning("c2 client key forget skipped: %s", exc)


__all__ = [
    "candidate_keys",
    "client_key",
    "forget_client_key",
    "key_id",
    "remember_client_key",
    "remember_key",
]
