"""fresh_scan_path host matching must be exact, never a prefix collision."""

from __future__ import annotations

import os
import time

from modules.loop import campaign_state


def _touch(path, age_sec: float = 0.0) -> None:
    path.write_text("<nmaprun/>", encoding="utf-8")
    stamp = time.time() - age_sec
    os.utime(path, (stamp, stamp))


def test_short_ip_never_matches_longer_ip_scan(tmp_path):
    short = tmp_path / "scan_10.0.0.1.nmap.xml"
    long = tmp_path / "scan_10.0.0.10.nmap.xml"
    _touch(short, age_sec=60)
    _touch(long, age_sec=0)
    assert campaign_state.fresh_scan_path("10.0.0.1", tmp_path) == str(short)
    assert campaign_state.fresh_scan_path("10.0.0.10", tmp_path) == str(long)


def test_named_scan_suffix_still_matches_exact_host(tmp_path):
    scan = tmp_path / "scan_10.0.0.5_full.nmap.xml"
    other = tmp_path / "scan_10.0.0.50.nmap.xml"
    _touch(scan, age_sec=10)
    _touch(other, age_sec=0)
    assert campaign_state.fresh_scan_path("10.0.0.5", tmp_path) == str(scan)
    assert campaign_state.fresh_scan_path("10.0.0.50", tmp_path) == str(other)
