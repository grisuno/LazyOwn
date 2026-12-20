"""EDR detection parsing and baseline/current delta classification.

Separated from the lab oracle so alert/telemetry parsing is a pure,
unit-testable responsibility and the oracle only orchestrates lab steps.
"""

from __future__ import annotations

import re
from typing import Any

from modules.beacon_mutation.matrix import (
    STATE_ABSENT,
    STATE_ALERTED,
    STATE_BLOCKED,
    STATE_INCONCLUSIVE,
    STATE_TELEMETRY_ONLY,
)

ALERT_RE = re.compile(
    r"(?i)\b(?:defender|windefend|msmpeng|edr|falcon|sentinel|crowdstrike|elastic|wazuh|"
    r"alert|blocked|quarantine|quarantined|detected|malicious|trojan|suspicious|threat|"
    r"malware|sophos|cortex|cylance|trellix|eset|velociraptor|tetragon|tracee|falco)\b"
)
BLOCK_RE = re.compile(
    r"(?i)\b(?:blocked|blocking|prevented|prevention|quarantined?|remediated|removed|deleted|"
    r"terminated|killed|denied|action(?:ed)?|restored)\b"
)
CLEAN_RE = re.compile(
    r"(?i)\b(?:no[_ ]threats?|no active|0 threats?|no malware|nothing found|no detections?|"
    r"no[_ ]alerts?|no[_ ]events?|clean)\b"
)
UNAVAILABLE_RE = re.compile(
    r"(?i)\b(?:no[_-](?:osquery|sysmon|audit|crowdsec|clamav|wazuh|falco|suricata|tetragon|"
    r"tracee|aide|rkhunter|snort|zeek|velociraptor|auditbeat)|command not found|not recognized|"
    r"operation not permitted|permission denied|tracefs unavailable|failed to create|no such file)\b"
)


def _compile_patterns(patterns: tuple[str, ...]) -> list[re.Pattern[str]]:
    """Compile regex patterns, skipping invalid expressions."""
    compiled: list[re.Pattern[str]] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(str(pattern), re.IGNORECASE))
        except re.error:
            continue
    return compiled


def _content_lines(text: str) -> list[str]:
    """Return stripped non-empty lines excluding PowerShell CLIXML noise."""
    return [
        line.strip()
        for line in str(text or "").strip().splitlines()
        if line.strip() and not line.startswith(("#< CLIXML", "<Objs "))
    ]


def pattern_hits(text: str, patterns: tuple[str, ...]) -> list[str]:
    """Return lines matching any declared pattern.

    Args:
        text: Captured command output.
        patterns: Regex pattern strings.

    Returns:
        Matching lines capped at 240 characters each.
    """
    hits: list[str] = []
    if not patterns:
        return hits
    compiled = _compile_patterns(patterns)
    for line in str(text or "").splitlines():
        line = line.strip()
        if line and any(regex.search(line) for regex in compiled):
            hits.append(line[:240])
    return hits


def parse_detection(
    output: str,
    command_ok: bool = True,
    extra_patterns: tuple[str, ...] = (),
    *,
    block_patterns: tuple[str, ...] = (),
    telemetry_patterns: tuple[str, ...] = (),
    telemetry_output: str | None = None,
    telemetry_command_ok: bool | None = None,
    allow_empty: bool = False,
) -> dict[str, Any]:
    """Parse alert and raw telemetry queries into one four-state verdict.

    Args:
        output: Detection query output.
        command_ok: Whether the detection command executed successfully.
        extra_patterns: Additional alert regex patterns.
        block_patterns: Prevention/block regex patterns.
        telemetry_patterns: Raw telemetry regex patterns.
        telemetry_output: Separate raw telemetry query output when provided.
        telemetry_command_ok: Success flag for the telemetry query.
        allow_empty: Permit empty output to count as verified telemetry.

    Returns:
        Mapping with state, verdict flags, matched lines and verification.
    """
    text = str(output or "").strip()
    lines = _content_lines(text)
    unavailable = any(UNAVAILABLE_RE.search(line) for line in lines)
    compiled_alerts = [ALERT_RE, *_compile_patterns(extra_patterns)]
    alerts = [
        line
        for line in lines
        if any(regex.search(line) for regex in compiled_alerts)
        and not CLEAN_RE.search(line)
        and not UNAVAILABLE_RE.search(line)
    ]
    compiled_blocks = [BLOCK_RE, *_compile_patterns(block_patterns)]
    blocked_alerts = [
        line
        for line in lines
        if any(regex.search(line) for regex in compiled_blocks)
        and not CLEAN_RE.search(line)
        and not UNAVAILABLE_RE.search(line)
    ]
    alerts = list(dict.fromkeys(alerts))
    telemetry_lines: list[str] = []
    telemetry_text = text
    telemetry_ok = bool(command_ok) if telemetry_command_ok is None else bool(telemetry_command_ok)
    if telemetry_output is not None:
        telemetry_text = str(telemetry_output or "").strip()
        raw_telemetry_lines = _content_lines(telemetry_text)
        telemetry_unavailable = any(UNAVAILABLE_RE.search(line) for line in raw_telemetry_lines)
        compiled_telemetry = _compile_patterns(telemetry_patterns)
        telemetry_lines = [
            line
            for line in raw_telemetry_lines
            if (not compiled_telemetry or any(regex.search(line) for regex in compiled_telemetry))
            and not CLEAN_RE.search(line)
            and not UNAVAILABLE_RE.search(line)
        ]
        telemetry_query_ok = telemetry_ok and not telemetry_unavailable and (bool(raw_telemetry_lines) or allow_empty)
    else:
        compiled_telemetry = _compile_patterns(telemetry_patterns)
        telemetry_lines = [
            line
            for line in lines
            if (not compiled_telemetry or any(regex.search(line) for regex in compiled_telemetry))
            and not CLEAN_RE.search(line)
            and not UNAVAILABLE_RE.search(line)
        ]
        telemetry_query_ok = bool(command_ok) and not unavailable and (bool(lines) or allow_empty)
    detect_verified = bool(command_ok) and not unavailable and (bool(lines) or allow_empty)
    verified = detect_verified and telemetry_query_ok
    if telemetry_output is not None:
        verified = verified and telemetry_query_ok
    blocked = bool(blocked_alerts)
    alerted = bool(alerts)
    detected = bool(blocked or alerted)
    if blocked:
        state = STATE_BLOCKED
    elif alerted:
        state = STATE_ALERTED
    elif not verified:
        state = STATE_INCONCLUSIVE
    elif telemetry_lines:
        state = STATE_TELEMETRY_ONLY
    else:
        state = STATE_ABSENT
    return {
        "detected": detected,
        "blocked": blocked,
        "alerted": alerted,
        "telemetry_only": state == STATE_TELEMETRY_ONLY,
        "state": state,
        "uncertain": not verified,
        "telemetry_verified": verified,
        "verified": verified,
        "alerts": alerts[:20],
        "blocked_alerts": blocked_alerts[:20],
        "telemetry_lines": telemetry_lines[:20],
        "output": text[-500:],
        "telemetry_output": telemetry_text[-500:],
        "unavailable": unavailable,
    }


def delta_detection(baseline: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Classify new alerts and telemetry relative to a baseline snapshot.

    Args:
        baseline: Detection mapping captured before the candidate launch.
        current: Detection mapping captured after launch and dwell.

    Returns:
        Delta mapping with the four-state classification.
    """
    base_alerts = {str(line) for line in (baseline.get("alerts") or [])}
    base_blocked = {str(line) for line in (baseline.get("blocked_alerts") or [])}
    base_telemetry = {str(line) for line in (baseline.get("telemetry_lines") or [])}
    now_alerts = [str(line) for line in (current.get("alerts") or [])]
    now_blocked = [str(line) for line in (current.get("blocked_alerts") or [])]
    now_telemetry = [str(line) for line in (current.get("telemetry_lines") or [])]
    fresh = [line for line in now_alerts if line not in base_alerts]
    fresh_blocked = [line for line in now_blocked if line not in base_blocked]
    fresh_telemetry = [line for line in now_telemetry if line not in base_telemetry]
    verified = bool(current.get("telemetry_verified")) and bool(baseline.get("telemetry_verified"))
    if fresh_blocked:
        state = STATE_BLOCKED
    elif fresh:
        state = STATE_ALERTED
    elif fresh_telemetry:
        state = STATE_TELEMETRY_ONLY
    elif verified:
        state = STATE_ABSENT
    else:
        state = STATE_INCONCLUSIVE
    return {
        "detected": bool(fresh_blocked or fresh),
        "blocked": bool(fresh_blocked),
        "alerts": fresh[:20],
        "blocked_alerts": fresh_blocked[:20],
        "telemetry_lines": fresh_telemetry[:20],
        "telemetry_only": state == STATE_TELEMETRY_ONLY,
        "state": state,
        "uncertain": not verified,
        "telemetry_verified": verified,
        "verified": verified,
        "output": str(current.get("output", "") or "")[-500:],
        "telemetry_output": str(current.get("telemetry_output", "") or "")[-500:],
        "baseline_alerts": len(base_alerts),
        "baseline_telemetry": len(base_telemetry),
    }


__all__ = [
    "ALERT_RE",
    "BLOCK_RE",
    "CLEAN_RE",
    "UNAVAILABLE_RE",
    "delta_detection",
    "parse_detection",
    "pattern_hits",
]
