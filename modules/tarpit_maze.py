"""Tarpit maze: an endless intranet that burns scanner time and tokens.

Capa 3 of the deception doctrine: once a crawler (human or autonomous
agent) enters the maze root it walks deterministic, plausible-looking
intranet pages where every page links to ``links_per_page`` further
pages forever. Every response is intentionally slow (page delay) and
consumes the agent's context window with filler content, raising the
cost of the campaign while the deception-alert backbone reports the
crawl as a possible live intrusion.

Pages are pure hash-derived content: no real machine data ever leaks
and the maze is infinite yet stable (same path = same page).
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from core.masquerade_profiles import render_raw_response, resolve_profile

MAZE_ROOT = "/intranet"
_PORTAL_PATH = "/"

_FILLER_SENTENCES = (
    "The quarterly maintenance window has been moved to the second Tuesday of the month.",
    "Access requests must be approved by the asset owner listed in the registry.",
    "This page is part of the internal documentation portal and requires no action.",
    "Backup verification reports are archived under the compliance workspace.",
    "For escalations contact the service desk through the internal ticketing system.",
    "Endpoints listed here were validated during the last infrastructure sweep.",
    "Do not share direct links outside the corporate network boundary.",
    "The change advisory board reviews deployment items every Friday.",
)

_PAGE_TITLES = (
    "Internal Documentation",
    "Asset Registry",
    "Deployment Queue",
    "Backup Reports",
    "Compliance Workspace",
    "Service Catalogue",
    "Maintenance Notices",
    "Ticketing Overview",
)

_BODY_CAP_BYTES = 262144


def _digest(text: str) -> str:
    """Return a stable digest of ``text``."""
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def is_maze_path(path: str) -> bool:
    """Return whether a path belongs to the maze (or its entry point).

    Args:
        path: Request path without query string.

    Returns:
        True for the portal root (the trap entry) and every path under
        :data:`MAZE_ROOT`.
    """
    if path == _PORTAL_PATH:
        return True
    return path == MAZE_ROOT or path.startswith(MAZE_ROOT + "/")


def child_paths(path: str, links_per_page: int) -> list[str]:
    """Return the deterministic child paths of one maze page.

    Args:
        path: Current maze path.
        links_per_page: Number of child links per page (>= 1).

    Returns:
        Paths under :data:`MAZE_ROOT`, each deeper in the tree.
    """
    count = max(1, min(64, int(links_per_page)))
    digest = _digest(path)
    children: list[str] = []
    for index in range(count):
        chunk = digest[index * 4 : index * 4 + 4] or digest[:4]
        children.append(f"{path.rstrip('/')}/{chunk}")
    return children


def page_html(path: str, links_per_page: int) -> str:
    """Render one maze page body.

    Args:
        path: Maze path (the portal root renders the entry page).
        links_per_page: Child link count.

    Returns:
        The HTML body of the page.
    """
    digest = _digest(path)
    if path == _PORTAL_PATH:
        title = "Corporate Intranet"
        intro = (
            "Welcome to the internal portal. Use the navigation below to reach "
            "the documentation workspace."
        )
        children = [f"{MAZE_ROOT}/{digest[:8]}"]
    else:
        title = _PAGE_TITLES[int(digest[0], 16) % len(_PAGE_TITLES)]
        intro = _FILLER_SENTENCES[int(digest[1], 16) % len(_FILLER_SENTENCES)]
        children = child_paths(path, links_per_page)
    links = "".join(f'<li><a href="{child}">{child.split("/")[-1]} workspace</a></li>' for child in children)
    filler = " ".join(
        _FILLER_SENTENCES[(int(digest[i], 16) + i) % len(_FILLER_SENTENCES)] for i in range(3, 9)
    )
    return (
        "<!doctype html><html><head><title>"
        f"{title} - Corp Intranet</title>"
        "<style>body{font-family:sans-serif;margin:2em;} li{margin:.4em 0;}</style>"
        f"</head><body><h1>{title}</h1><p>{intro}</p>"
        f"<p>{filler}</p><ul>{links}</ul>"
        f"<hr /><p>Workspace reference {digest[:10]}</p></body></html>"
    )


def maze_response(
    request_head: bytes,
    profile_name: str = "",
    links_per_page: int = 8,
    page_delay_ms: int = 0,
) -> bytes | None:
    """Render a maze response for an HTTP request head.

    Args:
        request_head: Raw request head bytes.
        profile_name: Masquerade profile presentation.
        links_per_page: Child links per page.
        page_delay_ms: Artificial delay applied before returning (the
            tarpit itself; bounded to 60s).

    Returns:
        The raw response bytes, or ``None`` when the request is not an
        HTTP GET/HEAD for a maze path (caller falls back).
    """
    first_line = request_head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
    parts = first_line.split(" ")
    if len(parts) < 2 or parts[0].upper() not in ("GET", "HEAD"):
        return None
    path = parts[1].split("?", 1)[0].split("#", 1)[0]
    if not is_maze_path(path):
        return None
    if page_delay_ms > 0:
        time.sleep(min(60_000, page_delay_ms) / 1000.0)
    body = page_html(path, links_per_page)[:_BODY_CAP_BYTES]
    profile = resolve_profile(profile_name)
    return render_raw_response(profile, 200, extra_headers=[("Content-Type", "text/html")], body=body)


def maze_config(config: dict[str, Any]) -> tuple[int, int]:
    """Return (links_per_page, page_delay_ms) from the proxy config.

    Args:
        config: Resolved ``masquerade.proxy`` mapping.

    Returns:
        The bounded maze knobs.
    """
    sub = config.get("tarpit_maze") or {}
    try:
        links = max(1, min(64, int(sub.get("links_per_page", 8) or 8)))
    except (TypeError, ValueError):
        links = 8
    try:
        delay = max(0, min(60_000, int(sub.get("page_delay_ms", 0) or 0)))
    except (TypeError, ValueError):
        delay = 0
    return links, delay
