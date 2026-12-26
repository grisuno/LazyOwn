"""Lightweight normalized sensor emitter for the enterprise-flat range."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

SENSOR_LOG = Path(os.environ.get("SENSOR_LOG", "/logs/sensor_events.jsonl"))
ROTATION_USES_CREDENTIALS = str(os.environ.get("CREDENTIAL_ROTATION", "on") or "on").strip().lower() in (
    "1",
    "on",
    "true",
    "yes",
)


def main() -> None:
    """Continuously fold available logs into normalized sensor events."""
    SENSOR_LOG.parent.mkdir(parents=True, exist_ok=True)
    log_dir = SENSOR_LOG.parent
    while True:
        for path in sorted(log_dir.glob("*.jsonl")):
            if path == SENSOR_LOG:
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()[-200:]
            except OSError:
                continue
            for line in lines:
                try:
                    raw = json.loads(line)
                except ValueError:
                    continue
                event = {
                    "ts": float(raw.get("ts", time.time())),
                    "source": raw.get("source", path.stem),
                    "host": raw.get("host", "10.20.10.0"),
                    "event_type": raw.get("event_type", raw.get("kind", "activity")),
                    "detail": str(raw.get("detail", ""))[:200],
                    "credential_rotation": ROTATION_USES_CREDENTIALS,
                }
                with SENSOR_LOG.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event, sort_keys=True) + "\n")
        time.sleep(5)


if __name__ == "__main__":
    main()
