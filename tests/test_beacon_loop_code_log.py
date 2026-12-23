"""Beacon loop publishes its plan as highlighted code."""

from __future__ import annotations


def test_code_log_receives_llm_plan(tmp_path, monkeypatch):
    from modules import beacon_loop

    monkeypatch.setattr(
        beacon_loop,
        "read_records",
        lambda *args, **kwargs: [{"command": "whoami", "output": "nt authority\\system", "ips": "10.0.0.5"}],
    )
    monkeypatch.setattr(beacon_loop, "llm_plan", lambda *args, **kwargs: ["id", "whoami"])
    monkeypatch.setattr(beacon_loop, "queue_beacon_command", lambda *args, **kwargs: True)
    calls: list[tuple[str, str, str]] = []

    report = beacon_loop.run_beacon_loop(
        beacon_loop.BeaconLoopConfig(
            client_id="beacon_test",
            goal="collect evidence",
            rounds=1,
            round_interval_s=0.0,
            platform="linux",
        ),
        log=lambda _line: None,
        sleep=lambda _seconds: None,
        sessions_dir=tmp_path,
        authorize=lambda _command: "",
        code_log=lambda language, code, title: calls.append((language, code, title)),
    )

    assert calls == [("bash", "id\nwhoami", "beacon plan (llm)")]
    assert report.commands_queued == ["id", "whoami"]
