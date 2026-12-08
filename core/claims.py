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

EVIDENCE_PATTERN = re.compile(r"\]\([^)]+\)|`[^`]*(?:/|tests/)[^`]*`")

WAIVER = "claim-ok"


def find_unbacked_claims(text: str) -> list[dict]:
    """Return every superlative claim lacking same-line evidence.

    Args:
        text: Markdown document to inspect.

    Returns:
        Rows ``{"line", "claim", "text"}``; empty when every claim is
        backed by a link, a path reference or a ``claim-ok`` waiver.
    """
    rows: list[dict] = []
    in_code = False
    for number, line in enumerate(str(text or "").splitlines(), 1):
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code or WAIVER in line or EVIDENCE_PATTERN.search(line):
            continue
        for pattern in CLAIM_PATTERNS:
            match = re.search(pattern, line, re.IGNORECASE)
            if match:
                rows.append({"line": number, "claim": match.group(0), "text": line.strip()[:200]})
                break
    return rows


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
        tokens = [
            re.sub(r":\d+(?:-\d+)?$", "", token.strip())
            for token in re.findall(r"`([^`]+)`", detection)
        ]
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
    "CLAIM_PATTERNS",
    "EVIDENCE_PATTERN",
    "WAIVER",
    "check_matrix_contract",
    "check_matrix_paths",
    "find_unbacked_claims",
]
