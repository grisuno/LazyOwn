"""CVE intelligence fusion over the synced feeds.

One contract: given a CVE id (or a CWE, an ATT&CK technique, a product
version), answer from the local artefacts only - no network - by fusing
what every feed knows:

- exploitation evidence: KEV, EPSS, Exploit-DB, Metasploit, nuclei, PoC repos
- practice: Vulhub labs
- explanation: NVD CVSS/CWE, CWE consequences and mitigations, CAPEC
  attack patterns, ATT&CK techniques and mitigations (direct CTID
  mappings plus CAPEC taxonomy links)

Indexes are built once per artefact generation and cached, so repeated
queries in a loop stay cheap.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import Any

from core.cve_ids import normalize_cve
from modules.lazy_feeds import store

MAX_VERSION_MATCHES = 40

_LOCK = threading.Lock()
_CACHE: dict[str, tuple[tuple, Any]] = {}


def _stamp(name: str) -> tuple:
    """Return a change-detection stamp for one artefact."""
    try:
        stat = store.artifact_path(name).stat()
        return (int(stat.st_mtime), int(stat.st_size))
    except OSError:
        return (0, 0)


def _cached(key: str, stamp: tuple, builder: Callable[[], Any]) -> Any:
    """Return a cached value, rebuilding it when ``stamp`` changed."""
    with _LOCK:
        hit = _CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
    value = builder()
    with _LOCK:
        _CACHE[key] = (stamp, value)
    return value


def _by_cve(name: str) -> dict[str, list[dict[str, Any]]]:
    """Return ``CVE -> rows`` for one feed artefact (cached)."""

    def build() -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for row in store.load_rows(name):
            cve = normalize_cve(str(row.get("cve", "")))
            if cve:
                out.setdefault(cve, []).append(row)
        return out

    return _cached(f"by_cve:{name}", _stamp(name), build)


def _scalar(name: str, field: str = "cve") -> dict[str, dict[str, Any]]:
    """Return ``CVE -> row`` for a feed whose rows are unique per CVE."""

    def build() -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for row in store.load_rows(name):
            cve = normalize_cve(str(row.get(field, "")))
            if cve and cve not in out:
                out[cve] = row
        return out

    return _cached(f"scalar:{name}", _stamp(name), build)


def _nvd() -> dict[str, dict[str, Any]]:
    """Return the NVD CVE index (cached)."""
    return _scalar("nvd")


def _mitre() -> dict[str, dict[int, dict[str, Any]]]:
    """Return ``{"cwe": {id: row}, "capec": {id: row}}`` (cached)."""

    def build() -> dict[str, dict[int, dict[str, Any]]]:
        out: dict[str, dict[int, dict[str, Any]]] = {"cwe": {}, "capec": {}}
        for row in store.load_rows("mitre"):
            kind = str(row.get("kind", ""))
            try:
                identifier = int(str(row.get("id")))
            except (TypeError, ValueError):
                continue
            if kind in out:
                out[kind].setdefault(identifier, row)
        return out

    return _cached("mitre", _stamp("mitre"), build)


def _attack() -> dict[str, Any]:
    """Return ``{"techniques": {id: [rows]}, "cve": {cve: [T ids]}}`` (cached)."""

    def build() -> dict[str, Any]:
        techniques: dict[str, list[dict[str, Any]]] = {}
        cve_map: dict[str, list[str]] = {}
        for row in store.load_rows("attack"):
            if row.get("kind") == "technique":
                identifier = str(row.get("id", "")).strip().upper()
                if identifier:
                    techniques.setdefault(identifier, []).append(row)
            elif row.get("kind") == "kev_mapping":
                cve = normalize_cve(str(row.get("cve", "")))
                technique = str(row.get("technique", "")).strip().upper()
                if cve and technique:
                    bucket = cve_map.setdefault(cve, [])
                    if technique not in bucket:
                        bucket.append(technique)
        return {"techniques": techniques, "cve": cve_map}

    return _cached("attack", _stamp("attack"), build)


def _stock_ids_for(cve: str) -> list[str]:
    """Return stock spec ids bound to one CVE (cached per CVE)."""
    from modules.lazy_feeds import stock

    try:
        return stock.stock_ids_for_cve(cve)
    except Exception:
        return []


def _heat(cve: str, kev: bool, epss: float | None, exploit: bool, cvss: float) -> str:
    """Classify heat through the shared ladder (best effort)."""
    try:
        from modules.lazy_heat import classify_heat

        return classify_heat(kev=kev, epss=epss, exploit=exploit, cvss=cvss)
    except Exception:
        return "cold"


def cve_intel(cve_id: str) -> dict[str, Any]:
    """Fuse every local feed into one CVE intelligence record.

    Args:
        cve_id: CVE identifier.

    Returns:
        ``{"cve", "title", "kev", "epss", "nvd", "exploits", "stock_ids",
        "cwes", "cwe_details", "capec", "techniques", "labs", "heat"}``;
        ``{"cve": "", "error": ...}`` for an invalid id.
    """
    cve = normalize_cve(cve_id)
    if not cve:
        return {"cve": "", "error": f"invalid CVE id: {cve_id!r}"}
    kev = _scalar("kev").get(cve)
    epss = _scalar("epss").get(cve)
    nvd = _nvd().get(cve) or {}
    exploit_sources = {
        name: _by_cve(name).get(cve, [])
        for name in ("exploitdb", "metasploit", "nuclei", "pocgithub", "vulhub")
    }
    cwes = [str(item).upper() for item in nvd.get("cwes") or []]
    mitre = _mitre()
    cwe_details: list[dict[str, Any]] = []
    capec_ids: list[int] = []
    for cwe in cwes:
        try:
            number = int(cwe.split("-", 1)[1])
        except (IndexError, ValueError):
            continue
        row = mitre["cwe"].get(number)
        if row:
            cwe_details.append(row)
            capec_ids.extend(int(item) for item in row.get("capec") or [] if str(item).isdigit())
    capec_rows = [mitre["capec"][cid] for cid in dict.fromkeys(capec_ids) if cid in mitre["capec"]]
    attack = _attack()
    techniques: list[str] = list(attack["cve"].get(cve, []))
    for row in capec_rows:
        for technique in row.get("attack") or []:
            technique = str(technique).upper()
            if technique not in techniques:
                techniques.append(technique)
    cvss = float(nvd.get("cvss") or 0.0)
    has_exploit = any(bool(rows) for rows in exploit_sources.values())
    heat = _heat(cve, bool(kev), float(epss.get("epss") or 0.0) if epss else None, has_exploit, cvss)
    title = str(nvd.get("description") or "") or str((kev or {}).get("name", ""))
    return {
        "cve": cve,
        "title": title,
        "heat": heat,
        "kev": kev,
        "epss": epss,
        "nvd": nvd,
        "exploits": exploit_sources,
        "stock_ids": _stock_ids_for(cve),
        "cwes": cwes,
        "cwe_details": cwe_details,
        "capec": capec_rows,
        "techniques": techniques,
        "labs": exploit_sources.get("vulhub", []),
    }


def explain(cwe_id: str) -> dict[str, Any]:
    """Return the CWE explanation record with its CAPEC links.

    Args:
        cwe_id: ``CWE-89``, ``89`` or a keyword like ``sql injection``.

    Returns:
        ``{"cwe", "capec", "techniques", "commands"}``; empty when unknown.
    """
    raw = str(cwe_id or "").strip()
    number = 0
    if raw.upper().startswith("CWE-"):
        raw = raw[4:]
    try:
        number = int(raw)
    except ValueError:
        keyword = raw.lower()
        for cid, candidate in sorted(_mitre()["cwe"].items()):
            if keyword and keyword in str(candidate.get("name", "")).lower():
                number = cid
                break
    row = _mitre()["cwe"].get(number) if number else None
    if row is None:
        return {"cwe": None, "capec": [], "techniques": [], "commands": []}
    capec = [ _mitre()["capec"][cid] for cid in row.get("capec") or [] if int(cid) in _mitre()["capec"]]
    techniques: list[str] = []
    for pattern in capec:
        for technique in pattern.get("attack") or []:
            if technique not in techniques:
                techniques.append(technique)
    from modules.lazy_feeds.playbook import commands_for_cwes

    return {
        "cwe": row,
        "capec": capec,
        "techniques": techniques,
        "commands": commands_for_cwes([f"CWE-{number}"]),
    }


def technique(technique_id: str) -> dict[str, Any]:
    """Return one ATT&CK technique with mitigations and CAPEC links.

    Args:
        technique_id: ``T1190``, ``1190`` or a partial id.

    Returns:
        ``{"id", "rows", "mitigations", "capec"}``; empty when unknown.
    """
    token = str(technique_id or "").strip().upper()
    if token and not token.startswith("T"):
        token = f"T{token}"
    techniques = _attack()["techniques"]
    rows = techniques.get(token, [])
    if not rows and token:
        rows = [row for key, group in techniques.items() if key.startswith(token) for row in group]
    if not rows:
        return {"id": token, "rows": [], "mitigations": [], "capec": []}
    mitigations: list[dict[str, Any]] = []
    for row in rows:
        for mitigation in row.get("mitigations") or []:
            if mitigation not in mitigations:
                mitigations.append(mitigation)
    capec = [
        row
        for row in _mitre()["capec"].values()
        if any(str(item).upper() == token for item in row.get("attack") or [])
    ]
    return {"id": token, "rows": rows, "mitigations": mitigations, "capec": capec}


def lab(cve_id: str) -> dict[str, Any]:
    """Return the Vulhub practice lab(s) for one CVE.

    Args:
        cve_id: CVE identifier.

    Returns:
        ``{"cve", "labs", "commands"}`` with ready docker commands.
    """
    cve = normalize_cve(cve_id)
    rows = _by_cve("vulhub").get(cve, []) if cve else []
    commands: list[str] = []
    for row in rows:
        path = str(row.get("path", "") or "")
        if path:
            commands.append(
                "git clone --depth 1 https://github.com/vulhub/vulhub sessions/vulhub && "
                f"cd sessions/vulhub/{path} && docker compose up -d"
            )
    return {"cve": cve, "labs": rows, "commands": commands}


def _cpe_range(rng: Mapping[str, Any]) -> dict[str, str]:
    """Convert one NVD CPE match into a version-range dict.

    An exact CPE version becomes a one-version range; wildcard versions use
    the declared bounds. ``versionStartExcluding`` has no representation in
    the shared range contract and is treated as inclusive (the open bound is
    then only slightly wider, never narrower).
    """
    version = str(rng.get("version", "") or "")
    if version not in ("", "*", "-"):
        return {"type": "SEMVER", "introduced": version, "fixed": "", "lastAffected": version}
    return {
        "type": "SEMVER",
        "introduced": str(rng.get("start_including", "") or rng.get("start_excluding", "") or ""),
        "fixed": str(rng.get("end_excluding", "") or ""),
        "lastAffected": str(rng.get("end_including", "") or ""),
    }


def _osv_ranges(affected: Mapping[str, Any]) -> list[dict[str, str]]:
    """Convert stored OSV range rows into the shared range contract."""
    out: list[dict[str, str]] = []
    for rng in affected.get("ranges") or []:
        events = [event for event in rng.get("events") or [] if isinstance(event, dict)]
        introduced = ""
        fixed = ""
        last = ""
        for event in events:
            introduced = str(event.get("introduced", "") or introduced)
            if event.get("fixed"):
                fixed = str(event["fixed"])
            if event.get("last_affected"):
                last = str(event["last_affected"])
        out.append({"type": str(rng.get("type", "")), "introduced": introduced, "fixed": fixed, "lastAffected": last})
    return out


def _signals(cve: str) -> dict[str, Any]:
    """Return heat-graded exploitation signals for one CVE (local only).

    Args:
        cve: Normalized CVE id.

    Returns:
        ``{heat, cvss, kev, epss, exploit}``.
    """
    kev = _scalar("kev").get(cve)
    epss_row = _scalar("epss").get(cve)
    epss = float(epss_row.get("epss") or 0.0) if epss_row else None
    exploit = any(
        _by_cve(name).get(cve) for name in ("exploitdb", "metasploit", "nuclei", "pocgithub")
    )
    nvd = _nvd().get(cve) or {}
    cvss = float(nvd.get("cvss") or 0.0)
    return {
        "heat": _heat(cve, bool(kev), epss, exploit, cvss),
        "cvss": cvss,
        "kev": bool(kev),
        "epss": epss,
        "exploit": exploit,
    }


def versions(product: str, version: str = "") -> list[dict[str, Any]]:
    """Return vulnerabilities affecting one product version.

    Fuses NVD CPE ranges, OSV package ranges and KEV product matches, then
    grades each candidate with the shared heat ladder. Offline only: it
    reads the synced artefacts, never the network.

    Args:
        product: Product name (``php``, ``OpenSSH``).
        version: Concrete version (``8.1.2``); empty lists every known one.

    Returns:
        Rows ``{cve, source, heat, cvss, kev, epss, product, version}``
        sorted hottest first and capped at :data:`MAX_VERSION_MATCHES`.
    """
    from modules.lazy_heat import HEAT_RANK, parse_version, product_token, token_matches, version_in_range

    token = product_token(product)
    if not token:
        return []
    ver = parse_version(version, strict=True) if version else None
    rows: dict[str, dict[str, Any]] = {}

    def add(cve: str, source: str) -> None:
        cve = normalize_cve(cve)
        if not cve or cve in rows:
            return
        rows[cve] = {"cve": cve, "source": source, **{k: v for k, v in _signals(cve).items() if k != "exploit"}, "product": product, "version": version}

    for cve, row in _nvd().items():
        for entry in row.get("products") or []:
            if not token_matches(product_token(str(entry.get("product", ""))), token):
                continue
            if ver is None:
                add(cve, "nvd")
                continue
            if any(version_in_range(ver, _cpe_range(rng)) is True for rng in entry.get("ranges") or []):
                add(cve, "nvd")
                break
    for row in store.load_rows("osv"):
        for affected in row.get("affected") or []:
            if not token_matches(product_token(str(affected.get("package", ""))), token):
                continue
            if ver is None or any(version_in_range(ver, rng) is True for rng in _osv_ranges(affected)):
                for cve in row.get("cves") or []:
                    add(cve, "osv")
    for cve, row in _scalar("kev").items():
        kev_text = f"{row.get('vendor', '')} {row.get('product', '')}"
        if any(token_matches(product_token(word), token) for word in kev_text.split()):
            add(cve, "kev")
    ordered = sorted(rows.values(), key=lambda row: (-HEAT_RANK.get(str(row.get("heat")), 0), -float(row.get("cvss") or 0)))
    return ordered[:MAX_VERSION_MATCHES]


__all__ = ["MAX_VERSION_MATCHES", "cve_intel", "explain", "lab", "technique", "versions"]
