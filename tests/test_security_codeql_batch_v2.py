"""Regression tests for CodeQL alerts #1205-#1233.

BDD contracts:
- GIVEN an operator-supplied path, WHEN it escapes the allowed root,
  THEN containment rejects it through the positive realpath guard.
- GIVEN the Kyber deterministic DRBG, WHEN seeded, THEN it produces the
  reference AES-CTR outputs without an ECB cipher mode.
- GIVEN apt_distil dedupe and EDR digests, WHEN hashed, THEN SHA-256 is used.
"""

from __future__ import annotations

import hashlib
import inspect
from pathlib import Path

import pytest

from core.atomic_store import save_json, write_bytes_atomic
from core.errors import SecurityViolation
from core.paths import realpath_contained, realpath_within_base
from modules import beacon_creator, lazybeacon_server
from modules.apt_distil import distill, epochs, store


def test_realpath_helpers_confine_traversal_and_symlinks(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = base / "link.txt"
    link.symlink_to(outside)

    assert realpath_within_base(str(base), "child/file.txt") == str(base.resolve() / "child/file.txt")
    assert realpath_contained(str(base / "child/file.txt"), str(base)) == str(base.resolve() / "child/file.txt")
    for candidate in ("../outside.txt", "child/../../outside.txt"):
        with pytest.raises(SecurityViolation):
            realpath_within_base(str(base), candidate)
    with pytest.raises(SecurityViolation):
        realpath_within_base(str(base), "link.txt")
    with pytest.raises(SecurityViolation):
        realpath_contained(str(outside), str(base))


def test_lazybeacon_server_client_files_stay_inside_sessions_dir(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    config = {"SESSIONS_DIR": str(sessions)}

    queue_path = lazybeacon_server._client_file(config, "beacon-01", "cmd_{safe}.json")
    assert queue_path == sessions.resolve() / "cmd_beacon-01.json"

    outside = tmp_path / "outside.json"
    outside.write_text("[]", encoding="utf-8")
    (sessions / "cmd_beacon-02.json").symlink_to(outside)
    with pytest.raises(SecurityViolation):
        lazybeacon_server._client_file(config, "beacon-02", "cmd_{safe}.json")

    with pytest.raises(ValueError):
        lazybeacon_server._client_file(config, "", "cmd_{safe}.json")


def test_beacon_creator_descriptors_reject_symlink_escape(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    descriptors = sessions / "beacon_creator"
    descriptors.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text('{"beacon_id": "external"}', encoding="utf-8")
    name = "evil_escape.json"
    (descriptors / name).symlink_to(outside)

    assert beacon_creator.load_descriptor(name, sessions) is None
    assert beacon_creator.delete_descriptor(name, sessions) is False
    assert outside.exists()
    with pytest.raises(beacon_creator.BeaconCreationError):
        beacon_creator._descriptor_path("../escape.json", sessions)


def test_epochs_persist_report_stays_under_report_dir(tmp_path: Path) -> None:
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    persisted = Path(epochs._persist_report({"gym_id": "../../evil"}, report_dir=report_dir))
    assert persisted.resolve().is_relative_to(report_dir.resolve())
    assert persisted.is_file()

    outside = tmp_path / "outside"
    outside.mkdir()
    (report_dir / "evil_gym").symlink_to(outside, target_is_directory=True)
    with pytest.raises(SecurityViolation):
        epochs._persist_report({"gym_id": "evil_gym"}, report_dir=report_dir)


def test_atomic_store_rejects_traversal_and_nul_paths(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        write_bytes_atomic(tmp_path / ".." / "escape.bin", b"x")
    with pytest.raises(ValueError):
        save_json(tmp_path / "bad\x00name.json", {})
    target = tmp_path / "ok.bin"
    write_bytes_atomic(target, b"ok")
    assert target.read_bytes() == b"ok"


def test_kyber_drbg_matches_reference_vectors_without_ecb() -> None:
    from modules._kyber.kyber_py.drbg.aes256_ctr_drbg import AES256_CTR_DRBG

    seed = bytes(range(48))
    drbg = AES256_CTR_DRBG(seed, personalization=b"lazyown-test")
    assert drbg.random_bytes(16).hex() == "bbd6f7c836d79547ca7fbb1c9c610a9e"
    assert (
        drbg.random_bytes(48).hex()
        == "0f689c754afa52f84e8187591f82d2fac5aa812c7955025e1c1136b98f31188f"
        "8ae034d36ec11ef284d6c0fcc3f62bf5"
    )
    assert drbg.random_bytes(17, additional=b"x" * 48).hex() == "b7dd7bc73863d212b232d7af7ff5d49605"
    assert drbg.V.hex() == "42f954b8dd37cd2ad6ce370d8caf1a49"
    zero = AES256_CTR_DRBG(seed).random_bytes(0)
    assert zero == b""
    assert "MODE_ECB" not in inspect.getsource(AES256_CTR_DRBG)


def test_apt_distil_digests_use_sha256() -> None:
    expected = hashlib.sha256("t|0||||||".encode("utf-8", "replace")).hexdigest()
    assert store._dedupe_key({"task_id": "t"}) == expected
    assert "hashlib.sha1" not in inspect.getsource(store)
    assert "hashlib.sha1" not in inspect.getsource(distill)


def test_remaining_identifier_hashes_use_sha256() -> None:
    import modules.chain_family as chain_family
    import modules.chain_registry as chain_registry
    import modules.cve_matcher as cve_matcher
    import modules.detection_synthesizer as detection_synthesizer
    import modules.lazy_feeds.stock as stock
    import modules.loop_guardrails as loop_guardrails
    import skills.hive_mind as hive_mind

    for module in (
        chain_family,
        chain_registry,
        cve_matcher,
        detection_synthesizer,
        stock,
        loop_guardrails,
        hive_mind,
    ):
        source = inspect.getsource(module)
        assert "hashlib.sha1" not in source
        assert "hashlib.md5" not in source


def test_atomic_store_normalises_relative_paths(tmp_path, monkeypatch):
    from core.atomic_store import write_bytes_atomic

    monkeypatch.chdir(tmp_path)
    write_bytes_atomic(Path("nested") / "file.bin", b"data")
    assert (tmp_path / "nested" / "file.bin").read_bytes() == b"data"


def test_beacon_creator_persist_rejects_symlinked_descriptor_dir(tmp_path):
    from modules.beacon_creator import BeaconCreationError, create_beacon

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (sessions / "beacon_creator").symlink_to(outside, target_is_directory=True)
    with pytest.raises(BeaconCreationError):
        create_beacon(
            {"beacon_id": "go_linux", "client_id": "safe_c1"},
            payload={"lhost": "192.0.2.10"},
            sessions_dir=sessions,
        )
    assert not any(outside.iterdir())
