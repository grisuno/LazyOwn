"""Loop skill packs: declarative, operator-toggleable capabilities for auto_loop.

Each skill pack groups the kill-chain phases, permissions, evidence kinds,
selectors and vetted chains one capability needs, plus the surface
references where operators can see and toggle it. The registry is the
single source of truth consumed by the selection cascade
(``modules.selection.skill_pack``), the Flask console, the GUI and the
TUIs. Pack order is the confirmed improvement order:

    web -> credentials -> pivot -> postexp -> ad -> beacon -> labs -> research
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from threading import Lock
from typing import Any

SKILLS_SCHEMA = "loop-skills/v1"
DEFAULT_PRIORITY = 4
RUN_CONTEXT_LOCK = Lock()
_RUN_CONTEXT: dict[str, Any] = {"skills": [], "lab": "", "experiment": ""}


@dataclass(frozen=True)
class SkillSurface:
    """Operator surfaces where a skill pack is visible and toggleable."""

    cli: str = ""
    flask: str = ""
    api: str = ""
    gui: str = ""
    tui: str = ""
    dashboard: str = ""


@dataclass(frozen=True)
class LoopSkill:
    """One declarative loop skill pack."""

    skill_id: str
    label: str
    order: int
    summary: str
    phases: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    evidence_kinds: tuple[str, ...] = ()
    chains: tuple[str, ...] = ()
    selectors: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    triggers: tuple[str, ...] = ()
    goal_keywords: tuple[str, ...] = ()
    requires_creds: bool = False
    requires_lab: bool = False
    autonomous: bool = True
    priority: int = DEFAULT_PRIORITY
    surface: SkillSurface = field(default_factory=SkillSurface)

    def as_dict(self, disabled: set[str] | None = None, lab_active: bool = False) -> dict[str, Any]:
        """Return the JSON-safe skill description for operator surfaces."""
        data = asdict(self)
        data["surface"] = asdict(self.surface)
        data["available"] = (not self.requires_lab) or lab_active
        data["enabled"] = self.skill_id not in (disabled or set()) and bool(data["available"])
        return data


_SKILL_SURFACE = SkillSurface(
    cli="lazy_skill packs",
    flask="/loop/skills",
    api="/api/loop/skills",
    gui="LoopsPanel.skills",
    tui="lazy_orchestrator:tab-skills",
    dashboard="dashboard_tui.skills",
)

SKILLS: tuple[LoopSkill, ...] = (
    LoopSkill(
        skill_id="web",
        label="Web application testing",
        order=10,
        summary="Fingerprint, content discovery, template/CVE probes and web exploit sweep.",
        phases=("recon", "enum", "exploit"),
        permissions=("http", "network"),
        evidence_kinds=("http_response", "banner", "finding"),
        chains=("ctf_web", "apt_web_panda", "apt_web_kitten", "apt_web_buffalo"),
        selectors=("skill_pack", "poc", "chain"),
        commands=(
            "whatweb",
            "gobuster",
            "nuclei",
            "lazy_poc",
            "sqlmap",
            "iis_webdav_upload_asp",
            "nemesiis_check",
            "nemesiis_poc",
        ),
        triggers=(
            "http",
            "https",
            "http-proxy",
            "www",
            "web",
            "tomcat",
            "apache",
            "nginx",
            "iis",
            "microsoft-iis",
            "webdav",
            "dvwa",
            "mutillidae",
            "juice",
        ),
        goal_keywords=("web", "http", "https", "sql", "sqli", "xss", "lfi", "website", "dvwa", "juice"),
        priority=4,
        surface=_SKILL_SURFACE,
    ),
    LoopSkill(
        skill_id="credentials",
        label="Credential access",
        order=20,
        summary="Default-credential knowledge base export, targeted sprays and hash cracking.",
        phases=("recon", "enum", "exploit", "cred", "lateral"),
        permissions=("ssh", "ftp", "telnet", "smb", "rdp", "http", "credentials"),
        evidence_kinds=("credential", "auth_response", "finding"),
        chains=("ctf_creds_spray", "gym_ad_lab_lazycreds_spray"),
        selectors=("skill_pack", "cred_spray"),
        commands=("lazycreds", "hydra", "passwordspray", "hashcat"),
        triggers=("ssh", "ftp", "telnet"),
        goal_keywords=("credential", "credentials", "password", "passwords", "spray", "brute", "hash", "login"),
        priority=4,
        surface=_SKILL_SURFACE,
    ),
    LoopSkill(
        skill_id="pivot",
        label="Pivoting and lateral movement",
        order=30,
        summary="Tunnel through a compromised host, record pivot chains and reach internal targets.",
        phases=("exploit", "lateral", "privesc"),
        permissions=("network", "tunnel", "smb", "rdp", "ssh"),
        evidence_kinds=("network", "credential", "finding"),
        chains=("apt_lateral_movement", "gym_ad_lab_lateral"),
        selectors=("skill_pack",),
        commands=("pivot", "pivot_proxy", "pivot_scan", "chisel", "set_proxychains"),
        goal_keywords=("pivot", "lateral", "tunnel", "internal", "proxy", "route", "hop"),
        requires_creds=True,
        priority=4,
        surface=_SKILL_SURFACE,
    ),
    LoopSkill(
        skill_id="postexp",
        label="Post-exploitation",
        order=40,
        summary="Local privilege escalation, situational awareness, persistence and loot.",
        phases=("privesc", "postexp", "lateral"),
        permissions=("shell", "process", "file", "credentials"),
        evidence_kinds=("command_output", "credential", "finding"),
        chains=("ctf_privesc", "apt_generic", "apt_generic_quiet"),
        selectors=("skill_pack",),
        commands=("privesc_suggest", "linpeas", "winpeas", "lazy_handoff"),
        goal_keywords=("privilege", "privesc", "escalation", "root", "system", "persistence", "loot", "dump"),
        priority=4,
        surface=_SKILL_SURFACE,
    ),
    LoopSkill(
        skill_id="ad",
        label="Active Directory",
        order=50,
        summary="Domain enumeration, Kerberos/SMB attacks, BloodHound ingestion and AD chains.",
        phases=("enum", "exploit", "cred", "lateral", "privesc"),
        permissions=("ldap", "kerberos", "smb", "dns", "active_directory"),
        evidence_kinds=("banner", "domain_enum", "kerberos_ticket", "smb_shares", "finding"),
        chains=("apt_ad_windows", "apt_ad_lab", "gym_ad_lab_chain"),
        selectors=("skill_pack", "bloodhound"),
        commands=("bloodhound", "kerbrute", "ldapdomaindump", "smbclient", "certipy"),
        triggers=("ldap", "kerberos", "kerberos-sec", "active-directory", "domain", "microsoft-ds"),
        goal_keywords=("active", "directory", "domain", "kerberos", "kerberoast", "ldap", "bloodhound", "dc"),
        priority=3,
        surface=_SKILL_SURFACE,
    ),
    LoopSkill(
        skill_id="beacon",
        label="Beacon and C2",
        order=60,
        summary="Deploy a beacon, manage callbacks and collect command output through the C2.",
        phases=("c2", "postexp", "persistence"),
        permissions=("c2", "network", "shell"),
        evidence_kinds=("command_output", "beacon_checkin", "finding"),
        chains=("apt_compressloader_beacon", "apt_linux_blacksandbeacon", "gym_metasploitable_ms2_beacon_bofs"),
        selectors=("skill_pack",),
        commands=("beacon_loop", "c2_agent", "beaconcfg", "bof_beacons"),
        goal_keywords=("beacon", "c2", "implant", "shell", "loader", "callback"),
        priority=4,
        surface=_SKILL_SURFACE,
    ),
    LoopSkill(
        skill_id="labs",
        label="Labs and gyms",
        order=70,
        summary="Run grounded gym/lab chains against authorized training ranges.",
        phases=("recon", "enum", "exploit", "cred", "lateral", "privesc", "c2"),
        permissions=("lab", "network"),
        evidence_kinds=("flag", "finding", "command_output"),
        chains=("gym_ad_lab_chain", "apt_ad_lab", "gym_metasploitable_chain", "apt_ms2_chollima"),
        selectors=("skill_pack",),
        commands=("lab", "gym_matrix", "ctf_capture"),
        goal_keywords=("lab", "gym", "ctf", "practice", "training"),
        requires_lab=True,
        priority=5,
        surface=_SKILL_SURFACE,
    ),
    LoopSkill(
        skill_id="research",
        label="Research and experiments",
        order=80,
        summary="Tag experiments, consult the offline knowledge pack and record outcomes.",
        phases=("recon", "enum", "exploit", "cred", "lateral", "privesc", "postexp", "c2"),
        permissions=("knowledge",),
        evidence_kinds=("finding", "experiment"),
        chains=(),
        selectors=(),
        commands=("lazy_knowledge", "lazy_experiment", "lazy_report"),
        goal_keywords=("research", "experiment", "compare", "study", "benchmark"),
        autonomous=False,
        priority=DEFAULT_PRIORITY,
        surface=_SKILL_SURFACE,
    ),
)

_BY_ID: dict[str, LoopSkill] = {skill.skill_id: skill for skill in SKILLS}


def skill_ids() -> tuple[str, ...]:
    """Return every registered skill id in declared order."""
    return tuple(skill.skill_id for skill in SKILLS)


def get_skill(skill_id: str) -> LoopSkill | None:
    """Return one skill pack by id, or None."""
    return _BY_ID.get(str(skill_id or "").strip().lower())


def disabled_skill_ids() -> set[str]:
    """Return the persisted disabled skill ids from payload orchestrator config."""
    try:
        from core.config import load_payload

        payload = load_payload() or {}
        orchestrator = payload.get("orchestrator")
        section = orchestrator.get("skills") if isinstance(orchestrator, dict) else None
        raw = section.get("disabled") if isinstance(section, dict) else None
        if isinstance(raw, (list, tuple)):
            return {str(item).strip().lower() for item in raw if str(item).strip()}
    except Exception:
        return set()
    return set()


def set_enabled(skill_id: str, enabled: bool) -> dict[str, Any]:
    """Persist one skill pack toggle in payload ``orchestrator.skills.disabled``.

    Args:
        skill_id: Registered skill id.
        enabled: True enables the pack, False disables it.

    Returns:
        Summary with the stored disabled list and the pack state.

    Raises:
        KeyError: Unknown skill id.
    """
    skill = get_skill(skill_id)
    if skill is None:
        raise KeyError(f"unknown skill: {skill_id}")
    from core.config import load_payload, save_payload

    payload = load_payload() or {}
    orchestrator = payload.get("orchestrator")
    if not isinstance(orchestrator, dict):
        orchestrator = {}
        payload["orchestrator"] = orchestrator
    section = orchestrator.get("skills")
    if not isinstance(section, dict):
        section = {}
        orchestrator["skills"] = section
    raw = section.get("disabled")
    disabled = [str(item).strip().lower() for item in (raw or []) if str(item).strip()] if isinstance(raw, list) else []
    if enabled and skill.skill_id in disabled:
        disabled = [item for item in disabled if item != skill.skill_id]
    elif not enabled and skill.skill_id not in disabled:
        disabled.append(skill.skill_id)
    section["disabled"] = sorted(set(disabled))
    save_payload(payload)
    try:
        from modules import orchestrator_config

        orchestrator_config.reload()
    except Exception:
        pass
    return {"skill": skill.skill_id, "enabled": bool(enabled), "disabled": list(section["disabled"])}


def lab_context_active(lab: str = "", payload: dict | None = None) -> bool:
    """Return True when a lab or gym context is active for selection."""
    explicit = str(lab or "").strip() or str(_RUN_CONTEXT.get("lab") or "").strip()
    if explicit:
        return True
    try:
        from core.config import load_payload

        data = payload if payload is not None else (load_payload() or {})
        for key in ("lab", "gym"):
            if str(data.get(key, "") or "").strip():
                return True
        orchestrator = data.get("orchestrator")
        if isinstance(orchestrator, dict) and str(orchestrator.get("lab", "") or "").strip():
            return True
    except Exception:
        return False
    return False


def enabled_skill_ids(lab: str = "", payload: dict | None = None) -> list[str]:
    """Return enabled skill ids honoring the run override, toggles and lab gate."""
    override = list(_RUN_CONTEXT.get("skills") or [])
    lab_active = lab_context_active(lab, payload)
    if override:
        return [item for item in override if item in _BY_ID]
    disabled = disabled_skill_ids()
    out: list[str] = []
    for skill in SKILLS:
        if skill.skill_id in disabled:
            continue
        if skill.requires_lab and not lab_active:
            continue
        out.append(skill.skill_id)
    return out


def enabled_skills(lab: str = "", payload: dict | None = None) -> list[LoopSkill]:
    """Return enabled :class:`LoopSkill` objects in declared order."""
    return [_BY_ID[item] for item in enabled_skill_ids(lab, payload) if item in _BY_ID]


def list_skills(lab: str = "", payload: dict | None = None) -> list[dict[str, Any]]:
    """Return the serializable skill catalogue with live enabled state."""
    disabled = disabled_skill_ids()
    lab_active = lab_context_active(lab, payload)
    override = list(_RUN_CONTEXT.get("skills") or [])
    rows: list[dict[str, Any]] = []
    for skill in sorted(SKILLS, key=lambda item: item.order):
        data = skill.as_dict(disabled=disabled, lab_active=lab_active)
        if override:
            data["enabled"] = skill.skill_id in override
        rows.append(data)
    return rows


def catalogue(lab: str = "", payload: dict | None = None) -> dict[str, Any]:
    """Return the API payload for every skill pack."""
    rows = list_skills(lab=lab, payload=payload)
    return {
        "schema": SKILLS_SCHEMA,
        "order": [row["skill_id"] for row in rows],
        "skills": rows,
        "enabled": [row["skill_id"] for row in rows if row.get("enabled")],
        "lab_active": lab_context_active(lab, payload),
    }


def run_context() -> dict[str, Any]:
    """Return a copy of the process-level run context."""
    with RUN_CONTEXT_LOCK:
        return {
            "skills": list(_RUN_CONTEXT.get("skills") or []),
            "lab": str(_RUN_CONTEXT.get("lab") or ""),
            "experiment": str(_RUN_CONTEXT.get("experiment") or ""),
        }


@contextmanager
def run_scope(skills: tuple[str, ...] | list[str] = (), lab: str = "", experiment: str = "") -> Iterator[dict[str, Any]]:
    """Temporarily bind per-run skill/lab/experiment overrides.

    Args:
        skills: Explicit skill ids; empty keeps the configured toggles.
        lab: Lab or gym scenario bound to the run.
        experiment: Experiment tag.

    Yields:
        The active run context mapping.
    """
    with RUN_CONTEXT_LOCK:
        previous = dict(_RUN_CONTEXT)
        _RUN_CONTEXT["skills"] = [str(item).strip().lower() for item in (skills or []) if str(item).strip()]
        _RUN_CONTEXT["lab"] = str(lab or "").strip()
        _RUN_CONTEXT["experiment"] = str(experiment or "").strip()
        current = dict(_RUN_CONTEXT)
    try:
        yield current
    finally:
        with RUN_CONTEXT_LOCK:
            _RUN_CONTEXT.clear()
            _RUN_CONTEXT.update(previous)


__all__ = [
    "DEFAULT_PRIORITY",
    "LoopSkill",
    "SKILLS",
    "SKILLS_SCHEMA",
    "SkillSurface",
    "catalogue",
    "disabled_skill_ids",
    "enabled_skill_ids",
    "enabled_skills",
    "get_skill",
    "lab_context_active",
    "list_skills",
    "run_context",
    "run_scope",
    "set_enabled",
    "skill_ids",
]
