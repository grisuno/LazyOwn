#!/usr/bin/env python3
"""Sync the external attack-intelligence repositories the framework consumes.

Clones each registered source into a temporary staging directory, removes
every ``.git`` trace to avoid mixed-repository contamination, then replaces
the canonical destination under ``external/.exploit/`` with the fresh
working tree through a rename swap (the destination is never half-deleted).

Every canonical destination carries a ``.lazyown_source.json`` provenance
manifest with the full pinned commit, so a two-runs-apart gym trace can be
reproduced with ``--pin <source>=<commit>`` instead of trusting a printed
short hash.

Registered consumers:

- ``atomic-red-team``: redcanaryco/atomic-red-team, consumed by
  ``modules/atomic_resolver.py`` and ``modules/atomic_cli.py`` from
  ``external/.exploit/atomic-red-team/atomics``.
- ``mitre``: mitre-attack/attack-stix-data, consumed by
  ``modules/playbook_engine.py`` (STIX2 technique catalogue) from
  ``external/.exploit/mitre``.

Usage:
    python3 modules/external_sync.py
    python3 modules/external_sync.py --source atomic-red-team
    python3 modules/external_sync.py --source mitre --refresh-existing
    python3 modules/external_sync.py --source mitre --pin mitre=abc1234
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

SOURCES: dict[str, dict[str, str]] = {
    "atomic-red-team": {
        "repo": "https://github.com/redcanaryco/atomic-red-team.git",
        "subdir": "atomic-red-team",
        "validate_subdir": "atomics",
        "validate_pattern": "*.yaml",
    },
    "mitre": {
        "repo": "https://github.com/mitre-attack/attack-stix-data.git",
        "subdir": "mitre",
        "validate_subdir": "enterprise-attack",
        "validate_pattern": "*.json",
    },
}
PROVENANCE_FILE = ".lazyown_source.json"
CLONE_TIMEOUT = 900
_REF_RE = re.compile(r"\A[0-9a-fA-F]{7,40}\Z")


def repo_root() -> Path:
    """Return the LazyOwn repository root derived from this file location.

    Returns:
        Repository root path (parent of the ``modules/`` directory).
    """
    return Path(__file__).resolve().parent.parent


def canonical_dest(subdir: str) -> Path:
    """Return the canonical external destination for a source.

    Args:
        subdir: Source subdirectory under ``external/.exploit``.

    Returns:
        ``<repo>/external/.exploit/<subdir>`` path.
    """
    return repo_root() / "external" / ".exploit" / subdir


def run(argv: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run a subprocess capturing output as text without raising.

    Args:
        argv: Command and arguments to execute.
        cwd: Optional working directory.

    Returns:
        Completed process handle with captured stdout and stderr.
    """
    return subprocess.run(argv, cwd=str(cwd) if cwd else None, capture_output=True, text=True, check=False)


def ensure_git_available() -> None:
    """Abort with a clear message when the git binary is missing.

    Raises:
        SystemExit: Always raised with code 1 when git is not on PATH.
    """
    if shutil.which("git") is None:
        print("ERROR: git binary not found on PATH.", file=sys.stderr)
        raise SystemExit(1)


def clone_source(repo: str, staging: Path, ref: str = "") -> tuple[Path, str]:
    """Shallow-clone the source repository into the staging directory.

    Args:
        repo: Git URL of the source repository.
        staging: Empty staging directory that receives the clone.
        ref: Optional commit hash to pin; validated against a hex-only
            allowlist before it reaches any git argument.

    Returns:
        Tuple of the cloned tree path and its full HEAD commit hash.

    Raises:
        SystemExit: Raised with code 1 when the clone fails or the ref is
            not a commit hash.
    """
    tree = staging / "repo"
    if ref and not _REF_RE.match(ref):
        print(f"ERROR: refusing non-commit ref {ref!r}.", file=sys.stderr)
        raise SystemExit(1)
    if ref:
        steps = (
            (["git", "init", str(tree)], None),
            (["git", "-C", str(tree), "remote", "add", "origin", repo], None),
            (["git", "-C", str(tree), "fetch", "--depth", "1", "origin", ref], None),
            (["git", "-C", str(tree), "checkout", "--detach", "FETCH_HEAD"], None),
        )
        for argv, cwd in steps:
            proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False, timeout=CLONE_TIMEOUT)
            if proc.returncode != 0:
                print(f"ERROR: git fetch of {ref} failed for {repo}.", file=sys.stderr)
                print(proc.stderr.strip()[-500:], file=sys.stderr)
                raise SystemExit(1)
    else:
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", repo, str(tree)],
            capture_output=True,
            text=True,
            check=False,
            timeout=CLONE_TIMEOUT,
        )
        if proc.returncode != 0 or not tree.is_dir():
            print(f"ERROR: git clone failed for {repo}.", file=sys.stderr)
            print(proc.stderr.strip()[-500:], file=sys.stderr)
            raise SystemExit(1)
    head = run(["git", "-C", str(tree), "rev-parse", "HEAD"])
    commit = head.stdout.strip()
    if not _REF_RE.match(commit) or len(commit) != 40:
        print(f"ERROR: could not resolve a full HEAD commit for {repo}.", file=sys.stderr)
        raise SystemExit(1)
    return tree, commit


def strip_git_traces(tree: Path) -> int:
    """Remove every .git file or directory under the staged tree.

    Args:
        tree: Staged working tree to clean.

    Returns:
        Number of .git traces removed.
    """
    removed = 0
    for candidate in list(tree.rglob(".git")):
        if candidate.is_dir() and not candidate.is_symlink():
            shutil.rmtree(candidate, ignore_errors=True)
        else:
            candidate.unlink(missing_ok=True)
        removed += 1
    return removed


def validate_tree(tree: Path, spec: dict[str, str]) -> int:
    """Validate that the staged tree holds the expected artefacts.

    Args:
        tree: Staged clean tree to inspect.
        spec: Source specification with ``validate_subdir`` and
            ``validate_pattern``.

    Returns:
        Number of matching files found.

    Raises:
        SystemExit: Raised with code 1 when the expected subset is missing.
    """
    probe = tree / spec["validate_subdir"] if spec["validate_subdir"] else tree
    if not probe.is_dir():
        print(f"ERROR: staged tree is missing {spec['validate_subdir']}/.", file=sys.stderr)
        raise SystemExit(1)
    total = sum(1 for path in probe.rglob(spec["validate_pattern"]) if path.is_file())
    if total == 0:
        print(
            f"ERROR: staged tree holds no {spec['validate_pattern']} files under {spec['validate_subdir'] or '.'}/.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    return total


def normalize_repo(url: str) -> str:
    """Return a comparable form of a git URL (trailing slash and .git dropped)."""
    return str(url or "").strip().rstrip("/").removesuffix(".git")


def provenance_path(dest: Path) -> Path:
    """Return the provenance manifest path for a canonical destination."""
    return dest / PROVENANCE_FILE


def read_provenance(dest: Path) -> dict[str, str]:
    """Read a provenance manifest, returning an empty mapping when unusable."""
    try:
        data = json.loads(provenance_path(dest).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def write_provenance(dest: Path, payload: dict[str, object]) -> None:
    """Write a provenance manifest into the staged destination tree."""
    path = provenance_path(dest)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def replace_dest(src: Path, dest: Path, expected: str, provenance: dict[str, object]) -> None:
    """Atomically replace the destination with the staged tree contents.

    The staged tree is copied to a sibling, the old destination is renamed
    aside, the staged sibling becomes the destination, and only then is the
    old tree deleted. A failure anywhere before the final swap leaves the
    old destination untouched.

    Args:
        src: Staged clean tree acting as the source.
        dest: Destination directory to replace.
        expected: Expected destination directory name guard.
        provenance: Manifest written into the destination before the swap.

    Raises:
        SystemExit: Raised with code 1 when the destination name guard fails.
        OSError: Propagated when a filesystem operation fails; the backup
            is restored before propagation when the swap itself fails.
    """
    if dest.name != expected:
        print(f"ERROR: refusing to replace unexpected destination {dest}.", file=sys.stderr)
        raise SystemExit(1)
    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    suffix = f"{os.getpid()}"
    staged = parent / f".{dest.name}.new-{suffix}"
    backup = parent / f".{dest.name}.old-{suffix}"
    for leftover in (staged, backup):
        if leftover.exists():
            shutil.rmtree(leftover)
    shutil.copytree(src, staged)
    write_provenance(staged, provenance)
    swapped = False
    try:
        if dest.exists():
            dest.rename(backup)
            swapped = True
        staged.rename(dest)
    except OSError:
        if swapped and backup.exists() and not dest.exists():
            backup.rename(dest)
        raise
    if backup.exists():
        shutil.rmtree(backup)


def remote_head(repo: str) -> str:
    """Return the upstream HEAD commit, or an empty string when unreachable."""
    proc = run(["git", "ls-remote", repo, "HEAD"])
    fields = proc.stdout.split()
    commit = fields[0] if fields else ""
    return commit if len(commit) == 40 and _REF_RE.match(commit) else ""


def refresh_existing_clone(path: Path, repo: str) -> bool:
    """Skip a re-clone when the provenance manifest pins the upstream HEAD.

    Canonical destinations have had ``.git`` stripped, so the old
    ``git -C <dest> pull`` path could never succeed. The manifest is now the
    source of truth: a pinned checkout is left alone, an unchanged upstream
    HEAD is a no-op, and a moved HEAD falls back to a fresh staged clone.

    Args:
        path: Canonical destination to inspect.
        repo: Expected upstream repository URL.

    Returns:
        True when the existing tree is already up to date.
    """
    manifest = read_provenance(path)
    if not manifest:
        return False
    if normalize_repo(manifest.get("repo", "")) != normalize_repo(repo):
        print(f"SKIP {path}: provenance repo does not match {repo}.", file=sys.stderr)
        return False
    pin = str(manifest.get("ref", "") or "")
    if pin:
        print(f"OK {path}: pinned to {manifest.get('commit', '')[:12]}.")
        return True
    head = remote_head(repo)
    if not head:
        return False
    commit = str(manifest.get("commit", "") or "")
    if head == commit:
        print(f"OK {path}: unchanged at {head[:12]}.")
        return True
    print(f"SKIP {path}: upstream moved {commit[:12]} -> {head[:12]}; re-clone required.", file=sys.stderr)
    return False


def sync_source(name: str, refresh_existing: bool, pin: str = "") -> bool:
    """Sync one registered source into its canonical destination.

    Args:
        name: Registered source key in ``SOURCES``.
        refresh_existing: When True, skip work when the manifest pins the
            exact upstream HEAD already present at the destination.
        pin: Optional commit hash to reproduce a previous sync.

    Returns:
        True on success, False on failure.
    """
    spec = SOURCES[name]
    dest = canonical_dest(spec["subdir"])
    if pin and not _REF_RE.match(pin):
        print(f"ERROR: refusing non-commit pin {pin!r} for {name}.", file=sys.stderr)
        raise SystemExit(1)
    if refresh_existing and not pin and refresh_existing_clone(dest, spec["repo"]):
        return True
    with tempfile.TemporaryDirectory(prefix="lazyown_ext_") as tmp:
        staging = Path(tmp)
        tree, head = clone_source(spec["repo"], staging, ref=pin)
        strip_git_traces(tree)
        total = validate_tree(tree, spec)
        provenance = {
            "source": name,
            "repo": spec["repo"],
            "commit": head,
            "ref": pin,
            "artefacts": total,
            "synced_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        replace_dest(tree, dest, spec["subdir"], provenance)
    print(f"OK {name} -> {dest} ({head[:12]}, {total} artefacts).")
    return True


def main() -> int:
    """Sync every registered source or the explicitly requested ones.

    Returns:
        Process exit code: 0 on success, 1 on failure.
    """
    parser = argparse.ArgumentParser(description="Sync external attack-intelligence repositories.")
    parser.add_argument(
        "--source", action="append", choices=sorted(SOURCES), help="Sync only this source (repeatable)."
    )
    parser.add_argument(
        "--refresh-existing", action="store_true", help="Skip work when the pinned commit is already deployed."
    )
    parser.add_argument(
        "--pin",
        action="append",
        metavar="SOURCE=COMMIT",
        help="Reproduce a previous sync by commit hash (repeatable).",
    )
    args = parser.parse_args()
    pins: dict[str, str] = {}
    for item in args.pin or []:
        name, separator, commit = item.partition("=")
        if not separator or name not in SOURCES or not _REF_RE.match(commit):
            parser.error(f"invalid --pin {item!r}; expected SOURCE=COMMIT with a 7-40 hex commit")
        pins[name] = commit
    ensure_git_available()
    names = args.source or sorted(SOURCES)
    failures = 0
    for name in names:
        try:
            if not sync_source(name, args.refresh_existing, pins.get(name, "")):
                failures += 1
        except SystemExit:
            failures += 1
    if failures:
        print(f"ERROR: {failures} source(s) failed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
