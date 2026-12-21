#!/usr/bin/env python3
"""Capture authenticated Flask C2 screenshots for deployment evidence.

Runs the real LazyOwn Flask monolith in an isolated temporary workspace with a
copy of ``users.json`` plus a dedicated evidence-only admin account (the real
``users.json`` is never modified), logs in with Selenium/Chromium, visits every
GET route that can be resolved, and stores full-page PNGs plus a manifest under
``docs/evidence/flask``.

Usage:
    python3 scripts/capture_flask_evidence.py [--output-dir DIR]
        [--max-height 4000] [--keep-workdir] [--only PREFIX]

The manifest is consumed by ``tests/test_flask_evidence.py`` so a deployment
can fail fast when a page is blank, redirected to login or missing.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image
from werkzeug.security import generate_password_hash

_LOG = logging.getLogger(__name__)
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = REPO_ROOT / "docs" / "evidence" / "flask"
EVIDENCE_USER = "evidence_observer"
EVIDENCE_PASSWORD = os.environ.get("LAZYOWN_EVIDENCE_PASSWORD", "EvidenceOnly!2026#LazyOwn")
CHROME_DRIVER = shutil.which("chromedriver") or "/usr/bin/chromedriver"
CHROME_BIN = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome") or ""


def _sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _prepare_workspace(workdir: Path) -> tuple[Path, dict[str, Any]]:
    """Create an isolated cwd with payload/users/sessions/static copies."""
    original_users = REPO_ROOT / "users.json"
    original_hash = _sha256(original_users)
    sessions = workdir / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    static_dir = workdir / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    payload = json.loads((REPO_ROOT / "payload.json").read_text(encoding="utf-8"))
    port = _free_port()
    payload.update(
        {
            "lhost": "127.0.0.1",
            "c2_bind_address": "127.0.0.1",
            "c2_port": port,
            "c2_https_redirect": False,
            "enable_https": False,
            "c2_open_registration": False,
            "rotate_keys_on_boot": False,
            "c2_require_beacon_hmac": False,
            "c2_mfa_required": False,
            "c2_tls_verify": "false",
            "enable_c2_debug": False,
        }
    )
    (workdir / "payload.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    users = json.loads(original_users.read_text(encoding="utf-8"))
    if not any(str(u.get("username")) == EVIDENCE_USER for u in users):
        users.append(
            {
                "id": max((int(u.get("id", 0) or 0) for u in users), default=0) + 1,
                "username": EVIDENCE_USER,
                "password_hash": generate_password_hash(EVIDENCE_PASSWORD),
                "role": "admin",
                "mfa_enabled": False,
                "mfa_secret": "",
                "recovery_codes": [],
                "elo": 0,
                "tenant_id": "default",
                "must_change_password": False,
            }
        )
    (workdir / "users.json").write_text(json.dumps(users, indent=4), encoding="utf-8")
    # Copy the sessions state needed by the pages without bringing the huge
    # gym storage / archives. Original sessions are never touched.
    source_sessions = REPO_ROOT / "sessions"
    for item in source_sessions.iterdir():
        if item.is_symlink() or not item.exists():
            continue
        if item.is_file():
            if item.name in ("key.aes", ".secret_key") or item.suffix in (".json", ".jsonl", ".log", ".txt"):
                if item.stat().st_size <= 8 * 1024 * 1024:
                    shutil.copy2(item, sessions / item.name)
        elif item.is_dir() and item.name in ("db", "lazy", "findings", "evidence", "traffic", "implant"):
            try:
                shutil.copytree(item, sessions / item.name, dirs_exist_ok=True, symlinks=False)
            except OSError:
                pass
    return workdir, {"port": port, "original_users_hash": original_hash, "payload": payload}


def _load_monolith(workdir: Path):
    spec = importlib.util.spec_from_file_location("lazyc2_evidence_server", str(REPO_ROOT / "lazyc2.py"))
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load lazyc2.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(REPO_ROOT))
    os.chdir(workdir)
    spec.loader.exec_module(module)
    from jinja2 import FileSystemLoader

    module.app.jinja_loader = FileSystemLoader(str(REPO_ROOT / "templates"))
    module.app.root_path = str(REPO_ROOT)
    module.app.static_folder = str(REPO_ROOT / "static")
    from lazyc2.phishing.campaigns import phishing_bp

    if "phishing" not in module.app.blueprints:
        module.app.register_blueprint(phishing_bp)
    module.app.config["SESSIONS_DIR"] = str(workdir / "sessions")
    module.app.config["LAZYOWN_LOAD_PAYLOAD"] = lambda: json.loads((workdir / "payload.json").read_text())
    return module


def _route_candidates(app, sessions: Path) -> tuple[list[tuple[str, str]], list[dict[str, str]]]:
    records = sorted(sessions.glob("*.records.jsonl"))
    client_id = records[0].name[: -len(".records.jsonl")] if records else "lazyown_auto"
    task_id = "t0239"
    int_task_id = 900001
    values = {
        "client_id": client_id,
        "task_id": task_id,
        "int": str(int_task_id),
        "cve_id": "1",
        "ip": "192.168.56.10",
        "username": EVIDENCE_USER,
        "format": "json",
        "name": "whoami.x64.o",
        "event_name": "beacon_connected",
        "short_url": "evidence",
    }
    candidates: list[tuple[str, str]] = []
    skipped: list[dict[str, str]] = []
    for rule in sorted(app.url_map.iter_rules(), key=lambda r: r.rule):
        if "GET" not in (rule.methods or set()):
            continue
        raw = rule.rule
        if raw.startswith("/static") or raw == "/static/<path:filename>":
            continue
        if raw in ("/logout", "/register", "/<short_url>"):
            skipped.append({"rule": raw, "reason": "auth/session or catch-all side effect"})
            continue
        if raw.endswith("/stream"):
            skipped.append({"rule": raw, "reason": "streaming endpoint"})
            continue
        if "<path:" in raw:
            skipped.append({"rule": raw, "reason": "path converter"})
            continue
        url = raw
        placeholders = re.findall(r"<([^>]+)>", raw)
        ok = True
        for token in placeholders:
            name = token.split(":")[-1]
            if name in values:
                url = url.replace(f"<{token}>", values[name])
            else:
                ok = False
                skipped.append({"rule": raw, "reason": f"unknown parameter {name}"})
                break
        if ok:
            candidates.append((rule.endpoint or "", url))
    return candidates, skipped


def _slug(route: str) -> str:
    slug = route.strip("/").replace("/", "__") or "root"
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", slug)
    return slug[:110]


SCREENSHOT_MAX_WIDTH = 1100
SCREENSHOT_MAX_HEIGHT = 1600
SCREENSHOT_SOURCE_MAX_HEIGHT = 2400


def _save_bounded_png(raw: bytes, target: Path) -> tuple[int, int]:
    """Decode, crop long pages and resize to a bounded evidence PNG."""
    import io

    image = Image.open(io.BytesIO(raw)).convert("RGB")
    if image.height > SCREENSHOT_SOURCE_MAX_HEIGHT:
        image = image.crop((0, 0, image.width, SCREENSHOT_SOURCE_MAX_HEIGHT))
    scale = min(
        1.0,
        SCREENSHOT_MAX_WIDTH / max(1, image.width),
        SCREENSHOT_MAX_HEIGHT / max(1, image.height),
    )
    if scale < 1.0:
        image = image.resize(
            (max(1, int(round(image.width * scale))), max(1, int(round(image.height * scale)))),
            Image.LANCZOS,
        )
    image.save(target, format="JPEG", quality=80, optimize=True, progressive=True)
    return image.width, image.height


def _capture_routes(
    port: int, candidates: list[tuple[str, str]], out_dir: Path, max_height: int, only: str
) -> list[dict[str, Any]]:
    from selenium import webdriver
    from selenium.common.exceptions import TimeoutException, WebDriverException
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service

    options = Options()
    options.binary_location = CHROME_BIN
    for arg in (
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--hide-scrollbars",
        "--window-size=1440,1000",
        "--disable-background-networking",
    ):
        options.add_argument(arg)
    driver = webdriver.Chrome(service=Service(CHROME_DRIVER), options=options)
    driver.set_page_load_timeout(15)
    driver.set_script_timeout(10)
    base = f"http://127.0.0.1:{port}"
    entries: list[dict[str, Any]] = []
    try:
        basic_token = base64.b64encode(f"{EVIDENCE_USER}:{EVIDENCE_PASSWORD}".encode()).decode()
        driver.execute_cdp_cmd("Network.enable", {})
        driver.execute_cdp_cmd(
            "Network.setExtraHTTPHeaders",
            {"headers": {"Authorization": f"Basic {basic_token}"}},
        )
        driver.get(f"{base}/login")
        user_input = driver.find_element("name", "username")
        pass_input = driver.find_element("name", "password")
        user_input.clear()
        user_input.send_keys(EVIDENCE_USER)
        pass_input.clear()
        pass_input.send_keys(EVIDENCE_PASSWORD)
        pass_input.submit()
        time.sleep(1.0)
        if "/login" in driver.current_url or driver.current_url.rstrip("/") == base:
            raise RuntimeError(f"evidence login failed at {driver.current_url}")
        driver.execute_cdp_cmd(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1440, "height": 1000, "deviceScaleFactor": 1, "mobile": False},
        )
        seen: set[str] = set()
        for idx, (endpoint, route) in enumerate(candidates):
            if only and only not in route and only not in endpoint:
                continue
            if route in seen:
                continue
            seen.add(route)
            url = base + route
            status = "ok"
            error = ""
            try:
                driver.get(url)
                time.sleep(0.15)
            except TimeoutException:
                status = "timeout"
            except WebDriverException as exc:
                status = "error"
                error = str(exc)[:200]
            try:
                final_url = driver.current_url
                title = driver.title or ""
                height = int(
                    driver.execute_script(
                        "return Math.max(document.body ? document.body.scrollHeight : 0, document.documentElement ? document.documentElement.scrollHeight : 0, 1000)"
                    )
                    or 1000
                )
                height = max(600, min(int(max_height), height))
                driver.execute_cdp_cmd(
                    "Emulation.setDeviceMetricsOverride",
                    {"width": 1440, "height": height, "deviceScaleFactor": 1, "mobile": False},
                )
                body_text = str(
                    driver.execute_script(
                        "return (document.body && document.body.innerText) ? document.body.innerText : ''"
                    )
                    or ""
                )
                text_chars = len(body_text)
                png_b64 = driver.execute_cdp_cmd(
                    "Page.captureScreenshot",
                    {"format": "png", "captureBeyondViewport": True, "fromSurface": True},
                ).get("data", "")
                raw = base64.b64decode(png_b64)
                filename = f"{idx:03d}_{_slug(route)}.jpg"
                target = out_dir / filename
                saved_w = saved_h = 0
                if raw:
                    saved_w, saved_h = _save_bounded_png(raw, target)
                entry = {
                    "route": route,
                    "endpoint": endpoint,
                    "file": filename,
                    "final_url": final_url,
                    "title": title,
                    "text_chars": text_chars,
                    "text_head": body_text[:240],
                    "width": saved_w,
                    "height": saved_h,
                    "status": status,
                    "error": error,
                }
                if raw and height > 1000:
                    entry["captured_height"] = height
                entries.append(entry)
            except Exception as exc:  # noqa: BLE001 - keep capturing remaining routes
                entries.append(
                    {
                        "route": route,
                        "endpoint": endpoint,
                        "file": "",
                        "final_url": "",
                        "title": "",
                        "text_chars": 0,
                        "width": 0,
                        "height": 0,
                        "status": "error",
                        "error": str(exc)[:200],
                    }
                )
            finally:
                try:
                    driver.execute_cdp_cmd(
                        "Emulation.setDeviceMetricsOverride",
                        {"width": 1440, "height": 1000, "deviceScaleFactor": 1, "mobile": False},
                    )
                except Exception as exc:
                    _LOG.debug("viewport reset failed: %s", exc)
    finally:
        driver.quit()
    return entries


def write_gallery_doc(out_dir: Path, manifest: dict[str, Any], gallery_path: Path) -> None:
    """Write the linked full evidence gallery from one capture manifest."""
    lines = [
        "# Flask endpoint evidence gallery",
        "",
        "Generated by `scripts/capture_flask_evidence.py` using the isolated",
        f"`{manifest.get('evidence_user', EVIDENCE_USER)}` account; the real",
        "`users.json` is never modified. Reusable checks live in",
        "`tests/test_flask_evidence.py`.",
        "",
        f"- Captured: {manifest.get('generated_at', '')}",
        f"- Routes captured: {manifest.get('routes_captured', 0)}",
        f"- Routes skipped: {len(manifest.get('routes_skipped', []))}",
        "",
    ]
    skipped = manifest.get("routes_skipped") or []
    if skipped:
        lines += ["## Skipped routes", ""]
        for row in skipped:
            lines.append(f"- `{row.get('rule', '')}` — {row.get('reason', '')}")
        lines.append("")
    lines += ["## Captured endpoints", ""]
    for entry in manifest.get("entries", []):
        route = entry.get("route", "")
        filename = entry.get("file", "")
        lines += [f"### `{route}`", ""]
        lines.append(
            f"Endpoint `{entry.get('endpoint', '')}` · status `{entry.get('status', '')}` · "
            f"{entry.get('width', 0)}x{entry.get('height', 0)} · {entry.get('text_chars', 0)} text chars"
        )
        lines.append("")
        if filename:
            image_path = out_dir / filename
            rel = os.path.relpath(image_path, gallery_path.parent).replace(os.sep, "/")
            lines.append(f"![{route}]({rel})")
            lines.append("")
    gallery_path.parent.mkdir(parents=True, exist_ok=True)
    gallery_path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture Flask C2 endpoint screenshots")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--max-height", type=int, default=4000)
    parser.add_argument("--only", default="")
    parser.add_argument("--keep-workdir", action="store_true")
    args = parser.parse_args(argv)
    out_dir = Path(args.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="lazyown_evidence_"))
    old_cwd = os.getcwd()
    original_users = REPO_ROOT / "users.json"
    original_users_hash = _sha256(original_users)
    try:
        workdir, meta = _prepare_workspace(workdir)
        module = _load_monolith(workdir)
        module.lport = str(meta["port"])
        app = module.app
        from werkzeug.serving import make_server

        server = make_server("127.0.0.1", int(meta["port"]), app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        time.sleep(0.5)
        candidates, skipped = _route_candidates(app, workdir / "sessions")
        entries = _capture_routes(
            int(meta["port"]),
            candidates,
            out_dir,
            max(800, int(args.max_height)),
            str(args.only or ""),
        )
        server.shutdown()
        manifest = {
            "generated_at": datetime.now(UTC).isoformat(),
            "base_url": f"http://127.0.0.1:{meta['port']}",
            "evidence_user": EVIDENCE_USER,
            "routes_captured": len(entries),
            "routes_skipped": skipped,
            "entries": entries,
        }
        (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        gallery_path = REPO_ROOT / "docs" / "flask-endpoints-evidence.md"
        write_gallery_doc(out_dir, manifest, gallery_path)
        if _sha256(original_users) != original_users_hash:
            raise RuntimeError("users.json changed during capture; refusing to continue")
        print(f"captured {len(entries)} screenshots into {out_dir}")
        failed = [e for e in entries if e["status"] != "ok" or not e["file"]]
        if failed:
            print(f"warnings: {len(failed)} routes finished with timeout/error")
        return 0
    finally:
        os.chdir(old_cwd)
        if args.keep_workdir:
            print(f"workdir kept: {workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
