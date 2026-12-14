"""MITRE CWE and CAPEC parsers: the explanation layer.

The CSV exports pack structured lists into one cell, e.g.::

    ::PHASE:Implementation:STRATEGY:Parameterization:DESCRIPTION:Use ...::PHASE:...

Records are separated by ``::`` and each record is a sequence of
``KEY:value`` pairs from a known key set (values may themselves contain
``:``). Row schemas::

    {kind: "cwe", id, name, abstraction, description, extended,
     alt_terms, consequences, mitigations, detection, examples,
     platforms, capec: [int], likelihood}
    {kind: "capec", id, name, description, likelihood, severity, flow,
     prerequisites, skills, mitigations, examples, attack: ["T1190"]}
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from typing import Any

from modules.lazy_feeds.parsers._common import zip_members

NAME = "mitre"

KIND_CWE = "cwe"
KIND_CAPEC = "capec"


def records(cell: str, keys: Sequence[str]) -> list[list[tuple[str, str]]]:
    """Split a packed CSV cell into records of ``(KEY, value)`` pairs.

    Repeated keys (``SCOPE:...:SCOPE:...``) are kept in order.

    Args:
        cell: Packed cell text.
        keys: Known key names.

    Returns:
        One list of pairs per ``::``-separated record.
    """
    out: list[list[tuple[str, str]]] = []
    for raw in str(cell or "").split("::"):
        record = raw.strip()
        if not record:
            continue
        marks: list[tuple[int, str]] = []
        for key in keys:
            pattern = f"{key}:"
            start = 0
            while True:
                position = record.find(pattern, start)
                if position < 0:
                    break
                if position == 0 or record[position - 1] == ":":
                    marks.append((position, key))
                start = position + len(pattern)
        marks.sort(key=lambda mark: mark[0])
        pairs: list[tuple[str, str]] = []
        if not marks or marks[0][0] != 0:
            pairs.append(("", record))
        else:
            for index, (position, key) in enumerate(marks):
                begin = position + len(key) + 1
                end = marks[index + 1][0] - 1 if index + 1 < len(marks) else len(record)
                pairs.append((key, record[begin:end].strip() if end > begin else ""))
        out.append(pairs)
    return out


def to_json(recs: list[list[tuple[str, str]]], multi: Sequence[str] = ()) -> list[Any]:
    """Convert records into JSON-friendly values.

    Args:
        recs: Output of :func:`records`.
        multi: Keys that repeat and must accumulate into a list.

    Returns:
        A list where each record is a string (unkeyed) or a dict with
        lower-cased snake keys.
    """
    out: list[Any] = []
    for pairs in recs:
        if len(pairs) == 1 and not pairs[0][0]:
            out.append(pairs[0][1])
            continue
        item: dict[str, Any] = {}
        for key, value in pairs:
            name = key.lower().replace(" ", "_")
            if key in multi:
                bucket = item.setdefault(name, [])
                if isinstance(bucket, list):
                    bucket.append(value)
            else:
                item[name] = value
        out.append(item)
    return out


def plain_list(cell: str) -> list[str]:
    """Split a ``::``-separated plain list cell."""
    return [part.strip() for part in str(cell or "").split("::") if part.strip()]


def _first_csv(payload: bytes) -> str:
    """Return the first CSV member of a zip payload as text."""
    for _name, blob in zip_members(payload, suffix=".csv"):
        return blob.decode("utf-8", "replace")
    return ""


def _reader(csv_text: str) -> tuple[csv.DictReader, list[str]]:
    """Build a flexible DictReader with normalized header names."""
    reader = csv.DictReader(io.StringIO(csv_text))
    names = [str(name or "").strip().lstrip("'") for name in reader.fieldnames or []]
    reader.fieldnames = names
    return reader, names


def _cell(row: Mapping[str, Any], names: Sequence[str], column: str) -> str:
    """Return one column value by its normalized header name."""
    if column not in names:
        return ""
    return str(row.get(column, "") or "")


def _parse_cwe(csv_text: str) -> list[dict[str, Any]]:
    """Parse the CWE CSV into rows."""
    reader, names = _reader(csv_text)
    rows: list[dict[str, Any]] = []
    for row in reader:
        try:
            cwe_id = int(_cell(row, names, "CWE-ID"))
        except ValueError:
            continue
        capec = [int(token) for token in _cell(row, names, "Related Attack Patterns").split("::") if token.strip().isdigit()]
        rows.append(
            {
                "kind": KIND_CWE,
                "id": cwe_id,
                "name": _cell(row, names, "Name"),
                "abstraction": _cell(row, names, "Weakness Abstraction"),
                "description": _cell(row, names, "Description"),
                "extended": _cell(row, names, "Extended Description"),
                "alt_terms": to_json(records(_cell(row, names, "Alternate Terms"), ["TERM", "DESCRIPTION"])),
                "consequences": to_json(
                    records(_cell(row, names, "Common Consequences"), ["SCOPE", "IMPACT", "NOTE", "LIKELIHOOD"]),
                    ["SCOPE", "IMPACT"],
                ),
                "detection": to_json(
                    records(
                        _cell(row, names, "Detection Methods"),
                        ["METHOD", "DESCRIPTION", "EFFECTIVENESS", "EFFECTIVENESS NOTES", "DETECTION METHOD ID"],
                    )
                ),
                "mitigations": to_json(
                    records(
                        _cell(row, names, "Potential Mitigations"),
                        ["PHASE", "STRATEGY", "DESCRIPTION", "EFFECTIVENESS", "EFFECTIVENESS NOTES", "MITIGATION ID"],
                    ),
                    ["PHASE"],
                ),
                "examples": to_json(
                    records(_cell(row, names, "Observed Examples"), ["REFERENCE", "DESCRIPTION", "LINK"])
                ),
                "platforms": to_json(
                    records(
                        _cell(row, names, "Applicable Platforms"),
                        [
                            "LANGUAGE NAME",
                            "LANGUAGE CLASS",
                            "LANGUAGE PREVALENCE",
                            "TECHNOLOGY NAME",
                            "TECHNOLOGY CLASS",
                            "TECHNOLOGY PREVALENCE",
                            "OPERATING SYSTEM CLASS",
                            "OPERATING SYSTEM NAME",
                            "OPERATING SYSTEM PREVALENCE",
                            "ARCHITECTURE CLASS",
                            "ARCHITECTURE NAME",
                            "ARCHITECTURE PREVALENCE",
                        ],
                    )
                ),
                "capec": capec,
                "likelihood": _cell(row, names, "Likelihood of Exploit"),
            }
        )
    return rows


def _parse_capec(csv_text: str) -> list[dict[str, Any]]:
    """Parse the CAPEC CSV into rows with ATT&CK technique links."""
    reader, names = _reader(csv_text)
    rows: list[dict[str, Any]] = []
    for row in reader:
        try:
            capec_id = int(_cell(row, names, "ID"))
        except ValueError:
            continue
        taxonomy = records(
            _cell(row, names, "Taxonomy Mappings"),
            ["TAXONOMY NAME", "ENTRY ID", "ENTRY NAME", "MAPPING FIT"],
        )
        attack: list[str] = []
        for record in taxonomy:
            pairs = dict(record)
            if pairs.get("TAXONOMY NAME") != "ATTACK":
                continue
            entry = pairs.get("ENTRY ID", "").strip()
            if entry:
                attack.append(f"T{entry.lstrip('T')}")
        rows.append(
            {
                "kind": KIND_CAPEC,
                "id": capec_id,
                "name": _cell(row, names, "Name"),
                "description": _cell(row, names, "Description"),
                "likelihood": _cell(row, names, "Likelihood Of Attack"),
                "severity": _cell(row, names, "Typical Severity"),
                "flow": to_json(
                    records(
                        _cell(row, names, "Execution Flow"),
                        ["STEP", "PHASE", "DESCRIPTION", "TECHNIQUE"],
                    ),
                    ["TECHNIQUE"],
                ),
                "prerequisites": plain_list(_cell(row, names, "Prerequisites")),
                "skills": to_json(records(_cell(row, names, "Skills Required"), ["SKILL", "LEVEL"])),
                "mitigations": plain_list(_cell(row, names, "Mitigations")),
                "examples": plain_list(_cell(row, names, "Example Instances")),
                "attack": attack,
            }
        )
    return rows


def parse(documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse CWE and CAPEC archives into one row list.

    Args:
        documents: ``(url, payload)`` pairs; the URL decides the catalog
            (``capec`` vs ``cwe``) with the CSV header as fallback.
        params: Feed parameters (unused).

    Returns:
        CWE rows followed by CAPEC rows.
    """
    cwe_rows: list[dict[str, Any]] = []
    capec_rows: list[dict[str, Any]] = []
    for url, payload in documents:
        csv_text = _first_csv(payload)
        if not csv_text:
            continue
        lowered = f"{url} {csv_text[:4000]}".lower()
        if "capec" in lowered:
            capec_rows.extend(_parse_capec(csv_text))
        else:
            cwe_rows.extend(_parse_cwe(csv_text))
    return cwe_rows + capec_rows


__all__ = ["KIND_CAPEC", "KIND_CWE", "NAME", "parse", "plain_list", "records", "to_json"]
