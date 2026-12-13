"""Tests for the aggregated dashboard payload builder."""

from __future__ import annotations

import json
from pathlib import Path

from lazyc2.dashboard import build_dashboard


def _write(path: Path, content) -> None:
    path.write_text(json.dumps(content) if not isinstance(content, str) else content, encoding="utf-8")


def test_build_dashboard_full_payload(tmp_path: Path) -> None:
    events = [{"type": f"e{i}", "host": "10.0.0.5"} for i in range(25)]
    _write(tmp_path / "events.jsonl", "\n".join(json.dumps(e) for e in events))
    _write(tmp_path / "campaign.json", {"phase": "exploit", "targets": ["10.0.0.5"]})
    _write(
        tmp_path / "policy_facts.json",
        {
            "10.0.0.5": {
                "services": {"22": {}, "80": {}},
                "credentials": ["u:p"],
                "vulnerabilities": [{"id": "CVE-1"}],
                "paths": ["/admin"],
                "os_hint": "linux",
            }
        },
    )
    results = {"beacon-1": {"output": "x"}, "beacon-2": "not-a-dict"}
    payload = build_dashboard(tmp_path, ["beacon-1"], results)

    assert payload["beacon_count"] == 1
    assert payload["active_beacons"] == ["beacon-1", "beacon-2"]
    assert payload["connected_clients"] == ["beacon-1"]
    assert len(payload["recent_events"]) == 20
    assert payload["recent_events"][-1]["type"] == "e24"
    assert payload["campaign"] == {"phase": "exploit", "targets": ["10.0.0.5"]}
    assert payload["facts_by_host"]["10.0.0.5"] == {
        "services": 2,
        "credentials": 1,
        "vulnerabilities": 1,
        "paths": 1,
        "os_hint": "linux",
    }
    assert isinstance(payload["killchain"], dict)


def test_build_dashboard_missing_and_corrupt_artefacts(tmp_path: Path) -> None:
    (tmp_path / "events.jsonl").write_text('{"ok": 1}\nnot-json\n[1, 2]\n', encoding="utf-8")
    (tmp_path / "campaign.json").write_text("{broken", encoding="utf-8")
    payload = build_dashboard(tmp_path, [], {})

    assert payload["beacon_count"] == 0
    assert payload["active_beacons"] == []
    assert payload["recent_events"] == [{"ok": 1}]
    assert payload["campaign"] == {}
    assert payload["facts_by_host"] == {}


def test_build_dashboard_tolerates_bad_inputs(tmp_path: Path) -> None:
    _write(tmp_path / "policy_facts.json", ["not", "a", "dict"])
    payload = build_dashboard(tmp_path, None, None)
    assert payload["connected_clients"] == []
    assert payload["facts_by_host"] == {}
