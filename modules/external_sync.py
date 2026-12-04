#!/usr/bin/env python3
"""Sync the external attack-intelligence repositories the framework consumes.

Clones each registered source into a temporary staging directory, removes
every ``.git`` trace to avoid mixed-repository contamination, then replaces
the canonical destination under ``external/.exploit/`` with the fresh
working tree.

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
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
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
        "validate_subdir": "",
        "validate_pattern": "*.json",
    },
}
CLONE_TIMEOUT = 900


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


def clone_source(repo: str, staging: Path) -> tuple[Path, str]:
    """Shallow-clone the source repository into the staging directory.

    Args:
        repo: Git URL of the source repository.
        staging: Empty staging directory that receives the clone.

    Returns:
        Tuple of the cloned tree path and its HEAD commit hash.

    Raises:
        SystemExit: Raised with code 1 when the clone fails.
    """
    tree = staging / "repo"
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
    head = run(["git", "rev-parse", "--short", "HEAD"], cwd=tree)
    return tree, head.stdout.strip()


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
    total = sum(1 for _ in probe.glob(spec["validate_pattern"]))
    if total == 0:
        print(f"ERROR: staged tree holds no {spec['validate_pattern']} files.", file=sys.stderr)
        raise SystemExit(1)
    return total


def replace_dest(src: Path, dest: Path, expected: str) -> None:
    """Atomically replace the destination with the staged tree contents.

    Args:
        src: Staged clean tree acting as the source.
        dest: Destination directory to replace.
        expected: Expected destination directory name guard.

    Raises:
        SystemExit: Raised with code 1 when the destination name guard fails.
    """
    if dest.name != expected:
        print(f"ERROR: refusing to replace unexpected destination {dest}.", file=sys.stderr)
        raise SystemExit(1)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)


def same_remote(path: Path, repo: str) -> bool:
    """Check whether an existing clone points at the expected remote.

    Args:
        path: Local clone to inspect.
        repo: Expected upstream repository URL.

    Returns:
        True when the clone origin matches the expected remote.
    """

    def normalize(url: str) -> str:
        return url.strip().rstrip("/").removesuffix(".git")

    proc = run(["git", "-C", str(path), "remote", "get-url", "origin"])
    if proc.returncode != 0:
        return False
    return normalize(proc.stdout) == normalize(repo)


def refresh_existing_clone(path: Path, repo: str) -> bool:
    """Fast-forward an existing clean clone of the same remote.

    Args:
        path: Local clone candidate.
        repo: Expected upstream repository URL.

    Returns:
        True when the clone was fast-forwarded successfully.
    """
    if not (path / ".git").exists():
        return False
    status = run(["git", "-C", str(path), "status", "--porcelain"])
    if status.stdout.strip():
        print(f"SKIP {path}: dirty worktree.", file=sys.stderr)
        return False
    if not same_remote(path, repo):
        print(f"SKIP {path}: origin does not match {repo}.", file=sys.stderr)
        return False
    pull = run(["git", "-C", str(path), "pull", "--ff-only"])
    if pull.returncode != 0:
        print(pull.stderr.strip()[-500:], file=sys.stderr)
        return False
    print(f"OK {path}: fast-forward.")
    return True


def sync_source(name: str, refresh_existing: bool) -> bool:
    """Sync one registered source into its canonical destination.

    Args:
        name: Registered source key in ``SOURCES``.
        refresh_existing: When True and a clean clone of the same remote
            already exists, fast-forward it instead of re-cloning.

    Returns:
        True on success, False on failure.
    """
    spec = SOURCES[name]
    dest = canonical_dest(spec["subdir"])
    if refresh_existing and refresh_existing_clone(dest, spec["repo"]):
        return True
    with tempfile.TemporaryDirectory(prefix="lazyown_ext_") as tmp:
        staging = Path(tmp)
        tree, head = clone_source(spec["repo"], staging)
        strip_git_traces(tree)
        total = validate_tree(tree, spec)
        replace_dest(tree, dest, spec["subdir"])
    print(f"OK {name} -> {dest} ({head}, {total} artefacts).")
    return True


def main() -> int:
    """Sync every registered source or the explicitly requested ones.

    Returns:
        Process exit code: 0 on success, 1 on failure.
    """
    parser = argparse.ArgumentParser(description="Sync external attack-intelligence repositories.")
    parser.add_argument("--source", action="append", choices=sorted(SOURCES), help="Sync only this source (repeatable).")
    parser.add_argument("--refresh-existing", action="store_true", help="Fast-forward clean clones instead of re-cloning.")
    args = parser.parse_args()
    ensure_git_available()
    names = args.source or sorted(SOURCES)
    failures = 0
    for name in names:
        try:
            if not sync_source(name, args.refresh_existing):
                failures += 1
        except SystemExit:
            failures += 1
    if failures:
        print(f"ERROR: {failures} source(s) failed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
