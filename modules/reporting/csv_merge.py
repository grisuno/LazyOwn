"""CSV scan and vulnerability merge helpers used by reporting commands."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any


def process_scan_csv(
    csv_file: str | Path,
    ip: str,
    port: Any,
    all_data: dict[str, Any],
    processed_ips: set[str],
) -> None:
    """Merge one semicolon-delimited scan CSV row set into host data.

    Args:
        csv_file: Scan CSV file path.
        ip: Host IP owning the rows.
        port: Optional port applied to the host entry.
        all_data: Mutable report mapping with ``hosts`` and ``services`` lists.
        processed_ips: Mutable set of host IPs already seen.
    """
    with Path(csv_file).open("r", newline="", encoding="utf-8") as infile:
        reader = csv.DictReader(infile, delimiter=";")
        for row in reader:
            host_entry = next((h for h in all_data["hosts"] if h["ip"] == ip), None)
            if host_entry is None:
                host_entry = {"ip": ip, "hostnames": [row.get("FQDN", "")], "ports": []}
                all_data["hosts"].append(host_entry)
                processed_ips.add(ip)
            if port is not None and port not in host_entry["ports"]:
                host_entry["ports"].append(port)

            service_entry = {
                "ip": ip,
                "port": int(row["PORT"]) if row["PORT"] else port,
                "protocol": row["PROTOCOL"],
                "service": row["SERVICE"],
                "version": row["VERSION"],
            }
            if service_entry not in all_data["services"]:
                all_data["services"].append(service_entry)


def process_vuln_csv(
    csv_file: str | Path,
    ip: str,
    all_data: dict[str, Any],
    processed_ips: set[str] | None = None,
) -> None:
    """Merge one semicolon-delimited vulnerability CSV into service findings.

    Args:
        csv_file: Vulnerability CSV file path.
        ip: Host IP owning the rows.
        all_data: Mutable report mapping with a ``services`` list.
        processed_ips: Reserved compatibility argument; not mutated.
    """
    del processed_ips
    with Path(csv_file).open("r", newline="", encoding="utf-8") as infile:
        reader = csv.DictReader(infile, delimiter=";")
        for row in reader:
            service_entry = {
                "ip": ip,
                "port": int(row["PORT"]) if row["PORT"] else None,
                "protocol": row["PROTOCOL"],
                "service": row["SERVICE"],
                "version": row["VERSION"],
            }

            found_service = next(
                (
                    s
                    for s in all_data["services"]
                    if s["ip"] == service_entry["ip"]
                    and s["port"] == service_entry["port"]
                    and s["protocol"] == service_entry["protocol"]
                    and s["service"] == service_entry["service"]
                    and s["version"] == service_entry["version"]
                ),
                None,
            )
            if not found_service:
                all_data["services"].append(service_entry)

            found_service_for_vuln = next(
                (
                    s
                    for s in all_data["services"]
                    if s["ip"] == service_entry["ip"]
                    and s["port"] == service_entry["port"]
                    and s["protocol"] == service_entry["protocol"]
                    and s["service"] == service_entry["service"]
                    and s["version"] == service_entry["version"]
                ),
                None,
            )
            if found_service_for_vuln:
                if "vulnerabilities" not in found_service_for_vuln:
                    found_service_for_vuln["vulnerabilities"] = []

                vuln_id = f"{ip}:{row['PORT']}:{row['SERVICE']}"
                if vuln_id not in [v["id"] for v in found_service_for_vuln["vulnerabilities"] if "id" in v]:
                    found_service_for_vuln["vulnerabilities"].append(
                        {"id": vuln_id, "description": "Known vulnerability (inferred from filename)"}
                    )


__all__ = ["process_scan_csv", "process_vuln_csv"]
