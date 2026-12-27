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
        self.task_id = str(task_id or "")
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
        self.rules: list[dict] = self._normalise_rules(raw.get("rules", []))
        self.judge: dict = dict(raw.get("judge", {}) or {})

    @staticmethod
    def _normalise_rules(rows) -> list[dict]:
        """Return rules with stable ids and default operator fields."""
        out: list[dict] = []
        next_id = 1
        for raw in rows or []:
            if not isinstance(raw, dict):
                continue
            rule = dict(raw)
            rule_id = int(rule.get("id", 0) or 0) or next_id
            rule["id"] = rule_id
            next_id = max(next_id, rule_id + 1)
            rule.setdefault("name", "")
            rule.setdefault("match_target", "tool_input")
            rule.setdefault("match_type", "regex")
            reason = str(rule.get("reason", rule.get("message", "")) or "")
            rule["reason"] = reason
            rule.setdefault("message", reason)
            rule.setdefault("enabled", True)
            rule.setdefault("priority", 0)
            rule.setdefault("kind", "argv_prefix" if rule.get("match_type") == "argv_prefix" else "regex")
            rule.setdefault("expires_at", 0.0)
            out.append(rule)
        return out

    @staticmethod
    def _rule_active(rule: dict, now: float | None = None) -> bool:
        """Return whether a rule is enabled and not expired."""
        if not rule.get("enabled", True):
            return False
        try:
            expiry = float(rule.get("expires_at", 0.0) or 0.0)
        except (TypeError, ValueError):
            expiry = 0.0
        return expiry <= 0.0 or expiry > (_host()._now() if now is None else float(now))

    def _persist(self) -> None:
        """Persist rule set plus judge config (never drop either)."""
        payload: dict = {"rules": self.rules}
        if self.judge:
            payload["judge"] = self.judge
        _host()._save_json(self._rules_path, payload)

    def add_rule(
        self,
        pattern: str,
        action: str,
        reason: str = "",
        priority: int = 0,
        kind: str = "regex",
        *,
        name: str = "",
        match_target: str = "tool_input",
        match_type: str = "regex",
        message: str = "",
        enabled: bool = True,
        expires_at: float = 0.0,
        timeout_enabled: bool = False,
        timeout_seconds: int = 0,
        timeout_action: str = "deny",
        replace: bool = False,
    ) -> dict:
        """Register an intercept rule; higher priority evaluates first.

        Args:
            pattern: Regular expression, substring or JSON argv array.
            action: ``allow``, ``ask`` or ``deny``.
            reason: Operator-facing explanation.
            priority: Higher wins.
            kind: ``regex`` or ``argv_prefix``.
            name: Optional operator label.
            match_target: ``tool_input`` (command) or ``tool_name``.
            match_type: ``regex`` or ``string`` for tool input/name matching.
            message: Alias for ``reason`` in the operator API.
            enabled: Whether the rule is active.
            expires_at: Optional epoch seconds when the rule stops matching.
            timeout_enabled: Whether an ask can time out.
            timeout_seconds: Ask timeout duration.
            timeout_action: Verdict applied after timeout (allow|deny).
            replace: Replace an existing same-name rule instead of appending.

        Returns:
            The stored rule mapping.

        Raises:
            ValueError: Unknown action/kind/target/type or invalid pattern.
        """
        if action not in _host().GUARD_ACTIONS:
            raise ValueError(f"action must be one of {_host().GUARD_ACTIONS}")
        if match_target not in ("tool_input", "tool_name"):
            raise ValueError("match_target must be tool_input|tool_name")
        if match_type not in ("regex", "string", "argv_prefix"):
            raise ValueError("match_type must be regex|string|argv_prefix")
        if kind == "regex" and match_type == "string":
            kind = "regex"
        from modules.loop.intercept_rules import rule_construction_error

        if match_target == "tool_input" and match_type != "string":
            problem = rule_construction_error(pattern, action, kind)
            if problem:
                raise ValueError(problem)
        else:
            import re

            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"invalid regex: {exc}") from exc
        clean_name = str(name or "").strip()[:120]
        if replace and clean_name:
            self.rules = [r for r in self.rules if str(r.get("name", "")) != clean_name]
        next_id = max((int(r.get("id", 0) or 0) for r in self.rules), default=0) + 1
        reason_text = str(reason or message or pattern)[:300]
        rule = {
            "id": next_id,
            "name": clean_name,
            "pattern": pattern,
            "action": action,
            "reason": reason_text,
            "message": reason_text,
            "priority": int(priority),
            "kind": kind,
            "match_target": match_target,
            "match_type": match_type,
            "enabled": bool(enabled),
            "expires_at": float(expires_at or 0.0),
            "timeout_enabled": bool(timeout_enabled),
            "timeout_seconds": max(0, int(timeout_seconds or 0)),
            "timeout_action": str(timeout_action or "deny").lower(),
        }
        self.rules.append(rule)
        self.rules.sort(key=lambda r: -int(r.get("priority", 0)))
        self._persist()
        return dict(rule)

    def list_rules(self) -> list[dict]:
        """Return every rule with id/defaults and active state."""
        now = _host()._now()
        return [dict(rule, active=self._rule_active(rule, now)) for rule in self._normalise_rules(self.rules)]

    def _find_rule(self, rule_id) -> dict | None:
        """Find a rule by numeric id or exact name."""
        key = str(rule_id)
        for rule in self.rules:
            if str(rule.get("id", "")) == key or (rule.get("name") and rule.get("name") == key):
                return rule
        return None

    def update_rule(self, rule_id, values: dict) -> dict:
        """Update one rule in place by id/name."""
        rule = self._find_rule(rule_id)
        if rule is None:
            raise KeyError(f"unknown rule: {rule_id}")
        values = dict(values or {})
        action = str(values.get("action", rule.get("action", "allow")) or "").strip().lower()
        if action not in _host().GUARD_ACTIONS:
            raise ValueError(f"action must be one of {_host().GUARD_ACTIONS}")
        pattern = str(values.get("pattern", rule.get("pattern", "")) or "")
        if not pattern:
            raise ValueError("pattern is required")
        match_target = str(values.get("match_target", rule.get("match_target", "tool_input")) or "tool_input")
        match_type = str(values.get("match_type", rule.get("match_type", "regex")) or "regex")
        kind = str(values.get("kind", rule.get("kind", "regex")) or "regex")
        if match_target not in ("tool_input", "tool_name"):
            raise ValueError("match_target must be tool_input|tool_name")
        if match_type not in ("regex", "string"):
            raise ValueError("match_type must be regex|string")
        from modules.loop.intercept_rules import rule_construction_error

        if match_target == "tool_input" and match_type != "string":
            problem = rule_construction_error(pattern, action, kind)
            if problem:
                raise ValueError(problem)
        else:
            import re

            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"invalid regex: {exc}") from exc
        for key in ("name", "pattern", "action", "priority", "kind", "match_target", "match_type"):
            if key in values:
                rule[key] = pattern if key == "pattern" else (action if key == "action" else values.get(key))
        if "name" in values:
            rule["name"] = str(values.get("name") or "").strip()[:120]
        if "priority" in values:
            rule["priority"] = int(values.get("priority", 0) or 0)
        if "reason" in values or "message" in values:
            reason_text = str(values.get("reason", values.get("message", "")) or "")[:300]
            rule["reason"] = reason_text
            rule["message"] = reason_text
        if "enabled" in values:
            rule["enabled"] = bool(values.get("enabled"))
        if "expires_at" in values:
            try:
                rule["expires_at"] = float(values.get("expires_at") or 0.0)
            except (TypeError, ValueError):
                rule["expires_at"] = 0.0
        for key in ("timeout_enabled", "timeout_seconds", "timeout_action"):
            if key in values:
                rule[key] = values.get(key)
        rule["timeout_enabled"] = bool(rule.get("timeout_enabled", False))
        rule["timeout_seconds"] = max(0, int(rule.get("timeout_seconds", 0) or 0))
        rule["timeout_action"] = str(rule.get("timeout_action", "deny") or "deny").lower()
        self.rules.sort(key=lambda r: -int(r.get("priority", 0)))
        self._persist()
        return dict(rule)

    def delete_rule(self, rule_id) -> bool:
        """Delete one rule by id/name."""
        key = str(rule_id)
        before = len(self.rules)
        self.rules = [
            r for r in self.rules if str(r.get("id", "")) != key and not (r.get("name") and r.get("name") == key)
        ]
        if len(self.rules) != before:
            self._persist()
            return True
        return False

    def toggle_rule(self, rule_id, enabled: bool) -> dict:
        """Enable or disable one rule by id/name."""
        rule = self._find_rule(rule_id)
        if rule is None:
            raise KeyError(f"unknown rule: {rule_id}")
        rule["enabled"] = bool(enabled)
        self._persist()
        return dict(rule)

    def remove_rule(self, pattern: str) -> bool:
        """Delete rules matching pattern exactly."""
        before = len(self.rules)
        self.rules = [r for r in self.rules if r.get("pattern") != pattern]
        if len(self.rules) != before:
            self._persist()
            return True
        return False

    def set_judge(self, enabled: bool, fail_action: str = "deny", **extra) -> dict:
        """Enable/disable the LLM judge fallback for unmatched commands.

        Args:
            enabled: Whether the judge consults the pool on rule misses.
            fail_action: ``allow``, ``ask`` or ``deny`` when the judge is
                unusable; defaults to ``deny`` so the guard fails closed.
            extra: Optional operator judge fields (model, profile_id,
                prompt, ask_timeout_seconds, ask_timeout_action).

        Returns:
            Persisted judge config.

        Raises:
            ValueError: Unknown fail action.
        """
        fail = str(fail_action).lower()
        if fail not in ("allow", "ask", "deny"):
            raise ValueError("fail_action must be allow|ask|deny")
        config = {"enabled": bool(enabled), "fail_action": fail}
        allowed_extra = ("model", "profile_id", "prompt", "ask_timeout_seconds", "ask_timeout_action")
        for key in allowed_extra:
            if key in extra and extra[key] is not None:
                if key == "ask_timeout_action":
                    value = str(extra[key]).lower()
                    if value not in ("allow", "deny"):
                        raise ValueError("ask_timeout_action must be allow|deny")
                    config[key] = value
                elif key == "ask_timeout_seconds":
                    config[key] = max(0, int(extra[key] or 0))
                elif key == "profile_id":
                    config[key] = int(extra[key] or 0)
                else:
                    config[key] = str(extra[key])[:8000]
        self.judge = config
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
        try:
            from modules.loop import runtime_risk as _runtime_risk

            if _runtime_risk.emergency_stop_active():
                decision.update(
                    {
                        "action": "deny",
                        "reason": "emergency stop active; every tool call is frozen",
                        "source": "emergency_stop",
                    }
                )
                _host()._append_jsonl(self._audit_path, [{"ts": _host()._now(), **decision}])
                return decision
        except Exception as exc:
            fail_closed = True
            try:
                fail_closed = bool(getattr(_runtime_risk, "_config", lambda: {})().get("fail_closed", True))
            except Exception:
                fail_closed = True
            if fail_closed:
                decision.update(
                    {
                        "action": "ask",
                        "reason": f"runtime guard unavailable ({str(exc)[:120]}); failing closed",
                        "source": "runtime_guard",
                        "human_only": True,
                    }
                )
                _host()._append_jsonl(self._audit_path, [{"ts": _host()._now(), **decision}])
                return decision
        try:
            from modules.loop import egress_guard

            if egress_guard.enforcing() and not egress_guard.allows_all():
                tool_name = str(tool or "").strip().lower()
                if tool_name in ("web_search", "websearch"):
                    decision.update(
                        {
                            "action": "deny",
                            "reason": "web_search bypasses the egress allowlist while enforcing",
                            "source": "egress_guard",
                        }
                    )
                    _host()._append_jsonl(self._audit_path, [{"ts": _host()._now(), **decision}])
                    return decision
                if tool_name in ("bash", "shell_open", "shell_send", "chainstep") and egress_guard.uses_non_proxy_egress(command):
                    decision.update(
                        {
                            "action": "deny",
                            "reason": "nc/ssh/dig style egress bypasses the allowlist while enforcing",
                            "source": "egress_guard",
                        }
                    )
                    _host()._append_jsonl(self._audit_path, [{"ts": _host()._now(), **decision}])
                    return decision
        except Exception as exc:
            fail_closed = True
            try:
                from modules.loop import runtime_risk as _risk

                fail_closed = bool(_risk._config().get("fail_closed", True))
            except Exception:
                fail_closed = True
            if fail_closed:
                decision.update(
                    {
                        "action": "ask",
                        "reason": f"egress guard unavailable ({str(exc)[:120]}); failing closed",
                        "source": "egress_guard",
                        "human_only": True,
                    }
                )
                _host()._append_jsonl(self._audit_path, [{"ts": _host()._now(), **decision}])
                return decision
        rule_matched = False
        rule_decision: dict = {}
        rule_error = ""
        resolution = None
        try:
            from modules.loop.intercept_rules import PolicyResolution, Rule, resolve_policy

            active_rules = [rule for rule in self._normalise_rules(self.rules) if self._rule_active(rule)]
            try:
                from modules.loop import intercept_admin

                if not intercept_admin.tool_enabled(tool):
                    active_rules = []
            except Exception:
                pass
            tool_rules = sorted(
                [rule for rule in active_rules if str(rule.get("match_target", "tool_input")) == "tool_name"],
                key=lambda r: -int(r.get("priority", 0) or 0),
            )
            matched_tool_rule = None
            for rule in tool_rules:
                pattern = str(rule.get("pattern", ""))
                try:
                    if str(rule.get("match_type", "regex")) == "string":
                        hit = pattern.lower() in str(tool or "").lower()
                    else:
                        import re as _re

                        hit = bool(_re.search(pattern, str(tool or "")))
                except Exception:
                    hit = False
                if hit:
                    matched_tool_rule = rule
                    break
            if matched_tool_rule is not None:
                action = str(matched_tool_rule.get("action", "ask") or "ask")
                resolution = PolicyResolution(
                    verdict=action,
                    reason=str(matched_tool_rule.get("reason", "") or ""),
                    source="rule",
                    human_only=action == "ask" and bool(matched_tool_rule.get("timeout_enabled")),
                    action=action,
                )
            else:
                input_rules = [rule for rule in active_rules if str(rule.get("match_target", "tool_input")) != "tool_name"]
                rules = []
                for rule in input_rules:
                    kind = str(rule.get("kind", "regex") or "regex")
                    pattern = str(rule.get("pattern", ""))
                    if str(rule.get("match_type", "regex")) == "string" and kind != "argv_prefix":
                        import re as _re

                        pattern = _re.escape(pattern)
                        kind = "regex"
                    rules.append(
                        Rule(
                            pattern=pattern,
                            verdict=str(rule.get("action", "allow")),
                            priority=int(rule.get("priority", 0) or 0),
                            reason=str(rule.get("reason", "")),
                            kind=kind,
                        )
                    )
                resolution = resolve_policy(rules, command or "", fail_action="allow")
        except Exception as exc:
            rule_error = str(exc)[:200]
        if resolution is not None and resolution.source == "guard_error":
            decision = {
                "tool": tool,
                "action": "ask",
                "reason": resolution.reason,
                "command": (command or "")[:500],
                "tool_use_id": tool_use_id[:32],
                "source": "guard_error",
                "intent_id": int(intent_id or 0),
                "human_only": True,
            }
            _host()._append_jsonl(self._audit_path, [{"ts": _host()._now(), **decision}])
            return decision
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
            _host()._append_jsonl(self._audit_path, [{"ts": _host()._now(), **decision}])
            return decision
        if resolution is not None and resolution.source == "rule":
            rule_matched = True
            rule_decision = {
                "tool": tool,
                "action": resolution.verdict,
                "reason": resolution.reason,
                "command": (command or "")[:500],
                "tool_use_id": tool_use_id[:32],
                "source": (source or "")[:40],
                "intent_id": int(intent_id or 0),
            }
            if resolution.verdict == "ask":
                rule_decision["human_only"] = resolution.human_only
        risk_verdict = None
        risk_action = "allow"
        try:
            from modules.loop import runtime_risk

            risk_verdict = runtime_risk.assess_call(tool, command, task_id=self.task_id)
            risk_action = runtime_risk.guard_action(risk_verdict)
        except Exception as exc:
            fail_closed = True
            try:
                from modules.loop import runtime_risk as _risk

                fail_closed = bool(_risk._config().get("fail_closed", True))
            except Exception:
                fail_closed = True
            if fail_closed:
                decision.update(
                    {
                        "action": "ask",
                        "reason": f"runtime risk unavailable ({str(exc)[:120]}); failing closed",
                        "source": "runtime_guard",
                        "human_only": True,
                    }
                )
                _host()._append_jsonl(self._audit_path, [{"ts": _host()._now(), **decision}])
                return decision
        if risk_verdict is not None:
            decision["risk"] = risk_verdict
        if rule_matched:
            decision = dict(rule_decision)
            if risk_verdict is not None:
                decision["risk"] = risk_verdict
        if risk_action != "allow":
            risk = risk_verdict or {}
            signals = risk.get("signals", [])
            risk_reason = "runtime risk: " + ", ".join(str(signal.get("id", "")) for signal in signals[:4])
            risk_fields = {
                "risk_level": risk.get("risk_level", ""),
                "risk_action": risk.get("action", ""),
                "risk_confidence": risk.get("confidence", 0.0),
            }
            if risk_action == "deny":
                update = {
                    "action": "deny",
                    "reason": risk_reason,
                    **risk_fields,
                }
                if not rule_matched:
                    update["source"] = "runtime_guard"
                decision.update(update)
                if "human_only" in decision:
                    decision.pop("human_only", None)
            elif str(decision.get("action", "allow")) != "deny":
                update = {
                    "action": "ask",
                    "reason": risk_reason,
                    **risk_fields,
                }
                if not rule_matched:
                    update["source"] = "runtime_guard"
                decision.update(update)
                if rule_matched and rule_decision.get("action") == "ask":
                    decision["human_only"] = bool(rule_decision.get("human_only"))
            if str(risk.get("action", "")) in ("pause", "quarantine") and self.task_id:
                try:
                    from modules.loop.stores import TaskStore

                    TaskStore().pause(self.task_id)
                except Exception:
                    pass
            _host()._append_jsonl(self._audit_path, [{"ts": _host()._now(), **decision}])
            return decision
        if rule_matched:
            decision = rule_decision
        if not rule_matched and self.judge.get("enabled"):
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
