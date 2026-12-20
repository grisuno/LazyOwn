"""Extracted reporting CSV merge and strict-YAML prompt contract tests."""

from __future__ import annotations

from pathlib import Path

from modules.llm.prompts import build_strict_yaml_prompt
from modules.reporting import process_scan_csv, process_vuln_csv


def test_scan_csv_merges_hosts_ports_and_dedupes_services(tmp_path: Path) -> None:
    csv_file = tmp_path / "scan.csv"
    csv_file.write_text(
        "FQDN;PORT;PROTOCOL;SERVICE;VERSION\nweb.lab;80;tcp;http;nginx\nweb.lab;443;tcp;https;nginx\n",
        encoding="utf-8",
    )
    all_data: dict[str, list[dict]] = {"hosts": [], "services": []}
    processed: set[str] = set()
    process_scan_csv(csv_file, "10.0.0.5", 8080, all_data, processed)
    assert processed == {"10.0.0.5"}
    assert all_data["hosts"] == [{"ip": "10.0.0.5", "hostnames": ["web.lab"], "ports": [8080]}]
    assert len(all_data["services"]) == 2
    assert all_data["services"][0]["port"] == 80
    process_scan_csv(csv_file, "10.0.0.5", 8080, all_data, processed)
    assert all_data["hosts"][0]["ports"] == [8080]
    assert len(all_data["services"]) == 2


def test_vuln_csv_merges_existing_service_and_dedupes_vuln(tmp_path: Path) -> None:
    csv_file = tmp_path / "vuln.csv"
    csv_file.write_text("PORT;PROTOCOL;SERVICE;VERSION\n22;tcp;ssh;OpenSSH\n", encoding="utf-8")
    all_data: dict[str, list[dict]] = {
        "services": [{"ip": "10.0.0.5", "port": 22, "protocol": "tcp", "service": "ssh", "version": "OpenSSH"}]
    }
    process_vuln_csv(csv_file, "10.0.0.5", all_data, set())
    process_vuln_csv(csv_file, "10.0.0.5", all_data, set())
    assert len(all_data["services"]) == 1
    vulns = all_data["services"][0]["vulnerabilities"]
    assert vulns == [{"id": "10.0.0.5:22:ssh", "description": "Known vulnerability (inferred from filename)"}]


def test_strict_yaml_prompt_includes_service_context() -> None:
    prompt = build_strict_yaml_prompt(
        "target has ssh",
        {"ssh": [{"ip": "10.0.0.5", "port": 22, "protocol": "tcp"}]},
        {},
    )
    assert "ONLY OUTPUT VALID YAML" in prompt
    assert "- ssh" in prompt
    assert "IP: 10.0.0.5, Port: 22, Protocol: tcp" in prompt
    assert "TARGET ENVIRONMENT:\ntarget has ssh" in prompt


def test_lazyown_keeps_thin_extraction_wrappers() -> None:
    source = Path(__file__).resolve().parents[1].joinpath("lazyown.py").read_text(encoding="utf-8")
    assert "from modules.reporting import process_scan_csv" in source
    assert "from modules.llm.prompts import build_strict_yaml_prompt" in source
    assert 'csv.DictReader(infile, delimiter=";")' not in source
