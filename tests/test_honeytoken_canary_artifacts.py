"""Canary honeytoken artefacts: detection-only, never an implant.

The ``pickle_backup``/``git_config``/``advisory_poc`` kinds are ported
from the idea of honeypots that catch a live intruder in the normal
handling of an artefact, rebranded and reduced to a callback canary:
unpickling performs exactly one HTTP GET (proved here with a ``data:``
URL, no network), and no kind runs a shell or persists anything.
"""

from __future__ import annotations

import pickle

from modules.honeytokens import TOKEN_KINDS, build_tokens, canary_url, content_for


def test_canary_kinds_are_registered() -> None:
    for kind in ("pickle_backup", "git_config", "advisory_poc"):
        assert kind in TOKEN_KINDS


def test_pickle_backup_performs_one_canary_get(tmp_path) -> None:
    canary = "data:text/plain,lazyown-canary"
    blob = content_for("pickle_backup", canary)
    assert blob.isascii()
    assert canary in blob
    assert pickle.loads(blob.encode("ascii")) == b"lazyown-canary"


def test_pickle_backup_has_no_shell_or_import_side_effects() -> None:
    blob = content_for("pickle_backup", "http://127.0.0.1/oob/x")
    lowered = blob.lower()
    for banned in ("subprocess", "os.system", "exec(", "socket", "base64"):
        assert banned not in lowered


def test_git_config_points_remote_at_canary() -> None:
    text = content_for("git_config", "http://10.0.0.9:9000/oob/tok")
    assert '[remote "origin"]' in text
    assert "url = http://10.0.0.9:9000/oob/tok" in text


def test_advisory_poc_quotes_canary() -> None:
    text = content_for("advisory_poc", "http://10.0.0.9:9000/oob/tok")
    assert "curl -sSf 'http://10.0.0.9:9000/oob/tok'" in text


def test_canary_url_precedence(monkeypatch) -> None:
    assert canary_url({"canary_url": "http://cfg/oob/a"}) == "http://cfg/oob/a"
    import modules.lazy_oob as oob

    monkeypatch.setattr(oob, "url", lambda token="": "http://live/oob/b")
    assert canary_url({}) == "http://live/oob/b"
    monkeypatch.setattr(oob, "url", lambda token="": "")
    assert canary_url({}).endswith("/oob/lazyown-canary")


def test_build_tokens_plans_canary_paths(tmp_path) -> None:
    plan = build_tokens(
        {
            "kinds": ["pickle_backup", "git_config"],
            "root": str(tmp_path),
            "canary_url": "http://10.0.0.9/oob/tok",
        }
    )
    paths = {row["kind"]: row["path"] for row in plan}
    assert paths["pickle_backup"].endswith("old_backups/session_export.pkl")
    assert paths["git_config"].endswith("legacy-repo/.git/config")
    assert all("10.0.0.9" in row["content"] for row in plan)


def test_loop_arms_honeytokens_only_when_enabled(monkeypatch) -> None:
    import modules.honeytokens as honey
    import modules.lazy_runner as runner
    import modules.orchestrator_config as oc

    calls = {"plant": 0, "watch": 0}

    class _Watcher:
        def start(self) -> bool:
            calls["watch"] += 1
            return True

    monkeypatch.setattr(honey, "plant", lambda cfg=None: calls.__setitem__("plant", calls["plant"] + 1) or [])
    monkeypatch.setattr(honey, "shared_watcher", lambda: _Watcher())

    monkeypatch.setattr(oc, "honeytokens_config", lambda: {"enabled": False})
    assert runner._arm_honeytokens() == []
    assert calls == {"plant": 0, "watch": 0}

    monkeypatch.setattr(oc, "honeytokens_config", lambda: {"enabled": True, "watch": True})
    runner._arm_honeytokens()
    assert calls == {"plant": 1, "watch": 1}
