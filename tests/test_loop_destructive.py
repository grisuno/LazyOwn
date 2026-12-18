"""Destructive command gate and confirm-destructive override precedence."""

from __future__ import annotations

import pytest

from modules.loop import destructive


@pytest.fixture()
def payload_store(monkeypatch):
    store = {"payload": {"rhost": "127.0.0.1"}}

    def _load(target=None):
        return dict(store["payload"])

    def _save(data, target=None):
        store["payload"] = dict(data)

    import core.config

    monkeypatch.setattr(core.config, "load_payload", _load)
    monkeypatch.setattr(core.config, "save_payload", _save)
    import modules.orchestrator_config as config

    config.reload()
    yield store
    config.reload()


@pytest.mark.parametrize(
    ("command", "pattern"),
    (
        ("rm -rf /tmp/foo", "rm-recursive"),
        ("rm -fr /var/tmp/x", "rm-recursive"),
        ("dd if=/dev/zero of=/dev/sda bs=1M", "dd-device"),
        ("mkfs.ext4 /dev/sdb1", "mkfs"),
        ("shutdown -h now", "shutdown-reboot"),
        ("mysql -e 'DROP DATABASE prod'", "sql-drop"),
        ("iptables -F", "firewall-flush"),
        ("docker system prune -af", "docker-prune"),
        ("lab stop ad-lab", "lab-destroy"),
        ("vssadmin delete shadows /all", "shadow-copy-delete"),
    ),
)
def test_destructive_patterns_classify_commands(command, pattern):
    matches = destructive.destructive_pattern_matches(command)
    assert pattern in matches
    assert destructive.is_destructive_command(command) is True


@pytest.mark.parametrize(
    "command",
    (
        "rm /tmp/one-file",
        "nmap -sV -p 22 10.0.0.5",
        "curl -s http://10.0.0.5/",
        "ls -la /etc",
        "cat /etc/passwd",
        "mysql -e 'SELECT * FROM users'",
    ),
)
def test_safe_commands_are_not_destructive(command):
    assert destructive.is_destructive_command(command) is False


def test_confirmation_defaults_true_and_uses_payload_toggle(payload_store):
    from modules import orchestrator_config as config

    assert config.confirm_destructive() is True
    assert destructive.confirmation_required("rm -rf /tmp/x") is True
    assert destructive.bypass_confirmation("rm -rf /tmp/x") is False
    config.set_confirm_destructive(False)
    assert payload_store["payload"]["orchestrator"]["confirm_destructive"] is False
    assert config.confirm_destructive() is False
    assert destructive.confirmation_required("rm -rf /tmp/x") is False
    assert destructive.bypass_confirmation("rm -rf /tmp/x") is True
    assert destructive.bypass_confirmation("nmap -sV 10.0.0.5") is False


def test_task_launch_override_wins_over_global_toggle(payload_store):
    class _Store:
        def __init__(self, context):
            self._context = context

        def launch_context(self, task_id):
            return dict(self._context)

    from modules import orchestrator_config as config

    config.set_confirm_destructive(False)
    store = _Store({"confirm_destructive": True})
    assert destructive.confirmation_required("rm -rf /tmp/x", "t0001", store=store) is True
    assert destructive.bypass_confirmation("rm -rf /tmp/x", "t0001", store=store) is False
    config.set_confirm_destructive(True)
    store = _Store({"confirm_destructive": False})
    assert destructive.confirmation_required("rm -rf /tmp/x", "t0001", store=store) is False
    assert destructive.bypass_confirmation("rm -rf /tmp/x", "t0001", store=store) is True
    assert destructive.confirmation_required("ls", "t0001", store=store) is False


def test_task_store_launch_context_roundtrip(tmp_path, monkeypatch):
    import modules.loop.paths as paths
    from modules.loop.stores import TaskStore

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    store = TaskStore()
    created = store.create("probe target")
    task_id = created.task_id
    assert store.launch_context(task_id) == {}
    store.set_launch_context(task_id, {"skills": ["web"], "lab": "gym_ad_lab_chain", "confirm_destructive": False})
    assert store.launch_context(task_id) == {
        "skills": ["web"],
        "lab": "gym_ad_lab_chain",
        "confirm_destructive": False,
    }
    assert destructive.task_confirm_override(task_id, store=store) is False


def test_operator_config_exposes_destructive_toggle():
    from cli.orchestrator_assets_common import CONFIG_FIELDS

    keys = {field.key for field in CONFIG_FIELDS}
    assert "orchestrator.confirm_destructive" in keys
    catalogue = destructive.catalogue()
    assert catalogue["schema"] == "loop-destructive/v1"
    assert any(row["id"] == "rm-recursive" for row in catalogue["patterns"])
