#!/usr/bin/env python3
"""Integration harness for the BlackObsidianC2 Linux/Windows gyms.

Launches BlackObsidianC2 (PocketBase + lazybeacon/2), then runs both Go and C
beacons for the selected OS and verifies that each completes the hybrid
X25519 + ML-KEM-768 handshake, polls a sealed command frame and submits a
sealed report whose output matches the issued command.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
import urllib3

urllib3.disable_warnings()

ROOT = Path(__file__).resolve().parent.parent
C2_BIN = ROOT / "external/.exploit/BlackObsidianC2/c2-server"
ARTIFACTS = ROOT / "sessions/gym_blackobsidian"
ADMIN_EMAIL = "admin@lazylab.local"
ADMIN_PASS = "LazyOwnTest123!@#"
WAIT_SEC = 30


def wait_for(predicate, timeout=WAIT_SEC, interval=0.4):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            value = predicate()
            if value:
                return value
        except Exception:
            continue
        time.sleep(interval)
    return None


def admin_headers(base: str) -> dict[str, str]:
    auth = requests.post(
        f"{base}/api/collections/_superusers/auth-with-password",
        json={"identity": ADMIN_EMAIL, "password": ADMIN_PASS},
        verify=False,  # noqa: S501
        timeout=10,  # noqa: S501
    )
    auth.raise_for_status()
    return {"Authorization": auth.json()["token"]}


def run_beacon(
    label: str,
    command: list[str],
    env: dict[str, str],
    client_id: str,
    marker: str,
    expected: str,
    base: str,
    headers: dict[str, str],
    c2_log: Path,
) -> bool:
    issued = requests.post(
        f"{base}/api/c2/admin/issue_command",
        json={"client_id": client_id, "command": marker},
        headers=headers,
        verify=False,  # noqa: S501
        timeout=10,  # noqa: S501
    )
    issued.raise_for_status()
    proc = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    found = None
    try:

        def check():
            resp = requests.get(f"{base}/api/c2/admin/results/{client_id}", headers=headers, verify=False, timeout=5)  # noqa: S501
            if resp.status_code != 200:
                return None
            for row in resp.json():
                if expected in str(row.get("output", "")):
                    return row
            return None

        found = wait_for(check, timeout=WAIT_SEC)
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
    if found:
        print(f"[PASS] {label:14s} client={client_id} output={found['output'].strip()[:80]}")
        return True
    print(f"[FAIL] {label:14s} client={client_id} beacon_output={out[-600:]!r}")
    print(f"       c2_log_tail={c2_log.read_text(errors='replace')[-600:]!r}")
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=["linux", "windows", "all"], default="all")
    parser.add_argument("--port", type=int, default=19443)
    parser.add_argument("--work", default=None)
    args = parser.parse_args()

    if not C2_BIN.is_file():
        raise SystemExit(f"missing {C2_BIN}")
    if args.only in ("windows", "all") and args.port != 19443:
        raise SystemExit("C Windows beacon is compiled for https://127.0.0.1:19443; use --port 19443")
    work = Path(args.work) if args.work else Path(tempfile.mkdtemp(prefix="bo_gym_"))
    work.mkdir(parents=True, exist_ok=True)
    cert = work / "cert.pem"
    key = work / "key.pem"
    subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-new",
            "-x509",
            "-key",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    data_dir = work / "pb_data"
    subprocess.run(
        [str(C2_BIN), "superuser", "upsert", ADMIN_EMAIL, ADMIN_PASS, "--dir", str(data_dir)],
        check=True,
        capture_output=True,
        env={**os.environ, "TLS_CERT": str(cert), "TLS_KEY": str(key)},
    )
    log_path = work / "c2.log"
    log = open(log_path, "w")
    c2 = subprocess.Popen(
        [str(C2_BIN), "serve", f"--https=127.0.0.1:{args.port}", f"--dir={data_dir}"],
        cwd=str(C2_BIN.parent),
        env={**os.environ, "TLS_CERT": str(cert), "TLS_KEY": str(key)},
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        base = f"https://127.0.0.1:{args.port}"
        if not wait_for(
            lambda: (
                requests.get(
                    f"{base}/get_connected_clients",
                    verify=False,  # noqa: S501
                    timeout=2,
                ).status_code
                == 200
            )
        ):
            raise RuntimeError(f"C2 did not start:\n{log_path.read_text(errors='replace')[-2000:]}")
        headers = admin_headers(base)
        results = []
        linux = args.only in ("linux", "all")
        windows = args.only in ("windows", "all")

        if linux:
            cid = "gym_go_linux"
            expected = f"GYM_LINUX_GO_{cid}"
            results.append(
                run_beacon(
                    "go/linux",
                    [str(ARTIFACTS / "beacon_go_linux"), "-c2", base, "-client", cid, "-once", "-sleep", "1"],
                    {},
                    cid,
                    f"echo {expected}",
                    expected,
                    base,
                    headers,
                    log_path,
                )
            )

            cid = "gym_c_linux"
            cfg = work / f"config_{cid}.json"
            cfg_data = json.loads((ARTIFACTS / "config_c_linux.json").read_text())
            cfg_data["c2"]["url"] = base
            cfg_data["c2"]["client_id"] = cid
            cfg_data["timing"]["sleep_seconds"] = 1
            cfg.write_text(json.dumps(cfg_data))
            expected = f"GYM_LINUX_C_{cid}"
            results.append(
                run_beacon(
                    "c/linux",
                    [str(ARTIFACTS / "beacon_c_linux")],
                    {**os.environ, "BSB_CONFIG": str(cfg)},
                    cid,
                    f"echo {expected}",
                    expected,
                    base,
                    headers,
                    log_path,
                )
            )

        if windows:
            cid = "gym_go_win"
            expected = f"GYM_WIN_GO_{cid}"
            results.append(
                run_beacon(
                    "go/windows",
                    ["wine", str(ARTIFACTS / "beacon_go_win.exe"), "-c2", base, "-client", cid, "-once", "-sleep", "1"],
                    {**os.environ, "WINEDEBUG": "-all"},
                    cid,
                    f"cmd /C echo {expected}",
                    expected,
                    base,
                    headers,
                    log_path,
                )
            )

            cid = "gym_c_win"
            expected = f"GYM_WIN_C_{cid}"
            results.append(
                run_beacon(
                    "c/windows",
                    ["wine", str(ARTIFACTS / "beacon_c_win.exe")],
                    {**os.environ, "WINEDEBUG": "-all", "LZ_CLIENT_ID": cid},
                    cid,
                    f"cmd /C echo {expected}",
                    expected,
                    base,
                    headers,
                    log_path,
                )
            )

        print(f"SUMMARY: {sum(results)}/{len(results)} beacon pairs passed")
        return 0 if results and all(results) else 1
    finally:
        c2.terminate()
        try:
            c2.wait(timeout=5)
        except subprocess.TimeoutExpired:
            c2.kill()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
