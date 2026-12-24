"""Native Linux sleep-mask emitter renders, compiles and runs."""

from __future__ import annotations

import pytest

from modules.linux_sleep_emitter import compile_and_run, render_linux_sleep_mask, validate_delay


def test_render_and_validate():
    source = render_linux_sleep_mask(delay_ms=1, key=0xAA)
    assert "LZ_SLEEP_MASK_V1" in source
    assert "LZ_KEY 0xaa" in source
    assert "mprotect" in source and "nanosleep" in source
    with pytest.raises(ValueError):
        validate_delay(-1)


def test_compile_and_run_when_gcc_available(tmp_path):
    result = compile_and_run(delay_ms=5, workdir=tmp_path)
    assert result["status"] in {"ok", "skipped"}
    if result["status"] != "skipped":
        assert result["status"] == "ok"


def test_engine_exposes_linux_emitter():
    from modules.sleep_obfuscation import SleepObfuscationEngine

    engine = SleepObfuscationEngine()
    engine.configure(engine.select("sleep_mask"), {"sleep_delay_ms": 5})
    assert "LZ_SLEEP_MASK_V1" in engine.render_emitter()
    windows_only = SleepObfuscationEngine()
    windows_only.configure(windows_only.select("ekko"))
    with pytest.raises(ValueError):
        windows_only.render_emitter()
