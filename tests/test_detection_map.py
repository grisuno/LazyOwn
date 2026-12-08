"""Every capability maps to an existing detection artefact."""

from __future__ import annotations

from pathlib import Path

from modules.chain_runner import StepOutcome
from modules.detection_map import (
    CAPABILITY_DETECTIONS,
    detection_for,
    detection_for_command,
    detection_for_vector,
)

ROOT = Path(__file__).resolve().parent.parent


def test_every_capability_detection_file_exists():
    for capability, path in CAPABILITY_DETECTIONS.items():
        assert (ROOT / path).is_file(), f"{capability} -> missing {path}"


def test_command_keywords_route_to_the_right_rule():
    assert "bof_in_memory" in detection_for_command("bof:https://x/obj.o")
    assert "diskless_memfd" in detection_for_command("memfd_create then fexecve")
    assert "socks_tunnel" in detection_for_command("socks:1080 chisel")
    assert "exploitation_attempt" in detection_for_command("nmap -sV 10.0.0.5")


def test_unknown_capability_is_empty():
    assert detection_for("does-not-exist") == ""


def test_vector_detection_defaults_to_exploitation():
    class _Vec:
        strategy = "direct"
        service = "http"

    assert "exploitation_attempt" in detection_for_vector(_Vec())


def test_step_outcome_serializes_detection():
    outcome = StepOutcome(id="s1", run="id", detection="docs/detection/x.yar")
    assert outcome.to_dict()["detection"] == "docs/detection/x.yar"
