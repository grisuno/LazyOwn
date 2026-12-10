#!/usr/bin/env python3
"""
modules/detection_oracle.py
============================
Blue Team Mirror — predicts detection probability for a given action before
it is executed by the autonomous loop or a hive-mind drone.

Maps LazyOwn action categories and specific command patterns to sigma-lite
detection rules, predicted log sources, and an aggregated detection probability
score in [0.0, 1.0].

Design principles
-----------------
- Single Responsibility : detection prediction only; no command execution
- Open/Closed           : new sigma rules added via _SIGMA_RULES list only
- Liskov Substitution   : IDetectionOracle defines the contract
- Interface Segregation : IDetectionOracle exposes only assess() and probability()
- Dependency Inversion  : callers depend on IDetectionOracle, not DetectionOracle

Usage
-----
    from modules.detection_oracle import get_oracle

    oracle = get_oracle()
    assessment = oracle.assess("mimikatz", "sekurlsa::logonpasswords", "credential")
    if assessment.is_high_risk:
        print(f"High detection risk ({assessment.probability:.0%}): "
              f"{assessment.sigma_names}")
        print(assessment.recommendation)
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from modules.detection_feed import DetectionFeed

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SigmaRule:
    """Lightweight representation of a Sigma-compatible detection rule."""

    rule_id: str
    name: str
    log_source: str  # e.g. "windows/security", "network/firewall"
    mitre_technique: str  # e.g. "T1003.001"
    base_probability: float  # inherent detection probability in [0.0, 1.0]
    keywords: tuple[str, ...]
    category_tags: tuple[str, ...]  # action category labels that trigger this rule


@dataclass
class DetectionAssessment:
    """Result returned by DetectionOracle.assess()."""

    command: str
    action_category: str
    probability: float  # final score in [0.0, 1.0]
    triggered_rules: list[str]  # matched rule_ids
    predicted_log_sources: list[str]  # log sources where evidence would appear
    sigma_names: list[str]  # human-readable rule names
    recommendation: str  # operator-facing mitigation advice

    @property
    def is_high_risk(self) -> bool:
        """Return True when detection probability is 70% or higher."""
        return self.probability >= 0.70

    @property
    def is_critical_risk(self) -> bool:
        """Return True when detection probability is 90% or higher."""
        return self.probability >= 0.90


# ---------------------------------------------------------------------------
# Interface (I — Interface Segregation, D — Dependency Inversion)
# ---------------------------------------------------------------------------


class IDetectionOracle(ABC):
    """Read-only contract for detection probability assessment."""

    @abstractmethod
    def assess(
        self,
        command: str,
        args: str,
        action_category: str,
        benign_alternatives: Sequence[str] | None = None,
    ) -> DetectionAssessment:
        """Return a full DetectionAssessment for the given action."""

    @abstractmethod
    def probability(
        self,
        command: str,
        args: str,
        action_category: str,
        benign_alternatives: Sequence[str] | None = None,
    ) -> float:
        """Return only the probability score in [0.0, 1.0]."""


# ---------------------------------------------------------------------------
# Sigma-lite rule catalog (O — Open/Closed: extend this list, not the class)
# ---------------------------------------------------------------------------

_SIGMA_RULES: list[SigmaRule] = [
    # ── Credential Access ────────────────────────────────────────────────────
    SigmaRule(
        rule_id="LAZ-001",
        name="LSASS Memory Access",
        log_source="windows/security",
        mitre_technique="T1003.001",
        base_probability=0.95,
        keywords=("mimikatz", "sekurlsa", "lsass", "procdump", "pypykatz"),
        category_tags=("credential",),
    ),
    SigmaRule(
        rule_id="LAZ-002",
        name="SAM / NTDS Dump",
        log_source="windows/security",
        mitre_technique="T1003.002",
        base_probability=0.90,
        keywords=("secretsdump", "hashdump", "ntds.dit", "reg save sam"),
        category_tags=("credential",),
    ),
    SigmaRule(
        rule_id="LAZ-003",
        name="Kerberoasting / AS-REP Roasting",
        log_source="windows/security",
        mitre_technique="T1558.003",
        base_probability=0.80,
        keywords=("kerberoasting", "asrep", "kerbrute", "getuserspns"),
        category_tags=("credential", "enum"),
    ),
    # ── Lateral Movement ─────────────────────────────────────────────────────
    SigmaRule(
        rule_id="LAZ-004",
        name="Pass-the-Hash Activity",
        log_source="windows/security",
        mitre_technique="T1550.002",
        base_probability=0.85,
        keywords=("pass-the-hash", "wmiexec", "psexec", "smbexec", "atexec", "dcomexec"),
        category_tags=("lateral",),
    ),
    SigmaRule(
        rule_id="LAZ-005",
        name="Evil-WinRM / Remote PowerShell",
        log_source="windows/powershell",
        mitre_technique="T1021.006",
        base_probability=0.75,
        keywords=("evil-winrm", "winrm", "powershell remoting"),
        category_tags=("intrusion", "lateral"),
    ),
    # ── Privilege Escalation ─────────────────────────────────────────────────
    SigmaRule(
        rule_id="LAZ-006",
        name="Suspicious Sudo / SUID Execution",
        log_source="linux/syslog",
        mitre_technique="T1548.003",
        base_probability=0.65,
        keywords=("sudo -l", "suid", "gtfobins", "suid3num", "linpeas", "winpeas"),
        category_tags=("privesc",),
    ),
    SigmaRule(
        rule_id="LAZ-007",
        name="UAC Bypass / Token Impersonation",
        log_source="windows/security",
        mitre_technique="T1548.002",
        base_probability=0.82,
        keywords=("bypassuac", "getsystem", "impersonatetoken", "token duplication"),
        category_tags=("privesc",),
    ),
    # ── Exploitation ─────────────────────────────────────────────────────────
    SigmaRule(
        rule_id="LAZ-008",
        name="Meterpreter / Metasploit Session",
        log_source="network/ids",
        mitre_technique="T1059",
        base_probability=0.92,
        keywords=("meterpreter", "msfconsole", "msfvenom", "metasploit"),
        category_tags=("exploit", "payload"),
    ),
    SigmaRule(
        rule_id="LAZ-009",
        name="SQLMap / SQL Injection Probe",
        log_source="network/webserver",
        mitre_technique="T1190",
        base_probability=0.85,
        keywords=("sqlmap", "union select", "1=1--", "sql injection"),
        category_tags=("exploit",),
    ),
    # ── Reconnaissance ───────────────────────────────────────────────────────
    SigmaRule(
        rule_id="LAZ-010",
        name="Aggressive Network Scan",
        log_source="network/firewall",
        mitre_technique="T1046",
        base_probability=0.60,
        keywords=("masscan", "-sv -sc", "--script vuln", "lazynmap"),
        category_tags=("recon",),
    ),
    SigmaRule(
        rule_id="LAZ-011",
        name="LDAP / BloodHound Enumeration",
        log_source="windows/security",
        mitre_technique="T1069.002",
        base_probability=0.55,
        keywords=("ldapsearch", "ldapdomaindump", "bloodhound", "bloodhound-python"),
        category_tags=("enum", "recon"),
    ),
    # ── Payload / C2 ─────────────────────────────────────────────────────────
    SigmaRule(
        rule_id="LAZ-012",
        name="Reverse Shell Connection",
        log_source="network/firewall",
        mitre_technique="T1105",
        base_probability=0.87,
        keywords=("reverse_shell", "bash -i", "nc -e", "socat", "mkfifo /tmp"),
        category_tags=("payload", "intrusion"),
    ),
    SigmaRule(
        rule_id="LAZ-013",
        name="AMSI / AV Bypass Attempt",
        log_source="windows/security",
        mitre_technique="T1562.001",
        base_probability=0.88,
        keywords=("amsi", "disableav", "darkarmour", "bypass defender", "add-mppreference", "set-mppreference"),
        category_tags=("payload",),
    ),
    # ── Brute Force ──────────────────────────────────────────────────────────
    SigmaRule(
        rule_id="LAZ-014",
        name="Password Brute Force (Multiple Failures)",
        log_source="windows/security",
        mitre_technique="T1110",
        base_probability=0.75,
        keywords=("hydra", "medusa", "crackmapexec -p", "password spray", "kerbrute"),
        category_tags=("brute_force",),
    ),
    # ── SMB Enumeration ──────────────────────────────────────────────────────
    SigmaRule(
        rule_id="LAZ-015",
        name="SMB Share Enumeration",
        log_source="network/smb",
        mitre_technique="T1021.002",
        base_probability=0.45,
        keywords=("smbmap", "smbclient", "enum_smb", "enum4linux", "rpcclient"),
        category_tags=("enum",),
    ),
    # ── Stealth / Evasion ────────────────────────────────────────────────────
    SigmaRule(
        rule_id="LAZ-016",
        name="Polymorphic / Obfuscated Payload",
        log_source="windows/security",
        mitre_technique="T1027",
        base_probability=0.70,
        keywords=("obfusc", "encode", "xor", "base64 -d", "iex", "invoke-expression"),
        category_tags=("payload",),
    ),
    SigmaRule(
        rule_id="LAZ-017",
        name="Process Hollowing / Injection",
        log_source="windows/sysmon",
        mitre_technique="T1055",
        base_probability=0.88,
        keywords=("process hollow", "inject", "shellcode", "virtualalloc", "writeprocessmemory"),
        category_tags=("payload", "exploit"),
    ),
    SigmaRule(
        rule_id="LAZ-018",
        name="Cloud Identity Token and Role Abuse",
        log_source="cloud/identity",
        mitre_technique="T1078.004",
        base_probability=0.70,
        keywords=("service principal", "managed identity", "role assignment", "oauth", "consent", "sign-in"),
        category_tags=("intrusion", "privesc"),
    ),
    SigmaRule(
        rule_id="LAZ-019",
        name="Cloud Control Plane Remote Execution",
        log_source="cloud/control-plane",
        mitre_technique="T1059",
        base_probability=0.75,
        keywords=("run command", "run-command", "vmruncommand", "key vault", "sas token", "storage account key"),
        category_tags=("lateral", "exploit"),
    ),
    SigmaRule(
        rule_id="LAZ-020",
        name="Container Audit Exec and Privileged Workload",
        log_source="cloud/kubernetes",
        mitre_technique="T1610",
        base_probability=0.65,
        keywords=("kubectl exec", "privileged pod", "service account token", "kubelet", "etcd", "pod escape"),
        category_tags=("lateral", "privesc"),
    ),
    SigmaRule(
        rule_id="LAZ-021",
        name="Certificate Services Abuse",
        log_source="windows/security",
        mitre_technique="T1649",
        base_probability=0.80,
        keywords=("certipy", "esc1", "esc8", "certificate template", "request_certificate", "adcs"),
        category_tags=("privesc", "credential"),
    ),
    SigmaRule(
        rule_id="LAZ-022",
        name="Directory Replication and NTDS Copy",
        log_source="windows/security",
        mitre_technique="T1003.003",
        base_probability=0.90,
        keywords=("drsuapi", "dcsync", "ntdsutil", "shadow copy", "vssadmin", "ntds.dit"),
        category_tags=("credential",),
    ),
    SigmaRule(
        rule_id="LAZ-023",
        name="Application Layer Egress and C2 Channel",
        log_source="network/firewall",
        mitre_technique="T1071",
        base_probability=0.55,
        keywords=("egress", "proxy", "beacon", "dns tunnel", "http/tls", "c2 channel"),
        category_tags=("c2", "intrusion"),
    ),
    SigmaRule(
        rule_id="LAZ-024",
        name="Firewall or Egress Control Tampering",
        log_source="windows/security",
        mitre_technique="T1562.004",
        base_probability=0.70,
        keywords=("iptables -f", "ufw disable", "firewall-cmd", "netsh advfirewall", "set-mppreference"),
        category_tags=("payload", "evasion"),
    ),
]

# ---------------------------------------------------------------------------
# Category-level fallback probabilities (used when no rule keyword matches)
# ---------------------------------------------------------------------------

_CATEGORY_BASE_PROBABILITY: dict[str, float] = {
    "recon": 0.20,
    "enum": 0.30,
    "brute_force": 0.70,
    "exploit": 0.82,
    "intrusion": 0.60,
    "privesc": 0.65,
    "credential": 0.85,
    "lateral": 0.75,
    "payload": 0.80,
    "other": 0.25,
}

_BENIGN_DAMPENING = 0.5
_BENIGN_MIN_TOKEN_LEN = 3


def _benign_alternative_matches(command: str, args: str, benign_alternatives: Sequence[str]) -> bool:
    """Return True when a declared benign alternative overlaps the command.

    Matching is whole-token and bounded: tokens shorter than three
    characters are ignored and the alternative must share at least one
    word with the command+args vocabulary, so a declared twin like
    ``scheduled defender scan`` matches ``run defender scan`` but never
    flag-soup alone.

    Args:
        command: Command token.
        args: Command arguments line.
        benign_alternatives: Declared benign twin descriptions.

    Returns:
        True when at least one alternative overlaps.
    """
    haystack = set(re.findall(r"[a-z0-9]+", f"{command} {args}".lower()))
    for alternative in benign_alternatives:
        needle = {
            token for token in re.findall(r"[a-z0-9]+", str(alternative).lower()) if len(token) >= _BENIGN_MIN_TOKEN_LEN
        }
        if needle and needle & haystack:
            return True
    return False


# ---------------------------------------------------------------------------
# Mitigation advice per risk tier
# ---------------------------------------------------------------------------

_STEALTH_ADVICE: dict[str, str] = {
    "credential": "Consider using DCSync over LDAP instead of direct LSASS access.",
    "lateral": "Use native LOLBas tools (e.g. msiexec, regsvr32) to blend with legitimate traffic.",
    "payload": "Apply polymorphic encoding and stage payload in memory only; avoid dropping files to disk.",
    "privesc": "Prefer service misconfigurations over known-CVE exploits to reduce detection rule hits.",
    "brute_force": "Use password-spraying with slow intervals (one attempt per 30 min) "
    "to stay below lockout and SIEM thresholds.",
    "exploit": "Fingerprint the target first and select a PoC that avoids known AV/EDR signatures.",
    "recon": "Limit scan rate; use passive OSINT sources before active probing.",
    "enum": "Favour read-only LDAP and Kerberos queries over noisy SMB enumeration.",
    "intrusion": "Use encrypted channels (SSH, HTTPS-based C2) to reduce clelazyt signatures in network logs.",
    "other": "Review the detection rules matched and consult the evasion advisor.",
}


# ---------------------------------------------------------------------------
# DetectionOracle (L — Liskov-substitutable via IDetectionOracle)
# ---------------------------------------------------------------------------


class DetectionOracle(IDetectionOracle):
    """
    Maps a (command, args, action_category) triple to a detection probability.

    Matching algorithm
    ------------------
    1. Scan all sigma rules for keyword hits in the lowercased command+args.
    2. Include rules whose category_tags overlap with action_category.
    3. Boost matched rule probabilities by 10% when both keyword AND category hit.
    4. Aggregate using the OR-probability formula:
           P = 1 - prod(1 - effective_p_i)
    5. Clamp result to [0.0, 1.0].
    6. Fall back to _CATEGORY_BASE_PROBABILITY when no rules matched.
    """

    def __init__(
        self,
        rules: list[SigmaRule] | None = None,
        feed: DetectionFeed | None = None,
        calibration: dict[str, float] | None = None,
        calibration_weight: float = 0.0,
    ) -> None:
        self._rules: list[SigmaRule] = rules if rules is not None else _SIGMA_RULES
        self._feed = feed
        self._calibration: dict[str, float] = dict(calibration or {})
        self._calibration_weight = max(0.0, min(1.0, float(calibration_weight or 0.0)))

    def refresh(self) -> int:
        """Update rules from the detection feed (if available).

        Downloads new Sigma rules from the feed source, caches them locally,
        and merges them with the existing static rules.  Also adjusts
        probabilities based on historical detection feedback.

        Returns:
            Number of new rules added to the oracle.
        """
        if self._feed is None:
            try:
                from modules.detection_feed import get_feed

                self._feed = get_feed()
            except Exception as exc:
                log.debug("DetectionOracle: feed unavailable: %s", exc)
                return 0

        new_rules = self._feed.update_rules()
        if new_rules:
            existing_ids = {r.rule_id for r in self._rules}
            merged = [r for r in self._rules]
            for rule in new_rules:
                if rule.rule_id not in existing_ids:
                    merged.append(rule)
            self._rules = merged
            log.info("DetectionOracle: %d rules added from feed", len(new_rules))

        self._feed.adjust_from_feedback()
        if self._calibration_weight > 0:
            self._calibration = self._feed.calibration()

        return len(new_rules)

    def technique_for_rules(self, rule_ids: Sequence[str]) -> str:
        """Return the first technique bound to any of the given rule ids.

        Args:
            rule_ids: Rule identifiers to resolve.

        Returns:
            Technique id, or an empty string when none match.
        """
        wanted = {str(rule_id) for rule_id in rule_ids}
        for rule in self._rules:
            if rule.rule_id in wanted:
                return rule.mitre_technique
        return ""

    # IDetectionOracle --------------------------------------------------------

    def assess(
        self,
        command: str,
        args: str,
        action_category: str,
        benign_alternatives: Sequence[str] | None = None,
    ) -> DetectionAssessment:
        """Assess the detection risk of a command, dampened by benign twins.

        Threat-informed defense contract: a ``benign_alternatives`` entry
        overlapping the command vocabulary means the flagged behaviour is
        plausibly a benign twin (scheduled scans, managed agents); the
        derived log-noise score is dampened and the sigma evidence is
        kept attached so consumers see both the risk and its benign
        explanation.

        Args:
            command: Command token.
            args: Command arguments line.
            action_category: Opsec action category.
            benign_alternatives: Chain step alternatives explicating the
                benign counterpart of this action.

        Returns:
            DetectionAssessment with the dampened probability when a
            declared alternative overlaps the command.
        """
        text = (command + " " + args).lower()
        matched = self._match_rules(text, action_category)
        probability = self._aggregate_probability(matched, action_category)
        dampened = bool(matched) and _benign_alternative_matches(command, args, benign_alternatives or [])
        if dampened:
            probability = round(min(1.0, probability * _BENIGN_DAMPENING), 4)
            recommendation = "benign alternative declared: " + self._build_recommendation(
                probability, matched, action_category
            )
        else:
            recommendation = self._build_recommendation(probability, matched, action_category)

        return DetectionAssessment(
            command=command,
            action_category=action_category,
            probability=probability,
            triggered_rules=[r.rule_id for r in matched],
            predicted_log_sources=list(dict.fromkeys(r.log_source for r in matched)),
            sigma_names=[r.name for r in matched],
            recommendation=recommendation,
        )

    def probability(
        self,
        command: str,
        args: str,
        action_category: str,
        benign_alternatives: Sequence[str] | None = None,
    ) -> float:
        """Return the detection probability, honouring benign alternatives."""
        return self.assess(command, args, action_category, benign_alternatives=benign_alternatives).probability

    # Internal helpers --------------------------------------------------------

    def _match_rules(self, text: str, action_category: str) -> list[SigmaRule]:
        """
        A rule matches when EITHER condition holds:
        - A keyword from the rule appears in the command text (direct evidence), OR
        - The action category matches AND at least one keyword was found globally.

        Category-only matches (no keyword in command text) are NOT included
        because that would assign high detection probability to low-noise commands
        that merely belong to a broadly-defined category (e.g. 'dig' as recon).
        The category tag is used exclusively to boost the probability of already-
        matched rules via _effective_probability().
        """
        matched: list[SigmaRule] = []
        for rule in self._rules:
            keyword_hit = any(kw.lower() in text for kw in rule.keywords)
            if keyword_hit:
                matched.append(rule)
        return matched

    def _effective_probability(self, rule: SigmaRule, action_category: str) -> float:
        """
        Return the effective probability for a matched rule.

        The base probability is blended with the locally calibrated rate
        when a weight is configured; the 10% category boost then applies
        to the blended value. The blend is one-way: calibration may raise
        the risk estimate but never lower it, because a low corpus rate for
        a technique is absence of evidence (weak labels, small samples),
        not evidence that the action became stealthier.
        """
        probability = rule.base_probability
        calibrated = self._calibration.get(rule.rule_id)
        if calibrated is not None and self._calibration_weight > 0:
            weight = self._calibration_weight
            blended = (1.0 - weight) * probability + weight * float(calibrated)
            probability = max(probability, blended)
        if action_category in rule.category_tags:
            return min(1.0, probability * 1.10)
        return probability

    def _aggregate_probability(
        self,
        matched: list[SigmaRule],
        action_category: str,
    ) -> float:
        """
        Aggregate per-rule probabilities using the OR-probability formula so
        that each additional rule increases (rather than replaces) the total risk.
        """
        if not matched:
            return _CATEGORY_BASE_PROBABILITY.get(action_category, 0.25)
        complement = 1.0
        for rule in matched:
            complement *= 1.0 - self._effective_probability(rule, action_category)
        return round(min(1.0, 1.0 - complement), 4)

    @staticmethod
    def _build_recommendation(
        probability: float,
        matched: list[SigmaRule],
        action_category: str,
    ) -> str:
        if probability < 0.40:
            tier_label = "Low detection risk — proceed normally."
        elif probability < 0.70:
            tier_label = f"Moderate detection risk ({probability:.0%})."
        else:
            tier_label = f"High detection risk ({probability:.0%}) — consider an evasive alternative."

        category_advice = _STEALTH_ADVICE.get(action_category, _STEALTH_ADVICE["other"])

        if matched:
            log_sources = ", ".join(dict.fromkeys(r.log_source for r in matched))
            techniques = ", ".join(dict.fromkeys(r.mitre_technique for r in matched))
            return (
                f"{tier_label} "
                f"Evidence predicted in: [{log_sources}]. "
                f"MITRE: {techniques}. "
                f"Stealth advice: {category_advice}"
            )

        return f"{tier_label} Stealth advice: {category_advice}"


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_default_oracle: DetectionOracle | None = None


def _configured_calibration() -> tuple[dict[str, float], float]:
    """Return the persisted calibration and its configured weight.

    Calibration is an opt-in of the reference-corpus feature: it is applied
    only when that feature is enabled and a non-zero weight is configured,
    so disabling the corpus fully disables the blend.
    """
    try:
        from modules import orchestrator_config
    except ImportError:
        return {}, 0.0
    settings = orchestrator_config.reference_corpus_config()
    if not settings.get("enabled", True):
        return {}, 0.0
    try:
        weight = float(settings.get("calibration_weight", 0.0) or 0.0)
    except (TypeError, ValueError):
        weight = 0.0
    if weight <= 0:
        return {}, 0.0
    try:
        from modules.detection_feed import get_feed

        return get_feed().calibration(), weight
    except OSError as exc:
        log.warning("DetectionOracle: calibration unavailable: %s", exc)
        return {}, weight


def get_oracle() -> DetectionOracle:
    """Return (or create) the module-level singleton DetectionOracle."""
    global _default_oracle
    if _default_oracle is None:
        calibration, weight = _configured_calibration()
        _default_oracle = DetectionOracle(calibration=calibration, calibration_weight=weight)
    return _default_oracle


def reset_oracle(oracle: DetectionOracle | None = None) -> None:
    """Replace the singleton so the next call reloads calibration.

    Args:
        oracle: Replacement instance, or None to rebuild lazily.
    """
    global _default_oracle
    _default_oracle = oracle


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="LazyOwn Detection Oracle — predict detection probability")
    parser.add_argument("command", help="Command name (e.g. mimikatz)")
    parser.add_argument("args", help="Command arguments")
    parser.add_argument("category", help="Action category (e.g. credential, lateral)")
    cli_args = parser.parse_args()

    oracle = DetectionOracle()
    assessment = oracle.assess(cli_args.command, cli_args.args, cli_args.category)

    print(f"Detection probability : {assessment.probability:.1%}")
    print(
        f"Risk level            : {'CRITICAL' if assessment.is_critical_risk else 'HIGH' if assessment.is_high_risk else 'LOW/MODERATE'}"
    )
    print(f"Triggered rules       : {', '.join(assessment.triggered_rules) or '(none)'}")
    print(f"Sigma rule names      : {', '.join(assessment.sigma_names) or '(none)'}")
    print(f"Predicted log sources : {', '.join(assessment.predicted_log_sources) or '(none)'}")
    print(f"Recommendation        : {assessment.recommendation}")
    sys.exit(0)
