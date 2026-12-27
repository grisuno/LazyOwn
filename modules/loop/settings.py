"""Runtime operator settings shared by the loop console and its API.

Settings are persisted in the loop SQLite database, validated per key, and
secret values are write-only: reads only ever return presence flags. The
module is deliberately independent from the engine so tests and CLI tools can
inspect or update values without booting a loop run.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
import urllib.parse
import urllib.request
from typing import Any

from modules.loop import state_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS loop_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated REAL NOT NULL
);
"""

DEFAULTS: dict[str, Any] = {
    "output_language": "en",
    "traffic_capture": False,
    "agent_traffic_binding": False,
    "llm_record": False,
    "web_search_enabled": False,
    "web_search_backend": "duckduckgo",
    "web_search_proxy": "",
    "global_proxy": "",
    "python_interpreter": "",
    "workers": 3,
    "task_concurrency_enabled": False,
    "task_concurrency_limit": 5,
    "llm_pool_enabled": False,
    "llm_pool_bind_fallback": False,
    "constraints_inject_planner": True,
    "constraints_inject_worker": True,
    "noa_compaction": False,
    "notify_enabled": True,
    "notify_public_base_url": "",
    "notify_digest_interval_min": 30,
}
SECRET_KEYS = ("brave_search_api_key", "tavily_search_api_key")
BOOL_KEYS = frozenset(
    {
        "traffic_capture",
        "agent_traffic_binding",
        "llm_record",
        "web_search_enabled",
        "task_concurrency_enabled",
        "llm_pool_enabled",
        "llm_pool_bind_fallback",
        "constraints_inject_planner",
        "constraints_inject_worker",
        "noa_compaction",
        "notify_enabled",
    }
)
KNOWN_KEYS = frozenset(DEFAULTS) | frozenset(SECRET_KEYS)
WEB_SEARCH_BACKENDS = frozenset({"", "brave", "tavily", "duckduckgo", "deepseek", "google", "searxng"})
_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h", "socks4"})


def _conn():
    return state_db.ensure_schema(SCHEMA, "loop_settings")


def _stored() -> dict[str, str]:
    try:
        rows = _conn().execute("SELECT key, value FROM loop_settings").fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}
    except Exception:
        return {}


def get_value(key: str, default: Any = None) -> Any:
    """Return one typed setting value, falling back to defaults."""
    name = str(key or "")
    if name not in KNOWN_KEYS:
        raise KeyError(f"unknown setting: {name}")
    fallback = DEFAULTS.get(name, default)
    raw = _stored().get(name)
    if raw is None:
        return fallback
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _bool(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _validate_proxy(key: str, value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    parts = urllib.parse.urlsplit(text)
    if parts.scheme.lower() not in _PROXY_SCHEMES or (not parts.hostname and parts.scheme.lower() in {"http", "https"}):
        raise ValueError(f"{key} must be an http/https/socks proxy URL")
    return text[:500]


def _normalize(key: str, value: Any) -> Any:
    if key in SECRET_KEYS:
        return str(value or "")[:500]
    if key in BOOL_KEYS:
        return bool(value)
    if key == "output_language":
        from modules.loop import output_language

        code = str(value or "").strip().lower()
        if code not in output_language.LANGUAGES:
            raise ValueError(f"output_language must be one of {sorted(output_language.LANGUAGES)}")
        return code
    if key == "workers":
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError("workers must be an integer") from None
        if not 1 <= number <= 64:
            raise ValueError("workers must be between 1 and 64")
        return number
    if key == "task_concurrency_limit":
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError("task_concurrency_limit must be an integer") from None
        if not 1 <= number <= 100:
            raise ValueError("task_concurrency_limit must be between 1 and 100")
        return number
    if key == "notify_digest_interval_min":
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError("notify_digest_interval_min must be an integer") from None
        if not 1 <= number <= 24 * 60:
            raise ValueError("notify_digest_interval_min must be between 1 and 1440")
        return number
    if key == "web_search_backend":
        backend = str(value or "").strip().lower()
        if backend not in WEB_SEARCH_BACKENDS:
            raise ValueError(f"web_search_backend must be one of {sorted(WEB_SEARCH_BACKENDS)}")
        return backend
    if key in {"web_search_proxy", "global_proxy"}:
        return _validate_proxy(key, value)
    if key == "python_interpreter":
        text = str(value or "").strip()
        if len(text) > 500 or any(ord(ch) < 32 for ch in text):
            raise ValueError("python_interpreter path is invalid")
        return text
    if key == "notify_public_base_url":
        text = str(value or "").strip().rstrip("/")
        if text and not (text.startswith("http://") or text.startswith("https://")):
            raise ValueError("notify_public_base_url must start with http:// or https://")
        return text[:500]
    text = str(value or "")
    if len(text) > 4000:
        raise ValueError(f"{key} is too long")
    return text


def payload() -> dict[str, Any]:
    """Return public settings payload with secret presence flags only."""
    stored = _stored()
    values = dict(DEFAULTS)
    for key in KNOWN_KEYS:
        if key in stored:
            try:
                values[key] = json.loads(stored[key])
            except ValueError:
                values[key] = stored[key]
    try:
        from modules import notification_hub

        notify = notification_hub.set_settings({})
        values["notify_enabled"] = bool(notify.get("enabled", True))
        values.setdefault("notify_digest_interval_min", int(round(float(notify.get("digest_minutes", 30) or 30))))
    except Exception:
        pass
    public = {key: values.get(key, DEFAULTS.get(key)) for key in DEFAULTS}
    public["brave_key_set"] = bool(str(stored.get("brave_search_api_key", "") or ""))
    public["tavily_key_set"] = bool(str(stored.get("tavily_search_api_key", "") or ""))
    return public


def save_patch(data: dict[str, Any]) -> dict[str, Any]:
    """Validate and persist a partial settings update, returning public payload."""
    if not isinstance(data, dict):
        raise ValueError("settings body must be an object")
    updates: dict[str, Any] = {}
    for key, value in data.items():
        if key not in KNOWN_KEYS:
            raise ValueError(f"unknown setting: {key}")
        updates[key] = _normalize(key, value)
    now = time.time()
    conn = _conn()
    for key, value in updates.items():
        conn.execute(
            "INSERT INTO loop_settings(key, value, updated) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
            (key, json.dumps(value, ensure_ascii=False), now),
        )
    conn.commit()
    if "notify_enabled" in updates or "notify_digest_interval_min" in updates:
        try:
            from modules import notification_hub

            patch: dict[str, Any] = {}
            if "notify_enabled" in updates:
                patch["enabled"] = updates["notify_enabled"]
            if "notify_digest_interval_min" in updates:
                patch["digest_minutes"] = updates["notify_digest_interval_min"]
            if patch:
                notification_hub.set_settings(patch)
        except Exception:
            pass
    return payload()


def detect_python() -> str:
    """Detect and persist an available Python interpreter path."""
    found = shutil.which("python3") or shutil.which("python") or sys.executable or ""
    if not found:
        raise ValueError("python interpreter not found")
    save_patch({"python_interpreter": found})
    return found


def _proxy_opener(proxy: str):
    if not proxy:
        return urllib.request.build_opener()
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))


def test_web_search(
    *,
    backend: str = "",
    proxy: str = "",
    brave_key: str = "",
    tavily_key: str = "",
) -> dict[str, Any]:
    """Run a bounded live search probe against the configured backend."""
    stored = _stored()
    current = payload()
    chosen = str(backend or current.get("web_search_backend") or "duckduckgo").strip().lower()
    if chosen not in WEB_SEARCH_BACKENDS or not chosen:
        return {"ok": False, "backend": chosen, "error": "unknown backend"}
    proxy_value = str(proxy if proxy is not None else "").strip()
    brave = str(brave_key or "").strip()
    if not brave:
        raw = stored.get("brave_search_api_key")
        try:
            brave = str(json.loads(raw)) if raw else ""
        except ValueError:
            brave = str(raw or "")
    tavily = str(tavily_key or "").strip()
    if not tavily:
        raw = stored.get("tavily_search_api_key")
        try:
            tavily = str(json.loads(raw)) if raw else ""
        except ValueError:
            tavily = str(raw or "")
    query = urllib.parse.quote("test")
    try:
        if chosen == "brave":
            if not brave:
                return {"ok": False, "backend": chosen, "error": "brave_search_api_key is not configured"}
            target = f"https://api.search.brave.com/res/v1/web/search?q={query}"
            request_obj = urllib.request.Request(target, headers={"Accept": "application/json", "X-Subscription-Token": brave})
            response = _proxy_opener(proxy_value).open(request_obj, timeout=15)
            raw_body = response.read(20000).decode("utf-8", errors="replace")
            count = len(json.loads(raw_body).get("web", {}).get("results", [])) if raw_body else 0
        elif chosen == "tavily":
            if not tavily:
                return {"ok": False, "backend": chosen, "error": "tavily_search_api_key is not configured"}
            body = json.dumps({"api_key": tavily, "query": "test", "max_results": 1}).encode()
            request_obj = urllib.request.Request(
                "https://api.tavily.com/search",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            response = _proxy_opener(proxy_value).open(request_obj, timeout=15)
            raw_body = response.read(20000).decode("utf-8", errors="replace")
            count = len(json.loads(raw_body).get("results", [])) if raw_body else 0
        else:
            target = f"https://duckduckgo.com/html/?q={query}"
            request_obj = urllib.request.Request(target, headers={"User-Agent": "LazyOwn/1.0"})
            response = _proxy_opener(proxy_value).open(request_obj, timeout=15)
            raw_body = response.read(20000).decode("utf-8", errors="replace")
            count = 1 if raw_body else 0
        return {"ok": True, "backend": chosen, "count": count, "error": ""}
    except Exception as exc:
        return {"ok": False, "backend": chosen, "error": str(exc)[:300]}


__all__ = [
    "BOOL_KEYS",
    "DEFAULTS",
    "KNOWN_KEYS",
    "SECRET_KEYS",
    "WEB_SEARCH_BACKENDS",
    "detect_python",
    "get_value",
    "payload",
    "save_patch",
    "test_web_search",
]
