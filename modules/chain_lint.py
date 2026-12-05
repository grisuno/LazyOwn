"""Static lint for ``chains/*.yaml``.

The chain registry validates shape when it loads a file, but several
contracts only fail at execution time: an unparsable ``when`` expression,
an unknown ``{placeholder}``, a missing input artefact, or a duplicated
step identifier. This module answers those questions offline so a test
can gate shipped chains without running any command.

Rules are intentionally conservative. Placeholder resolution only trusts
static sources (defaults, ``vars``, earlier ``assign`` steps, capture
contracts, ``resolve_newest.as`` and the payload schema). A small
explicit set of engagement-state token names is documented here because
the runner injects them from the fact store and credential files; they
are never silently ignored.

Artifact production uses a two-step heuristic: an exact earlier
``artifacts`` declaration wins, otherwise an earlier step with any
output contract (``artifacts``, ``capture``, ``capture_regex``,
``capture_json`` or ``resolve_newest``) counts as the producing
predecessor for the at-least gate on ``continue_on_error: false`` steps.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

try:
    import yaml
except ImportError:  # pragma: no cover - registry already hard-fails
    yaml = None  # type: ignore

from core.payload_schema import SCHEMA as PAYLOAD_SCHEMA
from modules.chain_registry import (
    CHAINS_DIR,
    STEP_TOKEN_RE,
    Chain,
    ChainStep,
    _when_tree,
    load_all,
    validate_chain,
)

RUNTIME_TOKENS = frozenset(
    {
        "access",
        "creds_file",
        "hash",
        "os",
        "password",
        "playbook",
        "ports",
        "services",
        "svc_port",
        "task_id",
        "username",
    }
)

SESSIONS_ROOT = "sessions"
_ASSIGN_RE = re.compile(r"(?:^|[\s;&|])assign\s+([A-Za-z_][A-Za-z0-9_]*)")
_PLACEHOLDER_RE = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")


@dataclass(frozen=True)
class LintIssue:
    """One offline chain-contract violation.

    Attributes:
        chain: Chain name (usually the file stem).
        source: Source file path when known.
        step: Step id or a positional label.
        rule: Stable rule key used by tests to group failures.
        detail: Human-readable explanation.
    """

    chain: str
    source: str
    step: str
    rule: str
    detail: str

    def __str__(self) -> str:
        """Render the issue as ``file:step [rule] detail``."""
        location = self.source or self.chain
        return f"{location}:{self.step or '-'} [{self.rule}] {self.detail}"


def payload_tokens() -> set[str]:
    """Return every statically known payload key plus runtime tokens."""
    return set(PAYLOAD_SCHEMA) | set(RUNTIME_TOKENS)


def _is_parenthesized(expression: str, node: ast.AST) -> bool:
    """Return True when ``node`` is wrapped in explicit parentheses."""
    start = int(getattr(node, "col_offset", 0))
    end = int(getattr(node, "end_col_offset", 0))
    before = start - 1
    while before >= 0 and expression[before].isspace():
        before -= 1
    after = end
    while after < len(expression) and expression[after].isspace():
        after += 1
    return (
        before >= 0
        and after < len(expression)
        and expression[before] == "("
        and expression[after] == ")"
    )


def when_precedence_hazards(expression: str) -> list[str]:
    """Return unparenthesized mixed ``and``/``or`` subexpressions.

    ``A or B and C`` and ``A and B or C`` silently bind the tighter
    operator first. Every mixed Boolean expression must spell out its
    grouping with parentheses so the author's intent survives review.

    Args:
        expression: A ``when`` expression.

    Returns:
        Description of each hazard; empty when the expression is safe or
        cannot be parsed (parse errors are a separate lint rule).
    """
    text = str(expression or "").strip()
    if not text:
        return []
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        return []
    hazards: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.BoolOp):
            continue
        for value in node.values:
            if isinstance(value, ast.BoolOp) and type(value.op) is not type(node.op):
                if not _is_parenthesized(text, value):
                    hazards.append(ast.unparse(value))
    return hazards


def _step_texts(step: ChainStep) -> list[str]:
    """Return every step field that can carry a ``{token}``."""
    values = [
        step.run,
        step.when,
        step.skip_if_exists,
        step.resolve_newest_glob,
        step.expect,
        step.verify,
        step.pre_check,
        step.on_fail,
        step.on_success,
    ]
    values.extend(step.needs_artifacts)
    values.extend(step.artifacts)
    return [str(value) for value in values if value]


def step_placeholders(step: ChainStep) -> set[str]:
    """Return every ``{placeholder}`` name referenced by one step.

    The scanner mirrors the chain runner's own ``STEP_TOKEN_RE`` so any
    token the executor would refuse to run is reported here as well.
    """
    names: set[str] = set()
    for text in _step_texts(step):
        names.update(STEP_TOKEN_RE.findall(text))
    return names


def _capture_names(step: ChainStep) -> set[str]:
    """Return token names a step publishes after it executes."""
    names: set[str] = set()
    if step.capture:
        names.add(step.capture)
    if step.capture_regex:
        try:
            names.update(re.compile(step.capture_regex).groupindex)
        except re.error:
            pass
    if step.capture_json:
        names.update(key.strip() for key in step.capture_json.split(",") if key.strip())
    if step.resolve_newest_as:
        names.add(step.resolve_newest_as)
    return names


def _assign_names(step: ChainStep) -> set[str]:
    """Return parameter names declared by ``assign`` in the step's run."""
    return set(_ASSIGN_RE.findall(str(step.run or "")))


def unknown_placeholders(chain: Chain) -> list[tuple[str, str]]:
    """Return ``(step_id, token)`` pairs that no static source defines."""
    known = set(chain.defaults) | set(chain.vars) | payload_tokens()
    findings: list[tuple[str, str]] = []
    for step in chain.steps:
        available = set(known)
        if step.resolve_newest_as:
            available.add(step.resolve_newest_as)
        for name in sorted(step_placeholders(step) - available):
            findings.append((step.identifier, name))
        known.update(_capture_names(step))
        known.update(_assign_names(step))
    return findings


def _normalize_artifact(entry: str) -> str | None:
    """Return a normalized sessions-relative path, or None when invalid."""
    text = str(entry or "").strip()
    if not text:
        return None
    path = PurePosixPath(text)
    if path.is_absolute() or ".." in path.parts:
        return None
    if not path.parts or path.parts[0] != SESSIONS_ROOT:
        return None
    if len(path.parts) < 2:
        return None
    return str(path)


def _artifact_covers(needed: str, produced: str) -> bool:
    """Return True when ``produced`` names ``needed`` or its directory."""
    need = PurePosixPath(needed)
    have = PurePosixPath(str(produced or "").strip())
    if not have.parts:
        return False
    if need == have:
        return True
    return have in need.parents


def _has_output_contract(step: ChainStep) -> bool:
    """Return True when a step declares any artefact or capture output."""
    return bool(
        step.artifacts
        or step.capture
        or step.capture_regex
        or step.capture_json
        or step.resolve_newest_as
    )


def _exists_without_tokens(entry: str) -> bool:
    """Return True when a literal artifact path already exists."""
    text = str(entry or "").strip()
    if not text or _PLACEHOLDER_RE.search(text):
        return False
    return Path(text).exists()


def artifact_issues(chain: Chain) -> list[tuple[str, str, str]]:
    """Return ``(step_id, artifact, reason)`` violations for one chain."""
    findings: list[tuple[str, str, str]] = []
    for index, step in enumerate(chain.steps):
        for entry in step.needs_artifacts:
            normalized = _normalize_artifact(entry)
            if normalized is None:
                findings.append((step.identifier, str(entry), "must be a non-empty path under sessions/"))
                continue
            if _exists_without_tokens(entry):
                continue
            if step.continue_on_error:
                continue
            earlier = chain.steps[:index]
            exact = any(
                _artifact_covers(entry, produced)
                for prior in earlier
                for produced in prior.artifacts
            )
            if exact:
                continue
            if any(_has_output_contract(prior) for prior in earlier):
                continue
            findings.append((step.identifier, str(entry), "no producing predecessor declares or captures this artefact"))
    return findings


def _issue(chain: Chain, step: str, rule: str, detail: str) -> LintIssue:
    """Build one issue bound to a chain's name and source."""
    return LintIssue(chain.name, chain.source, step, rule, detail)


def lint_chain(chain: Chain) -> list[LintIssue]:
    """Lint one materialized chain for every offline contract.

    Args:
        chain: Chain loaded through :func:`modules.chain_registry.load_all`.

    Returns:
        Issues found; an empty list means the chain is clean.
    """
    issues: list[LintIssue] = []
    seen: set[str] = set()
    for step in chain.steps:
        identifier = step.identifier
        if identifier in seen:
            issues.append(_issue(chain, identifier, "duplicate-id", "step identifier is not unique"))
        seen.add(identifier)
        if not str(step.run or "").strip():
            issues.append(_issue(chain, identifier, "empty-run", "step run must be non-empty"))
        if step.timeout < 0:
            issues.append(_issue(chain, identifier, "timeout", "step timeout must be positive"))
        if step.when:
            _tree, error = _when_tree(step.when)
            if error:
                issues.append(_issue(chain, identifier, "when-parse", error))
            for hazard in when_precedence_hazards(step.when):
                issues.append(
                    _issue(chain, identifier, "when-precedence", f"parenthesize mixed Boolean expression: {hazard}")
                )
    for step_id, token in unknown_placeholders(chain):
        issues.append(_issue(chain, step_id, "placeholder", f"unknown placeholder {{{token}}}"))
    for step_id, artifact, reason in artifact_issues(chain):
        issues.append(_issue(chain, step_id, "needs-artifact", f"{artifact}: {reason}"))
    return issues


def lint_all(chains_dir: Path | str = CHAINS_DIR) -> list[LintIssue]:
    """Lint every chain file, including files the loader would skip.

    Args:
        chains_dir: Directory holding ``*.yaml`` chain files.

    Returns:
        Every issue across the directory, sorted by source and step.
    """
    directory = Path(chains_dir)
    issues: list[LintIssue] = []
    loaded = load_all(directory)
    for path in sorted(directory.glob("*.yaml")):
        if yaml is None:
            issues.append(LintIssue(path.stem, str(path), "-", "yaml", "PyYAML is not installed"))
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            issues.append(LintIssue(path.stem, str(path), "-", "yaml", f"unreadable YAML: {exc}"))
            continue
        errors = validate_chain(data, filename=path.stem, chains_dir=directory)
        for error in errors:
            issues.append(LintIssue(path.stem, str(path), "-", "schema", error))
        raw_steps = data.get("steps") if isinstance(data, dict) else None
        if isinstance(raw_steps, list):
            for position, raw in enumerate(raw_steps):
                if not isinstance(raw, dict):
                    continue
                step_id = str(raw.get("id", "") or f"step_{position}")
                if not str(raw.get("run", "") or "").strip():
                    issues.append(LintIssue(path.stem, str(path), step_id, "empty-run", "step run must be non-empty"))
                if "timeout" in raw:
                    value = raw.get("timeout")
                    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                        issues.append(
                            LintIssue(path.stem, str(path), step_id, "timeout", "declared timeout must be positive")
                        )
        chain = loaded.get(path.stem)
        if chain is None:
            if not errors:
                issues.append(
                    LintIssue(path.stem, str(path), "-", "load", "chain is valid but was not loaded by load_all")
                )
            continue
        issues.extend(lint_chain(chain))
    return issues


__all__ = [
    "LintIssue",
    "RUNTIME_TOKENS",
    "artifact_issues",
    "lint_all",
    "lint_chain",
    "payload_tokens",
    "step_placeholders",
    "unknown_placeholders",
    "when_precedence_hazards",
]
