"""Difficulty-triage scheduling for the autonomous multi-target loop.

Ports the sapper-v2 scheduling doctrine into LazyOwn terms: a short triage
estimates each target's difficulty, the queue is drained easy-first so quick
wins land before hard assaults, a stop-loss abandons targets that burn attempts
without progress, and near a deadline partially-solved targets are salvaged
first. The scheduler is pure: it operates on plain task records (dicts) and
performs no I/O, so the engine can order its own queue and the policy stays
unit-testable in isolation.

Task records may carry these optional triage fields; all default to neutral so
an unannotated queue degrades to easy-first-by-arrival ordering:
    ``difficulty`` (0.0 easy .. 1.0 hard), ``attempts`` (int),
    ``progress`` (0.0 .. 1.0), ``partial`` (bool, has salvageable partial).
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

_DEFAULT_STOP_LOSS_ATTEMPTS = 6
_DEFAULT_SALVAGE_PROGRESS = 0.2
_DEFAULT_HARD_THRESHOLD = 0.6
_PROGRESS_EPSILON = 1e-6
_DIFFICULTY_PORT_FULL = 12.0
_DIFFICULTY_SERVICE_FULL = 8.0
_DIFFICULTY_NEUTRAL = 0.5
_LOW_NOISE_TIERS = frozenset({"low", "stealthy", "quiet", "silent", "0", "1"})


def _clamp01(value: float) -> float:
    """Return value clamped to the inclusive ``[0.0, 1.0]`` range."""
    return max(0.0, min(1.0, float(value)))


def estimate_difficulty(facts: Mapping[str, Any]) -> float:
    """Estimate a target's difficulty in ``[0.0, 1.0]`` from known facts.

    Wide attack surface is an opportunity, not an obstacle: a host exposing many
    ports and varied services offers more vectors and more known exploits, so it
    is usually a quicker win than a hardened host with a single service. Surface
    therefore lowers difficulty from a neutral baseline rather than raising it,
    which is what lets the easy-first scheduler drain a rich target like a full
    gym host before a locked-down bastion. A target with no surface facts yet
    scores the neutral ``0.5`` rather than ``0.0``, so an unscanned host never
    leapfrogs a target already known to be easy.

    The estimate is deliberately coarse; it only ranks targets relative to one
    another and is expected to be refined by proven-chain history elsewhere.

    Args:
        facts: A mapping that may carry ``open_ports`` (a sized collection or
            int) and ``services`` (a sized collection of service names).

    Returns:
        A difficulty score between 0.0 (easy, rich surface) and 1.0 (hard).
    """
    ports = facts.get("open_ports", 0)
    port_count = float(ports) if isinstance(ports, (int, float)) else float(len(ports or []))
    services = facts.get("services", [])
    try:
        service_count = float(len(set(services)))
    except TypeError:
        service_count = 0.0
    if port_count <= 0.0 and service_count <= 0.0:
        return _DIFFICULTY_NEUTRAL
    port_term = _clamp01(port_count / _DIFFICULTY_PORT_FULL)
    service_term = _clamp01(service_count / _DIFFICULTY_SERVICE_FULL)
    surface = _clamp01(0.6 * port_term + 0.4 * service_term)
    return _clamp01(_DIFFICULTY_NEUTRAL - _DIFFICULTY_NEUTRAL * surface)


def _item(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return a normalized triage view of a task record."""
    return {
        "task_id": str(record.get("task_id", "")),
        "difficulty": _clamp01(record.get("difficulty", 0.0) or 0.0),
        "attempts": int(record.get("attempts", 0) or 0),
        "progress": _clamp01(record.get("progress", 0.0) or 0.0),
        "partial": bool(record.get("partial", False)),
        "queued_at": float(record.get("queued_at", 0.0) or 0.0),
        "noise": str(record.get("noise", record.get("tier", "")) or "").strip().lower(),
    }


def _ready_at(record: Mapping[str, Any], cooldown_sec: float) -> float:
    """Return the epoch when a record's cooldown expires (0 when none)."""
    for key in ("cooldown_until", "not_before"):
        raw = record.get(key)
        if raw not in (None, ""):
            try:
                return float(raw)
            except (TypeError, ValueError):
                continue
    last = record.get("last_attempt_at")
    if last in (None, "") or cooldown_sec <= 0:
        return 0.0
    try:
        return float(last) + float(cooldown_sec)
    except (TypeError, ValueError):
        return 0.0


class TriageScheduler:
    """Order a target queue easy-first with stop-loss and deadline salvage.

    The scheduler holds only policy thresholds; it keeps no per-target state,
    so one instance safely serves the whole engine.
    """

    def __init__(
        self,
        stop_loss_attempts: int = _DEFAULT_STOP_LOSS_ATTEMPTS,
        salvage_progress: float = _DEFAULT_SALVAGE_PROGRESS,
        hard_threshold: float = _DEFAULT_HARD_THRESHOLD,
        cooldown_sec: float = 0.0,
        quiet_windows: Sequence[str] | None = None,
    ) -> None:
        """Initialize the scheduler with its policy thresholds.

        Args:
            stop_loss_attempts: Attempts without progress before abandoning.
            salvage_progress: Minimum progress for a partial to be salvaged.
            hard_threshold: Difficulty at or above which a target is routed to
                a general (hard assault) rather than a soldier (mass run).
            cooldown_sec: Per-target cooldown after an attempt, in seconds.
            quiet_windows: ``HH:MM-HH:MM`` local quiet windows during which
                low-noise records are preferred.
        """
        self.stop_loss_attempts = max(1, int(stop_loss_attempts))
        self.salvage_progress = _clamp01(salvage_progress)
        self.hard_threshold = _clamp01(hard_threshold)
        self.cooldown_sec = max(0.0, float(cooldown_sec or 0.0))
        self.quiet_windows = tuple(str(item) for item in (quiet_windows or ()) if str(item).strip())

    def ready_at(self, record: Mapping[str, Any]) -> float:
        """Return the epoch seconds when a record leaves cooldown."""
        return _ready_at(record, self.cooldown_sec)

    def is_ready(self, record: Mapping[str, Any], now: float | None = None) -> bool:
        """Return whether a record is outside its cooldown window."""
        moment = time.time() if now is None else float(now)
        return self.ready_at(record) <= moment

    def mark_attempt(self, record: Mapping[str, Any], now: float | None = None) -> dict[str, Any]:
        """Return a copy of *record* stamped with a continuous cooldown."""
        moment = time.time() if now is None else float(now)
        updated = dict(record)
        updated["last_attempt_at"] = moment
        if self.cooldown_sec > 0:
            updated["cooldown_until"] = moment + self.cooldown_sec
        return updated

    def quiet_active(self, now: float | None = None) -> bool:
        """Return whether *now* falls inside a configured quiet window."""
        if not self.quiet_windows:
            return False
        try:
            from modules.loop_guardrails import EdrPacer

            return EdrPacer.windows_delay(self.quiet_windows, now) > 0.0
        except Exception:
            return False

    def _quiet_key(self, record: Mapping[str, Any]) -> int:
        """Return 0 for low-noise records and 1 for noisier ones."""
        return 0 if _item(record)["noise"] in _LOW_NOISE_TIERS else 1

    def should_stop(self, record: Mapping[str, Any]) -> bool:
        """Return True when a target has burned its attempt budget unproductively.

        Args:
            record: A task record with ``attempts`` and ``progress``.

        Returns:
            True when attempts reached the stop-loss limit with no progress.
        """
        item = _item(record)
        return item["attempts"] >= self.stop_loss_attempts and item["progress"] <= _PROGRESS_EPSILON

    def route(self, record: Mapping[str, Any]) -> str:
        """Return the worker tier for a target: ``general`` (hard) or ``soldier``.

        Args:
            record: A task record with a ``difficulty`` field.

        Returns:
            ``"general"`` for hard targets, otherwise ``"soldier"``.
        """
        return "general" if _item(record)["difficulty"] >= self.hard_threshold else "soldier"

    def order(
        self,
        records: Iterable[Mapping[str, Any]],
        *,
        deadline_near: bool = False,
        now: float | None = None,
    ) -> list[Mapping[str, Any]]:
        """Return records ordered for draining.

        Normal order is easy-first (lowest difficulty), breaking ties toward
        more progress and earlier arrival. Near a deadline, salvageable
        partials are floated to the front so almost-won targets finish before
        time runs out. Records still inside a cooldown or ``not_before`` gate
        are deferred behind ready records, and inside configured quiet
        windows low-noise records are preferred unless a deadline is near.

        Args:
            records: The queued task records.
            deadline_near: When True, prioritise salvageable partials.
            now: Injectable epoch seconds for cooldown/window checks.

        Returns:
            A new list of the same records in drain order.
        """
        materialized = list(records)
        moment = time.time() if now is None else float(now)
        views = {id(record): _item(record) for record in materialized}

        def normal_key(record: Mapping[str, Any]) -> tuple[float, float, float, str]:
            view = views[id(record)]
            return (view["difficulty"], -view["progress"], view["queued_at"], view["task_id"])

        def sort_group(group: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
            if deadline_near:

                def salvage_key(record: Mapping[str, Any]) -> tuple[int, float]:
                    view = views[id(record)]
                    salvageable = view["partial"] and view["progress"] >= self.salvage_progress
                    if not salvageable:
                        return (1, 0.0)
                    return (0, -view["progress"])

                return sorted(group, key=lambda record: (salvage_key(record), normal_key(record)))
            if self.quiet_active(moment):
                return sorted(group, key=lambda record: (self._quiet_key(record), normal_key(record)))
            return sorted(group, key=normal_key)

        ready = [record for record in materialized if self.ready_at(record) <= moment]
        cooling = [record for record in materialized if self.ready_at(record) > moment]
        cooling.sort(key=lambda record: (self.ready_at(record),) + normal_key(record))
        return sort_group(ready) + cooling

    def pick_next(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        deadline_near: bool = False,
    ) -> Mapping[str, Any] | None:
        """Return the single record to drain next, or None when empty.

        Args:
            records: The queued task records.
            deadline_near: When True, prioritise salvageable partials.

        Returns:
            The highest-priority record, or None.
        """
        ordered = self.order(records, deadline_near=deadline_near)
        return ordered[0] if ordered else None


__all__ = ["TriageScheduler", "estimate_difficulty"]
