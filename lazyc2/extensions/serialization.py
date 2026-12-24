"""Pure serialization, HTML/JS escaping and payload redaction helpers.

Extracted from the ``lazyc2.py`` monolith so the C2 keeps one home for
conversion/redaction rules while the route module stays focused on HTTP
wiring. Every helper keeps its historical name and is re-exported by the
monolith for compatibility.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

import markdown

from lazyc2.security.html_sanitizer import sanitize_html as _sanitize_html_impl


def escape_js(s):
    return json.dumps(s)[1:-1]


def _sanitize_html(raw_html):
    """Sanitize HTML by stripping dangerous tags and event handlers."""
    return _sanitize_html_impl(raw_html)


def markdown_to_html(text):
    if text:
        text_with_br = text.replace("\n", "<br />")
        html_content = markdown.markdown(text_with_br, extensions=["extra"])
        return _sanitize_html(html_content)
    return escape_js("")


def to_serializable(obj):
    """Convert objects to serializable format."""
    if isinstance(obj, (list, dict, str, int, float, bool, type(None))):
        return obj
    return str(obj)


def _normalize_credential_keys(session_data):
    """Mirror legacy Spanish credential keys onto their English names."""
    if not isinstance(session_data, dict):
        return session_data
    credentials = session_data.get("credentials")
    if not isinstance(credentials, list):
        return session_data
    for credential in credentials:
        if not isinstance(credential, dict):
            continue
        if "password" not in credential and "contraseña" in credential:
            credential["password"] = credential["contraseña"]
        if "user" not in credential and "usuario" in credential:
            credential["user"] = credential["usuario"]
    return session_data


def make_serializable(data):
    """Recursively convert data to serializable format."""
    if isinstance(data, dict):
        return {k: make_serializable(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [make_serializable(item) for item in data]
    else:
        return to_serializable(data)


def _sanitize_csv_field(value: str, maxlen: int = 1000) -> str:
    """Prevent CSV injection by prefixing formula-starting values."""
    value = str(value)[:maxlen]
    if value and value[0] in ("=", "+", "-", "@", "\t", "\r", "\n"):
        value = "'" + value
    return value


def datetime_now_iso() -> str:
    """Return the current UTC timestamp as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def sanitize_json(data):
    """Remove sensitive keys from a JSON-like mapping recursively."""
    if isinstance(data, dict):
        keys_to_remove = [
            "c2_user",
            "c2_pass",
            "api_key",
            "telegram_token",
            "discord_token",
            "start_user",
            "start_pass",
            "rat_key",
            "email_from",
            "email_password",
            "email_username",
        ]
        for key in list(data.keys()):
            if key in keys_to_remove or "secret" in key.lower():
                del data[key]
            elif isinstance(data[key], (dict, list)):
                data[key] = sanitize_json(data[key])
        return data
    elif isinstance(data, list):
        return [sanitize_json(item) for item in data]
    return data


def add_dynamic_data(data):
    """Add dynamic fields and normalize booleans expected by Go implants."""
    data["timestamp"] = "now"
    bool_fields_for_go_implants = [
        "enable_c2_implant_debug",
        "enable_https",
        "enable_toasts",
        "enable_operator_presence",
        "enable_cloudflare",
    ]
    for field in bool_fields_for_go_implants:
        if field in data and isinstance(data[field], bool):
            data[field] = str(data[field])
    return data


def escape_js_string(value):
    """Escape special characters in a string for JavaScript."""
    if isinstance(value, str):
        value = re.sub(r'([\\"\'])', r"\\\1", value)
        value = re.sub(r"\n", r"\\n", value)
        value = re.sub(r"\r", r"\\r", value)
    return value


__all__ = [
    "_normalize_credential_keys",
    "_sanitize_csv_field",
    "_sanitize_html",
    "add_dynamic_data",
    "datetime_now_iso",
    "escape_js",
    "escape_js_string",
    "make_serializable",
    "markdown_to_html",
    "sanitize_json",
    "to_serializable",
]
