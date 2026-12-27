"""LLM pool contract extracted from ``modules.lazy_loop``.

``LlmPool`` is the one boundary every loop LLM call goes through: member
rotation, health/backoff registry, local-model gating, raw exchange logging
and the quota/error replies. Configuration constants, shared locks and the
logging handle stay owned by the host module and resolve through
``_ctx()`` at call time, so live payload patches keep working.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
import urllib.request

from modules.loop.vocabulary import LLM_EMPTY_RETRIES, RAW_LOG_TASK_LIMIT
from modules.session_affinity import affinity_scope

_SLOT_LOCK = threading.Lock()
_SLOT_SEMS: dict[str, tuple[int, threading.BoundedSemaphore]] = {}
_SLOT_PROBE_CACHE: dict[str, tuple[float, int]] = {}
_SLOT_PROBE_TTL_SEC = 30.0
_SLOT_PROBE_TIMEOUT_SEC = 0.5


def reset_slot_semaphores() -> None:
    """Clear the process-wide member-slot semaphores and probe cache."""
    with _SLOT_LOCK:
        _SLOT_SEMS.clear()
        _SLOT_PROBE_CACHE.clear()


def _member_backend(member: dict) -> str:
    """Return the normalized backend name for one chain member."""
    return str((member or {}).get("model", "") or "").partition(":")[0].strip().lower()


def prefer_llamacpp(members: list[dict]) -> list[dict]:
    """Stable-sort the local llama.cpp legs ahead of every other backend.

    The operator's local llama.cpp model is the preferred engine whenever it
    is present; health breakers still fail over when it cannot answer.

    Args:
        members: Ordered chain members.

    Returns:
        New list with llama.cpp members first, preserving relative order.
    """
    rows = list(members or [])
    local = [member for member in rows if isinstance(member, dict) and _member_backend(member) == "llamacpp"]
    rest = [member for member in rows if not (isinstance(member, dict) and _member_backend(member) == "llamacpp")]
    return local + rest


def _slot_base_url(member: dict) -> str:
    """Resolve the llama.cpp HTTP base URL for one member."""
    explicit = str(member.get("base_url", "") or "").strip().rstrip("/")
    if explicit:
        return explicit
    try:
        from modules.local_llm_profile import resolve

        profile = resolve()
        host = str(getattr(profile, "host", "") or "").strip().rstrip("/")
        if host:
            return host
    except Exception:
        pass
    return "http://127.0.0.1:8080"


def _http_json(url: str, timeout: float) -> object:
    """Fetch one JSON document from a local llama.cpp endpoint."""
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - local server URL
        return json.loads(response.read(1_000_000).decode("utf-8", "replace"))


def _server_slot_count(member: dict, *, timeout: float = _SLOT_PROBE_TIMEOUT_SEC) -> int:
    """Return the llama.cpp server slot count from ``/props`` or ``/slots``.

    Falls back to ``member['slots']`` or the local profile slot count when the
    server cannot be probed.
    """
    base = _slot_base_url(member)
    now = time.time()
    with _SLOT_LOCK:
        cached = _SLOT_PROBE_CACHE.get(base)
        if cached is not None and now - cached[0] < _SLOT_PROBE_TTL_SEC:
            return cached[1]
    slots = 0
    for path in ("/props", "/slots"):
        try:
            data = _http_json(f"{base}{path}", timeout)
        except Exception:
            continue
        if isinstance(data, list):
            slots = len(data)
        elif isinstance(data, dict):
            for key in ("total_slots", "n_parallel", "parallel_requests"):
                try:
                    if int(data.get(key, 0) or 0) > 0:
                        slots = int(data[key])
                        break
                except (TypeError, ValueError):
                    continue
            if not slots and isinstance(data.get("default_generation_settings"), dict):
                nested = data["default_generation_settings"].get("n_parallel", 0)
                try:
                    if int(nested or 0) > 0:
                        slots = int(nested)
                except (TypeError, ValueError):
                    slots = 0
        if slots > 0:
            break
    if slots <= 0:
        try:
            slots = int(member.get("slots", 0) or 0)
        except (TypeError, ValueError):
            slots = 0
    if slots <= 0:
        try:
            from modules.local_llm_profile import resolve

            slots = max(1, int(resolve().slots or 1))
        except Exception:
            slots = 1
    slots = max(1, min(64, slots))
    with _SLOT_LOCK:
        _SLOT_PROBE_CACHE[base] = (now, slots)
    return slots


def _local_gate_for(member: dict):
    """Return the per-server cross-process gate for a llama.cpp member."""
    try:
        from modules.local_llm_gate import gate_for

        return gate_for(_slot_base_url(member), _server_slot_count(member))
    except Exception:
        gate = _ctx()._local_llm_gate()
        return gate if gate is not None else _ctx()._LOCAL_LLM_LOCK


def _slot_semaphore(member: dict) -> threading.BoundedSemaphore:
    """Return the shared semaphore sized to one server's slot count."""
    key = _slot_base_url(member)
    slots = _server_slot_count(member)
    with _SLOT_LOCK:
        entry = _SLOT_SEMS.get(key)
        if entry is None or entry[0] != slots:
            entry = (slots, threading.BoundedSemaphore(slots))
            _SLOT_SEMS[key] = entry
        return entry[1]

def _ctx():
    """Return the loop composition context for call-time lookups."""
    from modules.loop.context import LoopRuntime

    return LoopRuntime.context()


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
        self._path = _ctx()._store_path("llm_pool.json")
        self._usage = _ctx()._store_path("llm_usage.json")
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
            payload = _ctx()._load_json(self._path, {"members": []})
            members = payload.get("members") or []
            if not members:
                payload["members"] = [dict(spec) for spec in self.DEFAULT_MEMBERS]
                _ctx()._save_json(self._path, payload)
                return
            known = {str(item.get("name", "")) for item in members if isinstance(item, dict)}
            missing = [dict(spec) for spec in self.DEFAULT_MEMBERS if spec["name"] not in known]
            if not missing:
                return
            members.extend(missing)
            members.sort(key=lambda item: -int(item.get("priority", 0)))
            payload["members"] = members
            _ctx()._save_json(self._path, payload)
        except Exception:
            pass

    def members(self) -> list[dict]:
        """Return configured chain in order, seeding defaults on first use."""
        self._seed_defaults()
        rows = list(_ctx()._load_json(self._path, {"members": []}).get("members", []))
        if self._local_only():
            rows = [member for member in rows if LlmPool._is_local_member(member)]
        return prefer_llamacpp(rows)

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
                orchestrator_config.local_llm_config().get("prompt_chars", _ctx().LLM_DEFAULT_PROMPT_CHARS)
                or _ctx().LLM_DEFAULT_PROMPT_CHARS
            )
        except ImportError:
            return _ctx().LLM_DEFAULT_PROMPT_CHARS

    @staticmethod
    def _profile():
        """Return the resolved local model profile or None when unavailable."""
        try:
            from modules.local_llm_profile import resolve

            return resolve()
        except Exception:
            return None

    def _record_metric(
        self,
        *,
        name: str,
        model_spec: str,
        ok: bool,
        started: float,
        queue_ms: float,
        prompt: str,
        reply: str,
        attempts: int,
        fallback: bool,
        task_id: str = "",
        error: str = "",
    ) -> None:
        """Persist one best-effort runtime metric row for a member call."""
        try:
            from modules.loop import model_feedback

            model_feedback.record_call(
                task_id=task_id,
                lane="planner",
                member=name,
                model=model_spec,
                ok=ok,
                prompt=prompt,
                reply=reply,
                attempts=attempts,
                fallback=fallback,
                error=error,
                elapsed_ms=(time.monotonic() - started) * 1000,
            )
        except Exception:
            pass
        try:
            from modules.loop import llm_metrics, prompt_builder

            llm_metrics.record(
                task_id=task_id,
                lane="planner",
                member=name,
                model=model_spec,
                ok=ok,
                elapsed_ms=(time.monotonic() - started) * 1000,
                queue_ms=queue_ms,
                prompt_tokens=prompt_builder.estimate_tokens(prompt),
                output_tokens=prompt_builder.estimate_tokens(reply),
                attempts=attempts,
                fallback=fallback,
                error=error,
            )
        except Exception:
            pass

    def add_member(self, name: str, model: str = "", priority: int = 0) -> dict:
        """Append a chain member backed by llm_factory at call time."""
        payload = _ctx()._load_json(self._path, {"members": []})
        item = {"name": name[:120], "model": (model or name)[:120], "priority": int(priority)}
        payload.setdefault("members", []).append(item)
        payload["members"].sort(key=lambda m: -int(m.get("priority", 0)))
        _ctx()._save_json(self._path, payload)
        return item

    def remove_member(self, name: str) -> bool:
        """Drop a chain member."""
        payload = _ctx()._load_json(self._path, {"members": []})
        before = len(payload.get("members", []))
        payload["members"] = [m for m in payload["members"] if m.get("name") != name]
        if len(payload["members"]) != before:
            _ctx()._save_json(self._path, payload)
            return True
        return False

    def set_priority(self, name: str, priority: int) -> bool:
        """Change one member's failover rank, keeping the rest untouched."""
        payload = _ctx()._load_json(self._path, {"members": []})
        touched = False
        for member in payload.get("members", []):
            if isinstance(member, dict) and member.get("name") == name:
                member["priority"] = int(priority)
                touched = True
        if touched:
            payload["members"].sort(key=lambda m: -int(m.get("priority", 0)))
            _ctx()._save_json(self._path, payload)
        return touched

    def usage(self) -> dict:
        """Return per-member call ledger like llm_usage."""
        return _ctx()._load_json(self._usage, {"calls": []})

    def _record(self, member: str, ok: bool, text: str = "") -> None:
        """Append one ledger row like llmrec capture."""
        payload = self.usage()
        payload.setdefault("calls", []).append({"ts": _ctx()._now(), "member": member, "ok": ok, "text": text[:500]})
        _ctx()._save_json(self._usage, payload)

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
        payload = _ctx()._load_json(self._path, {"members": []})
        tick = int(payload.get("rr", 0) or 0)
        payload["rr"] = tick + 1
        try:
            _ctx()._save_json(self._path, payload)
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
        _ai = _ctx().mediation_telemetry()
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
        _ai = _ctx().mediation_telemetry()
        if _ai is None:
            return
        try:
            reward = 1.0 if ok else 0.0
            _ai.moe_record_outcome(member, "other", reward)
            _ai.rl_update("other", "engage", member, reward, [member])
        except Exception:
            return

    @contextlib.contextmanager
    def slot(self, member: dict, *, timeout: float | None = None):
        """Hold one server LLM slot for the duration of one model call only.

        Sizes a shared semaphore from the llama.cpp server ``/props`` or
        ``/slots`` endpoint (falling back to the member/profile slot count).
        Workers executing tools never hold a slot; only the model call does.

        Args:
            member: Chain member mapping (``model``/``base_url``/``slots``).
            timeout: Maximum seconds to wait for a free slot.

        Raises:
            TimeoutError: No slot became free before the timeout.
        """
        model_spec = str((member or {}).get("model", "") or "")
        if not model_spec.startswith("llamacpp:"):
            yield
            return
        if timeout is None:
            try:
                profile = self._profile()
                timeout = float(getattr(profile, "queue_timeout_sec", 300.0) or 300.0)
            except Exception:
                timeout = 300.0
        sem = _slot_semaphore(dict(member or {}))
        if not sem.acquire(timeout=max(0.0, float(timeout))):
            raise TimeoutError("local LLM server slots busy")
        try:
            yield
        finally:
            sem.release()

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
        priority: int | str | None = None,
        role: str = "",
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
                state = _ctx().TaskStore().llm_state(task_id)
                if state.get("members"):
                    members_state = list(state["members"])
                    exhausted = {str(name) for name in (state.get("exhausted") or [])}
                    ready = [
                        member
                        for member in members_state
                        if str(member.get("name", "")) not in exhausted
                    ] or members_state
                    chain = ready
                    active = int(state.get("active", 0)) % max(1, len(members_state))
                    active_name = str(members_state[active].get("name", ""))
                    for index, member in enumerate(chain):
                        if str(member.get("name", "")) == active_name:
                            active = index
                            break
                    else:
                        active = active % max(1, len(chain))
                    if state.get("rotate") and not role:
                        offset = max(0, int(intent_id or 0))
                        pin = (active + offset) % max(1, len(chain))
                        chain = chain[pin:] + chain[:pin]
                    else:
                        chain = chain[active:] + chain[:active]
            except Exception:
                pass
        chain = self._rotated_chain(chain) if honor_routing else list(chain)
        if role and honor_routing:
            try:
                from modules.loop import swarm, swarm_roles

                if swarm.enabled():
                    ordered = swarm_roles.order_for_role(
                        chain, role, intent_text=str(prompt or "")[:500], task_id=task_id
                    )
                    if ordered:
                        chain = ordered
            except Exception:
                pass
        live_log = None
        if task_id:
            try:
                live_log = _ctx().ActivityLog(task_id)
            except Exception:
                live_log = None
        chain = self._reorder_with_ai(chain, live_log) if honor_routing else list(chain)
        try:
            from modules.llm_failover_policy import filter_chain

            chain = filter_chain(chain)
        except Exception:
            pass
        try:
            from modules import model_trust

            chain = model_trust.filter_members(chain)
            if not chain:
                return ""
        except Exception:
            pass
        chain = prefer_llamacpp(chain)
        attempted = ""
        first_member = str(chain[0].get("name", "")) if chain else ""
        profile = self._profile()
        prompt_limit = self._prompt_limit()
        if profile is not None:
            try:
                prompt_limit = min(prompt_limit, int(profile.input_char_limit()))
            except Exception:
                pass
        prompt_text = prompt[:prompt_limit]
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
            max_attempts = max(tries + 1, _ctx().LLM_CONNECT_RETRIES, _ctx().LLM_MEMBER_RETRIES)
            call_started = time.monotonic()
            member_started = call_started
            if live_log is not None:
                live_log.emit(
                    "llm",
                    "call",
                    f"{name} ({model_spec}) asking model ({len(prompt)} prompt chars, max {max_tokens} tokens)",
                )
            for attempt in range(max_attempts):
                attempts = attempt + 1
                queue_started = time.monotonic()
                attempt_queue_ms = 0.0
                timeout = 300.0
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
                    scheduler_slot = nullcontext()
                    if str(model_spec).startswith("llamacpp:"):
                        from modules.loop.llm_scheduler import shared_scheduler

                        timeout = float(getattr(profile, "queue_timeout_sec", 300.0) or 300.0) if profile else 300.0
                        server_key = _slot_base_url(member)
                        try:
                            scheduler = shared_scheduler(scope=server_key, slots=_server_slot_count(member))
                        except TypeError:
                            scheduler = shared_scheduler()
                        scheduler_slot = scheduler.acquire(priority, timeout=timeout, label=name)
                        gate = _local_gate_for(member)
                        local_slot = gate.acquire(timeout=timeout) if gate is not None else _ctx()._LOCAL_LLM_LOCK
                    member_slot = (
                        self.slot(member, timeout=timeout) if str(model_spec).startswith("llamacpp:") else nullcontext()
                    )
                    with (
                        scheduler_slot,
                        local_slot if local_slot is not None else nullcontext(),
                        affinity_scope(affinity_key),
                        member_slot,
                    ):
                        attempt_queue_ms = (time.monotonic() - queue_started) * 1000.0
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
                    attempt_queue_ms = max(attempt_queue_ms, (time.monotonic() - queue_started) * 1000.0)
                    last_error = str(exc)[:200]
                    if attempt + 1 < max_attempts:
                        if live_log is not None:
                            live_log.emit(
                                "llm",
                                "retry",
                                f"{name} attempt {attempts} failed: {last_error}; "
                                f"retrying in {_ctx().LLM_CONNECT_BACKOFF_SEC}s",
                            )
                        time.sleep(_ctx().LLM_CONNECT_BACKOFF_SEC)
                        continue
                    self._record(name, False, last_error)
                    if self._health is not None and self._breaker_active():
                        try:
                            self._health.report_failure(name, last_error)
                        except Exception:
                            pass
                    if live_log is not None:
                        live_log.emit("llm", "fail", f"{name}: {last_error}")
                    self._record_metric(
                        name=name,
                        model_spec=model_spec,
                        ok=False,
                        started=member_started,
                        queue_ms=attempt_queue_ms,
                        prompt=prompt_text,
                        reply="",
                        attempts=attempts,
                        fallback=bool(first_member and name != first_member),
                        task_id=task_id,
                        error=last_error,
                    )
                    text = ""
                    break
                if text.strip() and not _ctx()._llm_error_reply(text):
                    break
                if attempt + 1 < max_attempts:
                    last_error = "empty reply" if not text.strip() else "error reply"
                    if live_log is not None:
                        live_log.emit(
                            "llm",
                            "retry",
                            f"{name} attempt {attempts} {last_error}; retrying in "
                            f"{_ctx().model_error_backoff(attempts):g}s before failover",
                        )
                    time.sleep(_ctx().model_error_backoff(attempts))
                    continue
                break
            if not _ctx()._llm_error_reply(text):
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
                    _ctx()._LOG.warning("token ledger charge failed (%s); budget may under-count", exc)
                self._record_metric(
                    name=name,
                    model_spec=model_spec,
                    ok=True,
                    started=member_started,
                    queue_ms=attempt_queue_ms,
                    prompt=prompt_text,
                    reply=text,
                    attempts=attempts,
                    fallback=bool(first_member and name != first_member),
                    task_id=task_id,
                )
                return text
            reason = "empty reply" if not text.strip() else "error reply"
            if live_log is not None:
                live_log.emit("llm", "fail", f"{name}: {reason} after {attempts} attempt(s)")
            self._record(name, False, f"{reason} x{attempts}: {text[:160]}")
            self._record_raw(name, prompt, text, False, task_id=task_id, model_spec=model_spec)
            self._record_metric(
                name=name,
                model_spec=model_spec,
                ok=False,
                started=member_started,
                queue_ms=attempt_queue_ms,
                prompt=prompt_text,
                reply=text,
                attempts=attempts,
                fallback=bool(first_member and name != first_member),
                task_id=task_id,
                error=reason,
            )
            if self._health is not None:
                try:
                    self._health.report_failure(name, f"{reason}: {text[:200]}")
                except Exception:
                    pass
            if task_id and _ctx()._llm_quota_reply(text):
                try:
                    state = _ctx().TaskStore().advance_llm(task_id, name)
                    _ctx().ActivityLog(task_id).emit(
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
        payload = _ctx()._load_json(self._path, {"members": []})
        return max(200, min(20000, int(payload.get("context_chars", 2000) or 2000)))

    def record_raw(self) -> bool:
        """Return whether raw prompt/response recording is enabled."""
        payload = _ctx()._load_json(self._path, {"members": []})
        return bool(payload.get("record_raw", False))

    def set_record_raw(self, enabled: bool) -> bool:
        """Toggle raw prompt/response recording in the pool ledger."""
        payload = _ctx()._load_json(self._path, {"members": []})
        payload["record_raw"] = bool(enabled)
        _ctx()._save_json(self._path, payload)
        return bool(payload["record_raw"])

    def raw_entries(self, limit: int = 10) -> list[dict]:
        """Return the most recent raw LLM exchanges."""
        return _ctx()._read_jsonl(_ctx()._store_path("llm_raw.jsonl"), max(1, int(limit)))

    def raw_records(
        self,
        limit: int = 100,
        *,
        task_id: str = "",
        model: str = "",
        member: str = "",
        query: str = "",
    ) -> list[dict]:
        """Return newest-first raw LLM records with bounded filters."""
        source = _ctx()._read_jsonl(_ctx()._store_path("llm_raw.jsonl"), _ctx().RAW_LOG_SCAN_LINES)
        wanted_task = str(task_id or "").strip()
        wanted_model = str(model or "").strip().lower()
        wanted_member = str(member or "").strip().lower()
        needle = str(query or "").strip().lower()
        out: list[dict] = []
        for entry in reversed(source):
            if not isinstance(entry, dict):
                continue
            if wanted_task and str(entry.get("task_id", "")) != wanted_task:
                continue
            if wanted_model and wanted_model not in str(entry.get("model", "")).lower():
                continue
            if wanted_member and wanted_member != str(entry.get("member", "")).lower():
                continue
            if needle and needle not in json.dumps(entry, ensure_ascii=False).lower():
                continue
            item = dict(entry)
            item["prompt_chars"] = len(str(item.get("prompt", "") or ""))
            item["reply_chars"] = len(str(item.get("reply", "") or ""))
            out.append(item)
            if len(out) >= max(1, min(500, int(limit or 100))):
                break
        return out

    def delete_raw_records(self, task_id: str = "") -> int:
        """Delete raw LLM records for one task, or all records when task_id is empty."""
        path = _ctx()._store_path("llm_raw.jsonl")
        entries = _ctx()._read_jsonl(path, _ctx().RAW_LOG_SCAN_LINES)
        wanted = str(task_id or "").strip()
        if wanted:
            kept = [entry for entry in entries if str(entry.get("task_id", "")) != wanted]
            removed = len(entries) - len(kept)
        else:
            kept = []
            removed = len(entries)
        if not removed:
            return 0
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(
                "\n".join(json.dumps(entry, ensure_ascii=False) for entry in kept) + ("\n" if kept else ""),
                encoding="utf-8",
            )
            try:
                tmp.chmod(0o600)
            except OSError:
                pass
            tmp.replace(path)
        except OSError:
            return 0
        return removed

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
        for entry in reversed(_ctx()._read_jsonl(_ctx()._store_path("llm_raw.jsonl"), _ctx().RAW_LOG_SCAN_LINES)):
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
        if task_id:
            try:
                import hashlib as _hashlib

                from modules.loop_audit import LoopAudit as _LoopAudit

                _LoopAudit(task_id).model_call(
                    model=model_spec or member,
                    prompt_digest=_hashlib.sha256(str(prompt or "").encode("utf-8", errors="replace")).hexdigest()[:64],
                    reply_digest=_hashlib.sha256(str(reply or "").encode("utf-8", errors="replace")).hexdigest()[:64],
                    ok=bool(ok),
                    source="llm_pool",
                )
            except Exception as exc:
                import logging as _logging

                _logging.getLogger("lazyown.llm_pool").debug("audit model call failed: %s", exc)
        if not self.record_raw():
            return
        try:
            from core.credential_source import redact_known_text

            sessions_dir = None
            try:
                from modules import lazy_loop

                sessions_dir = lazy_loop.SESSIONS_DIR
            except Exception:
                sessions_dir = None
            safe_prompt = redact_known_text(prompt, sessions_dir=sessions_dir)
            safe_reply = redact_known_text(reply, sessions_dir=sessions_dir)
        except Exception:
            safe_prompt = prompt or ""
            safe_reply = reply or ""
        entry = {
            "ts": _ctx()._now(),
            "member": member,
            "model": model_spec,
            "task_id": task_id,
            "ok": bool(ok),
            "prompt": safe_prompt[:8000],
            "reply": safe_reply[:8000],
        }
        _ctx()._append_jsonl(_ctx()._store_path("llm_raw.jsonl"), [entry])

    def set_context_budget(self, chars: int) -> int:
        """Persist the prompt context character budget.

        Args:
            chars: Budget clamped to 200..20000 characters.

        Returns:
            The stored budget.
        """
        payload = _ctx()._load_json(self._path, {"members": []})
        payload["context_chars"] = max(200, min(20000, int(chars or 2000)))
        _ctx()._save_json(self._path, payload)
        return int(payload["context_chars"])
