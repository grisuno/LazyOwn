"""Stable-prefix prompt ordering contract."""

from __future__ import annotations

from modules.loop.prompt_cache import order_segments, shared_prefix


def test_stable_blocks_lead_and_dynamic_tail_follows():
    static, dynamic, joined = order_segments(["task goal", "scope", ""], ["intent one", "os hint"])
    assert static == "task goal\nscope"
    assert dynamic == "intent one\nos hint"
    assert joined == "task goal\nscope\nintent one\nos hint"


def test_sibling_intents_share_the_static_prefix():
    first = order_segments(["goal", "scope"], ["intent A", "os: linux"])[2]
    second = order_segments(["goal", "scope"], ["intent B", "os: windows"])[2]
    assert shared_prefix(first, second) >= len("goal\nscope\n")
