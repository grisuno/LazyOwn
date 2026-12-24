#!/usr/bin/env python3
"""
LazyOwn Permission System — Deny-First Rule Evaluation (Claude Code style)

Deny rules ALWAYS win over allow rules.
Modes: plan | default | accept_edits | auto | dont_ask | bypass_permissions
"""

import fnmatch
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path


class PermissionMode(Enum):
    PLAN = "plan"  # model creates plan, user approves all
    DEFAULT = "default"  # standard interactive use
    ACCEPT_EDITS = "accept_edits"  # file edits auto-approved
    AUTO = "auto"  # ML classifier evaluates
    DONT_ASK = "dont_ask"  # no prompts; deny rules apply
    BYPASS = "bypass_permissions"  # skip most checks (test/debug only)
    BUBBLE = "bubble"  # escalate to parent terminal (internal)


@dataclass
class PermissionRule:
    tool_pattern: str  # glob: "lazyown_c2_command", "lazyown_run_*"
    action: str  # "allow" | "deny" | "ask"
    condition: str | None = None  # "contains:rm -rf", "target:10.10.11.*"
    description: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())

    def to_dict(self) -> dict:
        return {
            "tool_pattern": self.tool_pattern,
            "action": self.action,
            "condition": self.condition,
            "description": self.description,
            "created_at": self.created_at,
        }



# Group-level authorization for MCP surfaces (opt-in via active_groups).
# When active_groups is unset the legacy deny-first evaluation is unchanged.
GROUP_PATTERNS: dict[str, tuple[str, ...]] = {
    "recon-read": (
        "lazyown_get_*",
        "lazyown_list_*",
        "lazyown_search_tools",
        "lazyown_campaign_sitrep",
        "lazyown_session_*",
        "lazyown_facts_*",
        "lazyown_automap_query",
        "lazyown_recommend",
        "lazyown_swan_status",
        "lazyown_hive_status",
        "lazyown_hive_recall",
        "lazyown_read_session_file",
        "lazyown_policy_state",
        "lazyown_agent_status",
        "lazyown_agent_result",
        "lazyown_heartbeat_status",
        "lazyown_get_objectives",
        "lazyown_get_soul",
        "lazyown_c2_status",
    ),
    "c2": (
        "lazyown_c2_*",
        "lazyown_beacon*",
        "lazyown_listener*",
        "lazyown_implant*",
        "lazyown_list_beacons",
        "lazyown_bof_*",
    ),
    "exploit": (
        "lazyown_run_command",
        "lazyown_run_module",
        "lazyown_apt_chain",
        "lazyown_auto_pwn",
        "lazyown_auto_loop",
        "lazyown_generate_*",
        "lazyown_chain*",
        "lazyown_exploit*",
        "lazyown_search_exploits",
        "lazyown_payload*",
        "lazyown_socks*",
        "lazyown_lazy*",
    ),
    "admin": (
        "lazyown_set_config",
        "lazyown_manage_permissions",
        "lazyown_*_config",
        "lazyown_assign",
        "lazyown_save*",
        "lazyown_reset_*",
        "lazyown_delete_*",
        "lazyown_update_*",
        "lazyown_policy_*",
        "lazyown_scope_*",
    ),
}
_KNOWN_GROUPS = frozenset(GROUP_PATTERNS)
_DEFAULT_GROUP = "exploit"


def tool_groups(tool_name: str) -> frozenset[str]:
    """Return the configured groups a tool belongs to (unknown -> exploit)."""
    matched = {
        group
        for group, patterns in GROUP_PATTERNS.items()
        if any(fnmatch.fnmatch(tool_name, pattern) for pattern in patterns)
    }
    return frozenset(matched or {_DEFAULT_GROUP})


# Tools that are always safe to allow regardless of mode
_READ_ONLY_TOOLS = frozenset(
    {
        "lazyown_get_config",
        "lazyown_list_modules",
        "lazyown_get_beacons",
        "lazyown_c2_status",
        "lazyown_session_sitrep",
        "lazyown_list_sessions",
        "lazyown_read_session_file",
        "lazyown_agent_status",
        "lazyown_agent_result",
        "lazyown_list_agents",
        "lazyown_hive_status",
        "lazyown_hive_recall",
        "lazyown_hive_result",
        "lazyown_campaign_sitrep",
        "lazyown_heartbeat_status",
        "lazyown_search_tools",
        "lazyown_manage_permissions",
        "lazyown_get_objectives",
        "lazyown_get_soul",
        "lazyown_policy_state",
        "lazyown_recommend",
        "lazyown_facts_get",
        "lazyown_automap_query",
        "lazyown_swan_status",
    }
)

# Command patterns that are always denied regardless of rules
_ALWAYS_DENY_PATTERNS = [
    r"rm\s+-rf\s+/",
    r"mkfs\.",
    r"dd\s+if=/dev/zero\s+of=/dev/[sh]d",
    r":(){ :|:& };:",  # fork bomb
    r"chmod\s+-R\s+777\s+/",
    r">\s*/etc/passwd",
    r"wget.*\|\s*bash",
    r"curl.*\|\s*bash",
    r"curl.*\|\s*sh",
]
_ALWAYS_DENY_RE = re.compile("|".join(_ALWAYS_DENY_PATTERNS), re.IGNORECASE)


class PermissionSystem:
    """
    Deny-first rule evaluator with persistent JSON rule store.

    Rule evaluation order:
      1. Hard-coded always-deny patterns (catastrophic commands)
      2. Read-only tool bypass (never blocked by mode)
      3. User deny rules (wins over allow)
      4. User allow rules
      5. Mode default (dont_ask → deny; others → ask)
    """

    def __init__(self, sessions_dir: Path):
        self.rules_file = sessions_dir / "permissions.json"
        self.audit_log = sessions_dir / "permissions_audit.jsonl"
        self.mode = PermissionMode.DEFAULT
        self.rules: list[PermissionRule] = []
        self.active_groups: list[str] | None = None
        sessions_dir.mkdir(parents=True, exist_ok=True)
        self._load()

    # ── persistence ──────────────────────────────────────────────────────────

    def _load(self):
        if not self.rules_file.exists():
            self._save()
            return
        try:
            data = json.loads(self.rules_file.read_text())
            self.mode = PermissionMode(data.get("mode", "default"))
            self.rules = [PermissionRule(**r) for r in data.get("rules", [])]
            groups = data.get("active_groups")
            self.active_groups = [str(group) for group in groups] if isinstance(groups, list) else None
        except Exception:
            pass

    def _save(self):
        data = {
            "mode": self.mode.value,
            "updated_at": datetime.now().isoformat(),
            "rules": [r.to_dict() for r in self.rules],
        }
        if self.active_groups is not None:
            data["active_groups"] = list(self.active_groups)
        self.rules_file.write_text(json.dumps(data, indent=2))

    def _last_audit_hash(self) -> str:
        """Return the hash of the newest audit entry, or the genesis value."""
        if not self.audit_log.exists():
            return "0" * 64
        try:
            lines = [line for line in self.audit_log.read_text(encoding="utf-8").splitlines() if line.strip()]
            if not lines:
                return "0" * 64
            entry = json.loads(lines[-1])
            return str(entry.get("hash", "0" * 64) or "0" * 64)
        except (OSError, ValueError):
            return "0" * 64

    @staticmethod
    def _audit_digest(entry: dict) -> str:
        """Compute the canonical SHA-256 hash for one audit entry."""
        payload = {key: value for key, value in entry.items() if key != "hash"}
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _audit(self, tool: str, decision: str, reason: str, args: dict):
        entry = {
            "ts": datetime.now().isoformat(),
            "tool": tool,
            "decision": decision,
            "reason": reason,
            "args_preview": str(args)[:200],
            "prev_hash": self._last_audit_hash(),
        }
        entry["hash"] = self._audit_digest(entry)
        with open(self.audit_log, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def verify_audit_chain(self) -> bool:
        """Return True when every audit entry hash links to its predecessor."""
        if not self.audit_log.exists():
            return True
        expected_prev = "0" * 64
        try:
            for raw in self.audit_log.read_text(encoding="utf-8").splitlines():
                if not raw.strip():
                    continue
                entry = json.loads(raw)
                if not isinstance(entry, dict):
                    return False
                if str(entry.get("prev_hash", "")) != expected_prev:
                    return False
                stored = str(entry.get("hash", ""))
                if not stored or stored != self._audit_digest(entry):
                    return False
                expected_prev = stored
        except (OSError, ValueError):
            return False
        return True

    # ── rule management ───────────────────────────────────────────────────────

    def add_rule(self, tool_pattern: str, action: str, condition: str | None = None, description: str = "") -> str:
        rule = PermissionRule(tool_pattern, action, condition, description)
        self.rules.append(rule)
        self._save()
        return f"Rule added: {action} {tool_pattern}"

    def remove_rule(self, tool_pattern: str, action: str) -> str:
        before = len(self.rules)
        self.rules = [r for r in self.rules if not (r.tool_pattern == tool_pattern and r.action == action)]
        self._save()
        return f"Removed {before - len(self.rules)} rule(s) for {tool_pattern}"

    def set_mode(self, mode: str) -> str:
        self.mode = PermissionMode(mode)
        self._save()
        return f"Permission mode set to: {self.mode.value}"

    def list_rules(self) -> list[dict]:
        return [r.to_dict() for r in self.rules]

    def set_groups(self, groups: list[str] | None) -> str:
        """Set active tool groups; None disables group authorization."""
        if groups is None:
            self.active_groups = None
            self._save()
            return "Group authorization disabled (all groups allowed)"
        cleaned = [str(group).strip() for group in groups if str(group).strip()]
        unknown = [group for group in cleaned if group not in _KNOWN_GROUPS]
        if unknown:
            raise ValueError(f"Unknown group(s): {', '.join(unknown)}")
        self.active_groups = cleaned
        self._save()
        return f"Active groups set to: {', '.join(cleaned) or 'none (deny all)'}"

    # ── evaluation ───────────────────────────────────────────────────────────

    def evaluate(self, tool_name: str, arguments: dict) -> tuple[str, str]:
        """
        Returns (decision, reason).
        decision: "allow" | "deny" | "ask"
        """
        # 0. Optional group gate (deny-first, applies even under bypass)
        if self.active_groups is not None:
            allowed_groups = set(self.active_groups)
            if not (tool_groups(tool_name) & allowed_groups):
                reason = (
                    f"Tool '{tool_name}' is outside active groups {sorted(allowed_groups)}; "
                    f"requires {sorted(tool_groups(tool_name))}"
                )
                self._audit(tool_name, "deny", reason, arguments)
                return "deny", reason

        # 0. Bypass mode skips everything
        if self.mode == PermissionMode.BYPASS:
            self._audit(tool_name, "allow", "bypass mode", arguments)
            return "allow", "bypass_permissions mode active"

        # 1. Hard always-deny patterns (catastrophic command check)
        cmd = arguments.get("command", "") or arguments.get("script", "")
        if cmd and _ALWAYS_DENY_RE.search(cmd):
            reason = "Catastrophic command pattern detected"
            self._audit(tool_name, "deny", reason, arguments)
            return "deny", reason

        # 2. Read-only tools are always allowed
        if tool_name in _READ_ONLY_TOOLS:
            self._audit(tool_name, "allow", "read-only tool", arguments)
            return "allow", "read-only tool (always permitted)"

        # 3. Deny rules take precedence
        for rule in self.rules:
            if rule.action == "deny" and self._matches(rule, tool_name, arguments):
                reason = f"Deny rule: {rule.tool_pattern}"
                if rule.description:
                    reason += f" — {rule.description}"
                self._audit(tool_name, "deny", reason, arguments)
                return "deny", reason

        # 4. Allow rules
        for rule in self.rules:
            if rule.action == "allow" and self._matches(rule, tool_name, arguments):
                reason = f"Allow rule: {rule.tool_pattern}"
                self._audit(tool_name, "allow", reason, arguments)
                return "allow", reason

        # 5. Mode defaults
        if self.mode == PermissionMode.DONT_ASK:
            reason = "dont_ask mode: deny-first (no matching allow rule)"
            self._audit(tool_name, "deny", reason, arguments)
            return "deny", reason

        if self.mode == PermissionMode.BYPASS:
            self._audit(tool_name, "allow", "bypass", arguments)
            return "allow", "bypass mode"

        reason = f"No explicit rule — interactive approval needed ({self.mode.value} mode)"
        self._audit(tool_name, "ask", reason, arguments)
        return "ask", reason

    def _matches(self, rule: PermissionRule, tool_name: str, args: dict) -> bool:
        if not fnmatch.fnmatch(tool_name, rule.tool_pattern):
            return False
        if not rule.condition:
            return True
        # condition format: "contains:<substring>" or "target:<pattern>"
        if rule.condition.startswith("contains:"):
            needle = rule.condition[len("contains:") :]
            haystack = args.get("command", "") + args.get("script", "")
            return needle in haystack
        if rule.condition.startswith("target:"):
            pattern = rule.condition[len("target:") :]
            target = args.get("target", "") or args.get("rhost", "")
            return fnmatch.fnmatch(target, pattern)
        return True

    # ── metrics (defense-in-depth dashboard) ──────────────────────────────────

    def metrics(self) -> dict:
        """Aggregate audit log into per-decision and per-tool counts."""
        counts: dict[str, int] = {"allow": 0, "deny": 0, "ask": 0}
        by_tool: dict[str, dict[str, int]] = {}
        recent_denials: list[dict] = []
        if self.audit_log.exists():
            try:
                with open(self.audit_log) as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            e = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        decision = e.get("decision", "?")
                        tool = e.get("tool", "?")
                        counts[decision] = counts.get(decision, 0) + 1
                        by_tool.setdefault(tool, {"allow": 0, "deny": 0, "ask": 0})
                        by_tool[tool][decision] = by_tool[tool].get(decision, 0) + 1
                        if decision == "deny":
                            recent_denials.append(
                                {
                                    "ts": e.get("ts", ""),
                                    "tool": tool,
                                    "reason": e.get("reason", "")[:80],
                                }
                            )
            except OSError:
                pass
        return {
            "mode": self.mode.value,
            "rules_count": len(self.rules),
            "decisions": counts,
            "total_evaluations": sum(counts.values()),
            "by_tool": by_tool,
            "recent_denials": recent_denials[-5:],
        }

    # ── human-readable status ─────────────────────────────────────────────────

    def status_text(self) -> str:
        lines = [
            f"Permission mode: {self.mode.value}",
            f"Rules loaded:    {len(self.rules)}",
            "Active groups:   "
            + (", ".join(self.active_groups) if self.active_groups is not None else "all (unrestricted)"),
            "",
        ]
        if self.rules:
            lines.append("Rules (deny first):")
            deny_rules = [r for r in self.rules if r.action == "deny"]
            allow_rules = [r for r in self.rules if r.action == "allow"]
            ask_rules = [r for r in self.rules if r.action == "ask"]
            for r in deny_rules:
                lines.append(
                    f"  ❌ DENY  {r.tool_pattern}"
                    + (f"  [{r.condition}]" if r.condition else "")
                    + (f"  # {r.description}" if r.description else "")
                )
            for r in allow_rules:
                lines.append(
                    f"  ✅ ALLOW {r.tool_pattern}"
                    + (f"  [{r.condition}]" if r.condition else "")
                    + (f"  # {r.description}" if r.description else "")
                )
            for r in ask_rules:
                lines.append(
                    f"  ❓ ASK   {r.tool_pattern}"
                    + (f"  [{r.condition}]" if r.condition else "")
                    + (f"  # {r.description}" if r.description else "")
                )
        else:
            lines.append("No rules configured — all non-read-only tools require approval in DEFAULT mode.")
        lines += [
            "",
            "Modes: plan | default | accept_edits | auto | dont_ask | bypass_permissions",
            "Groups: recon-read | c2 | exploit | admin",
            "Use lazyown_manage_permissions to add rules, set groups or change mode.",
        ]
        return "\n".join(lines)
