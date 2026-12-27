"""Operator administration for global assets, companies and ScopeSentry sync."""

from __future__ import annotations

from modules.loop.paths import load_json, save_json, store_path

VALID_ASSET_KINDS = ("root_domain", "subdomain", "ip", "cidr", "url", "service", "app", "endpoint", "cred", "fingerprint")


def _assets():
    """Return the shared asset graph."""
    from modules.lazy_loop import AssetGraph

    return AssetGraph()


def _asset_row(node) -> dict:
    """Serialize one asset node."""
    return {
        "asset_id": int(getattr(node, "asset_id", 0)),
        "kind": str(getattr(node, "kind", "")),
        "value": str(getattr(node, "value", "")),
        "parent_id": int(getattr(node, "parent_id", 0) or 0),
        "tested": bool(getattr(node, "tested", False)),
        "created": float(getattr(node, "created", 0.0) or 0.0),
        "meta": dict(getattr(node, "meta", {}) or {}),
    }


def list_assets(kind: str = "", query: str = "", dsl: str = "", limit: int = 500) -> dict:
    """Return filtered global assets, optionally through the asset DSL."""
    rows = [_asset_row(node) for node in _assets().list(kind)]
    if query:
        needle = str(query).lower()
        rows = [
            row
            for row in rows
            if needle in str(row.get("value", "")).lower() or needle in str(row.get("kind", "")).lower()
        ]
    if dsl:
        from modules.loop import asset_dsl

        try:
            rows = [dict(row) for row in asset_dsl.filter_rows(rows, str(dsl))]
        except asset_dsl.AssetQueryError as exc:
            raise ValueError(str(exc)) from exc
    limit = max(1, min(5000, int(limit or 500)))
    return {"assets": rows[:limit], "total": len(rows)}


def asset_counts() -> dict:
    """Return asset counts by kind and tested coverage."""
    rows = [_asset_row(node) for node in _assets().list()]
    by_kind: dict[str, dict] = {}
    for row in rows:
        bucket = by_kind.setdefault(row["kind"], {"kind": row["kind"], "total": 0, "tested": 0})
        bucket["total"] += 1
        bucket["tested"] += int(bool(row["tested"]))
    return {
        "total": len(rows),
        "tested": sum(1 for row in rows if row["tested"]),
        "kinds": sorted(by_kind.values(), key=lambda b: b["kind"]),
    }


def insert_assets(items: list, task_id: str = "") -> dict:
    """Insert one or many assets; returns created/existing/rejected counters."""
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or not items:
        raise ValueError("assets must be a non-empty list")
    if len(items) > 500:
        raise ValueError("at most 500 assets may be inserted per request")
    graph = _assets()
    summary = {"inserted": 0, "existing": 0, "rejected": 0, "assets": [], "errors": []}
    for raw in items:
        if not isinstance(raw, dict):
            summary["rejected"] += 1
            continue
        kind = str(raw.get("kind", "") or "").strip()
        value = str(raw.get("value", "") or "").strip()
        if not kind or not value:
            summary["rejected"] += 1
            summary["errors"].append("kind and value are required")
            continue
        key = graph.dedupe_key(kind, value, int(raw.get("parent_id", 0) or 0))
        exists = any(node.dedupe_key == key for node in graph.nodes.values())
        try:
            node = graph.insert(
                kind,
                value,
                parent_id=int(raw.get("parent_id", 0) or 0),
                meta=dict(raw.get("meta") or {}) if isinstance(raw.get("meta"), dict) else {},
                task_id=str(raw.get("task_id", task_id) or ""),
            )
        except (TypeError, ValueError) as exc:
            summary["rejected"] += 1
            summary["errors"].append(str(exc)[:160])
            continue
        summary["existing" if exists else "inserted"] += 1
        summary["assets"].append(_asset_row(node))
    return summary


def delete_assets(ids: list | None = None, kind: str = "", query: str = "") -> dict:
    """Delete assets by explicit ids or a kind/query filter (never unbounded)."""
    graph = _assets()
    targets: list[int] = []
    if ids:
        for raw in ids[:500]:
            try:
                target = int(raw)
            except (TypeError, ValueError):
                continue
            if graph.get(target) is not None:
                targets.append(target)
    elif kind or query:
        needle = str(query or "").lower()
        for node in graph.list(kind):
            if needle and needle not in str(node.value).lower():
                continue
            targets.append(int(node.asset_id))
        if len(targets) > 1000:
            raise ValueError("filter matches more than 1000 assets; narrow the filter")
        targets = targets[:1000]
    else:
        raise ValueError("ids or a kind/query filter is required")
    removed = 0
    for target in targets:
        if graph.delete(target):
            removed += 1
    return {"deleted": removed, "ids": targets}


def _company_store():
    """Return the CompanyScope store."""
    from modules.loop.stores import CompanyScope

    return CompanyScope()


def _company_rows() -> list[dict]:
    """Return companies decorated with matched asset counts."""
    graph = _assets()
    nodes = list(graph.nodes.values())
    rows = []
    for company in _company_store().list():
        scopes = list(company.get("scopes") or ([company.get("scope")] if company.get("scope") else []))
        matched = 0
        for node in nodes:
            lowered = str(node.value).lower()
            if any(str(scope).lower() in lowered for scope in scopes if str(scope).strip()):
                matched += 1
        rows.append({**company, "scopes": scopes, "asset_count": matched})
    return rows


def list_companies() -> list[dict]:
    """Return companies with asset counts."""
    return _company_rows()


def get_company(company_id: int) -> dict:
    """Return one company with asset count."""
    rows = _company_rows()
    item = next((row for row in rows if int(row.get("id", 0) or 0) == int(company_id)), None)
    if item is None:
        raise KeyError("company not found")
    return item


def create_company(body: dict) -> dict:
    """Create a company from name/scope/scopes."""
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    scopes = body.get("scopes") if isinstance(body.get("scopes"), list) else []
    scope = str(body.get("scope", "") or "")
    if scopes and not scope:
        scope = str(scopes[0])
    item = _company_store().add(str(body.get("name", "") or ""), scope)
    if len(scopes) > 1:
        item = _company_store().update(item["id"], {"scopes": scopes})
    return next(row for row in _company_rows() if int(row.get("id", 0)) == int(item["id"]))


def update_company(company_id: int, body: dict) -> dict:
    """Update one company."""
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    _company_store().update(int(company_id), body)
    return get_company(int(company_id))


def delete_company(company_id: int) -> bool:
    """Delete one company."""
    return _company_store().delete(int(company_id))


def add_company_scope(company_id: int, body: dict) -> dict:
    """Append a scope value (or list of values) to one company."""
    values = body.get("scopes") if isinstance(body.get("scopes"), list) else [body.get("scope", body.get("value", ""))]
    for value in values:
        if str(value or "").strip():
            _company_store().add_scope(int(company_id), str(value))
    return get_company(int(company_id))


def reattribute_companies() -> dict:
    """Return current scope→asset matches for every company."""
    rows = []
    for company in _company_rows():
        rows.append({"company_id": company["id"], "name": company["name"], "asset_count": company["asset_count"]})
    return {"companies": rows, "matched_assets": sum(row["asset_count"] for row in rows)}


def _sentry_settings_path():
    """Return the persisted ScopeSentry overlay path."""
    return store_path("scopesentry.json")


def get_sentry_datasource() -> dict:
    """Return stored ScopeSentry connection settings (API key masked)."""
    from core.config import load_payload

    payload = load_payload()
    overlay = load_json(_sentry_settings_path(), {})
    url = str(overlay.get("url", payload.get("scopesentry_url", "")) or "")
    key = str(overlay.get("api_key", payload.get("scopesentry_api_key", "")) or "")
    tool = str(overlay.get("tool", payload.get("scopesentry_tool", "")) or "list_assets_data")
    return {
        "exists": bool(url),
        "url": url,
        "api_key": "***" if key else "",
        "tool": tool,
        "configured": bool(url and key),
        "enabled": bool(overlay.get("enabled", True)),
    }


def save_sentry_datasource(body: dict) -> dict:
    """Persist ScopeSentry overlay settings (never echoes the API key)."""
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    overlay = load_json(_sentry_settings_path(), {})
    if "url" in body:
        url = str(body.get("url") or "").strip()
        if url:
            from modules import scopesentry_sync

            url = scopesentry_sync.validate_url(url)
        overlay["url"] = url
    if "api_key" in body or "apiKey" in body:
        key = str(body.get("api_key", body.get("apiKey", "")) or "").strip()
        if key and key != "***":
            overlay["api_key"] = key[:400]
    if "tool" in body:
        overlay["tool"] = str(body.get("tool") or "").strip()[:120]
    if "enabled" in body:
        overlay["enabled"] = bool(body.get("enabled"))
    save_json(_sentry_settings_path(), overlay)
    return get_sentry_datasource()


def sentry_config():
    """Build a Sentinel config from payload + overlay."""
    from core.config import load_payload
    from modules import scopesentry_sync

    payload = dict(load_payload())
    overlay = load_json(_sentry_settings_path(), {})
    if overlay.get("url"):
        payload["scopesentry_url"] = overlay["url"]
    if overlay.get("api_key"):
        payload["scopesentry_api_key"] = overlay["api_key"]
    if overlay.get("tool"):
        payload["scopesentry_tool"] = overlay["tool"]
    return scopesentry_sync.sentry_config(payload)


def scopesentry_status(probe: bool = False) -> dict:
    """Return ScopeSentry connection state; probe tools only when asked."""
    from modules import scopesentry_sync

    state = {"exists": False, "configured": False, "enabled": True, "reachable": False, "tools": []}
    source = get_sentry_datasource()
    state.update({"exists": source["exists"], "configured": source["configured"], "enabled": source["enabled"], "url": source["url"], "tool": source["tool"]})
    if not source["configured"]:
        return state
    try:
        config = sentry_config()
    except scopesentry_sync.ScopeSentryError:
        return state
    if probe:
        try:
            tools = scopesentry_sync.list_tools(config)
            state["tools"] = [str(tool.get("name", "")) for tool in tools if isinstance(tool, dict)]
            state["reachable"] = True
        except Exception:
            state["reachable"] = False
    return state


def scopesentry_projects(arguments: dict | None = None) -> dict:
    """Call ScopeSentry list_projects_data."""
    from modules import scopesentry_sync

    config = sentry_config()
    if not config.url:
        raise ValueError("scopesentry is not configured")
    try:
        answer = scopesentry_sync.call_tool(config, "list_projects_data", arguments or {})
    except scopesentry_sync.ScopeSentryError as exc:
        raise RuntimeError(str(exc)) from exc
    return {"projects": answer}


def scopesentry_tasks(arguments: dict | None = None) -> dict:
    """Call ScopeSentry list_tasks."""
    from modules import scopesentry_sync

    config = sentry_config()
    if not config.url:
        raise ValueError("scopesentry is not configured")
    try:
        answer = scopesentry_sync.call_tool(config, "list_tasks", arguments or {})
    except scopesentry_sync.ScopeSentryError as exc:
        raise RuntimeError(str(exc)) from exc
    return {"tasks": answer}


__all__ = [
    "VALID_ASSET_KINDS",
    "add_company_scope",
    "asset_counts",
    "create_company",
    "delete_assets",
    "delete_company",
    "get_company",
    "get_sentry_datasource",
    "insert_assets",
    "list_assets",
    "list_companies",
    "reattribute_companies",
    "save_sentry_datasource",
    "scopesentry_projects",
    "scopesentry_status",
    "scopesentry_tasks",
    "sentry_config",
    "update_company",
]
