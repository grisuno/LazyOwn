"""Secret masking, host pseudonymisation and artefact scrubbing.

Everything that must never leave the operator's machine in clear text is
handled here: credential-shaped values are masked before any event is
written, host names become salted pseudonyms, and a finished benchmark
tree is scrubbed of every secret its commands carried.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

ENV_CORPUS_SALT = "LAZYOWN_CORPUS_SALT"
_SALT_FILE_MODE = 0o600

TEXT_SUFFIXES = frozenset({".ndjson", ".jsonl", ".json", ".log", ".txt", ".csv"})
GZIP_SUFFIX = ".gz"

_PSEUDONYM_CHARS = 12
_MIN_SECRET_LEN = 4
_PORT_SPEC_RE = re.compile(r"\A\d+(?:[,-]\d+)*\Z")
_PORT_VALUE_VERBS = frozenset({"nmap", "masscan", "naabu", "rustscan", "nc", "netcat", "ncat", "smbclient"})
_CRED_FLAGS = frozenset({"-p", "--password", "-pass", "--pass", "--passwd", "-password", "--pwd"})
_CRED_ASSIGN_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key)\s*[:=]\s*([^\s,;\"']+)"
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|authorization|cookie|session)"
            r"(\s*[:=]\s*)([^\s,;\"']+)"
        ),
        r"\1\2***",
    ),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer ***"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "***"),
    (re.compile(r"\bASIA[0-9A-Z]{16}\b"), "***"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "***"),
    (re.compile(r"\b[0-9a-fA-F]{32}:[0-9a-fA-F]{32}\b"), "***"),
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "***",
    ),
)


def pseudonymize(host: str, salt: str) -> str:
    """Return a stable short pseudonym for a host name.

    Args:
        host: Raw host identifier.
        salt: Local secret salt.

    Returns:
        Twelve hex characters; empty host maps to ``unknown``.
    """
    text = str(host or "").strip().lower()
    if not text:
        return "unknown"
    return hashlib.sha256(f"{salt}:{text}".encode()).hexdigest()[:_PSEUDONYM_CHARS]


def salt_path(root: Path) -> Path:
    """Return the local salt path for one corpus root.

    The salt is the key that re-identifies pseudonymised hosts, so it must
    never live inside the corpus tree that operators export or sync. An
    override (``LAZYOWN_CORPUS_SALT`` or
    ``orchestrator.reference_corpus.salt_path``) wins; otherwise it sits
    under the gitignored sessions directory, keyed by the corpus root so
    two corpora never share one salt.

    Args:
        root: Corpus root.

    Returns:
        Absolute salt file path outside the corpus root.
    """
    override = str(os.environ.get(ENV_CORPUS_SALT, "") or "").strip()
    if not override:
        try:
            from modules.reference_corpus.config import reference_corpus_config

            override = str(reference_corpus_config().get("salt_path", "") or "").strip()
        except ImportError:
            override = ""
    if override:
        return Path(override).expanduser()
    from modules.reference_corpus.config import REPO_ROOT

    digest = hashlib.sha256(str(Path(root).resolve()).encode("utf-8")).hexdigest()[:16]
    return REPO_ROOT / "sessions" / "reference-corpus" / "salts" / f"{digest}.salt"


def _read_salt(path: Path) -> str:
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ""


def _write_salt(path: Path, value: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n", encoding="utf-8")
        os.chmod(path, _SALT_FILE_MODE)
    except OSError:
        pass


def local_salt(root: Path) -> str:
    """Return the local salt, creating it once outside the corpus tree.

    A recipient of the shared corpus who also holds the salt can re-hash
    candidate host names and deanonymise the original environment, so the
    salt is stored outside the corpus root (sessions or a configured
    override) with mode 0600. A legacy ``labels/salt.txt`` is still read so
    existing pseudonyms stay stable, but it is warned about loudly because
    it sits inside the tree operators export.

    Args:
        root: Corpus root.

    Returns:
        The stable salt for this corpus.
    """
    path = salt_path(root)
    value = _read_salt(path)
    if value:
        return value
    legacy = Path(root) / "labels" / "salt.txt"
    legacy_value = _read_salt(legacy)
    if legacy_value:
        _log.warning(
            "corpus salt found inside the corpus tree (%s): it travels with any export and "
            "re-identifies pseudonymised hosts; copied it to %s, remove the legacy file",
            legacy,
            path,
        )
        _write_salt(path, legacy_value)
        return legacy_value
    value = secrets.token_hex(32)
    _write_salt(path, value)
    return value


def mask_secrets(text: str) -> str:
    """Mask credential-shaped values in one string.

    Args:
        text: Raw text.

    Returns:
        Text with passwords, tokens, keys, cookies, bearer values,
        access-key ids, JWTs, NTLM pairs and private keys replaced.
    """
    masked = str(text or "")
    for pattern, replacement in _SECRET_PATTERNS:
        masked = pattern.sub(replacement, masked)
    return masked


def command_secrets(command: str) -> set[str]:
    """Return credential-looking values embedded in a command line.

    Args:
        command: Command line.

    Returns:
        Values following credential flags or ``key=value`` assignments,
        excluding short and purely numeric tokens so ports survive.
    """
    import shlex

    text = str(command or "")
    values: set[str] = set()
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    port_tool = any(token.rsplit("/", 1)[-1].lower() in _PORT_VALUE_VERBS for token in tokens)
    for index, token in enumerate(tokens[:-1]):
        if token not in _CRED_FLAGS:
            continue
        value = tokens[index + 1].strip("'\"`,;)]}")
        if len(value) < _MIN_SECRET_LEN or value.isdigit():
            continue
        if token == "-p" and port_tool:
            continue
        if _PORT_SPEC_RE.match(value):
            continue
        values.add(value)
    for match in _CRED_ASSIGN_RE.finditer(text):
        value = match.group(2).strip("'\"`,;)]}")
        if len(value) >= _MIN_SECRET_LEN and not value.isdigit() and not _PORT_SPEC_RE.match(value):
            values.add(value)
    return values


def redact_values(text: str, values: Iterable[str]) -> str:
    """Replace every literal value in text with a mask.

    Args:
        text: Raw text.
        values: Values to redact, longest first.

    Returns:
        Redacted text.
    """
    out = str(text or "")
    for value in sorted({str(v) for v in values if str(v)}, key=len, reverse=True):
        out = out.replace(value, "***")
    return out


def _secrets_in_value(value: Any) -> set[str]:
    """Return credential-looking values nested in a parsed JSON value."""
    if isinstance(value, str):
        return command_secrets(value)
    if isinstance(value, Mapping):
        found: set[str] = set()
        for key, item in value.items():
            found |= _secrets_in_value(key)
            found |= _secrets_in_value(item)
        return found
    if isinstance(value, (list, tuple)):
        found = set()
        for item in value:
            found |= _secrets_in_value(item)
        return found
    return set()


def scrub_tree(root: Path) -> int:
    """Redact embedded command secrets from a local artefact tree.

    Every credential-looking value found in a stored ``command`` field is
    removed from every text artefact under ``root`` afterwards, so a
    benchmark transcript never keeps a payload password it executed with.

    Args:
        root: Directory to scrub in place.

    Returns:
        Number of files changed.
    """
    base = Path(root)
    if not base.is_dir():
        return 0
    suffixes = TEXT_SUFFIXES | {".md", ".yaml", ".yml"}
    files = [
        path
        for path in base.rglob("*")
        if path.is_file() and not path.is_symlink() and path.suffix.lower() in suffixes
    ]
    secrets: set[str] = set()
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for line in lines:
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError:
                secrets |= command_secrets(text)
                continue
            secrets |= _secrets_in_value(row)
    if not secrets:
        return 0
    changed = 0
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        updated = redact_values(mask_secrets(text), secrets)
        if updated != text:
            path.write_text(updated, encoding="utf-8")
            changed += 1
    return changed
