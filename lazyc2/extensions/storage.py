"""JSON-file storage helpers for the C2 web interface.

Single home for the session-file contract used by the monolith and the
blueprints: tasks, CVEs, notes, events, notifications, banners and
dynamic routes. Every write is atomic (temp file plus ``os.replace``)
so a crashed request never leaves a half-written JSON document.
"""

from __future__ import annotations

import json
import logging
import os
import stat

SESSION_DIR = "sessions"
EVENT_CONFIG_PATH = "event_config.json"


def configure(sessions_dir: str = "sessions") -> None:
    """Set the session directory path.

    Args:
        sessions_dir: Path to the session storage directory.
    """
    global SESSION_DIR  # noqa: PLW0603
    SESSION_DIR = sessions_dir


def _session_path(name: str) -> str:
    """Return the absolute path of one session artefact.

    Args:
        name: Basename inside the session directory.

    Returns:
        Joined path.
    """
    return os.path.join(SESSION_DIR, name)


def _atomic_write(path: str, text: str) -> None:
    """Write ``text`` to ``path`` atomically.

    Args:
        path: Destination file.
        text: Full document contents.

    Raises:
        OSError: When the directory or the file cannot be written.
    """
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


def _write_json(path: str, payload: object, mode: int | None = None) -> None:
    """Serialize ``payload`` as indented JSON with an atomic write.

    Args:
        path: Destination file.
        payload: JSON-serializable value.
        mode: Optional permission bits applied after the write.
    """
    _atomic_write(path, json.dumps(payload, indent=4))
    if mode is not None:
        os.chmod(path, mode)


def _read_json(path: str, default: object) -> object:
    """Read one JSON document, creating it with ``default`` when missing.

    Args:
        path: Source file.
        default: Value written when the file does not exist.

    Returns:
        The parsed document.

    Raises:
        json.JSONDecodeError: When the file exists but is not valid JSON.
    """
    if not os.path.exists(path):
        _write_json(path, default)
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def load_tasks() -> list[dict]:
    """Load tasks from ``sessions/tasks.json``.

    Returns:
        A list of task dicts.
    """
    return _read_json(_session_path("tasks.json"), [])


def save_tasks(tasks: list[dict]) -> None:
    """Persist tasks to ``sessions/tasks.json``.

    Args:
        tasks: List of task dicts.
    """
    _write_json(_session_path("tasks.json"), tasks)


def load_cves() -> list[dict]:
    """Load CVEs from ``sessions/cves.json``.

    Returns:
        A list of CVE dicts.
    """
    return _read_json(_session_path("cves.json"), [])


def save_cves(cves: list[dict]) -> None:
    """Persist CVEs to ``sessions/cves.json``.

    Args:
        cves: List of CVE dicts.
    """
    _write_json(_session_path("cves.json"), cves)


def load_note() -> dict:
    """Load the operator note from ``sessions/notes.txt``.

    Returns:
        A dict with a single ``content`` key.
    """
    path = _session_path("notes.txt")
    if not os.path.exists(path):
        _atomic_write(path, json.dumps({"content": ""}))
    with open(path, encoding="utf-8") as handle:
        raw = handle.read().strip()
    if not raw:
        return {"content": ""}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"content": ""}


def save_note(content: str) -> None:
    """Persist the operator note to ``sessions/notes.txt``.

    Args:
        content: Note body string.
    """
    _atomic_write(_session_path("notes.txt"), json.dumps({"content": content}))


def load_event_config() -> dict:
    """Load event configuration from ``event_config.json``.

    Returns:
        A dict with an ``events`` list, or an empty config.
    """
    try:
        with open(EVENT_CONFIG_PATH, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {"events": []}


def save_event_config(config: dict) -> None:
    """Persist event configuration to ``event_config.json``.

    Args:
        config: Event configuration dict, usually with an ``events`` list.
    """
    _write_json(EVENT_CONFIG_PATH, config)


def load_notifications() -> list[dict]:
    """Load notifications from ``sessions/notifications.json``.

    A corrupted store is reset to a single explanatory entry instead of
    breaking every caller, matching the legacy monolith behaviour.

    Returns:
        A list of notification dicts.
    """
    path = _session_path("notifications.json")
    if not os.path.exists(path):
        _write_json(path, [])
    try:
        with open(path, encoding="utf-8") as handle:
            notifications = json.load(handle)
    except (OSError, json.JSONDecodeError):
        notifications = [{"html": "Notification store reset due to corruption"}]
    if not isinstance(notifications, list):
        notifications = [{"html": "Notification store reset - expected list"}]
    return notifications


def save_notifications(notifications: list[dict]) -> None:
    """Persist notifications to ``sessions/notifications.json``.

    Args:
        notifications: List of notification dicts.
    """
    _write_json(_session_path("notifications.json"), notifications)


def load_banners() -> list | None:
    """Load banners from ``sessions/banners.json``.

    Returns:
        A list of banner dicts, or ``None`` when the file is absent.
    """
    path = _session_path("banners.json")
    try:
        with open(path, encoding="utf-8") as handle:
            config_banner = json.load(handle)
    except FileNotFoundError:
        return None
    except json.JSONDecodeError:
        logging.warning("Invalid JSON in %s", path)
        return None
    if isinstance(config_banner, dict) and "banners" in config_banner:
        return config_banner.get("banners", [])
    if isinstance(config_banner, list):
        return config_banner
    return None


def load_routes() -> dict:
    """Load dynamic routes from ``sessions/routes_to_templates.json``.

    Returns:
        A dict mapping route paths to template names.
    """
    path = _session_path("routes_to_templates.json")
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        logging.error("Failed to load routes: %s", exc)
        return {}


def save_routes(routes: dict) -> None:
    """Persist dynamic routes atomically with owner-only permissions.

    Args:
        routes: Dict mapping route paths to template names.

    Raises:
        OSError: When the routes file cannot be written, so callers never
            report success for an unpersisted route.
    """
    try:
        _write_json(
            _session_path("routes_to_templates.json"),
            routes,
            mode=stat.S_IRUSR | stat.S_IWUSR,
        )
    except OSError as exc:
        logging.error("Failed to save routes: %s", exc)
        raise


__all__ = [
    "configure",
    "load_banners",
    "load_cves",
    "load_event_config",
    "load_note",
    "load_notifications",
    "load_routes",
    "load_tasks",
    "save_cves",
    "save_event_config",
    "save_note",
    "save_notifications",
    "save_routes",
    "save_tasks",
]
