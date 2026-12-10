"""External read-only asset overlays for addons, playbooks and manifests.

Operator-distilled YAML stays outside the repository (typically on the
heavy-asset storage root) while the framework loads it exactly like the
shipped catalogue. The primary repository directory is always first, so
a local file can never silently shadow a shipped one with the same name.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Mapping
from pathlib import Path

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent

ENV_ADDON_DIRS = "LAZYOWN_ADDON_DIRS"
ENV_PLAYBOOK_DIRS = "LAZYOWN_PLAYBOOK_DIRS"
ENV_VERB_MANIFESTS = "LAZYOWN_VERB_MANIFESTS"

_PRIMARY_ADDONS = REPO_ROOT / "lazyaddons"
_PRIMARY_PLAYBOOKS = REPO_ROOT / "playbooks"
_PRIMARY_MANIFESTS = REPO_ROOT / "config" / "verb_manifests.yaml"


def _resolve(raw: str | Path) -> Path:
    path = Path(str(raw)).expanduser()
    return path if path.is_absolute() else REPO_ROOT / path


def _split_env(name: str) -> list[str]:
    raw = str(os.environ.get(name, "") or "").strip()
    if not raw:
        return []
    return [item for item in raw.split(os.pathsep) if item.strip()]


def _merged(primary: Path, extras: list[str]) -> list[Path]:
    out: list[Path] = [primary]
    seen = {str(primary.resolve()) if primary.exists() else str(primary)}
    for raw in extras:
        candidate = _resolve(raw)
        key = str(candidate.resolve()) if candidate.exists() else str(candidate)
        if key in seen:
            continue
        seen.add(key)
        out.append(candidate)
    return out


def _configured(key: str) -> list[str]:
    try:
        from modules import orchestrator_config
    except ImportError:
        return []
    return list(orchestrator_config.overlay_config().get(key, []))


def checksum_policy() -> dict[str, str]:
    """Return the configured overlay path to SHA-256 digest policy.

    Returns:
        Lower-case digests keyed by the path spelling from the profile;
        empty when integrity checking is not configured.
    """
    try:
        from modules import orchestrator_config
    except ImportError:
        return {}
    raw = orchestrator_config.overlay_checksums()
    return {str(key).strip(): str(value).strip().lower() for key, value in raw.items() if str(key).strip()}


def sha256_file(path: Path) -> str:
    """Return the hex SHA-256 digest of one file."""
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def integrity_ok(path: Path, policy: Mapping[str, str] | None = None) -> bool:
    """Verify one overlay file against the configured digest policy.

    Checking is opt-in per file: a policy only constrains the paths it
    names, so operators can pin the critical overlays without hashing the
    whole catalogue. Both the literal and the resolved path are matched.
    A configured file that is missing or mismatched fails closed, and the
    reason is logged at warning level so a poisoned overlay is never
    silently used.

    Args:
        path: Overlay file about to be read.
        policy: Digest mapping override; loaded from configuration when
            omitted.

    Returns:
        True when the file is unconstrained or matches its digest.
    """
    rules = checksum_policy() if policy is None else dict(policy)
    if not rules:
        return True
    candidate = Path(path)
    expected = rules.get(str(candidate))
    if expected is None:
        try:
            expected = rules.get(str(candidate.resolve()))
        except OSError:
            expected = None
    if expected is None:
        return True
    try:
        actual = sha256_file(candidate)
    except OSError as exc:
        log.warning("overlay integrity: cannot read %s (%s); skipping it", candidate, exc)
        return False
    if actual != expected:
        log.warning(
            "overlay integrity: %s does not match the configured SHA-256; skipping it",
            candidate,
        )
        return False
    return True


def corpus_campaign_dirs(child: str) -> list[Path]:
    """Return existing per-campaign overlay directories on the corpus root.

    Args:
        child: Overlay family (``lazyaddons``, ``playbooks``,
            ``verb_manifests`` or ``chains``).

    Returns:
        Ordered directories; empty when the corpus is not configured.
    """
    try:
        from modules.reference_corpus import reference_root
    except ImportError:
        return []
    root = reference_root()
    if not root:
        return []
    base = Path(root) / "derived" / "campaigns"
    if not base.is_dir():
        return []
    return [entry / child for entry in sorted(base.iterdir()) if entry.is_dir() and (entry / child).is_dir()]


def corpus_manifest_files() -> list[Path]:
    """Return every verb-manifest fragment written by campaign distillation.

    Returns:
        Ordered YAML files; empty when none exist.
    """
    files: list[Path] = []
    for directory in corpus_campaign_dirs("verb_manifests"):
        files.extend(sorted(directory.glob("*.yaml")))
    return files


def addon_dirs(primary: Path | str | None = None) -> list[Path]:
    """Return every lazyaddon directory, primary first.

    Args:
        primary: Directory override; the repository catalogue by default.

    Returns:
        Ordered directories from ``LAZYOWN_ADDON_DIRS`` and
        ``orchestrator.overlays.addon_dirs``.
    """
    base = _resolve(primary) if primary is not None else _PRIMARY_ADDONS
    extras = _split_env(ENV_ADDON_DIRS) + _configured("addon_dirs")
    return _merged(base, extras + [str(path) for path in corpus_campaign_dirs("lazyaddons")])


def playbook_dirs(primary: Path | str | None = None) -> list[Path]:
    """Return every playbook directory, primary first.

    Args:
        primary: Directory override; the repository playbooks by default.

    Returns:
        Ordered directories from ``LAZYOWN_PLAYBOOK_DIRS`` and
        ``orchestrator.overlays.playbook_dirs``.
    """
    base = _resolve(primary) if primary is not None else _PRIMARY_PLAYBOOKS
    extras = _split_env(ENV_PLAYBOOK_DIRS) + _configured("playbook_dirs")
    return _merged(base, extras + [str(path) for path in corpus_campaign_dirs("playbooks")])


def verb_manifest_files(primary: Path | str | None = None) -> list[Path]:
    """Return every verb-manifest file, primary first.

    Args:
        primary: File override; the repository manifest by default.

    Returns:
        Ordered files from ``LAZYOWN_VERB_MANIFESTS`` and
        ``orchestrator.overlays.verb_manifest_files``.
    """
    base = _resolve(primary) if primary is not None else _PRIMARY_MANIFESTS
    extras = _split_env(ENV_VERB_MANIFESTS) + _configured("verb_manifest_files")
    return _merged(base, extras + [str(path) for path in corpus_manifest_files()])
