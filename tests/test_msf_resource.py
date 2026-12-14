"""Tests for Metasploit resource-script rendering and verdicts."""

from __future__ import annotations

from modules.msf_resource import (
    MsfInvocation,
    evidence_lines,
    failure_lines,
    parse_automsf_line,
    summarize,
)


class TestParseAutomsfLine:
    def test_bare_module_is_accepted(self) -> None:
        invocation, errors = parse_automsf_line(
            "auxiliary/scanner/smb/smb_version", rhosts="10.0.0.5", lhost="10.0.0.1", lport="4444"
        )
        assert errors == []
        assert invocation is not None
        assert invocation.modules == ("auxiliary/scanner/smb/smb_version",)
        assert invocation.rhosts == "10.0.0.5"

    def test_flags_override_payload_values(self) -> None:
        invocation, errors = parse_automsf_line(
            "-host 192.168.56.10 -lhost 192.168.56.1 -lport 9001 "
            "-modules auxiliary/scanner/smb/smb_version,auxiliary/scanner/nfs/nfsmount",
            rhosts="10.0.0.5",
            lhost="10.0.0.1",
            lport="4444",
        )
        assert errors == []
        assert invocation is not None
        assert invocation.modules == (
            "auxiliary/scanner/smb/smb_version",
            "auxiliary/scanner/nfs/nfsmount",
        )
        assert (invocation.rhosts, invocation.lhost, invocation.lport) == ("192.168.56.10", "192.168.56.1", "9001")

    def test_anonymous_flag_is_accepted(self) -> None:
        invocation, errors = parse_automsf_line("auxiliary/scanner/smb/smb_login -anonymous")
        assert errors == []
        assert invocation is not None
        assert invocation.anonymous is True

    def test_unknown_flag_is_rejected_with_usage(self) -> None:
        invocation, errors = parse_automsf_line("auxiliary/scanner/smb/smb_version --bogus")
        assert invocation is None
        assert any("unknown option" in error for error in errors)
        assert any(error.startswith("Usage:") for error in errors)

    def test_non_module_path_is_rejected(self) -> None:
        invocation, errors = parse_automsf_line("192.168.56.10")
        assert invocation is None
        assert any("invalid module path" in error for error in errors)

    def test_missing_module_is_rejected(self) -> None:
        invocation, errors = parse_automsf_line("-host 192.168.56.10")
        assert invocation is None
        assert any("at least one Metasploit module" in error for error in errors)

    def test_dangling_flag_value_is_rejected(self) -> None:
        invocation, errors = parse_automsf_line("auxiliary/scanner/smb/smb_version -host")
        assert invocation is None
        assert any("needs a value" in error for error in errors)


class TestResourceScript:
    def test_script_sets_each_module_and_optional_listener(self) -> None:
        invocation = MsfInvocation(
            modules=("auxiliary/scanner/smb/smb_version", "auxiliary/scanner/nfs/nfsmount"),
            rhosts="192.168.56.10",
            lhost="192.168.56.1",
            lport="4444",
        )
        lines = invocation.resource_lines()
        assert lines.count("run") == 2
        assert lines[0] == "use auxiliary/scanner/smb/smb_version"
        assert "set RHOSTS 192.168.56.10" in lines
        assert "set LHOST 192.168.56.1" in lines
        assert "set LPORT 4444" in lines
        assert lines[-1] == "exit -y"
        assert invocation.resource_script().startswith("use auxiliary/scanner/smb/smb_version\n")

    def test_listener_lines_are_omitted_when_empty(self) -> None:
        invocation = MsfInvocation(modules=("auxiliary/scanner/smb/smb_version",), rhosts="10.0.0.5")
        script = invocation.resource_script()
        assert "set LHOST" not in script
        assert "set LPORT" not in script

    def test_rc_name_is_sanitized(self) -> None:
        invocation = MsfInvocation(modules=("exploit/windows/iis/iis_webdav_upload_asp",))
        assert invocation.rc_name() == "iis_webdav_upload_asp.rc"


class TestSummarize:
    def test_failed_module_load_is_a_failure(self) -> None:
        output = "[-] Failed to load module: -host\n[-] Unknown datastore option: RHOSTS\n"
        ok, message = summarize(output, 0)
        assert ok is False
        assert "Failed to load module" in message
        assert "Unknown datastore option" in message

    def test_nonzero_exit_without_markers_is_a_failure(self) -> None:
        ok, message = summarize("boom", 1)
        assert ok is False
        assert "status 1" in message

    def test_clean_run_is_success_with_evidence(self) -> None:
        output = "[*] 192.168.56.10:445 - SMB Version: Windows Server 2022\n[+] 192.168.56.10:445 - Host is running Windows\n"
        ok, message = summarize(output, 0)
        assert ok is True
        assert "Host is running Windows" in message

    def test_failure_lines_are_bounded(self) -> None:
        output = "\n".join(f"[-] Auxiliary failed: module {index}" for index in range(30))
        assert len(failure_lines(output)) <= 8

    def test_evidence_lines_are_bounded(self) -> None:
        output = "\n".join(f"[+] step {index}" for index in range(30))
        assert len(evidence_lines(output)) <= 8
