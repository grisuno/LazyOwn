"""Provider session affinity: one stable id per logical LLM session.

Providers keep a prompt cache keyed by a session identifier. Sending the
same id for the same logical conversation (task lane, worker intent)
keeps that cache warm across turns, and rotating the id is the recovery
path after a poisoned cache. Configuration lives in the orchestrator
``affinity`` section; the scope is a context variable so every backend
call made inside it reads the same values without signature changes.

Header names are operator input, so they are validated against HTTP
field-name rules and a denylist of headers an affinity id must never
replace (auth, cookies, framing).
"""

from __future__ import annotations

import contextvars
import re
import threading
import time
import uuid

AFFINITY_MODES = ("off", "auto", "custom")
PROMPT_CACHE_KEY_MODES = ("off", "auto", "session")
DEFAULT_HEADER = "x-session-affinity"
FORBIDDEN_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "host",
        "cookie",
        "content-type",
        "content-length",
        "transfer-encoding",
        "connection",
    }
)
MAX_BINDINGS = 4096
IDLE_TTL_SEC = 24 * 3600.0
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")

_CURRENT: contextvars.ContextVar[dict | None] = contextvars.ContextVar("affinity_scope", default=None)


def validate_header(name: str) -> str:
    """Return a validated affinity header name.

    Args:
        name: Header field name.

    Returns:
        The stripped header name.

    Raises:
        ValueError: When the name is empty, not a valid HTTP field name,
            or one affinity must never replace.
    """
    header = str(name or "").strip()
    if not header or not _HEADER_NAME.match(header):
        raise ValueError(f"invalid session header name: {name!r}")
    if header.lower() in FORBIDDEN_HEADERS:
        raise ValueError(f"session header cannot replace {header}")
    return header


class AffinityRouter:
    """Bounded, idle-expiring map from logical session keys to ids.

    A cold key uses the logical key itself as its id, so bindings
    established before rotation keep working; only rotated ids occupy
    the bounded map.
    """

    def __init__(self, max_bindings: int = MAX_BINDINGS, idle_ttl_sec: float = IDLE_TTL_SEC, clock=time.time) -> None:
        """Bind capacity and clock.

        Args:
            max_bindings: Maximum rotated ids kept.
            idle_ttl_sec: Idle time after which a binding expires.
            clock: Injectable time source for tests.
        """
        self.max_bindings = max(1, int(max_bindings))
        self.idle_ttl_sec = max(0.0, float(idle_ttl_sec))
        self._clock = clock
        self._lock = threading.Lock()
        self._routes: dict[str, tuple[str, float]] = {}

    def session_id(self, key: str) -> str:
        """Return the stable session id for one logical key.

        Args:
            key: Logical session key (task and lane).

        Returns:
            The current id, refreshing its idle expiry.
        """
        logical = str(key or "session")
        now = self._clock()
        with self._lock:
            bound = self._routes.get(logical)
            if bound is not None and now < bound[1]:
                self._routes[logical] = (bound[0], now + self.idle_ttl_sec)
                return bound[0]
            self._routes.pop(logical, None)
            return logical

    def rotate(self, key: str, previous: str = "") -> str:
        """Bind a fresh id for one logical key.

        Args:
            key: Logical session key.
            previous: Id the caller saw fail; a newer binding is kept.

        Returns:
            The fresh session id.
        """
        logical = str(key or "session")
        now = self._clock()
        with self._lock:
            bound = self._routes.get(logical)
            if bound is not None and bound[0] != previous and now < bound[1]:
                return bound[0]
            while len(self._routes) >= self.max_bindings:
                oldest = min(self._routes, key=lambda name: self._routes[name][1])
                del self._routes[oldest]
            fresh = f"{logical}-{uuid.uuid4().hex[:12]}"
            self._routes[logical] = (fresh, now + self.idle_ttl_sec)
            return fresh

    def bindings(self) -> int:
        """Return the number of live rotated bindings."""
        return len(self._routes)


_ROUTER = AffinityRouter()


def shared_router() -> AffinityRouter:
    """Return the process-wide affinity router."""
    return _ROUTER


def _resolve(key: str) -> dict:
    """Resolve the scope state for one key from the orchestrator config."""
    try:
        from modules import orchestrator_config as oc

        settings = oc.affinity_config()
    except Exception:
        settings = {}
    if not settings.get("enabled"):
        return {}
    mode = str(settings.get("header_mode", "off") or "off").lower()
    headers: dict[str, str] = {}
    if mode != "off":
        header = DEFAULT_HEADER if mode == "auto" else str(settings.get("header", "") or "")
        try:
            header = validate_header(header)
        except ValueError:
            header = ""
        if header:
            headers[header] = _ROUTER.session_id(key)
    cache_mode = str(settings.get("prompt_cache_key", "off") or "off").lower()
    cache_key = _ROUTER.session_id(key) if cache_mode == "session" else ""
    if not headers and not cache_key:
        return {}
    return {"key": key, "headers": headers, "cache_key": cache_key}


class affinity_scope:
    """Context manager binding the affinity state of one logical session."""

    def __init__(self, key: str) -> None:
        """Resolve the scope eagerly so config errors never leak into a call.

        Args:
            key: Logical session key (task and lane); empty disables it.
        """
        self._state = _resolve(key) if str(key or "").strip() else {}
        self._token = None

    def __enter__(self) -> dict:
        """Install the scope for the duration of the block."""
        self._token = _CURRENT.set(self._state)
        return self._state

    def __exit__(self, *_exc) -> None:
        """Restore the previous scope."""
        if self._token is not None:
            _CURRENT.reset(self._token)


def preview(key: str = "preview") -> dict:
    """Return the resolved affinity policy for one sample logical key.

    Args:
        key: Sample logical session key.

    Returns:
        Mapping with the enabled flag, header mode, effective header or
        validation error, cache-key mode, sample session id and the
        request kwargs a backend call would send.
    """
    try:
        from modules import orchestrator_config as oc

        settings = oc.affinity_config()
    except Exception:
        settings = {}
    header = ""
    error = ""
    if settings.get("enabled") and str(settings.get("header_mode", "off")).lower() != "off":
        candidate = (
            DEFAULT_HEADER
            if str(settings.get("header_mode", "off")).lower() == "auto"
            else str(settings.get("header", "") or "")
        )
        try:
            header = validate_header(candidate)
        except ValueError as exc:
            error = str(exc)
    state = _resolve(key)
    return {
        "enabled": bool(settings.get("enabled")),
        "header_mode": str(settings.get("header_mode", "off")),
        "header": header,
        "header_error": error,
        "prompt_cache_key": str(settings.get("prompt_cache_key", "off")),
        "recovery_mode": str(settings.get("recovery_mode", "off")),
        "sample_key": str(key),
        "sample_session_id": _ROUTER.session_id(key) if state else "",
        "request_kwargs": {name: value for name, value in state.items() if name in ("headers", "cache_key")},
    }


def affinity_headers() -> dict:
    """Return the active affinity headers ({} outside a scope or when off).

    Returns:
        Header mapping for raw HTTP calls.
    """
    state = _CURRENT.get()
    if not state:
        return {}
    return dict(state.get("headers") or {})


def affinity_kwargs() -> dict:
    """Return SDK request kwargs for the active scope ({} when off).

    Returns:
        Mapping with ``extra_headers`` and/or ``extra_body`` when set.
    """
    state = _CURRENT.get()
    if not state:
        return {}
    kwargs: dict = {}
    if state.get("headers"):
        kwargs["extra_headers"] = dict(state["headers"])
    if state.get("cache_key"):
        kwargs["extra_body"] = {"prompt_cache_key": state["cache_key"]}
    return kwargs
