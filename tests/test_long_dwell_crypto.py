"""Long-dwell ratchet forward secrecy and signed tasking ledger."""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from modules.key_ratchet import RatchetError, RatchetSession
from modules.tasking_ledger import TaskingLedger


def test_ratchet_seals_opens_and_rejects_replay():
    sender = RatchetSession(root_key=b"k" * 32, role="initiator")
    receiver = RatchetSession(root_key=b"k" * 32, role="responder")
    epoch, counter, blob = sender.seal(b"tasking")
    assert receiver.open(epoch, counter, blob) == b"tasking"
    with pytest.raises(RatchetError):
        receiver.open(epoch, counter, blob)


def test_ratchet_unilateral_epoch_advance_and_reject_old_messages():
    sender = RatchetSession(root_key=b"k" * 32, role="initiator")
    receiver = RatchetSession(root_key=b"k" * 32, role="responder")
    old_epoch, old_counter, old_blob = sender.seal(b"old")
    sender.ratchet()
    epoch, counter, blob = sender.seal(b"new")
    assert epoch == 1
    with pytest.raises(RatchetError):
        receiver.open(epoch + 1, counter, blob)
    assert receiver.open(epoch, counter, blob) == b"new"
    assert receiver.epoch == epoch
    with pytest.raises(RatchetError):
        receiver.open(old_epoch, old_counter, old_blob)


def test_ratchet_failed_open_leaves_state_intact():
    sender = RatchetSession(root_key=b"k" * 32, role="initiator")
    receiver = RatchetSession(root_key=b"k" * 32, role="responder")
    epoch, counter, blob = sender.seal(b"tasking", aad=b"aad")
    tampered = bytearray(blob)
    tampered[-1] ^= 1
    with pytest.raises(RatchetError):
        receiver.open(epoch, counter, bytes(tampered), aad=b"aad")
    assert receiver.recv_counter == 0
    assert receiver.epoch == 0
    with pytest.raises(RatchetError):
        receiver.open(epoch, counter, blob, aad=b"wrong")
    assert receiver.recv_counter == 0
    assert receiver.open(epoch, counter, blob, aad=b"aad") == b"tasking"


def test_ratchet_rejects_nonce_counter_mismatch():
    sender = RatchetSession(root_key=b"k" * 32, role="initiator")
    receiver = RatchetSession(root_key=b"k" * 32, role="responder")
    epoch, counter, blob = sender.seal(b"tasking")
    bad = bytearray(blob)
    bad[11] ^= 1
    with pytest.raises(RatchetError):
        receiver.open(epoch, counter, bytes(bad))
    assert receiver.recv_counter == 0
    assert receiver.open(epoch, counter, blob) == b"tasking"


def test_ratchet_skipped_window_eviction_is_fifo():
    sender = RatchetSession(root_key=b"k" * 32, role="initiator")
    receiver = RatchetSession(root_key=b"k" * 32, role="responder")
    frames = [sender.seal(f"m{i}".encode()) for i in range(67)]
    epoch, counter, blob = frames[64]
    assert receiver.open(epoch, counter, blob) == b"m64"
    assert len(receiver.skipped) == 64
    epoch, counter, blob = frames[66]
    assert receiver.open(epoch, counter, blob) == b"m66"
    assert len(receiver.skipped) == 64
    with pytest.raises(RatchetError):
        receiver.open(*frames[0])
    assert receiver.open(*frames[1]) == b"m1"


def test_ratchet_simultaneous_epoch_crossing(monkeypatch):
    import modules.key_ratchet as kr

    monkeypatch.setattr(kr, "RATCHET_ADVANCE_MESSAGES", 2)
    sender = kr.RatchetSession(root_key=b"k" * 32, role="initiator")
    receiver = kr.RatchetSession(root_key=b"k" * 32, role="responder")
    sender_frames = [sender.seal(f"s{i}".encode()) for i in range(2)]
    receiver_frames = [receiver.seal(f"r{i}".encode()) for i in range(2)]
    assert sender.epoch == 1 and receiver.epoch == 1
    with pytest.raises(RatchetError):
        sender.open(*receiver_frames[0])
    with pytest.raises(RatchetError):
        receiver.open(*sender_frames[0])
    next_frame = sender.seal(b"epoch1")
    assert receiver.open(*next_frame) == b"epoch1"


def test_ratchet_close_wipes_and_disables():
    session = RatchetSession(root_key=b"k" * 32, role="initiator")
    session.close()
    with pytest.raises(RatchetError):
        session.seal(b"x")
    with pytest.raises(RatchetError):
        session.open(0, 0, b"\x00" * 28)
    assert all(byte == 0 for byte in session.root_key)
    assert all(byte == 0 for byte in session.send_chain)
    assert all(byte == 0 for byte in session.recv_chain)


def test_signed_tasking_ledger_and_tamper(tmp_path):
    ledger = TaskingLedger(tmp_path / "tasking.jsonl")
    key = Ed25519PrivateKey.generate()
    ledger.append(key, "lazynmap 10.0.0.5", target="10.0.0.5", task_id="t1")
    ledger.append(key, "auto_pwn 10.0.0.5", target="10.0.0.5", task_id="t1")
    assert ledger.verify(key.public_key()) is True
    path = ledger.path
    text = path.read_text(encoding="utf-8").replace("auto_pwn", "evil_cmd", 1)
    path.write_text(text, encoding="utf-8")
    assert ledger.verify(key.public_key()) is False


def test_beacon_protocol_session_derives_ratchet_pair():
    from modules.beacon_protocol import ServerIdentity, ratchet_for_session, respond_handshake, start_handshake

    identity = ServerIdentity.generate()
    initiator = start_handshake(identity.public_bytes)
    reply, server_keys = respond_handshake(initiator.hello(), identity)
    client_keys = initiator.finish(reply)
    client_ratchet = ratchet_for_session(client_keys, role="initiator")
    server_ratchet = ratchet_for_session(server_keys, role="responder")
    epoch, counter, blob = client_ratchet.seal(b"beacon tasking")
    assert server_ratchet.open(epoch, counter, blob) == b"beacon tasking"
