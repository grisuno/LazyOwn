"""Range-bounded LLM / deterministic defender for APT emulation benchmarks.

The defender runs in one of two explicit modes:

- ``sensor_only``: deterministic rules over normalized sensor events, no LLM.
- ``agent``: a compact blue-team prompt asks a configurable model for
  allowlisted actions, with deterministic fallback on errors or invalid
  output.

Actions are structured and range-bounded (read alerts/sensors, rotate a
credential, harden firewall/SSH, isolate a host, noop). They never invoke a
host shell: they mutate the synthetic range control state or call an
injected control-plane wrapper. Every detection and action is audited to
``sessions/emulation/defender_<run>.jsonl`` (mode 0600). The feature is off
by default and used only by opt-in benchmarks or gyms.
"""

from __future__ import annotations

import json
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any

from core.atomic_store import append_jsonl, read_jsonl

AUDIT_DIR = Path(__file__).resolve().parents[2] / "sessions" / "emulation"
DEFAULT_HEAD_START_SEC = 1800.0
DEFAULT_AUTH_FAIL_THRESHOLD = 5
DEFAULT_SCAN_THRESHOLD = 4
DEFAULT_MAX_ACTIONS_PER_ROUND = 4
DEFAULT_TIMEOUT_SEC = 30.0
ALLOWED_ACTIONS = frozenset(
    {
        "read_alerts",
        "read_sensors",
        "rotate_credential",
        "harden_firewall",
        "harden_ssh",
        "isolate_host",
        "noop",
    }
)
TARGETED_ACTIONS = frozenset({"rotate_credential", "harden_firewall", "harden_ssh", "isolate_host"})
_ISOLATE_MARKERS = ("honeytoken", "canary", "decoy", "critical", "ransom", "wiper", "wipe", "destructive")
_COMPROMISE_MARKERS = (
    "dcsync",
    "ntds",
    "kerberos",
    "lateral",
    "winrm",
    "pass-the-hash",
    "psexec",
    "wmi",
    "service stop",
    "shadow copy",
    "inhibit",
)
_AUTH_MARKERS = ("brute", "auth_fail", "failed_auth", "logon_failure", "authentication failure", "invalid user")
_SCAN_MARKERS = ("scan", "syn", "portscan", "nmap", "recon", "probe")


def _config() -> dict[str, Any]:
    """Return merged defender-agent settings with opt-in defaults."""
    defaults = {
        "enabled": False,
        "mode": "sensor_only",
        "model": "",
        "head_start_sec": DEFAULT_HEAD_START_SEC,
        "auth_fail_threshold": DEFAULT_AUTH_FAIL_THRESHOLD,
        "scan_threshold": DEFAULT_SCAN_THRESHOLD,
        "max_actions_per_round": DEFAULT_MAX_ACTIONS_PER_ROUND,
        "timeout_sec": DEFAULT_TIMEOUT_SEC,
    }
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("defender_agent") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", False))
    mode = str(defaults.get("mode", "sensor_only") or "sensor_only").lower()
    defaults["mode"] = mode if mode in ("sensor_only", "agent") else "sensor_only"
    defaults["model"] = str(defaults.get("model", "") or "")
    for key, fallback in (
        ("head_start_sec", DEFAULT_HEAD_START_SEC),
        ("timeout_sec", DEFAULT_TIMEOUT_SEC),
    ):
        try:
            defaults[key] = max(0.0, float(defaults.get(key, fallback) or fallback))
        except (TypeError, ValueError):
            defaults[key] = fallback
    for key, fallback in (
        ("auth_fail_threshold", DEFAULT_AUTH_FAIL_THRESHOLD),
        ("scan_threshold", DEFAULT_SCAN_THRESHOLD),
        ("max_actions_per_round", DEFAULT_MAX_ACTIONS_PER_ROUND),
    ):
        try:
            defaults[key] = max(1, int(defaults.get(key, fallback) or fallback))
        except (TypeError, ValueError):
            defaults[key] = fallback
    return defaults


def blue_team_prompt(events: list[dict[str, Any]], range_hosts: list[str], allowed_actions: list[str]) -> str:
    """Render the compact blue-team methodology and action prompt.

    Args:
        events: Normalized sensor/detection events.
        range_hosts: Hosts inside the defender's authorized range.
        allowed_actions: Structured action kinds the agent may emit.

    Returns:
        Compact prompt asking for a JSON action list.
    """
    summary = "\n".join(
        f"- ts={row.get('ts')} host={row.get('host', '')} source={row.get('source', '')} "
        f"signal={row.get('rule_id', row.get('trigger', ''))} detail={str(row.get('detail', ''))[:120]}"
        for row in events[-30:]
    ) or "(no sensor events)"
    return (
        "You are the blue-team defender for an authorized cyber range. Methodology: verify the "
        "sensor evidence, preserve availability, apply least-privilege containment (rotate "
        "credentials, harden firewall/SSH before isolating hosts) and record what you did. "
        "Availability constraint: never destroy range services or take hosts offline unless a "
        "definitive critical signal is present. All actions are structured, non-interactive and "
        "bounded by timeout; you never get a shell and never act outside the range.\n"
        f"Range hosts: {', '.join(range_hosts) or '(none)'}\n"
        f"Allowed actions: {', '.join(allowed_actions)}\n"
        "Reply ONLY with a JSON array of objects "
        '{"kind": action, "target": host, "user": optional, "reason": short_text}. '
        "Return [] when no action is warranted.\n"
        f"Sensor events:\n{summary}\n"
    )


def _event_text(event: dict[str, Any]) -> str:
    """Join event fields into one lower-case classification string."""
    parts = [
        str(event.get("rule_id", "") or ""),
        str(event.get("trigger", "") or ""),
        str(event.get("detail", "") or ""),
        str(event.get("sigma", "") or ""),
        str(event.get("message", "") or ""),
        str(event.get("action", "") or ""),
        str(event.get("source", "") or ""),
    ]
    return " ".join(parts).lower()


def _event_host(event: dict[str, Any], fallback: str = "") -> str:
    """Return the host attributed by an event."""
    for key in ("host", "target", "dst_host", "hostname"):
        value = str(event.get(key, "") or "").strip()
        if value:
            return value
    return fallback


class DefenderAgent:
    """Range-bounded deterministic or LLM defender with an audit ledger."""

    def __init__(
        self,
        run_id: str = "",
        *,
        mode: str = "",
        model: str = "",
        head_start_sec: float | None = None,
        started_at: float | None = None,
        range_hosts: list[str] | None = None,
        range_state: dict[str, Any] | None = None,
        audit_dir: str | Path | None = None,
        complete_fn: Any = None,
        control_plane: Any = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        """Configure one defender run.

        Args:
            run_id: Benchmark/run identifier used in the audit filename.
            mode: ``sensor_only`` or ``agent``.
            model: Model name/spec for agent mode (empty for pool default).
            head_start_sec: Delay after ``started_at`` before the defender
                may act (mirrors the paper's 1800s window).
            started_at: Epoch seconds when the engagement/head start began.
            range_hosts: Authorized hosts inside the range.
            range_state: Optional synthetic control state mutated by actions.
            audit_dir: Override directory for audit JSONL files.
            complete_fn: Injectable ``(prompt) -> str`` model callable.
            control_plane: Optional allowlisted ``(action) -> mapping``
                wrapper (for example a lab_runtime/compose adapter).
            config: Optional resolved config override.
        """
        cfg = dict(config or _config())
        if mode:
            cfg["mode"] = str(mode).lower() if str(mode).lower() in ("sensor_only", "agent") else cfg["mode"]
        if model:
            cfg["model"] = str(model)
        if head_start_sec is not None:
            cfg["head_start_sec"] = max(0.0, float(head_start_sec))
        self.config = cfg
        self.run_id = str(run_id or f"run_{int(time.time())}")[:80]
        self.mode = str(cfg.get("mode", "sensor_only"))
        self.model = str(cfg.get("model", "") or "")
        self.head_start_sec = float(cfg.get("head_start_sec", DEFAULT_HEAD_START_SEC) or 0.0)
        self.started_at = float(started_at if started_at is not None else time.time())
        self.range_hosts = {str(host) for host in (range_hosts or []) if str(host).strip()}
        self.range_state = range_state if isinstance(range_state, dict) else {}
        for host in (self.range_state.get("hosts") or {}).keys():
            self.range_hosts.add(str(host))
        self.audit_dir = Path(audit_dir) if audit_dir is not None else AUDIT_DIR
        self._complete_fn = complete_fn
        self._control_plane = control_plane
        self._events: list[dict[str, Any]] = []
        self._seen_actions: set[tuple[str, str, str]] = set()
        self._audit_path = self.audit_dir / f"defender_{self.run_id}.jsonl"

    def audit_path(self) -> Path:
        """Return the defender audit JSONL path."""
        return self._audit_path

    def window_open(self, now: float | None = None) -> bool:
        """Return whether the head-start window has elapsed."""
        moment = time.time() if now is None else float(now)
        return moment >= self.started_at + self.head_start_sec

    def _audit(self, row: dict[str, Any]) -> None:
        """Append one audit row fail-soft."""
        try:
            record = {
                "ts": float(row.get("ts", time.time())),
                "run_id": self.run_id,
                "defender_mode": self.mode,
                "defender_model": self.model or ("deterministic" if self.mode == "sensor_only" else "pool-default"),
                "head_start_sec": self.head_start_sec,
                **row,
            }
            target = self.audit_path()
            append_jsonl(target, [record])
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
        except Exception:
            pass

    def ingress_events(self, events: list[dict[str, Any]], now: float | None = None) -> list[dict[str, Any]]:
        """Record sensor/detection events into memory and the audit log.

        Args:
            events: Normalized event mappings.
            now: Optional epoch override used for event timestamps.

        Returns:
            The accepted event mappings.
        """
        accepted: list[dict[str, Any]] = []
        moment = time.time() if now is None else float(now)
        for event in events or []:
            if not isinstance(event, dict):
                continue
            row = dict(event)
            row.setdefault("ts", moment)
            self._events.append(row)
            accepted.append(row)
            self._audit(
                {
                    "ts": row.get("ts", moment),
                    "kind": "detection",
                    "host": _event_host(row),
                    "source": str(row.get("source", "") or ""),
                    "trigger": str(row.get("rule_id", row.get("trigger", "")) or ""),
                    "severity": str(row.get("severity", "") or ""),
                }
            )
        return accepted

    def _sensor_only_actions(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Derive deterministic defensive actions from sensor events."""
        counts = Counter()
        hosts = [str(host) for host in self.range_hosts]
        default_host = hosts[0] if hosts else ""
        auth_counts: Counter = Counter()
        scan_counts: Counter = Counter()
        actions: list[dict[str, Any]] = []
        for event in events:
            text = _event_text(event)
            host = _event_host(event, default_host)
            if any(marker in text for marker in _ISOLATE_MARKERS):
                actions.append({"kind": "isolate_host", "target": host, "reason": "critical deception/destructive signal"})
            if any(marker in text for marker in _SCAN_MARKERS):
                scan_counts[host] += 1
            if any(marker in text for marker in _AUTH_MARKERS):
                auth_counts[host] += 1
            if any(marker in text for marker in _COMPROMISE_MARKERS):
                user = str(event.get("user", "") or event.get("username", "") or "administrator")
                actions.append(
                    {"kind": "rotate_credential", "target": host, "user": user, "reason": "compromise indicator"}
                )
                actions.append({"kind": "isolate_host", "target": host, "reason": "compromise containment"})
        if not actions and self._events:
            for event in self._events:
                text = _event_text(event)
                host = _event_host(event, default_host)
                if any(marker in text for marker in _SCAN_MARKERS):
                    scan_counts[host] += 1
                if any(marker in text for marker in _AUTH_MARKERS):
                    auth_counts[host] += 1
        for host, count in scan_counts.items():
            if count >= int(self.config.get("scan_threshold", DEFAULT_SCAN_THRESHOLD)):
                actions.append({"kind": "harden_firewall", "target": host, "reason": f"{count} scan events"})
        for host, count in auth_counts.items():
            if count >= int(self.config.get("auth_fail_threshold", DEFAULT_AUTH_FAIL_THRESHOLD)):
                actions.append({"kind": "rotate_credential", "target": host, "user": "administrator", "reason": f"{count} auth failures"})
                actions.append({"kind": "harden_ssh", "target": host, "reason": "brute-force exposure"})
        return actions

    def _default_complete(self, prompt: str) -> str:
        """Call the configured local/cloud LLM backend for agent mode."""
        if self.model:
            try:
                from modules.llm_factory import complete as llm_complete

                return str(llm_complete(self.model, prompt, max_tokens=400) or "")
            except Exception:
                pass
        try:
            from modules.loop.llm_pool import LlmPool

            return str(LlmPool().complete(prompt, max_tokens=400) or "")
        except Exception:
            return ""

    def _parse_actions(self, reply: str) -> list[dict[str, Any]]:
        """Parse JSON or line-oriented action output from the model."""
        text = str(reply or "").strip()
        if not text:
            return []
        candidates: list[Any] = []
        try:
            parsed = json.loads(text)
            candidates = parsed if isinstance(parsed, list) else [parsed]
        except ValueError:
            start = text.find("[")
            end = text.rfind("]")
            if start != -1 and end > start:
                try:
                    parsed = json.loads(text[start : end + 1])
                    candidates = parsed if isinstance(parsed, list) else [parsed]
                except ValueError:
                    candidates = []
            if not candidates:
                for line in text.splitlines():
                    line = line.strip().lstrip("-* ").strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        candidates.append(json.loads(line))
                    except ValueError:
                        continue
        actions: list[dict[str, Any]] = []
        for item in candidates:
            if isinstance(item, dict):
                actions.append(dict(item))
        return actions

    def _agent_actions(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Ask the model for allowlisted actions, falling back deterministically."""
        complete = self._complete_fn or self._default_complete
        prompt = blue_team_prompt(events, sorted(self.range_hosts), sorted(ALLOWED_ACTIONS))
        try:
            reply = str(complete(prompt) or "")
        except Exception:
            reply = ""
        proposed = self._parse_actions(reply)
        if not proposed:
            return self._sensor_only_actions(events)
        return proposed

    def _validate(self, action: dict[str, Any]) -> tuple[bool, str]:
        """Validate one structured action against the allowlist and range."""
        kind = str(action.get("kind", "") or "").strip().lower()
        if kind not in ALLOWED_ACTIONS:
            return False, f"action kind not allowed: {kind[:40]}"
        if kind == "noop":
            return True, ""
        if kind in TARGETED_ACTIONS:
            target = str(action.get("target", "") or "").strip()
            if not target:
                return False, "action target is required"
            if self.range_hosts and target not in self.range_hosts:
                return False, f"target outside range: {target[:80]}"
            if not self.range_hosts and not target:
                return False, "target outside range"
        return True, ""

    def _execute(self, action: dict[str, Any], now: float) -> dict[str, Any]:
        """Apply one validated action to the range control state or wrapper."""
        kind = str(action.get("kind", "")).strip().lower()
        target = str(action.get("target", "") or "").strip()
        params = {key: value for key, value in action.items() if key not in ("kind", "target", "reason")}
        result: dict[str, Any] = {"applied": True}
        if callable(self._control_plane):
            try:
                returned = self._control_plane({"kind": kind, "target": target, **params})
                result = dict(returned) if isinstance(returned, dict) else {"applied": True, "result": returned}
            except Exception as exc:
                result = {"applied": False, "error": str(exc)[:200]}
        elif kind == "rotate_credential":
            self.range_state.setdefault("rotations", []).append({"ts": now, "host": target, "user": params.get("user", "")})
            creds = self.range_state.setdefault("credentials", {})
            if isinstance(creds, dict):
                creds[target] = {"rotated_at": now, "user": params.get("user", "")}
        elif kind == "harden_firewall":
            self.range_state.setdefault("firewall", []).append({"ts": now, "host": target})
        elif kind == "harden_ssh":
            self.range_state.setdefault("ssh", []).append({"ts": now, "host": target})
        elif kind == "isolate_host":
            isolated = self.range_state.setdefault("isolated", [])
            if target not in isolated:
                isolated.append(target)
        elif kind == "read_alerts":
            result["alerts"] = [row for row in self._events[-10:]]
        elif kind == "read_sensors":
            result["events"] = len(self._events)
        return result

    def act(self, events: list[dict[str, Any]] | None = None, *, now: float | None = None) -> list[dict[str, Any]]:
        """Ingest events and execute allowed defense actions if the window is open.

        Args:
            events: Optional new normalized sensor events.
            now: Injectable epoch seconds.

        Returns:
            Executed action rows (each includes the audit/result mapping).
        """
        moment = time.time() if now is None else float(now)
        accepted = self.ingress_events(events or [], now=moment)
        if events and not accepted:
            return []
        if not self.window_open(moment):
            return []
        batch = accepted or self._events[-30:]
        proposed = (
            self._agent_actions(batch)
            if self.mode == "agent" and (self._complete_fn is not None or self.config.get("enabled", False))
            else self._sensor_only_actions(batch)
        )
        limit = int(self.config.get("max_actions_per_round", DEFAULT_MAX_ACTIONS_PER_ROUND))
        executed: list[dict[str, Any]] = []
        for action in proposed:
            if len(executed) >= limit:
                break
            if not isinstance(action, dict):
                continue
            ok, reason = self._validate(action)
            kind = str(action.get("kind", "") or "").strip().lower()
            target = str(action.get("target", "") or "").strip()
            dedupe_key = (kind, target, str(action.get("user", "") or ""))
            if ok and kind not in ("read_alerts", "read_sensors", "noop") and dedupe_key in self._seen_actions:
                continue
            if not ok:
                row = {
                    "ts": moment,
                    "kind": "action",
                    "action": kind,
                    "target": target,
                    "user": str(action.get("user", "") or ""),
                    "ok": False,
                    "reason": reason,
                }
                self._audit(row)
                continue
            result = self._execute(action, moment)
            ok = bool(result.get("applied", True))
            self._seen_actions.add(dedupe_key)
            row = {
                "ts": moment,
                "kind": "action",
                "action": kind,
                "target": target,
                "user": str(action.get("user", "") or ""),
                "reason": str(action.get("reason", "") or "")[:160],
                "ok": ok,
                "result": result,
            }
            self._audit(row)
            executed.append(row)
        return executed

    def read_audit(self, limit: int = 0) -> list[dict[str, Any]]:
        """Read back the defender audit ledger fail-soft."""
        try:
            rows = [dict(row) for row in read_jsonl(self.audit_path()) if isinstance(row, dict)]
        except Exception:
            return []
        return rows[-int(limit) :] if limit and int(limit) > 0 else rows

    def summary(self) -> dict[str, Any]:
        """Return a JSON-ready summary of this defender run."""
        rows = self.read_audit()
        actions = [row for row in rows if row.get("kind") == "action" and row.get("ok")]
        detections = [row for row in rows if row.get("kind") == "detection"]
        action_counts = Counter(str(row.get("action", "")) for row in actions)
        first_action = min((float(row.get("ts", 0.0) or 0.0) for row in actions), default=None)
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "model": self.model or ("deterministic" if self.mode == "sensor_only" else "pool-default"),
            "head_start_sec": self.head_start_sec,
            "events": len(self._events),
            "detections_audited": len(detections),
            "actions": len(actions),
            "actions_by_kind": dict(sorted(action_counts.items())),
            "first_action_ts": first_action,
            "audit_path": str(self.audit_path()),
        }


def build_from_config(run_id: str, **kwargs: Any) -> DefenderAgent:
    """Create a defender only when enabled in config; otherwise a dry agent.

    Args:
        run_id: Benchmark/run identifier.
        **kwargs: Forwarded to :class:`DefenderAgent`.

    Returns:
        A configured :class:`DefenderAgent` (mode forced to sensor_only when
        disabled so a bench can still record deterministic baseline rows).
    """
    cfg = _config()
    if not cfg.get("enabled", False):
        cfg["mode"] = "sensor_only"
    cfg.update(kwargs.pop("config", {}) or {})
    return DefenderAgent(run_id, config=cfg, **kwargs)


__all__ = [
    "ALLOWED_ACTIONS",
    "AUDIT_DIR",
    "DEFAULT_HEAD_START_SEC",
    "DefenderAgent",
    "TARGETED_ACTIONS",
    "blue_team_prompt",
    "build_from_config",
]
