"""OpenAI Responses API backend with configurable base URL.

Implements the same text completion contract as the other ``AIModel`` legs
without depending on a specific SDK version: requests go to
``<base_url>/responses`` with a system instruction and user input, and the
reply text is extracted from ``output_text`` or ``output[].content[].text``.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from collections.abc import Generator

from modules.llm_timeouts import response_header_timeout

logger = logging.getLogger("openai_responses")
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4.1"
DEFAULT_MAX_TOKENS = 1200
DEFAULT_TEMPERATURE = 0.2


def normalize_base_url(base_url: str) -> str:
    """Strip a trailing ``/responses`` and slash from an API base URL."""
    text = str(base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if text.lower().endswith("/responses"):
        text = text[: -len("/responses")]
    return text.rstrip("/") or DEFAULT_BASE_URL


class OpenAIResponsesModel:
    """Minimal OpenAI Responses API client."""

    def __init__(
        self,
        api_key: str = "",
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 300.0,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Store credentials, model and normalized base URL."""
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.model = model or DEFAULT_MODEL
        self.base_url = normalize_base_url(base_url)
        self.timeout = max(1.0, min(900.0, float(timeout or 300.0)))
        self.headers = {str(k): str(v) for k, v in dict(headers or {}).items()}

    @property
    def endpoint(self) -> str:
        """Return the full responses endpoint URL."""
        return f"{self.base_url}/responses"

    def _timeout(self) -> float:
        try:
            return max(1.0, min(self.timeout, float(response_header_timeout())))
        except Exception:
            return self.timeout

    def _request(self, payload: dict) -> str:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            **self.headers,
        }
        request = urllib.request.Request(self.endpoint, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                raw = response.read(4 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            detail = exc.read(1000).decode("utf-8", errors="replace") if getattr(exc, "fp", None) else str(exc)
            logger.warning("OpenAI Responses HTTP %s: %s", exc.code, detail[:200])
            return f"Error from OpenAI Responses: HTTP {exc.code}: {detail[:300]}"
        except Exception as exc:
            logger.warning("OpenAI Responses request failed: %s", exc)
            return f"Error from OpenAI Responses: {exc}"
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            return f"Error from OpenAI Responses: invalid JSON ({exc})"
        if isinstance(data, dict) and data.get("error"):
            error = data.get("error")
            message = error.get("message") if isinstance(error, dict) else str(error)
            return f"Error from OpenAI Responses: {message}"
        return extract_output_text(data)

    def complete(
        self,
        system: str,
        user: str,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        temperature: float = DEFAULT_TEMPERATURE,
    ) -> str:
        """Return the response text for one system/user prompt."""
        payload: dict = {
            "model": self.model,
            "instructions": str(system or ""),
            "input": str(user or ""),
            "max_output_tokens": max(1, int(max_tokens or DEFAULT_MAX_TOKENS)),
        }
        try:
            payload["temperature"] = float(temperature)
        except (TypeError, ValueError):
            payload["temperature"] = DEFAULT_TEMPERATURE
        return self._request(payload).strip()

    def generate(self, prompt: str) -> str:
        """Return a single prompt completion."""
        return self.complete("You are a helpful penetration testing assistant.", prompt)

    def stream_generate(self, prompt: str) -> Generator[str, None, None]:
        """Fallback streaming: yield the complete reply as one chunk."""
        text = self.generate(prompt)
        if text:
            yield text


def extract_output_text(data: object) -> str:
    """Extract text from an OpenAI Responses API payload."""
    if not isinstance(data, dict):
        return ""
    direct = data.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct
    parts: list[str] = []
    for item in data.get("output", []) or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content", []) or []:
            if isinstance(content, dict):
                text = content.get("text")
                if isinstance(text, str) and text:
                    parts.append(text)
            elif isinstance(content, str):
                parts.append(content)
    if parts:
        return "\n".join(parts)
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") if isinstance(choices[0], dict) else {}
        if isinstance(message, dict):
            return str(message.get("content", "") or "")
    return ""


__all__ = ["DEFAULT_BASE_URL", "DEFAULT_MODEL", "OpenAIResponsesModel", "extract_output_text", "normalize_base_url"]
