"""Capability-claim lint: no superlative without linked evidence.

The README is the project's contract with operators and reviewers. A
claim such as "the first C2 that..." or "fileless" is only credible when
the same line links the implementation or test that backs it. This
module finds unbacked claims so CI can fail before the claim ships.
"""

from __future__ import annotations

import re

CLAIM_PATTERNS = (
    r"\bthe first\b",
    r"\bfirst (?:open[- ]source|C2|framework|tool|platform)\b",
    r"\bonly (?:C2|framework|tool|platform)\b",
    r"\b(?:completely|fully|fileless|invisible|undetectable)\b",
    r"\b100%",
)

ABSOLUTE_CLAIM_PATTERNS = (
    r"\bindetectable\b",
    r"\bundetectable\b",
    r"\binvisible to (?:all |any )?(?:edr|av|defender|sensors?)\b",
    r"\bbypass(?:es)? all\b",
    r"\bevades? all\b",
    r"\bzero detections?\b",
    r"\bnever detected\b",
    r"\bno (?:edr|av|defender|sensor) (?:can|will) detect\b",
    r"\b100\s*%\s*(?:undetect\w*|indetect\w*|evasion|invisible)\b",
)

EVIDENCE_PATTERN = re.compile(r"\]\([^)]+\)|`[^`]*(?:/|tests/)[^`]*`")
MATRIX_CITATION_PATTERN = re.compile(r"\[matrix:[^\]]+\]")

WAIVER = "claim-ok"

PUBLIC_CLAIM_DOCS = (
    "README.md",
    "COMPARISON.md",
    "docs/edr-coverage-matrix.md",
    "docs/whitewraith-edr-lab.md",
    "docs/beacon-mutation.md",
    "docs/capability-matrix.md",
    "edrs/README.md",
    "modules/beacon_mutation/README.md",
    "lazyown-docker/README.md",
)


def find_unbacked_claims(text: str) -> list[dict]:
    """Return every superlative or absolute-evasion claim lacking evidence.

    Absolute evasion claims (undetectable, bypasses all, zero detections)
    cannot be backed by a generic link: they need a ``[matrix: ...]``
    citation of a recorded configuration or an explicit ``claim-ok`` waiver.

    Args:
        text: Markdown document to inspect.

    Returns:
        Rows ``{"line", "claim", "text", "absolute"}``; empty when every
        claim is backed by a link/path, a matrix citation or a waiver.
    """
    rows: list[dict] = []
    in_code = False
    for number, line in enumerate(str(text or "").splitlines(), 1):
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code or WAIVER in line:
            continue
        absolute = _first_match(ABSOLUTE_CLAIM_PATTERNS, line)
        if absolute:
            if MATRIX_CITATION_PATTERN.search(line):
                continue
            rows.append(
                {
                    "line": number,
                    "claim": absolute,
                    "text": line.strip()[:200],
                    "absolute": True,
                }
            )
            continue
        if EVIDENCE_PATTERN.search(line):
            continue
        claim = _first_match(CLAIM_PATTERNS, line)
        if claim:
            rows.append({"line": number, "claim": claim, "text": line.strip()[:200], "absolute": False})
    return rows


def find_absolute_claims(text: str) -> list[dict]:
    """Return only absolute-evasion claims, even when a generic link follows.

    Args:
        text: Markdown document to inspect.

    Returns:
        Rows ``{"line", "claim", "text", "absolute"}`` for unwaived
        absolute claims without a ``[matrix: ...]`` citation.
    """
    return [row for row in find_unbacked_claims(text) if row.get("absolute")]


def _first_match(patterns: tuple[str, ...], line: str) -> str:
    """Return the first regex match in ``line`` or an empty string."""
    for pattern in patterns:
        match = re.search(pattern, line, re.IGNORECASE)
        if match:
            return match.group(0)
    return ""


def check_matrix_paths(text: str, exists) -> list[dict]:
    """Return backticked file references in the matrix that do not exist.

    Args:
        text: Markdown capability matrix.
        exists: Predicate ``(path) -> bool`` resolving a repo-relative path.

    Returns:
        Rows ``{"line", "path"}`` for stale references.
    """
    rows: list[dict] = []
    for number, line in enumerate(str(text or "").splitlines(), 1):
        for token in re.findall(r"`([^`]+)`", line):
            candidate = re.sub(r":\d+(?:-\d+)?$", "", token.strip())
            if "/" not in candidate or " " in candidate or not re.search(r"\.\w+$", candidate):
                continue
            if not exists(candidate):
                rows.append({"line": number, "path": candidate})
    return rows


def _matrix_rows(text: str) -> list[tuple[int, list[str]]]:
    """Return ``(line, cells)`` for every data row of a markdown table."""
    rows: list[tuple[int, list[str]]] = []
    for number, line in enumerate(str(text or "").splitlines(), 1):
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 5:
            continue
        if cells[0].lower() == "capability" or set(cells[0]) <= set("-: "):
            continue
        rows.append((number, cells))
    return rows


def check_matrix_contract(text: str, exists) -> list[dict]:
    """Return native capability rows lacking an existing detection artefact.

    The transversal Phase 2 rule: a capability labelled ``native`` must be
    published next to detection content. A row whose Detection cell carries
    no backticked, existing artefact is a contract violation.

    Args:
        text: Markdown capability matrix.
        exists: Predicate ``(path) -> bool`` resolving a repo-relative path.

    Returns:
        Rows ``{"line", "capability", "reason"}`` for violations.
    """
    problems: list[dict] = []
    for number, cells in _matrix_rows(text):
        capability, state, _implementation, _test, detection = cells[:5]
        if "native" not in state.lower():
            continue
        tokens = [re.sub(r":\d+(?:-\d+)?$", "", token.strip()) for token in re.findall(r"`([^`]+)`", detection)]
        if not any(token and exists(token) for token in tokens):
            problems.append(
                {
                    "line": number,
                    "capability": capability,
                    "reason": "native capability has no existing detection artefact",
                }
            )
    return problems


__all__ = [
    "ABSOLUTE_CLAIM_PATTERNS",
    "CLAIM_PATTERNS",
    "EVIDENCE_PATTERN",
    "MATRIX_CITATION_PATTERN",
    "PUBLIC_CLAIM_DOCS",
    "WAIVER",
    "check_matrix_contract",
    "check_matrix_paths",
    "find_absolute_claims",
    "find_unbacked_claims",
]
