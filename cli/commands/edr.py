"""EDR catalogue CommandSet — Windows and Linux Docker gym EDR administration.

Bridges ``edrs/`` YAML profiles into the shell and targets any discovered
gym machine (WinBox, the AD training lab or Linux Docker gym containers)
through the transport-neutral adapter in :mod:`modules.edr_targets`.
Manager deployment stays a plain Docker container on the operator host.
"""

from __future__ import annotations

import shlex
import urllib.request
from pathlib import Path

import cmd2

from cli.commands._base import LazyOwnCommandSet
from modules import edr_catalog, edr_targets, orchestrator_config
from utils import exploitation_category, print_error, print_msg, print_succ, print_warn

EDR_INSTALL_DIR = Path("sessions") / "edr"
EDR_DOWNLOAD_TIMEOUT_SEC = 300
EDR_EXEC_TIMEOUT_SEC = 600


class EdrCommandSet(LazyOwnCommandSet):
    """EDR catalogue control plane for Windows and Docker gym machines."""

    phase = "postexp"
    category = exploitation_category

    def _payload(self) -> dict:
        return dict(getattr(self, "params", {}) or {})

    def _manager_host(self, host_override: str) -> str:
        """Resolve the enrolment host: --host wins, then orchestrator, then lhost."""
        if host_override:
            return host_override
        config = orchestrator_config.edr_config()
        if config.get("manager_host"):
            return str(config["manager_host"])
        return str(self.params.get("lhost", "") or "")

    def _guest_exec(self, machine: edr_targets.EdrMachine, command: str, timeout: int) -> tuple[bool, str]:
        """Run one rendered command on a resolved gym machine."""
        ok, output = edr_targets.guest_exec(machine, command, timeout, self._payload())
        text = (output or "").strip()
        if text:
            print_msg(text[-800:])
        return ok, text

    def _guest_upload(self, machine: edr_targets.EdrMachine, local: Path, guest_path: str) -> bool:
        """Stage one file into a resolved gym machine."""
        ok, output = edr_targets.guest_upload(machine, local, guest_path, self._payload())
        text = (output or "").strip()
        if text:
            print_msg(text[-400:])
        return ok

    def _download(self, profile: edr_catalog.EdrProfile, local: Path) -> bool:
        """Fetch the guest installer into the local staging directory."""
        local.parent.mkdir(parents=True, exist_ok=True)
        if not str(profile.agent_url).lower().startswith(("https://", "http://")):
            print_error(f"refusing to download agent from non-http(s) URL: {profile.agent_url}")
            return False
        request = urllib.request.Request(  # noqa: S310
            profile.agent_url, headers={"User-Agent": str(self.params.get("user_agent", "LazyOwn") or "LazyOwn")}
        )
        try:
            with urllib.request.urlopen(request, timeout=EDR_DOWNLOAD_TIMEOUT_SEC) as response:  # noqa: S310  # nosec B310 - https-only URL from the operator EDR catalogue
                local.write_bytes(response.read())
        except (OSError, ValueError) as exc:
            print_error(f"Download failed: {exc}")
            return False
        return True

    @cmd2.with_category(exploitation_category)
    def do_edr(self, line: str):
        """Manage YAML-catalogued EDRs on any Windows or Docker gym machine.

        Usage:
            edr list
            edr machines
            edr manager <name>
            edr start <name> [machine] [--machine NAME] [--host MANAGER_IP]
            edr install <name> [machine] [--machine NAME] [--host MANAGER_IP]
            edr status [name] [machine] [--machine NAME]
            edr stop <name> [machine] [--machine NAME]
            edr uninstall <name> [machine] [--machine NAME]

        The catalogue is ``edrs/<name>.yaml`` — add one file, no code.
        ``start``/``install`` filters by the profile platform and targets the
        active gym machine when no machine is given, or any alias/IP from
        ``edr machines`` (``winbox``, ``ws1``, ``metasploitable``,
        ``php2shell56``). Linux Docker gyms use ``docker exec``/``docker cp``.
        ``--host`` remains the EDR manager/enrolment address for profiles
        using the ``{manager_host}`` placeholder.
        """
        try:
            parts = shlex.split((line or "").strip())
        except ValueError as exc:
            print_error(f"bad arguments: {exc}")
            return
        if not parts:
            print_error(
                "Usage: edr list | machines | manager <name> | start <name> [machine] | status [name] | stop <name>"
            )
            return
        action = parts[0].lower()
        manager_host = ""
        machine_override = ""
        positional: list[str] = []
        index = 1
        while index < len(parts):
            token = parts[index]
            if token in ("--host", "--manager-host") and index + 1 < len(parts):
                manager_host = parts[index + 1]
                index += 2
                continue
            if token in ("--machine", "--target", "-m") and index + 1 < len(parts):
                machine_override = parts[index + 1]
                index += 2
                continue
            positional.append(token)
            index += 1
        if action == "list":
            self._list()
            return
        if action in ("machines", "targets"):
            self._machines()
            return
        name = positional[0] if positional else ""
        if len(positional) > 1 and not machine_override:
            machine_override = positional[1]
        if action in ("manager", "start", "install", "status", "stop", "uninstall"):
            self._dispatch(action, name, manager_host, machine_override)
            return
        print_error(f"Unknown edr action: {action}")

    def _list(self) -> None:
        """Print the catalogue table."""
        catalog = edr_catalog.load_catalog()
        if not catalog:
            print_warn("EDR catalogue empty — drop YAML files in edrs/")
            return
        print_msg(f"{len(catalog)} EDR profile(s) in edrs/:")
        for profile in catalog.values():
            manager = profile.manager_image or "hosted/saas"
            print_msg(f"  {profile.name:<14} {profile.platform:<8} free={profile.free_tier}  manager={manager}")
            if profile.description:
                print_msg(f"  {profile.name:<14} {profile.description[:100]}")

    def _machines(self) -> None:
        """List discovered gym machines and active gym state."""
        machines = edr_targets.discover(self._payload())
        if not machines:
            print_warn("no gym machines found (WinBox, AD training lab or Docker gyms)")
            return
        for machine in machines:
            state = "active-gym" if machine.active_gym else "idle"
            run = f" run={machine.run_id}" if machine.run_id else ""
            print_msg(
                f"  {machine.id:<22} {machine.ip:<15} platform={machine.platform:<7} "
                f"transport={machine.transport:<6} state={machine.state or '?'} {state}{run}"
            )

    def _resolve_machine(self, selector: str, platform: str = "") -> edr_targets.EdrMachine | None:
        payload = self._payload()
        if platform:
            payload["_edr_platform"] = platform
        machine, error = edr_targets.resolve_machine(selector, payload)
        if machine is None:
            print_error(error or "could not resolve a gym machine")
            return None
        print_msg(f"Target machine: {machine.name} ({machine.ip}, {machine.transport})")
        return machine

    def _dispatch(self, action: str, name: str, manager_host: str, machine_selector: str) -> None:
        """Route one catalogue-backed action."""
        if action == "status" and not name:
            name = str(orchestrator_config.edr_config().get("active", "") or "")
            if not name:
                print_error("Usage: edr status <name> (or set orchestrator.edr.active)")
                return
        profile = edr_catalog.get(name)
        if profile is None:
            print_error(f"Unknown EDR '{name}' — see edr list")
            return
        if action == "manager":
            self._manager(profile)
            return
        machine = self._resolve_machine(machine_selector, profile.platform)
        if machine is None:
            return
        if action in ("start", "install"):
            self._install(profile, machine, self._manager_host(manager_host))
        elif action == "status":
            ok, output = self._guest_exec(machine, profile.verify_cmd, 120)
            running = edr_targets.verified_running(profile, ok, output)
            if running:
                print_succ(f"edr status {profile.name}: running")
            else:
                print_warn(f"edr status {profile.name}: not running")
        else:
            self._guest_exec(machine, profile.uninstall_cmd, 300)
            if str(orchestrator_config.edr_config().get("active", "")) == profile.name:
                try:
                    orchestrator_config.set_edr(active="")
                except Exception as exc:
                    print_warn(f"could not clear active EDR profile: {exc}")
            print_succ(f"edr {action} {profile.name} executed on {machine.name}")

    def _manager(self, profile: edr_catalog.EdrProfile) -> None:
        """Deploy the manager container on the operator host."""
        if not profile.manager_image:
            print_warn(f"{profile.name} declares no local manager (hosted/SaaS) — nothing to deploy")
            return
        from core.safe_exec import safe_run_argv

        argv = ["docker", "run", "-d", "--name", profile.manager_container]
        for port in profile.manager_ports:
            argv += ["-p", str(port)]
        argv.append(profile.manager_image)
        result = safe_run_argv(argv, timeout=300)
        if result.returncode == 0:
            print_succ(f"manager container up: {profile.manager_container}")
        else:
            print_error(f"docker run failed: {(result.stderr or result.stdout or '')[-300:]}")
        print_msg(f"Manager logs: docker logs -f {profile.manager_container}")

    def _install(self, profile: edr_catalog.EdrProfile, machine: edr_targets.EdrMachine, manager_host: str) -> None:
        """Stage the agent when downloadable, then run the install command."""
        needs_manager = "{manager_host}" in profile.install_cmd
        if needs_manager and not manager_host:
            print_error("No manager host — pass --host or set orchestrator.edr.manager_host")
            return
        builtin = str(profile.agent_url).startswith("builtin://")
        installer_name = Path(profile.agent_installer).name
        if not builtin:
            local = EDR_INSTALL_DIR / installer_name
            if not self._download(profile, local):
                return
            if machine.platform == edr_targets.LINUX_PLATFORM:
                guest_path = f"/tmp/{installer_name}"  # nosec B108 - remote guest path
            else:
                guest_path = f"C:\\Windows\\Temp\\{installer_name}"
            if not self._guest_upload(machine, local, guest_path):
                print_error(f"edr upload failed on {machine.name} ({machine.ip})")
                return
        install_cmd = edr_catalog.render_install(profile, manager_host)
        print_msg(f"Installing {profile.name} on {machine.name} ({machine.ip})")
        ok, _output = self._guest_exec(machine, install_cmd, EDR_EXEC_TIMEOUT_SEC)
        if not ok:
            print_warn(f"edr install command returned a non-zero status on {machine.name}; verify with: edr status")
        try:
            orchestrator_config.set_edr(active=profile.name, manager_host=manager_host)
        except Exception as exc:
            print_warn(f"could not record active EDR profile: {exc}")
        print_succ(f"edr start: {profile.name} on {machine.name} — verify with: edr status {profile.name} {machine.id}")
