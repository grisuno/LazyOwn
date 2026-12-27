"""Ordered LLM failover pool with health-aware skipping.

Ports the LAZY llmpool contract. Members form a priority chain with
the active profile heading. Failover happens only before the first
token. Mid-stream failures surface unchanged for harness resume.
"""

from __future__ import annotations

import itertools
import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


def _health_path() -> Path:
    """Resolve the persisted breaker path (env override wins)."""
    override = os.environ.get("LAZYOWN_LLM_HEALTH_PATH", "")
    if override:
        return Path(override)
    return Path("sessions") / "lazy" / "llm_health.json"


TPD_COOLDOWN_SEC = 4 * 3600.0
TPD_MARKERS = (
    "tokens per day",
    "tpd",
    "daily",
    "usage limit",
    "rate limit reached",
    "429",
)


@dataclass(frozen=True, slots=True)
class PoolConfig:
    """Centralized constants for pool behavior (LAZY llmpool parity)."""

    unhealthy_cooldown_sec: float = 300.0
    max_failures: int = 3
    backoff_sec: tuple = (60.0, 300.0, 1800.0)
    tpd_cooldown_sec: float = TPD_COOLDOWN_SEC
    max_output_chars: int = 30000
    overflow_dirname: str = "cmd-output"


CONFIG = PoolConfig()

_USAGE_SINKS: list[Callable[[str, int, int], None]] = []
_USAGE_SINKS_LOCK = threading.Lock()


def register_usage_sink(sink: Callable[[str, int, int], None]) -> None:
    """Register an observer receiving (member, prompt_chars, completion_chars).

    Args:
        sink: Callable invoked after every successful member completion.
    """
    with _USAGE_SINKS_LOCK:
        if sink not in _USAGE_SINKS:
            _USAGE_SINKS.append(sink)


def usage_sinks() -> list[Callable[[str, int, int], None]]:
    """Return the registered usage observers."""
    with _USAGE_SINKS_LOCK:
        return list(_USAGE_SINKS)


def _publish_usage(member_name: str, prompt: str, completion: str) -> None:
    """Notify every usage observer about one completion."""
    for sink in usage_sinks():
        try:
            sink(member_name, len(str(prompt or "")), len(str(completion or "")))
        except Exception:
            continue


class PoolExhausted(RuntimeError):
    """Raised when every pool member fails a request."""


_SHARED_HEALTH: HealthRegistry | None = None
_SHARED_LOCK = threading.Lock()


def shared_registry(config: PoolConfig = CONFIG) -> HealthRegistry:
    """Return the process-wide health registry (LAZY Registry parity).

    Breaker state survives pool rebuilds so repeated failures across
    suggestions trip the breaker instead of resetting each call.
    """
    global _SHARED_HEALTH
    with _SHARED_LOCK:
        if _SHARED_HEALTH is None:
            _SHARED_HEALTH = HealthRegistry(config)
        return _SHARED_HEALTH


@dataclass
class PoolMember:
    """Single provider in the failover chain."""

    member_id: str
    name: str
    model: str
    rank: int
    complete: Callable[[str], str] = field(repr=False, compare=False)
    window_tokens: int = 0


class HealthRegistry:
    """Failure counting registry with tiered backoff (LAZY parity).

    Soft trips after max_failures transient errors; auth errors
    (401/402/quota) trip immediately. Backoff tiers are 1m/5m/30m.
    Daily-quota exhaustion (429 tokens-per-day) parks the member on an
    hour-scale cooldown: a TPD reset never happens inside a 30-minute
    backoff, so retrying it every round only burns calls.
    State persists to disk so the breaker survives process restarts.
    """

    def __init__(self, config: PoolConfig = CONFIG) -> None:
        """Initialize counters from the persisted breaker state."""
        self._config = config
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._last_failure: dict[str, float] = {}
        self._hard_trip: dict[str, float] = {}
        self._tpd_trip: dict[str, float] = {}
        self._load()

    def _load(self) -> None:
        """Load persisted counters, ignoring corrupt or missing state."""
        try:
            payload = json.loads(_health_path().read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(payload, dict):
            return
        for key, value in (payload.get("failures") or {}).items():
            try:
                self._failures[str(key)] = int(value)
            except (TypeError, ValueError):
                continue
        for key, value in (payload.get("last_failure") or {}).items():
            try:
                self._last_failure[str(key)] = float(value)
            except (TypeError, ValueError):
                continue
        for key, value in (payload.get("hard_trip") or {}).items():
            try:
                self._hard_trip[str(key)] = float(value)
            except (TypeError, ValueError):
                continue
        for key, value in (payload.get("tpd_trip") or {}).items():
            try:
                self._tpd_trip[str(key)] = float(value)
            except (TypeError, ValueError):
                continue

    def _persist_locked(self) -> None:
        """Write the breaker state; called with the lock held."""
        try:
            path = _health_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {
                        "failures": self._failures,
                        "last_failure": self._last_failure,
                        "hard_trip": self._hard_trip,
                        "tpd_trip": self._tpd_trip,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    def report_success(self, member_id: str) -> None:
        """Clear failure state for a member."""
        with self._lock:
            self._failures.pop(str(member_id), None)
            self._last_failure.pop(str(member_id), None)
            self._hard_trip.pop(str(member_id), None)
            self._tpd_trip.pop(str(member_id), None)
            self._persist_locked()

    def reset(self, member_id: str = "") -> int:
        """Clear breaker state for one member or every parked member.

        Args:
            member_id: Member to clear; empty clears all members.

        Returns:
            Number of member entries that had state cleared.
        """
        with self._lock:
            keys = (
                [str(member_id)]
                if member_id
                else list(set(self._failures) | set(self._last_failure) | set(self._hard_trip) | set(self._tpd_trip))
            )
            cleared = 0
            for key in keys:
                present = any(
                    key in state for state in (self._failures, self._last_failure, self._hard_trip, self._tpd_trip)
                )
                if not present:
                    continue
                self._failures.pop(key, None)
                self._last_failure.pop(key, None)
                self._hard_trip.pop(key, None)
                self._tpd_trip.pop(key, None)
                cleared += 1
            self._persist_locked()
            return cleared

    def report_failure(self, member_id: str, error: str = "") -> None:
        """Record a failure; auth/quota errors trip immediately.

        A 429 carrying a daily-quota wording additionally parks the member
        for the TPD cooldown (hours), because no backoff tier short enough
        for transient errors can see a daily reset.

        Args:
            member_id: Pool member key.
            error: Error text the provider returned.
        """
        lowered = str(error or "").lower()
        immediate = any(k in lowered for k in ("401", "402", "unauthorized", "quota", "insufficient"))
        tpd = "429" in lowered and any(k in lowered for k in TPD_MARKERS)
        with self._lock:
            key = str(member_id)
            if immediate:
                self._hard_trip[key] = time.time()
            if tpd:
                self._tpd_trip[key] = time.time()
            self._failures[key] = self._failures.get(key, 0) + 1
            self._last_failure[key] = time.time()
            self._persist_locked()

    def _backoff_for(self, failures: int) -> float:
        """Return the backoff tier for a failure count."""
        tiers = self._config.backoff_sec
        if failures <= 0:
            return 0.0
        idx = min(failures - self._config.max_failures, len(tiers) - 1)
        return float(tiers[max(0, idx)])

    def healthy(self, member_id: str) -> bool:
        """Return True when a member may serve traffic.

        A TPD-parked member stays down for the hour-scale cooldown even
        when its ordinary failure count decayed, so the pool stops paying
        a call per round against an exhausted daily quota.
        """
        with self._lock:
            key = str(member_id)
            failures = self._failures.get(key, 0)
            last = self._last_failure.get(key, 0.0)
            tpd_at = self._tpd_trip.get(key, 0.0)
            if tpd_at and (time.time() - tpd_at) < self._config.tpd_cooldown_sec:
                return False
            if tpd_at and key not in self._hard_trip:
                self._tpd_trip.pop(key, None)
            if failures < self._config.max_failures and key not in self._hard_trip:
                return True
            if key in self._hard_trip:
                last = max(last, self._hard_trip.get(key, 0.0))
            return (time.time() - last) >= self._backoff_for(max(failures, self._config.max_failures))


class LLMPool:
    """Failover chain over ordered pool members with RR intra-rank."""

    def __init__(
        self, members: list[PoolMember], health: HealthRegistry | None = None, config: PoolConfig = CONFIG
    ) -> None:
        """Order members by descending rank (RR within equal rank)."""
        if not members:
            raise ValueError("Pool requires at least one member.")
        self._members = sorted(list(members), key=lambda m: m.rank, reverse=True)
        self._health = health or HealthRegistry(config)
        self._config = config
        self._cursor = itertools.count()
        self._lock = threading.Lock()

    @property
    def members(self) -> list[PoolMember]:
        """Return chain members in order."""
        return list(self._members)

    def session_key(self, conversation_id: str = "", role: str = "worker", index: int = 0) -> str:
        """Build a sticky session header (LAZY session_header parity)."""
        conv = str(conversation_id or "default").strip() or "default"
        return f"conv-{conv}-{role}-{index}"

    def _ordered(self) -> list[PoolMember]:
        """Active-first, rank DESC, round-robin within equal rank."""
        with self._lock:
            tick = next(self._cursor)
        groups: dict[int, list[PoolMember]] = {}
        for member in self._members:
            groups.setdefault(member.rank, []).append(member)
        ordered: list[PoolMember] = []
        for rank in sorted(groups, reverse=True):
            group = groups[rank]
            if len(group) > 1:
                offset = tick % len(group)
                group = group[offset:] + group[:offset]
            ordered.extend(group)
        return ordered

    def _truncate(self, text: str, overflow_dir: str = "") -> str:
        """Cap output at max_output_chars, spilling to a file when set."""
        limit = self._config.max_output_chars
        if limit <= 0 or len(text) <= limit:
            return text
        if overflow_dir:
            try:
                import hashlib as _hashlib
                import time as _time
                from pathlib import Path as _Path

                target = _Path(str(overflow_dir)) / self._config.overflow_dirname
                target.mkdir(parents=True, exist_ok=True)
                name = f"llm-{int(_time.time())}-{_hashlib.sha256(text.encode()).hexdigest()[:8]}.txt"
                (target / name).write_text(text, encoding="utf-8")
                return text[:limit] + f"\n[... truncated, full output in {name}]"
            except Exception:
                pass
        return text[:limit] + "\n[... truncated]"

    def complete(self, prompt: str, max_tokens: int = 0, session_key: str = "", overflow_dir: str = "") -> str:
        """Complete a prompt with pre-token failover across members."""
        errors: list[str] = []
        members = self._ordered()
        try:
            from modules.llm_failover_policy import filter_chain
            from modules.llm_failover_policy import mode as failover_mode

            policy = failover_mode()
            allowed = {
                str(row.get("name", "") or "")
                for row in filter_chain(
                    [{"name": m.name, "model": m.model} for m in members], override=policy
                )
            }
            if policy != "cloud":
                members = [m for m in members if m.name in allowed]
            if policy == "none":
                members = members[:1]
        except Exception:
            pass
        for member in members:
            if member.window_tokens and max_tokens and member.window_tokens < max_tokens:
                continue
            if not self._health.healthy(member.member_id):
                continue
            try:
                try:
                    result = member.complete(str(prompt), session_key=session_key)
                except TypeError:
                    result = member.complete(str(prompt))
                self._health.report_success(member.member_id)
                text = str(result)
                _publish_usage(member.name, str(prompt), text)
                return self._truncate(text, overflow_dir)
            except Exception as exc:
                self._health.report_failure(member.member_id, str(exc))
                errors.append(f"{member.name}: {exc}")
        raise PoolExhausted(f"All providers failed: {'; '.join(errors)}")
