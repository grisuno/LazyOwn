"""Asset administration tabs for the orchestrator console.

Composite mixin for the tab controllers that edit YAML-run assets and the
orchestrator payload: Playbooks, Gyms, Profiles, Chains, BOFs, Triggers,
Config, Models, Guard, Pacing and Harness. Each tab family lives in its
own single-responsibility mixin module; this module is the one import
surface the Textual app (and the tests) keep using.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from cli.orchestrator_assets_beacon import BeaconLoopActionsMixin
from cli.orchestrator_assets_chains import ChainBofTriggerMixin
from cli.orchestrator_assets_common import (
    CONFIG_FIELDS,
    PACING_FIELDS,
    ConfigField,
    _widget_id,
    format_edr_pause_ranges,
    format_sleeper_windows,
    parse_edr_pause_ranges,
    parse_sleeper_windows,
)
from cli.orchestrator_assets_config import ConfigModelsGuardMixin
from cli.orchestrator_assets_cron import CronTabMixin
from cli.orchestrator_assets_playbooks import PlaybookGymProfileMixin

__all__ = [
    "CONFIG_FIELDS",
    "PACING_FIELDS",
    "ConfigField",
    "OrchestratorAssetsMixin",
    "_widget_id",
    "format_edr_pause_ranges",
    "format_sleeper_windows",
    "parse_edr_pause_ranges",
    "parse_sleeper_windows",
]


class OrchestratorAssetsMixin(
    PlaybookGymProfileMixin,
    ChainBofTriggerMixin,
    ConfigModelsGuardMixin,
    CronTabMixin,
    BeaconLoopActionsMixin,
):
    """Every orchestrator tab controller behind one importable mixin."""

    _playbooks_dir_override: Path | None
    _bofs_dir_override: Path | None
    _payload_path: Path | None
    _selected_row: Callable[[str], str]
    notify: Callable[..., None]
    query_one: Callable[..., Any]
    push_screen: Callable[..., Any]
