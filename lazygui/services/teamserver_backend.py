"""Teamserver backend with Socket.IO real-time and full HTTP API coverage.

Connects to ``lazyc2.py`` via HTTP REST + Socket.IO WebSocket. The backend
provides bidirectional terminal access, beacon command/result flow, graph
topology streaming, dashboard aggregation, listener management and campaign
tracking. Fault-tolerant with automatic reconnection and graceful degradation.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject

from lazygui.config.constants import AppConstants
from lazygui.services.backend import Backend, BackendDescriptor, BackendStatus
from lazygui.services.models import (
    BeaconResult,
    CampaignSummary,
    DashboardPayload,
    EventLevel,
    EventRecord,
    GraphEdge,
    GraphNode,
    Listener,
    LoopIntel,
    LoopOverview,
    LoopSkill,
    LoopTask,
    Operator,
    Session,
    TimelineEvent,
    Topology,
)

_logger = logging.getLogger(__name__)

_FAILURE_SIGNATURES_POLL: str = "poll"
_FAILURE_SIGNATURES_KILLCHAIN: str = "killchain"
_FAILURE_SIGNATURES_SOCKETIO: str = "socketio"
_FAILURE_SIGNATURES_LOGIN: str = "login"
_REAUTH_COOLDOWN_SECONDS: float = 5.0
_SIO_MAX_BACKOFF_SECONDS: float = 30.0


@dataclass(frozen=True, slots=True)
class TeamserverCredentials:
    """Connection parameters for :class:`TeamserverBackend`."""

    base_url: str
    username: str
    password: str
    verify_tls: bool = False


class TeamserverBackend(Backend):
    """Real-time backend communicating with ``lazyc2.py`` over HTTP + Socket.IO."""

    def __init__(
        self,
        constants: AppConstants,
        credentials: TeamserverCredentials,
        parent: QObject | None = None,
    ) -> None:
        """Store ``credentials`` and prepare polling timers and Socket.IO client."""
        descriptor = BackendDescriptor(
            identifier=constants.backend.teamserver_id,
            display_name="Teamserver",
            summary=f"HTTP + Socket.IO to {credentials.base_url}",
        )
        super().__init__(descriptor=descriptor, parent=parent)
        self._constants = constants
        self._credentials = credentials
        self._http = self._build_http_session()
        self._sio_client: Any = None
        self._sio_thread: threading.Thread | None = None
        self._api_token: str = ""
        self._poll_thread: threading.Thread | None = None
        self._poll_stop: threading.Event | None = None
        self._poll_interval_s: float = constants.timing.teamserver_poll_interval_ms / 1000.0
        self._last_results_state: dict[str, Any] = {}
        self._sessions: tuple[Session, ...] = ()
        self._listeners: tuple[Listener, ...] = ()
        self._topology: Topology = Topology.empty()
        self._campaigns: tuple[CampaignSummary, ...] = ()
        self._campaign_overview: dict[str, Any] = {}
        self._loop_tasks: tuple[LoopTask, ...] = ()
        self._loop_overview: LoopOverview = LoopOverview()
        self._loop_skills: tuple[LoopSkill, ...] = ()
        self._loop_config: dict[str, Any] = {}
        self._loop_signals: list[dict[str, Any]] = []
        self._loop_intel: LoopIntel = LoopIntel()
        self._timeline: tuple[TimelineEvent, ...] = ()
        self._last_payload: dict[str, Any] = {}
        self._busy_lock = threading.Lock()
        self._consecutive_failures: int = 0
        self._failure_log_state: dict[str, float] = {}
        self._reauth_lock = threading.Lock()
        self._last_reauth: float = 0.0
        self._sio_stop = threading.Event()

    def start(self) -> None:
        """Begin background polling and establish the Socket.IO connection.

        Every HTTP call runs on the poller thread, never on the Qt main
        thread: a slow or unreachable C2 must not freeze the operator UI.
        The poller authenticates first (Flask session + optional token),
        then keeps the shared state fresh and emits the usual Qt signals.
        """
        if self._poll_thread is not None:
            return
        self._set_status(BackendStatus.CONNECTING)
        self._poll_stop = threading.Event()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True, name="teamserver-poll")
        self._poll_thread.start()
        self._start_socketio()

    def stop(self) -> None:
        """Tear down the poller and the Socket.IO connection."""
        if self._poll_stop is not None:
            self._poll_stop.set()
        if self._poll_thread is not None:
            self._poll_thread.join(timeout=1.0)
            self._poll_thread = None
        self._stop_socketio()
        self._sessions = ()
        self._listeners = ()
        self._topology = Topology.empty()
        self._campaigns = ()
        self._set_status(BackendStatus.DISCONNECTED)

    def send_command(self, command: str, target_session: str | None = None) -> None:
        """Submit ``command`` via Socket.IO PTY (global) or ``/issue_command`` (beacon).

        Global commands go through Socket.IO ``/pty`` to reach the PTY
        directly and bypass CSRF. Beacon commands POST to ``/issue_command``
        which the implant polls.
        """
        if target_session is None:
            self._send_command_via_pty(command)
        else:
            self._post_session_command(command=command, client_id=target_session)

    def refresh(self) -> None:
        """Pull consolidated state JSON and emit derived signals."""
        try:
            payload = self._http_get_json(self._constants.network.api_data_path)
        except Exception as exc:
            status_code = getattr(exc, "response", None)
            status_text = f"HTTP {status_code.status_code}" if status_code is not None else str(exc)
            self._register_poll_failure(
                signature=_FAILURE_SIGNATURES_POLL,
                message=f"Teamserver poll failed: {status_text}",
            )
            return
        self._register_poll_success()
        self._last_payload = payload if isinstance(payload, Mapping) else {}
        self._update_from_payload(self._last_payload)
        self._build_topology_from_payload(self._last_payload)
        self._set_status(BackendStatus.CONNECTED)

    def _register_poll_failure(self, signature: str, message: str) -> None:
        """Record a poll failure with exponential backoff and log throttling.

        Args:
            signature: Deduplication key for the failure source.
            message: Human-readable failure description.
        """
        self._consecutive_failures += 1
        self._log_throttled(signature, message)
        if self._consecutive_failures >= self._constants.timing.error_status_threshold:
            self._set_status(BackendStatus.ERROR)
        else:
            self._set_status(BackendStatus.DEGRADED)
        self._apply_poll_backoff()

    def _register_poll_success(self) -> None:
        """Reset failure tracking and restore normal polling intervals."""
        if self._consecutive_failures > 0:
            self._emit_event(EventLevel.INFO, "Teamserver reachable again")
        self._consecutive_failures = 0
        self._restore_poll_interval()
        self._set_status(BackendStatus.CONNECTED)

    def _log_throttled(self, signature: str, message: str) -> None:
        """Emit a warning once per signature window, demoting repeats to debug.

        Args:
            signature: Deduplication key for the failure source.
            message: Human-readable failure description.
        """
        now = time.monotonic()
        window = self._constants.timing.failure_repeat_log_interval_s
        last_seen = self._failure_log_state.get(signature, 0.0)
        repeated = (now - last_seen) < window
        self._failure_log_state[signature] = now
        if repeated:
            _logger.debug("%s", message)
            self._emit_event(EventLevel.DEBUG, message)
            return
        _logger.warning("%s", message)
        self._emit_event(EventLevel.WARNING, message)

    def _apply_poll_backoff(self) -> None:
        """Double the poll cadence for every consecutive failure, capped."""
        if self._consecutive_failures <= 0:
            return
        base_ms = self._constants.timing.teamserver_poll_interval_ms
        self._poll_interval_s = (
            min(base_ms * (2**self._consecutive_failures), self._constants.timing.poll_backoff_max_ms) / 1000.0
        )

    def _restore_poll_interval(self) -> None:
        """Restore the configured base polling interval."""
        self._poll_interval_s = self._constants.timing.teamserver_poll_interval_ms / 1000.0

    def resize_terminal(self, columns: int, rows: int) -> None:
        """Forward resize to Socket.IO PTY namespace when connected."""
        if self._sio_client is not None:
            try:
                self._sio_client.emit(
                    self._constants.network.socketio_event_resize,
                    {"cols": columns, "rows": rows},
                    namespace=self._constants.network.socketio_namespace_pty,
                )
            except Exception:
                pass

    def feed_terminal_input(self, data: str) -> None:
        """Feed keystrokes to the PTY via Socket.IO, falling back to HTTP commands.

        Socket.IO ``/pty`` namespace sends raw input directly to the PTY
        and bypasses CSRF checks, so it is preferred when available.
        """
        if self._sio_client is not None:
            try:
                self._sio_client.emit(
                    self._constants.network.socketio_event_pty_input,
                    {"input": data},
                    namespace=self._constants.network.socketio_namespace_pty,
                )
                return
            except Exception:
                pass
        self._dispatch_terminal_lines(data)

    def known_sessions(self) -> Sequence[Session]:
        """Most recent snapshot delivered by the last poll."""
        return self._sessions

    def known_listeners(self) -> Sequence[Listener]:
        """Most recent snapshot delivered by the last poll."""
        return self._listeners

    def known_topology(self) -> Topology:
        """Most recent graph topology snapshot."""
        return self._topology

    def known_campaigns(self) -> Sequence[CampaignSummary]:
        """Most recent campaign snapshot."""
        return self._campaigns

    def request_beacon_results(self, client_id: str) -> None:
        """Fetch stored command results for a specific beacon."""
        try:
            payload = self._http_get_json(self._constants.network.get_results_path)
            if isinstance(payload, Mapping) and client_id in payload:
                result_data = payload[client_id]
                if isinstance(result_data, Mapping):
                    self.beacon_result.emit(
                        BeaconResult(
                            client_id=str(client_id),
                            output=str(result_data.get("output", "")),
                            command=str(result_data.get("command", "")),
                            operating_system=str(result_data.get("client", "")),
                            hostname=str(result_data.get("hostname", "")),
                            user=str(result_data.get("user", "")),
                            ips=str(result_data.get("ips", "")),
                            pid=str(result_data.get("pid", "")),
                            discovered_ips=str(result_data.get("discovered_ips", "")),
                            result_portscan=str(result_data.get("result_portscan", "")),
                            result_pwd=str(result_data.get("result_pwd", "")),
                        )
                    )
        except Exception as exc:
            self._emit_event(EventLevel.WARNING, f"Results fetch failed for {client_id}: {exc}")

    def request_world_model(self) -> dict:
        """Fetch the unified kill-chain snapshot from the teamserver REST API.

        Overrides the base local-file implementation so the remote state is
        the single source of truth for the GUI kill-chain panel.
        """
        try:
            payload = self._http_get_json(self._constants.network.api_killchain_path)
            if isinstance(payload, Mapping):
                return payload
        except Exception as exc:
            self._log_throttled(
                _FAILURE_SIGNATURES_KILLCHAIN,
                f"killchain fetch failed: {exc}",
            )
        return {}

    def request_beacon_history(self, client_id: str) -> list[dict]:
        """Fetch the persistent ordered command/result history for a beacon.

        Args:
            client_id: The beacon id whose history is requested.

        Returns:
            A list of record dicts (oldest first), or [] on failure.
        """
        safe_id = "".join(c for c in str(client_id) if c.isalnum() or c in "-_")
        try:
            payload = self._http_get_json(f"{self._constants.network.api_beacon_results_path}/{safe_id}")
            records = payload.get("records", []) if isinstance(payload, Mapping) else []
            return [r for r in records if isinstance(r, Mapping)]
        except Exception as exc:
            self._emit_event(EventLevel.WARNING, f"History fetch failed for {client_id}: {exc}")
            return []

    def _poll_beacon_results(self) -> None:
        """Periodically poll ``/get_results`` and emit ``beacon_result`` for new data.

        Compares each client_id's last command against a cached snapshot
        to avoid re-emitting stale data on every poll cycle.
        """
        try:
            payload = self._http_get_json(self._constants.network.get_results_path)
        except Exception:
            return
        if not isinstance(payload, Mapping):
            return
        for client_id, result_data in payload.items():
            if not isinstance(result_data, Mapping):
                continue
            cached = (
                self._last_results_state.get(client_id, {}) if isinstance(self._last_results_state, Mapping) else {}
            )
            current_command = str(result_data.get("command", ""))
            if cached.get("command") == current_command and cached.get("output") == str(result_data.get("output", "")):
                continue
            self._last_results_state[str(client_id)] = {
                "command": current_command,
                "output": str(result_data.get("output", "")),
            }
            self.beacon_result.emit(
                BeaconResult(
                    client_id=str(client_id),
                    output=str(result_data.get("output", "")),
                    command=current_command,
                    operating_system=str(result_data.get("client", "")),
                    hostname=str(result_data.get("hostname", "")),
                    user=str(result_data.get("user", "")),
                    ips=str(result_data.get("ips", "")),
                    pid=str(result_data.get("pid", "")),
                    discovered_ips=str(result_data.get("discovered_ips", "")),
                    result_portscan=str(result_data.get("result_portscan", "")),
                    result_pwd=str(result_data.get("result_pwd", "")),
                )
            )

    # --- HTTP plumbing -----------------------------------------------------

    def _establish_flask_session(self) -> None:
        """Authenticate with the C2 and keep the session cookie for Socket.IO.

        Flask-Login requires a session cookie for Socket.IO namespace access.
        A form POST to ``/login`` authenticates the operator and sets the
        session cookie on the ``requests.Session``, which is then forwarded
        to the Socket.IO handshake. The optional C2 session token (token-gate
        deploys) is exchanged right after so every ``/api/*`` call carries it.
        """
        try:
            self._http_post_form(
                "/login",
                {"username": self._credentials.username, "password": self._credentials.password},
            )
        except Exception as exc:
            self._log_throttled(
                _FAILURE_SIGNATURES_LOGIN,
                f"Flask session login failed: {exc}; Socket.IO may not connect",
            )
            return
        if self._http.cookies.get("session"):
            self._emit_event(EventLevel.DEBUG, "Flask session established via /login")
        else:
            self._log_throttled(
                _FAILURE_SIGNATURES_LOGIN,
                "Flask session login rejected (no session cookie); Socket.IO may not connect",
            )
        self._exchange_session_token()

    def _exchange_session_token(self) -> None:
        """Fetch the C2 session token when the token gate is enabled.

        ``POST /api/auth/token`` accepts the Basic credentials already on the
        HTTP session and answers 404 when the gate is off. The token is kept
        in the ``X-LazyOwn-Token`` header (the gate also accepts the cookie
        the endpoint sets), so gated ``/api/*`` calls keep working.
        """
        path = self._constants.network.api_auth_token_path
        try:
            response = self._http.post(
                self._build_url(path),
                timeout=(
                    self._constants.network.http_poll_connect_timeout_seconds,
                    self._constants.network.http_read_timeout_seconds,
                ),
            )
        except Exception as exc:
            self._emit_event(EventLevel.DEBUG, f"Token exchange failed: {exc}")
            return
        if response.status_code == 404:
            return
        if not response.ok:
            self._emit_event(EventLevel.DEBUG, f"Token exchange rejected: HTTP {response.status_code}")
            return
        try:
            token = str((response.json() or {}).get("token", ""))
        except ValueError:
            token = ""
        if token:
            self._api_token = token
            self._http.headers[self._constants.network.token_header] = token
            self._emit_event(EventLevel.DEBUG, "C2 session token acquired")

    def _build_http_session(self) -> Any:
        """Build the requests session shared by HTTP polling and Socket.IO.

        The auth pair is stored as a tuple (not ``HTTPBasicAuth``) because
        python-engineio only forwards tuple credentials to the WebSocket
        handshake.
        """
        import requests

        http = requests.Session()
        http.auth = (self._credentials.username, self._credentials.password)
        http.headers.update({"User-Agent": self._constants.network.http_user_agent})
        http.verify = self._credentials.verify_tls
        return http

    def _build_url(self, path: str) -> str:
        base = self._credentials.base_url.rstrip("/")
        if not path.startswith("/"):
            path = "/" + path
        return base + path

    def _http_get_json(self, path: str) -> Any:
        response = self._http.get(
            self._build_url(path),
            timeout=(
                self._constants.network.http_poll_connect_timeout_seconds,
                self._constants.network.http_read_timeout_seconds,
            ),
        )
        if response.status_code == 401 and self._handle_unauthorized():
            response = self._http.get(
                self._build_url(path),
                timeout=(
                    self._constants.network.http_poll_connect_timeout_seconds,
                    self._constants.network.http_read_timeout_seconds,
                ),
            )
        if not response.ok:
            body = response.text[:500] if response.text else ""
            _logger.debug("HTTP %s %s response body: %s", response.status_code, path, body)
        response.raise_for_status()
        return response.json()

    def _http_post_json(self, path: str, payload: Mapping[str, Any]) -> Any:
        """POST a JSON body, retrying once after a 401 re-authentication.

        Args:
            path: Teamserver-relative path.
            payload: JSON-serialisable body.

        Returns:
            Parsed JSON response, or an empty dict for non-JSON replies.
        """
        timeout = (
            self._constants.network.http_connect_timeout_seconds,
            self._constants.network.http_read_timeout_seconds,
        )
        response = self._http.post(self._build_url(path), json=dict(payload), timeout=timeout)
        if response.status_code == 401 and self._handle_unauthorized():
            response = self._http.post(self._build_url(path), json=dict(payload), timeout=timeout)
        response.raise_for_status()
        if response.headers.get("content-type", "").startswith("application/json"):
            return response.json()
        return {}

    def _http_post_form(self, path: str, payload: Mapping[str, Any]) -> Any:
        headers = {}
        token_cookie = self._constants.network.xsrf_token_cookie
        token = self._http.cookies.get(token_cookie)
        if token:
            headers[self._constants.network.xsrf_token_header] = token
        response = self._http.post(
            self._build_url(path),
            data=payload,
            headers=headers,
            timeout=(
                self._constants.network.http_connect_timeout_seconds,
                self._constants.network.http_read_timeout_seconds,
            ),
        )
        if response.status_code == 401 and self._handle_unauthorized():
            response = self._http.post(
                self._build_url(path),
                data=payload,
                headers=headers,
                timeout=(
                    self._constants.network.http_connect_timeout_seconds,
                    self._constants.network.http_read_timeout_seconds,
                ),
            )
        response.raise_for_status()
        if response.headers.get("content-type", "").startswith("application/json"):
            return response.json()
        return {}

    def _handle_unauthorized(self) -> bool:
        """Refresh credentials and the C2 session after an HTTP 401.

        The C2 rewrites ``.c2_credentials.txt`` on every boot (rotating when
        configured), so a console that started earlier holds a stale pair.
        Re-reading the live file and re-running login + token exchange is
        rate limited to avoid loops against a C2 that keeps rejecting.

        Returns:
            True when the caller should retry its request once.
        """
        with self._reauth_lock:
            now = time.monotonic()
            if now - self._last_reauth < _REAUTH_COOLDOWN_SECONDS:
                return False
            self._last_reauth = now

        from dataclasses import replace

        from lazygui.config.c2_endpoint import resolve_credentials

        current = self._http.auth if isinstance(self._http.auth, tuple) else ("", "")
        username, password, source = resolve_credentials(
            self._project_root(),
            str(current[0]),
            str(current[1]),
        )
        if not username or not password:
            return False
        if (username, password) != tuple(current):
            self._http.auth = (username, password)
            self._credentials = replace(self._credentials, username=username, password=password)
            self._emit_event(EventLevel.INFO, f"C2 credentials refreshed from {source}")
        self._renew_session()
        return True

    def _renew_session(self) -> None:
        """Re-run the Flask login and token exchange without recursion."""
        try:
            self._http.post(
                self._build_url("/login"),
                data={"username": self._credentials.username, "password": self._credentials.password},
                timeout=(
                    self._constants.network.http_connect_timeout_seconds,
                    self._constants.network.http_read_timeout_seconds,
                ),
            )
        except Exception as exc:
            self._emit_event(EventLevel.DEBUG, f"Session renewal failed: {exc}")
            return
        self._exchange_session_token()

    def _project_root(self) -> Any:
        """Return the LazyOwn repository root (three levels above this file)."""
        from pathlib import Path

        return Path(__file__).resolve().parents[2]

    def _post_session_command(self, command: str, client_id: str) -> None:
        try:
            self._http_post_form(
                self._constants.network.api_issue_command_path,
                {"command": command, "client_id": client_id},
            )
        except Exception as exc:
            self._emit_event(EventLevel.ERROR, f"issue_command failed: {exc}")
            return
        self._emit_event(EventLevel.INFO, f"[{client_id}] $ {command}")

    def _send_command_via_pty(self, command: str) -> None:
        """Send a command through the Socket.IO ``/pty`` namespace.

        Bypasses CSRF entirely because Socket.IO authentication is handled
        at connection time. Falls back to ``POST /api/run`` (the C2 shell
        endpoint) when the Socket.IO client is not connected, so the
        console stays usable without a live WebSocket.
        """
        if self._sio_client is not None and bool(getattr(self._sio_client, "connected", False)):
            try:
                self._sio_client.emit(
                    self._constants.network.socketio_event_pty_input,
                    {"input": command + "\n"},
                    namespace=self._constants.network.socketio_namespace_pty,
                )
                self._emit_event(EventLevel.INFO, f"$ {command}")
                return
            except Exception as exc:
                self._emit_event(EventLevel.ERROR, f"PTY command failed: {exc}")
                return
        self._run_command_via_http(command)

    def _run_command_via_http(self, command: str) -> None:
        """Execute ``command`` through ``POST /api/run`` off the UI thread.

        Args:
            command: Shell command to run in the C2 shell.
        """
        threading.Thread(
            target=self._run_command_via_http_now,
            args=(command,),
            daemon=True,
            name="teamserver-cmd",
        ).start()

    def _run_command_via_http_now(self, command: str) -> None:
        """Blocking body of :meth:`_run_command_via_http` (worker thread)."""
        try:
            result = self._http_post_json(self._constants.network.api_run_path, {"command": command})
        except Exception as exc:
            self._log_throttled(
                _FAILURE_SIGNATURES_SOCKETIO,
                f"Command failed (Socket.IO down, HTTP fallback unreachable): {exc}",
            )
            return
        output = str(result.get("result", "")) if isinstance(result, Mapping) else ""
        self._emit_event(EventLevel.INFO, f"$ {command}")
        if output:
            self.terminal_output.emit(output)

    def _dispatch_terminal_lines(self, data: str) -> None:
        if "\n" not in data:
            return
        for line in data.splitlines():
            stripped = line.strip()
            if stripped:
                self._send_command_via_pty(stripped)

    def _refresh_topology(self) -> None:
        """Rebuild topology from the last known payload.

        The graph is built from ``/api/data`` fields: ``connected_clients``,
        ``connected_hosts``, ``discovered_ips``, ``result_portscan``,
        ``os_data``, ``hostname``, ``ips``, and ``local_ips``.
        """
        if self._last_payload:
            self._build_topology_from_payload(self._last_payload)

    def _refresh_dashboard(self) -> None:
        try:
            payload = self._http_get_json(self._constants.network.api_dashboard_path)
        except Exception:
            return
        events: list[EventRecord] = []
        raw_events = payload.get("events", []) or []
        for evt in raw_events if isinstance(raw_events, list) else []:
            if isinstance(evt, Mapping):
                events.append(
                    EventRecord.now(
                        level=EventLevel.INFO,
                        source="teamserver",
                        message=str(evt.get("message", evt.get("summary", str(evt)))),
                    )
                )
        dashboard = DashboardPayload(
            connected_clients=tuple(payload.get("connected_clients", []) or []),
            beacon_count=int(payload.get("beacon_count", 0) or 0),
            events=tuple(events),
            campaign_state=payload.get("campaign", {}) or {},
            facts_count=int(payload.get("facts_count", 0) or 0),
            last_update=str(payload.get("last_update", "")),
        )
        self.dashboard_updated.emit(dashboard)

    # --- Loop board and campaign timeline -----------------------------------

    def _poll_loops(self) -> None:
        """Refresh the loop task board, counters, skill packs and config."""
        self.request_loop_tasks()
        self.request_loop_overview()
        self.request_loop_skills()
        self.request_loop_config()
        self.request_loop_signals()
        self.request_loop_intel()

    def request_campaigns(self) -> None:
        """Fetch the campaign explorer snapshot and emit it when it changed."""
        try:
            payload = self._http_get_json("/api/campaign/overview")
        except Exception:
            return
        if not isinstance(payload, Mapping):
            return
        snapshot = dict(payload)
        if snapshot != self._campaign_overview:
            self._campaign_overview = snapshot
            self.campaign_overview_changed.emit(snapshot)

    def request_loop_tasks(self) -> None:
        """Fetch the loop task board and emit it when it changed."""
        try:
            payload = self._http_get_json("/api/loop/tasks")
        except Exception:
            return
        raw = payload.get("tasks", []) if isinstance(payload, Mapping) else []
        tasks = tuple(
            LoopTask(
                task_id=str(row.get("task_id", "")),
                goal=str(row.get("goal", "")),
                status=str(row.get("status", "")),
                findings=int(row.get("findings", 0) or 0),
                intents_pending=int(row.get("intents_pending", 0) or 0),
                facts=int(row.get("facts", 0) or 0),
                updated=float(row.get("updated", 0.0) or 0.0),
            )
            for row in raw
            if isinstance(row, Mapping)
        )
        if tasks != self._loop_tasks:
            self._loop_tasks = tasks
            self.loop_tasks_changed.emit(list(tasks))

    def request_loop_overview(self) -> None:
        """Fetch aggregate loop counters and emit them when they changed."""
        try:
            payload = self._http_get_json("/api/loop/console/overview")
        except Exception:
            return
        if not isinstance(payload, Mapping):
            return
        overview = LoopOverview(
            tasks=int(payload.get("tasks", 0) or 0),
            running=int(payload.get("running", 0) or 0),
            paused=int(payload.get("paused", 0) or 0),
            findings=int(payload.get("findings", 0) or 0),
            pending_approvals=int(payload.get("pending_approvals", 0) or 0),
        )
        if overview != self._loop_overview:
            self._loop_overview = overview
            self.loop_overview_changed.emit(overview)

    def control_loop_task(self, task_id: str, action: str) -> None:
        """Pause, resume or stop one loop task, then refresh the board.

        Args:
            task_id: Loop task identifier.
            action: ``pause``, ``resume`` or ``stop``.
        """
        try:
            result = self._http_post_json(f"/api/loop/tasks/{task_id}/control", {"action": action})
        except Exception as exc:
            self._emit_event(EventLevel.ERROR, f"Loop control failed: {exc}")
            return
        ok = bool(result.get("ok")) if isinstance(result, Mapping) else False
        if ok:
            self._emit_event(EventLevel.INFO, f"Loop task {task_id}: {action}")
            self._poll_loops()
        else:
            self._emit_event(EventLevel.WARNING, f"Loop task {task_id}: {action} rejected")

    def request_loop_skills(self) -> None:
        """Fetch loop skill packs and emit them when their state changed."""
        try:
            payload = self._http_get_json("/api/loop/skills")
        except Exception:
            return
        raw = payload.get("skills", []) if isinstance(payload, Mapping) else []
        skills = tuple(
            LoopSkill(
                skill_id=str(row.get("skill_id", "")),
                label=str(row.get("label", "")),
                order=int(row.get("order", 0) or 0),
                summary=str(row.get("summary", "")),
                enabled=bool(row.get("enabled", False)),
                available=bool(row.get("available", True)),
                requires_lab=bool(row.get("requires_lab", False)),
                requires_creds=bool(row.get("requires_creds", False)),
                autonomous=bool(row.get("autonomous", True)),
                phases=tuple(str(item) for item in (row.get("phases") or [])),
                chains=tuple(str(item) for item in (row.get("chains") or [])),
                commands=tuple(str(item) for item in (row.get("commands") or [])),
                evidence_kinds=tuple(str(item) for item in (row.get("evidence_kinds") or [])),
            )
            for row in raw
            if isinstance(row, Mapping)
        )
        if skills != self._loop_skills:
            self._loop_skills = skills
            self.loop_skills_changed.emit(list(skills))

    def set_loop_skill(self, skill_id: str, enabled: bool) -> None:
        """Toggle one loop skill pack on the teamserver, then refresh state.

        Args:
            skill_id: Registered loop skill id.
            enabled: Whether the pack should be enabled.
        """
        try:
            self._http_post_json("/api/loop/skills", {"skill_id": skill_id, "enabled": bool(enabled)})
        except Exception as exc:
            self._emit_event(EventLevel.WARNING, f"Skill toggle failed: {exc}")
            return
        self._emit_event(EventLevel.INFO, f"Loop skill {skill_id}: {'enabled' if enabled else 'disabled'}")
        self.request_loop_skills()

    def request_loop_signals(self, task_id: str = "") -> None:
        """Fetch passive traffic signals for the latest loop task."""
        wanted = str(task_id or "").strip()
        if not wanted and self._loop_tasks:
            wanted = str(self._loop_tasks[0].task_id or "")
        if not wanted:
            return
        try:
            payload = self._http_get_json(f"/api/loop/task/{wanted}/signals")
        except Exception:
            return
        if not isinstance(payload, Mapping):
            return
        rows = [dict(row) for row in (payload.get("signals") or []) if isinstance(row, Mapping)]
        if rows != self._loop_signals:
            self._loop_signals = rows
            self.loop_signals_changed.emit(rows)

    def request_loop_intel(self, task_id: str = "") -> None:
        """Fetch scenario experience, blind spots and epoch reports."""
        wanted = str(task_id or "").strip()
        if not wanted and self._loop_tasks:
            wanted = str(self._loop_tasks[0].task_id or "")
        if not wanted:
            return
        try:
            apt = self._http_get_json(f"/api/loop/task/{wanted}/apt-distil")
            brief = self._http_get_json(f"/api/tasks/{wanted}/brief")
        except Exception:
            return
        if not isinstance(apt, Mapping) or not isinstance(brief, Mapping):
            return
        body = brief.get("brief") if isinstance(brief.get("brief"), Mapping) else {}
        summary = apt.get("summary") if isinstance(apt.get("summary"), Mapping) else {}
        epochs = apt.get("epochs") if isinstance(apt.get("epochs"), list) else []
        intel = LoopIntel(
            task_id=wanted,
            apt_experience=str(body.get("apt_experience", "")),
            apt_summary=dict(summary),
            observation_blindspots=str(body.get("observation_blindspots", "")),
            planning_progress=str(body.get("planning_progress", "")),
            epochs=tuple(dict(row) for row in epochs if isinstance(row, Mapping)),
        )
        if intel != self._loop_intel:
            self._loop_intel = intel
            self.loop_intel_changed.emit(intel)

    def request_loop_config(self) -> None:
        """Fetch the loop configurator snapshot and emit it when it changed."""
        try:
            payload = self._http_get_json("/api/loop/configurator")
        except Exception:
            return
        if not isinstance(payload, Mapping):
            return
        snapshot = dict(payload)
        if snapshot != self._loop_config:
            self._loop_config = snapshot
            self.loop_config_changed.emit(snapshot)

    def apply_loop_config(self, patch: dict) -> None:
        """Apply an allowlisted configurator patch and refresh the snapshot.

        Args:
            patch: Mapping accepted by ``/api/loop/configurator``.
        """
        try:
            payload = self._http_post_json("/api/loop/configurator", dict(patch or {}))
        except Exception as exc:
            self._emit_event(EventLevel.WARNING, f"Loop config write failed: {exc}")
            return
        if isinstance(payload, Mapping):
            snapshot = dict(payload)
            self._loop_config = snapshot
            self.loop_config_changed.emit(snapshot)
            self._poll_loops()

    def request_timeline(self, limit: int = 100) -> None:
        """Fetch recent campaign events and emit them when they changed.

        Args:
            limit: Maximum number of events to request.
        """
        try:
            payload = self._http_get_json(f"/api/campaign/events?limit={int(limit)}&tail=1")
        except Exception:
            return
        raw = payload.get("events", []) if isinstance(payload, Mapping) else []
        events = tuple(
            TimelineEvent(
                timestamp=float(row.get("ts", 0) or 0),
                kind=str(row.get("kind", "")),
                host=str(row.get("host", "")),
                title=str(row.get("title", "") or row.get("text", "")),
                source=str(row.get("source", "")),
                severity=str(row.get("severity", "")),
            )
            for row in raw
            if isinstance(row, Mapping)
        )
        if events != self._timeline:
            self._timeline = events
            self.timeline_changed.emit(list(events))

    def web_base_url(self) -> str:
        """Return the teamserver base URL for opening web consoles."""
        return self._credentials.base_url.rstrip("/")

    # --- Polling timers setup ------------------------------------------------

    def _poll_loop(self) -> None:
        """Keep HTTP state fresh on a background thread.

        One daemon thread drives every periodic fetch with its own cadence;
        Qt signals carry the results back to the UI thread. The first pass
        authenticates (Flask session + optional session token) and loads the
        initial state, so ``start()`` never blocks the event loop.
        """
        panel_s = self._constants.timing.panel_refresh_interval_ms / 1000.0
        results_s = self._constants.timing.beacon_results_poll_interval_ms / 1000.0
        self._last_results_state = {}
        self._establish_flask_session()
        schedule = (
            ("refresh", self.refresh, 0.0),
            ("results", self._poll_beacon_results, results_s),
            ("loops", self._poll_loops, panel_s),
            ("campaigns", self.request_campaigns, panel_s),
            ("dashboard", self._refresh_dashboard, panel_s),
            ("timeline", self.request_timeline, panel_s * 3),
        )
        next_run = {name: 0.0 for name, _fn, _period in schedule}
        while self._poll_stop is not None and not self._poll_stop.wait(0.2):
            now = time.monotonic()
            for name, fn, period in schedule:
                if now < next_run[name]:
                    continue
                effective = self._poll_interval_s if name == "refresh" else period
                next_run[name] = now + effective
                try:
                    fn()
                except Exception:
                    _logger.debug("poll task %s failed", name, exc_info=True)

    # --- Socket.IO client ----------------------------------------------------

    def _start_socketio(self) -> None:
        """Connect the Socket.IO client, retrying until the C2 answers.

        The console may start before ``lazyc2.py`` (or before it rotates its
        credentials), so a single failed handshake must not kill the
        WebSocket for the whole session: the thread retries with backoff and
        each attempt re-reads the shared HTTP session (fresh auth/cookies).
        """
        self._sio_stop.clear()

        def _register_handlers(client: Any) -> None:
            ns_pty = self._constants.network.socketio_namespace_pty
            ns_terminal = self._constants.network.socketio_namespace_terminal
            ns_default = self._constants.network.socketio_namespace_default

            @client.on("connect", namespace=ns_pty)
            def _on_pty_connect() -> None:
                self._emit_event(EventLevel.DEBUG, "Socket.IO /pty connected")

            @client.on(self._constants.network.socketio_event_pty_output, namespace=ns_pty)
            def _on_pty_output(data: dict) -> None:
                output = (data or {}).get("output", "")
                if output:
                    self.terminal_output.emit(str(output))

            @client.on("connect", namespace=ns_terminal)
            def _on_terminal_connect() -> None:
                self._emit_event(EventLevel.DEBUG, "Socket.IO /terminal connected")

            @client.on(self._constants.network.socketio_event_response, namespace=ns_terminal)
            def _on_terminal_response(data: dict) -> None:
                output = (data or {}).get("output", "")
                if output:
                    self.terminal_output.emit(str(output))

            @client.on(self._constants.network.socketio_event_output, namespace=ns_default)
            def _on_output(data: dict) -> None:
                output = (data or {}).get("data", (data or {}).get("output", ""))
                if output:
                    self.terminal_output.emit(str(output))

            @client.on("connect")
            def _on_connect() -> None:
                self._emit_event(EventLevel.DEBUG, "Socket.IO default namespace connected")

            @client.on("disconnect")
            def _on_disconnect() -> None:
                self._emit_event(EventLevel.DEBUG, "Socket.IO disconnected")

        def _connect_sio() -> None:
            import socketio

            verify = bool(getattr(self._constants.network, "socketio_ssl_verify", True))
            pin = bool(getattr(self._constants.network, "ssl_pin_local_cert", True))
            extra_options: dict = {}
            if verify and pin:
                cert = self._local_cert_path()
                if cert is not None:
                    # Pin the lab self-signed cert as the CA bundle. Hostname
                    # checking stays off because the C2 is reached by IP and
                    # the certificate SANs change with the network.
                    import ssl as _ssl

                    extra_options = {
                        "sslopt": {
                            "ca_certs": str(cert),
                            "cert_reqs": _ssl.CERT_REQUIRED,
                            "check_hostname": False,
                        }
                    }
                else:
                    self._emit_event(
                        EventLevel.WARNING,
                        "No local C2 certificate to pin; keeping TLS verification on "
                        "(set socketio_ssl_verify: false to trust the network explicitly).",
                    )
            else:
                verify = False
            namespaces = [
                self._constants.network.socketio_namespace_pty,
                self._constants.network.socketio_namespace_terminal,
                self._constants.network.socketio_namespace_default,
            ]
            delay = self._constants.timing.websocket_reconnect_delay_ms / 1000.0
            max_attempts = self._constants.network.socketio_reconnect_max_attempts
            attempt = 0
            while not self._sio_stop.is_set() and attempt < max_attempts:
                attempt += 1
                client = socketio.Client(
                    reconnection=True,
                    reconnection_attempts=max_attempts,
                    reconnection_delay=delay,
                    reconnection_delay_max=_SIO_MAX_BACKOFF_SECONDS,
                    ssl_verify=verify,
                    http_session=self._http,
                    websocket_extra_options=extra_options,
                    logger=False,
                    engineio_logger=False,
                )
                _register_handlers(client)
                try:
                    client.connect(
                        self._build_url("/"),
                        transports=["websocket"],
                        namespaces=namespaces,
                        wait_timeout=10.0,
                    )
                except Exception as exc:
                    if attempt == 1 or attempt % 10 == 0:
                        self._emit_event(
                            EventLevel.WARNING,
                            f"Socket.IO connection failed ({attempt}/{max_attempts}): {exc}",
                        )
                    self._sio_stop.wait(min(delay * attempt, _SIO_MAX_BACKOFF_SECONDS))
                    continue
                self._sio_client = client
                self._emit_event(EventLevel.INFO, "Socket.IO connected successfully")
                return
            if not self._sio_stop.is_set():
                self._emit_event(EventLevel.WARNING, "Socket.IO unavailable; HTTP polling still active")

        self._sio_thread = threading.Thread(target=_connect_sio, daemon=True, name="sio-client")
        self._sio_thread.start()

    def _local_cert_path(self) -> Any:
        """Return the local ``cert.pem`` used to pin the C2 TLS certificate.

        Returns:
            A :class:`pathlib.Path` when the certificate exists in the
            working directory or the repository root, else ``None``.
        """
        from pathlib import Path

        candidates = (
            Path.cwd() / "cert.pem",
            Path(__file__).resolve().parents[2] / "cert.pem",
        )
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

    def _stop_socketio(self) -> None:
        self._sio_stop.set()
        if self._sio_client is not None:
            try:
                self._sio_client.disconnect()
            except Exception:
                pass
            self._sio_client = None

    # --- Payload normalisation --------------------------------------------

    def _update_from_payload(self, payload: Any) -> None:
        if not isinstance(payload, Mapping):
            return
        self._update_sessions(payload)
        self._update_listeners(payload)
        self._update_operator(payload)

    def _update_sessions(self, payload: Mapping[str, Any]) -> None:
        connected = payload.get("connected_clients", []) or []
        os_data: Mapping[str, str] = payload.get("os_data", {}) or {}
        hostnames: Mapping[str, str] = payload.get("hostname", {}) or {}
        pids: Mapping[str, str] = payload.get("pid", {}) or {}
        users: Mapping[str, str] = payload.get("user", {}) or {}
        ips: Mapping[str, str] = payload.get("ips", {}) or {}
        discovered: Mapping[str, str] = payload.get("discovered_ips", {}) or {}
        history: Mapping[str, list[Mapping[str, str]]] = payload.get("commands_history", {}) or {}
        results: Mapping[str, Mapping[str, Any]] = payload.get("results", {}) or {}

        new_sessions: list[Session] = []
        for client_id in connected:
            cid = str(client_id)
            last_command = ""
            entries = history.get(cid, [])
            if entries:
                entry = entries[-1]
                if isinstance(entry, dict):
                    last_command = str(entry.get("command", ""))
                else:
                    last_command = str(entry)
            beacon_data = results.get(cid, {}) if isinstance(results, Mapping) else {}
            new_sessions.append(
                Session(
                    identifier=cid,
                    hostname=str(hostnames.get(cid, beacon_data.get("hostname", ""))),
                    operating_system=str(os_data.get(cid, beacon_data.get("client", ""))),
                    process_id=str(pids.get(cid, beacon_data.get("pid", ""))),
                    user=str(users.get(cid, beacon_data.get("user", ""))),
                    ip_addresses=str(ips.get(cid, beacon_data.get("ips", ""))),
                    discovered_ips=str(discovered.get(cid, beacon_data.get("discovered_ips", ""))),
                    last_command=last_command or str(beacon_data.get("command", "")),
                )
            )
        sessions_tuple = tuple(new_sessions)
        if sessions_tuple != self._sessions:
            self._sessions = sessions_tuple
            self.sessions_changed.emit(list(sessions_tuple))

    def _update_listeners(self, payload: Mapping[str, Any]) -> None:
        port = int(payload.get("c2_port") or self._constants.network.default_teamserver_port)
        scheme = self._constants.network.default_teamserver_scheme
        listeners: list[Listener] = []
        primary = Listener(
            identifier="primary",
            kind=scheme.upper(),
            address=self._credentials.base_url,
            port=port,
            is_secure=scheme == "https",
            description=str(payload.get("c2_route", "")),
        )
        listeners.append(primary)
        for implant in payload.get("implants", []) or []:
            if not isinstance(implant, Mapping):
                continue
            listeners.append(
                Listener(
                    identifier=str(implant.get("name", "implant")),
                    kind="IMPLANT",
                    address=str(implant.get("os", "")),
                    port=port,
                    is_secure=False,
                    description=str(implant.get("date", "")),
                )
            )
        listeners_tuple = tuple(listeners)
        if listeners_tuple != self._listeners:
            self._listeners = listeners_tuple
            self.listeners_changed.emit(list(listeners_tuple))

    def _update_operator(self, payload: Mapping[str, Any]) -> None:
        username = payload.get("current_user_username")
        if not username:
            return
        operator = Operator(
            name=str(username),
            role="teamserver",
            is_authenticated=bool(payload.get("is_authenticated", False)),
            karma_name=str(payload.get("karma_name", "")),
            elo=int(payload.get("elo", 0) or 0),
        )
        self.operator_changed.emit(operator)

    def _parse_graph_nodes(self, payload: Any) -> list[GraphNode]:
        nodes: list[GraphNode] = []
        if not isinstance(payload, Mapping):
            return nodes
        raw_nodes = payload.get("nodes", [])
        for n in raw_nodes if isinstance(raw_nodes, list) else []:
            if not isinstance(n, Mapping):
                continue
            nid = str(n.get("id", ""))
            nlabel = str(n.get("label", nid))
            ntype = str(n.get("group", n.get("type", "host")))
            nodes.append(
                GraphNode(
                    identifier=nid,
                    label=nlabel,
                    node_type=ntype,
                    shape=str(n.get("shape", "dot")),
                    color=str(n.get("color", "#58a6ff")),
                    icon=str(n.get("image", n.get("icon", ""))),
                    metadata=n.get("metadata", {}) or {},
                )
            )
        return nodes

    def _parse_graph_edges(self, payload: Any) -> list[GraphEdge]:
        edges: list[GraphEdge] = []
        if not isinstance(payload, Mapping):
            return edges
        raw_edges = payload.get("edges", [])
        for e in raw_edges if isinstance(raw_edges, list) else []:
            if not isinstance(e, Mapping):
                continue
            edges.append(
                GraphEdge(
                    source_id=str(e.get("from", e.get("source", ""))),
                    target_id=str(e.get("to", e.get("target", ""))),
                    label=str(e.get("label", "")),
                    edge_type=str(e.get("type", "default")),
                    color=str(e.get("color", "#30363d")),
                )
            )
        return edges

    def _build_topology_from_payload(self, payload: Mapping[str, Any]) -> None:
        """Build the graph topology from ``/api/data`` fields.

        Uses the same data the web GUI's ``generateGraph()`` function reads:
        ``connected_clients`` (beacons), ``connected_hosts`` (discovered
        hosts), ``discovered_ips`` per client, ``result_portscan`` per
        client, ``os_data``, ``hostname``, ``ips``, and ``local_ips`` for
        the C2 label.
        """
        nodes: list[GraphNode] = []
        edges: list[GraphEdge] = []

        local_ips = payload.get("local_ips", []) or []
        c2_label = "C2 LazyOwn"
        if local_ips:
            c2_label = "C2 " + ", ".join(str(ip) for ip in local_ips)
        nodes.append(GraphNode(identifier="c2", label=c2_label, node_type="c2", color="#58a6ff"))

        connected_clients: list[str] = list(payload.get("connected_clients", []) or [])
        os_data: dict[str, str] = dict(payload.get("os_data", {}) or {})
        hostnames: dict[str, str] = dict(payload.get("hostname", {}) or {})
        ips_dict: dict[str, str] = dict(payload.get("ips", {}) or {})
        users: dict[str, str] = dict(payload.get("user", {}) or {})
        discovered_ips_dict: dict[str, str] = dict(payload.get("discovered_ips", {}) or {})
        portscan_dict: dict[str, str] = dict(payload.get("result_portscan", {}) or {})

        host_seen: set[str] = set()

        for client_id in connected_clients:
            cid = str(client_id)
            client_os = str(os_data.get(cid, "")).lower()
            client_hostname = str(hostnames.get(cid, cid[:8]))
            client_ips = str(ips_dict.get(cid, ""))
            client_user = str(users.get(cid, ""))
            client_discovered = str(discovered_ips_dict.get(cid, ""))
            client_ports = str(portscan_dict.get(cid, ""))

            if "windows" in client_os:
                os_label = "WIN"
                node_color = "#58a6ff"
            elif "linux" in client_os:
                os_label = "LNX"
                node_color = "#3fb950"
            else:
                os_label = "UNK"
                node_color = "#f85149"

            label_parts = [f"[{os_label}]"]
            if client_hostname:
                label_parts.append(client_hostname)
            else:
                label_parts.append(cid[:8])
            if client_user:
                label_parts.append(f"@{client_user}")

            nodes.append(
                GraphNode(
                    identifier=cid,
                    label=" ".join(label_parts),
                    node_type="beacon",
                    color=node_color,
                    metadata={"os": client_os, "hostname": client_hostname, "ips": client_ips, "user": client_user},
                )
            )
            edges.append(GraphEdge(source_id="c2", target_id=cid, label="HTTPS", edge_type="c2"))

            for dip in client_discovered.split(","):
                dip = dip.strip()
                if not dip:
                    continue
                host_id = f"host-{dip.replace('.', '-')}"
                if host_id not in host_seen:
                    host_seen.add(host_id)
                    nodes.append(GraphNode(identifier=host_id, label=dip, node_type="host", color="#d2991d"))
                edges.append(
                    GraphEdge(source_id=cid, target_id=host_id, label="discovered", edge_type="host", color="#d2991d")
                )

            port_to_host: dict[str, list[str]] = {}
            for port_str in client_ports.split(","):
                port_str = port_str.strip()
                if not port_str:
                    continue
                for dip in client_discovered.split(","):
                    dip = dip.strip()
                    if not dip:
                        continue
                    host_id = f"host-{dip.replace('.', '-')}"
                    port_to_host.setdefault(host_id, []).append(port_str)

            for host_id, ports in port_to_host.items():
                for port in ports:
                    port_id = f"port-{host_id}-{port}"
                    nodes.append(GraphNode(identifier=port_id, label=port, node_type="port", color="#8b949e"))
                    edges.append(
                        GraphEdge(source_id=host_id, target_id=port_id, label=port, edge_type="port", color="#8b949e")
                    )

        connected_hosts: list[str] = list(payload.get("connected_hosts", []) or [])
        for host_ip in connected_hosts:
            host_ip = str(host_ip).strip()
            if not host_ip:
                continue
            host_id = f"host-{host_ip.replace('.', '-')}"
            if host_id not in host_seen:
                host_seen.add(host_id)
                nodes.append(GraphNode(identifier=host_id, label=host_ip, node_type="host", color="#d2991d"))
                edges.append(
                    GraphEdge(source_id="c2", target_id=host_id, label="known", edge_type="host", color="#484f58")
                )

        new_topology = Topology(nodes=tuple(nodes), edges=tuple(edges))
        if new_topology != self._topology:
            self._topology = new_topology
            self.topology_changed.emit(new_topology)

    def _emit_event(self, level: EventLevel, message: str) -> None:
        record = EventRecord.now(level=level, source="teamserver", message=message)
        self.event_logged.emit(record)
        if level in (EventLevel.ERROR, EventLevel.CRITICAL):
            _logger.error(message)
        elif level is EventLevel.WARNING:
            _logger.warning(message)
        else:
            _logger.debug(message)
