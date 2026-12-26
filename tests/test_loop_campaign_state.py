"""Campaign-state prompt block and the creds_in_prompt switch."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules.loop import campaign_state
from modules.loop import worker_lazymode as lm


class _PromptWorker(lm.WorkerLazymodeMixin):
    def __init__(self) -> None:
        self._payload = {}

    def _recent_facts(self) -> str:
        return ""

    def _codemode_cheatsheet_block(self, intent, target: str) -> str:
        return ""

    def _lazymode_payload(self) -> dict:
        return dict(self._payload)


def _write_world(sessions: Path, payload_creds: dict | None = None) -> None:
    target = "10.0.0.5"
    world = {
        "hosts": {
            target: {
                "ip": target,
                "state": "exploited",
                "os_hint": "windows",
                "services": {
                    "22": {"port": 22, "protocol": "tcp", "name": "ssh", "version": "OpenSSH 9", "state": "open"},
                    "445": {"port": 445, "protocol": "tcp", "name": "microsoft-ds", "version": "", "state": "open"},
                },
                "notes": ["[atomic_shell] interactive shell via winbox_guest_agent"],
                "last_updated": datetime.now().isoformat(),
            }
        },
        "credentials": [
            {"value": "svc:TargetSecret1!", "host": target, "service": "ssh"},
            {"value": "other:OtherSecret1!", "host": "10.0.0.6"},
        ],
    }
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / "world_model.json").write_text(json.dumps(world), encoding="utf-8")
    import os

    scan = sessions / "scan_10.0.0.5_full.nmap.xml"
    scan.write_text("<nmaprun/>", encoding="utf-8")
    os.utime(scan, (time.time(), time.time()))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import core.config as core_config
    import modules.lazy_loop as loop

    sessions = tmp_path / "sessions"
    _write_world(sessions)
    monkeypatch.setattr(loop, "SESSIONS_DIR", sessions)
    store = {"payload": {"start_user": "operator", "start_pass": "PayloadSecret1!"}}
    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: dict(store["payload"]))
    from modules import orchestrator_config

    orchestrator_config.reload()
    return sessions, store


def test_default_blocks_secrets_but_shows_usernames_and_helper(env):
    sessions, _store = env
    block = campaign_state.render_target_block("10.0.0.5")
    assert "KNOWN TARGET STATE" in block
    assert "engagement_state=exploited" in block
    assert "fresh_scan=scan_10.0.0.5_full.nmap.xml" in block
    assert "secret_available=password" in block
    assert "lazy.creds.for_host(target)" in block
    assert "PayloadSecret1!" not in block
    assert "TargetSecret1!" not in block
    assert "OtherSecret1!" not in block
    assert campaign_state.creds_in_prompt_enabled() is False


def test_flag_on_still_withholds_secrets_in_prompt(env):
    sessions, store = env
    store["payload"]["loop_lazymode_creds_in_prompt"] = True
    from modules import orchestrator_config

    orchestrator_config.reload()
    block = campaign_state.render_target_block("10.0.0.5")
    assert "PayloadSecret1!" not in block
    assert "TargetSecret1!" not in block
    assert "OtherSecret1!" not in block
    assert "secret_available=password" in block


def test_codemode_prompt_uses_flag_and_avoids_full_scan(env, monkeypatch):
    sessions, store = env
    worker = _PromptWorker()
    off_prompt = worker._codemode_prompt(SimpleNamespace(text="enumerate web"), "10.0.0.5")
    assert "PayloadSecret1!" not in off_prompt
    assert "lazy.creds.for_host(target)" in off_prompt
    assert "nmap -p-" in off_prompt
    store["payload"]["loop_lazymode_creds_in_prompt"] = True
    from modules import orchestrator_config

    orchestrator_config.reload()
    on_prompt = worker._codemode_prompt(SimpleNamespace(text="enumerate web"), "10.0.0.5")
    assert "PayloadSecret1!" not in on_prompt
    assert "TargetSecret1!" not in on_prompt
    assert "OtherSecret1!" not in on_prompt
    assert "secret_available=password" in on_prompt


def test_raw_llm_ledger_redacts_prompt_credentials(env, tmp_path, monkeypatch):
    from modules.loop import paths as loop_paths
    from modules.loop.llm_pool import LlmPool

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    pool = LlmPool()
    monkeypatch.setattr(pool, "record_raw", lambda: True)
    pool._record_raw(
        "member",
        "prompt operator:PayloadSecret1! svc:TargetSecret1!",
        "reply ok",
        True,
        task_id="t1",
    )
    raw = (tmp_path / "llm_raw.jsonl").read_text(encoding="utf-8")
    assert "PayloadSecret1!" not in raw
    assert "TargetSecret1!" not in raw
    assert "<redacted>" in raw
