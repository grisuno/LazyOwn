"""External read-only asset overlays for addons, playbooks and manifests.

Operator-distilled YAML stays outside the repository (typically on the
heavy-asset storage root) while the framework loads it exactly like the
shipped catalogue. The primary repository directory is always first, so
a local file can never silently shadow a shipped one with the same name.
"""

from __future__ import annotations

import os
from pathlib import Path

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

        return list(orchestrator_config.overlay_config().get(key, []))
    except Exception:
        return []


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

        root = reference_root()
    except Exception:
        return []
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
