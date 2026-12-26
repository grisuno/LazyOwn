"""Untrusted prompt text strips C1/bidi/zero-width/tag characters everywhere."""

from __future__ import annotations

import json
from pathlib import Path

from modules import world_model_compact
from modules.loop import campaign_state, worker_lazymode

_NASTY = "IIS 10\u202e\u200b\U000e0041\u0085evil`banner"


def _has_hidden(text: str) -> bool:
    return any(
        (ord(ch) < 0x20 and ch != "\n")
        or 0x7F <= ord(ch) <= 0x9F
        or 0x200B <= ord(ch) <= 0x200F
        or 0x202A <= ord(ch) <= 0x202E
        or 0x2060 <= ord(ch) <= 0x206F
        or 0xE0000 <= ord(ch) <= 0xE007F
        for ch in text
    )


def test_clean_helpers_strip_hidden_unicode_and_keep_accents():
    cleaned = [
        campaign_state._clean(_NASTY, 120),
        worker_lazymode._clean_text(_NASTY, 120),
        world_model_compact._clean(_NASTY, 120),
    ]
    for value in cleaned:
        assert not _has_hidden(value)
        assert "`" not in value
        assert "IIS 10" in value and "evil" in value
    assert campaign_state._clean("caf\u00e9 r\u00e9sum\u00e9", 80) == "caf\u00e9 r\u00e9sum\u00e9"


def test_render_target_block_neutralises_target_controlled_text(tmp_path: Path, monkeypatch):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    world = {
        "hosts": {
            "10.0.0.5": {
                "ip": "10.0.0.5",
                "state": "scanned",
                "os_hint": "windows\x00\u202e",
                "services": {"80": {"port": 80, "protocol": "tcp", "name": "http", "version": _NASTY, "state": "open"}},
                "notes": ["note\u200b\U000e0041"],
            }
        }
    }
    (sessions / "world_model.json").write_text(json.dumps(world), encoding="utf-8")
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop, "SESSIONS_DIR", sessions)
    block = campaign_state.render_target_block("10.0.0.5")
    assert "IIS 10" in block
    assert not _has_hidden(block)
