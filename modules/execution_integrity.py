"""Execution-integrity ledger and fact provenance guard.

Transfers the APEXA execution-integrity contract to LazyOwn: a result may
only become an observation (fact) when it is bound to a recorded tool or
command execution with a successful status, a captured output digest and a
matching artifact digest. Narrative model output is never evidence by itself.

The ledger is append-only JSONL under ``sessions/execution_ledger.jsonl``;
fact stores write a provenance sidecar binding the facts file hash to the
verified source artifact hashes. Verification always compares stored
digests with the current bytes and fails closed on missing or mismatched
records.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import secrets
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from core.atomic_store import append_jsonl, file_lock, load_json, read_jsonl, save_json
from core.credential_source import redact_known_text
from core.text import redact_command_line

SCHEMA = "execution-integrity/v1"
FACT_SCHEMA = "fact-provenance/v1"
LEDGER_FILENAME = "execution_ledger.jsonl"
LEDGER_SEGMENT_GLOB = "execution_ledger.*.jsonl"
MAX_LEDGER_BYTES = 8 * 1024 * 1024
MAX_ARTIFACTS = 24
MAX_OUTPUT_CHARS = 200_000
HASH_CHUNK = 1024 * 1024

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SESSIONS_DIR = ROOT / "sessions"

_REDIRECT_RE = re.compile(r"(?:>>?|\btee\s+(?:-a\s+)?)\s*(?P<path>[^\s;&|<>]+)")
_NMAP_OUT_RE = re.compile(r"(?:^|\s)(?:-oX|-oN|-oG|-oS|-oA)\s+(?P<path>[^\s;&|]+)")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_NMAP_HEADS = ("nmap", "lazynmap", "masscan", "lazymasscan", "rustscan")
_QUOTES = "'\""


def _sessions_root(sessions_dir: str | Path | None = None) -> Path:
    """Resolve the sessions root used by ledger and artifact checks."""
    if sessions_dir is None:
        return DEFAULT_SESSIONS_DIR
    return Path(sessions_dir)


def ledger_path(sessions_dir: str | Path | None = None) -> Path:
    """Return the active execution ledger path for a sessions directory."""
    return _sessions_root(sessions_dir) / LEDGER_FILENAME


def ledger_paths(sessions_dir: str | Path | None = None) -> list[Path]:
    """Return ledger segments oldest-first plus the active JSONL file."""
    base = ledger_path(sessions_dir)
    segments = sorted(base.parent.glob(LEDGER_SEGMENT_GLOB)) if base.parent.is_dir() else []
    paths = [path for path in segments if path.is_file()]
    if base.is_file():
        paths.append(base)
    return paths


def _read_ledger_rows(sessions_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """Read every ledger segment in chronological order."""
    rows: list[dict[str, Any]] = []
    for path in ledger_paths(sessions_dir):
        rows.extend(read_jsonl(path))
    return rows


def fact_provenance_path(facts_path: str | Path) -> Path:
    """Return the sidecar provenance path for one fact-store JSON file."""
    path = Path(facts_path)
    return path.with_name(f"{path.stem}.provenance.json")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.file_digest(io.BytesIO(data), "sha256").hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(HASH_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_artifact(candidate: str | Path) -> Path | None:
    text = str(candidate or "").strip().strip(_QUOTES)
    if not text:
        return None
    path = Path(text)
    if not path.is_absolute():
        local = Path.cwd() / path
        rooted = ROOT / path
        path = local if local.exists() else rooted
    try:
        return path.resolve()
    except OSError:
        return None


def _contained(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _extract_artifact_candidates(
    command: str,
    *,
    sessions_dir: Path,
    target: str = "",
) -> list[Path]:
    """Return existing artifact paths referenced by a command or convention."""
    text = str(command or "")
    candidates: list[Path] = []
    for match in _REDIRECT_RE.finditer(text):
        candidates.append(Path(match.group("path").strip(_QUOTES)))
    for match in _NMAP_OUT_RE.finditer(text):
        raw = match.group("path").strip(_QUOTES)
        if not raw:
            continue
        option = match.group(0).strip().split()[0]
        if option == "-oA":
            base = Path(raw)
            for suffix in (".nmap", ".xml", ".gnmap"):
                candidates.append(Path(f"{base}{suffix}"))
            candidates.append(base)
        else:
            candidates.append(Path(raw))
    lower = text.lower()
    if any(head in lower.split() or head in lower for head in _NMAP_HEADS):
        hosts = list(dict.fromkeys(_IPV4_RE.findall(text)))
        if target:
            hosts.append(str(target))
        for host in hosts[:4]:
            sessions = sessions_dir
            candidates.extend(
                [
                    sessions / f"scan_{host}.nmap.xml",
                    sessions / f"scan_{host}.nmap",
                    sessions / f"vulns_{host}.nmap.xml",
                ]
            )
    found: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        resolved = _resolve_artifact(candidate)
        if resolved is None or not resolved.is_file() or not _contained(resolved, sessions_dir):
            continue
        key = str(resolved)
        if key in seen:
            continue
        seen.add(key)
        found.append(resolved)
        if len(found) >= MAX_ARTIFACTS:
            break
    return found


def _artifact_rows(paths: Sequence[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in paths:
        try:
            stat = path.stat()
            digest = _sha256_file(path)
        except OSError:
            continue
        rows.append(
            {
                "path": str(path),
                "sha256": digest,
                "size": int(stat.st_size),
                "mtime_ns": int(stat.st_mtime_ns),
            }
        )
    return rows


def _redact_command(command: str, sessions_dir: Path | None = None) -> str:
    """Redact credential-bearing arguments before persisting a command."""
    raw = str(command or "")
    masked = redact_command_line(raw)
    masked = re.sub(
        r"""(?i)(\s(?:-p|--password|--pass|--hashes|-hashes|-H)\s+)(?:'[^']*'|"[^"]*"|\S+)""",
        r"\1***",
        masked,
    )
    masked = re.sub(
        r"""(?i)((?:--password|--pass|--hashes)\s*=\s*)(?:'[^']*'|"[^"]*"|\S+)""",
        r"\1***",
        masked,
    )
    try:
        return redact_known_text(masked, sessions_dir=sessions_dir)[:4000]
    except Exception:
        return masked[:4000]


def _append_ledger(path: Path, record: dict[str, Any]) -> bool:
    """Append one record under a cross-process lock, rotating by segment size."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    try:
        with file_lock(path):
            if path.is_file() and path.stat().st_size >= MAX_LEDGER_BYTES:
                segment = path.with_name(f"execution_ledger.{time.time_ns()}.jsonl")
                os.replace(path, segment)
                os.chmod(segment, 0o600)
            written = append_jsonl(path, [record])
            if written != 1:
                return False
            os.chmod(path, 0o600)
        return True
    except OSError:
        return False


def record_execution(
    command: str,
    *,
    tool: str = "run_command",
    source: str = "loop",
    ok: bool | None = None,
    exit_code: int | None = None,
    output: str = "",
    artifacts: Sequence[str | Path] | None = None,
    sessions_dir: str | Path | None = None,
    task_id: str = "",
    target: str = "",
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Append one execution record and return it; never raises.

    Args:
        command: Executed command line or tool invocation label.
        tool: Tool or surface that ran.
        source: Execution origin (``loop``, ``chain``, ``process``, ``mcp``).
        ok: Whether the execution succeeded; inferred from ``exit_code`` when
            omitted (``None`` counts as unknown and is treated as failure).
        exit_code: Process exit status when available.
        output: Captured output text (hashed only, never stored raw).
        artifacts: Explicit artifact paths; existing command-referenced
            artifacts are added automatically.
        sessions_dir: Sessions root; defaults to ``<repo>/sessions``.
        task_id: Owning loop task, if any.
        target: Target address, if known.
        metadata: Optional bounded extra mapping.

    Returns:
        The persisted record, or ``None`` when persistence failed.
    """
    try:
        sessions = _sessions_root(sessions_dir)
        if ok is None:
            ok = exit_code == 0 if exit_code is not None else False
        raw_command = str(command or "")[:4000]
        command_text = _redact_command(raw_command, sessions_dir=sessions)
        output_text = str(output or "")[:MAX_OUTPUT_CHARS]
        explicit: list[Path] = []
        for item in artifacts or ():
            resolved = _resolve_artifact(item)
            if resolved is not None and resolved.is_file():
                explicit.append(resolved)
        candidates = _extract_artifact_candidates(raw_command, sessions_dir=sessions, target=str(target or ""))
        selected: list[Path] = []
        seen: set[str] = set()
        for path in [*explicit, *candidates]:
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if not _contained(resolved, sessions) or not resolved.is_file():
                continue
            key = str(resolved)
            if key in seen:
                continue
            seen.add(key)
            selected.append(resolved)
            if len(selected) >= MAX_ARTIFACTS:
                break
        record = {
            "schema": SCHEMA,
            "id": secrets.token_hex(8),
            "ts": time.time(),
            "tool": str(tool or "unknown")[:120],
            "source": str(source or "unknown")[:80],
            "command": command_text,
            "command_sha256": _sha256_bytes(raw_command.encode("utf-8", errors="replace")),
            "command_redacted": command_text != raw_command,
            "target": str(target or "")[:200],
            "task_id": str(task_id or "")[:120],
            "ok": bool(ok),
            "exit_code": exit_code if isinstance(exit_code, int) else None,
            "executed": True,
            "output_sha256": _sha256_bytes(output_text.encode("utf-8", errors="replace")),
            "output_chars": len(output_text),
            "artifacts": _artifact_rows(selected),
            "metadata": {
                str(key): _redact_command(str(value), sessions_dir=sessions)[:500] if isinstance(value, str) else value
                for key, value in dict(metadata or {}).items()
            },
        }
        if not _append_ledger(ledger_path(sessions), record):
            return None
        return record
    except Exception:
        return None


def record_manual_execution(
    artifacts: Sequence[str | Path] | None,
    *,
    command: str = "manual operator execution",
    tool: str = "manual_scan",
    target: str = "",
    note: str = "",
    attested_by: str = "operator",
    sessions_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    """Record an operator-attested manual execution for fact provenance.

    This is the explicit audited path for commands the operator ran by hand
    outside the loop/CLI ledger: it appends a ledger row (``source=manual``,
    ``metadata.manual=true``, attestation note) binding the current artifact
    digests. Later tampering still fails provenance verification because the
    stored SHA-256 must match the file bytes.

    Args:
        artifacts: One or more artifact paths inside ``sessions_dir``.
        command: Command line or description of what the operator ran.
        tool: Tool label (for example ``nmap``).
        target: Target address when known.
        note: Short operator attestation note.
        attested_by: Attesting operator identity label.
        sessions_dir: Sessions root; defaults to ``<repo>/sessions``.

    Returns:
        The persisted ledger record, or ``None`` when no valid contained
        artifact was supplied or persistence failed.
    """
    try:
        sessions = _sessions_root(sessions_dir)
        selected = []
        for item in artifacts or ():
            resolved = _resolve_artifact(item)
            if resolved is not None and resolved.is_file() and _contained(resolved, sessions):
                selected.append(resolved)
        if not selected:
            return None
        return record_execution(
            str(command or "manual operator execution"),
            tool=str(tool or "manual_scan"),
            source="manual",
            ok=True,
            exit_code=0,
            artifacts=selected,
            sessions_dir=sessions,
            target=str(target or ""),
            metadata={
                "manual": True,
                "attested": True,
                "attested_by": str(attested_by or "operator")[:80],
                "note": str(note or "")[:240],
            },
        )
    except Exception:
        return None


def recent_executions(
    *,
    limit: int = 50,
    sessions_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return the newest execution records first."""
    rows = _read_ledger_rows(sessions_dir)
    rows.reverse()
    return rows[: max(1, int(limit or 50))]


def artifact_provenance(
    path: str | Path,
    *,
    sessions_dir: str | Path | None = None,
    require_ok: bool = True,
) -> dict[str, Any] | None:
    """Return the matching execution record for an artifact, else ``None``.

    The artifact must still exist with the exact SHA-256 recorded at
    execution time, and the linked execution must have succeeded when
    ``require_ok`` is true.
    """
    sessions = _sessions_root(sessions_dir)
    candidate = _resolve_artifact(path)
    if candidate is None or not candidate.is_file() or not _contained(candidate, sessions):
        return None
    try:
        digest = _sha256_file(candidate)
    except OSError:
        return None
    key = str(candidate)
    for row in reversed(_read_ledger_rows(sessions_dir)):
        if require_ok and not row.get("ok"):
            continue
        for artifact in row.get("artifacts") or []:
            if not isinstance(artifact, Mapping):
                continue
            if str(artifact.get("path", "")) != key:
                continue
            if str(artifact.get("sha256", "")) != digest:
                continue
            return dict(row)
    return None


def provenance_summary(path: str | Path, *, sessions_dir: str | Path | None = None) -> dict[str, Any]:
    """Return a compact operator view of one artifact's provenance."""
    record = artifact_provenance(path, sessions_dir=sessions_dir)
    if record is None:
        return {"verified": False, "path": str(path)}
    return {
        "verified": True,
        "path": str(Path(path).resolve()),
        "execution_id": record.get("id", ""),
        "tool": record.get("tool", ""),
        "source": record.get("source", ""),
        "task_id": record.get("task_id", ""),
        "ok": bool(record.get("ok")),
        "sha256": record.get("command_sha256", ""),
    }


def save_fact_provenance(
    facts_path: str | Path,
    facts_bytes: bytes,
    sources: Mapping[str, Mapping[str, Any]],
) -> Path:
    """Persist the facts-file hash plus verified source proofs atomically."""
    target = fact_provenance_path(facts_path)
    payload = {
        "schema": FACT_SCHEMA,
        "generated_at": time.time(),
        "facts_sha256": _sha256_bytes(facts_bytes),
        "sources": {str(key): dict(value) for key, value in sources.items()},
    }
    save_json(target, payload)
    return target


def _sidecar_sources(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    sources = payload.get("sources")
    if not isinstance(sources, Mapping):
        return rows
    for source, proof in sources.items():
        if not isinstance(proof, Mapping):
            continue
        digest = str(proof.get("sha256", "") or "")
        if source and digest:
            rows.append((str(source), digest))
    return rows


def verify_fact_store(
    facts_path: str | Path,
    *,
    sessions_dir: str | Path | None = None,
) -> tuple[bool, str]:
    """Verify a policy-facts file against its provenance sidecar and ledger.

    Returns:
        ``(ok, reason)``; reason is empty when the whole chain verifies.
    """
    path = Path(facts_path)
    if not path.is_file():
        return False, "facts file missing"
    sidecar_path = fact_provenance_path(path)
    sidecar = load_json(sidecar_path, {})
    if not isinstance(sidecar, Mapping) or sidecar.get("schema") != FACT_SCHEMA:
        return False, "facts provenance sidecar missing or invalid"
    try:
        current = _sha256_file(path)
    except OSError as exc:
        return False, f"facts file unreadable: {exc}"
    if current != str(sidecar.get("facts_sha256", "")):
        return False, "facts file changed after provenance was recorded"
    sources = _sidecar_sources(sidecar)
    if not sources:
        return False, "no verified source artifacts recorded"
    sessions = _sessions_root(sessions_dir)
    for source, expected_digest in sources:
        source_path = _resolve_artifact(source)
        if source_path is None or not source_path.is_file() or not _contained(source_path, sessions):
            return False, f"source artifact missing: {source}"
        try:
            actual = _sha256_file(source_path)
        except OSError as exc:
            return False, f"source unreadable: {source}: {exc}"
        if actual != expected_digest:
            return False, f"source artifact changed: {source}"
        record = artifact_provenance(source_path, sessions_dir=sessions)
        if record is None:
            return False, f"source artifact has no execution record: {source}"
    return True, ""


_PROCESS_OBSERVER_REGISTERED = False


def _record_process_execution(command: str, exit_code: int | None, output: str) -> None:
    """Record one ``core.process.run_command`` execution in the ledger."""
    record_execution(
        command,
        tool="shell",
        source="process",
        ok=exit_code == 0,
        exit_code=exit_code,
        output=output,
    )


def register_process_observer() -> bool:
    """Bind the shell execution observer to ``core.process`` once.

    Returns:
        True when this call installed the observer, False when already bound
        or when the bottom layer is unavailable.
    """
    global _PROCESS_OBSERVER_REGISTERED
    if _PROCESS_OBSERVER_REGISTERED:
        return False
    try:
        from core.process import register_execution_observer

        register_execution_observer(_record_process_execution)
    except Exception:
        return False
    _PROCESS_OBSERVER_REGISTERED = True
    return True


def parse_provenance_from_env() -> bool:
    """Return whether fact provenance enforcement is enabled by default."""
    raw = os.environ.get("LAZYOWN_FACT_PROVENANCE", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


__all__ = [
    "DEFAULT_SESSIONS_DIR",
    "FACT_SCHEMA",
    "LEDGER_FILENAME",
    "SCHEMA",
    "artifact_provenance",
    "fact_provenance_path",
    "ledger_paths",
    "ledger_path",
    "parse_provenance_from_env",
    "provenance_summary",
    "recent_executions",
    "record_execution",
    "record_manual_execution",
    "register_process_observer",
    "save_fact_provenance",
    "verify_fact_store",
]


register_process_observer()
