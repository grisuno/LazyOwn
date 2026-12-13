"""Multi-target auto_pwn: target splitting, scope gating and the
per-target summary roll-up. The engine itself stays untouched; these
tests pin the command-layer contracts operators and chains rely on."""

from __future__ import annotations

from types import SimpleNamespace

from cli.commands.pwn import split_auto_pwn_targets


def test_split_targets_comma_and_space_forms():
    assert split_auto_pwn_targets("192.168.122.59, 172.17.0.4") == ["192.168.122.59", "172.17.0.4"]
    assert split_auto_pwn_targets("192.168.122.59,172.17.0.4") == ["192.168.122.59", "172.17.0.4"]
    assert split_auto_pwn_targets("a b c") == ["a", "b", "c"]


def test_split_targets_dedupes_and_drops_blanks():
    assert split_auto_pwn_targets("a,,a b") == ["a", "b"]
    assert split_auto_pwn_targets("") == []
    assert split_auto_pwn_targets("single") == ["single"]


def _command_set(monkeypatch, scope_ok=True):
    from cli.commands.pwn import PwnCommandSet

    cmd = PwnCommandSet()
    calls: list[str] = []

    def fake_scope_check(cmd_name, target="", force_offensive=False):
        calls.append(target)
        return scope_ok

    monkeypatch.setattr(cmd, "_scope_check", fake_scope_check, raising=False)
    monkeypatch.setattr(
        cmd,
        "_run_auto_pwn_target",
        lambda target, pivot, privesc, cover, stealth: {
            "target": target,
            "attempts": 3,
            "shells": 1 if target == "10.0.0.2" else 0,
            "shell": target == "10.0.0.2",
            "error": "",
        },
    )
    cmd._scope_calls = calls
    monkeypatch.setattr(
        cmd,
        "_resolve_shell",
        lambda: SimpleNamespace(params={"rhost": ""}),
        raising=False,
    )
    return cmd


def test_multi_target_runs_each_scoped_host(monkeypatch):
    cmd = _command_set(monkeypatch)
    line = "192.168.122.59, 172.17.0.4"
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        cmd.do_auto_pwn(line)
    assert cmd._scope_calls == ["192.168.122.59", "172.17.0.4"]


def test_out_of_scope_host_is_skipped_not_attacked(monkeypatch):
    cmd = _command_set(monkeypatch, scope_ok=False)
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        cmd.do_auto_pwn("--target 203.0.113.9")
    assert cmd._scope_calls == ["203.0.113.9"]


def test_dash_target_flag_is_parsed(monkeypatch):
    cmd = _command_set(monkeypatch)
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        cmd.do_auto_pwn("--target 10.0.0.1,10.0.0.2 --all")
    assert cmd._scope_calls == ["10.0.0.1", "10.0.0.2"]


def test_rhost_fallback_keeps_single_target_behaviour(monkeypatch):
    cmd = _command_set(monkeypatch)
    monkeypatch.setattr(
        cmd,
        "_resolve_shell",
        lambda: SimpleNamespace(params={"rhost": "10.66.44.7"}),
        raising=False,
    )
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        cmd.do_auto_pwn("")
    assert cmd._scope_calls == ["10.66.44.7"]


def test_missing_target_prints_guidance(monkeypatch):
    cmd = _command_set(monkeypatch)
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        cmd.do_auto_pwn("")
    out = buf.getvalue()
    assert "No target set" in out
    assert cmd._scope_calls == []
