"""Credential-file adoption helper for the CLI-to-C2 connection."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, MutableMapping
from typing import Any


def sync_credentials_from_file(
    base_dir: str,
    *,
    auth: tuple[str, str],
    params: MutableMapping[str, Any],
    read_credentials: Callable[[str], tuple[str, str]],
    load_payload: Callable[[], Mapping[str, Any]],
    save_payload: Callable[[dict[str, Any]], Any],
    warn: Callable[[str], None],
    info: Callable[[str], None],
) -> tuple[tuple[str, str], bool]:
    """Adopt stronger live C2 credentials from ``.c2_credentials.txt``.

    Args:
        base_dir: Directory holding ``.c2_credentials.txt``.
        auth: Current shell auth pair.
        params: Live shell parameters updated with the new pair.
        read_credentials: Parser returning ``(user, password)``.
        load_payload: Loader for the persisted payload mapping.
        save_payload: Persistence sink for the payload mapping.
        warn: Warning sink for skipped sync.
        info: Success message sink.

    Returns:
        ``(effective_auth, payload_saved)``.
    """
    creds_file = os.path.join(base_dir, ".c2_credentials.txt")
    if not os.path.isfile(creds_file):
        return auth, False
    try:
        new_user, new_pass = read_credentials(creds_file)
        if not (new_user and new_pass):
            return auth, False
        if new_user == auth[0] and new_pass == auth[1]:
            return auth, False
        updated_auth = (new_user, new_pass)
        params["c2_user"] = new_user
        params["c2_pass"] = new_pass
        payload = dict(load_payload() or {})
        if "rhost" not in payload or "lhost" not in payload:
            warn("C2 credential sync skipped: loaded payload lacks core keys (not saving).")
            return updated_auth, False
        payload["c2_user"] = new_user
        payload["c2_pass"] = new_pass
        save_payload(payload)
        info(f"C2 credentials synced from .c2_credentials.txt (user: {new_user})")
        return updated_auth, True
    except Exception as exc:
        warn(f"C2 credential sync skipped: {exc}")
        return auth, False


__all__ = ["sync_credentials_from_file"]
