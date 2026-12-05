"""Chain-lint gate: every shipped ``chains/*.yaml`` obeys offline contracts."""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from modules.chain_lint import (  # noqa: E402
    artifact_issues,
    lint_all,
    lint_chain,
    unknown_placeholders,
    when_precedence_hazards,
)
from modules.chain_registry import (  # noqa: E402
    Chain,
    ChainStep,
    _when_tree,
    load_all,
    validate_chain,
)

CHAINS_DIR = ROOT / "chains"
FIXED_BIND_LHOST = "relay_ip and (not lhost or lhost == '127.0.0.1')"
HAZARDOUS_BIND_LHOST = "not lhost or lhost == '127.0.0.1' and relay_ip"


def _format(issues) -> str:
    """Render issues one per line so pytest shows the exact offenders."""
    return "\n".join(str(issue) for issue in issues)


def _issue_strings(issues) -> list[str]:
    """Return one stable string per issue for compact assertions."""
    return [str(issue) for issue in issues]


def test_every_shipped_chain_loads() -> None:
    """Every YAML file passes schema validation and is loaded by name."""
    stems = {path.stem for path in CHAINS_DIR.glob("*.yaml")}
    loaded = set(load_all(CHAINS_DIR))
    assert stems == loaded, f"not loaded: {sorted(stems - loaded)}; unexpected: {sorted(loaded - stems)}"
    failures: list[str] = []
    for path in sorted(CHAINS_DIR.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        errors = validate_chain(data, filename=path.stem, chains_dir=CHAINS_DIR)
        failures.extend(f"{path.name}: {error}" for error in errors)
    assert not failures, "\n".join(failures)


def test_shipped_when_expressions_parse_in_the_sandbox() -> None:
    """The sandbox accepts every shipped condition and rejects code."""
    issues = [issue for issue in lint_all(CHAINS_DIR) if issue.rule == "when-parse"]
    assert not issues, _format(issues)
    for expression in ("a == 'b' and not c", "x in ('a', 'b')", FIXED_BIND_LHOST):
        tree, error = _when_tree(expression)
        assert tree is not None and not error
    for expression in ("danger()", "obj.attr", "__import__('os')"):
        tree, error = _when_tree(expression)
        assert tree is None and error


def test_when_precedence_hazards_are_absent() -> None:
    """Mixed and/or must be parenthesized; the fixed bind_lhost passes."""
    assert when_precedence_hazards(FIXED_BIND_LHOST) == []
    assert when_precedence_hazards("a or (b and c)") == []
    assert when_precedence_hazards(HAZARDOUS_BIND_LHOST)
    assert when_precedence_hazards("a and b or c")
    issues = [issue for issue in lint_all(CHAINS_DIR) if issue.rule == "when-precedence"]
    assert not issues, _format(issues)


def test_shipped_bind_lhost_uses_the_fixed_expression() -> None:
    """The relay chain ships the explicitly grouped bind_lhost condition."""
    chain = load_all(CHAINS_DIR)["apt_winbox_relay"]
    steps = {step.id: step for step in chain.steps}
    assert steps["bind_lhost"].when == FIXED_BIND_LHOST
    assert when_precedence_hazards(steps["bind_lhost"].when) == []


def test_placeholders_resolve_only_from_static_sources() -> None:
    """Defaults, assigns, captures, newest globs and runtime tokens bind."""
    chain = Chain(
        name="placeholder_ok",
        defaults={"playbook": "pb"},
        steps=[
            ChainStep(id="bind", run="assign target {target}"),
            ChainStep(id="scan", run="scan {target} {playbook} {ports}"),
            ChainStep(id="capture", run="probe", capture_regex=r"(?P<vm_ip>\d+)"),
            ChainStep(id="use", run="connect {target} {vm_ip} {ports} {playbook}"),
            ChainStep(id="newest", run="load {plan_file}", resolve_newest_as="plan_file"),
        ],
    )
    assert unknown_placeholders(chain) == []


def test_placeholders_do_not_resolve_backwards_or_from_unknowns() -> None:
    """A capture or assign only counts after the step that declares it."""
    chain = Chain(
        name="placeholder_bad",
        steps=[
            ChainStep(id="early", run="use {later} {assign_later} {mystery}"),
            ChainStep(id="producer", run="assign assign_later value", capture="later"),
        ],
    )
    unknowns = set(unknown_placeholders(chain))
    assert ("early", "later") in unknowns
    assert ("early", "assign_later") in unknowns
    assert ("early", "mystery") in unknowns


def test_curl_format_braces_are_not_chain_tokens() -> None:
    """``%{http_code}`` is curl syntax and must survive rendering."""
    chain = Chain(
        name="curl_format",
        steps=[ChainStep(id="probe", run="curl -s -o /dev/null -w '%{http_code}' http://{target}")],
    )
    assert ("probe", "http_code") not in unknown_placeholders(chain)


def test_bare_braces_are_still_reported_like_the_runner() -> None:
    """A real LazyOwn token without a leading percent is still unresolved."""
    chain = Chain(
        name="bare_token",
        steps=[ChainStep(id="probe", run="curl -s http://{target}/{http_code}")],
    )
    assert ("probe", "http_code") in unknown_placeholders(chain)


def test_shipped_chains_have_no_unknown_placeholders() -> None:
    """Every shipped placeholder is backed by a declared static source."""
    issues = [issue for issue in lint_all(CHAINS_DIR) if issue.rule == "placeholder"]
    assert not issues, _format(issues)


def test_needs_artifacts_are_normalized_under_sessions() -> None:
    """Reject absolute paths, traversal and non-sessions roots."""
    bad = ["/tmp/state.json", "sessions/../escape.json", "playbooks/plan.yaml", "", "sessions"]
    for entry in bad:
        chain = Chain(
            name="artifact_bad",
            steps=[ChainStep(id="step", run="x", continue_on_error=True, needs_artifacts=[entry])],
        )
        findings = artifact_issues(chain)
        assert findings, entry


def test_needs_artifacts_of_strict_steps_need_a_producer() -> None:
    """A non-tolerant step cannot wait on an artefact nothing produces."""
    chain = Chain(
        name="artifact_orphan",
        steps=[
            ChainStep(id="first", run="echo start", continue_on_error=False, needs_artifacts=["sessions/a.json"]),
        ],
    )
    findings = artifact_issues(chain)
    assert findings and "no producing predecessor" in findings[0][2]


def test_needs_artifacts_accept_declared_or_capturing_predecessors() -> None:
    """An explicit artefacts list or a capture contract satisfies the gate."""
    declared = Chain(
        name="artifact_declared",
        steps=[
            ChainStep(id="produce", run="x", artifacts=["sessions/run/a.json"]),
            ChainStep(id="consume", run="y", continue_on_error=False, needs_artifacts=["sessions/run/a.json"]),
        ],
    )
    assert artifact_issues(declared) == []
    captured = Chain(
        name="artifact_captured",
        steps=[
            ChainStep(id="produce", run="x", capture_regex=r"(?P<token>\w+)"),
            ChainStep(id="consume", run="y", continue_on_error=False, needs_artifacts=["sessions/relay/ldap/t.json"]),
        ],
    )
    assert artifact_issues(captured) == []


def test_shipped_needs_artifacts_are_satisfied() -> None:
    """Every shipped artefact gate has a valid sessions path and producer."""
    issues = [issue for issue in lint_all(CHAINS_DIR) if issue.rule == "needs-artifact"]
    assert not issues, _format(issues)


def test_step_ids_runs_and_timeouts_are_valid() -> None:
    """Duplicate ids, empty runs and non-positive timeouts are rejected."""
    chain = Chain(
        name="steps_bad",
        steps=[
            ChainStep(id="same", run="first", timeout=-1),
            ChainStep(id="same", run=""),
        ],
    )
    rules = {issue.rule for issue in lint_chain(chain)}
    assert {"duplicate-id", "empty-run", "timeout"} <= rules


def test_declared_zero_timeout_is_rejected(tmp_path: Path) -> None:
    """An explicit ``timeout: 0`` is not a positive timeout."""
    document = {"name": "zero_timeout", "steps": [{"id": "only", "run": "echo hi", "timeout": 0}]}
    (tmp_path / "zero_timeout.yaml").write_text(yaml.dump(document), encoding="utf-8")
    issues = lint_all(tmp_path)
    assert any(issue.rule == "timeout" for issue in issues)


def test_shipped_step_constraints_are_clean() -> None:
    """No shipped chain duplicates ids, leaves a run empty or times out badly."""
    issues = [
        issue
        for issue in lint_all(CHAINS_DIR)
        if issue.rule in {"duplicate-id", "empty-run", "timeout", "schema", "load", "yaml"}
    ]
    assert not issues, _format(issues)
