"""C2 HTTP client extraction contract and TLS policy tests."""

from __future__ import annotations

from pathlib import Path

import pytest
import requests

from modules.c2_client import C2Client, C2ClientConfig, C2TlsConfigError, resolve_tls_verify


class _Response:
    def __init__(self, status_code: int = 200, content: bytes = b"") -> None:
        self.status_code = status_code
        self.content = content


class _FakeSession:
    def __init__(self, responses: list[object] | None = None) -> None:
        self.responses = list(responses or [_Response()])
        self.calls: list[dict[str, object]] = []
        self.auth = None
        self.verify = None

    def post(self, url: str, **kwargs: object) -> object:
        self.calls.append({"url": url, **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _client(session: _FakeSession, **overrides: object) -> C2Client:
    config = C2ClientConfig(
        base_url="https://127.0.0.1:4444",
        auth=("operator", "secret"),
        verify="/tmp/ca.pem",
        timeout_s=12,
        retries=int(overrides.pop("retries", 1)),
    )
    return C2Client(config, session_factory=lambda: session, sleep=lambda _seconds: None)


def test_client_reuses_one_session_and_applies_auth_tls() -> None:
    session = _FakeSession([_Response(200), _Response(200)])
    client = _client(session)
    assert client.post("/issue_command", data={"a": "1"}).status_code == 200
    assert client.post("/issue_command", data={"a": "2"}).status_code == 200
    assert len(session.calls) == 2
    assert session.auth == ("operator", "secret")
    assert session.verify == "/tmp/ca.pem"
    assert all(call["timeout"] == 12 for call in session.calls)


def test_transport_retry_is_bounded_and_uses_backoff() -> None:
    session = _FakeSession([requests.ConnectionError("flap"), _Response(200)])
    client = _client(session, retries=2)
    assert client.post("/download_file", data={"client_id": "b1"}).status_code == 200
    assert len(session.calls) == 2
    assert session.calls[0]["url"] == "https://127.0.0.1:4444/download_file"


def test_issue_command_can_force_single_attempt() -> None:
    session = _FakeSession([requests.ConnectionError("flap"), _Response(200)])
    client = _client(session, retries=3)
    with pytest.raises(requests.ConnectionError):
        client.post("/issue_command", data={"command": "id"}, retries=1)
    assert len(session.calls) == 1


def test_upload_file_uses_session_and_multipart(tmp_path: Path) -> None:
    payload = tmp_path / "payload.bin"
    payload.write_bytes(b"abc")
    seen: list[bytes] = []

    class _UploadSession(_FakeSession):
        def post(self, url: str, **kwargs: object) -> object:
            handle = kwargs["files"]["file"]
            seen.append(handle.read())
            return super().post(url, **kwargs)

    session = _UploadSession()
    client = _client(session)
    response = client.upload_file(payload, "beacon-1")
    assert response.status_code == 200
    assert seen == [b"abc"]
    assert session.calls[0]["data"]["client_id"] == "beacon-1"


def test_resolve_tls_verify_modes(tmp_path: Path, monkeypatch) -> None:
    warnings: list[str] = []
    monkeypatch.chdir(tmp_path)
    (tmp_path / "cert.pem").write_text("pem", encoding="utf-8")
    assert resolve_tls_verify(
        {},
        payload_loader=lambda: {"c2_tls_verify": "auto"},
        cwd=tmp_path,
        path_exists=lambda p: Path(p).exists(),
        warn=warnings.append,
    ) == str(tmp_path / "cert.pem")
    assert (
        resolve_tls_verify(
            {"c2_tls_verify": False},
            payload_loader=lambda: {"c2_tls_verify": True},
            cwd=tmp_path,
            path_exists=lambda p: Path(p).exists(),
            warn=warnings.append,
        )
        is False
    )
    assert (
        resolve_tls_verify(
            {},
            payload_loader=lambda: {"c2_tls_verify": True},
            cwd=tmp_path,
            path_exists=lambda p: Path(p).exists(),
            warn=warnings.append,
        )
        is True
    )
    missing = tmp_path / "missing.pem"
    with pytest.raises(C2TlsConfigError):
        resolve_tls_verify(
            {},
            payload_loader=lambda: {"c2_tls_verify": str(missing)},
            cwd=tmp_path,
            path_exists=lambda p: Path(p).exists(),
            warn=warnings.append,
        )
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(C2TlsConfigError):
        resolve_tls_verify(
            {},
            payload_loader=lambda: {},
            cwd=empty,
            path_exists=lambda p: Path(p).exists(),
            warn=warnings.append,
        )
    assert any("cert.pem" in line for line in warnings)


def test_shell_uses_extracted_c2_client() -> None:
    source = Path(__file__).resolve().parents[1].joinpath("lazyown.py").read_text(encoding="utf-8")
    assert "requests.post(" not in source
    assert "self._c2_client(" in source
    assert "def _c2_client(" in source


def test_upload_file_rewinds_handle_between_retries(tmp_path: Path) -> None:
    payload = tmp_path / "payload.bin"
    payload.write_bytes(b"abcdef")
    seen: list[bytes] = []

    class _RetryUploadSession(_FakeSession):
        def post(self, url: str, **kwargs: object) -> object:
            handle = kwargs["files"]["file"]
            seen.append(handle.read())
            if len(seen) == 1:
                return _Response(503)
            return super().post(url, **kwargs)

    session = _RetryUploadSession()
    client = _client(session, retries=2)
    response = client.upload_file(payload, "beacon-1")
    assert response.status_code == 200
    assert seen == [b"abcdef", b"abcdef"]
