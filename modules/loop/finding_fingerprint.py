"""Deterministic finding fingerprints from class, asset and endpoint axes.

Ported from the ARTEX idea (LazyOwn-native): a fingerprint exists only when
three axes resolve unambiguously — normalized vulnerability class, canonical
asset IDs or URL host, and normalized endpoint path/parameter names — so
different assets or endpoints never collapse into one duplicate while the same
defect on the same surface dedupes deterministically.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl, urlparse

_URL_RE = re.compile(r"(?i)\bhttps?://[^\s\"'<>\])]+")
_METHOD_PATH_RE = re.compile(r"(?i)\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/[^\s\"'<>\])]+)")
_BARE_PATH_RE = re.compile(r"(?:^|[\s(\[\"'])(/[a-zA-Z0-9._~/%{}:-]+(?:\?[a-zA-Z0-9._~=&%-]+)?)")
_PARAM_RE = re.compile(r"(?i)\b(?:param(?:eter)?|field|query\s+param(?:eter)?)\s*(?:=|:|\s+)\s*[\"'`]?([a-zA-Z_][a-zA-Z0-9_.-]{0,63})")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def normalize_class(value: str) -> str:
    """Normalize a vulnerability class/CWE token."""
    text = _NON_ALNUM_RE.sub("_", str(value or "").strip().lower()).strip("_")
    return text[:80]


def _asset_key(asset_ids: Iterable[Any], corpus: str) -> str:
    ids: list[int] = []
    for raw in asset_ids or []:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in ids:
            ids.append(value)
    if ids:
        return "ids:" + ",".join(str(value) for value in sorted(ids))
    for raw in _URL_RE.findall(corpus)[:4]:
        try:
            host = (urlparse(raw.rstrip(".,;:!?)")).hostname or "").strip().lower()
        except Exception:
            host = ""
        if host:
            return f"host:{host}"
    return ""


def _normalize_path(path: str) -> str:
    text = str(path or "").strip().lower()
    if not text or text == "/":
        return ""
    while "//" in text:
        text = text.replace("//", "/")
    return text.rstrip("/")


def _split_path(raw: str) -> tuple[str, list[str]]:
    raw = str(raw or "").strip().rstrip(".,;:!?)")
    path, _, query = raw.partition("?")
    params = sorted({key.lower() for key, _ in parse_qsl(query, keep_blank_values=True) if key})
    return _normalize_path(path), params


def _endpoint_key(corpus: str) -> str:
    path = ""
    params: list[str] = []
    for raw in _URL_RE.findall(corpus)[:4]:
        try:
            parsed = urlparse(raw.rstrip(".,;:!?)"))
        except Exception:
            continue
        candidate = _normalize_path(parsed.path)
        if candidate:
            path = candidate
            params = sorted({key.lower() for key, _ in parse_qsl(parsed.query, keep_blank_values=True) if key})
            break
    if not path:
        match = _METHOD_PATH_RE.search(corpus)
        if match:
            path, params = _split_path(match.group(1))
    if not path:
        for match in _BARE_PATH_RE.finditer(corpus):
            candidate, query_params = _split_path(match.group(1))
            if candidate:
                path = candidate
                params = query_params
                break
    for match in _PARAM_RE.finditer(corpus):
        name = match.group(1).strip().lower()
        if name and name not in params:
            params.append(name)
    params = sorted(set(params))
    if not path and not params:
        return ""
    if not params:
        return f"path:{path}"
    return f"path:{path}|params:{','.join(params)}"


def finding_fingerprint(
    vulnclass: str,
    text: str = "",
    *,
    asset_ids: Iterable[Any] = (),
    name: str = "",
    summary: str = "",
    evidence: str = "",
) -> str:
    """Return a deterministic ``fp:<hex>`` fingerprint or empty string.

    Args:
        vulnclass: Declared vulnerability class or CWE.
        text: Free text corpus used when name/summary/evidence are empty.
        asset_ids: Canonical asset ids bound to the finding.
        name: Finding title.
        summary: Finding summary.
        evidence: Captured evidence/PoC text.

    Returns:
        Fingerprint string, or empty string when an axis is ambiguous.
    """
    cls = normalize_class(vulnclass)
    if not cls:
        return ""
    corpus = "\n".join(part for part in (name, summary, evidence, text) if str(part or "").strip())
    asset = _asset_key(asset_ids, corpus)
    if not asset:
        return ""
    endpoint = _endpoint_key(corpus)
    if not endpoint:
        return ""
    digest = hashlib.sha256(f"{cls}\x00{asset}\x00{endpoint}".encode("utf-8", "replace")).hexdigest()[:32]
    return f"fp:{digest}"


def node_fingerprint(node: Any) -> str:
    """Return the stored or recomputed fingerprint for one finding node."""
    meta = getattr(node, "meta", {}) or {}
    stored = str(meta.get("fingerprint", "") or "").strip()
    if stored:
        return stored
    return finding_fingerprint(
        str(meta.get("vulnclass", "") or ""),
        str(getattr(node, "text", "") or ""),
        asset_ids=meta.get("asset_ids", []) or [],
        name=str(meta.get("name", "") or ""),
        summary=str(meta.get("summary", "") or ""),
        evidence=str(meta.get("evidence", "") or meta.get("poc", "") or ""),
    )


__all__ = ["finding_fingerprint", "node_fingerprint", "normalize_class"]
