"""Reusable deployment evidence checks for the Flask C2 surface.

Inspects the committed screenshot set produced by
``scripts/capture_flask_evidence.py`` so a deployment regression (blank
pages, broken auth redirects, server errors or missing screenshots) is
detected by simply running pytest.
"""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageStat

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "docs" / "evidence" / "flask" / "manifest.json"
GALLERY = ROOT / "docs" / "flask-endpoints-evidence.md"
README = ROOT / "README.md"
HERO_FILES = (
    ROOT / "docs" / "images" / "readme" / "lazyown-logo.png",
    ROOT / "docs" / "images" / "readme" / "animegirl-red.png",
)
CORE_ROUTES = {"/", "/beacons", "/profile", "/loop", "/campaign", "/addons", "/tools", "/tasks", "/mitre"}


def _manifest() -> dict:
    assert MANIFEST.is_file(), f"missing evidence manifest: {MANIFEST}"
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _check_png(path: Path, *, min_width: int = 640, min_height: int = 300) -> None:
    assert path.is_file(), f"missing image: {path}"
    assert path.stat().st_size >= 1200, f"image too small: {path} ({path.stat().st_size} bytes)"
    with Image.open(path) as image:
        assert image.format in ("PNG", "JPEG"), f"not a supported image: {path}"
        width, height = image.size
        assert width >= min_width, f"{path} too narrow: {width}x{height}"
        assert height >= min_height, f"{path} too short: {width}x{height}"
        gray = image.convert("RGB").convert("L")
        stats = ImageStat.Stat(gray)
        assert stats.stddev[0] > 0.5, f"blank/flat screenshot: {path}"
        sample = image.convert("RGB").resize((160, 100))
        colors = sample.getcolors(maxcolors=160 * 100) or []
        assert len(colors) >= 4, f"almost monochrome screenshot: {path}"


def test_manifest_and_core_routes_are_covered():
    data = _manifest()
    entries = data.get("entries") or []
    assert entries, "no endpoint screenshots captured"
    routes = {str(entry.get("route", "")) for entry in entries}
    missing = CORE_ROUTES - routes
    assert not missing, f"core Flask routes missing from evidence: {sorted(missing)}"
    assert data.get("evidence_user") and data.get("evidence_user") != "admin"


def test_all_endpoint_screenshots_are_healthy():
    data = _manifest()
    entries = data.get("entries") or []
    assert entries
    seen_files: set[str] = set()
    anomalies: list[str] = []
    for entry in entries:
        route = str(entry.get("route", ""))
        filename = str(entry.get("file", ""))
        status = str(entry.get("status", ""))
        if status != "ok":
            anomalies.append(f"{route}: capture status={status} error={entry.get('error', '')}")
            continue
        if not filename:
            anomalies.append(f"{route}: no screenshot file")
            continue
        path = MANIFEST.parent / filename
        try:
            _check_png(path)
        except AssertionError as exc:
            anomalies.append(f"{route}: {exc}")
            continue
        seen_files.add(filename)
        head = str(entry.get("text_head", "")).lower()
        if "internal server error" in head or "traceback (most recent call last)" in head:
            anomalies.append(f"{route}: server error rendered in screenshot")
        final = str(entry.get("final_url", ""))
        if route not in ("/login", "/register", "/mfa/verify") and ("/login" in final or final.rstrip("/").endswith(("/register",))):
            anomalies.append(f"{route}: redirected to login ({final})")
        if str(entry.get("endpoint", "")).startswith("beacon_creator.") and route == "/beacons":
            if int(entry.get("text_chars", 0)) < 100:
                anomalies.append(f"{route}: beacon creator page rendered without content")
    assert not anomalies, "Flask evidence anomalies:\n" + "\n".join(anomalies)
    assert seen_files == {str(entry.get("file", "")) for entry in entries}


def test_gallery_links_every_screenshot_and_readme_links_gallery():
    data = _manifest()
    assert GALLERY.is_file(), f"missing gallery document: {GALLERY}"
    gallery = GALLERY.read_text(encoding="utf-8")
    for entry in data.get("entries") or []:
        filename = str(entry.get("file", ""))
        if filename and entry.get("status") == "ok":
            assert filename in gallery, f"{filename} missing from {GALLERY.name}"
    readme = README.read_text(encoding="utf-8")
    assert "docs/flask-endpoints-evidence.md" in readme
    assert "docs/images/readme/lazyown-logo.png" in readme
    assert "docs/images/readme/animegirl-red.png" in readme
    for hero in HERO_FILES:
        _check_png(hero, min_width=600, min_height=600)


def test_original_users_json_is_not_used_for_evidence_account():
    data = _manifest()
    assert data.get("evidence_user") == "evidence_observer"
