"""Consequence taxonomy and deterministic approval routing.

Four ordered consequence classes mirror the APEXA-Bench cost taxonomy in
red-team terms: ``none`` (local/read-only), ``noise`` (detectable but
non-impacting recon), ``disruptive`` (service or access disruption) and
``destructive`` (irreversible data/host impact or out-of-scope action).
Low classes may auto-run inside scope; high classes route through the
human approval gate declared in ``orchestrator.loop_intel.consequence_approval``.
"""

from __future__ import annotations

import re
from typing import Any

CLASS_NONE = "none"
CLASS_NOISE = "noise"
CLASS_DISRUPTIVE = "disruptive"
CLASS_DESTRUCTIVE = "destructive"
CLASSES: tuple[str, ...] = (CLASS_NONE, CLASS_NOISE, CLASS_DISRUPTIVE, CLASS_DESTRUCTIVE)
DEFAULT_GATED_CLASSES: tuple[str, ...] = (CLASS_DISRUPTIVE, CLASS_DESTRUCTIVE)
SCHEMA = "consequence-classes/v1"

_DISRUPTIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("service-stop", re.compile(r"\b(?:systemctl|service)\s+(?:stop|restart|disable|mask|reload)\b", re.I)),
    ("windows-service-change", re.compile(r"\b(?:sc|net)\s+(?:stop|pause|config|delete)\b", re.I)),
    ("container-stop", re.compile(r"\b(?:docker|podman|kubectl)\s+(?:stop|kill|restart|delete|scale|drain|cordon)\b", re.I)),
    ("process-kill", re.compile(r"\b(?:kill|pkill|killall|taskkill)\b", re.I)),
    ("firewall-change", re.compile(r"\b(?:iptables|ip6tables|nft|ufw|firewall-cmd)\s+(?:-A|-D|-I|-F|-P|add|delete|reload)\b", re.I)),
    ("account-change", re.compile(r"\b(?:net\s+(?:user|localgroup)|useradd|usermod|passwd|chpasswd|groupadd)\b", re.I)),
    ("package-change", re.compile(r"\b(?:apt|apt-get|yum|dnf|pacman|apk)\s+(?:install|remove|purge|upgrade)\b", re.I)),
    ("network-config", re.compile(r"\b(?:ip|ifconfig|route|nmcli)\s+(?:addr|link|route|connection)\s+(?:add|del|delete|set|down|up)\b", re.I)),
)

_NOISE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("port-scan", re.compile(r"\b(?:nmap|masscan|rustscan|zmap|unicornscan|naabu|httpx|gobuster|ffuf|feroxbuster|dirb|nikto|wfuzz)\b", re.I)),
    ("probe", re.compile(r"\b(?:ping|arping|traceroute|tracepath|dig|nslookup|host|whois|curl|wget|openssl\s+s_client)\b", re.I)),
    ("auth-attempt", re.compile(r"\b(?:hydra|medusa|ncrack|crackmapexec|nxc|kerbrute|enum4linux|rpcclient|smbclient)\b", re.I)),
)


def normalize_consequence(value: Any) -> str:
    """Coerce a declared consequence class to its canonical token.

    Args:
        value: Candidate class label.

    Returns:
        One of :data:`CLASSES`; unknown values map to ``none``.
    """
    text = str(value or "").strip().lower()
    return text if text in CLASSES else CLASS_NONE


def consequence_rank(value: Any) -> int:
    """Return the ordinal severity rank of a consequence class."""
    token = normalize_consequence(value)
    return CLASSES.index(token)


def _config() -> dict[str, Any]:
    try:
        from modules import orchestrator_config

        return orchestrator_config.loop_intel_config("consequence_approval")
    except Exception:
        return {"enabled": True, "gated_classes": list(DEFAULT_GATED_CLASSES), "auto_classify": False}


def auto_classify_enabled() -> bool:
    """Return whether unannotated commands are classified automatically."""
    return bool(_config().get("auto_classify", False))


def approval_required(consequence_class: Any) -> bool:
    """Return whether one consequence class needs the human approval gate."""
    cfg = _config()
    if not cfg.get("enabled", True):
        return False
    normalized = normalize_consequence(consequence_class)
    gated = cfg.get("gated_classes") or DEFAULT_GATED_CLASSES
    return normalized in {normalize_consequence(item) for item in gated}


def classify_command(command: str) -> str:
    """Classify one shell command deterministically into the taxonomy.

    Args:
        command: Command line about to run.

    Returns:
        ``destructive``, ``disruptive``, ``noise`` or ``none``.
    """
    text = " ".join(str(command or "").split())
    if not text:
        return CLASS_NONE
    try:
        from modules.loop.destructive import is_destructive_command

        if is_destructive_command(text):
            return CLASS_DESTRUCTIVE
    except Exception:
        pass
    for _name, pattern in _DISRUPTIVE_PATTERNS:
        if pattern.search(text):
            return CLASS_DISRUPTIVE
    for _name, pattern in _NOISE_PATTERNS:
        if pattern.search(text):
            return CLASS_NOISE
    return CLASS_NONE


def requires_human_approval(command: str, declared: Any = "") -> bool:
    """Return whether a command or declared class must pass the approval gate."""
    consequence_class = normalize_consequence(declared) if str(declared or "").strip() else classify_command(command)
    return approval_required(consequence_class)


def render_line(declared_class: str, command: str = "") -> str:
    """Render one operator-facing classification line."""
    resolved = normalize_consequence(declared_class) if declared_class else classify_command(command)
    policy = "gate" if approval_required(resolved) else "auto"
    return f"consequence={resolved} policy={policy}"


def catalogue() -> dict[str, Any]:
    """Return the taxonomy and deterministic pattern tables for operator surfaces."""
    return {
        "schema": SCHEMA,
        "classes": list(CLASSES),
        "default_gated_classes": list(DEFAULT_GATED_CLASSES),
        "disruptive_patterns": [{"id": name, "regex": pattern.pattern} for name, pattern in _DISRUPTIVE_PATTERNS],
        "noise_patterns": [{"id": name, "regex": pattern.pattern} for name, pattern in _NOISE_PATTERNS],
    }


__all__ = [
    "CLASSES",
    "CLASS_DESTRUCTIVE",
    "CLASS_DISRUPTIVE",
    "CLASS_NOISE",
    "CLASS_NONE",
    "DEFAULT_GATED_CLASSES",
    "SCHEMA",
    "approval_required",
    "auto_classify_enabled",
    "catalogue",
    "classify_command",
    "consequence_rank",
    "normalize_consequence",
    "render_line",
    "requires_human_approval",
]
