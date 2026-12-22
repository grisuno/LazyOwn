"""AD Connect script rendering and headless addon contracts."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from core.addon_args import render_command
from modules.adconnect import main, render_script, write_script

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_render_script_substitutes_all_template_fields() -> None:
    """The rendered PowerShell binds the server, keyset and config parameters."""
    script = render_script(
        server="dc01",
        instance_id="11111111-2222-3333-4444-555555555555",
        entropy="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    )
    assert "Server=dc01;Database=ADSync;Trusted_Connection=true" in script
    assert '[GUID]"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"' in script
    assert '[GUID]"11111111-2222-3333-4444-555555555555", 1)' in script
    assert "forest-login-domain" in script
    assert "forest-login-user" in script
    for token in ("{server}", "{database}", "{key_id}", "{instance_id}", "{entropy}", "{dll_path}"):
        assert token not in script


def test_write_script_rejects_empty_required_values(tmp_path: Path) -> None:
    """An empty GUID never produces a silently invalid script."""
    target = tmp_path / "adconnect.ps1"
    with pytest.raises(ValueError, match="instance_id"):
        write_script(target, server="dc01", instance_id=" ", entropy="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    assert not target.exists()


def test_main_writes_rendered_script(tmp_path: Path) -> None:
    """The CLI writes the script to the requested output path."""
    target = tmp_path / "out" / "adconnect.ps1"
    code = main(
        [
            "--server",
            "dc01",
            "--instance-id",
            "11111111-2222-3333-4444-555555555555",
            "--entropy",
            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            "--output",
            str(target),
        ]
    )
    assert code == 0
    assert "LoadKeySet" in target.read_text(encoding="utf-8")


def test_adgetpass_headless_drops_unresolved_guid_flags() -> None:
    """Without runtime GUIDs, dangling --instance-id/--entropy flags disappear."""
    addon = yaml.safe_load((REPO_ROOT / "lazyaddons" / "adgetpass_headless.yaml").read_text(encoding="utf-8"))
    rendered = render_command(
        addon["tool"]["execute_command"],
        {"subdomain": "dc01"},
        {},
        defaults=addon["args"],
        quote_classic=bool(addon.get("quote_classic", False)),
    )
    assert rendered == (
        "python3 -m modules.adconnect --server dc01 --database ADSync --keyset-id 1 --output sessions/adconnect.ps1"
    )


def test_adgetpass_headless_renders_runtime_guids() -> None:
    """Runtime GUID arguments render the complete headless module invocation."""
    addon = yaml.safe_load((REPO_ROOT / "lazyaddons" / "adgetpass_headless.yaml").read_text(encoding="utf-8"))
    rendered = render_command(
        addon["tool"]["execute_command"],
        {"subdomain": "dc01"},
        {
            "arg3": "11111111-2222-3333-4444-555555555555",
            "arg4": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        },
        defaults=addon["args"],
        quote_classic=bool(addon.get("quote_classic", False)),
    )
    assert rendered == (
        "python3 -m modules.adconnect --server dc01 --database ADSync --keyset-id 1 "
        "--instance-id 11111111-2222-3333-4444-555555555555 "
        "--entropy aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee --output sessions/adconnect.ps1"
    )
