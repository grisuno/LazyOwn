"""Single HTTP client and TLS policy for CLI-to-C2 operator requests."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

DEFAULT_TIMEOUT_S = 30.0
DEFAULT_RETRIES = 1
RETRY_BACKOFF_S = 0.5
RETRYABLE_STATUS = frozenset({502, 503, 504})
DEFAULT_TLS_VERIFY = "auto"
LOCAL_CERT_NAME = "cert.pem"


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
    """
    runtime = dict(runtime_params or {})
    if "c2_tls_verify" in runtime:
        mode: Any = runtime["c2_tls_verify"]
    else:
        try:
            mode = dict(payload_loader() or {}).get("c2_tls_verify", DEFAULT_TLS_VERIFY)
        except Exception:
            mode = DEFAULT_TLS_VERIFY
    if mode is False:
        return False
    if mode is True:
        return True
    if isinstance(mode, str) and mode not in ("", DEFAULT_TLS_VERIFY):
        if path_exists(mode):
            return mode
        warn(f"c2_tls_verify path not found, falling back to auto: {mode}")
    cert_path = os.path.join(str(cwd), LOCAL_CERT_NAME)
    if path_exists(cert_path):
        return cert_path
    warn("TLS verification disabled: no cert.pem to pin. Set c2_tls_verify in payload.json")
    return False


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
        try:
            self._session.auth = config.auth
            self._session.verify = config.verify
        except Exception:
            pass

    def _url(self, path: str) -> str:
        return f"{self.config.base_url.rstrip('/')}/{path.lstrip('/')}"

    def post(
        self,
        path: str,
        *,
        data: Mapping[str, Any] | None = None,
        files: Mapping[str, Any] | None = None,
        timeout_s: float | None = None,
        retries: int | None = None,
    ) -> Any:
        """POST to one C2 path, reusing the session and configured cache/TLS.

        Args:
            path: C2 endpoint path (without leading slash required).
            data: Form fields for the request.
            files: Open file handles for multipart upload.
            timeout_s: Per-request timeout override.
            retries: Attempt count override; issue-command callers pass 1.

        Returns:
            The final ``requests.Response``-compatible object.

        Raises:
            requests.RequestException: When all attempts fail at transport level.
        """
        attempts = max(1, int(self.config.retries if retries is None else retries))
        timeout = float(timeout_s if timeout_s is not None else self.config.timeout_s)
        url = self._url(path)
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                response = self._session.post(url, data=data, files=files, timeout=timeout)
                if getattr(response, "status_code", 0) in RETRYABLE_STATUS and attempt + 1 < attempts:
                    self._sleep(RETRY_BACKOFF_S * (attempt + 1))
                    continue
                return response
            except requests.RequestException as exc:
                last_exc = exc
                if attempt + 1 >= attempts:
                    raise
                self._sleep(RETRY_BACKOFF_S * (attempt + 1))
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
    "DEFAULT_RETRIES",
    "DEFAULT_TIMEOUT_S",
    "RETRYABLE_STATUS",
    "resolve_tls_verify",
]
