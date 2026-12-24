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


def test_beacon_itinerary_publishes_highlighted_code(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from modules import beacon_loop, lazy_loop
    from modules.loop import beacon_itinerary

    printed = []
    emitted = []
    monkeypatch.setattr("modules.orchestrator_config.beaconing_config", lambda: {})
    monkeypatch.setattr("modules.code_highlight.print_syntax", lambda code, language, title: printed.append((language, code, title)))
    monkeypatch.setattr(beacon_loop, "write_report", lambda report, sessions_dir: tmp_path / "report.json")

    class _Activity:
        def __init__(self, task_id):
            self.task_id = task_id

        def emit(self, worker, kind, text, **kwargs):
            emitted.append((worker, kind, text, kwargs))

    monkeypatch.setattr(lazy_loop, "ActivityLog", _Activity)

    def fake_run(config, **kwargs):
        kwargs["code_log"]("bash", "id\nwhoami", "beacon plan (llm)")
        report = beacon_loop.BeaconLoopReport(config.client_id, config.goal)
        report.verdict = "success"
        report.rounds_run = 1
        return report

    monkeypatch.setattr(beacon_loop, "run_beacon_loop", fake_run)
    config = SimpleNamespace(
        beacon_client_id="beacon_test",
        beacon_platform="linux",
        dry_run=False,
        goal="collect evidence",
        rounds=1,
        timeout=0,
        task_id="t0001",
    )

    beacon_itinerary.run_beacon_itinerary(
        {},
        config,
        print_msg=lambda _line: None,
        report_result=lambda _summary: None,
        sessions_dir=str(tmp_path),
    )

    assert printed == [("bash", "id\nwhoami", "beacon plan (llm)")]
    assert emitted[0][0] == "beacon_loop"
    assert emitted[0][1] == "script"
    assert emitted[0][3]["data"]["script"] == "id\nwhoami"
