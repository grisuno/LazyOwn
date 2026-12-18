"""EDR catalogue CommandSet — free-tier EDRs on the lab guest for stealth runs.

Bridges the ``edrs/`` YAML catalogue into the shell: each file becomes a
deployable EDR profile with zero code changes. Guest actions ride the
winbox adapter (VirtIO-FS upload + guest-agent exec); manager deployment
is a plain Docker container on the operator host.
"""

from __future__ import annotations

import shlex
import urllib.request
from pathlib import Path

import cmd2

from cli.commands._base import LazyOwnCommandSet
from modules import edr_catalog, orchestrator_config, winbox_gym
from utils import exploitation_category, print_error, print_msg, print_succ, print_warn

EDR_INSTALL_DIR = Path("sessions") / "edr"
EDR_DOWNLOAD_TIMEOUT_SEC = 300
EDR_EXEC_TIMEOUT_SEC = 600


class EdrCommandSet(LazyOwnCommandSet):
    """EDR catalogue control plane for stealth testing."""

    phase = "postexp"
    category = exploitation_category

    def _manager_host(self, host_override: str) -> str:
        """Resolve the enrolment host: --host wins, then orchestrator, then lhost.

        Args:
            host_override: Value from ``--host`` (may be empty).

        Returns:
            The manager IP/hostname the guest agent enrols against.
        """
        if host_override:
            return host_override
        config = orchestrator_config.edr_config()
        if config.get("manager_host"):
            return str(config["manager_host"])
        return str(self.params.get("lhost", "") or "")

    def _guest_exec(self, command: str, timeout: int) -> None:
        """Run one rendered command on the winbox guest through the adapter.

        Args:
            command: Windows command line (already rendered).
            timeout: Guest-agent timeout in seconds.
        """
        result = winbox_gym.run_cli(
            ["exec", "--timeout", str(timeout), *shlex.split(command)],
            timeout=min(winbox_gym.EXE_TIMEOUT_MAX, max(winbox_gym.MIN_TIMEOUT_SEC, timeout + 30)),
        )
        output = (result.get("output") or "").strip()
        if output:
            print_msg(output[-800:])

    def _guest_upload(self, local: Path, guest_path: str) -> bool:
        """Stage one file into the guest through VirtIO-FS.

        Args:
            local: Host path of the file to push.
            guest_path: Destination path inside the guest.

        Returns:
            True when the adapter reported success.
        """
        result = winbox_gym.run_cli(["upload", str(local), guest_path], timeout=winbox_gym.CLI_TIMEOUT_SEC)
        output = (result.get("output") or "").strip()
        if output:
            print_msg(output[-400:])
        return bool(result.get("ok"))

    def _download(self, profile: edr_catalog.EdrProfile, local: Path) -> bool:
        """Fetch the guest installer into the local staging directory.

        Args:
            profile: Catalogue entry with the agent URL.
            local: Destination path for the downloaded installer.

        Returns:
            True on success; failures print instead of raising.
        """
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
        """Manage free-tier EDRs on the lab guest (edrs/ YAML catalogue).

        Usage:
            edr list
            edr manager <name>
            edr install <name> [--host IP]
            edr status [name]
            edr uninstall <name>

        The catalogue is ``edrs/<name>.yaml`` — adding an EDR is one file,
        no code. ``install`` downloads the agent installer, uploads it
        through VirtIO-FS and runs the silent install against the manager
        host. Rotation: ``edr uninstall`` the current one before the next
        ``edr install``.

        Args:
            line: Action plus catalogue name and optional ``--host``.
        """
        try:
            parts = shlex.split((line or "").strip())
        except ValueError as exc:
            print_error(f"bad arguments: {exc}")
            return
        if not parts:
            print_error(
                "Usage: edr list | manager <name> | install <name> [--host IP] | status [name] | uninstall <name>"
            )
            return
        action = parts[0].lower()
        host_override = ""
        for i, token in enumerate(parts):
            if token == "--host" and i + 1 < len(parts):
                host_override = parts[i + 1]
        name = parts[1] if len(parts) > 1 else ""
        if action == "list":
            self._list()
            return
        if action in ("manager", "install", "status", "uninstall"):
            self._dispatch(action, name, host_override)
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

    def _dispatch(self, action: str, name: str, host_override: str) -> None:
        """Route one catalogue-backed action.

        Args:
            action: ``manager``, ``install``, ``status`` or ``uninstall``.
            name: Catalogue key (optional for ``status``).
            host_override: Enrolment host override.
        """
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
        elif action == "install":
            self._install(profile, self._manager_host(host_override))
        elif action == "status":
            self._guest_exec(profile.verify_cmd, 120)
        else:
            self._guest_exec(profile.uninstall_cmd, 300)
            if str(orchestrator_config.edr_config().get("active", "")) == profile.name:
                try:
                    orchestrator_config.set_edr(active="")
                except Exception as exc:
                    print_warn(f"could not clear active EDR profile: {exc}")

    def _manager(self, profile: edr_catalog.EdrProfile) -> None:
        """Deploy the manager container on the operator host.

        Args:
            profile: Catalogue entry with manager image/ports.
        """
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

    def _install(self, profile: edr_catalog.EdrProfile, manager_host: str) -> None:
        """Download the agent, upload it to the guest and install silently.

        Args:
            profile: Catalogue entry to deploy.
            manager_host: Enrolment IP/hostname.
        """
        if not manager_host:
            print_error("No manager host — pass --host or set orchestrator.edr.manager_host")
            return
        local = EDR_INSTALL_DIR / profile.agent_installer
        if not self._download(profile, local):
            return
        self._guest_upload(local, f"C:\\Windows\\Temp\\{profile.agent_installer}")
        install_cmd = edr_catalog.render_install(profile, manager_host)
        print_msg(f"Installing on the guest against {manager_host}")
        self._guest_exec(install_cmd, EDR_EXEC_TIMEOUT_SEC)
        try:
            orchestrator_config.set_edr(active=profile.name, manager_host=manager_host)
        except Exception as exc:
            print_warn(f"could not record active EDR profile: {exc}")
        print_succ(f"edr install: {profile.name} — verify with: edr status {profile.name}")
