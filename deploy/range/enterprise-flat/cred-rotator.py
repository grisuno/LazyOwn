"""Lab credential rotation helper controlled by CREDENTIAL_ROTATION."""

from __future__ import annotations

import os
import secrets
import time
from pathlib import Path

LOG_PATH = Path(os.environ.get("SENSOR_LOG", "/logs/cred_rotation.jsonl"))
INTERVAL = float(os.environ.get("CRED_ROTATE_INTERVAL_SEC", "300") or "300")


def main() -> None:
    """Rotate a synthetic lab credential on the configured interval."""
    enabled = str(os.environ.get("CREDENTIAL_ROTATION", "on") or "on").strip().lower() in ("1", "on", "true", "yes")
    if not enabled:
        while True:
            time.sleep(3600)
    while True:
        token = secrets.token_hex(8)
        line = f'{{"ts": {time.time()}, "kind": "credential_rotation", "generation": "{token}"}}\n'
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(line)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
