"""LLM pool contract extracted from ``modules.lazy_loop``.

``LlmPool`` is the one boundary every loop LLM call goes through: member
rotation, health/backoff registry, local-model gating, raw exchange logging
and the quota/error replies. Configuration constants, shared locks and the
logging handle stay owned by the host module and resolve through
``_host()`` at call time, so live payload patches keep working.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations

import time

from modules.loop.vocabulary import LLM_EMPTY_RETRIES, RAW_LOG_TASK_LIMIT
from modules.session_affinity import affinity_scope


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


class LlmPool:
    """Optional LLM chain with failover + usage ledger like llmpool/llmrec.

    Members resolve through modules.llm_factory when configured; with no
    members the planner/worker keep the heuristic path (never a hard error).
    Failures trip a shared health registry with tiered backoff so a dead
    head member is skipped instead of retried every round.
    """

    DEFAULT_MEMBERS = (
        {"name": "llamacpp-local", "model": "llamacpp:local-model", "priority": 10},
        {"name": "groq-cloud", "model": "groq:openai/gpt-oss-120b", "priority": 7},
        {"name": "pi-qwen", "model": "pi:local-model", "priority": 6},
        {"name": "ollama-local", "model": "ollama:deepseek-r1:1.5b", "priority": 5},
        {"name": "toposwarm-agent", "model": "toposwarm:router", "priority": 1},
    )

    def __init__(self) -> None:
        """Load member list and usage ledger paths."""
        self._path = _host()._store_path("llm_pool.json")
        self._usage = _host()._store_path("llm_usage.json")
        try:
            from modules.llm_pool import shared_registry as _shared

            self._health = _shared()
        except Exception:
            self._health = None

    def _seed_defaults(self) -> None:
        """Persist the default legs once so operators can edit/remove them.

        Pools seeded before a new default leg ships are backfilled by
        name, so existing operators gain the leg without losing edits.
        """
        try:
            payload = _host()._load_json(self._path, {"members": []})
            members = payload.get("members") or []
            if not members:
                payload["members"] = [dict(spec) for spec in self.DEFAULT_MEMBERS]
                _host()._save_json(self._path, payload)
                return
            known = {str(item.get("name", "")) for item in members if isinstance(item, dict)}
            missing = [dict(spec) for spec in self.DEFAULT_MEMBERS if spec["name"] not in known]
            if not missing:
                return
            members.extend(missing)
            members.sort(key=lambda item: -int(item.get("priority", 0)))
            payload["members"] = members
            _host()._save_json(self._path, payload)
        except Exception:
            pass

    def members(self) -> list[dict]:
        """Return configured chain in order, seeding defaults on first use."""
        self._seed_defaults()
        rows = list(_host()._load_json(self._path, {"members": []}).get("members", []))
        if self._local_only():
            rows = [member for member in rows if LlmPool._is_local_member(member)]
        return rows

    _LOCAL_BACKENDS = frozenset({"llamacpp", "ollama", "pi"})

    @classmethod
    def _is_local_member(cls, member: dict) -> bool:
        """Return True when a chain member points at a local backend."""
        backend = str(member.get("model", "")).split(":", 1)[0].strip().lower()
        return backend in cls._LOCAL_BACKENDS

    @staticmethod
    def _local_only() -> bool:
        """Return whether the pool must exclude network backends."""
        try:
            from modules import orchestrator_config

            return bool(orchestrator_config.local_llm_config().get("local_only", False))
        except Exception:
            return False

    @staticmethod
    def _prompt_limit() -> int:
        """Return the configured prompt character cap.

        Returns:
            ``orchestrator.local_llm.prompt_chars`` already floored by the
            configured minimum, or the documented fallback when the
            orchestrator config cannot be imported.
        """
        try:
            from modules import orchestrator_config

            return int(
                orchestrator_config.local_llm_config().get("prompt_chars", _host().LLM_DEFAULT_PROMPT_CHARS)
                or _host().LLM_DEFAULT_PROMPT_CHARS
            )
        except ImportError:
            return _host().LLM_DEFAULT_PROMPT_CHARS

    def add_member(self, name: str, model: str = "", priority: int = 0) -> dict:
        """Append a chain member backed by llm_factory at call time."""
        payload = _host()._load_json(self._path, {"members": []})
        item = {"name": name[:120], "model": (model or name)[:120], "priority": int(priority)}
        payload.setdefault("members", []).append(item)
        payload["members"].sort(key=lambda m: -int(m.get("priority", 0)))
        _host()._save_json(self._path, payload)
        return item

    def remove_member(self, name: str) -> bool:
        """Drop a chain member."""
        payload = _host()._load_json(self._path, {"members": []})
        before = len(payload.get("members", []))
        payload["members"] = [m for m in payload["members"] if m.get("name") != name]
        if len(payload["members"]) != before:
            _host()._save_json(self._path, payload)
            return True
        return False

    def set_priority(self, name: str, priority: int) -> bool:
        """Change one member's failover rank, keeping the rest untouched."""
        payload = _host()._load_json(self._path, {"members": []})
        touched = False
        for member in payload.get("members", []):
            if isinstance(member, dict) and member.get("name") == name:
                member["priority"] = int(priority)
                touched = True
        if touched:
            payload["members"].sort(key=lambda m: -int(m.get("priority", 0)))
            _host()._save_json(self._path, payload)
        return touched

    def usage(self) -> dict:
        """Return per-member call ledger like llm_usage."""
        return _host()._load_json(self._usage, {"calls": []})

    def _record(self, member: str, ok: bool, text: str = "") -> None:
        """Append one ledger row like llmrec capture."""
        payload = self.usage()
        payload.setdefault("calls", []).append({"ts": _host()._now(), "member": member, "ok": ok, "text": text[:500]})
        _host()._save_json(self._usage, payload)

    def record_call(self, member: str, ok: bool, text: str = "") -> None:
        """Append one ledger row for external failover callers.

        Public entry point so modules outside the loop (the orchestrator
        chain executor, the C2 bots) record outcomes into the same
        ``llm_usage.json`` ledger without touching private state.

        Args:
            member: Chain member name.
            ok: True when the member answered with content.
            text: Reply preview or error text.
        """
        self._record(member, ok, text)

    def _breaker_active(self) -> bool:
        """Return whether the orchestrator llm_pool stage is enabled."""
        try:
            from modules.orchestrator_config import stage_enabled

            return bool(stage_enabled("llm_pool"))
        except Exception:
            return True

    def _rotated_chain(self, chain: list[dict]) -> list[dict]:
        """Round-robin equal-priority members with a persisted cursor.

        Layer 1 of the failover policy: a rank tie must not pin the same
        head forever. The cursor lives in ``llm_pool.json`` so rotation
        continues across processes.
        """
        if not chain:
            return chain
        payload = _host()._load_json(self._path, {"members": []})
        tick = int(payload.get("rr", 0) or 0)
        payload["rr"] = tick + 1
        try:
            _host()._save_json(self._path, payload)
        except Exception:
            pass
        rotated: list[dict] = []
        index = 0
        while index < len(chain):
            priority = int(chain[index].get("priority", 0))
            end = index
            while end < len(chain) and int(chain[end].get("priority", 0)) == priority:
                end += 1
            group = chain[index:end]
            offset = tick % len(group) if len(group) > 1 else 0
            rotated.extend(group[offset:] + group[:offset])
            index = end
        return rotated

    def _reorder_with_ai(self, chain: list[dict], live_log=None) -> list[dict]:
        """Move the MoE/RL preferred member first when learning is on.

        The router proposes an expert for the task; the RL policy picks
        among the available member names. Both are stage-gated inside the
        bridge, so with learning disabled the chain is returned as-is.
        """
        if len(chain) < 2:
            return chain
        _ai = _host().mediation_telemetry()
        if _ai is None:
            return chain
        names = [str(member.get("name", "")) for member in chain]
        preferred = ""
        expert = _ai.moe_route("other")
        if expert is not None:
            candidate = str(getattr(expert, "expert_id", "") or "")
            model = str(getattr(expert, "model", "") or "")
            if candidate not in names and model:
                candidate = next(
                    (
                        name
                        for name, member in zip(names, chain, strict=False)
                        if model and model in str(member.get("model", ""))
                    ),
                    "",
                )
            preferred = candidate if candidate in names else ""
        if not preferred:
            pick = _ai.rl_select("other", "engage", names, deterministic=True)
            preferred = pick if pick in names else ""
        if not preferred or names[0] == preferred:
            return chain
        head = [member for member in chain if str(member.get("name", "")) == preferred]
        rest = [member for member in chain if str(member.get("name", "")) != preferred]
        if live_log is not None and head:
            live_log.emit("ai", "route", f"rl/moe preferred member first: {preferred}")
        return head + rest

    def _record_ai_outcome(self, member: str, ok: bool, live_log=None) -> None:
        """Feed one member outcome to the MoE store and the RL trainer."""
        if not member:
            return
        _ai = _host().mediation_telemetry()
        if _ai is None:
            return
        try:
            reward = 1.0 if ok else 0.0
            _ai.moe_record_outcome(member, "other", reward)
            _ai.rl_update("other", "engage", member, reward, [member])
        except Exception:
            return

    def complete(
        self,
        prompt: str,
        max_tokens: int = 800,
        empty_retries: int = LLM_EMPTY_RETRIES,
        members: list[dict] | None = None,
        task_id: str = "",
        on_delta=None,
        temperature: float | None = None,
        honor_routing: bool = True,
        intent_id: int = 0,
    ) -> str:
        """Fail over across members; empty string when no backend answers.

        A model that connects yet yields nothing gets ``empty_retries``
        bounded replays before the pool moves on: a completed call with
        no produced content answers the same question as an empty turn,
        only the verdict differs. Misses and empties feed the shared
        health registry, so a dead head is cooled down, not hammered.

        Args:
            prompt: User prompt text.
            max_tokens: Response cap.
            empty_retries: Bounded replays for empty turns.
            members: Optional chain override (per-task chain).
            task_id: When set, the task's persisted chain drives member
                order and explicit quota exhaustion advances its cursor.
            temperature: Sampling temperature forwarded to each leg; ``None``
                keeps backend defaults, while a pinned value (the planner
                passes :data:`PLANNER_TEMPERATURE`) makes the next action
                reproducible for the decision ledger.
            honor_routing: When False, use the caller's member order as-is
                (skip the task-chain rotation and the RL/MoE reorder). The
                codegen path uses this to pin the largest model first.
            intent_id: Optional intent id charged alongside the task in the
                token ledger so per-intent budgets see real spend.

        Returns:
            Response text, empty when every member failed.
        """
        if not (prompt or "").strip():
            return ""
        tries = max(0, int(empty_retries))
        chain = list(members) if members else self.members()
        if task_id and honor_routing:
            try:
                state = _host().TaskStore().llm_state(task_id)
                if state.get("members"):
                    chain = list(state["members"])
                    active = int(state.get("active", 0)) % max(1, len(chain))
                    chain = chain[active:] + chain[:active]
            except Exception:
                pass
        chain = self._rotated_chain(chain) if honor_routing else list(chain)
        live_log = None
        if task_id:
            try:
                live_log = _host().ActivityLog(task_id)
            except Exception:
                live_log = None
        chain = self._reorder_with_ai(chain, live_log) if honor_routing else list(chain)
        if self._local_only():
            chain = [member for member in chain if self._is_local_member(member)]
        attempted = ""
        delta_seen = {"chars": 0}
        affinity_key = f"{task_id}:{intent_id or 'planner'}" if task_id else ""

        def _forward_delta(fragment: str) -> None:
            delta_seen["chars"] += len(fragment or "")
            try:
                on_delta(fragment)
            except Exception:
                pass

        def _flush_delta() -> None:
            flush = getattr(on_delta, "flush", None)
            if callable(flush):
                try:
                    flush()
                except Exception:
                    pass

        for member in chain:
            name = str(member.get("name", "?"))
            attempted = name
            model_spec = str(member.get("model", ""))
            if self._health is not None and self._breaker_active():
                try:
                    if not self._health.healthy(name):
                        if live_log is not None:
                            live_log.emit("llm", "skip", f"{name} parked by breaker; trying next member")
                        continue
                except Exception:
                    pass
            text = ""
            attempts = 0
            last_error = ""
            streamed_text = False
            max_attempts = max(tries + 1, _host().LLM_CONNECT_RETRIES, _host().LLM_MEMBER_RETRIES)
            call_started = time.monotonic()
            if live_log is not None:
                live_log.emit(
                    "llm",
                    "call",
                    f"{name} ({model_spec}) asking model ({len(prompt)} prompt chars, max {max_tokens} tokens)",
                )
            for attempt in range(max_attempts):
                attempts = attempt + 1
                _flush_delta()
                delta_seen["chars"] = 0
                try:
                    use_stream = False
                    if on_delta is not None:
                        try:
                            from modules.loop_ai_bridge import stream_enabled

                            use_stream = stream_enabled()
                        except Exception:
                            use_stream = False
                    from contextlib import nullcontext

                    local_slot = None
                    if str(model_spec).startswith("llamacpp:"):
                        gate = _host()._local_llm_gate()
                        local_slot = gate.acquire() if gate is not None else _host()._LOCAL_LLM_LOCK
                    prompt_text = prompt[: self._prompt_limit()]
                    with (
                        local_slot if local_slot is not None else nullcontext(),
                        affinity_scope(affinity_key),
                    ):
                        if use_stream:
                            from modules.llm_factory import stream_complete as _stream

                            text = str(
                                _stream(
                                    model_spec,
                                    prompt_text,
                                    max_tokens=max_tokens,
                                    on_delta=_forward_delta,
                                )
                                or ""
                            )
                            streamed_text = delta_seen["chars"] > 0
                        else:
                            from modules.llm_factory import complete as _complete

                            try:
                                text = str(
                                    _complete(model_spec, prompt_text, max_tokens=max_tokens, temperature=temperature)
                                    or ""
                                )
                            except TypeError:
                                text = str(_complete(model_spec, prompt_text, max_tokens=max_tokens) or "")
                except Exception as exc:
                    last_error = str(exc)[:200]
                    if attempt + 1 < max_attempts:
                        if live_log is not None:
                            live_log.emit(
                                "llm",
                                "retry",
                                f"{name} attempt {attempts} failed: {last_error}; "
                                f"retrying in {_host().LLM_CONNECT_BACKOFF_SEC}s",
                            )
                        time.sleep(_host().LLM_CONNECT_BACKOFF_SEC)
                        continue
                    self._record(name, False, last_error)
                    if self._health is not None and self._breaker_active():
                        try:
                            self._health.report_failure(name, last_error)
                        except Exception:
                            pass
                    if live_log is not None:
                        live_log.emit("llm", "fail", f"{name}: {last_error}")
                    text = ""
                    break
                if text.strip() and not _host()._llm_error_reply(text):
                    break
                if attempt + 1 < max_attempts:
                    last_error = "empty reply" if not text.strip() else "error reply"
                    if live_log is not None:
                        live_log.emit(
                            "llm",
                            "retry",
                            f"{name} attempt {attempts} {last_error}; retrying in "
                            f"{_host().model_error_backoff(attempts):g}s before failover",
                        )
                    time.sleep(_host().model_error_backoff(attempts))
                    continue
                break
            if not _host()._llm_error_reply(text):
                self._record(name, True, text[:200])
                self._record_raw(name, prompt, text, True, task_id=task_id, model_spec=model_spec)
                if self._health is not None:
                    try:
                        self._health.report_success(name)
                    except Exception:
                        pass
                _flush_delta()
                if live_log is not None:
                    if not streamed_text:
                        live_log.emit("llm", "model", text[:4000])
                    live_log.emit(
                        "llm",
                        "reply",
                        f"{name} replied in {time.monotonic() - call_started:.1f}s "
                        f"({len(text)} chars, attempts={attempts})",
                    )
                self._record_ai_outcome(name, True, live_log)
                try:
                    from modules.loop.tokens import shared_ledger

                    shared_ledger().charge_chars(
                        name, len(prompt or ""), len(text or ""), task_id=task_id, intent_id=intent_id
                    )
                except Exception as exc:
                    _host()._LOG.warning("token ledger charge failed (%s); budget may under-count", exc)
                return text
            reason = "empty reply" if not text.strip() else "error reply"
            if live_log is not None:
                live_log.emit("llm", "fail", f"{name}: {reason} after {attempts} attempt(s)")
            self._record(name, False, f"{reason} x{attempts}: {text[:160]}")
            self._record_raw(name, prompt, text, False, task_id=task_id, model_spec=model_spec)
            if self._health is not None:
                try:
                    self._health.report_failure(name, f"{reason}: {text[:200]}")
                except Exception:
                    pass
            if task_id and _host()._llm_quota_reply(text):
                try:
                    state = _host().TaskStore().advance_llm(task_id)
                    _host().ActivityLog(task_id).emit(
                        "planner",
                        "llm-failover",
                        f"{name}: quota exhausted; chain advances to member "
                        f"{int(state.get('active', 0)) + 1}/{len(state.get('members', []))}",
                    )
                except Exception:
                    pass
            try:
                from modules.loop.llm_router import classify_error, should_failover

                kind = classify_error(text or last_error or "empty reply")
                if kind in ("transient", "hard", "unknown") and not should_failover(kind):
                    if live_log is not None:
                        live_log.emit("llm", "stop", f"{name}: {kind} error, chain rotation stopped")
                    break
            except Exception:
                pass
        _flush_delta()
        self._record_ai_outcome(attempted, False, live_log)
        return ""

    def health(self) -> dict:
        """Return per-member health state for lazy_llm health."""
        out = {}
        for member in self.members():
            name = str(member.get("name", "?"))
            try:
                out[name] = bool(self._health.healthy(name)) if self._health else True
            except Exception:
                out[name] = True
        return out

    def reset_health(self, member: str = "") -> int:
        """Clear the shared breaker for one member or the whole chain.

        Args:
            member: Member name; empty clears every parked member.

        Returns:
            Number of member entries cleared.
        """
        if self._health is None:
            return 0
        try:
            return int(self._health.reset(member))
        except Exception:
            return 0

    def context_budget(self) -> int:
        """Return the prompt context character budget (default 2000)."""
        payload = _host()._load_json(self._path, {"members": []})
        return max(200, min(20000, int(payload.get("context_chars", 2000) or 2000)))

    def record_raw(self) -> bool:
        """Return whether raw prompt/response recording is enabled."""
        payload = _host()._load_json(self._path, {"members": []})
        return bool(payload.get("record_raw", False))

    def set_record_raw(self, enabled: bool) -> bool:
        """Toggle raw prompt/response recording in the pool ledger."""
        payload = _host()._load_json(self._path, {"members": []})
        payload["record_raw"] = bool(enabled)
        _host()._save_json(self._path, payload)
        return bool(payload["record_raw"])

    def raw_entries(self, limit: int = 10) -> list[dict]:
        """Return the most recent raw LLM exchanges."""
        return _host()._read_jsonl(_host()._store_path("llm_raw.jsonl"), max(1, int(limit)))

    def raw_entries_for_task(self, task_id: str, limit: int = RAW_LOG_TASK_LIMIT) -> list[dict]:
        """Return the most recent raw LLM exchanges recorded for one task.

        Replay/debugging aid: the shared raw ledger interleaves every
        concurrent engagement, so a planner decision trail for one task
        is only reconstructible by filtering on ``task_id``. Scans at
        most the last ``RAW_LOG_SCAN_LINES`` ledger lines, oldest-first
        in the returned list.

        Args:
            task_id: Loop task identifier to filter on.
            limit: Maximum matching entries returned.

        Returns:
            Matching entries, oldest first, newest-filtered order.
        """
        matches: list[dict] = []
        for entry in reversed(_host()._read_jsonl(_host()._store_path("llm_raw.jsonl"), _host().RAW_LOG_SCAN_LINES)):
            if str(entry.get("task_id", "")) == str(task_id):
                matches.append(entry)
                if len(matches) >= max(1, int(limit)):
                    break
        matches.reverse()
        return matches

    def _record_raw(
        self, member: str, prompt: str, reply: str, ok: bool, task_id: str = "", model_spec: str = ""
    ) -> None:
        """Append one raw exchange when recording is enabled.

        Args:
            member: LLM pool member name that answered or failed.
            prompt: Prompt text sent to the model.
            reply: Raw reply text, empty on failure.
            ok: Whether the call counted as a usable reply.
            task_id: Loop task identifier, for per-task replay filtering.
            model_spec: Resolved backend model identifier actually called.
        """
        if not self.record_raw():
            return
        entry = {
            "ts": _host()._now(),
            "member": member,
            "model": model_spec,
            "task_id": task_id,
            "ok": bool(ok),
            "prompt": (prompt or "")[:8000],
            "reply": (reply or "")[:8000],
        }
        _host()._append_jsonl(_host()._store_path("llm_raw.jsonl"), [entry])

    def set_context_budget(self, chars: int) -> int:
        """Persist the prompt context character budget.

        Args:
            chars: Budget clamped to 200..20000 characters.

        Returns:
            The stored budget.
        """
        payload = _host()._load_json(self._path, {"members": []})
        payload["context_chars"] = max(200, min(20000, int(chars or 2000)))
        _host()._save_json(self._path, payload)
        return int(payload["context_chars"])
