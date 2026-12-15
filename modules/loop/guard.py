"""Guard contract extracted from ``modules.lazy_loop``.

``Guard`` is the safety boundary: it decides allow/ask/deny for one
command from user intercept rules, audit history and the LLM judge, and
appends every decision to the per-task audit trail. Shared state and
helpers still owned by the host module resolve through ``_host()`` at
call time, so the historical seams keep working.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations

import hashlib
import time


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


class Guard:
    """Safety boundary: audit log plus user-configured intercept rules."""

    def __init__(self, task_id: str = "") -> None:
        """Load rules and audit trail."""
        suffix = f"_{task_id}" if task_id else ""
        self._rules_path = _host()._store_path(f"guard_rules{suffix}.json")
        self._audit_path = _host()._store_path(f"guard_audit{suffix}.jsonl")
        raw = _host()._load_json(
            self._rules_path,
            {
                "rules": [
                    {"pattern": r"rm\s+-rf\s+/( |$)", "action": "deny", "reason": "destructive root wipe"},
                    {"pattern": r"mkfs|dd\s+.*of=/dev/", "action": "deny", "reason": "disk destruction"},
                    {"pattern": r"curl.*\|\s*(sh|bash)", "action": "ask", "reason": "remote code execution pipe"},
                    {"pattern": r"exfil|upload.*http", "action": "ask", "reason": "possible exfiltration"},
                ]
            },
        )
        self.rules: list[dict] = raw.get("rules", [])
        self.judge: dict = dict(raw.get("judge", {}) or {})

    def _persist(self) -> None:
        """Persist rule set plus judge config (never drop either)."""
        payload: dict = {"rules": self.rules}
        if self.judge:
            payload["judge"] = self.judge
        _host()._save_json(self._rules_path, payload)

    def add_rule(self, pattern: str, action: str, reason: str = "", priority: int = 0, kind: str = "regex") -> dict:
        """Register an intercept rule; higher priority evaluates first.

        Args:
            pattern: Regular expression, or JSON argv array for ``argv_prefix``.
            action: ``allow``, ``ask`` or ``deny``.
            reason: Operator-facing explanation.
            priority: Higher wins.
            kind: ``regex`` or ``argv_prefix``.

        Returns:
            The stored rule mapping.

        Raises:
            ValueError: Unknown action/kind or an invalid pattern.
        """
        if action not in _host().GUARD_ACTIONS:
            raise ValueError(f"action must be one of {_host().GUARD_ACTIONS}")
        from modules.loop.intercept_rules import Rule, argv_prefix, check_argv_allow

        candidate = Rule(pattern=pattern, verdict=action, priority=int(priority), reason=reason, kind=kind)
        problem = candidate.compile_error()
        if problem:
            raise ValueError(problem)
        if action == "allow" and kind == "argv_prefix":
            refusal = check_argv_allow(argv_prefix(pattern))
            if refusal:
                raise ValueError(refusal)
        rule = {
            "pattern": pattern,
            "action": action,
            "reason": reason or pattern,
            "priority": int(priority),
            "kind": kind,
        }
        self.rules.append(rule)
        self.rules.sort(key=lambda r: -int(r.get("priority", 0)))
        self._persist()
        return rule

    def remove_rule(self, pattern: str) -> bool:
        """Delete rules matching pattern exactly."""
        before = len(self.rules)
        self.rules = [r for r in self.rules if r.get("pattern") != pattern]
        if len(self.rules) != before:
            self._persist()
            return True
        return False

    def set_judge(self, enabled: bool, fail_action: str = "deny") -> dict:
        """Enable/disable the LLM judge fallback for unmatched commands.

        Args:
            enabled: Whether the judge consults the pool on rule misses.
            fail_action: ``allow`` or ``deny`` when the judge is unusable;
                defaults to ``deny`` so the guard fails closed.

        Returns:
            Persisted judge config.

        Raises:
            ValueError: Unknown fail action.
        """
        if str(fail_action).lower() not in ("allow", "deny"):
            raise ValueError("fail_action must be allow|deny")
        self.judge = {"enabled": bool(enabled), "fail_action": str(fail_action).lower()}
        payload = _host()._load_json(self._rules_path, {"rules": self.rules})
        payload["rules"] = self.rules
        payload["judge"] = self.judge
        _host()._save_json(self._rules_path, payload)
        return dict(self.judge)

    def check(self, tool: str, command: str, tool_use_id: str = "", source: str = "", intent_id: int = 0) -> dict:
        """Evaluate tool call and audit it, returning allow/ask/deny.

        Every call mints a stable ``tool_use_id`` (``tu_<12hex>``) shared
        with the intercept queue, traffic record and activity trace so an
        approval row jumps back to the exact execution.
        """
        if not (tool_use_id or "").strip():
            seed = f"{time.time_ns()}-{tool}-{command}"
            tool_use_id = "tu_" + hashlib.sha256(seed.encode()).hexdigest()[:12]
        decision: dict = {
            "tool": tool,
            "action": "allow",
            "reason": "",
            "command": (command or "")[:500],
            "tool_use_id": tool_use_id[:32],
            "source": (source or "")[:40],
            "intent_id": int(intent_id or 0),
        }
        matched = False
        rule_error = ""
        try:
            from modules.loop.intercept_rules import Rule, first_match

            rules = [
                Rule(
                    pattern=str(rule.get("pattern", "")),
                    verdict=str(rule.get("action", "allow")),
                    priority=int(rule.get("priority", 0) or 0),
                    reason=str(rule.get("reason", "")),
                    kind=str(rule.get("kind", "regex") or "regex"),
                )
                for rule in self.rules
            ]
            invalid = next((rule for rule in rules if rule.compile_error()), None)
            if invalid is not None:
                raise ValueError(f"invalid {invalid.kind} rule {invalid.pattern[:80]!r}: {invalid.compile_error()}")
            winner = first_match(rules, command or "")
        except Exception as exc:
            winner = None
            rule_error = str(exc)[:200]
        if rule_error:
            decision = {
                "tool": tool,
                "action": "ask",
                "reason": f"guard rule evaluation failed ({rule_error}); failing closed",
                "command": (command or "")[:500],
                "tool_use_id": tool_use_id[:32],
                "source": "guard_error",
                "intent_id": int(intent_id or 0),
                "human_only": True,
            }
            matched = True
        if winner is not None and winner.verdict in _host().GUARD_ACTIONS:
            decision = {
                "tool": tool,
                "action": winner.verdict,
                "reason": winner.reason,
                "command": (command or "")[:500],
                "tool_use_id": tool_use_id[:32],
                "source": (source or "")[:40],
                "intent_id": int(intent_id or 0),
            }
            if winner.verdict == "ask":
                from modules.loop.intercept_rules import human_only

                decision["human_only"] = human_only(rules, command or "")
            matched = True
        if not matched and self.judge.get("enabled"):
            audit_rows: list[dict] = []
            try:
                if self.task_id:
                    audit_rows = _host().ActivityLog(self.task_id).read(_host().JUDGE_AUDIT_ROWS)
            except Exception:
                audit_rows = []
            working_dir = ""
            try:
                working_dir = str(_host().STORE_DIR)
            except Exception:
                working_dir = ""
            verdict = _host().judge_command(
                command,
                fail_action=str(self.judge.get("fail_action", "deny")),
                tool=tool,
                working_dir=working_dir,
                audit=audit_rows,
                arguments={"command": command},
            )
            action = {"ALLOW": "allow", "ASK": "ask", "DENY": "deny"}[verdict["decision"]]
            decision = {
                "tool": tool,
                "action": action,
                "reason": verdict.get("comment", ""),
                "command": (command or "")[:500],
                "tool_use_id": tool_use_id[:32],
                "source": str(verdict.get("source", "llm_judge"))[:40],
                "intent_id": int(intent_id or 0),
            }
        _host()._append_jsonl(self._audit_path, [{"ts": _host()._now(), **decision}])
        return decision

    def audit(self, limit: int = 100, action: str = "", source: str = "", query: str = "") -> list[dict]:
        """Return recent audit entries with optional status/source/text filters."""
        out = _host()._read_jsonl(self._audit_path, 5000)
        if action:
            out = [e for e in out if str(e.get("action", "")) == action]
        if source:
            out = [e for e in out if str(e.get("source", "")) == source]
        if query:
            needle = query.lower()
            out = [
                e
                for e in out
                if needle in str(e.get("command", "")).lower()
                or needle in str(e.get("reason", "")).lower()
                or needle in str(e.get("tool", "")).lower()
                or needle in str(e.get("tool_use_id", "")).lower()
            ]
        return out[-max(1, int(limit or 100)) :]

    def lookup(self, tool_use_id: str) -> dict:
        """Jump to the exact execution behind an approval row.

        Returns the audit entry plus linked intercept, traffic and
        activity rows sharing the same ``tool_use_id`` (traffic falls
        back to command-digest matching for rows recorded before ids).
        """
        wanted = (tool_use_id or "").strip()
        entries = self.audit(limit=5000)
        match = next((e for e in entries if str(e.get("tool_use_id", "")) == wanted), None)
        if match is None:
            raise KeyError(f"unknown tool_use_id: {tool_use_id}")
        task_id = self._audit_path.stem
        if task_id == "guard_audit":
            task_id = ""
        elif task_id.startswith("guard_audit_"):
            task_id = task_id[len("guard_audit_") :]
        intercept_hit = None
        try:
            raw = _host()._load_json(
                _host()._store_path(f"intercept_{task_id}.json" if task_id else "intercept.json"), {"items": []}
            )
            intercept_hit = next((i for i in raw.get("items", []) if str(i.get("tool_use_id", "")) == wanted), None)
        except OSError:
            intercept_hit = None
        traffic_hit = None
        try:
            traffic = _host().TrafficLog(task_id)
            for record in traffic.read(2000):
                if str((record.get("meta") or {}).get("tool_use_id", "")) == wanted:
                    traffic_hit = record
                    break
            if traffic_hit is None:
                digest = hashlib.sha256(str(match.get("command", "")).encode()).hexdigest()[:12]
                traffic_hit = traffic.get(digest)
        except OSError:
            traffic_hit = None
        activity_hits = []
        try:
            activity_hits = [
                r for r in _host().ActivityLog(task_id).read(2000) if str(r.get("tool_use_id", "")) == wanted
            ]
        except OSError:
            activity_hits = []
        return {"audit": match, "intercept": intercept_hit, "traffic": traffic_hit, "activity": activity_hits[:20]}

    def stats(self) -> dict:
        """Attribution counters over the audit trail."""
        counts = {"allow": 0, "ask": 0, "deny": 0}
        for entry in self.audit(limit=2000):
            action = str(entry.get("action", ""))
            if action in counts:
                counts[action] += 1
        return counts
