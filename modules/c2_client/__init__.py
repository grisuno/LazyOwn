"""Single HTTP client and TLS policy for CLI-to-C2 operator requests."""

from __future__ import annotations

import os
import random
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

DEFAULT_TIMEOUT_S = 30.0
DEFAULT_ATTEMPTS = 3
DEFAULT_RETRIES = DEFAULT_ATTEMPTS
RETRY_BACKOFF_S = 0.5
RETRY_MAX_BACKOFF_S = 30.0
RETRYABLE_STATUS = frozenset({429, 502, 503, 504})
DEFAULT_TLS_VERIFY = "auto"
LOCAL_CERT_NAME = "cert.pem"


class C2TlsConfigError(RuntimeError):
    """Raised when the configured C2 TLS verification policy cannot be applied."""


@dataclass(frozen=True)
class C2ClientConfig:
    """Connection settings shared by every CLI request to the C2."""

    base_url: str
    auth: tuple[str, str]
    verify: bool | str
    timeout_s: float = DEFAULT_TIMEOUT_S
    retries: int = DEFAULT_RETRIES


def resolve_tls_verify(
    runtime_params: Mapping[str, Any] | None,
    *,
    payload_loader: Callable[[], Mapping[str, Any]],
    cwd: str | Path,
    path_exists: Callable[[str | Path], bool],
    warn: Callable[[str], None],
) -> bool | str:
    """Resolve the TLS verification mode for CLI-to-C2 requests.

    Args:
        runtime_params: Live shell parameters that may override the payload.
        payload_loader: Loader returning the persisted payload mapping.
        cwd: Working directory searched for the local ``cert.pem``.
        path_exists: File-existence predicate.
        warn: Warning sink for a missing explicit bundle or local cert.

    Returns:
        ``False``, ``True`` or the path to the certificate bundle to pin.

    Raises:
        C2TlsConfigError: When verification is required but no trust anchor
            can be resolved. The client must refuse to connect instead of
            silently downgrading to ``verify=False``.
    """
    runtime = dict(runtime_params or {})
    if "c2_tls_verify" in runtime:
        mode: Any = runtime["c2_tls_verify"]
    else:
        try:
            mode = dict(payload_loader() or {}).get("c2_tls_verify", DEFAULT_TLS_VERIFY)
        except Exception as exc:
            raise C2TlsConfigError(f"cannot load C2 TLS policy: {exc}") from exc
    if isinstance(mode, str):
        text = mode.strip()
        lowered = text.lower()
        if lowered == "false":
            return False
        if lowered == "true":
            return True
        if lowered not in ("", DEFAULT_TLS_VERIFY):
            if path_exists(text):
                return text
            message = f"c2_tls_verify CA bundle not found: {text}"
            warn(message)
            raise C2TlsConfigError(message)
    elif mode is False:
        return False
    elif mode is True:
        return True
    elif mode is not None:
        raise C2TlsConfigError(f"unsupported c2_tls_verify mode: {mode!r}")
    cert_path = os.path.join(str(cwd), LOCAL_CERT_NAME)
    if path_exists(cert_path):
        return cert_path
    message = "TLS verification disabled: no cert.pem to pin. Set c2_tls_verify in payload.json"
    warn(message)
    raise C2TlsConfigError(message)


class C2Client:
    """One ``requests.Session`` bound to a C2 endpoint and TLS policy."""

    def __init__(
        self,
        config: C2ClientConfig,
        *,
        session_factory: Callable[[], Any] = requests.Session,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self._sleep = sleep
        self._session = session_factory()
        self._session.auth = config.auth
        self._session.verify = config.verify

    def _url(self, path: str) -> str:
        return f"{self.config.base_url.rstrip('/')}/{path.lstrip('/')}"

    @staticmethod
    def _rewind_files(files: Mapping[str, Any] | None) -> None:
        """Rewind multipart file handles before a retry attempt."""
        if not files:
            return
        for value in files.values():
            handle = value
            if isinstance(value, (tuple, list)) and value:
                handle = value[1] if len(value) > 1 else value[0]
            rewind = getattr(handle, "seek", None)
            if callable(rewind):
                rewind(0)

    @staticmethod
    def _retry_delay(attempt: int, response: Any = None) -> float:
        """Return an exponential backoff with jitter, honouring Retry-After."""
        headers = getattr(response, "headers", None) or {}
        retry_after = headers.get("Retry-After") if hasattr(headers, "get") else None
        if retry_after is not None:
            try:
                return max(0.0, float(retry_after))
            except (TypeError, ValueError):
                pass
        base = min(RETRY_MAX_BACKOFF_S, RETRY_BACKOFF_S * (2**attempt))
        return base * (0.5 + random.random())

    def post(
        self,
        path: str,
        *,
        data: Mapping[str, Any] | None = None,
        files: Mapping[str, Any] | None = None,
        timeout_s: float | None = None,
        retries: int | None = None,
        attempts: int | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        """POST to one C2 path, reusing the session and configured cache/TLS.

        Args:
            path: C2 endpoint path (no leading slash required).
            data: Form fields for the request.
            files: Open file handles for multipart upload.
            timeout_s: Per-request timeout override.
            retries: Attempt count override; issue-command callers pass 1.
            attempts: Alias for ``retries`` expressed as total attempts.
            idempotency_key: Optional idempotency key. Tasking endpoints get
                a generated key automatically so retries cannot duplicate
                queued commands.

        Returns:
            The final ``requests.Response``-compatible object.

        Raises:
            requests.RequestException: When all attempts fail at transport level.
        """
        count = attempts if attempts is not None else (self.config.retries if retries is None else retries)
        attempt_count = max(1, int(count))
        timeout = float(timeout_s if timeout_s is not None else self.config.timeout_s)
        url = self._url(path)
        key = idempotency_key
        endpoint = str(path or "").strip("/").split("/")[-1]
        if key is None and endpoint == "issue_command":
            key = uuid.uuid4().hex
        headers = {"Idempotency-Key": key} if key else None
        last_exc: Exception | None = None
        for attempt in range(attempt_count):
            self._rewind_files(files)
            try:
                kwargs: dict[str, Any] = {
                    "data": data,
                    "files": files,
                    "timeout": timeout,
                }
                if headers:
                    kwargs["headers"] = headers
                response = self._session.post(url, **kwargs)
            except requests.RequestException as exc:
                last_exc = exc
                if attempt + 1 >= attempt_count:
                    raise
                self._sleep(self._retry_delay(attempt, None))
                continue
            if getattr(response, "status_code", 0) in RETRYABLE_STATUS and attempt + 1 < attempt_count:
                self._sleep(self._retry_delay(attempt, response))
                continue
            return response
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("C2 request loop exited without a response")

    def upload_file(self, file_path: str | Path, client_id: str) -> Any:
        """Upload one local file to the C2 for a client id.

        Args:
            file_path: Local file to upload.
            client_id: Target beacon/implant client identifier.

        Returns:
            The C2 response object.
        """
        with Path(file_path).open("rb") as handle:
            return self.post(
                "/download_file",
                data={"client_id": client_id},
                files={"file": handle},
            )


__all__ = [
    "C2Client",
    "C2ClientConfig",
    "C2TlsConfigError",
    "DEFAULT_ATTEMPTS",
    "DEFAULT_RETRIES",
    "DEFAULT_TIMEOUT_S",
    "RETRY_BACKOFF_S",
    "RETRY_MAX_BACKOFF_S",
    "RETRYABLE_STATUS",
    "resolve_tls_verify",
]
