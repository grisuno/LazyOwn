"""Idempotent VirtualBox compatibility layer for the GitHub AD training lab.

The upstream ``brmkit/ad-training-lab`` range targets Proxmox/Ludus with
seven machines (DC01, ADCS, FS, WEB, WS1, WS2 and a monitoring host). A
full rebuild is too expensive on a laptop, so this module defines a
two-machine compatibility profile derived from the GitHub inventory
(DC01 + WS1) and patches everything needed to boot it under VirtualBox:
the LUDUS inventory mapped onto the operator host-only network, the WS1
autounattend ISO, the in-guest provisioning script and the VBoxManage VM
definition.

Every migration follows the Metasploitable gym pattern: it first checks
whether the fix is already in place and only applies the missing piece, so
running the layer on every start is safe and cheap. All child processes
use argv form through :func:`core.safe_exec.safe_run_argv`; nothing runs
through a shell.

Contracts:
    - ``render_inventory`` maps DC01 to ``192.168.56.10`` and WS1 to
      ``192.168.56.50`` for the compatibility profile.
    - ``render_autounattend``/``render_provision_script`` are pure string
      builders used by the ISO migration and by tests.
    - ``apply_migrations`` never raises: every failure becomes a row with
      ``status`` ``failed`` and a bounded ``detail``.
    - ``prepare`` is the entry point used by :mod:`modules.ad_training_lab`.
"""

from __future__ import annotations

import hashlib
import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.safe_exec import safe_git_clone, safe_run_argv

LAB_ID = "ad-training-lab"
REPO_URL = "https://github.com/brmkit/ad-training-lab.git"
SOURCE_DIR = "src"
COMPAT_DIR = "compat"
WS1_ISO_DIR = "compat/ws1_iso"

DOMAIN = "redlab.local"
DOMAIN_NETBIOS = "RED"
DOMAIN_ADMIN = "Administrator"
DOMAIN_ADMIN_PASSWORD = "DomainAdminPassword."
FIRST_USER = "jacktest"
FIRST_USER_PASSWORD = "Password1!"
SECOND_USER = "jeffadmin"
SECOND_USER_PASSWORD = "GuessMyPassPls!"

DC_VM_NAME = "brmkit-dc01"
DC_IP = "192.168.56.10"
DC_MAC = "080027DC0102"
WS1_VM_NAME = "brmkit-ws1"
WS1_IP = "192.168.56.50"
WS1_MAC = "080027DC0103"
HOSTONLY_INTERFACE = "vboxnet0"
VBOX_NETWORK = "192.168.56.0/24"

WS1_OSTYPE = "Windows2019_64"
WS1_MEMORY_MB = 4096
WS1_CPUS = 4
WS1_VRAM_MB = 16
WS1_DISK_MB = 61440
WS1_DISK_REL = "vm/ws1.vdi"
WS1_AUTOUNATTEND_XML_REL = "autounattend-ws1.xml"
WS1_AUTOUNATTEND_ISO_REL = "iso/ws1-autounattend.iso"
WS1_PROVISION_REL = "provision-ws1.ps1"
WS1_BOOTSTRAP_REL = "bootstrap-ws1.cmd"
SERVER_ISO_REL = "iso/windows-server-2019.iso"
INVENTORY_REL = "compat/inventory-vbox.yml"
LUDUS_CONFIG_REL = "compat/ludus-config-vbox.yml"
WS1_READY_MARKER_REL = "compat/ws1-installed.marker"

WS1_RDP_HOST_PORT = 13389
WS1_WINRM_HOST_PORT = 15985
VBOX_TIMEOUT_SEC = 120.0
ISO_TIMEOUT_SEC = 120.0
WINRM_PORT = 5985
RDP_PORT = 3389
DEFAULT_WAIT_SEC = 1800.0
PROBE_INTERVAL_SEC = 15.0
PROBE_TIMEOUT_SEC = 3.0

COMPAT_MACHINES: dict[str, str] = {"DC01": DC_IP, "WS1": WS1_IP}

RUNNING_STATES = frozenset({"running", "starting"})
STOPPED_STATES = frozenset({"poweroff", "aborted", "saved"})

Runner = Callable[[Sequence[str], float], subprocess.CompletedProcess[str]]
Probe = Callable[[str, int, float], bool]
Notify = Callable[[str], None]


def _default_runner(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Run one argv through the shared safe execution primitive.

    Args:
        argv: Program and arguments.
        timeout: Wall-clock timeout in seconds.

    Returns:
        The completed process.
    """
    return safe_run_argv(argv, timeout=timeout)


def _default_probe(ip: str, port: int, timeout: float) -> bool:
    """Return whether a TCP port accepts a connection.

    Args:
        ip: Target address.
        port: Target port.
        timeout: Connection timeout in seconds.

    Returns:
        True on a successful connection.
    """
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def _default_binary() -> str:
    """Return the VBoxManage path, or an empty string when absent."""
    found = shutil.which("VBoxManage")
    if found:
        return found
    for candidate in ("/usr/bin/VBoxManage", "/usr/local/bin/VBoxManage"):
        if Path(candidate).is_file():
            return candidate
    return ""


def _iso_tool() -> str:
    """Return the ISO builder path, or an empty string when absent."""
    for name in ("genisoimage", "mkisofs", "xorriso"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def _sha(text: str) -> str:
    """Return the SHA-256 hex digest of a text payload."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_if_changed(path: Path, content: str) -> bool:
    """Write ``content`` to ``path`` only when it differs from the current file.

    Args:
        path: Destination file.
        content: Text payload.

    Returns:
        True when the file was written, False when it was already current.
    """
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return True
    except OSError:
        return False


@dataclass
class CompatContext:
    """Shared state for one compatibility pass.

    Attributes:
        root: External lab root (secondary disk).
        runner: Command runner used by VBoxManage and git.
        probe: TCP reachability probe.
        notify: Optional progress callback.
        binary: VBoxManage path; resolved lazily when empty.
        boot: Whether the WS1 boot migration may start the VM.
        wait_sec: How long the readiness migration may wait for WinRM.
    """

    root: Path
    runner: Runner = _default_runner
    probe: Probe = _default_probe
    notify: Notify | None = None
    binary: str = ""
    boot: bool = False
    wait_sec: float = 0.0
    _machines: list[dict[str, Any]] = field(default_factory=list)

    def vbox(self) -> str:
        """Return the resolved VBoxManage path."""
        if not self.binary:
            self.binary = _default_binary()
        return self.binary

    def emit(self, message: str) -> None:
        """Emit one progress line when a callback is registered."""
        if self.notify:
            self.notify(message)

    def run(self, argv: Sequence[str], timeout: float = VBOX_TIMEOUT_SEC) -> subprocess.CompletedProcess[str]:
        """Run one argv, mapping execution errors to a failed process."""
        try:
            return self.runner(list(argv), timeout)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


@dataclass(frozen=True)
class Migration:
    """One idempotent compatibility fix.

    Attributes:
        id: Stable migration identifier.
        description: Human-readable summary.
        check: Predicate that returns True when the fix is already present.
        apply: Function applying the fix; returns a human detail string.
    """

    id: str
    description: str
    check: Callable[[CompatContext], bool]
    apply: Callable[[CompatContext], str]


def _machine_row(hostname: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Return the first inventory row matching ``hostname``.

    Args:
        hostname: Host name from the GitHub inventory.
        rows: Inventory rows from :func:`modules.ad_training_lab.machines`.

    Returns:
        A shallow copy of the matching row, or an empty mapping.
    """
    for row in rows:
        if str(row.get("hostname", "")).upper() == hostname.upper():
            return dict(row)
    return {}


def select_machines(rows: Sequence[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Select the two machines of the VirtualBox compatibility profile.

    Args:
        rows: Optional GitHub inventory rows. Missing rows fall back to the
            profile defaults so the layer still renders offline.

    Returns:
        Two rows (DC01, WS1) carrying the VirtualBox address override.
    """
    source = list(rows or [])
    selected: list[dict[str, Any]] = []
    defaults = {
        "DC01": {"vm_name": "TRAINING-DC01", "template": "win2022-server-x64-us-template", "vlan": 10},
        "WS1": {"vm_name": "TRAINING-WS1", "template": "win10-22h2-x64-enterprise-template", "vlan": 10},
    }
    for hostname, address in COMPAT_MACHINES.items():
        row = _machine_row(hostname, source)
        if not row:
            row = dict(defaults[hostname])
            row["hostname"] = hostname
            row["group"] = "windows"
        row["address"] = address
        row["profile"] = "virtualbox"
        selected.append(row)
    return selected


def render_inventory(rows: Sequence[Mapping[str, Any]] | None = None) -> str:
    """Render the Ansible inventory for the two-machine VirtualBox profile.

    Args:
        rows: Optional GitHub inventory rows.

    Returns:
        YAML text with DC01 and WS1 bound to their VirtualBox addresses.
    """
    machines = select_machines(rows)
    lines = [
        "# Generated by modules/virtualbox_migrations.py; do not edit by hand.",
        "all:",
        "  vars:",
        "    ansible_connection: winrm",
        "    ansible_winrm_server_cert_validation: ignore",
        "    ansible_winrm_operation_timeout_sec: 400",
        "    ansible_winrm_read_timeout_sec: 500",
        f"    domain_name: {DOMAIN}",
        f"    domain_short: {DOMAIN_NETBIOS}",
        f"    domain_admin_user: {DOMAIN_NETBIOS}\\{DOMAIN_ADMIN}",
        "windows:",
        "  hosts:",
    ]
    for machine in machines:
        hostname = str(machine.get("hostname") or machine.get("vm_name") or "")
        lines.append(f"    {hostname}:")
        lines.append(f"      ansible_host: {machine['address']}")
        lines.append(f"      ansible_user: {DOMAIN_ADMIN}")
        lines.append(f"      ansible_password: '{DOMAIN_ADMIN_PASSWORD}'")
        lines.append("      dns_domain: " + hostname)
    return "\n".join(lines) + "\n"


def render_ludus_config(rows: Sequence[Mapping[str, Any]] | None = None) -> str:
    """Render the two-machine LUDUS range config for the compatibility profile.

    Args:
        rows: Optional GitHub inventory rows.

    Returns:
        YAML text with DC01 and WS1 only.
    """
    machines = select_machines(rows)
    lines = [
        "# Generated by modules/virtualbox_migrations.py; do not edit by hand.",
        "ludus:",
    ]
    for machine in machines:
        hostname = str(machine.get("hostname") or machine.get("vm_name") or "")
        address = str(machine["address"])
        lines.extend(
            [
                f'  - vm_name: "{machine.get("vm_name") or hostname}"',
                f'    hostname: "{hostname}"',
                f'    template: "{machine.get("template") or ""}"',
                f"    vlan: {machine.get('vlan') or 10}",
                f"    ip_last_octet: {address.rsplit('.', 1)[-1]}",
                "    windows:",
                "      sysprep: true",
            ]
        )
    return "\n".join(lines) + "\n"


def render_autounattend() -> str:
    """Render the WS1 autounattend answer file for Windows Server 2019.

    Returns:
        XML text that installs a member server, sets the WS1 name and runs
        the bootstrap script from the attached answer-file ISO.
    """
    bootstrap = (
        r"cmd.exe /c for %d in (D E F G H I J) do if exist %d:\bootstrap-ws1.cmd "
        r"call %d:\bootstrap-ws1.cmd"
    )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<unattend xmlns="urn:schemas-microsoft-com:unattend">
    <settings pass="windowsPE">
        <component name="Microsoft-Windows-International-Core-WinPE" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
            <SetupUILanguage><UILanguage>en-US</UILanguage></SetupUILanguage>
            <InputLocale>en-US</InputLocale>
            <SystemLocale>en-US</SystemLocale>
            <UILanguage>en-US</UILanguage>
            <UserLocale>en-US</UserLocale>
        </component>
        <component name="Microsoft-Windows-Setup" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
            <DiskConfiguration>
                <Disk wcm:action="add">
                    <CreatePartitions>
                        <CreatePartition wcm:action="add"><Order>1</Order><Size>250</Size><Type>Primary</Type></CreatePartition>
                        <CreatePartition wcm:action="add"><Order>2</Order><Extend>true</Extend><Type>Primary</Type></CreatePartition>
                    </CreatePartitions>
                    <ModifyPartitions>
                        <ModifyPartition wcm:action="add"><Order>1</Order><PartitionID>1</PartitionID><Format>NTFS</Format><Label>Boot</Label><Active>true</Active></ModifyPartition>
                        <ModifyPartition wcm:action="add"><Order>2</Order><PartitionID>2</PartitionID><Format>NTFS</Format><Label>System</Label></ModifyPartition>
                    </ModifyPartitions>
                    <DiskID>0</DiskID>
                    <WillWipeDisk>true</WillWipeDisk>
                </Disk>
            </DiskConfiguration>
            <ImageInstall>
                <OSImage>
                    <InstallFrom>
                        <MetaData wcm:action="add"><Key>/IMAGE/NAME</Key><Value>Windows Server 2019 SERVERSTANDARD</Value></MetaData>
                    </InstallFrom>
                    <InstallTo><DiskID>0</DiskID><PartitionID>2</PartitionID></InstallTo>
                    <WillShowUI>OnError</WillShowUI>
                </OSImage>
            </ImageInstall>
            <UserData><AcceptEula>true</AcceptEula></UserData>
        </component>
    </settings>
    <settings pass="specialize">
        <component name="Microsoft-Windows-Shell-Setup" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
            <ComputerName>WS1</ComputerName>
            <TimeZone>UTC</TimeZone>
            <RegisteredOwner>LazyOwn</RegisteredOwner>
        </component>
        <component name="Microsoft-Windows-ServerManager-SvrMgrNc" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
            <DoNotOpenServerManagerAtLogon>true</DoNotOpenServerManagerAtLogon>
        </component>
        <component name="Microsoft-Windows-OutOfBoxExperience" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
            <DoNotOpenInitialConfigurationTasksAtLogon>true</DoNotOpenInitialConfigurationTasksAtLogon>
        </component>
    </settings>
    <settings pass="oobeSystem">
        <component name="Microsoft-Windows-Shell-Setup" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
            <AutoLogon>
                <Password><Value>Deploy123.</Value><PlainText>true</PlainText></Password>
                <LogonCount>2</LogonCount>
                <Username>Administrator</Username>
                <Enabled>true</Enabled>
            </AutoLogon>
            <FirstLogonCommands>
                <SynchronousCommand wcm:action="add">
                    <Order>1</Order>
                    <CommandLine>{bootstrap}</CommandLine>
                    <RequiresUserInput>false</RequiresUserInput>
                </SynchronousCommand>
            </FirstLogonCommands>
            <OOBE>
                <HideEULAPage>true</HideEULAPage>
                <HideLocalAccountScreen>true</HideLocalAccountScreen>
                <HideOEMRegistrationScreen>true</HideOEMRegistrationScreen>
                <HideOnlineAccountScreens>true</HideOnlineAccountScreens>
                <HideWirelessSetupInOOBE>true</HideWirelessSetupInOOBE>
                <NetworkLocation>Home</NetworkLocation>
                <ProtectYourPC>1</ProtectYourPC>
            </OOBE>
            <UserAccounts>
                <AdministratorPassword><Value>Deploy123.</Value><PlainText>true</PlainText></AdministratorPassword>
            </UserAccounts>
        </component>
    </settings>
</unattend>
"""


def render_provision_script() -> str:
    """Render the idempotent WS1 in-guest provisioning script.

    The script runs twice: once at first logon to set the static address,
    rename the host and join the domain, then again from a scheduled task
    after the reboot to enable WinRM/RDP/autologon and the lab
    misconfigurations.

    Returns:
        PowerShell script text.
    """
    template = r"""$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
$stateFile = 'C:\Windows\Setup\Scripts\ws1-state.txt'
$logFile = 'C:\Windows\Setup\Scripts\ws1-provision.log'
function Write-Log([string]$Message) {
    $line = "$((Get-Date).ToString('o')) $Message"
    Add-Content -Path $logFile -Value $line -Encoding utf8
}

$mutex = New-Object System.Threading.Mutex($false, 'Global\LZWS1Provision')
$acquired = $false
try {
    $acquired = $mutex.WaitOne(0)
} catch [System.Threading.AbandonedMutexException] {
    $acquired = $true
}
if (-not $acquired) {
    Write-Log 'another provisioning instance is running'
    exit 0
}

$mac = '__WS1_MAC_DASHED__'
$adapter = Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object { $_.MacAddress -eq $mac } | Select-Object -First 1
if (-not $adapter) {
    $adapter = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object { $_.MacAddress -eq $mac } | Select-Object -First 1
}
$phase = 'install'
if (Test-Path $stateFile) { $phase = (Get-Content $stateFile -Raw).Trim() }
Write-Log "phase=$phase adapter=$($adapter.Name) host=$env:COMPUTERNAME"

if ($phase -eq 'install') {
    if ($adapter) {
        Set-NetIPInterface -InterfaceIndex $adapter.ifIndex -Dhcp Disabled -ErrorAction SilentlyContinue
        Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
        New-NetIPAddress -InterfaceIndex $adapter.ifIndex -IPAddress '__WS1_IP__' -PrefixLength 24 -ErrorAction SilentlyContinue | Out-Null
        Set-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -ServerAddresses '__DC_IP__' -ErrorAction SilentlyContinue
    }
    if ($env:COMPUTERNAME -ne 'WS1') {
        Rename-Computer -NewName 'WS1' -Force -ErrorAction SilentlyContinue
    }
    Set-Content -Path $stateFile -Value 'join' -Encoding ascii
    $secure = ConvertTo-SecureString '__DOMAIN_ADMIN_PASSWORD__' -AsPlainText -Force
    $cred = New-Object System.Management.Automation.PSCredential('__DOMAIN_NETBIOS__\__DOMAIN_ADMIN__', $secure)
    $joined = $false
    for ($attempt = 1; $attempt -le 30; $attempt++) {
        Write-Log "domain join attempt $attempt"
        Add-Computer -DomainName '__DOMAIN__' -Credential $cred -Force -ErrorAction SilentlyContinue
        if ($?) { $joined = $true; break }
        Start-Sleep -Seconds 10
    }
    if (-not $joined) {
        Set-Content -Path $stateFile -Value 'install' -Encoding ascii
        Write-Log 'domain join failed; will retry'
        exit 1
    }
    Restart-Computer -Force
    exit 0
}

Enable-PSRemoting -SkipNetworkProfileCheck -Force -ErrorAction SilentlyContinue
Set-Item WSMan:\localhost\Client\TrustedHosts -Value '*' -Force -ErrorAction SilentlyContinue
Set-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' -Name LocalAccountTokenFilterPolicy -Value 1 -Type DWord -Force
Set-Service -Name WinRM -StartupType Automatic -ErrorAction SilentlyContinue
Start-Service WinRM -ErrorAction SilentlyContinue
Enable-NetFirewallRule -DisplayGroup 'Windows Remote Management' -ErrorAction SilentlyContinue
Enable-NetFirewallRule -DisplayGroup 'Remote Desktop' -ErrorAction SilentlyContinue
Enable-NetFirewallRule -DisplayGroup 'File and Printer Sharing' -ErrorAction SilentlyContinue
Set-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' -Name ConsentPromptBehaviorAdmin -Value 0 -Force

$winlogon = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
Set-ItemProperty -Path $winlogon -Name AutoAdminLogon -Value '1'
Set-ItemProperty -Path $winlogon -Name DefaultDomainName -Value '__DOMAIN_NETBIOS__'
Set-ItemProperty -Path $winlogon -Name DefaultUserName -Value '__FIRST_USER__'
Set-ItemProperty -Path $winlogon -Name DefaultPassword -Value '__FIRST_USER_PASSWORD__'

net localgroup 'Remote Desktop Users' '__DOMAIN_NETBIOS__\__FIRST_USER__' /add | Out-Null

$serviceDir = 'C:\Program Files\Remoting\Service Binary'
New-Item -ItemType Directory -Path $serviceDir -Force | Out-Null
Copy-Item 'C:\Windows\System32\notepad.exe' (Join-Path $serviceDir 'itman.exe') -Force -ErrorAction SilentlyContinue
sc.exe create ItManSvc binPath= '"C:\Program Files\Remoting\Service Binary\itman.exe"' start= auto DisplayName= 'ItManSvc' | Out-Null
sc.exe description ItManSvc 'Internal Management Service for Administrative Tasks' | Out-Null
sc.exe sdset ItManSvc 'D:(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)(A;;CCLCSWLOCRRC;;;IU)(A;;CCLCSWLOCRRC;;;SU)(A;;RPWPCR;;;WD)' | Out-Null
icacls 'C:\Program Files\Remoting' /grant 'Authenticated Users:(WD)' /T | Out-Null

Set-Content -Path $stateFile -Value 'ready' -Encoding ascii
Set-Content -Path 'C:\ws1-ready.txt' -Value "WS1 ready $((Get-Date).ToString('o'))" -Encoding ascii
schtasks.exe /delete /tn LZWS1 /f | Out-Null
Write-Log 'ready'
"""
    replacements = {
        "__WS1_MAC_DASHED__": "-".join(WS1_MAC[i : i + 2] for i in range(0, len(WS1_MAC), 2)),
        "__WS1_IP__": WS1_IP,
        "__DC_IP__": DC_IP,
        "__DOMAIN__": DOMAIN,
        "__DOMAIN_NETBIOS__": DOMAIN_NETBIOS,
        "__DOMAIN_ADMIN__": DOMAIN_ADMIN,
        "__DOMAIN_ADMIN_PASSWORD__": DOMAIN_ADMIN_PASSWORD,
        "__FIRST_USER__": FIRST_USER,
        "__FIRST_USER_PASSWORD__": FIRST_USER_PASSWORD,
    }
    for token, value in replacements.items():
        template = template.replace(token, value)
    return template


def render_bootstrap() -> str:
    """Render the batch file that installs and schedules the WS1 script.

    Returns:
        Batch text copied onto the answer-file ISO.
    """
    return (
        "@echo off\r\n"
        "set SRC=\r\n"
        'for %%D in (D E F G H I J) do if exist "%%D:\\provision-ws1.ps1" set "SRC=%%D:\\provision-ws1.ps1"\r\n'
        'if "%SRC%"=="" exit /b 1\r\n'
        'mkdir "C:\\Windows\\Setup\\Scripts" 2>nul\r\n'
        'copy /y "%SRC%" "C:\\Windows\\Setup\\Scripts\\provision-ws1.ps1" >nul\r\n'
        'schtasks /create /sc minute /mo 5 /tn LZWS1 /tr "powershell -NoProfile -ExecutionPolicy Bypass '
        '-File C:\\Windows\\Setup\\Scripts\\provision-ws1.ps1" /ru SYSTEM /rl HIGHEST /f >nul 2>&1\r\n'
        'powershell -NoProfile -ExecutionPolicy Bypass -File "C:\\Windows\\Setup\\Scripts\\provision-ws1.ps1"\r\n'
    )


def iso_members() -> dict[str, str]:
    """Return the answer-file ISO members and their content.

    Returns:
        Mapping of file name to text payload.
    """
    return {
        "autounattend.xml": render_autounattend(),
        WS1_PROVISION_REL: render_provision_script(),
        WS1_BOOTSTRAP_REL: render_bootstrap(),
    }


def _show_vm(ctx: CompatContext, name: str) -> str:
    """Return the machine-readable VBoxManage info for one VM."""
    binary = ctx.vbox()
    if not binary:
        return ""
    result = ctx.run([binary, "showvminfo", name, "--machinereadable"], 30)
    return result.stdout or ""


def _vm_state(ctx: CompatContext, name: str) -> str:
    """Return the normalized VM state."""
    for line in _show_vm(ctx, name).splitlines():
        if line.startswith("VMState="):
            return line.split("=", 1)[1].strip().strip('"').lower()
    return ""


def _vm_exists(ctx: CompatContext, name: str) -> bool:
    """Return whether a VM is registered."""
    binary = ctx.vbox()
    if not binary:
        return False
    return ctx.run([binary, "showvminfo", name, "--machinereadable"], 30).returncode == 0


def _machines(ctx: CompatContext) -> list[dict[str, Any]]:
    """Return the GitHub inventory rows, cached on the context."""
    if ctx._machines:
        return ctx._machines
    try:
        from modules import ad_training_lab

        ctx._machines = ad_training_lab.machines(ctx.root)
    except Exception:
        ctx._machines = []
    return ctx._machines


def _source_present(ctx: CompatContext) -> bool:
    """Return whether the cloned GitHub source exposes the LUDUS inventory."""
    base = ctx.root / SOURCE_DIR
    return (base / "ludus" / "config.yml").is_file() or (base / "ludus" / "hosts.yml").is_file()


def _apply_source(ctx: CompatContext) -> str:
    """Clone the upstream GitHub lab when it is missing."""
    target = ctx.root / SOURCE_DIR
    target.parent.mkdir(parents=True, exist_ok=True)
    ctx.emit(f"cloning {REPO_URL} into {target}")
    result = safe_git_clone(REPO_URL, target, timeout=300)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[-300:]
        raise RuntimeError(f"git clone failed: {detail}")
    return f"cloned {REPO_URL}"


def _inventory_current(ctx: CompatContext) -> bool:
    """Return whether both generated inventories are current."""
    rows = _machines(ctx)
    inventory = ctx.root / INVENTORY_REL
    ludus = ctx.root / LUDUS_CONFIG_REL
    return (
        inventory.is_file()
        and ludus.is_file()
        and inventory.read_text(encoding="utf-8") == render_inventory(rows)
        and ludus.read_text(encoding="utf-8") == render_ludus_config(rows)
    )


def _apply_inventory(ctx: CompatContext) -> str:
    """Render the two-machine Ansible and LUDUS inventories."""
    rows = _machines(ctx)
    _write_if_changed(ctx.root / INVENTORY_REL, render_inventory(rows))
    _write_if_changed(ctx.root / LUDUS_CONFIG_REL, render_ludus_config(rows))
    return f"wrote {INVENTORY_REL} and {LUDUS_CONFIG_REL} for {', '.join(COMPAT_MACHINES)}"


def _provision_current(ctx: CompatContext) -> bool:
    """Return whether the WS1 provisioning script is current."""
    path = ctx.root / WS1_PROVISION_REL
    try:
        return path.is_file() and path.read_text(encoding="utf-8") == render_provision_script()
    except OSError:
        return False


def _apply_provision(ctx: CompatContext) -> str:
    """Render the WS1 provisioning script."""
    changed = _write_if_changed(ctx.root / WS1_PROVISION_REL, render_provision_script())
    return "wrote provision-ws1.ps1" if changed else "provision-ws1.ps1 already current"


def _autounattend_current(ctx: CompatContext) -> bool:
    """Return whether the WS1 autounattend XML is current."""
    path = ctx.root / WS1_AUTOUNATTEND_XML_REL
    try:
        return path.is_file() and path.read_text(encoding="utf-8") == render_autounattend()
    except OSError:
        return False


def _apply_autounattend(ctx: CompatContext) -> str:
    """Render the WS1 autounattend XML."""
    changed = _write_if_changed(ctx.root / WS1_AUTOUNATTEND_XML_REL, render_autounattend())
    return "wrote autounattend-ws1.xml" if changed else "autounattend-ws1.xml already current"


def _iso_digest() -> str:
    """Return the digest of the answer-file ISO inputs."""
    payload = "\n".join(f"{name}:{_sha(content)}" for name, content in iso_members().items())
    return _sha(payload)


def _iso_current(ctx: CompatContext) -> bool:
    """Return whether the answer-file ISO matches the rendered members."""
    iso = ctx.root / WS1_AUTOUNATTEND_ISO_REL
    marker = ctx.root / WS1_ISO_DIR / ".built"
    if not iso.is_file() or iso.stat().st_size == 0 or not marker.is_file():
        return False
    try:
        return marker.read_text(encoding="utf-8").strip() == _iso_digest()
    except OSError:
        return False


def _apply_iso(ctx: CompatContext) -> str:
    """Build the answer-file ISO from the rendered XML and scripts."""
    if _ws1_running(ctx) and _ws1_media_attached(ctx):
        return "PENDING: stop WS1 before rebuilding the attached answer ISO"
    tool = _iso_tool()
    if not tool:
        raise RuntimeError("no ISO builder found (genisoimage, mkisofs or xorriso)")
    staging = ctx.root / WS1_ISO_DIR
    staging.mkdir(parents=True, exist_ok=True)
    for name, content in iso_members().items():
        (staging / name).write_text(content, encoding="utf-8", newline="")
    iso = ctx.root / WS1_AUTOUNATTEND_ISO_REL
    iso.parent.mkdir(parents=True, exist_ok=True)
    argv = [tool]
    if Path(tool).name == "xorriso":
        argv.extend(["-as", "mkisofs"])
    argv.extend(["-quiet", "-J", "-R", "-V", "WS1UNATTEND", "-o", str(iso), str(staging)])
    result = ctx.run(argv, ISO_TIMEOUT_SEC)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[-300:]
        raise RuntimeError(f"ISO build failed: {detail}")
    (staging / ".built").write_text(_iso_digest(), encoding="utf-8")
    return f"built {WS1_AUTOUNATTEND_ISO_REL}"


def _dc_hostonly_current(ctx: CompatContext) -> bool:
    """Return whether the DC already exposes the host-only NIC."""
    info = _show_vm(ctx, DC_VM_NAME)
    return 'hostonlyadapter2="vboxnet0"' in info or f'hostonlyadapter2="{HOSTONLY_INTERFACE}"' in info


def _apply_dc_hostonly(ctx: CompatContext) -> str:
    """Ensure the DC host-only NIC is bound to ``vboxnet0``."""
    binary = ctx.vbox()
    if not binary:
        raise RuntimeError("VBoxManage not found")
    state = _vm_state(ctx, DC_VM_NAME)
    if state in RUNNING_STATES | {"paused"}:
        raise RuntimeError(f"DC VM is {state}; stop it before patching the network adapter")
    result = ctx.run([binary, "modifyvm", DC_VM_NAME, "--nic2", "hostonly", "--hostonlyadapter2", HOSTONLY_INTERFACE])
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "").strip()[-300:])
    return f"bound {DC_VM_NAME} host-only NIC to {HOSTONLY_INTERFACE}"


def _ws1_vm_current(ctx: CompatContext) -> bool:
    """Return whether the WS1 VM is registered with its system disk attached."""
    info = _show_vm(ctx, WS1_VM_NAME)
    if not info:
        return False
    return (ctx.root / WS1_DISK_REL).name in info


def _ws1_media_attached(ctx: CompatContext) -> bool:
    """Return whether WS1 still has an ISO attached to either DVD drive."""
    info = _show_vm(ctx, WS1_VM_NAME)
    for port in ("0", "1"):
        key = f'"IDE-{port}-0"='
        for line in info.splitlines():
            if line.startswith(key):
                value = line.split("=", 1)[1].strip().strip('"')
                if value and value.lower() != "none":
                    return True
    return False


def _apply_ws1_vm(ctx: CompatContext) -> str:
    """Create and register the WS1 VM with its disk and media.

    The migration is idempotent at the VBoxManage level: it creates the
    disk only when missing and registers the VM only when absent.
    """
    binary = ctx.vbox()
    if not binary:
        raise RuntimeError("VBoxManage not found")
    server_iso = ctx.root / SERVER_ISO_REL
    answer_iso = ctx.root / WS1_AUTOUNATTEND_ISO_REL
    if not server_iso.is_file():
        raise RuntimeError(f"missing Windows ISO: {server_iso}")
    if not answer_iso.is_file():
        raise RuntimeError(f"missing answer-file ISO: {answer_iso}")
    disk = ctx.root / WS1_DISK_REL
    disk.parent.mkdir(parents=True, exist_ok=True)
    if not disk.is_file():
        created = ctx.run(
            [binary, "createmedium", "disk", "--filename", str(disk), "--size", str(WS1_DISK_MB), "--format", "VDI"]
        )
        if created.returncode != 0:
            raise RuntimeError((created.stderr or created.stdout or "").strip()[-300:])
    if not _vm_exists(ctx, WS1_VM_NAME):
        created = ctx.run(
            [
                binary,
                "createvm",
                "--name",
                WS1_VM_NAME,
                "--ostype",
                WS1_OSTYPE,
                "--register",
                "--basefolder",
                str(ctx.root / "vm"),
            ]
        )
        if created.returncode != 0:
            raise RuntimeError((created.stderr or created.stdout or "").strip()[-300:])
    config = ctx.run(
        [
            binary,
            "modifyvm",
            WS1_VM_NAME,
            "--memory",
            str(WS1_MEMORY_MB),
            "--cpus",
            str(WS1_CPUS),
            "--vram",
            str(WS1_VRAM_MB),
            "--firmware",
            "bios",
            "--boot1",
            "dvd",
            "--boot2",
            "disk",
            "--boot3",
            "none",
            "--boot4",
            "none",
            "--nic1",
            "nat",
            "--nictype1",
            "82540EM",
            "--cableconnected1",
            "on",
            "--nic2",
            "hostonly",
            "--hostonlyadapter2",
            HOSTONLY_INTERFACE,
            "--nictype2",
            "82540EM",
            "--macaddress2",
            WS1_MAC,
            "--cableconnected2",
            "on",
            "--natpf1",
            f"rdp,tcp,127.0.0.1,{WS1_RDP_HOST_PORT},,{RDP_PORT}",
            "--natpf1",
            f"winrm,tcp,127.0.0.1,{WS1_WINRM_HOST_PORT},,{WINRM_PORT}",
        ]
    )
    if config.returncode != 0:
        raise RuntimeError((config.stderr or config.stdout or "").strip()[-300:])
    for controller in ("SATA", "IDE"):
        ctx.run(
            [binary, "storagectl", WS1_VM_NAME, "--name", controller, "--add", controller.lower(), "--portcount", "2"]
        )
    ctx.run(
        [
            binary,
            "storageattach",
            WS1_VM_NAME,
            "--storagectl",
            "SATA",
            "--port",
            "0",
            "--device",
            "0",
            "--type",
            "hdd",
            "--medium",
            str(disk),
        ]
    )
    ctx.run(
        [
            binary,
            "storageattach",
            WS1_VM_NAME,
            "--storagectl",
            "IDE",
            "--port",
            "0",
            "--device",
            "0",
            "--type",
            "dvddrive",
            "--medium",
            str(server_iso),
        ]
    )
    ctx.run(
        [
            binary,
            "storageattach",
            WS1_VM_NAME,
            "--storagectl",
            "IDE",
            "--port",
            "1",
            "--device",
            "0",
            "--type",
            "dvddrive",
            "--medium",
            str(answer_iso),
        ]
    )
    return f"created/updated {WS1_VM_NAME} at {disk}"


def _ws1_running(ctx: CompatContext) -> bool:
    """Return whether the WS1 VM is already running."""
    return _vm_state(ctx, WS1_VM_NAME) in RUNNING_STATES


def _apply_ws1_boot(ctx: CompatContext) -> str:
    """Boot the WS1 VM headlessly when the boot migration is armed."""
    if not ctx.boot:
        return "PENDING: boot disabled for this pass"
    if _ws1_running(ctx):
        return f"{WS1_VM_NAME} already running"
    binary = ctx.vbox()
    if not binary:
        raise RuntimeError("VBoxManage not found")
    result = ctx.run([binary, "startvm", WS1_VM_NAME, "--type", "headless"])
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "").strip()[-300:])
    return f"started {WS1_VM_NAME} headless (first boot installs Windows)"


def _ws1_ready(ctx: CompatContext) -> bool:
    """Return whether WS1 answers WinRM and persist the installed marker."""
    if ctx.probe(WS1_IP, WINRM_PORT, PROBE_TIMEOUT_SEC):
        _write_if_changed(ctx.root / WS1_READY_MARKER_REL, "ready\n")
        return True
    return False


def _apply_ws1_eject(ctx: CompatContext) -> str:
    """Eject the install media once WS1 answers WinRM.

    Leaving the answer-file ISO attached is dangerous after the install:
    a later reboot would boot the DVD first and wipe the VM again. Ejecting
    both drives is allowed while the VM runs and makes the disk the only
    bootable medium.
    """
    if not _ws1_ready(ctx):
        installed = (ctx.root / WS1_READY_MARKER_REL).is_file()
        if not installed:
            return "PENDING: WS1 WinRM not reachable yet; keeping install media attached"
    if _ws1_running(ctx):
        return "PENDING: stop WS1 once to eject the install media and lock the disk boot order"
    binary = ctx.vbox()
    if not binary:
        raise RuntimeError("VBoxManage not found")
    for port in ("0", "1"):
        result = ctx.run(
            [
                binary,
                "storageattach",
                WS1_VM_NAME,
                "--storagectl",
                "IDE",
                "--port",
                port,
                "--device",
                "0",
                "--type",
                "dvddrive",
                "--medium",
                "none",
            ]
        )
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout or "").strip()[-300:])
    order = ctx.run(
        [binary, "modifyvm", WS1_VM_NAME, "--boot1", "disk", "--boot2", "none", "--boot3", "none", "--boot4", "none"]
    )
    if order.returncode != 0:
        raise RuntimeError((order.stderr or order.stdout or "").strip()[-300:])
    return "ejected the WS1 install media and locked the disk boot order"


def _apply_ws1_ready(ctx: CompatContext) -> str:
    """Wait up to ``wait_sec`` for the WS1 WinRM endpoint."""
    if not ctx.wait_sec:
        return "PENDING: WS1 WinRM not reachable yet"
    deadline = time.monotonic() + ctx.wait_sec
    while time.monotonic() < deadline:
        if ctx.probe(WS1_IP, WINRM_PORT, PROBE_TIMEOUT_SEC):
            return f"WS1 WinRM reachable on {WS1_IP}:{WINRM_PORT}"
        ctx.emit(f"waiting for WS1 WinRM on {WS1_IP}:{WINRM_PORT} ...")
        time.sleep(PROBE_INTERVAL_SEC)
    return f"PENDING: WS1 WinRM still unavailable on {WS1_IP}:{WINRM_PORT}"


def build_migrations() -> tuple[Migration, ...]:
    """Return the ordered compatibility migration list.

    Returns:
        Ordered tuple of :class:`Migration` steps.
    """
    return (
        Migration(
            id="source-checkout",
            description="Clone or reuse the upstream GitHub AD training lab",
            check=_source_present,
            apply=_apply_source,
        ),
        Migration(
            id="vbox-inventory",
            description="Map the LUDUS inventory to the two-machine VirtualBox profile",
            check=_inventory_current,
            apply=_apply_inventory,
        ),
        Migration(
            id="ws1-provision-script",
            description="Render the idempotent WS1 in-guest provisioning script",
            check=_provision_current,
            apply=_apply_provision,
        ),
        Migration(
            id="ws1-autounattend",
            description="Render the WS1 autounattend answer file",
            check=_autounattend_current,
            apply=_apply_autounattend,
        ),
        Migration(
            id="ws1-answer-iso",
            description="Build the answer-file ISO with autounattend, bootstrap and provision script",
            check=_iso_current,
            apply=_apply_iso,
        ),
        Migration(
            id="dc-hostonly",
            description="Ensure the DC host-only adapter is bound to vboxnet0",
            check=_dc_hostonly_current,
            apply=_apply_dc_hostonly,
        ),
        Migration(
            id="ws1-vm",
            description="Create and register the WS1 VM with disk and media",
            check=_ws1_vm_current,
            apply=_apply_ws1_vm,
        ),
        Migration(
            id="ws1-boot",
            description="Boot WS1 headless so Windows installs on first run",
            check=_ws1_running,
            apply=_apply_ws1_boot,
        ),
        Migration(
            id="ws1-winrm",
            description="Wait for the WS1 WinRM endpoint after the domain join",
            check=_ws1_ready,
            apply=_apply_ws1_ready,
        ),
        Migration(
            id="ws1-eject-media",
            description="Eject the WS1 install media after Windows answers WinRM",
            check=lambda ctx: not _ws1_media_attached(ctx),
            apply=_apply_ws1_eject,
        ),
    )


def apply_migrations(
    ctx: CompatContext,
    only: Sequence[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Run the compatibility migrations, skipping already-satisfied steps.

    Args:
        ctx: Compatibility context.
        only: Optional subset of migration ids to run.

    Returns:
        Mapping of migration id to ``{"status", "detail", "elapsed"}``.
    """
    wanted = set(only) if only else None
    report: dict[str, dict[str, Any]] = {}
    for migration in build_migrations():
        if wanted is not None and migration.id not in wanted:
            continue
        started = time.monotonic()
        try:
            if migration.check(ctx):
                report[migration.id] = {
                    "status": "skipped",
                    "detail": "already applied",
                    "elapsed": round(time.monotonic() - started, 3),
                }
                continue
        except Exception as exc:
            report[migration.id] = {
                "status": "failed",
                "detail": f"check failed: {exc}"[:300],
                "elapsed": round(time.monotonic() - started, 3),
            }
            continue
        try:
            detail = migration.apply(ctx)
        except Exception as exc:
            report[migration.id] = {
                "status": "failed",
                "detail": str(exc)[:300],
                "elapsed": round(time.monotonic() - started, 3),
            }
            continue
        status = "pending" if str(detail).startswith("PENDING:") else "applied"
        report[migration.id] = {
            "status": status,
            "detail": str(detail)[:300],
            "elapsed": round(time.monotonic() - started, 3),
        }
    return report


def prepare(
    root: Path | str | None = None,
    *,
    notify: Notify | None = None,
    runner: Runner | None = None,
    probe: Probe | None = None,
    boot: bool = False,
    wait_sec: float = 0.0,
) -> dict[str, Any]:
    """Prepare the VirtualBox compatibility profile for the AD training lab.

    Args:
        root: Optional lab root override; defaults to the configured lab
            install path.
        notify: Optional progress callback.
        runner: Optional command runner override.
        probe: Optional TCP probe override.
        boot: Whether the WS1 boot migration may start the VM.
        wait_sec: How long the readiness migration may wait for WinRM.

    Returns:
        Mapping with ``root``, ``report``, ``ok`` and ``pending`` keys.
    """
    if root is None:
        try:
            from modules import ad_training_lab

            base = ad_training_lab.root()
        except Exception:
            base = Path("sessions") / LAB_ID
    else:
        base = Path(root).expanduser()
    ctx = CompatContext(
        root=base,
        runner=runner or _default_runner,
        probe=probe or _default_probe,
        notify=notify,
        boot=boot,
        wait_sec=wait_sec,
    )
    report = apply_migrations(ctx)
    failed = [key for key, row in report.items() if row.get("status") == "failed"]
    pending = [key for key, row in report.items() if row.get("status") == "pending"]
    return {"root": str(base), "report": report, "ok": not failed, "failed": failed, "pending": pending}


def render_report(report: Mapping[str, Any]) -> list[str]:
    """Render one compatibility report for operator output.

    Args:
        report: Value returned by :func:`prepare`.

    Returns:
        Display lines.
    """
    lines = [f"VirtualBox compatibility profile under {report.get('root', '')}"]
    for name, row in (report.get("report") or {}).items():
        status = str(row.get("status", ""))
        label = {"applied": " ok ", "skipped": "skip", "pending": "wait", "failed": "FAIL"}.get(status, status)
        lines.append(f"    [{label}] {name}: {row.get('detail', '')}")
    return lines


__all__ = [
    "COMPAT_MACHINES",
    "CompatContext",
    "DC_IP",
    "DC_VM_NAME",
    "DOMAIN",
    "HOSTONLY_INTERFACE",
    "INVENTORY_REL",
    "LAB_ID",
    "Migration",
    "REPO_URL",
    "SERVER_ISO_REL",
    "WS1_IP",
    "WS1_MAC",
    "WS1_VM_NAME",
    "apply_migrations",
    "build_migrations",
    "iso_members",
    "prepare",
    "render_autounattend",
    "render_bootstrap",
    "render_inventory",
    "render_ludus_config",
    "render_provision_script",
    "render_report",
    "select_machines",
]
