"""Generic lifecycle bridge for configured external agent platforms.

The module knows no product name: every path, port, environment-variable
reference and timeout comes from ``orchestrator.external_agents.<profile>``.
Secrets travel through environment variables or owner-only files and never
through argv, logs or API responses.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from core.safe_exec import safe_run_argv

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE = "external_agent"
STATE_FILENAME = "service_state.json"
SETUP_TOKEN_FILENAME = "setup_token"
DB_PASSWORD_FILENAME = "database_password"
LOG_FILENAME = "service.log"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
DOCKER_CONTAINER_PREFIX = "lazy_external_agent_db"
POLL_SEC = 0.25


class ExternalServiceError(RuntimeError):
    """Raised when an external service action is refused or fails."""


def _config(profile: str = DEFAULT_PROFILE) -> dict[str, Any]:
    from modules import orchestrator_config

    cfg = orchestrator_config.external_agents_config(profile)
    if not bool(cfg.get("enabled", True)):
        raise ExternalServiceError(f"external agent profile {profile!r} is disabled")
    return cfg


def _rooted(raw: str) -> Path:
    path = Path(str(raw or "")).expanduser()
    return path if path.is_absolute() else (ROOT / path)


def _contained(path: Path, parent: Path) -> Path:
    resolved = path.resolve()
    base = parent.resolve()
    if resolved != base and base not in resolved.parents:
        raise ExternalServiceError(f"path outside allowed root: {path}")
    return resolved


def _install_path(cfg: dict[str, Any]) -> Path:
    return _contained(_rooted(cfg["install_path"]), ROOT / "external" / ".exploit")


def _sessions_path(raw: str, name: str = "") -> Path:
    base = _contained(_rooted(raw), ROOT / "sessions")
    return base / name if name else base


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)


def _read_private(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _binary_path(cfg: dict[str, Any]) -> Path:
    return _install_path(cfg) / "artex"


def _state_path(cfg: dict[str, Any]) -> Path:
    return _private_dir(_sessions_path(cfg["config_dir"], "")) / STATE_FILENAME


def _log_path(cfg: dict[str, Any]) -> Path:
    return _sessions_path(cfg["log_dir"], LOG_FILENAME)


def _validate_location(cfg: dict[str, Any]) -> None:
    install = _install_path(cfg)
    if not install.is_dir():
        raise ExternalServiceError(f"install path missing: {install}; clone the external repository first")
    name = str(cfg.get("database_name", ""))
    user = str(cfg.get("database_user", ""))
    if not NAME_RE.match(name) or not NAME_RE.match(user):
        raise ExternalServiceError("database name/user must match the safe identifier pattern")
    if cfg["bind_host"] != "127.0.0.1" and cfg["bind_host"] != "localhost" and not cfg.get("allow_remote", False):
        raise ExternalServiceError("non-loopback bind requires allow_remote=true")


def _check_binary(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise ExternalServiceError(f"required binary missing: {name}")
    return path


def _run_checked(argv: list[str], *, cwd: Path, timeout: float, extra_env: dict[str, str] | None = None) -> str:
    result = safe_run_argv(argv, cwd=str(cwd), timeout=timeout, extra_env=extra_env)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[-600:]
        raise ExternalServiceError(f"{Path(argv[0]).name} failed ({result.returncode}): {detail}")
    return str(result.stdout or "")


def bootstrap(profile: str = DEFAULT_PROFILE) -> dict[str, Any]:
    """Build the configured external platform from source in its install path."""
    cfg = _config(profile)
    _validate_location(cfg)
    install = _install_path(cfg)
    git = _check_binary("git")
    if cfg.get("source_ref"):
        head = _run_checked([git, "-C", str(install), "rev-parse", "HEAD"], cwd=ROOT, timeout=30.0).strip()
        if head != cfg["source_ref"]:
            raise ExternalServiceError(
                f"commit mismatch: expected {cfg['source_ref']}, found {head}; update the external checkout explicitly"
            )
    node = _check_binary("npm")
    go = _check_binary("go")
    timeout = float(cfg["build_timeout_sec"])
    web = install / "web"
    if not web.is_dir():
        raise ExternalServiceError(f"frontend directory missing: {web}")
    _run_checked([node, "ci", "--include=dev"], cwd=web, timeout=timeout)
    _run_checked([node, "run", "build:static"], cwd=web, timeout=timeout)
    out_dir = web / "out"
    embed_dir = install / "server" / "webui" / "dist"
    if not out_dir.is_dir():
        raise ExternalServiceError(f"frontend build output missing: {out_dir}")
    if embed_dir.exists():
        shutil.rmtree(embed_dir)
    embed_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(out_dir, embed_dir)
    result = safe_run_argv(
        [go, "build", "-tags", "embedui", "-o", "artex", "./cmd/artex"],
        cwd=str(install),
        timeout=timeout,
        extra_env={"CGO_ENABLED": "0"},
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[-600:]
        raise ExternalServiceError(f"go build failed ({result.returncode}): {detail}")
    binary = _binary_path(cfg)
    if not binary.is_file():
        raise ExternalServiceError(f"build did not produce {binary}")
    os.chmod(binary, 0o755)
    return {"ok": True, "binary": str(binary), "source_ref": cfg.get("source_ref", "")}


def _docker_name(cfg: dict[str, Any]) -> str:
    suffix = re.sub(r"[^a-zA-Z0-9_.-]+", "-", str(cfg.get("database_name", DEFAULT_PROFILE))).strip("-") or "db"
    return f"{DOCKER_CONTAINER_PREFIX}_{suffix}"


def _ensure_docker_database(cfg: dict[str, Any]) -> str:
    docker = _check_binary("docker")
    name = _docker_name(cfg)
    password_file = _private_dir(_sessions_path(cfg["config_dir"], "")) / DB_PASSWORD_FILENAME
    password = _read_private(password_file)
    if not password:
        password = secrets.token_urlsafe(24)
        _write_private(password_file, password)
    existing = safe_run_argv([docker, "inspect", name], timeout=15.0)
    if existing.returncode != 0:
        volume = _sessions_path(cfg["database_volume"], "")
        volume.mkdir(parents=True, exist_ok=True)
        result = safe_run_argv(
            [
                docker,
                "run",
                "-d",
                "--name",
                name,
                "-e",
                "POSTGRES_USER",
                "-e",
                "POSTGRES_PASSWORD",
                "-e",
                "POSTGRES_DB",
                "-p",
                f"127.0.0.1:{cfg['database_port']}:5432",
                "-v",
                f"{volume}:/var/lib/postgresql/data",
                str(cfg["database_image"]),
            ],
            timeout=120.0,
            extra_env={
                "POSTGRES_USER": str(cfg["database_user"]),
                "POSTGRES_PASSWORD": password,
                "POSTGRES_DB": str(cfg["database_name"]),
            },
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[-400:]
            raise ExternalServiceError(f"docker database start failed: {detail}")
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        probe = safe_run_argv(
            [docker, "exec", name, "pg_isready", "-U", str(cfg["database_user"]), "-d", str(cfg["database_name"])],
            timeout=10.0,
        )
        if probe.returncode == 0:
            break
        time.sleep(0.5)
    else:
        raise ExternalServiceError("database did not become ready")
    user = str(cfg["database_user"])
    database = str(cfg["database_name"])
    return f"postgres://{user}:{password}@127.0.0.1:{cfg['database_port']}/{database}?sslmode=disable"


def _database_dsn(cfg: dict[str, Any]) -> str:
    mode = str(cfg.get("database_mode", "external"))
    if mode == "docker":
        return _ensure_docker_database(cfg)
    env_name = str(cfg.get("database_dsn_env", ""))
    value = os.environ.get(env_name, "") if env_name else ""
    if not value:
        raise ExternalServiceError(f"database DSN environment variable {env_name or '<unset>'} is empty")
    return value


def _secret_env(cfg: dict[str, Any]) -> dict[str, str]:
    child: dict[str, str] = {}
    setup_name = str(cfg.get("setup_token_env", ""))
    setup_token = os.environ.get(setup_name, "") if setup_name else ""
    if not setup_token:
        token_file = _private_dir(_sessions_path(cfg["config_dir"], "")) / SETUP_TOKEN_FILENAME
        setup_token = _read_private(token_file)
        if not setup_token:
            setup_token = secrets.token_urlsafe(24)
            _write_private(token_file, setup_token)
    child["ARTEX_SETUP_TOKEN"] = setup_token
    admin_name = str(cfg.get("admin_password_env", ""))
    admin_password = os.environ.get(admin_name, "") if admin_name else ""
    if admin_password:
        child["ARTEX_ADMIN_PASSWORD"] = admin_password
    if str(cfg.get("llm_provider", "")):
        child["ARTEX_LLM_PROVIDER"] = str(cfg["llm_provider"])
    if str(cfg.get("llm_model", "")):
        child["ARTEX_LLM_MODEL"] = str(cfg["llm_model"])
    if str(cfg.get("llm_base_url", "")):
        child["ARTEX_LLM_BASE_URL"] = str(cfg["llm_base_url"])
    key_name = str(cfg.get("llm_api_key_env", ""))
    if key_name and os.environ.get(key_name):
        child["ANTHROPIC_API_KEY" if "ANTHROPIC" in key_name.upper() else "OPENAI_API_KEY"] = os.environ[key_name]
    return child


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _load_state(cfg: dict[str, Any]) -> dict[str, Any]:
    path = _state_path(cfg)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _health_url(cfg: dict[str, Any]) -> str:
    host = str(cfg.get("bind_host", "127.0.0.1"))
    if host in ("0.0.0.0", "::", "localhost"):
        host = "127.0.0.1"
    path = str(cfg.get("health_path", "/api/health"))
    return f"http://{host}:{int(cfg['port'])}{path}"


def _healthy(cfg: dict[str, Any], timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(_health_url(cfg), timeout=timeout) as response:  # noqa: S310 - operator-configured loopback URL
            return 200 <= int(response.status) < 400
    except (OSError, urllib.error.URLError, ValueError):
        return False


def run(profile: str = DEFAULT_PROFILE, extra_args: list[str] | None = None) -> dict[str, Any]:
    """Start the configured external binary as a supervised background process."""
    cfg = _config(profile)
    _validate_location(cfg)
    binary = _binary_path(cfg)
    if not binary.is_file():
        raise ExternalServiceError("binary not built; run bootstrap first")
    state = _load_state(cfg)
    pid = int(state.get("pid", 0) or 0)
    if _pid_alive(pid):
        return {"ok": True, "already_running": True, "pid": pid, "health": _healthy(cfg)}
    dsn = _database_dsn(cfg)
    secrets_env = _secret_env(cfg)
    data_dir = _private_dir(_sessions_path(cfg["data_dir"], ""))
    log_path = _log_path(cfg)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        str(binary),
        "-addr",
        f"{cfg['bind_host']}:{cfg['port']}",
        "-proxy",
        f"{cfg['bind_host']}:{cfg['proxy_port']}",
        "-data",
        str(data_dir),
    ]
    args = list(cfg.get("extra_args") or []) + list(extra_args or [])
    for arg in args:
        if "\x00" in str(arg):
            raise ExternalServiceError("null byte in extra argument")
    argv.extend(str(arg) for arg in args)
    env = {key: value for key, value in os.environ.items() if key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")}
    env.update(secrets_env)
    env["ARTEX_PG_DSN"] = dsn
    env["ARTEX_SKILL_DIR"] = str(_install_path(cfg) / "skills")
    env["ARTEX_CONFIG"] = str(_private_dir(_sessions_path(cfg["config_dir"], "")) / "config.json")
    with open(log_path, "ab", buffering=0) as handle:
        os.chmod(log_path, 0o600)
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            cwd=str(_install_path(cfg)),
            env=env,
            start_new_session=True,
        )
    state = {
        "profile": profile,
        "pid": int(process.pid),
        "started_at": time.time(),
        "log": str(log_path),
    }
    _write_private(_state_path(cfg), json.dumps(state, indent=2))
    deadline = time.monotonic() + float(cfg["startup_timeout_sec"])
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ExternalServiceError(f"service exited during startup with code {process.returncode}; see {log_path}")
        if _healthy(cfg):
            return {"ok": True, "pid": process.pid, "health": True, "log": str(log_path)}
        time.sleep(POLL_SEC)
    return {"ok": True, "pid": process.pid, "health": False, "log": str(log_path), "warning": "health endpoint not ready yet"}


def stop(profile: str = DEFAULT_PROFILE) -> dict[str, Any]:
    """Stop the supervised process group recorded in the state file."""
    cfg = _config(profile)
    state = _load_state(cfg)
    pid = int(state.get("pid", 0) or 0)
    if not _pid_alive(pid):
        return {"ok": True, "stopped": False, "reason": "not running"}
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return {"ok": True, "stopped": False, "reason": "already gone"}
    deadline = time.monotonic() + float(cfg["stop_timeout_sec"])
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return {"ok": True, "stopped": True, "pid": pid}
        time.sleep(POLL_SEC)
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass
    return {"ok": True, "stopped": True, "pid": pid, "forced": True}


def status(profile: str = DEFAULT_PROFILE) -> dict[str, Any]:
    """Return process, health and non-secret path status."""
    cfg = _config(profile)
    state = _load_state(cfg)
    pid = int(state.get("pid", 0) or 0)
    alive = _pid_alive(pid)
    return {
        "ok": True,
        "profile": profile,
        "running": alive,
        "pid": pid if alive else 0,
        "health": _healthy(cfg) if alive else False,
        "bind": f"{cfg['bind_host']}:{cfg['port']}",
        "proxy": f"{cfg['bind_host']}:{cfg['proxy_port']}",
        "log": str(_log_path(cfg)),
        "setup_token_file": str(_private_dir(_sessions_path(cfg["config_dir"], "")) / SETUP_TOKEN_FILENAME),
    }


def logs(profile: str = DEFAULT_PROFILE, lines: int = 80) -> dict[str, Any]:
    """Return the tail of the service log with known secret values redacted."""
    cfg = _config(profile)
    path = _log_path(cfg)
    try:
        rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        rows = []
    tail = rows[-max(1, min(1000, int(lines or 80))):]
    text = "\n".join(tail)
    try:
        from core.text import redact_command_line

        text = redact_command_line(text)
    except Exception:
        pass
    for name in (cfg.get("database_dsn_env", ""), cfg.get("setup_token_env", ""), cfg.get("admin_password_env", "")):
        value = os.environ.get(str(name), "") if name else ""
        if value:
            text = text.replace(value, "<redacted>")
    return {"ok": True, "lines": len(tail), "text": text}


def doctor(profile: str = DEFAULT_PROFILE) -> dict[str, Any]:
    """Check prerequisites without mutating state and without printing secrets."""
    try:
        cfg = _config(profile)
    except ExternalServiceError as exc:
        return {"ok": False, "error": str(exc)}
    checks: dict[str, Any] = {"profile": profile}
    try:
        _validate_location(cfg)
        checks["paths"] = True
    except ExternalServiceError as exc:
        checks["paths"] = str(exc)
    install = _rooted(cfg.get("install_path", ""))
    checks["binary"] = _binary_path(cfg).is_file() if install.is_dir() else False
    checks["git"] = bool(shutil.which("git"))
    checks["go"] = bool(shutil.which("go"))
    checks["npm"] = bool(shutil.which("npm"))
    if cfg.get("database_mode") == "docker":
        checks["docker"] = bool(shutil.which("docker"))
    else:
        env_name = str(cfg.get("database_dsn_env", ""))
        checks["database_dsn_env_present"] = bool(env_name and os.environ.get(env_name))
    bool_checks = [value for key, value in checks.items() if key != "profile" and isinstance(value, bool)]
    ok = checks.get("paths") is True and all(bool_checks)
    return {"ok": ok, **checks}


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the external service launcher."""
    parser = argparse.ArgumentParser(prog="lazy_external_service")
    parser.add_argument("action", choices=("bootstrap", "run", "stop", "status", "logs", "doctor"))
    parser.add_argument("--profile", default=DEFAULT_PROFILE)
    parser.add_argument("--lines", type=int, default=80)
    parser.add_argument("rest", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.action == "bootstrap":
            result = bootstrap(args.profile)
        elif args.action == "run":
            result = run(args.profile, list(args.rest or []))
        elif args.action == "stop":
            result = stop(args.profile)
        elif args.action == "status":
            result = status(args.profile)
        elif args.action == "logs":
            result = logs(args.profile, args.lines)
        else:
            result = doctor(args.profile)
    except ExternalServiceError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok", False) else 1


if __name__ == "__main__":
    raise SystemExit(main())
