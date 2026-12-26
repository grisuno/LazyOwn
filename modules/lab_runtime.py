"""Lab runtime: Docker lifecycle for practice targets and cyber ranges.

Pure subprocess-free-of-shell lifecycle helpers shared by the ``lab``
command set, the gym challenge starter and the exit cleanup hook. Every
command runs in argv list form (``shell=False`` semantics) with bounded
timeouts; nothing here talks to a shell.

Scenarios live in :data:`LAB_SCENARIOS`; cyber range profiles in
:data:`RANGE_PROFILES`. Containers are named ``lazyown-lab-<scenario>``
so the cleanup pass can find every machine the framework launched.
"""

from __future__ import annotations

import base64
import secrets
import subprocess
import time
from pathlib import Path

from modules.metasploitable_migrations import apply_migrations as _apply_migrations

BASE_DIR = Path(__file__).resolve().parent.parent
LAB_COMPOSE = BASE_DIR / "deploy" / "lab" / "docker-compose.yml"
RANGE_DIR = BASE_DIR / "deploy" / "range"

REGISTRY_PREFIX = "lazyown-lab-"
RANGE_PREFIX = "lazyown-range-"
VM_BACKEND_VIRTUALBOX = "virtualbox"

DOCKER_TIMEOUT_SEC = 10
DOCKER_SHORT_TIMEOUT_SEC = 5
DOCKER_INSPECT_TIMEOUT_SEC = 15
AD_LAB_BOOT_TIMEOUT_SEC = 180
AD_LAB_PROBE_INTERVAL_SEC = 10

LAB_AD_DOMAIN = "lazylab.local"
LAB_AD_NETBIOS = "LAZYLAB"
LAB_AD_DOMAIN_PASS = "LazyOwnAd!Lab42"
LAB_AD_SVC_USER = "svc_sql"
LAB_AD_SVC_PASS = "SvcSql!Lab2026"
LAB_AD_SVC_SPN = "MSSQLSvc/dc.lazylab.local:1433"

LAB_SCENARIOS: dict[str, dict] = {
    "wordpress": {
        "image": "vulnerables/web-dvwa:latest",
        "ports": {"80/tcp": 8080},
        "description": "Damn Vulnerable Web Application -- OWASP Top 10 practice",
        "difficulty": "easy",
    },
    "ad-lab": {
        "image": "nowsci/samba-domain:latest",
        "ports": {},
        "env": {"DOMAIN": "lazylab.local", "DOMAINPASS": LAB_AD_DOMAIN_PASS, "DNSFORWARDER": "1.1.1.1"},
        "privileged": True,
        "description": "Samba Active Directory DC (disposable Docker lab for AD gym chains)",
        "difficulty": "medium",
    },
    "ad-training-lab": {
        "vm_backend": VM_BACKEND_VIRTUALBOX,
        "ports": {},
        "description": "VirtualBox Windows Server AD DC (external host-only lab, headless VM)",
        "difficulty": "medium",
    },
    "macos-beacon": {
        "vm_backend": "macos",
        "ports": {},
        "description": "macOS Go beacon gym (operator-supplied macOS QEMU image; cross-build works without VM)",
        "difficulty": "medium",
    },
    "metasploitable": {
        "image": "tleemcjr/metasploitable2:latest",
        "ports": {"21/tcp": 2121, "22/tcp": 2222, "80/tcp": 8081, "445/tcp": 1445},
        "description": "Metasploitable2 -- deliberately vulnerable Linux VM",
        "difficulty": "easy",
    },
    "juice-shop": {
        "image": "bkimminich/juice-shop:latest",
        "ports": {"3000/tcp": 3000},
        "description": "OWASP Juice Shop -- modern vulnerable web application",
        "difficulty": "medium",
    },
    "tomcat": {
        "image": "vulhub/tomcat:8.0",
        "ports": {"8080/tcp": 8888},
        "description": "Apache Tomcat 8.0 -- CVE-2017-12615 and more",
        "difficulty": "medium",
    },
    "struts": {
        "image": "vulhub/struts2:2.3.32",
        "ports": {"8080/tcp": 9090},
        "description": "Apache Struts2 -- CVE-2017-5638 and more",
        "difficulty": "hard",
    },
    "php2shell56": {
        "image": "php:5.6.40-apache",
        "ports": {"80/tcp": 8086},
        "description": "php2shell56 -- EOL PHP 5.6.40 mod_php with session.upload_progress and an LFI sink (CVE-2026-109618/109619 lab)",
        "difficulty": "easy",
    },
    "php2shell84": {
        "image": "php:8.4.26-apache",
        "ports": {"80/tcp": 8087},
        "description": "php2shell84 -- vulnerable PHP 8.4.26 mod_php (bookworm, OpenSSL 3) with session.upload_progress and an LFI sink",
        "difficulty": "easy",
    },
}

RANGE_PROFILES: dict[str, dict] = {
    "ad-mini": {
        "compose": "ad-mini/docker-compose.yml",
        "description": "Vulnerable mini Active Directory with fake users and background traffic",
        "topology": "dc (AD DS), ws01 (implant target), traffic-gen (fake logons); IPs assigned by Docker, resolved at start",
        "topology_kind": "flat",
        "ram_budget_mb": 4096,
        "min_containers": 3,
        "max_containers": 5,
        "credential_rotation": False,
        "difficulty": "medium",
    },
    "enterprise-flat": {
        "compose": "enterprise-flat/docker-compose.yml",
        "full_compose": "enterprise-flat/docker-compose.full.yml",
        "description": "Level 1 lightweight flat enterprise range (9 containers) with preconfigured lab credentials and rotation flag",
        "topology": "dc, mail, lb/web, gateway, linux workstation, sensor, traffic-gen, cred-rotator on one bridge",
        "topology_kind": "flat",
        "ram_budget_mb": 8192,
        "full_ram_budget_mb": 16384,
        "full_opt_in": True,
        "min_containers": 8,
        "max_containers": 10,
        "credential_rotation": True,
        "difficulty": "medium",
    },
    "segmented-dual": {
        "compose": "segmented-dual/docker-compose.yml",
        "description": "Two isolated bridge segments with internal firewall and gateway (CAP_NET_ADMIN required), sensor, rotation and edge lb",
        "topology": "seg_a (10.20.10.0/24) + seg_b (10.20.20.0/24) + edge, internal firewall and gateway",
        "topology_kind": "segmented",
        "ram_budget_mb": 10240,
        "min_containers": 10,
        "max_containers": 12,
        "credential_rotation": True,
        "requires_cap_net_admin": True,
        "cap_net_admin_services": ["firewall", "gateway"],
        "difficulty": "hard",
    },
}


LAB_PRODUCT_HINTS: dict[str, dict[str, str]] = {
    "php2shell56": {"name": "http", "product": "php", "version": "5.6.40"},
    "php2shell84": {"name": "http", "product": "php", "version": "8.4.26"},
    "wordpress": {"name": "http", "product": "wordpress", "version": ""},
    "juice-shop": {"name": "http", "product": "node.js", "version": ""},
    "tomcat": {"name": "http", "product": "apache tomcat", "version": "8.0"},
    "struts": {"name": "http", "product": "apache struts", "version": "2.3.32"},
    "metasploitable": {"name": "http", "product": "apache", "version": "2.2.8"},
    "ad-lab": {"name": "ldap", "product": "samba", "version": ""},
}


def lab_product_hint(scenario: str) -> dict[str, str]:
    """Return the known service fingerprint for one lab scenario.

    The operator boots these images itself, so the product/version pair is
    first-class evidence: the exploit ranker can corroborate a spec without
    waiting for a deep nmap version probe that plain HTTP answers hide.

    Args:
        scenario: Lab scenario key from :data:`LAB_SCENARIOS`.

    Returns:
        ``{"name": ..., "product": ..., "version": ...}`` or an empty dict
        when the scenario has no fingerprint recorded.
    """
    return dict(LAB_PRODUCT_HINTS.get(scenario, {}))


def docker_available() -> bool:
    """Return whether the Docker daemon is reachable."""
    try:
        result = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            timeout=DOCKER_TIMEOUT_SEC,
            check=False,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def _docker(*args: str, timeout: int = DOCKER_INSPECT_TIMEOUT_SEC, text: bool = False) -> subprocess.CompletedProcess:
    """Run one docker argv; never raises for the CLI's own exit codes."""
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=text, timeout=timeout, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return subprocess.CompletedProcess(args, 127, "", str(exc))


def running_containers() -> list[str]:
    """Return the running lab container names."""
    result = _docker(
        "ps",
        "--format",
        "{{.Names}}",
        "--filter",
        f"name={REGISTRY_PREFIX}",
        timeout=DOCKER_SHORT_TIMEOUT_SEC,
        text=True,
    )
    if result.returncode != 0:
        return []
    return [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]


def existing_containers() -> list[str]:
    """Return every lab container name including stopped ones."""
    result = _docker(
        "ps",
        "-a",
        "--format",
        "{{.Names}}",
        "--filter",
        f"name={REGISTRY_PREFIX}",
        timeout=DOCKER_SHORT_TIMEOUT_SEC,
        text=True,
    )
    if result.returncode != 0:
        return []
    return [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]


def running_range_containers() -> list[str]:
    """Return the running cyber range container names."""
    result = _docker(
        "ps",
        "--format",
        "{{.Names}}",
        "--filter",
        f"name={RANGE_PREFIX}",
        timeout=DOCKER_SHORT_TIMEOUT_SEC,
        text=True,
    )
    if result.returncode != 0:
        return []
    return [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]


def container_name(scenario: str) -> str:
    """Return the container name for one lab scenario."""
    return f"{REGISTRY_PREFIX}{scenario}"


def container_ip(container_name: str) -> str:
    """Resolve one container's IPv4 on its Docker network."""
    result = _docker(
        "inspect",
        "--format",
        "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
        container_name,
        text=True,
    )
    if result.returncode != 0:
        return ""
    return (result.stdout or "").strip()


def ensure_web(scenario: str, name: str) -> None:
    """Start Apache inside a metasploitable container that booted without it."""
    if scenario != "metasploitable":
        return
    _docker(
        "exec",
        name,
        "sh",
        "-c",
        "service apache2 start >/dev/null 2>&1 || true",
        timeout=30,
    )


PHP2SHELL56_INI = (
    'session.save_path = "/tmp/sessions"\n'
    "session.use_strict_mode = 0\n"
    "session.use_only_cookies = 0\n"
    "session.upload_progress.enabled = 1\n"
    "session.upload_progress.cleanup = 0\n"
    "display_errors = On\n"
)

PHP2SHELL56_INDEX = (
    "<?php\n"
    "session_start();\n"
    'echo "PHP " . PHP_VERSION . "\\n";\n'
    'echo "SAPI " . php_sapi_name() . "\\n";\n'
    'echo "upload_progress " . ini_get(\'session.upload_progress.enabled\') . "\\n";\n'
    'echo "OK\\n";\n'
)

PHP2SHELL56_LFI = "<?php\n$page = isset($_GET['page']) ? $_GET['page'] : 'home';\ninclude($page);\n"

PHP2SHELL56_INI_B64 = base64.b64encode(PHP2SHELL56_INI.encode()).decode()
PHP2SHELL56_INDEX_B64 = base64.b64encode(PHP2SHELL56_INDEX.encode()).decode()
PHP2SHELL56_LFI_B64 = base64.b64encode(PHP2SHELL56_LFI.encode()).decode()

PHP2SHELL56_BOOTSTRAP = (
    "set -e; "
    "mkdir -p /tmp/sessions && chmod 1777 /tmp/sessions; "
    f"printf '%s' {PHP2SHELL56_INI_B64} | base64 -d > /usr/local/etc/php/conf.d/lazyown-php2shell56.ini; "
    f"printf '%s' {PHP2SHELL56_INDEX_B64} | base64 -d > /var/www/html/index.php; "
    f"printf '%s' {PHP2SHELL56_LFI_B64} | base64 -d > /var/www/html/vuln.php; "
    "touch /var/www/html/.lazyown_php2shell56; "
    "apachectl -k restart 2>/dev/null || service apache2 restart 2>/dev/null || true"
)


PHP2SHELL_SCENARIOS = frozenset({"php2shell56", "php2shell84"})


def _ensure_php2shell(scenario: str, name: str) -> None:
    """Provision the php2shell lab webroot and session configuration idempotently.

    Drops the upload_progress-enabled session configuration, the
    ``session_start()`` injection endpoint and the ``vuln.php`` LFI sink
    into the stock ``php:5.6.40-apache`` (PHP 5 vulnerable target) or
    ``php:8.4.26-apache`` (bookworm with OpenSSL 3, beacon-compatible)
    image, so chain A of the php2shell PoC (CVE-2026-109618/109619) and
    the beacon handoff work out of the box. Every step is best-effort:
    a failed exec never crashes the lab start.

    Args:
        scenario: Lab scenario key (``php2shell56`` or ``php2shell84``).
        name: Container name.
    """
    if scenario not in PHP2SHELL_SCENARIOS:
        return
    probe = _docker("exec", name, "test", "-f", "/var/www/html/.lazyown_php2shell56")
    if probe.returncode == 0:
        return
    script = PHP2SHELL56_BOOTSTRAP.replace("PHP2SHELL56_INI", PHP2SHELL56_INI)
    script = script.replace("PHP2SHELL56_INDEX", PHP2SHELL56_INDEX)
    script = script.replace("PHP2SHELL56_LFI", PHP2SHELL56_LFI)
    _docker("exec", name, "sh", "-c", script, timeout=30)


def _ensure_php2shell56(scenario: str, name: str) -> None:
    """Backward-compatible alias for :func:`_ensure_php2shell`.

    Args:
        scenario: Lab scenario key.
        name: Container name.
    """
    _ensure_php2shell(scenario, name)


def _ensure_ad_lab(scenario: str, name: str) -> None:
    """Wait for the Samba DC and create the kerberoastable fixture idempotently.

    Probes ``samba-tool domain level show`` until the DC is provisioned
    (bounded), then creates the ``svc_sql`` service account with an SPN
    so the kerberoast vector has a real target. Every step is
    best-effort: a failed probe never crashes the lab start.
    """
    if scenario != "ad-lab":
        return
    ready = False
    deadline = time.monotonic() + AD_LAB_BOOT_TIMEOUT_SEC
    while time.monotonic() < deadline:
        probe = _docker("exec", name, "samba-tool", "domain", "level", "show", timeout=DOCKER_TIMEOUT_SEC)
        if probe.returncode == 0:
            ready = True
            break
        time.sleep(AD_LAB_PROBE_INTERVAL_SEC)
    if not ready:
        return
    listing = _docker("exec", name, "samba-tool", "user", "list", timeout=DOCKER_TIMEOUT_SEC)
    if LAB_AD_SVC_USER in (listing.stdout or "").split():
        return
    _docker(
        "exec",
        name,
        "samba-tool",
        "user",
        "create",
        LAB_AD_SVC_USER,
        LAB_AD_SVC_PASS,
        timeout=DOCKER_TIMEOUT_SEC,
    )
    _docker(
        "exec",
        name,
        "samba-tool",
        "spn",
        "add",
        LAB_AD_SVC_SPN,
        LAB_AD_SVC_USER,
        timeout=DOCKER_TIMEOUT_SEC,
    )


def apply_gym_migrations(name: str) -> dict:
    """Apply the metasploitable gym migrations, returning the report."""
    try:
        return dict(_apply_migrations(name) or {})
    except Exception:
        return {}


def _provision_artifacts(scenario: str) -> dict:
    """Provision any YAML-declared artefacts for one scenario, best effort.

    Args:
        scenario: Lab scenario key.

    Returns:
        The :mod:`modules.lab_artifacts` report, or ``{}`` when the
        scenario declares no artefacts or the provisioner is unavailable.
    """
    try:
        from modules import lab_artifacts

        if not lab_artifacts.has_spec(scenario):
            return {}
        return dict(lab_artifacts.provision(scenario))
    except Exception as exc:
        return {"success": False, "skipped": True, "error": str(exc)}


def vm_scenarios() -> dict[str, dict]:
    """Return the scenarios backed by a local hypervisor instead of Docker.

    Returns:
        Mapping of scenario key to definition for VM-backed labs.
    """
    return {key: info for key, info in LAB_SCENARIOS.items() if info.get("vm_backend") == VM_BACKEND_VIRTUALBOX}


def vm_status(scenario: str) -> dict:
    """Return the live status of one VM-backed lab scenario.

    Args:
        scenario: Scenario key from :data:`LAB_SCENARIOS`.

    Returns:
        The status mapping, or an empty mapping for non-VM scenarios.
    """
    if LAB_SCENARIOS.get(scenario, {}).get("vm_backend") == "macos":
        from modules import macos_gym

        return dict(macos_gym.status())
    if scenario not in vm_scenarios():
        return {}
    from modules import ad_training_lab

    return dict(ad_training_lab.status())


def start(scenario: str) -> dict:
    """Spin up one lab scenario container or VM.

    Args:
        scenario: Scenario key from :data:`LAB_SCENARIOS`.

    Returns:
        Mapping with ``success``, ``already``, ``container``/``vm``,
        ``ip``, ``ports`` and ``error`` keys.
    """
    info = LAB_SCENARIOS.get(scenario)
    if info is None:
        return {"success": False, "error": f"unknown scenario: {scenario}", "ports": {}}
    artifacts_report = _provision_artifacts(scenario)
    if info.get("vm_backend") == VM_BACKEND_VIRTUALBOX:
        from modules import ad_training_lab

        result = dict(ad_training_lab.start())
        result.setdefault("ports", {})
        result["artifacts"] = artifacts_report
        return result
    if info.get("vm_backend") == "macos":
        from modules import macos_gym

        result = dict(macos_gym.start())
        result.setdefault("ports", {})
        result["artifacts"] = artifacts_report
        return result
    name = container_name(scenario)
    if name in running_containers():
        ensure_web(scenario, name)
        _ensure_php2shell56(scenario, name)
        _ensure_ad_lab(scenario, name)
        return {
            "success": True,
            "already": True,
            "container": name,
            "ip": container_ip(name),
            "ports": dict(info.get("ports", {})),
            "artifacts": artifacts_report,
            "error": "",
        }
    pull = _docker("pull", info["image"], timeout=600, text=True)
    if pull.returncode != 0:
        return {"success": False, "error": f"pull failed: {(pull.stderr or pull.stdout or '')[-300:]}", "ports": {}}
    stale = name in existing_containers()
    if stale:
        _docker("rm", "-f", name, timeout=DOCKER_INSPECT_TIMEOUT_SEC)
    cmd = ["run", "-d", "-i", "--restart", "unless-stopped", "--name", name]
    if info.get("privileged"):
        cmd.append("--privileged")
    for env_key, env_value in (info.get("env") or {}).items():
        cmd.extend(["-e", f"{env_key}={env_value}"])
    for container_port, host_port in info.get("ports", {}).items():
        cmd.extend(["-p", f"{host_port}:{container_port.split('/')[0]}"])
    cmd.append(info["image"])
    run = _docker(*cmd, timeout=120, text=True)
    if run.returncode != 0:
        return {"success": False, "error": (run.stderr or run.stdout or "")[-300:], "ports": {}}
    ensure_web(scenario, name)
    _ensure_php2shell56(scenario, name)
    _ensure_ad_lab(scenario, name)
    return {
        "success": True,
        "already": False,
        "container": name,
        "ip": container_ip(name),
        "ports": dict(info.get("ports", {})),
        "artifacts": artifacts_report,
        "error": "",
    }


def stop(scenario: str) -> dict:
    """Stop one lab scenario container or VM.

    Args:
        scenario: Scenario key from :data:`LAB_SCENARIOS`.

    Returns:
        Mapping with ``success`` and ``error`` keys.
    """
    if LAB_SCENARIOS.get(scenario, {}).get("vm_backend") == VM_BACKEND_VIRTUALBOX:
        from modules import ad_training_lab

        return dict(ad_training_lab.stop())
    if LAB_SCENARIOS.get(scenario, {}).get("vm_backend") == "macos":
        from modules import macos_gym

        return dict(macos_gym.stop())
    name = container_name(scenario)
    if name not in running_containers():
        return {"success": False, "error": f"{scenario} is not running"}
    result = _docker("stop", name, timeout=DOCKER_INSPECT_TIMEOUT_SEC)
    if result.returncode != 0:
        return {"success": False, "error": (result.stderr or "")[-200:]}
    return {"success": True, "error": ""}


def stop_all() -> dict:
    """Stop every running lab container.

    Returns:
        Mapping with ``stopped`` (container name list) and ``failed``
        (name to error) keys.
    """
    stopped: list[str] = []
    failed: dict[str, str] = {}
    for name in running_containers():
        result = _docker("stop", name, timeout=DOCKER_INSPECT_TIMEOUT_SEC)
        if result.returncode == 0:
            stopped.append(name)
        else:
            failed[name] = (result.stderr or "")[-200:]
    return {"stopped": stopped, "failed": failed}


def range_compose(profile: str) -> Path | None:
    """Return the compose file path for one range profile, or None."""
    info = RANGE_PROFILES.get(profile)
    if info is None:
        return None
    compose = RANGE_DIR / info["compose"]
    return compose if compose.exists() else None


def range_full_compose(profile: str) -> Path | None:
    """Return the optional level-2 compose path for a range profile."""
    info = RANGE_PROFILES.get(profile)
    if info is None or not info.get("full_compose"):
        return None
    compose = RANGE_DIR / info["full_compose"]
    return compose if compose.exists() else None


def _compose_data(compose: Path) -> tuple[dict, str]:
    """Load one compose file as a mapping, returning ``(data, error)``."""
    try:
        import yaml

        data = yaml.safe_load(compose.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}, "compose root is not a mapping"
        return data, ""
    except Exception as exc:
        return {}, f"compose unreadable: {str(exc)[:160]}"


def _range_cap_errors(profile: str, data: dict) -> list[str]:
    """Return explicit errors when required capabilities are missing."""
    info = RANGE_PROFILES.get(profile, {})
    if not info.get("requires_cap_net_admin"):
        return []
    services = data.get("services") if isinstance(data.get("services"), dict) else {}
    required = info.get("cap_net_admin_services") or ["firewall", "gateway"]
    errors: list[str] = []
    for name in required:
        service = services.get(name)
        if not isinstance(service, dict):
            errors.append(f"{profile}: required service {name!r} missing (CAP_NET_ADMIN network boundary)")
            continue
        caps = {str(item).upper() for item in (service.get("cap_add") or [])}
        if "NET_ADMIN" not in caps:
            errors.append(
                f"{profile}: service {name!r} requires cap_add NET_ADMIN; refusing silent flat degradation"
            )
    return errors


def range_readiness(profile: str) -> dict:
    """Validate one range profile's compose, memory budget and capabilities.

    Args:
        profile: Range profile key from :data:`RANGE_PROFILES`.

    Returns:
        Mapping with ``ready``, ``errors``, ``warnings``, ``containers``,
        ``ram_budget_mb``, ``topology_kind`` and optional full-range metadata.
    """
    info = RANGE_PROFILES.get(profile)
    result: dict = {
        "profile": profile,
        "ready": False,
        "errors": [],
        "warnings": [],
        "containers": 0,
        "ram_budget_mb": 0,
        "topology_kind": "",
        "full_compose": "",
        "full_ram_budget_mb": 0,
    }
    if info is None:
        result["errors"].append(f"unknown range profile: {profile}")
        return result
    result["ram_budget_mb"] = int(info.get("ram_budget_mb", 0) or 0)
    result["topology_kind"] = str(info.get("topology_kind", "") or "")
    result["full_ram_budget_mb"] = int(info.get("full_ram_budget_mb", 0) or 0)
    if result["ram_budget_mb"] <= 0:
        result["errors"].append(f"{profile}: ram_budget_mb must be declared")
    compose = range_compose(profile)
    if compose is None:
        result["errors"].append(f"{profile}: compose file missing ({info.get('compose', '')})")
        return result
    data, error = _compose_data(compose)
    if error:
        result["errors"].append(f"{profile}: {error}")
        return result
    services = data.get("services") if isinstance(data.get("services"), dict) else {}
    result["containers"] = len(services)
    min_containers = int(info.get("min_containers", 1) or 1)
    max_containers = int(info.get("max_containers", 0) or 0)
    if len(services) < min_containers:
        result["errors"].append(f"{profile}: compose has {len(services)} services, expected >= {min_containers}")
    if max_containers and len(services) > max_containers:
        result["errors"].append(f"{profile}: compose has {len(services)} services, expected <= {max_containers}")
    networks = data.get("networks") if isinstance(data.get("networks"), dict) else {}
    if "seg" in result["topology_kind"]:
        segment_networks = [name for name in networks if name.startswith("seg")]
        if len(segment_networks) < 2:
            result["errors"].append(f"{profile}: segmented topology needs at least two segment networks")
        result["errors"].extend(_range_cap_errors(profile, data))
    if info.get("full_compose"):
        full = range_full_compose(profile)
        if full is None:
            result["errors"].append(f"{profile}: optional full compose declared but missing ({info['full_compose']})")
        else:
            result["full_compose"] = str(full)
            if info.get("full_opt_in"):
                result["warnings"].append(
                    f"{profile}: {info['full_compose']} is opt-in and needs >= {result['full_ram_budget_mb'] // 1024} GB RAM"
                )
    try:
        import shutil as _shutil

        if _shutil.which("docker") is None:
            result["warnings"].append(f"{profile}: docker binary not found; static readiness only")
    except Exception:
        pass
    result["ready"] = not result["errors"]
    return result


def start_range(profile: str) -> dict:
    """Start one cyber range profile via Docker Compose.

    Args:
        profile: Range profile key from :data:`RANGE_PROFILES`.

    Returns:
        Mapping with ``success``, ``compose``, ``error`` and ``readiness`` keys.
    """
    compose = range_compose(profile)
    if compose is None:
        return {"success": False, "error": f"unknown range profile or missing compose: {profile}", "compose": ""}
    readiness = range_readiness(profile)
    if not readiness.get("ready"):
        return {
            "success": False,
            "error": "; ".join(readiness.get("errors") or ["range readiness failed"]),
            "compose": str(compose),
            "readiness": readiness,
        }
    admin_password = ensure_range_secret(compose.parent)
    result = _docker_compose(["-f", str(compose), "up", "-d"])
    if result.returncode != 0:
        return {
            "success": False,
            "error": (result.stderr or result.stdout or "")[-300:],
            "compose": str(compose),
            "readiness": readiness,
        }
    return {
        "success": True,
        "error": "",
        "compose": str(compose),
        "admin_password": admin_password,
        "readiness": readiness,
    }


def stop_range(profile: str) -> dict:
    """Stop one cyber range profile (compose down)."""
    compose = range_compose(profile)
    if compose is None:
        return {"success": False, "error": f"unknown range profile or missing compose: {profile}"}
    result = _docker_compose(["-f", str(compose), "down", "-v"])
    if result.returncode != 0:
        return {"success": False, "error": (result.stderr or result.stdout or "")[-300:]}
    return {"success": True, "error": ""}


def stop_ranges() -> dict:
    """Stop every running cyber range.

    Tries ``docker compose down`` for declared profiles first; any
    remaining ``lazyown-range-*`` containers fall back to ``docker stop``.

    Returns:
        Mapping with ``stopped`` and ``failed`` keys.
    """
    stopped: list[str] = []
    failed: dict[str, str] = {}
    running = running_range_containers()
    if not running:
        return {"stopped": stopped, "failed": failed}
    for profile in RANGE_PROFILES:
        compose = range_compose(profile)
        if compose is None:
            continue
        still = running_range_containers()
        if not still:
            break
        result = _docker_compose(["-f", str(compose), "down", "-v"])
        if result.returncode == 0:
            stopped.extend(name for name in running_range_containers() if name not in still)
    for name in running_range_containers():
        result = _docker("stop", name, timeout=DOCKER_INSPECT_TIMEOUT_SEC)
        if result.returncode == 0:
            stopped.append(name)
        else:
            failed[name] = (result.stderr or "")[-200:]
    return {"stopped": stopped, "failed": failed}


def _docker_compose(args: list[str]) -> subprocess.CompletedProcess:
    """Run one docker compose argv."""
    try:
        return subprocess.run(["docker", "compose", *args], capture_output=True, text=True, timeout=300, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return subprocess.CompletedProcess(args, 127, "", str(exc))


def ensure_range_secret(profile_dir: Path) -> str:
    """Generate the DC admin secret file when missing.

    Args:
        profile_dir: Range profile directory holding the compose file.

    Returns:
        The Administrator password string, or empty on failure.
    """
    secrets_dir = profile_dir / "secrets"
    secret_file = secrets_dir / "samba-admin-password.txt"
    try:
        if secret_file.exists():
            return secret_file.read_text(encoding="utf-8").strip()
        secrets_dir.mkdir(parents=True, exist_ok=True)
        password = f"Range-{secrets.token_urlsafe(12)}!"
        secret_file.write_text(password, encoding="utf-8")
        try:
            secret_file.chmod(0o600)
        except OSError:
            pass
        return password
    except OSError:
        return ""


__all__ = [
    "BASE_DIR",
    "LAB_COMPOSE",
    "LAB_SCENARIOS",
    "RANGE_DIR",
    "RANGE_PROFILES",
    "RANGE_PREFIX",
    "REGISTRY_PREFIX",
    "VM_BACKEND_VIRTUALBOX",
    "apply_gym_migrations",
    "lab_product_hint",
    "container_ip",
    "container_name",
    "docker_available",
    "ensure_range_secret",
    "ensure_web",
    "existing_containers",
    "range_compose",
    "range_full_compose",
    "range_readiness",
    "running_containers",
    "running_range_containers",
    "start",
    "start_range",
    "vm_scenarios",
    "vm_status",
    "stop",
    "stop_all",
    "stop_range",
    "stop_ranges",
]
