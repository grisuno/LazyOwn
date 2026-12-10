"""Loop metrics and recorded-command replay.

The metrics collector reads the existing loop audit trail, exploration
graph and token ledger and produces one stable JSON document per run, so
every engagement is comparable from the first implementation onward.

The replay executor serves recorded command outputs to the loop without
ever spawning a process: it is the offline benchmark seam, not a target
emulator.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.atomic_store import save_json

SCHEMA_METRICS = "reference-metrics/v1"
SCHEMA_COMPARE = "reference-compare/v1"

_TERMINAL_STATES = frozenset({"done", "failed", "exhausted", "skipped", "settled", "abandoned"})
_YIELD_EDGE_KINDS = frozenset({"yields", "proves"})
_LOWER_IS_BETTER = frozenset(
    {
        "commands",
        "commands_failed",
        "intents_exhausted",
        "intents_total",
        "mean_detection_prob",
        "rounds",
        "tokens_estimated",
        "duration_sec",
        "replay_misses",
    }
)
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_SPACE_RE = re.compile(r"\s+")
SAFE_OUTPUT_CHARS = 65536
_JACCARD_MIN = 0.6
_REPLAY_DEPTH = 0
_REPLAY_TASKS: dict[str, int] = {}
_REPLAY_LOCK = threading.Lock()
SAFE_FUZZY_VERBS = frozenset(
    {
        "nmap",
        "masscan",
        "gobuster",
        "ffuf",
        "nikto",
        "enum4linux",
        "smbmap",
        "smbclient",
        "rpcclient",
        "ldapsearch",
        "dig",
        "host",
        "whois",
        "whatweb",
        "wafw00f",
        "amass",
        "assetfinder",
        "httpx",
        "bloodhound",
        "bloodhound-python",
        "ldapdomaindump",
        "kerbrute",
    }
)


@contextlib.contextmanager
def replay_mode(task_id: str = ""):
    """Mark a recorded-output benchmark as running.

    Gates that would otherwise reject commands because the real host,
    privilege or tool is absent consult :func:`replay_active`. The loop fans
    its work across worker threads, and threads do not inherit a
    :class:`contextvars.ContextVar`, so the flag lives in process memory
    (depth counted) instead.

    When ``task_id`` is given only that task is served from the recording,
    so a benchmark can run beside live work in the same process without
    handing its scope/sudo/CIDR bypass to unrelated tasks. Without a task
    id the flag stays process-wide for callers that own the whole process.

    Args:
        task_id: Task the recording belongs to; empty for process-wide.

    Yields:
        None.
    """
    global _REPLAY_DEPTH
    key = str(task_id or "")
    with _REPLAY_LOCK:
        if key:
            _REPLAY_TASKS[key] = _REPLAY_TASKS.get(key, 0) + 1
        else:
            _REPLAY_DEPTH += 1
    try:
        yield
    finally:
        with _REPLAY_LOCK:
            if key:
                remaining = _REPLAY_TASKS.get(key, 1) - 1
                if remaining <= 0:
                    _REPLAY_TASKS.pop(key, None)
                else:
                    _REPLAY_TASKS[key] = remaining
            else:
                _REPLAY_DEPTH = max(0, _REPLAY_DEPTH - 1)


def replay_active(task_id: str | None = None) -> bool:
    """Return True while a recorded-output benchmark is running.

    Args:
        task_id: When given, only that task's replay scope counts; when
            omitted any active replay (task-scoped or process-wide) does.

    Returns:
        True when replay mode covers the requested scope.
    """
    with _REPLAY_LOCK:
        if task_id is None:
            return _REPLAY_DEPTH > 0 or bool(_REPLAY_TASKS)
        key = str(task_id or "")
        return _REPLAY_DEPTH > 0 or (bool(key) and key in _REPLAY_TASKS)


@contextlib.contextmanager
def audit_dir_override(path: str | Path):
    """Temporarily redirect the loop audit trail to an isolated directory.

    Args:
        path: Directory used while the context is active.

    Yields:
        The override directory.
    """
    from modules import loop_audit

    target = Path(path)
    previous = loop_audit.AUDIT_DIR
    loop_audit.AUDIT_DIR = target
    try:
        yield target
    finally:
        loop_audit.AUDIT_DIR = previous


@dataclass
class ReplayMetrics:
    """Comparable outcome metrics for one loop run.

    Attributes:
        task: Task identifier.
        rounds: Executed rounds.
        commands: Commands dispatched.
        commands_ok: Successful commands.
        commands_failed: Failed commands.
        intents_total: Intent nodes in the exploration graph.
        intents_exhausted: Terminal intents that yielded nothing.
        decision_quality_mean: Mean 0/0.5/1 yield score over terminal intents.
        mean_detection_prob: Mean oracle probability over annotated commands.
        opsec: Gate decision counts.
        tokens_estimated: Ledger token estimate for the task.
        coverage_pct: Verdict coverage when recorded.
        findings_confirmed: Confirmed findings.
        replay_hits: Recorded commands served.
        replay_misses: Commands without a recording.
        duration_sec: Wall-clock span of the audit trail.
        status: Terminal run status from the audit trail, empty when the
            run did not record one.
    """

    task: str = ""
    rounds: int = 0
    commands: int = 0
    commands_ok: int = 0
    commands_failed: int = 0
    intents_total: int = 0
    intents_exhausted: int = 0
    decision_quality_mean: float = 0.0
    mean_detection_prob: float = 0.0
    opsec: dict[str, int] = field(default_factory=dict)
    tokens_estimated: int = 0
    coverage_pct: float = 0.0
    findings_confirmed: int = 0
    replay_hits: int = 0
    replay_misses: int = 0
    duration_sec: float = 0.0
    status: str = ""
    schema: str = SCHEMA_METRICS

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view."""
        return {
            "schema": self.schema,
            "task": self.task,
            "rounds": self.rounds,
            "commands": self.commands,
            "commands_ok": self.commands_ok,
            "commands_failed": self.commands_failed,
            "intents_total": self.intents_total,
            "intents_exhausted": self.intents_exhausted,
            "decision_quality_mean": round(self.decision_quality_mean, 4),
            "mean_detection_prob": round(self.mean_detection_prob, 4),
            "opsec": dict(self.opsec),
            "tokens_estimated": self.tokens_estimated,
            "coverage_pct": self.coverage_pct,
            "findings_confirmed": self.findings_confirmed,
            "replay_hits": self.replay_hits,
            "replay_misses": self.replay_misses,
            "duration_sec": round(self.duration_sec, 3),
            "status": self.status,
        }


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        handle = path.open("r", encoding="utf-8", errors="ignore")
    except OSError:
        return rows
    with handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                rows.append(data)
    return rows


def _read_graph(task_id: str, store_dir: Path | str | None = None) -> dict[str, Any]:
    try:
        if store_dir is not None:
            path = Path(store_dir) / f"exp_{task_id}.json"
        else:
            from modules.loop import paths

            path = paths.store_path(f"exp_{task_id}.json")
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _ledger_tokens(task_id: str) -> int:
    try:
        from modules.loop.tokens import shared_ledger

        usage = shared_ledger().usage(task_id)
        return int(usage.get("total", 0) or 0)
    except Exception:
        return 0


def _graph_metrics(graph: Mapping[str, Any]) -> tuple[int, int, float]:
    nodes = {int(n.get("node_id", 0)): n for n in graph.get("nodes", []) if isinstance(n, dict)}
    intents = [n for n in nodes.values() if n.get("kind") == "intent"]
    children: dict[int, list[int]] = {}
    for edge in graph.get("edges", []) or []:
        if not isinstance(edge, dict) or edge.get("kind") not in _YIELD_EDGE_KINDS:
            continue
        children.setdefault(int(edge.get("src", 0)), []).append(int(edge.get("dst", 0)))
    exhausted = 0
    scores: list[float] = []
    for intent in intents:
        node_id = int(intent.get("node_id", 0))
        if str(intent.get("state", "")) not in _TERMINAL_STATES:
            continue
        produced = [nodes[child] for child in children.get(node_id, []) if child in nodes]
        kinds = {str(child.get("kind", "")) for child in produced}
        if not produced:
            exhausted += 1
            scores.append(0.0)
        elif "finding" in kinds:
            scores.append(1.0)
        else:
            scores.append(0.5)
    mean = sum(scores) / len(scores) if scores else 0.0
    return len(intents), exhausted, mean


def collect_metrics(
    task_id: str,
    replay_stats: Mapping[str, Any] | None = None,
    audit_dir: Path | str | None = None,
    store_dir: Path | str | None = None,
) -> ReplayMetrics:
    """Collect comparable metrics for one loop task.

    Args:
        task_id: Task identifier.
        replay_stats: Optional executor counters.
        audit_dir: Explicit audit directory; resolved from the live loop
            when omitted.
        store_dir: Explicit loop store directory; resolved from the live
            loop when omitted.

    Returns:
        Populated metrics; an empty task-tagged document when no audit
        trail exists.
    """
    if audit_dir is not None:
        path = Path(audit_dir) / f"audit_{task_id}.jsonl"
    else:
        from modules import loop_audit

        path = loop_audit.audit_path(task_id)
    metrics = ReplayMetrics(task=task_id)
    rows = _read_jsonl(path)
    if not rows:
        if replay_stats:
            metrics.replay_hits = int(replay_stats.get("hits", 0) or 0)
            metrics.replay_misses = int(replay_stats.get("misses", 0) or 0)
        return metrics
    commands = [row for row in rows if row.get("kind") == "command"]
    metrics.commands = len(commands)
    metrics.commands_ok = sum(1 for row in commands if row.get("ok"))
    metrics.commands_failed = metrics.commands - metrics.commands_ok
    detection = [
        float(row["detection_prob"])
        for row in commands
        if isinstance(row.get("detection_prob"), (int, float))
    ]
    metrics.mean_detection_prob = sum(detection) / len(detection) if detection else 0.0
    opsec: dict[str, int] = {}
    for row in commands:
        gate = str(row.get("opsec_gate", "") or "")
        if gate:
            opsec[gate] = opsec.get(gate, 0) + 1
    metrics.opsec = opsec
    verdict = next((row for row in reversed(rows) if row.get("kind") == "verdict"), {})
    run_end = next((row for row in reversed(rows) if row.get("kind") == "run_end"), {})
    metrics.coverage_pct = float(verdict.get("coverage_pct", 0.0) or 0.0)
    metrics.findings_confirmed = int(verdict.get("confirmed", 0) or 0)
    metrics.rounds = int(run_end.get("rounds", 0) or 0)
    metrics.status = str(run_end.get("status", "") or "")
    metrics.intents_total, metrics.intents_exhausted, metrics.decision_quality_mean = _graph_metrics(
        _read_graph(task_id, store_dir)
    )
    metrics.tokens_estimated = _ledger_tokens(task_id)
    timestamps = [float(row.get("ts", 0.0) or 0.0) for row in rows]
    metrics.duration_sec = max(0.0, max(timestamps) - min(timestamps)) if timestamps else 0.0
    if replay_stats:
        metrics.replay_hits = int(replay_stats.get("hits", 0) or 0)
        metrics.replay_misses = int(replay_stats.get("misses", 0) or 0)
    return metrics


_SUCCESS_STATUSES = frozenset({"done", "completed", "success", "succeeded", "goal_met"})


def _run_succeeded(run: Mapping[str, Any]) -> bool:
    """Return True when the run's own record says it succeeded.

    A lower-is-better metric (rounds, intents, commands) only counts as an
    improvement for a run that actually succeeded; otherwise giving up
    early would look like optimisation. Legacy metrics documents carry no
    status, so there the weakest admissible signal is a dispatched command.
    """
    status = str(run.get("status", "") or "").strip().lower()
    if status:
        return status in _SUCCESS_STATUSES
    return int(run.get("commands", 0) or 0) > 0


def compare(run: Mapping[str, Any], reference: Mapping[str, Any]) -> dict[str, Any]:
    """Compare one metrics document against a reference document.

    Args:
        run: Current metrics mapping.
        reference: Baseline metrics mapping with the same keys.

    Returns:
        ``reference-compare/v1`` with per-key deltas and improvement flags;
        keys absent from either side are skipped.
    """
    rows: dict[str, Any] = {}
    improved: list[str] = []
    regressed: list[str] = []
    succeeded = _run_succeeded(run)
    for key, current in run.items():
        if key in ("schema", "task", "opsec") or not isinstance(current, (int, float)):
            continue
        baseline = reference.get(key)
        if not isinstance(baseline, (int, float)):
            continue
        delta = float(current) - float(baseline)
        ratio = float(current) / float(baseline) if baseline else 0.0
        better = delta < 0 if key in _LOWER_IS_BETTER else delta > 0
        if delta == 0:
            better = None
        elif better and key in _LOWER_IS_BETTER and not succeeded:
            better = None
        rows[key] = {
            "run": current,
            "reference": baseline,
            "delta": round(delta, 4),
            "ratio": round(ratio, 4),
            "better": better,
        }
        if better is True:
            improved.append(key)
        elif better is False:
            regressed.append(key)
    return {"schema": SCHEMA_COMPARE, "rows": rows, "improved": improved, "regressed": regressed}


def _verb(command: str) -> str:
    parts = normalize_command(command).split()
    return parts[0] if parts else ""


def _lcs_length(left: Sequence[str], right: Sequence[str]) -> int:
    if not left or not right:
        return 0
    previous = [0] * (len(right) + 1)
    for item in left:
        current = [0]
        for index, other in enumerate(right, start=1):
            if item == other:
                current.append(previous[index - 1] + 1)
            else:
                current.append(max(previous[index], current[-1]))
        previous = current
    return previous[-1]


def policy_similarity(executed: Sequence[str], recorded: Sequence[str]) -> dict[str, Any]:
    """Compare the loop's action stream with a recorded reference stream.

    This is the benchmark's policy-distance metric: it does not require the
    loop to reproduce a command byte for byte, only to move through the same
    tool classes in the same order.

    Args:
        executed: Commands the loop actually dispatched.
        recorded: Reference commands.

    Returns:
        Mapping with multiset class overlap, longest-common-subsequence
        ratio, exact-command ratio and the compared lengths.
    """
    from collections import Counter

    executed_verbs = [verb for command in executed if (verb := _verb(command))]
    recorded_verbs = [verb for command in recorded if (verb := _verb(command))]
    if not recorded_verbs:
        return {
            "class_overlap": 0.0,
            "lcs_ratio": 0.0,
            "exact_ratio": 0.0,
            "recorded": 0,
            "executed": len(executed_verbs),
        }
    remaining = Counter(recorded_verbs)
    overlap = 0
    for verb in executed_verbs:
        if remaining[verb] > 0:
            remaining[verb] -= 1
            overlap += 1
    exact = len({normalize_command(c) for c in executed} & {normalize_command(c) for c in recorded})
    return {
        "class_overlap": round(overlap / len(recorded_verbs), 4),
        "lcs_ratio": round(_lcs_length(executed_verbs, recorded_verbs) / len(recorded_verbs), 4),
        "exact_ratio": round(exact / len(recorded_verbs), 4),
        "recorded": len(recorded_verbs),
        "executed": len(executed_verbs),
    }


def write_metrics(metrics: ReplayMetrics | Mapping[str, Any], path: Path) -> Path:
    """Persist a metrics document atomically.

    Args:
        metrics: Metrics object or mapping.
        path: Destination JSON path.

    Returns:
        The written path.
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = metrics.to_dict() if isinstance(metrics, ReplayMetrics) else dict(metrics)
    save_json(destination, payload)
    return destination


@dataclass(frozen=True)
class RecordedResult:
    """One recorded command outcome.

    Attributes:
        command: Original command line.
        output: Captured output, truncated for safety.
        ts: Recorded epoch timestamp, zero when absent.
    """

    command: str
    output: str
    ts: float = 0.0


def normalize_command(command: str, target: str = "") -> str:
    """Normalise a command line for recorded matching.

    Args:
        command: Raw command line.
        target: Optional target host replaced by ``{target}``.

    Returns:
        Lower-case, ANSI-free, whitespace-collapsed command with IP
        literals and the given target tokenised.
    """
    text = _ANSI_RE.sub("", str(command or ""))
    text = _SPACE_RE.sub(" ", text).strip().lower()
    if target:
        text = text.replace(str(target).lower(), "{target}")
    return text


def _tokens(command: str) -> frozenset[str]:
    return frozenset(normalize_command(command).split())


class RecordedCommandIndex:
    """Lookup structure over recorded command outcomes.

    Matching order is exact normalised command, target-tokenised
    template, then best token overlap of at least 0.6 within the same
    leading verb. Ties keep recording order.
    """

    def __init__(self, rows: Sequence[RecordedResult] = ()) -> None:
        """Build the index from recorded results."""
        self._rows = list(rows)
        self._exact: dict[str, RecordedResult] = {}
        self._template: dict[str, RecordedResult] = {}
        self._by_verb: dict[str, list[RecordedResult]] = {}
        for row in self._rows:
            key = normalize_command(row.command)
            self._exact.setdefault(key, row)
            self._template.setdefault(_IPV4_RE.sub("{target}", key), row)
            verb = key.split()[0] if key.split() else ""
            self._by_verb.setdefault(verb, []).append(row)

    @classmethod
    def from_jsonl(cls, path: Path) -> RecordedCommandIndex:
        """Load recorded rows from a JSONL file.

        Args:
            path: JSONL with ``command`` and ``output`` keys.

        Returns:
            Populated index; empty when the file is absent or invalid.
        """
        rows: list[RecordedResult] = []
        for data in _read_jsonl(Path(path)):
            command = str(data.get("command", "") or "")
            if not command:
                continue
            rows.append(
                RecordedResult(
                    command=command,
                    output=str(data.get("output", "") or "")[:SAFE_OUTPUT_CHARS],
                    ts=float(data.get("ts", 0.0) or 0.0),
                )
            )
        return cls(rows)

    def __len__(self) -> int:
        """Return the number of recorded rows."""
        return len(self._rows)

    def rows(self) -> list[RecordedResult]:
        """Return the recorded rows in insertion order."""
        return list(self._rows)

    def match_with_kind(self, command: str) -> tuple[RecordedResult | None, str]:
        """Return the recorded outcome and how it matched.

        Args:
            command: Command line.

        Returns:
            ``(result, kind)`` with kind ``exact``, ``template``, ``fuzzy``
            or ``miss``. Fuzzy matching is confined to recon/enum verbs so a
            credential or exploit step never borrows another technique's
            output.
        """
        key = normalize_command(command)
        if key in self._exact:
            return self._exact[key], "exact"
        template = _IPV4_RE.sub("{target}", key)
        if template in self._template:
            return self._template[template], "template"
        verb = key.split()[0] if key.split() else ""
        if verb not in SAFE_FUZZY_VERBS:
            return None, "miss"
        wanted = _tokens(command)
        best: tuple[float, RecordedResult] | None = None
        for row in self._by_verb.get(verb, []):
            candidate = _tokens(row.command)
            union = wanted | candidate
            score = len(wanted & candidate) / len(union) if union else 0.0
            if score >= _JACCARD_MIN and (best is None or score > best[0]):
                best = (score, row)
        if best is None:
            return None, "miss"
        return best[1], "fuzzy"

    def match(self, command: str) -> RecordedResult | None:
        """Return the recorded outcome for a command, or None."""
        return self.match_with_kind(command)[0]


class RecordedExecutor:
    """Callable executor that serves recorded outputs and never spawns.

    The loop's executor contract is ``Callable[[str], str]``. Unmatched
    commands return a failure string so the loop's own failure handling
    still reacts, and hit/miss counters feed the benchmark metrics.
    """

    MISS_OUTPUT = "execution failed: replay miss"

    def __init__(self, index: RecordedCommandIndex, strict: bool = False) -> None:
        """Bind the recorded index.

        Args:
            index: Recorded command lookup.
            strict: When True, a miss raises instead of returning text.
        """
        self._index = index
        self._strict = strict
        self.hits = 0
        self.misses = 0
        self.match_kinds = {"exact": 0, "template": 0, "fuzzy": 0}
        self.calls: list[dict[str, Any]] = []

    def __call__(self, command: str) -> str:
        """Serve one command from the recording.

        Args:
            command: Command line proposed by the loop.

        Returns:
            Recorded output, or the miss marker.
        """
        result, kind = self._index.match_with_kind(command)
        if result is None:
            self.misses += 1
            self.calls.append({"command": command, "hit": False, "kind": kind, "ts": 0.0})
            if self._strict:
                raise KeyError(f"no recording for command: {command[:200]}")
            return self.MISS_OUTPUT
        self.hits += 1
        self.match_kinds[kind] = self.match_kinds.get(kind, 0) + 1
        self.calls.append({"command": command, "hit": True, "kind": kind, "ts": result.ts})
        return result.output

    def stats(self) -> dict[str, int]:
        """Return hit, miss and per-match-kind counters."""
        return {
            "hits": self.hits,
            "misses": self.misses,
            "exact_hits": self.match_kinds.get("exact", 0),
            "template_hits": self.match_kinds.get("template", 0),
            "fuzzy_hits": self.match_kinds.get("fuzzy", 0),
        }

    def simulated_timestamps(self) -> list[float]:
        """Return recorded timestamps of the matched commands in order."""
        return [float(call["ts"]) for call in self.calls if call["hit"] and call["ts"]]
