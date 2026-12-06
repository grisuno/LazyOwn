"""Signalman contracts: a sweep never erases an already-captured vector."""

from __future__ import annotations

import json
from pathlib import Path

from modules import ctf_signalman


def test_collect_preserves_existing_capture(tmp_path: Path):
    record_dir = tmp_path / "ctf" / "ms2_apache_trace"
    record_dir.mkdir(parents=True)
    (record_dir / "record.json").write_text(
        json.dumps(
            {
                "vuln_id": "ms2_apache_trace",
                "status": "captured",
                "target": "172.17.0.2",
                "checks": [],
            }
        )
    )
    report = ctf_signalman.collect("metasploitable", target="172.17.0.2", sessions_dir=tmp_path)
    assert "ms2_apache_trace" in report["captured"]
    stored = json.loads((record_dir / "record.json").read_text())
    assert stored["status"] == "captured"
