"""Per-host request pacing for target-directed loop traffic.

A token bucket caps requests per second per host, an in-flight counter stops
parallel bursts, and 429/503 responses open a bounded backoff window. Short
GET/HEAD responses can be cached for a few seconds so two workers asking the
same question do not double the target's load. This is best-effort pacing, not
a security boundary.
"""

from __future__ import annotations

import hashlib
import threading
import time

DEFAULT_RPS = 2.0
DEFAULT_BURST = 4
DEFAULT_MAX_IN_FLIGHT = 1
DEFAULT_CACHE_TTL_SEC = 30.0
MAX_CACHE_BODY = 256 * 1024
MAX_CACHE_ENTRIES = 128
MAX_BACKOFF_SEC = 60.0
MAX_WAIT_SEC = 120.0
_SENSITIVE_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization", "x-api-key"})


class _HostState:
    """Token bucket and in-flight state for one host."""

    __slots__ = ("tokens", "updated", "in_flight", "blocked_until", "failures")

    def __init__(self, burst: int, now: float):
        self.tokens = float(burst)
        self.updated = now
        self.in_flight = 0
        self.blocked_until = 0.0
        self.failures = 0


class NoiseGovernor:
    """Per-host token bucket, in-flight cap, backoff and short GET cache."""

    def __init__(
        self,
        rps: float = DEFAULT_RPS,
        burst: int = DEFAULT_BURST,
        max_in_flight: int = DEFAULT_MAX_IN_FLIGHT,
        cache_ttl_sec: float = DEFAULT_CACHE_TTL_SEC,
        enabled: bool = True,
    ) -> None:
        """Configure the governor.

        Args:
            rps: Sustained requests per second per host.
            burst: Bucket capacity.
            max_in_flight: Concurrent requests per host.
            cache_ttl_sec: Short GET/HEAD cache lifetime.
            enabled: Master switch.
        """
        self.rps = max(0.1, float(rps or DEFAULT_RPS))
        self.burst = max(1, int(burst or DEFAULT_BURST))
        self.max_in_flight = max(1, int(max_in_flight or DEFAULT_MAX_IN_FLIGHT))
        self.cache_ttl_sec = max(0.0, float(cache_ttl_sec or 0.0))
        self.enabled = bool(enabled)
        self._lock = threading.Lock()
        self._hosts: dict[str, _HostState] = {}
        self._cache: dict[tuple, dict] = {}

    @classmethod
    def from_config(cls) -> NoiseGovernor:
        """Build from the ``loop_intel.noise_governor`` configuration."""
        try:
            from modules import orchestrator_config

            cfg = orchestrator_config.loop_intel_config("noise_governor")
        except Exception:
            cfg = {}
        return cls(
            rps=float(cfg.get("rps", DEFAULT_RPS) or DEFAULT_RPS),
            burst=int(cfg.get("burst", DEFAULT_BURST) or DEFAULT_BURST),
            max_in_flight=int(cfg.get("max_in_flight", DEFAULT_MAX_IN_FLIGHT) or DEFAULT_MAX_IN_FLIGHT),
            cache_ttl_sec=float(cfg.get("cache_ttl_sec", DEFAULT_CACHE_TTL_SEC) or DEFAULT_CACHE_TTL_SEC),
            enabled=bool(cfg.get("enabled", False)),
        )

    def _state(self, host: str, now: float) -> _HostState:
        """Return or create one host state."""
        state = self._hosts.get(host)
        if state is None:
            state = _HostState(self.burst, now)
            self._hosts[host] = state
        return state

    def wait(self, host: str, max_wait: float = MAX_WAIT_SEC) -> bool:
        """Block until one request slot for the host is available.

        Args:
            host: Target host key.
            max_wait: Upper bound on the total wait.

        Returns:
            True when a slot was taken (the caller must call :meth:`release`),
            False when the bound expired.
        """
        if not self.enabled:
            return False
        deadline = time.monotonic() + max(0.0, float(max_wait))
        key = str(host or "")
        while True:
            now = time.monotonic()
            with self._lock:
                state = self._state(key, now)
                elapsed = max(0.0, now - state.updated)
                state.tokens = min(float(self.burst), state.tokens + elapsed * self.rps)
                state.updated = now
                blocked = max(0.0, state.blocked_until - now)
                if blocked <= 0 and state.tokens >= 1.0 and state.in_flight < self.max_in_flight:
                    state.tokens -= 1.0
                    state.in_flight += 1
                    return True
                delay = blocked if blocked > 0 else max((1.0 - state.tokens) / self.rps, 0.05)
                if state.in_flight >= self.max_in_flight:
                    delay = max(delay, 0.1)
            if time.monotonic() + delay > deadline:
                return False
            time.sleep(delay)

    def release(self, host: str, status: int = 0) -> None:
        """Release one slot and open a backoff window on 429/503.

        Args:
            host: Target host key.
            status: Upstream HTTP status, 0 for transport errors.
        """
        if not self.enabled:
            return
        now = time.monotonic()
        with self._lock:
            state = self._state(str(host or ""), now)
            state.in_flight = max(0, state.in_flight - 1)
            if int(status or 0) in (429, 503):
                state.failures = min(8, state.failures + 1)
                state.blocked_until = now + min(MAX_BACKOFF_SEC, 2.0**state.failures)
                state.tokens = 0.0
            elif int(status or 0) < 400:
                state.failures = 0

    @staticmethod
    def _header_digest(headers) -> str:
        """Return a stable digest of request headers for the cache key."""
        if not headers:
            return ""
        items = headers.items() if hasattr(headers, "items") else headers
        canonical = "\n".join(f"{str(key).lower()}:{value}" for key, value in sorted(items))
        return hashlib.sha256(canonical.encode("utf-8", "replace")).hexdigest()[:16]

    @classmethod
    def _cache_key(cls, method: str, url: str, headers) -> tuple:
        """Return the cache key for one request identity."""
        return (str(method).upper(), str(url), cls._header_digest(headers))

    @staticmethod
    def _cache_allowed(headers) -> bool:
        """Return whether a request carries no credential-bearing header."""
        if not headers:
            return True
        keys = headers.keys() if hasattr(headers, "keys") else [str(key) for key, _value in headers]
        return not any(str(key).lower() in _SENSITIVE_HEADERS for key in keys)

    def cached(self, method: str, url: str, headers=None) -> dict | None:
        """Return a cached GET/HEAD response when fresh.

        Args:
            method: HTTP method.
            url: Absolute request URL.
            headers: Request headers; credential-bearing requests bypass the
                cache so one identity's response never reaches another.

        Returns:
            Cached ``{"status", "reason", "headers", "body"}`` or ``None``.
        """
        if not self.enabled or str(method).upper() not in ("GET", "HEAD"):
            return None
        if not self._cache_allowed(headers):
            return None
        key = self._cache_key(method, url, headers)
        with self._lock:
            entry = self._cache.get(key)
            if entry is None or entry["expires"] < time.monotonic():
                self._cache.pop(key, None)
                return None
            return {key: value for key, value in entry.items() if key != "expires"}

    def store(
        self, method: str, url: str, status: int, reason: str, headers, body: bytes, request_headers=None
    ) -> None:
        """Cache one successful GET/HEAD response.

        Args:
            method: HTTP method.
            url: Absolute request URL.
            status: Response status.
            reason: Response reason.
            headers: Response headers.
            body: Response body; large bodies are not cached.
            request_headers: Request headers; credential-bearing requests are
                never cached.
        """
        if not self.enabled or self.cache_ttl_sec <= 0:
            return
        if not self._cache_allowed(request_headers):
            return
        if str(method).upper() not in ("GET", "HEAD") or int(status or 0) != 200:
            return
        if body is None or len(body) > MAX_CACHE_BODY:
            return
        key = self._cache_key(method, url, request_headers)
        with self._lock:
            if len(self._cache) >= MAX_CACHE_ENTRIES:
                oldest = min(self._cache, key=lambda item: self._cache[item]["expires"])
                self._cache.pop(oldest, None)
            self._cache[key] = {
                "status": int(status),
                "reason": str(reason or ""),
                "headers": list(headers or []),
                "body": bytes(body or b""),
                "expires": time.monotonic() + self.cache_ttl_sec,
            }


_shared: NoiseGovernor | None = None
_shared_lock = threading.Lock()


def shared_governor() -> NoiseGovernor:
    """Return the process-wide governor built from configuration."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = NoiseGovernor.from_config()
        return _shared


def reset_shared() -> None:
    """Drop the process-wide governor (tests and config reloads)."""
    global _shared
    with _shared_lock:
        _shared = None


def render_profile(rps: float = DEFAULT_RPS, max_in_flight: int = DEFAULT_MAX_IN_FLIGHT) -> str:
    """Render low-and-slow scanner guidance for one pacing profile.

    Args:
        rps: Sustained requests per second per host.
        max_in_flight: Concurrent requests per host.

    Returns:
        A code-owned prompt block, or an empty string for a non-positive rate.
    """
    rate = float(rps or 0.0)
    if rate <= 0:
        return ""
    rps_int = max(int(rate + 0.5), 1)
    concurrency = max(1, int(max_in_flight or 1))
    delay_ms = int(1000 / rps_int)
    delay_sec = f"{1 / rps_int:g}"
    in_flight = "1 request" if concurrency == 1 else f"{concurrency} requests"
    timing = "-T2" if rps_int <= 2 else "-T3" if rps_int <= 5 else "-T4"
    retries = "1" if rps_int > 5 else "2"
    return "\n".join(
        [
            f"[Noise profile: {rps_int} req/s, {in_flight}. Operator setting, not a target fact.]",
            "Scan at a reduced rate. When you run one of these scanners, use the flags exactly:",
            f"- nmap: {timing} --max-rate {rps_int} --max-retries {retries}",
            f"- nuclei: -rate-limit {rps_int} -c {concurrency}",
            f"- httpx: -rl {rps_int} -t {concurrency}",
            f"- katana: -rl {rps_int} -c {concurrency}",
            f"- ffuf: -rate {rps_int} -t {concurrency}",
            f"- dalfox scan: --rate-limit {rps_int} --workers {concurrency}",
            f"- sqlmap: --delay={delay_sec} --threads=1",
            f"For any other tool, stay at or below {rps_int} requests per second per host, "
            f"at most {in_flight} in flight, and at least {delay_ms} ms between requests, "
            "using the tool's own rate or delay flag. Keep bbot within the same limits with "
            "its own rate settings, and do not enable active modules the program policy does not allow.",
            "Prefer passive and read-only checks; test one host at a time; do not run two scanners "
            "against the same host in parallel; on 429 or 503 stop and back off; never raise the "
            "rate to meet a deadline.",
            "LazyOwn paces proxied traffic with this profile through the recorder proxy. Raw "
            "scanners such as nmap and commands that bypass the proxy are not paced. These flags "
            "remain the brake: do not rely on the proxy.",
        ]
    )


def prompt_block() -> str:
    """Return the guidance block for the configured governor, or empty."""
    try:
        from modules import orchestrator_config

        cfg = orchestrator_config.loop_intel_config("noise_governor")
    except Exception:
        return ""
    if not cfg.get("enabled", False):
        return ""
    try:
        rps = float(cfg.get("rps", DEFAULT_RPS))
    except (TypeError, ValueError):
        rps = DEFAULT_RPS
    if rps <= 0:
        return ""
    try:
        in_flight = int(cfg.get("max_in_flight", DEFAULT_MAX_IN_FLIGHT))
    except (TypeError, ValueError):
        in_flight = DEFAULT_MAX_IN_FLIGHT
    return render_profile(rps, in_flight)
