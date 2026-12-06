"""CTF capture checker contracts: evidence must be bound and unspoofable."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from modules import ad_gym, ctf_capture


def test_http_headers_and_staged_paths_are_not_credentials():
    output = "\n".join(
        [
            "Staged: /home/grisun0/LazyOwn/sessions/atomic_exploit_1.json",
            "Host: 172.17.0.2",
            "Disk|sysvol|",
            "namingContexts: DC=lazylab,DC=local",
            "Server: Apache/2.2.8",
        ]
    )
    assert ctf_capture._check_credentials(output) == ""


def test_real_credential_pair_is_captured():
    assert ctf_capture._check_credentials("administrator:LazyOwnAd!Lab42") == "administrator:****"


def test_generated_headers_do_not_credit_apache_trace(tmp_path: Path):
    record = ctf_capture.capture(
        "ms2_apache_trace",
        "172.17.0.2",
        output="Staged: /tmp/x\nHost: 172.17.0.2\nServer: Apache\n",
        sessions_dir=tmp_path,
    )
    assert record["status"] == "failed"
    assert record["matched_checkers"] == []


def test_apache_trace_binds_to_http_trace(tmp_path: Path):
    record = ctf_capture.capture(
        "ms2_apache_trace",
        "172.17.0.2",
        output="TRACE / HTTP/1.1\nHost: 172.17.0.2\nStaged: /tmp/x\n",
        sessions_dir=tmp_path,
    )
    assert record["status"] == "captured"
    assert record["matched_checkers"] == ["http_trace"]


def test_vnc_info_binds_to_vnc_checker(tmp_path: Path):
    output = "| vnc-info:\n|   Protocol version: 3.3\n|   Security types:\n|_    VNC Authentication (2)\n"
    record = ctf_capture.capture("ms2_vnc_info", "172.17.0.2", output=output, sessions_dir=tmp_path)
    assert record["status"] == "captured"
    assert record["matched_checkers"] == ["vnc_info"]


def test_smbclient_machine_listing_is_captured(tmp_path: Path):
    output = "Disk|sysvol|\nDisk|netlogon|\nIPC|IPC$|IPC Service (Samba 4.15.13-Ubuntu)\n"
    record = ctf_capture.capture(
        "ad_smb_shares",
        "172.17.0.3",
        output=output,
        sessions_dir=tmp_path,
        catalogue=ad_gym.get,
    )
    assert record["status"] == "captured"
    assert record["matched_checkers"] == ["smb_shares"]


def test_rid_cycling_has_portable_lookupsid_fallback():
    spec = yaml.safe_load(Path("exploits/ad_lab_rid_cycling.yaml").read_text())
    command = spec["commands"][0]["run"]
    assert re.search(r"\benv/bin/lookupsid\.py", command) is None
    assert ".venv/bin/lookupsid.py" in command


def test_nfs_export_list_is_captured(tmp_path: Path):
    record = ctf_capture.capture(
        "ms2_nfs_exports",
        "172.17.0.2",
        output="Export list for 172.17.0.2:\n/ *(rw,sync,no_root_squash)\n",
        sessions_dir=tmp_path,
    )
    assert record["status"] == "captured"
    assert record["matched_checkers"] == ["nfs_exports"]


def test_smtp_vrfy_250_is_captured(tmp_path: Path):
    record = ctf_capture.capture(
        "ms2_smtp_user_enum",
        "172.17.0.2",
        output="250 2.0.0 root\n550 5.1.1 <nope>: User unknown\n",
        sessions_dir=tmp_path,
    )
    assert record["status"] == "captured"
    assert record["matched_checkers"] == ["smtp_user_enum"]


def test_unbound_vector_never_borrows_shell_evidence():
    entry = {"id": "custom_web_probe", "name": "Custom web probe", "service": "http", "mitre": "T1190"}
    assert ctf_capture._expected_checkers(entry) == ()
