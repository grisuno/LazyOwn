"""Hermetic external-toolchain fingerprint, pin lock and CycloneDX SBOM.

Pin file contract (``external/toolchain.lock.json``): compiler/tool
versions, build flags and the git HEAD of every repository under
``external/.exploit``. Verification is deterministic and offline.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
LOCK_PATH = ROOT / "external" / "toolchain.lock.json"
EXTERNAL_ROOT = ROOT / "external" / ".exploit"
TOOL_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gcc", ("gcc", "--version")),
    ("gxx", ("g++", "--version")),
    ("mingw-gcc", ("x86_64-w64-mingw32-gcc", "--version")),
    ("go", ("go", "version")),
    ("make", ("make", "--version")),
    ("git", ("git", "--version")),
    ("python", ("python3", "--version")),
)
FLAG_NAMES = ("CFLAGS", "CXXFLAGS", "LDFLAGS", "GOFLAGS", "GOOS", "GOARCH")


def _first_line(argv: tuple[str, ...]) -> str:
    """Return the first output line of a tool version command."""
    if shutil.which(argv[0]) is None:
        return "missing"
    try:
        proc = subprocess.run(list(argv), capture_output=True, text=True, timeout=15, check=False)
        text = (proc.stdout or proc.stderr or "").strip().splitlines()
        return text[0].strip() if text else f"exit:{proc.returncode}"
    except (OSError, subprocess.SubprocessError):
        return "missing"


def collect_tools() -> dict[str, str]:
    """Collect installed compiler/interpreter version banners."""
    return {name: _first_line(argv) for name, argv in TOOL_SPECS}


def collect_flags() -> dict[str, str]:
    """Collect build-flag environment variables relevant to external artefacts."""
    import os

    return {name: os.environ.get(name, "") for name in FLAG_NAMES}


def collect_repositories(root: Path | None = None) -> dict[str, str]:
    """Return ``{repo_name: HEAD}`` for git repositories under external root."""
    base = Path(root) if root is not None else EXTERNAL_ROOT
    if not base.is_dir():
        return {}
    repos: dict[str, str] = {}
    for git_dir in sorted(base.glob("*/.git")):
        repo = git_dir.parent
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            head = proc.stdout.strip()
            if proc.returncode == 0 and head:
                repos[repo.name] = head
        except (OSError, subprocess.SubprocessError):
            continue
    return repos


def collect_lock(root: Path | None = None) -> dict[str, Any]:
    """Build the current toolchain lock document."""
    return {
        "schema": 1,
        "tools": collect_tools(),
        "flags": collect_flags(),
        "repositories": collect_repositories(root),
    }


def diff_locks(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Return human-readable mismatches between two lock documents."""
    problems: list[str] = []
    for section in ("tools", "flags", "repositories"):
        exp = expected.get(section, {}) or {}
        act = actual.get(section, {}) or {}
        for name in sorted(set(exp) | set(act)):
            if exp.get(name) != act.get(name):
                problems.append(f"{section}.{name}: pinned={exp.get(name)!r} actual={act.get(name)!r}")
    return problems


def build_external_sbom(lock: dict[str, Any] | None = None, name: str = "lazyown-external") -> dict[str, Any]:
    """Return a CycloneDX 1.5 SBOM covering pinned compilers and external repos."""
    doc = lock or collect_lock()
    components: list[dict[str, Any]] = []
    for tool, version in sorted((doc.get("tools") or {}).items()):
        bom_ref = f"pkg:generic/{tool}@{version.replace(' ', '%20')}"
        components.append({"type": "tool", "bom-ref": bom_ref, "name": tool, "version": version, "purl": bom_ref})
    for repo, revision in sorted((doc.get("repositories") or {}).items()):
        bom_ref = f"pkg:generic/{repo}@{revision}"
        components.append({"type": "library", "bom-ref": bom_ref, "name": repo, "version": revision, "purl": bom_ref})
    digest = hashlib.sha256(json.dumps(components, sort_keys=True).encode()).hexdigest()[:12]
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:lazyown-external-{digest}",
        "version": 1,
        "metadata": {"component": {"type": "application", "name": name}},
        "components": components,
        "properties": [{"name": "lazyown:flags", "value": json.dumps(doc.get("flags", {}), sort_keys=True)}],
    }


def compare_artifacts(first: Path, second: Path) -> dict[str, list[str]]:
    """Compare two artefact directories by relative path SHA-256."""
    def _hashes(root: Path) -> dict[str, str]:
        return {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*")
            if path.is_file()
        }

    left, right = _hashes(first), _hashes(second)
    return {
        "identical": sorted(path for path in left.keys() & right.keys() if left[path] == right[path]),
        "changed": sorted(path for path in left.keys() & right.keys() if left[path] != right[path]),
        "missing": sorted(left.keys() - right.keys()),
        "extra": sorted(right.keys() - left.keys()),
    }


def write_lock(path: Path | None = None) -> Path:
    """Write the current lock document and return its path."""
    target = Path(path) if path is not None else LOCK_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(collect_lock(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target
