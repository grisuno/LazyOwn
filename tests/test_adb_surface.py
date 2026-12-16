"""Tests for the ADB client surface."""

from __future__ import annotations

import pytest

from modules import adb_surface


def test_parse_endpoint_requires_ip_literal():
    assert adb_surface.parse_endpoint("127.0.0.1:5037") == ("127.0.0.1", 5037)
    assert adb_surface.parse_endpoint("[::1]:5037") == ("::1", 5037)
    with pytest.raises(ValueError):
        adb_surface.parse_endpoint("adb.local:5037")
    with pytest.raises(ValueError):
        adb_surface.parse_endpoint("127.0.0.1")
    with pytest.raises(ValueError):
        adb_surface.parse_endpoint("127.0.0.1:0")


def test_valid_serial_is_a_bounded_token():
    assert adb_surface.valid_serial("emulator-5554")
    assert adb_surface.valid_serial("192.168.1.50:5555")
    assert not adb_surface.valid_serial("")
    assert not adb_surface.valid_serial("bad serial")
    assert not adb_surface.valid_serial("x" * 200)


def test_client_env_maps_endpoint_and_serial():
    env = adb_surface.client_env("10.0.0.5:5037", "emulator-5554", base={"PATH": "/bin"})
    assert env == {
        "PATH": "/bin",
        "ADB_SERVER_SOCKET": "tcp:10.0.0.5:5037",
        "ANDROID_SERIAL": "emulator-5554",
    }
    assert adb_surface.client_env("", "", base={"PATH": "/bin"}) == {"PATH": "/bin"}
    with pytest.raises(ValueError):
        adb_surface.client_env("10.0.0.5:5037", "bad serial")


def test_adb_argv_is_a_list_with_serial():
    assert adb_surface.adb_argv("shell", "id", serial="emulator-5554") == [
        "adb",
        "-s",
        "emulator-5554",
        "shell",
        "id",
    ]
    assert adb_surface.adb_argv("devices") == ["adb", "devices"]
    with pytest.raises(ValueError):
        adb_surface.adb_argv("devices", serial="bad serial")


def test_adb_command_runs_argv_with_env(capsys, monkeypatch):
    from cli.commands.android import AndroidCommandSet
    from core import hardening

    seen: dict = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen["env"] = kwargs.get("extra_env")

        class _Done:
            stdout = "List of devices attached\\n"
            stderr = ""
            returncode = 0

        return _Done()

    monkeypatch.setattr(hardening, "safe_subprocess_run", fake_run)
    command_set = AndroidCommandSet()
    monkeypatch.setattr(type(command_set), "params", property(lambda self: {"adb_endpoint": "127.0.0.1:5037"}))
    command_set.do_adb("devices")
    assert seen["argv"] == ["adb", "devices"]
    assert seen["env"] == {"ADB_SERVER_SOCKET": "tcp:127.0.0.1:5037"}
    assert "List of devices attached" in capsys.readouterr().out
