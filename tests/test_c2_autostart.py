"""Tests for the auto_loop C2 autostart wiring in modules.lazy_runner.

Covers:
    - Endpoint resolution (bind address, wildcards, port fallback)
    - Spawn skipped when the C2 endpoint is already listening
    - Spawn + wait path with a scripted liveness probe
    - Timeout path warning without raising
    - Pytest guard keeps the helper inert during tests
"""

from __future__ import annotations

import subprocess

import pytest


@pytest.fixture
def runner():
    from modules import lazy_runner

    return lazy_runner


def _allow_pytest_call(monkeypatch) -> None:
    """Drop the pytest marker so the call-time guard sees a plain process.

    pytest re-sets ``PYTEST_CURRENT_TEST`` when entering the call phase,
    after fixtures run, so the deletion must happen inside the test body.

    Args:
        monkeypatch: Active pytest monkeypatch handle.
    """
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)


class TestEndpoint:
    def test_bind_address_wins(self, runner):
        host, port = runner._c2_endpoint({"c2_bind_address": "10.9.9.9", "lhost": "10.0.0.1", "c2_port": 8443})
        assert (host, port) == ("10.9.9.9", 8443)

    def test_wildcard_maps_to_loopback(self, runner):
        host, _ = runner._c2_endpoint({"c2_bind_address": "0.0.0.0", "lhost": "10.0.0.1"})
        assert host == "127.0.0.1"

    def test_port_fallback(self, runner):
        host, port = runner._c2_endpoint({"lhost": "10.0.0.1"})
        assert host == "10.0.0.1"
        assert port == runner.C2_PORT_FALLBACK

    def test_bad_port_falls_back(self, runner):
        _, port = runner._c2_endpoint({"lhost": "10.0.0.1", "c2_port": "abc"})
        assert port == runner.C2_PORT_FALLBACK


class TestMaybeStartC2:
    @pytest.fixture(autouse=True)
    def _offline_c2_probes(self, runner, monkeypatch):
        monkeypatch.setattr(runner, "_c2_auth_status", lambda *a, **k: "unknown")
        monkeypatch.setattr(runner, "_c2_build_status", lambda *a, **k: "unknown")

    def test_flag_off_is_noop(self, runner, monkeypatch):
        calls = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: calls.append((host, port)) or True)
        assert runner._maybe_start_c2({}) is False
        assert calls == []

    def test_already_listening_skips_spawn(self, runner, monkeypatch):
        spawned = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: True)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawned.append(a))
        assert runner._maybe_start_c2({"loop_c2_autostart": True, "lhost": "10.0.0.1"}) is True
        assert spawned == []

    def test_spawn_and_wait_success(self, runner, monkeypatch, tmp_path):
        spawned = []
        probes = {"n": 0}

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr("modules.c2_credentials.CREDENTIALS_FILE", tmp_path / ".c2_credentials.txt")

        def fake_alive(host, port):
            probes["n"] += 1
            return probes["n"] > 1

        monkeypatch.setattr(runner, "_c2_port_alive", fake_alive)
        monkeypatch.setattr(runner, "_c2_tcp_open", lambda host, port: False)
        monkeypatch.setattr(runner.time, "sleep", lambda *_: None)
        monkeypatch.setattr(
            subprocess,
            "Popen",
            lambda argv, **kw: spawned.append(argv) or type("P", (), {"pid": 1})(),
        )
        params = {"loop_c2_autostart": True, "c2_port": 4444, "c2_user": "operator_dgrmylup", "c2_pass": "secret"}
        assert runner._maybe_start_c2(params) is True
        assert len(spawned) == 1
        assert spawned[0][1] == "-u"
        assert spawned[0][2] == "lazyc2.py"
        assert spawned[0][3] == "4444"
        assert spawned[0][4] == "operator_dgrmylup"
        assert spawned[0][5] == "secret"
        assert "python" in spawned[0][0]

    def test_spawn_never_listening_warns(self, runner, monkeypatch):
        spawned = []
        warnings = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: False)
        monkeypatch.setattr(runner, "_c2_tcp_open", lambda host, port: False)
        monotonic_calls: list[float] = []
        real_monotonic = runner.time.monotonic

        def _fast_deadline() -> float:
            monotonic_calls.append(real_monotonic())
            return monotonic_calls[-1] if len(monotonic_calls) == 1 else monotonic_calls[0] + 3600.0

        monkeypatch.setattr(runner.time, "monotonic", _fast_deadline)
        monkeypatch.setattr(runner.time, "sleep", lambda *_: None)
        monkeypatch.setattr(runner, "print_warn", lambda text: warnings.append(text))
        monkeypatch.setattr(runner, "print_msg", lambda *_: None)

        def _fake_popen(argv, **kwargs):
            if isinstance(argv, (list, tuple)) and any("lazyc2.py" in str(part) for part in argv):
                spawned.append(argv)
            return type("P", (), {"pid": 1})()

        monkeypatch.setattr(subprocess, "Popen", _fake_popen)
        params = {"loop_c2_autostart": True, "lhost": "10.0.0.1", "c2_autostart_timeout": 1}
        assert runner._maybe_start_c2(params) is False
        assert len(spawned) == 1
        assert any("not listening" in text for text in warnings)

    def test_pytest_guard_blocks_spawn(self, runner, monkeypatch):
        spawned = []

        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawned.append(a))
        assert runner._maybe_start_c2({"loop_c2_autostart": True, "lhost": "10.0.0.1"}) is False
        assert spawned == []

    def test_never_raises_on_spawn_failure(self, runner, monkeypatch):
        _allow_pytest_call(monkeypatch)

        def raising(*args, **kwargs):
            raise OSError("boom")

        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: False)
        monkeypatch.setattr(runner, "_c2_tcp_open", lambda host, port: False)
        monkeypatch.setattr(subprocess, "Popen", raising)
        assert runner._maybe_start_c2({"loop_c2_autostart": True, "lhost": "10.0.0.1"}) is False

    def test_tip_when_handoff_off(self, runner, monkeypatch):
        messages = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: True)
        monkeypatch.setattr(runner, "print_msg", lambda text: messages.append(text))
        params = {"loop_c2_autostart": True, "lhost": "10.0.0.1"}
        assert runner._maybe_start_c2(params) is True
        assert any("loop_beacon_handoff" in text for text in messages)

    def test_no_tip_when_handoff_on(self, runner, monkeypatch):
        messages = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: True)
        monkeypatch.setattr(runner, "print_msg", lambda text: messages.append(text))
        params = {"loop_c2_autostart": True, "lhost": "10.0.0.1", "loop_beacon_handoff": True}
        assert runner._maybe_start_c2(params) is True
        assert any("already listening" in text for text in messages)
        assert not any("loop_beacon_handoff" in text for text in messages)

    def test_rotated_credentials_restart_stale_c2(self, runner, monkeypatch, tmp_path):
        spawned = []
        stopped = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr("modules.c2_credentials.CREDENTIALS_FILE", tmp_path / ".c2_credentials.txt")
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: True)
        monkeypatch.setattr(runner, "_c2_auth_status", lambda host, port, params: "invalid")
        monkeypatch.setattr(runner, "_c2_build_status", lambda host, port: "current")
        monkeypatch.setattr(
            runner,
            "_c2_terminate_listeners",
            lambda port, hosts: stopped.append((port, hosts)) or True,
        )
        monkeypatch.setattr(runner, "_c2_tcp_open", lambda host, port: False)
        monkeypatch.setattr(runner.time, "sleep", lambda *_: None)
        monkeypatch.setattr(
            subprocess,
            "Popen",
            lambda argv, **kw: spawned.append(argv) or type("P", (), {"pid": 1})(),
        )
        params = {"loop_c2_autostart": True, "lhost": "10.0.0.1", "c2_user": "operator_new", "c2_pass": "newpass"}
        assert runner._maybe_start_c2(params) is True
        assert stopped and stopped[0][0] == 4444
        assert len(spawned) == 1
        assert spawned[0][4:6] == ["operator_new", "newpass"]

    def test_rotated_credentials_restart_failure_is_reported(self, runner, monkeypatch):
        spawned = []
        warnings = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: True)
        monkeypatch.setattr(runner, "_c2_auth_status", lambda host, port, params: "invalid")
        monkeypatch.setattr(runner, "_c2_terminate_listeners", lambda port, hosts: False)
        monkeypatch.setattr(runner, "print_warn", lambda text: warnings.append(text))
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawned.append(a))
        assert runner._maybe_start_c2({"loop_c2_autostart": True, "lhost": "10.0.0.1"}) is False
        assert spawned == []
        assert any("restart failed" in text for text in warnings)

    def test_stale_c2_build_restarts_running_process(self, runner, monkeypatch):
        spawned = []
        stopped = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: True)
        monkeypatch.setattr(runner, "_c2_auth_status", lambda host, port, params: "valid")
        monkeypatch.setattr(runner, "_c2_build_status", lambda host, port: "missing")
        monkeypatch.setattr(
            runner,
            "_c2_terminate_listeners",
            lambda port, hosts: stopped.append(port) or True,
        )
        monkeypatch.setattr(runner, "_c2_tcp_open", lambda host, port: False)
        monkeypatch.setattr(runner.time, "sleep", lambda *_: None)
        monkeypatch.setattr(
            subprocess,
            "Popen",
            lambda argv, **kw: spawned.append(argv) or type("P", (), {"pid": 1})(),
        )
        assert runner._maybe_start_c2({"loop_c2_autostart": True, "lhost": "10.0.0.1"}) is True
        assert stopped == [4444]
        assert len(spawned) == 1

    def test_current_c2_with_valid_auth_is_not_restarted(self, runner, monkeypatch):
        stopped = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: True)
        monkeypatch.setattr(runner, "_c2_auth_status", lambda host, port, params: "valid")
        monkeypatch.setattr(runner, "_c2_build_status", lambda host, port: "current")
        monkeypatch.setattr(runner, "_c2_terminate_listeners", lambda *a, **k: stopped.append(a) or True)
        assert runner._maybe_start_c2({"loop_c2_autostart": True, "lhost": "10.0.0.1"}) is True
        assert stopped == []

    def test_occupied_non_c2_port_is_reported(self, runner, monkeypatch):
        warnings = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: False)
        monkeypatch.setattr(runner, "_c2_tcp_open", lambda host, port: True)
        monkeypatch.setattr(runner, "print_warn", lambda text: warnings.append(text))
        params = {"loop_c2_autostart": True, "lhost": "10.0.0.1"}
        assert runner._maybe_start_c2(params) is False
        assert any("non-C2 service" in text for text in warnings)


class TestEnsureC2Dashboard:
    def test_normalizes_flag_and_delegates(self, runner, monkeypatch):
        calls = []

        monkeypatch.setattr(runner, "_maybe_start_c2", lambda params: calls.append(params) or True)
        assert runner.ensure_c2_dashboard({"loop_c2_autostart": "True"}) is True
        assert calls
        assert runner.ensure_c2_dashboard({"loop_c2_autostart": "false"}) is False
        assert runner.ensure_c2_dashboard({}) is False

    def test_swallows_reconcile_error(self, runner, monkeypatch):
        warnings = []

        monkeypatch.setattr(runner, "_maybe_start_c2", lambda params: (_ for _ in ()).throw(OSError("boom")))
        monkeypatch.setattr(runner, "print_warn", lambda text: warnings.append(text))
        assert runner.ensure_c2_dashboard({"loop_c2_autostart": True}) is False
        assert warnings and "reconcile failed" in warnings[0]


class TestC2HealthProbe:
    def test_tcp_alone_is_not_enough(self, runner, monkeypatch):
        from modules.loop import launch as c2_startup

        monkeypatch.setattr(c2_startup, "_c2_tcp_open", lambda host, port: True)
        monkeypatch.setattr(c2_startup, "_c2_http_alive", lambda host, port: False)
        assert runner._c2_port_alive("10.0.0.1", 4444) is False

    def test_health_json_body_marks_live_c2(self, runner, monkeypatch):
        class _Response:
            def read(self, _limit):
                return b'{"status":"unhealthy"}'

        class _Connection:
            def __init__(self, *args, **kwargs):
                pass

            def request(self, *_args, **_kwargs):
                return None

            def getresponse(self):
                return _Response()

            def close(self):
                return None

        monkeypatch.setattr(runner.http.client, "HTTPSConnection", _Connection)
        assert runner._c2_http_alive("10.0.0.1", 4444) is True

    def test_foreign_http_body_is_rejected(self, runner, monkeypatch):
        class _Response:
            def read(self, _limit):
                return b"<html>not a dashboard</html>"

        class _Connection:
            def __init__(self, *args, **kwargs):
                pass

            def request(self, *_args, **_kwargs):
                return None

            def getresponse(self):
                return _Response()

            def close(self):
                return None

        monkeypatch.setattr(runner.http.client, "HTTPSConnection", _Connection)
        monkeypatch.setattr(runner.http.client, "HTTPConnection", _Connection)
        assert runner._c2_http_alive("10.0.0.1", 4444) is False


class TestC2StateProbe:
    def test_auth_accepts_200_and_rejects_401(self, runner, monkeypatch):
        from modules.loop import launch as c2_startup

        monkeypatch.setattr(
            "modules.c2_credentials.resolve_credentials",
            lambda params=None: ("operator", "secret"),
        )
        monkeypatch.setattr(c2_startup, "_c2_http_request", lambda *a, **k: (200, {}, "{}"))
        assert runner._c2_auth_status("10.0.0.1", 4444, {}) == "valid"
        monkeypatch.setattr(c2_startup, "_c2_http_request", lambda *a, **k: (401, {}, ""))
        assert runner._c2_auth_status("10.0.0.1", 4444, {}) == "invalid"
        monkeypatch.setattr(c2_startup, "_c2_http_request", lambda *a, **k: (0, {}, ""))
        assert runner._c2_auth_status("10.0.0.1", 4444, {}) == "unknown"

    def test_build_status_compares_health_header(self, runner, monkeypatch):
        from modules import c2_build
        from modules.loop import launch as c2_startup

        expected = c2_build.compute_build_id()
        header = c2_build.BUILD_HEADER.lower()
        monkeypatch.setattr(c2_startup, "_c2_http_request", lambda *a, **k: (200, {header: expected}, "{}"))
        assert runner._c2_build_status("10.0.0.1", 4444) == "current"
        monkeypatch.setattr(c2_startup, "_c2_http_request", lambda *a, **k: (200, {}, "{}"))
        assert runner._c2_build_status("10.0.0.1", 4444) == "missing"
        monkeypatch.setattr(c2_startup, "_c2_http_request", lambda *a, **k: (200, {header: "deadbeef"}, "{}"))
        assert runner._c2_build_status("10.0.0.1", 4444) == "stale"

    def test_listen_inode_parser_filters_port_and_state(self, runner):
        sample = (
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            "   0: 0100007F:115C 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 12345 1\n"
            "   1: 0100007F:115C 00000000:0000 01 00000000:00000000 00:00000000 00000000  1000        0 99999 1\n"
            "   2: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 22222 1\n"
        )
        assert runner._c2_listen_inodes_from_text(sample, 4444) == {"12345"}


class TestHostCandidates:
    def test_loopback_always_probed(self, runner):
        hosts = runner._c2_host_candidates({"c2_bind_address": "10.9.9.9", "lhost": "10.0.0.1"})
        assert hosts[0] == "10.9.9.9"
        assert "10.0.0.1" in hosts
        assert "127.0.0.1" in hosts

    def test_existing_loopback_c2_blocks_spawn_when_lhost_set(self, runner, monkeypatch):
        spawned = []

        _allow_pytest_call(monkeypatch)
        monkeypatch.setattr(runner, "_c2_port_alive", lambda host, port: host == "127.0.0.1")
        monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: spawned.append(args))
        params = {"loop_c2_autostart": True, "lhost": "10.0.0.1", "c2_port": 4444}
        assert runner._maybe_start_c2(params) is True
        assert spawned == []
