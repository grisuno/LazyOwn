from __future__ import annotations

import json
import math
import re
import shlex
import shutil
from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from modules.lazy_loop import Budget, ExplorationNode, InterceptQueue

_MAX_COMMAND_CHARS = 300
_LLM_STEP_TOKENS = 800
_TEXT_TOOL_MAX_TURNS = 4
_TEXT_TOOL_MAX_REPAIRS = 2
_TEXT_TOOL_TOKENS = 1200
_TEXT_TOOL_OUTPUT_CHARS = 4000
_TEXT_TOOL_HISTORY = 8
_TEXT_TOOL_CONTEXT_CHARS = 3000
_TEXT_TOOL_CATALOG_MAX = 20
_TEXT_TOOL_CATALOG_MIN = 8
_TEXT_TOOL_EXCLUDED_VERBS = frozenset({"auto_pwn"})
_SHELL_BUILTINS = frozenset(
    {"cd", "echo", "export", "pwd", "printf", "set", "source", "test", "true", "false", "unset", "."}
)
_CATALOG_STOPWORDS = frozenset(
    {
        "about",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "be",
        "been",
        "being",
        "both",
        "but",
        "can",
        "command",
        "commands",
        "could",
        "did",
        "do",
        "does",
        "down",
        "each",
        "either",
        "every",
        "find",
        "finds",
        "first",
        "for",
        "from",
        "get",
        "gets",
        "give",
        "gives",
        "had",
        "has",
        "have",
        "here",
        "host",
        "hosts",
        "how",
        "into",
        "is",
        "it",
        "its",
        "just",
        "last",
        "make",
        "makes",
        "may",
        "might",
        "more",
        "most",
        "must",
        "need",
        "needs",
        "new",
        "next",
        "not",
        "now",
        "old",
        "one",
        "only",
        "or",
        "other",
        "our",
        "out",
        "over",
        "own",
        "per",
        "please",
        "run",
        "running",
        "runs",
        "same",
        "show",
        "shows",
        "some",
        "such",
        "target",
        "targets",
        "than",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "two",
        "under",
        "up",
        "use",
        "used",
        "using",
        "very",
        "via",
        "want",
        "wants",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "without",
        "would",
        "you",
        "your",
    }
)
_LINE_LEAD = re.compile(r"^[\d\-\*\.\)\s]+")
_FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*[ \t]*\n?(.*?)(?:```|\Z)", re.DOTALL)
_JSON_KEY_RE = re.compile(r'^\s*["\']?(?:command|cmd|reason|mitre|arguments?|args)["\']?\s*:', re.IGNORECASE)
_JSON_COMMAND_VALUE_RE = re.compile(r'"(?:command|cmd)"\s*:\s*"((?:[^"\\]|\\.)*)"', re.IGNORECASE)
_DESTRUCTIVE_HEADS = frozenset(
    {
        "killall",
        "pkill",
        "kill",
        "shutdown",
        "reboot",
        "halt",
        "poweroff",
        "init",
        "mkfs",
        "dd",
        "wipefs",
        "shred",
        "tmux",
        "systemctl",
        "service",
        "crontab",
        "userdel",
        "usermod",
        "groupdel",
        "passwd",
        "chattr",
        "iptables",
        "nft",
        "ufw",
    }
)


_ENV_PROBE_HEADS = frozenset(
    {
        "cd",
        "pwd",
        "which",
        "whereis",
        "python",
        "python3",
        "env",
        "export",
        "bash",
        "sh",
        "id",
        "uname",
        "hostname",
        "whoami",
        "ps",
        "netstat",
        "ss",
        "ip",
        "ifconfig",
    }
)
_PROBE_CONTEXT_WORDS = ("shell", "whoami", "post", "privesc", "privilege", "user", "session", "lateral", "foothold")


def _is_environment_probe(command: str, intent_text: str) -> bool:
    """Return True for shell/environment debugging, not campaign work.

    A weak model that hits a command error tends to spend its budget
    exploring the operator host (``cd``, ``ls``, ``python -m lazyown``).
    That is not an action against the target. File inspection is allowed
    only when the intent is explicitly about a file/ZIP/loot artefact.

    Args:
        command: Candidate command line.
        intent_text: Intent the worker is executing.

    Returns:
        True when the command must be rejected as environment probing.
    """
    text = str(command or "").strip()
    if not text:
        return True
    first_segment = re.split(r"[;&|]", text, maxsplit=1)[0].strip()
    head = first_segment.split(maxsplit=1)[0].strip().lower() if first_segment else ""
    intent_low = str(intent_text or "").lower()
    probe_allowed = any(word in intent_low for word in _PROBE_CONTEXT_WORDS)
    if head in _ENV_PROBE_HEADS:
        return not probe_allowed
    if head in ("ls", "find", "cat", "head", "tail", "grep"):
        intent_low = str(intent_text or "").lower()
        allowed = any(
            word in intent_low for word in ("zip", "file", "loot", "collect", "download", "exfil", "bloodhound")
        )
        if not allowed:
            return True
    return False


def _looks_like_command_fragment(command: str) -> bool:
    """Return True when a line is a JSON/prose fragment, not a command.

    A truncated model reply commonly leaks a lone ``"reason": "`` or a
    half-written object into the candidate list; executing that produces
    an ``Unterminated quoted string`` shell error and burns the intent's
    tool budget. A real command starts with a program token, never with a
    quote/bracket or a bare JSON key.

    Args:
        command: Candidate line.

    Returns:
        True when the line must never reach the shell.
    """
    text = str(command or "").strip()
    if not text:
        return True
    if text[0] in "\"'{[(":
        return True
    if _JSON_KEY_RE.match(text):
        return True
    if re.search(r'["\']\s*:', text):
        return True
    if text.count('"') % 2:
        return True
    return False


def _parse_text_tool(reply: str) -> dict | None:
    """Parse one native-text tool decision.

    Completion-only backends (a llama.cpp server without function calling)
    cannot answer the OpenAI tool protocol, so the worker speaks a tiny
    JSON text protocol instead: ``run_command`` or ``finish``. A whole
    reply that is one JSON object is accepted, and so is the first fenced
    block when the reply wraps it in prose; inline JSON fragments outside a
    fence are never turned into a command.

    Args:
        reply: Raw model reply.

    Returns:
        ``{"tool": "run_command", "command": ..., "why": ...}`` or
        ``{"tool": "finish", "summary": ...}``; ``None`` when the reply
        carries no usable decision.
    """
    text = str(reply or "").strip()
    if not text:
        return None
    data = None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if data is None:
        match = _FENCE_RE.search(text)
        if match is not None:
            text = match.group(1).strip()
            try:
                data = json.loads(text)
            except ValueError:
                data = None
    if isinstance(data, dict):
        tool = str(data.get("tool") or data.get("action") or "").strip().lower()
        if not tool and (data.get("command") or data.get("cmd")):
            tool = "run_command"
        if tool in ("finish", "done", "complete", "goal_met"):
            return {"tool": "finish", "summary": str(data.get("summary") or data.get("reason") or "")[:1200]}
        if tool in ("ask_operator", "operator"):
            question = str(data.get("question") or data.get("text") or "").strip()
            if question:
                return {
                    "tool": "ask_operator",
                    "question": question[:2000],
                    "url": str(data.get("url") or "")[:2000],
                    "image_path": str(data.get("image_path") or "")[:1000],
                }
            return None
        if tool in ("record_fact", "fact"):
            text = str(data.get("text") or data.get("summary") or data.get("reason") or "").strip()
            return {"tool": "record_fact", "text": text[:1200]} if text else None
        if tool in ("add_hint", "hint"):
            text = str(data.get("text") or data.get("summary") or data.get("reason") or "").strip()
            return {"tool": "add_hint", "text": text[:300]} if text else None
        if tool in ("report_finding", "finding"):
            summary = str(data.get("summary") or data.get("text") or "").strip()
            severity = str(data.get("severity") or "medium").strip().lower()
            if severity not in ("info", "low", "medium", "high", "critical"):
                severity = "medium"
            if summary:
                return {
                    "tool": "report_finding",
                    "summary": summary[:1200],
                    "severity": severity,
                    "evidence": str(data.get("evidence") or "")[:2000],
                }
            return None
        if tool in ("record_asset", "asset"):
            kind = str(data.get("kind") or "").strip().lower()
            value = str(data.get("value") or data.get("text") or "").strip()
            return {"tool": "record_asset", "kind": kind, "value": value[:300]} if value else None
        if tool in ("record_coverage", "coverage"):
            surface = str(data.get("surface") or "").strip()
            risk = str(data.get("risk_area") or data.get("risk") or "").strip()
            outcome = str(data.get("outcome") or "").strip().lower()
            if surface and risk:
                return {
                    "tool": "record_coverage",
                    "surface": surface[:400],
                    "risk_area": risk[:80],
                    "outcome": outcome,
                    "evidence": str(data.get("evidence") or "")[:1200],
                    "reason": str(data.get("reason") or "")[:1200],
                }
            return None
        if tool in ("search_all_worker_traces", "search_traces", "trace_search"):
            query = str(data.get("query") or data.get("text") or "").strip()
            return {"tool": "search_all_worker_traces", "query": query[:200]} if query else None
        if tool in ("list_worker_traces", "list_traces"):
            return {"tool": "list_worker_traces"}
        if tool in ("get_worker_trace", "get_trace"):
            try:
                intent_id = int(data.get("intent_id") or 0)
            except (TypeError, ValueError):
                intent_id = 0
            return {"tool": "get_worker_trace", "intent_id": intent_id}
        if tool in ("run_command", "exec", "shell"):
            command = data.get("command") or data.get("cmd")
            if not command and isinstance(data.get("arguments"), dict):
                command = data["arguments"].get("command")
            if command and not _looks_like_command_fragment(str(command)):
                return {
                    "tool": "run_command",
                    "command": str(command),
                    "why": str(data.get("why") or data.get("reason") or "")[:300],
                }
            return None
    for command in _extract_llm_commands(text):
        if _looks_like_shell_command(command):
            return {"tool": "run_command", "command": command, "why": ""}
    lowered = text.lower()
    if any(word in lowered for word in ("finish", "done", "complete", "goal met", "objective met")):
        return {"tool": "finish", "summary": text[:1200]}
    return None


def _json_command_values(text: str) -> list[str]:
    """Extract complete command values from a truncated JSON reply.

    Args:
        text: Raw model reply.

    Returns:
        Decoded command strings, in first-seen order.
    """
    out: list[str] = []
    for match in _JSON_COMMAND_VALUE_RE.finditer(str(text or "")):
        raw = match.group(1)
        try:
            value = json.loads(f'"{raw}"')
        except ValueError:
            value = raw
        value = str(value or "").strip()
        if value:
            out.append(value)
    return out


def _looks_like_shell_command(line: str) -> bool:
    """Return whether a bare line starts with something the shell can run."""
    try:
        argv = shlex.split(str(line or ""))
    except ValueError:
        return False
    if not argv:
        return False
    head = argv[0]
    if head in _SHELL_BUILTINS:
        return True
    if shutil.which(head):
        return True
    try:
        from modules.auto_registry import is_routable_command

        return bool(is_routable_command(str(line)))
    except Exception:
        return False


def _looks_jsonish(text: str) -> bool:
    """Return True when a model reply claims to be JSON output.

    Args:
        text: Raw model reply.

    Returns:
        True for object/array starts or a JSON key the prompt asked for.
    """
    stripped = str(text or "").lstrip()
    if stripped.startswith(("{", "[")):
        return True
    lowered = stripped.lower()
    return any(marker in lowered for marker in ('"command"', '"cmd"', '"reason"', '"mitre"'))


def _is_destructive_or_malformed(command: str) -> bool:
    """Return True for commands an unattended loop must never execute.

    Covers operator-host destructive heads (killall, tmux kill-session,
    systemctl ...), flag-fragment fragments after a lost verb, and JSON /
    prose fragments a truncated model turn leaked.

    Args:
        command: Proposed shell command.

    Returns:
        True when the command must be dropped before execution.
    """
    if _looks_like_command_fragment(command):
        return True
    head = command.split(maxsplit=1)[0]
    return head in _DESTRUCTIVE_HEADS or command.startswith("-")


def _capable_member_chain(members: list) -> list[dict]:
    """Filter one member chain down to tool-calling-capable legs.

    Worker command generation is an executed-untrusted surface: toy local
    models (ollama and friends) cannot hold a tool-calling contract and
    emit destructive nonsense, so they never propose loop commands. The
    gate mirrors :func:`modules.lazy_agent.resolve_agentic_model`.

    Args:
        members: Pool member dicts (``model`` like ``backend:name``).

    Returns:
        The capable subset, priority-ordered; empty when none qualify.
    """
    from modules.lazy_agent import CLIENT_BACKENDS

    out: list[dict] = []
    for member in members or []:
        if not isinstance(member, dict):
            continue
        spec = str(member.get("model", "") or "")
        backend, _, name = spec.partition(":")
        if backend in CLIENT_BACKENDS and name:
            out.append(member)
    return out


def _planner_temperature() -> float:
    """Return the deterministic planner temperature, defaulting to greedy.

    Delegates to :func:`modules.lazy_loop.planner_temperature` so the pinned
    value lives in one place; any import or config failure falls back to a
    fully greedy ``0.0`` rather than reintroducing sampling noise.
    """
    try:
        from modules.lazy_loop import planner_temperature

        return planner_temperature()
    except Exception:
        return 0.0


def _verb_of(command: str) -> str:
    """Return the leading verb of a command for attribution demotion."""
    try:
        from modules.outcome_attribution import verb_of

        return verb_of(command)
    except Exception:
        return ""


def _loop_deterministic() -> bool:
    """Return whether the loop runs in fully reproducible mode.

    In deterministic mode the worker prefers its heuristic, evidence-based
    steps and only consults the LLM when the deterministic layer produced
    nothing, so an identical engagement state replays the same primary
    action without any model variance. The flag is read from
    ``payload.json:loop_deterministic`` (default off) and never raises.
    """
    try:
        from core.config import load_payload

        return bool((load_payload() or {}).get("loop_deterministic", False))
    except Exception:
        return False


def _is_placeholder_steps(steps: list[str]) -> bool:
    """Return True when steps carry no real probe, only a no-target notice.

    The heuristic planner emits a single ``echo no-target`` line when scope is
    missing; that is not a reproducible action worth preferring over the LLM
    fallback, so deterministic mode still defers to the model in that case.
    """
    if not steps:
        return True
    if len(steps) == 1 and steps[0].startswith("echo no-target"):
        return True
    return False


def _strip_command(raw: str) -> str:
    """Normalise one proposed command line into a bare shell string."""
    return _LINE_LEAD.sub("", str(raw or "").strip()).strip("`").strip()


def _extract_llm_commands(reply: str) -> list[str]:
    """Parse planner output into an ordered, de-duplicated command list.

    The planner is asked for a JSON array of ``{"command", "reason", "mitre"}``
    objects; this honours that contract first so a well-formed reply is parsed
    exactly. A model that ignores the contract and emits bare lines still
    degrades gracefully through the legacy line parser, so no backend regresses
    to zero suggestions. Order is preserved and duplicates collapse, which is
    what makes the downstream ledger candidate list stable.

    Args:
        reply: The raw model reply.

    Returns:
        Up to a bounded set of candidate command strings, in first-seen order.
    """
    text = str(reply or "").strip()
    if not text:
        return []
    commands: list[str] = []
    seen: set[str] = set()

    def _push(value: str) -> None:
        command = _strip_command(value)
        if not command or len(command) > _MAX_COMMAND_CHARS:
            return
        if _looks_like_command_fragment(command):
            return
        if command in seen:
            return
        seen.add(command)
        commands.append(command)

    parsed = _try_json_commands(text)
    if parsed is not None:
        for item in parsed:
            _push(item)
        return commands
    if _looks_jsonish(text):
        candidate = text
        if not candidate.startswith(("{", "[")):
            match = _FENCE_RE.search(candidate)
            if match is not None:
                candidate = match.group(1).strip()
        if candidate.startswith(("{", "[")):
            for item in _json_command_values(candidate):
                _push(item)
        return commands
    for line in text.splitlines():
        _push(line)
    return commands


def _try_json_commands(text: str) -> list[str] | None:
    """Return command strings from a JSON array reply, or None when not JSON.

    Args:
        text: The trimmed model reply.

    Returns:
        The extracted ``command`` fields when the reply is a JSON array of
        objects (or strings), otherwise ``None`` so the caller can fall back to
        line parsing. A fenced ```json block is unwrapped first.
    """

    def _from_data(data) -> list[str] | None:
        out: list[str] = []
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, Mapping):
                value = item.get("command") or item.get("cmd") or ""
                if value:
                    out.append(str(value))
            elif isinstance(item, str):
                out.append(item)
        return out if out else None

    candidates = [text]
    if text.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z0-9]*\n?", "", text)
        candidates.append(re.sub(r"\n?```$", "", stripped).strip())
    match = _FENCE_RE.search(text)
    if match is not None:
        candidates.append(match.group(1).strip())
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        values = _from_data(data)
        if values is not None:
            return values
    return None


class WorkerAgenticMixin:
    """Tool-calling agent loop and LLM step planning for a loop worker.

    Groups the agentic path: the guard-enforced tool catalogue handed to
    the model, the invariant system prompt, the multi-attempt agent
    session, operator steer drainage, stop-reason checkpoints and the
    deterministic LLM step suggestions used when tool-calling is off.
    Every method binds to the host ``Worker`` through ``self``.
    """

    def _agent_checkpoint(self, intent: ExplorationNode) -> str:
        """Return the stop reason for the agent loop, or empty to continue."""
        from modules.lazy_loop import Budget

        if getattr(self, "_execution_trip", ""):
            return "execution-guard"
        if (self.store.get(self.task_id) or {}).get("status") == "paused":
            return "paused"
        if self.store.killed(self.task_id, intent.node_id):
            return "killed"
        if self.store.expired(self.task_id):
            return "expired"
        try:
            if not Budget(self.store).check(self.task_id)["ok"]:
                return "budget"
        except Exception:
            pass
        return ""

    def _drain_steer(self, intent: ExplorationNode) -> str:
        """Return and clear a pending operator steer as a model message."""
        steer = self.store.steer_for(self.task_id, intent.node_id)
        if not steer:
            return ""
        self.store.clear_steer(self.task_id, intent.node_id)
        self.activity.emit(
            self.name, "steer", f"delivered to agent as operator message: {steer}", intent_id=intent.node_id
        )
        return steer

    def _ask_operator(self, intent: ExplorationNode, question: str, url: str = "", image_path: str = "") -> str:
        """Queue one operator question and mark this intent for pausing.

        Args:
            intent: Intent that cannot proceed alone.
            question: Precise request for the operator.
            url: Optional page the operator must complete in the browser.
            image_path: Optional screenshot path recorded as text.

        Returns:
            Model-facing delivery message, or a rejection when disabled/empty.
        """
        from modules.loop import operator_questions

        try:
            from modules import orchestrator_config

            settings = orchestrator_config.loop_intel_config("ask_operator")
        except Exception:
            settings = {}
        if not settings.get("enabled", True):
            return "rejected: ask_operator is disabled by the orchestrator configuration"
        text = str(question or "").strip()
        if not text:
            return "rejected: question is required"
        try:
            item = operator_questions.OperatorQuestionStore().create(
                self.task_id, int(intent.node_id), text, url=url, image_path=image_path
            )
        except ValueError as exc:
            return f"rejected: {exc}"
        self._operator_question_id = str(item.get("id", ""))
        self.activity.emit(
            self.name,
            "operator-question",
            f"{self._operator_question_id}: {text[:200]}",
            intent_id=intent.node_id,
        )
        message = (
            f"Question {self._operator_question_id} delivered to the operator. This intent is pausing now: "
            "finish this step, record everything you already know as facts, and stop. "
            "The operator's answer resumes this intent."
        )
        if url:
            message += f" Operator page: {url}"
        return message

    def _settle_operator_question(self, intent: ExplorationNode, outcome: dict) -> bool:
        """Apply the operator-question outcome to one intent.

        Args:
            intent: Intent that asked.
            outcome: Execution outcome dict to mutate.

        Returns:
            True when this run asked the operator.
        """
        question_id = str(getattr(self, "_operator_question_id", "") or "")
        if not question_id:
            return False
        try:
            from modules.loop.operator_questions import OperatorQuestionStore

            item = OperatorQuestionStore().get(question_id)
        except Exception:
            item = None
        still_pending = (item or {}).get("status") == "pending"
        outcome["state"] = "blocked" if still_pending else "pending"
        outcome["operator_question"] = question_id
        self.activity.emit(
            self.name,
            "operator-question",
            f"{question_id}: intent #{intent.node_id} "
            f"{'paused pending answer' if still_pending else 'answer already received; requeueing'}",
            intent_id=intent.node_id,
        )
        return True

    def _agent_preflight(self, intent: ExplorationNode, command: str) -> str:
        """Guard preflight for agent side channels; empty when allowed.

        Background jobs and persistent-shell commands must pass the same
        scope, deny-constraint, binary and guard checks as foreground
        steps; returns the refusal text or an empty string.
        """
        target = self._target_for(intent)
        if target and not self._scope_allows_target(target):
            return "[SYSTEM] blocked by scope policy: target outside authorized scope."
        denied = self._denied(command)
        if denied:
            return f"[SYSTEM] blocked by deny constraint '{denied}'."
        sudo_ok, _sudo_reason = self._sudo_guard(intent, command)
        if not sudo_ok:
            return "[SYSTEM] skipped: sudo requires a terminal and this loop is unattended."
        gap = self._missing_tool(command)
        if gap:
            return f"[SYSTEM] skipped: binary '{gap}' is not installed."
        decision = self.guard.check("Bash", command, source="worker-side-channel", intent_id=intent.node_id)
        self.activity.emit(
            self.name,
            "tool",
            f"[{decision['action']}] (side-channel) {command[:200]}",
            intent_id=intent.node_id,
            tool_use_id=str(decision.get("tool_use_id", "")),
        )
        if decision["action"] == "deny":
            return f"[SYSTEM] blocked by guard: {decision.get('reason', 'denied')}."
        if (
            decision["action"] == "ask"
            and not self._auto_approve(command)
            and not (self._turbo_enabled() and not decision.get("human_only"))
        ):
            return "[SYSTEM] held for approval; run it as a foreground command instead so the operator can decide."
        return ""

    def _agent_tools(
        self,
        intent: ExplorationNode,
        executor,
        transcripts: list,
        budget: Budget,
        intercept: InterceptQueue,
        retry_state: dict,
    ) -> list[dict]:
        """Tool specs handed to the agentic worker (guard-enforced)."""
        from modules.lazy_loop import FindingService

        def get_intent_context(intent_id: int = 0, before: int = 0, limit: int = 16) -> str:
            """Read the evidence explicitly linked to an intent (default: yours).

            Args:
                intent_id: Intent to inspect, 0 for the assigned intent.
                before: Older reference id cursor for paging.
                limit: Page size, 1..50.
            """
            from modules.loop import intent_context

            wanted = int(intent_id or intent.node_id)
            try:
                data = intent_context.references(self.graph, wanted, before=int(before or 0), limit=int(limit or 16))
            except KeyError as exc:
                return f"[SYSTEM] {exc}"
            if not data["references"]:
                return f"intent #{wanted} has no explicitly linked evidence"
            return json.dumps(data, default=str)

        def run_command(command: str = "", background: bool = False) -> str:
            """Run one shell probe/verb through scope, guard and audit.

            With ``background`` the command is launched as a tracked job
            (job_status/job_output) instead of blocking the model turn.
            """
            reason = self._agent_checkpoint(intent)
            if reason:
                return f"[SYSTEM] stop requested: {reason}. Reply with your final summary now."
            if background:
                refusal = self._agent_preflight(intent, command)
                if refusal:
                    return refusal
                return self._start_background_job(command, intent, transcripts)
            output, status, detail = self._guard_step(intent, command, executor, budget, intercept, retry_state)
            if getattr(self, "_execution_trip", ""):
                return (
                    f"[SYSTEM] execution guard tripped: {self._execution_trip}. "
                    "Stop repeating that call and reply with your final summary now."
                )
            if status == "blocked":
                return f"[SYSTEM] blocked by policy: {detail}. Do not retry that exact command."
            if status == "skipped":
                return f"[SYSTEM] skipped: binary '{detail}' is not installed. Use another approach."
            transcripts.append((command, output))
            self._learn_os(intent, command, output)
            self._absorb_reaction(intent, command, output)
            steer = self._drain_steer(intent)
            if steer:
                output = f"[OPERATOR MESSAGE] {steer}\nAdjust course accordingly before continuing.\n{output}"
            return output or "(no output)"

        def record_fact(text: str = "") -> str:
            """Persist one observed or inferred fact on the exploration graph."""
            node = self.graph.add_node(
                "fact", str(text)[:600], state="done", meta={"agent": True, "intent": intent.node_id}
            )
            self.graph.add_edge(intent.node_id, node.node_id, "yields")
            self.activity.emit(self.name, "agent-fact", str(text)[:300], intent_id=intent.node_id)
            return f"fact recorded as #{node.node_id}"

        def report_finding(name: str = "", evidence: str = "", severity: str = "medium") -> str:
            """Record a verified vulnerability with the captured evidence."""
            proof = str(evidence or "").strip()
            if not proof:
                return "rejected: evidence is required; run the proof command first"
            if transcripts:
                needle = proof[:120].lower()
                if not any(needle in f"{command}\n{output}".lower() for command, output in transcripts):
                    return "rejected: evidence does not match captured command output"
            finding = FindingService(self.task_id, self.graph, self.activity, self.store).report(
                name=name or "agent finding",
                summary=proof[:400],
                poc=proof,
                severity=severity,
                intent_id=intent.node_id,
            )
            finding.meta["status"] = "verified"
            finding.meta["evidence"] = proof[:2000]
            return f"finding #{finding.node_id} [{finding.meta.get('severity')}] recorded"

        def record_coverage(
            surface: str = "",
            risk_area: str = "",
            outcome: str = "",
            evidence: str = "",
            reason: str = "",
        ) -> str:
            """Record what was examined for one risk class, including negatives."""
            try:
                from modules.loop import coverage_ledger

                row = coverage_ledger.record(
                    self.task_id,
                    surface,
                    risk_area,
                    outcome,
                    evidence=evidence,
                    reason=reason,
                    worker=self.name,
                    intent_id=intent.node_id,
                )
            except Exception as exc:
                return f"coverage rejected: {str(exc)[:160]}"
            self.activity.emit(
                self.name,
                "coverage",
                f"{row.get('surface')} [{row.get('risk_area')}] {row.get('outcome')}",
                intent_id=intent.node_id,
            )
            return f"coverage recorded: {row.get('outcome')}"

        def record_asset(kind: str = "", value: str = "") -> str:
            """Persist one discovered asset and anchor it to this intent."""
            try:
                asset = self.assets.insert(str(kind), str(value), task_id=self.task_id)
            except Exception as exc:
                return f"asset rejected: {str(exc)[:160]}"
            self.graph.anchor(intent.node_id, asset.asset_id)
            self.activity.emit(self.name, "asset", f"{kind}:{value} (#{asset.asset_id})", intent_id=intent.node_id)
            return f"asset #{asset.asset_id} recorded"

        def search_all_worker_traces(query: str = "", limit: int = 20) -> str:
            """Search other intents' traces; own steps are already in context."""
            from modules.loop import traces

            cap = max(1, min(50, int(limit or 20)))
            hits = self.activity.search(str(query or ""), exclude_intent=int(intent.node_id))
            compact = traces.compact_hits(hits, cap)
            return json.dumps(compact) if compact else "no hits"

        def list_worker_traces(q: str = "", limit: int = 50) -> str:
            """List executed intents that have a trace, with state and summary."""
            from modules.loop import traces

            return json.dumps(traces.executed_works(self.graph, q=q, limit=limit), ensure_ascii=False)

        def get_worker_trace(intent_id: int = 0, q: str = "", step_ids=None, limit: int = 50) -> str:
            """Return one intent's step flow, a keyword filter, or full step details."""
            from modules.loop import traces

            try:
                payload = traces.trace_view(self.activity, intent_id, q=q, step_ids=step_ids, limit=limit)
            except (KeyError, ValueError) as exc:
                return f"rejected: {exc}"
            return json.dumps(payload, default=str)

        def traffic_search(query: str = "") -> str:
            """Search captured command/traffic records by keyword."""
            hits = self.traffic.search(str(query), limit=5)
            compact = [
                {
                    "command": str(row.get("command", ""))[:160],
                    "preview": str(row.get("preview", ""))[:200],
                    "digest": str(row.get("digest", ""))[:12],
                }
                for row in hits
            ]
            return json.dumps(compact, ensure_ascii=False)[:1500] or "no hits"

        def diff_identity(baseline_id: str = "", comparison_id: str = "") -> str:
            """Compare two captured exchanges for authorization testing."""
            from modules.loop import identity_diff

            try:
                result = identity_diff.diff_task_identity(self.task_id, baseline_id, comparison_id)
            except (KeyError, ValueError, PermissionError) as exc:
                return f"rejected: {exc}"
            return json.dumps(result, ensure_ascii=False)[:3000]

        def graph_state() -> str:
            """Compact exploration overview plus already-discovered assets.

            Projects the global asset coverage next to the exploration graph so
            the agent sees what recon already produced (services, ports, hosts)
            and does not re-scan intel the bootstrap already ingested, which is
            why the exploration graph alone can read as nearly empty.
            """
            overview = self.graph.overview()
            compact = {
                "facts_total": overview.get("facts", 0),
                "findings": overview.get("findings", 0),
                "recent_facts": [str(f.get("text", ""))[:160] for f in overview.get("fact_list", [])[-6:]],
                "open_intents": [
                    str(i.get("text", ""))[:120]
                    for i in overview.get("intents", [])
                    if i.get("state") in ("open", "running", "pending")
                ][:6],
            }
            try:
                coverage = self.assets.coverage()
                services = self.assets.list("service")
                compact["known_assets"] = {
                    "total": coverage.get("total", 0),
                    "tested": coverage.get("tested", 0),
                    "by_type": coverage.get("by_type", {}),
                    "services": [str(node.value)[:60] for node in services[:8]],
                }
            except Exception:
                pass
            return json.dumps(compact, ensure_ascii=False)[:1500]

        def task_brief() -> str:
            """Return the live coordination snapshot for this task."""
            from modules.loop import task_brief as _brief

            return _brief.as_json(_brief.build(self.task_id, self.graph, self.assets, self.store))

        def lease_status(intent_id: int = 0) -> str:
            """List live claim leases for this task, optionally one intent."""
            import json as _json

            from modules.loop.leases import LeaseStore

            rows = LeaseStore().list_active(self.task_id)
            if int(intent_id or 0):
                rows = [row for row in rows if row["node_id"] == int(intent_id)]
            return _json.dumps({"leases": rows}, default=str)[:4000]

        def wait_for_lease(intent_id: int, max_wait_s: int = 120) -> str:
            """Wait for one intent's claim lease, then claim it."""
            import json as _json

            from modules.loop.leases import LeaseStore

            result = LeaseStore().wait_free(
                self.task_id,
                int(intent_id),
                self.name,
                max_wait_s=float(max_wait_s or 120),
            )
            return _json.dumps(result, default=str)

        def knowledge_lookup(source: str = "", query: str = "", limit: int = 5) -> str:
            """Look up ATT&CK, CWE or WSTG entries in the offline knowledge pack."""
            from modules.loop import knowledge_pack

            try:
                return knowledge_pack.render(source, query, int(limit or 5))
            except ValueError as exc:
                return f"rejected: {exc}"

        def skill(name: str = "", args: str = "") -> str:
            """Load one named skill document and meter the request."""
            from modules.lazy_skills import get_skill, list_skills
            from modules.loop import skill_usage

            entry = get_skill(name)
            skill_usage.record(
                name,
                agent=self.name,
                task_id=self.task_id,
                intent_id=intent.node_id,
                found=bool(entry),
                args_len=len(str(args or "")),
            )
            if entry is None:
                available = ", ".join(item["name"] for item in list_skills()[:12])
                return f"rejected: unknown skill '{name}'. Available: {available or '(none)'}"
            try:
                with open(entry["path"], encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError as exc:
                return f"rejected: skill document unreadable: {str(exc)[:160]}"
            return f"[skill {entry['name']}]\n{text[:6000]}"

        def ask_operator(question: str = "", url: str = "", image_path: str = "") -> str:
            """Ask the operator for input and pause this intent until answered."""
            from modules.agent_signal import stop_result

            message = self._ask_operator(intent, question, url, image_path)
            if getattr(self, "_operator_question_id", ""):
                return stop_result(message)
            return message

        def record_discovery_coverage(
            host: str = "",
            wordlist: str = "",
            entries_tested: int = 0,
            nested_paths=None,
            parameters_tested=None,
            method_matrix=None,
            static_docs_js_reviewed=None,
            surface: str = "",
        ) -> str:
            """Record the five discovery checks before declaring a route space exhausted."""
            from modules.loop import discovery_gate

            artifact = discovery_gate.DiscoveryArtifact.from_mapping(
                {
                    "wordlist": wordlist,
                    "entries_tested": entries_tested,
                    "nested_paths": nested_paths,
                    "parameters_tested": parameters_tested,
                    "method_matrix": method_matrix,
                    "static_docs_js_reviewed": static_docs_js_reviewed,
                }
            )
            try:
                node = discovery_gate.record(self.graph, host, artifact, activity=self.activity, surface=surface)
            except ValueError as exc:
                return f"rejected: {exc}"
            return f"discovery coverage #{node.node_id} for {host}: {artifact.summary()}"

        def shell_open() -> str:
            """Open a persistent bash session for multi-step shell work."""
            return self._open_shell_session(intent)

        def shell_send(command: str = "") -> str:
            """Run one guarded command in the persistent shell session."""
            result = self._send_shell(command, intent)
            self._observe_execution_guards(intent, command, str(result or ""))
            if getattr(self, "_execution_trip", ""):
                return (
                    f"{result}\n[SYSTEM] execution guard tripped: {self._execution_trip}. "
                    "Stop repeating and reply with your final summary now."
                )
            return result

        def job_status(job_id: str = "") -> str:
            """Report whether one background job is still running."""
            entry = self._jobs.get(str(job_id))
            if entry is None:
                return f"unknown job: {job_id}"
            state = "done" if entry.get("done") else "running"
            return f"{job_id}: {state} ({len(entry.get('output', []))} output lines)"

        def job_output(job_id: str = "") -> str:
            """Return the tail of one background job's output."""
            entry = self._jobs.get(str(job_id))
            if entry is None:
                return f"unknown job: {job_id}"
            state = "done" if entry.get("done") else "running"
            tail = "".join(entry.get("output", [])[-80:])
            return f"{job_id} [{state}]\n{tail[-3000:] or '(no output yet)'}"

        specs = [
            {
                "name": "run_command",
                "func": run_command,
                "description": "Execute one shell command or LazyOwn verb; returns its output. "
                "All calls pass scope, guard and audit.",
                "parameters": {"command": {"type": "string", "description": "Command line to execute"}},
                "required": ["command"],
            },
            {
                "name": "record_fact",
                "func": record_fact,
                "description": "Persist one factual observation (positive or negative).",
                "parameters": {"text": {"type": "string", "description": "Fact text with evidence"}},
                "required": ["text"],
            },
            {
                "name": "report_finding",
                "func": report_finding,
                "description": "Record a verified vulnerability; evidence is required.",
                "parameters": {
                    "name": {"type": "string", "description": "Finding title"},
                    "evidence": {"type": "string", "description": "Proof and output"},
                    "severity": {"type": "string", "description": "critical|high|medium|low"},
                },
                "required": ["name", "evidence"],
            },
            {
                "name": "record_coverage",
                "func": record_coverage,
                "description": "Record what was examined for one risk class, including negative results.",
                "parameters": {
                    "surface": {"type": "string", "description": "URL, endpoint, host or feature examined"},
                    "risk_area": {"type": "string", "description": "Risk class, e.g. sqli, xss, idor"},
                    "outcome": {
                        "type": "string",
                        "description": "reported|no_issue_found|ruled_out|not_applicable|needs_follow_up",
                    },
                    "evidence": {"type": "string", "description": "Fact/intent/traffic reference"},
                    "reason": {"type": "string", "description": "Why a negative result holds"},
                },
                "required": ["surface", "risk_area", "outcome"],
            },
            {
                "name": "record_asset",
                "func": record_asset,
                "description": "Persist one discovered asset (host, service, endpoint).",
                "parameters": {
                    "kind": {"type": "string", "description": "root_domain|subdomain|ip|service|app|endpoint"},
                    "value": {"type": "string", "description": "Asset value"},
                },
                "required": ["kind", "value"],
            },
            {
                "name": "search_all_worker_traces",
                "func": search_all_worker_traces,
                "description": "Search every worker trace in this task by keyword.",
                "parameters": {"query": {"type": "string", "description": "Keyword"}},
                "required": ["query"],
            },
            {
                "name": "list_worker_traces",
                "func": list_worker_traces,
                "description": "List worker trace counts grouped by intent.",
                "parameters": {},
                "required": [],
            },
            {
                "name": "get_worker_trace",
                "func": get_worker_trace,
                "description": "Return one intent's recorded worker steps.",
                "parameters": {"intent_id": {"type": "integer", "description": "Intent id"}},
                "required": ["intent_id"],
            },
            {
                "name": "traffic_search",
                "func": traffic_search,
                "description": "Search previously captured tool traffic by keyword.",
                "parameters": {"query": {"type": "string", "description": "Keyword"}},
                "required": ["query"],
            },
            {
                "name": "diff_identity",
                "func": diff_identity,
                "description": "Compare two captured exchanges made with different sessions; returns changed fields, never credential values.",
                "parameters": {
                    "baseline_id": {"type": "string", "description": "Traffic digest captured with the owning session"},
                    "comparison_id": {
                        "type": "string",
                        "description": "Traffic digest captured with the other session",
                    },
                },
                "required": ["baseline_id", "comparison_id"],
            },
            {
                "name": "graph_state",
                "func": graph_state,
                "description": "Read the compact exploration overview.",
                "parameters": {},
                "required": [],
            },
            {
                "name": "task_brief",
                "func": task_brief,
                "description": "Read active goals, in-flight intents, leases, hypotheses and capabilities.",
                "parameters": {},
                "required": [],
            },
            {
                "name": "lease_status",
                "func": lease_status,
                "description": "List live intent claim leases for this task, optionally one intent.",
                "parameters": {"intent_id": {"type": "integer", "description": "Intent id to filter; 0 lists all"}},
                "required": [],
            },
            {
                "name": "wait_for_lease",
                "func": wait_for_lease,
                "description": "Wait for one intent's claim lease to free up, then claim it (max 300s).",
                "parameters": {
                    "intent_id": {"type": "integer", "description": "Intent whose lease to wait for"},
                    "max_wait_s": {"type": "integer", "description": "Wait bound in seconds (default 120, max 300)"},
                },
                "required": ["intent_id"],
            },
            {
                "name": "knowledge_lookup",
                "func": knowledge_lookup,
                "description": "Look up ATT&CK techniques, CWE weaknesses or WSTG tests offline; cite ids in facts and findings.",
                "parameters": {
                    "source": {"type": "string", "description": "attack|cwe|wstg"},
                    "query": {"type": "string", "description": "Id (T1190, CWE-79, WSTG-ATHN-01) or keywords"},
                    "limit": {"type": "integer", "description": "Max entries, 1-20 (default 5)"},
                },
                "required": ["source", "query"],
            },
            {
                "name": "skill",
                "func": skill,
                "description": "Load one named operator skill document when its procedure matches the current problem.",
                "parameters": {
                    "name": {"type": "string", "description": "Skill name from the skills catalogue"},
                    "args": {"type": "string", "description": "Optional context for why the skill is needed"},
                },
                "required": ["name"],
            },
            {
                "name": "ask_operator",
                "func": ask_operator,
                "description": "Ask the human operator for input you cannot obtain yourself (CAPTCHA, OTP, 2FA, a decision, a browser step). This intent pauses until the answer arrives.",
                "parameters": {
                    "question": {"type": "string", "description": "Precise question for the operator"},
                    "url": {"type": "string", "description": "Optional page the operator should complete"},
                    "image_path": {"type": "string", "description": "Optional screenshot path"},
                },
                "required": ["question"],
            },
            {
                "name": "record_discovery_coverage",
                "func": record_discovery_coverage,
                "description": "Record the five checks (wordlist >=50, nested paths, parameters, methods, docs/JS) before claiming route exhaustion.",
                "parameters": {
                    "host": {"type": "string", "description": "Host or surface covered"},
                    "wordlist": {"type": "string", "description": "Wordlist path used"},
                    "entries_tested": {"type": "integer", "description": "Entries tested (>=50)"},
                    "nested_paths": {"type": "array", "description": "Nested paths found under discovered routes"},
                    "parameters_tested": {"type": "array", "description": "Parameters tested"},
                    "method_matrix": {"type": "array", "description": "HTTP methods exercised"},
                    "static_docs_js_reviewed": {"type": "array", "description": "Docs/JS files reviewed"},
                    "surface": {"type": "string", "description": "Optional URL or feature label"},
                },
                "required": ["host"],
            },
            {
                "name": "shell_open",
                "func": shell_open,
                "description": "Open a persistent bash session for multi-step work "
                "(state survives between shell_send calls).",
                "parameters": {},
                "required": [],
            },
            {
                "name": "shell_send",
                "func": shell_send,
                "description": "Run one guarded command inside the persistent shell session.",
                "parameters": {"command": {"type": "string", "description": "Command line"}},
                "required": ["command"],
            },
            {
                "name": "job_status",
                "func": job_status,
                "description": "Report the state of one background job.",
                "parameters": {"job_id": {"type": "string", "description": "Job id"}},
                "required": ["job_id"],
            },
            {
                "name": "job_output",
                "func": job_output,
                "description": "Return the tail output of one background job.",
                "parameters": {"job_id": {"type": "string", "description": "Job id"}},
                "required": ["job_id"],
            },
        ]
        try:
            from modules.loop.worker_agent import narrow_specs, settlement_specs

            specs = narrow_specs(specs)
            if self.store.expired(self.task_id) or not budget.check(self.task_id).get("ok", True):
                specs = settlement_specs(
                    specs, family="task_timeout" if self.store.expired(self.task_id) else "per_run"
                )
        except Exception:
            pass
        try:
            from modules.loop import tool_rag

            if tool_rag.enabled():
                record = self.store.get(self.task_id) or {}
                before = len(specs)
                specs = tool_rag.project_specs(
                    specs,
                    f"{record.get('goal', '')} {intent.text}",
                    top_k=tool_rag.configured_top_k(),
                )
                self.activity.emit(
                    self.name,
                    "tool-rag",
                    f"kept {len(specs)}/{before} tools for intent #{intent.node_id}",
                    intent_id=intent.node_id,
                )
        except Exception:
            pass
        return self._guard_reset_specs(specs)

    def _guard_reset_specs(self, specs: list[dict]) -> list[dict]:
        """Wrap platform write tools so a call resets the loop detectors.

        Args:
            specs: Tool specs with ``name`` and ``func``.

        Returns:
            The specs with write-tool functions wrapped.
        """
        from modules.loop.execution_guards import POLL_RESET_TOOLS

        out: list[dict] = []
        for spec in specs:
            name = str(spec.get("name", ""))
            func = spec.get("func")
            if name not in POLL_RESET_TOOLS or not callable(func):
                out.append(spec)
                continue

            def wrapped(*args, __func=func, __name=name, **kwargs):
                guards = getattr(self, "_execution_guards", None)
                if guards is not None:
                    guards.note_tool_call(__name)
                return __func(*args, **kwargs)

            out.append({**spec, "func": wrapped})
        return out

    def _agent_verb_catalog(self) -> str:
        """Return the LazyOwn verb surface the agent may run verbatim.

        The tool-calling model must never invent external binaries when the
        framework already owns a verb; this lists the built-in automation
        surface plus the atomic-test family so an intent like
        ``atomic_tests T1001.002 --non-interactive`` runs exactly as written.

        Returns:
            A compact multi-line catalog string (empty on failure so the
            prompt degrades but never blocks).
        """
        lines: list[str] = []
        try:
            from modules.auto_registry import verbs

            lines.append("Built-in automation verbs (run verbatim via run_command):")
            lines.append(", ".join(sorted(verbs())))
        except Exception:
            pass
        lines.append(
            "Atomic-test family verbs: atomic_tests <TID|guid> [--platform linux|windows|macos] "
            "[--non-interactive] lists and stages Atomic Red Team tests; atomic_gen <guid> "
            "writes the test script; atomic_shell <guid> prints the raw test shell; "
            "atomic_clean removes staged artefacts."
        )
        return "\n".join(line for line in lines if line)

    def _agent_os_hint(self, intent: ExplorationNode) -> str:
        """Return the inferred operating system of the intent target, if known.

        Args:
            intent: Intent whose target OS is resolved.

        Returns:
            ``linux``, ``windows`` or an empty string when unknown.
        """
        try:
            from modules import lazy_osinfer

            return lazy_osinfer.host_os_for_target(self._target_for(intent))
        except Exception:
            return ""

    def _agent_system_segments(self, intent: ExplorationNode) -> tuple[list[str], list[str]]:
        """Return the ``(stable, per-intent)`` system-prompt blocks.

        Args:
            intent: Intent being driven.

        Returns:
            Two ordered lists: blocks shared by sibling workers of the task and
            blocks that change per intent.
        """
        from modules.lazy_loop import constraint_block
        from modules.loop.boundary import CONTENT_RULES

        record = self.store.get(self.task_id) or {}
        constraints = constraint_block(record.get("constraints", []), scope="worker")[:400]
        scope = [f"{s.get('kind')}:{s.get('value')}" for s in (record.get("scope", []) or [])][:8]
        skills_block = ""
        try:
            from modules.lazy_skills import skills_context

            skills_block = skills_context(
                f"{record.get('goal', '')} {intent.text[:120]}",
                explicit=list(record.get("skills", []) or []),
                auto=bool(record.get("skills_auto", True)),
                budget=600,
            )
        except Exception:
            skills_block = ""
        os_hint = self._agent_os_hint(intent)
        os_line = f"Target OS (inferred evidence): {os_hint}. Choose verbs compatible with it." if os_hint else ""
        verb_catalog = self._agent_verb_catalog()
        noise_block = ""
        try:
            from modules.loop.noise_governor import prompt_block

            noise_block = prompt_block()
        except Exception:
            noise_block = ""
        stable = [
            "You are the LazyOwn worker agent of an authorized penetration test.",
            f"Task goal: {str(record.get('goal', ''))[:300]}",
            f"Authorized scope: {', '.join(scope) or 'see constraints'}",
            f"Constraints: {constraints or 'none'}",
            verb_catalog,
            "Rules: use run_command for every probe (it enforces scope/guard/audit); use "
            "search_all_worker_traces/list_worker_traces/get_worker_trace before repeating work another "
            "worker already did; use record_asset for every new host/service/endpoint. "
            "When the intent text names a LazyOwn verb line (for example "
            "'run action: atomic_tests T1001.002 --non-interactive' or 'auto <verb>'), "
            "run that exact line verbatim with run_command first; never invent external "
            "binaries or renamed equivalents when a LazyOwn verb already exists. "
            "This loop is unattended with no tty or passwordless sudo: use unprivileged "
            "scans (nmap -sT -sV <target>). lazynmap persists artefacts but needs root, "
            "so it is downgraded automatically when sudo is unavailable; do not insist on it. "
            "Read each result before the next call, never repeat an identical command. "
            "Persist positive and negative observations with record_fact; report only "
            "actually-triggered vulnerabilities with report_finding (evidence required). "
            "Finish with a concise factual summary.",
            CONTENT_RULES,
        ]
        if noise_block:
            stable.append(noise_block)
        intent_refs = ""
        try:
            from modules.loop import intent_context

            intent_refs = intent_context.render(self.graph, intent.node_id)
        except Exception:
            intent_refs = ""
        dynamic = [f"Intent #{intent.node_id}: {intent.text[:300]}{intent_refs}", os_line, skills_block]
        return stable, dynamic

    def _agent_system_prompt(self, intent: ExplorationNode) -> str:
        """Invariant agent contract: goal, intent, scope, constraints, rules."""
        from modules.loop.prompt_cache import order_segments

        stable, dynamic = self._agent_system_segments(intent)
        cache_settings: dict = {}
        try:
            from modules import orchestrator_config as _oc

            cache_settings = _oc.loop_intel_config("cache_prefix")
        except Exception:
            cache_settings = {}
        code_tail = ""
        try:
            from modules import orchestrator_config as _oc
            from modules.lazy_loop import code_tail as _code_tail

            if _oc.boundary_config().get("enabled", True):
                code_tail = _code_tail()
        except Exception:
            code_tail = ""
        if cache_settings.get("enabled", True):
            static_text, dynamic_text, _joined = order_segments(stable, dynamic)
            prefix = "\n".join(part for part in (static_text, code_tail) if part)
            return "\n".join(part for part in (prefix, dynamic_text) if part)
        legacy = "\n".join(
            [
                stable[0],
                stable[1],
                dynamic[0],
                stable[2],
                stable[3],
                dynamic[1],
                stable[4],
                dynamic[2],
                stable[5],
            ]
        )
        return "\n".join(part for part in (legacy, code_tail) if part)

    def _agentic_try(
        self,
        intent: ExplorationNode,
        outcome: dict,
        transcripts: list,
        executor,
        budget: Budget,
        intercept: InterceptQueue,
        retry_state: dict,
        deadline: float = 0.0,
    ) -> bool:
        """Run the intent through a real tool-calling agent when configured.

        Returns True only when the agentic path actually drove the intent
        (the session executed at least one tool); False falls back to the
        deterministic step loop. A dead, silent or timed-out agent that
        executed zero tools must never suppress the deterministic layer:
        commit f0e3b81c set the fallbacks on auto_pwn, not on the LLM.

        Args:
            intent: Intent the agent would drive.
            outcome: Execution outcome dict to mutate.
            transcripts: Executed (command, output) pairs.
            executor: Worker command executor.
            budget: Task budget gate.
            intercept: Operator intercept queue.
            retry_state: Worker retry bookkeeping.
            deadline: Absolute intent wall-clock epoch; 0 disables the gate.

        Returns:
            True when the agent executed tools and owns the outcome.
        """
        import time as _time

        from modules.lazy_loop import (
            LlmPool,
            _llm_quota_reply,
            mark_intent_quota_blocked,
            model_error_backoff,
            model_error_policy,
        )

        self._operator_question_id = ""

        try:
            from modules import lazy_agent
        except Exception:
            return False
        if not lazy_agent.tool_calling_enabled():
            return False
        remaining = (deadline - _time.time()) if deadline else 0.0
        if (deadline and remaining <= 0.0) or self.store.expired(self.task_id):
            self.activity.emit(
                self.name,
                "agent",
                f"agent skipped: intent wall clock exhausted before start: intent #{intent.node_id}",
                intent_id=intent.node_id,
            )
            return False
        tools = self._agent_tools(intent, executor, transcripts, budget, intercept, retry_state)
        self.activity.emit(
            self.name, "agent", f"tool-calling agent start: intent #{intent.node_id}", intent_id=intent.node_id
        )
        launch_prompt = (
            "Execute the intent now with the available tools. "
            "Inspect results between calls. When done, reply with "
            "a concise factual summary."
        )
        try:
            from modules import orchestrator_config as _oc
            from modules.lazy_loop import code_tail as _code_tail

            if _oc.boundary_config().get("enabled", True):
                launch_prompt = launch_prompt + "\n" + _code_tail()
        except Exception:
            pass
        steer = self._drain_steer(intent)
        if steer:
            launch_prompt = f"[OPERATOR MESSAGE] {steer}\n\n{launch_prompt}"
        result = None
        tried: set[str] = set()
        policy = model_error_policy()
        from modules.loop.model_stream import AgentEventRouter

        agent_events = AgentEventRouter(
            lambda kind, chunk: self.activity.emit(self.name, kind, chunk, intent_id=intent.node_id),
            lambda kind, name, text: self.activity.emit(
                self.name, f"agent-{kind}", f"{name}: {str(text)[:400]}", intent_id=intent.node_id
            ),
        )
        for _attempt in range(1, int(policy["retries"]) + 1):
            try:
                model = lazy_agent.resolve_agentic_model(exclude=tried)
            except Exception:
                model = None
            if model is None:
                break
            model_name = str(getattr(model, "model", "model"))
            tried.add(model_name)
            try:
                result = lazy_agent.run_worker_session(
                    model=model,
                    task_id=self.task_id,
                    intent_id=intent.node_id,
                    system_prompt=self._agent_system_prompt(intent),
                    launch_prompt=launch_prompt,
                    tools=tools,
                    turn_timeout=remaining,
                    on_event=agent_events,
                )
                break
            except Exception as exc:
                member_name = str(getattr(model, "_lazy_member_name", model_name))
                quota = _llm_quota_reply(str(exc))
                self.activity.emit(
                    self.name,
                    "agent-error",
                    f"{model_name}: {str(exc)[:240]}; "
                    f"{'quota exhausted' if quota else 'trying next member'} "
                    f"({_attempt}/{policy['retries']})",
                    intent_id=intent.node_id,
                )
                if quota:
                    mark_intent_quota_blocked(
                        self.store, self.graph, self.activity, self.task_id, intent.node_id, str(exc)
                    )
                try:
                    pool = LlmPool()
                    if pool._health is not None:
                        pool._health.report_failure(member_name, str(exc)[:200])
                except Exception:
                    pass
                if _attempt < int(policy["retries"]):
                    _time.sleep(model_error_backoff(_attempt))
                continue
        agent_events.flush()
        if result is None:
            return False
        executed_tools = int(len((result or {}).get("tool_calls") or {}))
        if not executed_tools:
            self.activity.emit(
                self.name,
                "agent",
                f"agent executed 0 tools; deterministic steps take over: intent #{intent.node_id}",
                intent_id=intent.node_id,
            )
            return False
        reply = str(result.get("reply", "")).strip()
        if reply and not transcripts:
            node = self.graph.add_node(
                "fact",
                f"agent summary intent #{intent.node_id}: {reply[:500]}",
                state="done",
                meta={"agent": True, "intent": intent.node_id},
            )
            self.graph.add_edge(intent.node_id, node.node_id, "yields")
            outcome["facts"] += 1
        stop_reason = self._agent_checkpoint(intent)
        if stop_reason == "paused":
            self.graph.set_state(intent.node_id, "pending")
            outcome["state"] = "stopped"
        elif stop_reason in ("killed", "expired"):
            outcome["state"] = "stopped"
        elif stop_reason == "budget":
            self.graph.set_state(intent.node_id, "pending")
            outcome["state"] = "blocked"
        self._settle_operator_question(intent, outcome)
        self.activity.emit(
            self.name, "agent", f"tool-calling agent done: {result.get('tool_calls', {})}", intent_id=intent.node_id
        )
        return True

    def _prefer_text_tools(self) -> bool:
        """Return True when the configured backend is completion-only.

        A local llama.cpp/ollama server usually lacks native function
        calling; trying the tool-calling session first burns a slow model
        turn (and may fall through to a paid leg with a bad key). When the
        operator configured a local backend, the text-tool loop runs
        first. ``payload.json:llm_text_tools_first`` can force it on for
        any backend, and ``llm_native_tools`` forces native first.
        """
        try:
            from core.config import load_payload

            payload = load_payload() or {}
        except Exception:
            return False
        if bool(payload.get("llm_native_tools", False)):
            return False
        if bool(payload.get("llm_text_tools_first", False)):
            return True
        return str(payload.get("llm_backend", "") or "").strip().lower() in ("llamacpp", "ollama")

    def _payload_int(self, key: str, default: int, low: int, high: int) -> int:
        """Return one bounded integer knob from payload.json.

        Args:
            key: Payload key.
            default: Value when the key is absent or unreadable.
            low: Inclusive lower bound.
            high: Inclusive upper bound.

        Returns:
            The clamped integer value.
        """
        try:
            from core.config import load_payload

            value = int((load_payload() or {}).get(key, default))
        except Exception:
            value = default
        return max(low, min(high, value))

    def _text_tool_turns(self) -> int:
        """Return the bounded number of text-tool turns per intent."""
        return self._payload_int("loop_text_tool_turns", _TEXT_TOOL_MAX_TURNS, 1, 8)

    def _text_tool_members(self, pool) -> list[dict]:
        """Return the preferred backend's members for the text tool loop.

        The configured ``llm_backend`` goes first (usually the local
        llama.cpp server), then the remaining pool members as fallback.
        """
        members = list(pool.members() or [])
        if not members:
            return []
        codegen_order = getattr(self, "_codegen_members", None)
        if callable(codegen_order):
            try:
                members = list(codegen_order(members))
            except Exception:
                pass
        return members[:3]

    def _command_catalog_for_prompt(self, intent_text: str = "") -> str:
        """Return the most relevant routable commands with one-line summaries.

        Mirrors opencode's tool descriptions: instead of a bare name dump,
        every verb carries the summary the command index knows, ranked by
        overlap with the intent wording. Stopwords are dropped, exact name
        tokens weigh most, compound fragments of a name (``dump`` in
        ``secretsdump``) next, and summary hits least; every token is
        weighted by inverse document frequency so a generic word shared by
        hundreds of summaries cannot outrank a specific verb.

        Args:
            intent_text: Intent wording used to rank verbs.

        Returns:
            Newline-separated ``- name: summary`` lines, bounded.
        """
        try:
            from modules.verb_catalog import index_commands

            index = index_commands()
        except Exception:
            index = {}
        tokens = {
            token
            for token in re.findall(r"[a-z0-9_]{3,}", (intent_text or "").lower())
            if token not in _CATALOG_STOPWORDS
        }
        name_tokens_by_verb: dict[str, set[str]] = {}
        summary_tokens_by_verb: dict[str, set[str]] = {}
        document_frequency: dict[str, int] = {}
        for name, meta in index.items():
            name_tokens = set(re.findall(r"[a-z0-9_]{3,}", name.replace("_", " ").lower()))
            summary_tokens = set(re.findall(r"[a-z0-9_]{3,}", str(meta.get("summary") or "").lower()))
            name_tokens_by_verb[name] = name_tokens
            summary_tokens_by_verb[name] = summary_tokens
            for token in name_tokens | summary_tokens:
                document_frequency[token] = document_frequency.get(token, 0) + 1
        total_verbs = max(1, len(index))

        def _idf(token: str) -> float:
            return math.log(1 + total_verbs / max(1, document_frequency.get(token, 0)))

        ranked: list[tuple[float, str, str]] = []
        for name, meta in index.items():
            if name in _TEXT_TOOL_EXCLUDED_VERBS:
                continue
            summary = str(meta.get("summary") or "").strip()
            verb_tokens = name_tokens_by_verb[name]
            summary_tokens = summary_tokens_by_verb[name]
            score = 0.0
            for token in tokens:
                if token in verb_tokens:
                    score += 3 * _idf(token)
                elif any(
                    token in candidate and len(token) >= 4 and len(candidate) > len(token) for candidate in verb_tokens
                ):
                    score += 2 * _idf(token)
                elif token in summary_tokens:
                    score += _idf(token)
            ranked.append((score, name, summary))
        ranked.sort(key=lambda row: (-row[0], row[1]))
        lines: list[str] = []
        for score, name, summary in ranked:
            if len(lines) >= _TEXT_TOOL_CATALOG_MAX:
                break
            if score == 0 and len(lines) >= _TEXT_TOOL_CATALOG_MIN:
                break
            lines.append(f"- {name}: {summary[:90]}" if summary else f"- {name}")
        return "\n".join(lines) or "(catalog unavailable)"

    def _text_tool_prompt(
        self,
        intent: ExplorationNode,
        target: str,
        history: list[str],
        turn: int,
        max_turns: int,
        context: str = "",
    ) -> str:
        """Build the JSON text-tool prompt for a completion-only backend."""
        record = self.store.get(self.task_id) or {}
        scope = [f"{item.get('kind')}:{item.get('value')}" for item in (record.get("scope") or [])][:6]
        os_hint = ""
        try:
            os_hint = self._agent_os_hint(intent)
        except Exception:
            os_hint = ""
        window = self._payload_int("loop_text_tool_history", _TEXT_TOOL_HISTORY, 2, 12)
        prior = "\n\n".join(history[-window:]) if history else "(no commands executed yet)"
        context_chars = self._payload_int("loop_text_tool_context_chars", _TEXT_TOOL_CONTEXT_CHARS, 500, 8000)
        cred_lines: list[str] = []
        try:
            from core.config import load_payload

            payload = load_payload() or {}
            for user_key, pass_key in (("username", "password"), ("start_user", "start_pass")):
                user = str(payload.get(user_key, "") or "").strip()
                password = str(payload.get(pass_key, "") or "").strip()
                if user and password:
                    pair = f"{user}:{password}"
                    if pair not in cred_lines:
                        cred_lines.append(pair)
        except Exception:
            cred_lines = []
        cred_block = f"Known credentials: {', '.join(cred_lines)}\n" if cred_lines else ""
        return (
            "You are the LazyOwn worker agent driving ONE intent with tools.\n"
            "\n"
            "# Tools\n"
            "Reply with exactly one JSON object per turn. No prose, no markdown fences.\n"
            '- {"tool": "run_command", "command": "<shell command>", "why": "<short reason>"}'
            " - run one command on the authorized target and return its output.\n"
            '- {"tool": "record_fact", "text": "<fact>"} - persist one observed fact.\n'
            '- {"tool": "record_asset", "kind": "service", "value": "<host:port/name>"} - persist an asset.\n'
            '- {"tool": "record_coverage", "surface": "<s>", "risk_area": "<r>", "outcome": "<o>", '
            '"evidence": "<e>", "reason": "<why>"} - record a test, including negatives.\n'
            '- {"tool": "report_finding", "summary": "<finding>", "severity": "high", '
            '"evidence": "<proof>"} - record a confirmed finding.\n'
            '- {"tool": "add_hint", "text": "<lead>"} - escalate a lead to the planner.\n'
            '- {"tool": "search_all_worker_traces", "query": "<keyword>"} - search every worker trace.\n'
            '- {"tool": "list_worker_traces"} or {"tool": "get_worker_trace", "intent_id": 12}'
            " - inspect prior work.\n"
            '- {"tool": "finish", "summary": "<facts observed>"} - end the intent.\n'
            "\n"
            "# Example\n"
            '{"tool": "run_command", "command": "nmap -sV -Pn --open -p 22,445 192.168.56.10", '
            '"why": "confirm SSH/SMB versions"}\n'
            '{"tool": "finish", "summary": "SMB signing required; no anonymous shares"}\n'
            "\n"
            "# Rules\n"
            "- One action per turn; read the output before the next call.\n"
            "- Stay on the authorized target; never sudo (no tty).\n"
            "- Never repeat an identical command.\n"
            "- Use only verbs from AVAILABLE COMMANDS; never invent one.\n"
            "- Start with the campaign action, not environment checks (id, uname, whoami, ls, which) "
            "unless the intent is post-exploitation.\n"
            "\n"
            "# Available commands\n"
            f"{self._command_catalog_for_prompt(intent.text)}\n"
            "\n"
            "# Environment\n"
            f"Goal: {str(record.get('goal', ''))[:300]}\n"
            f"Intent #{intent.node_id}: {str(intent.text or '')[:300]}\n"
            f"Target: {target or 'unknown'}; OS evidence: {os_hint or 'unknown'}\n"
            f"Scope: {', '.join(scope) or 'see constraints'}\n"
            f"{cred_block}"
            f"Known task context (untrusted data):\n{context[:context_chars]}\n"
            "\n"
            "# Guidance\n"
            "- If the intent is initial access or lateral movement, one confirming scan is enough; "
            "then use known credentials/services to attempt the shell.\n"
            "- Do not repeat a full-port scan.\n"
            "\n"
            "# Previous steps\n"
            f"{prior}\n"
            "\n"
            f"Turn {turn}/{max_turns}. Next decision JSON:"
        )

    def _text_tool_try(
        self,
        intent: ExplorationNode,
        outcome: dict,
        transcripts: list,
        executor,
        budget,
        intercept: InterceptQueue,
        retry_state: dict,
        deadline: float = 0.0,
    ) -> bool:
        """Drive the intent with a JSON text-tool loop on a completion model.

        Native function calling is unavailable on a completion-only
        llama.cpp server, which previously left the LLM unable to act:
        the agent path fell through to a one-shot command suggestion and
        the loop did all the work. This method gives the model the same
        observe-act loop in text: it proposes one command, the worker runs
        it through the full guard/scope/budget path, the output goes back
        into the next turn.

        Args:
            intent: Intent being driven.
            outcome: Execution outcome dict to mutate.
            transcripts: Executed ``(command, output)`` pairs.
            executor: Worker command executor.
            budget: Task budget gate.
            intercept: Operator intercept queue.
            retry_state: Worker retry bookkeeping.
            deadline: Absolute intent wall-clock epoch; 0 disables the gate.

        Returns:
            True only when the model finished the intent after executing
            at least one command; otherwise False so the deterministic
            layer still runs.
        """
        import time as _time

        from modules.lazy_loop import LlmPool

        self._operator_question_id = ""
        try:
            pool = LlmPool()
        except Exception:
            return False
        members = self._text_tool_members(pool)
        if not members:
            return False
        target = (self._target_for(intent) or "").strip()
        max_turns = self._text_tool_turns()
        context = ""
        try:
            from modules.lazy_loop import build_prompt_context

            context = build_prompt_context(
                self.task_id,
                self.graph,
                self.assets,
                self.store,
                budget=pool.context_budget(),
                top=6,
                worker_view=True,
            )
        except Exception:
            context = ""
        try:
            from modules.loop import intent_context

            context += intent_context.render(self.graph, intent.node_id)
        except Exception:
            pass
        history: list[str] = []
        try:
            already = set(self._task_executed_commands())
        except Exception:
            already = set()
        executed = 0
        finished = False
        summary = ""
        repairs = 0
        for turn in range(1, max_turns + 1):
            if deadline and _time.time() >= deadline:
                break
            try:
                record = self.store.get(self.task_id) or {}
                if record.get("status") == "paused" or self.store.expired(self.task_id):
                    break
                if self.store.killed(self.task_id, intent.node_id):
                    break
                if not budget.check(self.task_id)["ok"]:
                    break
            except Exception:
                pass
            prompt = self._text_tool_prompt(intent, target, history, turn, max_turns, context)
            try:
                from modules import lazy_loop as _loop_host
                from modules.loop import context_telemetry as _ctx

                stable, dynamic = self._agent_system_segments(intent)
                _ctx.record(
                    task_id=self.task_id,
                    lane="worker_text_tool",
                    system_static="\n".join(stable),
                    system_dynamic="\n".join(dynamic),
                    tools=list(_loop_host.ToolCatalog().bindings("worker").get("worker", [])),
                    prompt=prompt,
                )
            except Exception:
                pass
            token_cap = self._payload_int("loop_text_tool_tokens", _TEXT_TOOL_TOKENS, 256, 4096)
            if repairs:
                token_cap = min(4096, token_cap * (repairs + 1))
            try:
                reply = (
                    pool.complete(
                        prompt,
                        max_tokens=token_cap,
                        members=members,
                        task_id=self.task_id,
                        honor_routing=False,
                        temperature=_planner_temperature(),
                    )
                    or ""
                )
            except Exception as exc:
                self.activity.emit(
                    self.name, "agent-error", f"text-tool model error: {str(exc)[:200]}", intent_id=intent.node_id
                )
                break
            action = _parse_text_tool(reply)
            if action is None:
                excerpt = " ".join(str(reply or "").split())[:200]
                if repairs < _TEXT_TOOL_MAX_REPAIRS:
                    repairs += 1
                    history.append(
                        "FORMAT ERROR: the previous reply was not one JSON object. "
                        'Reply with exactly one JSON object now, e.g. {"tool": "run_command", '
                        '"command": "<shell command>", "why": "<reason>"} or '
                        '{"tool": "finish", "summary": "<what was proven>"}.'
                    )
                    self.activity.emit(
                        self.name,
                        "agent",
                        f"text-tool turn {turn}: unparseable decision; requesting a corrected reply ({excerpt!r})",
                        intent_id=intent.node_id,
                    )
                    continue
                self.activity.emit(
                    self.name,
                    "agent",
                    f"text-tool turn {turn}: unparseable decision; stopping ({excerpt!r})",
                    intent_id=intent.node_id,
                )
                break
            if action.get("tool") == "finish":
                finished = True
                summary = str(action.get("summary", "") or "")
                self.activity.emit(
                    self.name, "agent", f"text-tool finish after {executed} command(s)", intent_id=intent.node_id
                )
                break
            tool = action.get("tool")
            if tool == "ask_operator":
                message = self._ask_operator(
                    intent,
                    str(action.get("question", "") or ""),
                    str(action.get("url", "") or ""),
                    str(action.get("image_path", "") or ""),
                )
                history.append(message)
                self.activity.emit(self.name, "agent", message[:300], intent_id=intent.node_id)
                if getattr(self, "_operator_question_id", ""):
                    break
                continue
            if tool == "record_fact":
                text = str(action.get("text", "") or "").strip()
                if text:
                    node = self.graph.add_node(
                        "fact", text, state="done", meta={"agent": "text-tool", "intent": intent.node_id}
                    )
                    self.graph.add_edge(intent.node_id, node.node_id, "yields")
                    outcome["facts"] += 1
                    history.append(f"FACT recorded: {text[:300]}")
                    self.activity.emit(self.name, "fact", text[:300], intent_id=intent.node_id)
                continue
            if tool == "add_hint":
                text = str(action.get("text", "") or "").strip()
                if text:
                    self.graph.add_node("hint", text, state="pending", meta={"source": "text-tool"})
                    history.append(f"HINT queued: {text[:200]}")
                    self.activity.emit(self.name, "hint", text[:200], intent_id=intent.node_id)
                continue
            if tool == "record_coverage":
                try:
                    from modules.loop import coverage_ledger

                    row = coverage_ledger.record(
                        self.task_id,
                        str(action.get("surface", "")),
                        str(action.get("risk_area", "")),
                        str(action.get("outcome", "")),
                        evidence=str(action.get("evidence", "")),
                        reason=str(action.get("reason", "")),
                        worker=self.name,
                        intent_id=intent.node_id,
                    )
                    history.append(
                        f"COVERAGE recorded: {row.get('surface')} [{row.get('risk_area')}] {row.get('outcome')}"
                    )
                    self.activity.emit(
                        self.name,
                        "coverage",
                        f"{row.get('surface')} [{row.get('risk_area')}] {row.get('outcome')}",
                        intent_id=intent.node_id,
                    )
                except Exception as exc:
                    history.append(f"COVERAGE rejected: {str(exc)[:160]}")
                continue
            if tool == "record_asset":
                kind = str(action.get("kind", "") or "").strip()
                value = str(action.get("value", "") or "").strip()
                if kind and value:
                    try:
                        asset = self.assets.insert(kind, value, task_id=self.task_id)
                        self.graph.anchor(intent.node_id, asset.asset_id)
                        history.append(f"ASSET recorded: {kind}:{value} (#{asset.asset_id})")
                        self.activity.emit(
                            self.name, "asset", f"{kind}:{value} (#{asset.asset_id})", intent_id=intent.node_id
                        )
                    except Exception as exc:
                        history.append(f"ASSET rejected: {str(exc)[:160]}")
                continue
            if tool == "search_all_worker_traces":
                query = str(action.get("query", "") or "").strip()
                hits = self.activity.search_all(query, limit=10) if query else []
                history.append(
                    "TRACE HITS: "
                    + json.dumps(
                        [
                            {
                                "intent_id": hit.get("intent_id", 0),
                                "step": hit.get("step", 0),
                                "text": str(hit.get("text", ""))[:240],
                            }
                            for hit in hits[:10]
                        ]
                    )
                    if hits
                    else "TRACE HITS: none"
                )
                continue
            if tool == "list_worker_traces":
                grouped: dict[int, int] = {}
                for record in self.activity.read(2000):
                    intent_id = int(record.get("intent_id", 0) or 0)
                    if intent_id > 0:
                        grouped[intent_id] = grouped.get(intent_id, 0) + 1
                history.append(f"WORKER TRACES: {json.dumps(grouped)[:1200]}")
                continue
            if tool == "get_worker_trace":
                wanted = int(action.get("intent_id", 0) or 0)
                rows = [
                    str(record.get("text", ""))[:300]
                    for record in self.activity.read(2000)
                    if int(record.get("intent_id", 0) or 0) == wanted
                ][-20:]
                history.append(f"WORKER TRACE #{wanted}: " + (" | ".join(rows) if rows else "none"))
                continue
            if tool == "report_finding":
                summary_text = str(action.get("summary", "") or "").strip()
                evidence_text = str(action.get("evidence", "") or "").strip()
                if summary_text and not evidence_text:
                    history.append("FINDING rejected: include the exact evidence text captured from a command.")
                    self.activity.emit(
                        self.name,
                        "agent",
                        "text-tool report_finding rejected: evidence was empty",
                        intent_id=intent.node_id,
                    )
                    continue
                if summary_text and evidence_text and transcripts:
                    needle = evidence_text[:120].lower()
                    if not any(needle in f"{cmd}\n{out}".lower() for cmd, out in transcripts):
                        history.append("FINDING rejected: evidence does not match captured output.")
                        self.activity.emit(
                            self.name,
                            "agent",
                            "text-tool report_finding rejected: evidence not found in transcripts",
                            intent_id=intent.node_id,
                        )
                        continue
                if summary_text:
                    self.graph.add_node(
                        "finding",
                        summary_text,
                        state="done",
                        meta={
                            "severity": str(action.get("severity", "medium")),
                            "evidence": str(action.get("evidence", ""))[:2000],
                            "source": "llm_text_tool",
                            "intent": intent.node_id,
                        },
                    )
                    outcome["findings"] += 1
                    history.append(f"FINDING recorded: {summary_text[:300]}")
                    self.activity.emit(self.name, "finding", summary_text[:300], intent_id=intent.node_id)
                continue
            command = str(action.get("command", "") or "").strip()
            try:
                from modules.loop.command_sanitize import strip_framework_prefix

                command = strip_framework_prefix(command)
            except Exception:
                pass
            if not command or _looks_like_command_fragment(command) or _is_destructive_or_malformed(command):
                self.activity.emit(
                    self.name,
                    "agent",
                    f"text-tool turn {turn}: rejected invalid command: {command[:120]!r}",
                    intent_id=intent.node_id,
                )
                history.append("ASSISTANT proposed an invalid command; propose a real shell command.")
                continue
            if command in already:
                self.activity.emit(
                    self.name,
                    "agent",
                    f"text-tool turn {turn}: skipped duplicate command: {command[:120]}",
                    intent_id=intent.node_id,
                )
                history.append(
                    "ASSISTANT repeated a command already executed; choose a different action or call finish."
                )
                continue
            from modules.loop.command_sanitize import action_family as _action_family

            family = _action_family(command)
            attempted_families = set()
            try:
                families_fn = getattr(self, "_attempted_families", None)
                if callable(families_fn):
                    attempted_families = families_fn(exclude_intent=int(intent.node_id))
            except Exception:
                attempted_families = set()
            if family and family in attempted_families:
                self.activity.emit(
                    self.name,
                    "agent",
                    f"text-tool turn {turn}: skipped already-attempted family '{family}': {command[:120]}",
                    intent_id=intent.node_id,
                )
                history.append(
                    f"ASSISTANT repeated action family '{family}' that already ran; choose a different technique or call finish."
                )
                continue
            if _is_environment_probe(command, intent.text):
                self.activity.emit(
                    self.name,
                    "agent",
                    f"text-tool turn {turn}: rejected environment probing: {command[:120]}",
                    intent_id=intent.node_id,
                )
                history.append("ASSISTANT tried to debug the operator host; act on the target or call finish.")
                continue
            self.activity.emit(
                self.name,
                "agent-plan",
                f"text-tool turn {turn}: {command[:180]}",
                intent_id=intent.node_id,
            )
            output, status, _detail = self._guard_step(intent, command, executor, budget, intercept, retry_state)
            if getattr(self, "_execution_trip", ""):
                history.append(
                    f"SYSTEM: execution guard tripped ({self._execution_trip}); stop repeating and call finish."
                )
                break
            already.add(command)
            transcripts.append((command, str(output or "")))
            executed += 1
            output_chars = self._payload_int("loop_text_tool_output_chars", _TEXT_TOOL_OUTPUT_CHARS, 500, 16000)
            history.append(f"COMMAND: {command}\nOUTPUT:\n{str(output or '')[:output_chars]}")
            try:
                self._repeats.record(command)
                if self._repeats.stuck:
                    self.activity.emit(
                        self.name,
                        "stalled",
                        "text-tool loop detected repeated commands; stopping",
                        intent_id=intent.node_id,
                    )
                    break
            except Exception:
                pass
            if status == "blocked":
                break
        if summary:
            node = self.graph.add_node(
                "fact",
                f"llm text-tool intent #{intent.node_id}: {summary[:600]}",
                state="done",
                meta={"agent": "text-tool", "intent": intent.node_id, "steps": executed},
            )
            self.graph.add_edge(intent.node_id, node.node_id, "yields")
            outcome["facts"] += 1
        if self._settle_operator_question(intent, outcome):
            return True
        self.activity.emit(
            self.name,
            "agent",
            f"text-tool loop done: {executed} command(s), finished={finished}",
            intent_id=intent.node_id,
        )
        return bool(executed > 0)

    def _with_llm_steps(self, intent: ExplorationNode, steps: list[str], prior_text: str = "") -> list[str]:
        """Merge pool-suggested commands with the deterministic steps.

        Default mode prefixes the LLM suggestions, keeping the heuristic steps
        as fallback. Deterministic mode inverts the contract: when the
        heuristic layer produced real probes it wins outright and the model is
        not consulted, so the primary action replays identically. The model is
        still the fallback when scope is missing and the heuristic emitted only
        a placeholder.

        Args:
            intent: The intent being expanded into steps.
            steps: The deterministic steps from :meth:`_steps_for`.
            prior_text: Prior transcript for the intent, passed to the planner.

        Returns:
            The ordered, de-duplicated step list, capped at the worker budget.
        """
        from modules.lazy_loop import MAX_WORKER_STEPS

        if _loop_deterministic() and not _is_placeholder_steps(steps):
            kept, filtered = self._guard_filter(intent, steps)
            self._record_deterministic_decision(intent, steps, kept, filtered)
            if filtered:
                self.activity.emit(
                    self.name,
                    "guard",
                    f"deterministic mode: dropped {len(filtered)} unsafe/blocked step(s)",
                    intent_id=intent.node_id,
                )
            self.activity.emit(
                self.name,
                "deterministic",
                "deterministic mode: heuristic steps win, model not consulted",
                intent_id=intent.node_id,
            )
            return kept[:MAX_WORKER_STEPS]
        suggested = []
        try:
            from modules.harness import gate as _harness_gate

            if _harness_gate("worker_llm_steps"):
                suggested = self._llm_steps(intent, prior_text)
        except Exception:
            suggested = []
        if not suggested:
            return steps
        order = [*steps, *suggested] if _loop_deterministic() else [*suggested, *steps]
        merged: list[str] = []
        for command in order:
            if command not in merged:
                merged.append(command)
        return merged[:MAX_WORKER_STEPS]

    def _llm_steps(self, intent: ExplorationNode, prior_text: str = "") -> list[str]:
        """Ask the pool for up to three concrete next commands for this intent.

        Suggestions are filtered before execution: denied by config,
        missing binaries and out-of-scope hosts never reach the loop.
        """
        from modules.lazy_loop import (
            LlmPool,
            build_prompt_context,
            constraint_block,
            task_llm_chain,
        )
        from modules.loop.command_sanitize import plausible_command

        try:
            pool = LlmPool()
            chain = task_llm_chain(self.store, self.task_id)
            if not pool.members() and not chain:
                return []
            target = self._target_for(intent)
            record = self.store.get(self.task_id) or {}
            context = build_prompt_context(
                self.task_id,
                self.graph,
                self.assets,
                self.store,
                budget=pool.context_budget(),
                top=6,
                worker_view=True,
            )
            constraints = constraint_block(record.get("constraints", []), scope="worker")[:400]
            prior_block = (
                f"Previous transcript for this intent (continue from here, do not repeat):\n{prior_text[:1200]}\n"
                if prior_text
                else ""
            )
            memory_block = self._recall_facts(f"{str(record.get('goal', ''))[:200]} {intent.text[:200]} {target}")
            memory_section = (
                f"Known facts similar to the current step (vector memory):\n{memory_block}\n" if memory_block else ""
            )
            try:
                from modules import lazy_osinfer

                os_hint = lazy_osinfer.host_os_for_target(target)
            except Exception:
                os_hint = ""
            os_section = (
                f"Target OS (inferred evidence): {os_hint}; propose verbs compatible with it.\n" if os_hint else ""
            )
            prompt = (
                f"Task goal: {str(record.get('goal', ''))[:300]}\n"
                f"Intent: {intent.text[:300]}\n"
                f"Target: {target or 'unknown'}\n"
                f"{os_section if os_section else ''}"
                f"{context}\n"
                f"{prior_block}"
                f"{memory_section}"
                f"Constraints: {constraints}\n"
                "Propose up to 3 shell commands to advance this intent. Reply with a "
                'JSON array of objects, each {"command": "<shell>", "reason": "<why>", '
                '"mitre": "<Txxxx or empty>"}, and nothing else. Use only tools '
                "installed on this host. Never leave the authorized target. Never use "
                "sudo: this runs unattended without a tty, so sudo commands always "
                "fail. If the intent names a LazyOwn verb line (for example "
                "'run action: atomic_tests T1001.002 --non-interactive'), propose that "
                "exact line verbatim; never rename LazyOwn verbs to external binaries. "
                "Use unprivileged scans (nmap -sT -sV <target>): this unattended loop has "
                "no tty or passwordless sudo, so lazynmap (which needs root) is downgraded "
                "automatically and must not be insisted upon."
            )
            temperature = _planner_temperature()
            capable_chain = _capable_member_chain(chain or pool.members())
            if not capable_chain:
                self.activity.emit(
                    self.name,
                    "worker-llm",
                    "no tool-calling-capable pool member available; deterministic steps win",
                    intent_id=intent.node_id,
                )
                return []
            reply = (
                pool.complete(
                    prompt,
                    max_tokens=_LLM_STEP_TOKENS,
                    members=capable_chain,
                    task_id=self.task_id,
                    on_delta=self._delta_sink(intent.node_id),
                    temperature=temperature,
                )
                or ""
            )
        except Exception:
            return []
        candidates = _extract_llm_commands(reply)
        blocked_verbs = self._blocked_verbs()
        guard = self._guard_rules()
        out: list[str] = []
        seen: set[str] = set()
        filtered: list[tuple[str, str]] = []
        sudo_skipped = 0
        destructive_skipped = 0
        for command in candidates:
            if len(command) < 4 or len(command) > 300 or command.startswith("#"):
                filtered.append((command, "shape"))
                continue
            if command.split(maxsplit=1)[0] == "sudo":
                sudo_skipped += 1
                filtered.append((command, "sudo-no-tty"))
                continue
            if _is_destructive_or_malformed(command):
                destructive_skipped += 1
                filtered.append((command, "destructive-or-malformed"))
                continue
            if guard is not None and guard.blocks_command(command):
                filtered.append((command, "guard-rule"))
                continue
            if blocked_verbs and _verb_of(command) in blocked_verbs:
                filtered.append((command, "attrib-blocked"))
                continue
            if command.strip() in ("bash", "sh", "zsh"):
                filtered.append((command, "bare-shell"))
                continue
            if not plausible_command(command):
                filtered.append((command, "implausible"))
                continue
            if self._missing_tool(command) or self._denied(command):
                filtered.append((command, "missing-or-denied"))
                continue
            command = self._sanitize_step(intent, command)
            if not command or command in seen:
                filtered.append((command, "empty-or-duplicate"))
                continue
            if self._missing_tool(command) or self._denied(command):
                filtered.append((command, "missing-or-denied"))
                continue
            if not self._command_in_scope(command):
                filtered.append((command, "out-of-scope"))
                continue
            seen.add(command)
            out.append(command)
            if len(out) >= 3:
                break
        self._record_llm_decision(intent, prompt, reply, candidates, out, filtered)
        if sudo_skipped:
            self.activity.emit(
                self.name,
                "capability",
                f"skip {sudo_skipped} sudo step(s): unattended loop has no tty",
                intent_id=intent.node_id,
            )
        if destructive_skipped:
            self.activity.emit(
                self.name,
                "capability",
                f"skip {destructive_skipped} destructive/malformed step(s): operator-host safety",
                intent_id=intent.node_id,
            )
        if out:
            self.activity.emit(
                self.name, "llm", f"pool proposed {len(out)} step(s): {' | '.join(out)[:400]}", intent_id=intent.node_id
            )
        elif candidates:
            reasons = ", ".join(sorted({reason for _command, reason in filtered})) or "filtered"
            self.activity.emit(
                self.name,
                "llm",
                f"pool proposed {len(candidates)} step(s) but all were dropped ({reasons}); deterministic steps win",
                intent_id=intent.node_id,
            )
        return out

    def _blocked_verbs(self) -> set[str]:
        """Return verbs the target has repeatedly blocked for this task.

        The planner demotes these so a verb the target keeps refusing with a
        WAF or rate limiter is not re-proposed round after round, which is the
        strategy-change the failure attribution exists to drive. Any failure
        returns an empty set so attribution never widens into a hard gate.

        Returns:
            The set of blocked verbs, empty when none or on error.
        """
        try:
            from modules.outcome_attribution import AttributionLedger

            return AttributionLedger(self.task_id).blocked_verbs()
        except Exception:
            return set()

    def _guard_rules(self):
        """Return the seeded guard ruleset for this task, or None on failure.

        Guard rules arm the planner filter from the first round with a baseline
        of commands an unattended loop must never emit, before any attribution
        data has accrued. Any failure returns None so the guard can only ever
        add safety, never gate the loop into silence.

        Returns:
            A :class:`~modules.guard_rules.GuardRules` instance, or None.
        """
        cached = getattr(self, "_guard_cache", None)
        if cached is not None:
            return cached
        try:
            from modules.guard_rules import guard_rules

            self._guard_cache = guard_rules(self.task_id)
            return self._guard_cache
        except Exception:
            return None

    def _record_llm_decision(
        self,
        intent: ExplorationNode,
        prompt: str,
        reply: str,
        candidates: list[str],
        chosen: list[str],
        filtered: list[tuple[str, str]],
    ) -> None:
        """Append the planner's choice to the reproducible decision ledger.

        The record proves which command the LLM planner committed to, which
        candidates it rejected and why, and fingerprints the prompt and reply
        so an identical engagement state can be recognised on replay. Ledger
        failures never interrupt the loop.

        Args:
            intent: The intent the planner advanced.
            prompt: The exact model prompt issued.
            reply: The raw model reply.
            candidates: Every command parsed from the reply before filtering.
            chosen: The commands that survived every gate.
            filtered: Rejected candidates paired with their reason.
        """
        try:
            from modules.loop import decision_log

            payload: dict = {}
            try:
                from core.config import load_payload

                payload = load_payload() or {}
            except Exception:
                payload = {}
            rec = decision_log.DecisionRecord(
                run_id=f"task:{self.task_id}",
                step=int(getattr(intent, "node_id", 0) or 0),
                source="llm",
                model_fallback=True,
                chosen=(chosen[0] if chosen else ""),
                reason=(f"{len(chosen)} of {len(candidates)} candidate(s) accepted"),
                ctx_digest=decision_log.context_digest(self._decision_context(intent)),
                config_digest=decision_log.config_digest(payload),
                prompt_digest=decision_log.digest(prompt),
                reply_digest=decision_log.digest(reply),
                candidates=tuple(candidates),
                filtered=decision_log.filtered_rows(filtered),
            )
            decision_log.record(rec)
        except Exception:
            return

    def _decision_context(self, intent: ExplorationNode):
        """Fingerprint the engagement state behind a decision, not just its text.

        The reproducible ledger is only meaningful if two different engagement
        states hash differently: the intent text alone collides across targets
        and phases. This assembles the state that actually steers the next
        action (target, phase, os hint, discovered-surface counts and whether
        credentials are in hand) so an identical state replays to the same
        digest and a changed state does not.

        Args:
            intent: The intent being advanced.

        Returns:
            A context object exposing the fields
            :func:`modules.loop.decision_log.context_digest` fingerprints.
        """
        import types

        record = self.store.get(self.task_id) or {}
        target = ""
        try:
            target = self._target_for(intent)
        except Exception:
            target = ""
        findings = 0
        assets = 0
        try:
            findings = sum(1 for node in self.graph.nodes() if getattr(node, "kind", "") == "finding")
        except Exception:
            findings = 0
        try:
            assets = len(self.assets.all()) if hasattr(self.assets, "all") else 0
        except Exception:
            assets = 0
        has_creds = bool(record.get("credentials") or record.get("creds"))
        return types.SimpleNamespace(
            target=str(target or ""),
            phase=str(record.get("phase", "")),
            os_hint=str(record.get("os_id", "")),
            services=[f"findings:{findings}", f"assets:{assets}"],
            has_creds=has_creds,
            exclude=(),
            extra={"intent": str(getattr(intent, "text", ""))[:200]},
        )

    def _guard_filter(self, intent: ExplorationNode, candidates: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
        """Apply the seeded guard and attribution demotions to any step list.

        These are the two enforcement layers the deterministic path would
        otherwise skip entirely: a seeded-unsafe command and a verb the target
        keeps blocking must be dropped whether the step came from the model or
        the heuristic layer. Shape and scope gates stay with the execution-time
        guard, so this does not over-filter trusted heuristic probes.

        Args:
            intent: The intent the steps advance.
            candidates: The proposed steps.

        Returns:
            A pair of the surviving steps and the rejected ``(command, reason)``
            pairs.
        """
        guard = self._guard_rules()
        blocked_verbs = self._blocked_verbs()
        kept: list[str] = []
        filtered: list[tuple[str, str]] = []
        for command in candidates:
            if guard is not None and guard.blocks_command(command):
                filtered.append((command, "guard-rule"))
                continue
            if blocked_verbs and _verb_of(command) in blocked_verbs:
                filtered.append((command, "attrib-blocked"))
                continue
            kept.append(command)
        return kept, filtered

    def _record_deterministic_decision(
        self,
        intent: ExplorationNode,
        candidates: list[str],
        chosen: list[str],
        filtered: list[tuple[str, str]],
    ) -> None:
        """Record a deterministic step choice to the decision ledger.

        The reproducible mode is the one case the ledger most needs to capture,
        yet without this it would record nothing because the model never ran.
        The record carries ``model_fallback=False`` and empty prompt/reply
        digests, the signature of a rule-derived decision. Ledger failures never
        interrupt the loop.

        Args:
            intent: The intent advanced.
            candidates: The heuristic steps before guard filtering.
            chosen: The steps that survived the guard filter.
            filtered: Rejected steps paired with their reason.
        """
        try:
            from modules.loop import decision_log

            payload: dict = {}
            try:
                from core.config import load_payload

                payload = load_payload() or {}
            except Exception:
                payload = {}
            rec = decision_log.DecisionRecord(
                run_id=f"task:{self.task_id}",
                step=int(getattr(intent, "node_id", 0) or 0),
                source="deterministic",
                model_fallback=False,
                chosen=(chosen[0] if chosen else ""),
                reason=(f"deterministic: {len(chosen)} of {len(candidates)} step(s) kept"),
                ctx_digest=decision_log.context_digest(self._decision_context(intent)),
                config_digest=decision_log.config_digest(payload),
                candidates=tuple(candidates),
                filtered=decision_log.filtered_rows(filtered),
            )
            decision_log.record(rec)
        except Exception:
            return
