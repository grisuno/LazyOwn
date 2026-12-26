"""Deterministic background traffic generator for the enterprise-flat range."""

from __future__ import annotations

import os
import random
import time
from pathlib import Path

LOG_PATH = Path(os.environ.get("SENSOR_LOG", "/logs/traffic_events.jsonl"))
INTERVAL = float(os.environ.get("TRAFFIC_INTERVAL_SEC", "5") or "5")
DOMAIN = os.environ.get("LAB_DOMAIN", "lazycorp.local")


def main() -> None:
    """Emit deterministic synthetic service traffic events in a loop."""
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)
    services = ("ldap", "smb", "http", "smtp")
    while True:
        event = {
            "ts": time.time(),
            "source": "traffic-gen",
            "host": "10.20.10.0",
            "domain": DOMAIN,
            "event_type": rng.choice(services),
            "detail": f"periodic {DOMAIN} background request",
        }
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(f"{event}\n")
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
