"""Validated local llama.cpp / Qwen runtime profile.

One module resolves the model-facing profile once for the server launcher,
prompt budget, scheduler, LEDGER and operator surfaces. Precedence is module
defaults < YAML profile ``local_llm`` < payload ``orchestrator.local_llm`` <
explicit ``LLAMACPP_*`` environment overrides for server values.
"""

from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass
from typing import Any

DEFAULT_MODEL = "local-model"
DEFAULT_HOST = "http://127.0.0.1:8080"
CHARS_PER_TOKEN = 4

DEFAULTS: dict[str, Any] = {
    "model": DEFAULT_MODEL,
    "host": DEFAULT_HOST,
    "slots": 1,
    "context_tokens": 65536,
    "prompt_tokens": 3000,
    "response_tokens": 1200,
    "tool_result_tokens": 500,
    "reserve_tokens": 512,
    "temperature": 0.0,
    "top_p": 0.9,
    "seed": 0,
    "enable_thinking": False,
    "stream": True,
    "flash_attention": True,
    "kv_cache_type": "q4_0",
    "batch_size": 512,
    "ubatch_size": 512,
    "threads": 8,
    "gpu_layers": 26,
    "parallel_requests": 1,
    "queue_timeout_sec": 300.0,
    "metrics_enabled": True,
    "local_only": False,
    "prompt_chars": 12000,
    "min_prompt_chars": 2000,
}

EDITABLE = frozenset(
    {
        "model",
        "host",
        "slots",
        "context_tokens",
        "prompt_tokens",
        "response_tokens",
        "tool_result_tokens",
        "reserve_tokens",
        "temperature",
        "top_p",
        "seed",
        "enable_thinking",
        "stream",
        "flash_attention",
        "kv_cache_type",
        "batch_size",
        "ubatch_size",
        "threads",
        "gpu_layers",
        "parallel_requests",
        "queue_timeout_sec",
        "metrics_enabled",
        "local_only",
    }
)

_INT_RANGES: dict[str, tuple[int, int]] = {
    "slots": (1, 8),
    "context_tokens": (2048, 131072),
    "prompt_tokens": (256, 32768),
    "response_tokens": (64, 16384),
    "tool_result_tokens": (64, 8192),
    "reserve_tokens": (0, 8192),
    "batch_size": (32, 8192),
    "ubatch_size": (32, 8192),
    "threads": (1, 256),
    "gpu_layers": (-1, 256),
    "parallel_requests": (1, 8),
}
_FLOAT_RANGES: dict[str, tuple[float, float]] = {
    "temperature": (0.0, 2.0),
    "top_p": (0.0, 1.0),
    "queue_timeout_sec": (1.0, 3600.0),
}
_BOOL_KEYS = frozenset({"enable_thinking", "stream", "flash_attention", "metrics_enabled", "local_only"})
_KV_CACHE_TYPES = frozenset({"f16", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1"})
_TRUTHY = frozenset({"true", "1", "yes", "on"})
_FALSY = frozenset({"false", "0", "no", "off"})


def _coerce_bool(value: Any, key: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value or "").strip().lower()
    if text in _TRUTHY:
        return True
    if text in _FALSY:
        return False
    raise ValueError(f"local_llm.{key} must be a boolean")


def _coerce_int(value: Any, key: str) -> int:
    low, high = _INT_RANGES[key]
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"local_llm.{key} must be an integer") from exc
    return max(low, min(high, number))


def _coerce_float(value: Any, key: str) -> float:
    low, high = _FLOAT_RANGES[key]
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"local_llm.{key} must be numeric") from exc
    if math.isnan(number) or math.isinf(number):
        raise ValueError(f"local_llm.{key} must be finite")
    return max(low, min(high, number))


def _coerce(key: str, value: Any) -> Any:
    if key in _BOOL_KEYS:
        return _coerce_bool(value, key)
    if key in _INT_RANGES:
        return _coerce_int(value, key)
    if key in _FLOAT_RANGES:
        return _coerce_float(value, key)
    if key == "seed":
        try:
            return int(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError("local_llm.seed must be an integer") from exc
    if key == "kv_cache_type":
        cache = str(value or "").strip().lower()
        if cache not in _KV_CACHE_TYPES:
            raise ValueError(f"local_llm.kv_cache_type must be one of {', '.join(sorted(_KV_CACHE_TYPES))}")
        return cache
    if key in ("model", "host"):
        text = str(value or "").strip()
        if not text or " " in text or len(text) > 240:
            raise ValueError(f"local_llm.{key} is invalid")
        return text.rstrip("/") if key == "host" else text
    raise KeyError(f"local_llm key is not editable: {key}")


@dataclass(frozen=True)
class LocalLlmProfile:
    """Resolved, bounded local model runtime profile."""

    model: str = DEFAULT_MODEL
    host: str = DEFAULT_HOST
    slots: int = 1
    context_tokens: int = 65536
    prompt_tokens: int = 3000
    response_tokens: int = 1200
    tool_result_tokens: int = 500
    reserve_tokens: int = 512
    temperature: float = 0.0
    top_p: float = 0.9
    seed: int = 0
    enable_thinking: bool = False
    stream: bool = True
    flash_attention: bool = True
    kv_cache_type: str = "q4_0"
    batch_size: int = 512
    ubatch_size: int = 512
    threads: int = 8
    gpu_layers: int = 26
    parallel_requests: int = 1
    queue_timeout_sec: float = 300.0
    metrics_enabled: bool = True
    local_only: bool = False
    prompt_chars: int = 12000
    min_prompt_chars: int = 2000

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-safe mapping of every profile field."""
        return asdict(self)

    def available_input_tokens(self) -> int:
        """Return the input token budget; completion and reserve are separate."""
        return max(128, self.prompt_tokens)

    def input_char_limit(self) -> int:
        """Return the conservative character cap derived from token budgets."""
        token_chars = max(1, self.available_input_tokens() * CHARS_PER_TOKEN)
        configured = max(self.min_prompt_chars, self.prompt_chars)
        return max(self.min_prompt_chars, min(configured, token_chars))

    def estimate_tokens(self, text: str) -> int:
        """Return a conservative token estimate for profile budgeting."""
        raw = str(text or "")
        if not raw:
            return 0
        return max(1, math.ceil(len(raw) / CHARS_PER_TOKEN))

    def server_flags(self) -> list[str]:
        """Return llama-server tuning flags matching this profile.

        Model path, host and port remain launcher-owned so the server script
        keeps working with custom ``LLAMACPP_MODEL``/``LLAMACPP_PORT`` values.
        """
        flags = [
            "--alias",
            self.model,
            "--jinja",
            "-np",
            str(self.slots),
            "-c",
            str(self.context_tokens),
            "-ngl",
            str(self.gpu_layers),
            "-t",
            str(self.threads),
            "-b",
            str(self.batch_size),
            "-ub",
            str(self.ubatch_size),
            "--cache-type-k",
            self.kv_cache_type,
            "--cache-type-v",
            self.kv_cache_type,
        ]
        if self.flash_attention:
            flags.extend(["-fa", "on"])
        return flags


def _default_profile(**overrides: Any) -> LocalLlmProfile:
    values = dict(DEFAULTS)
    for key, value in overrides.items():
        if key not in DEFAULTS:
            continue
        try:
            values[key] = _coerce(key, value)
        except (KeyError, ValueError):
            values[key] = DEFAULTS[key]
    if values["parallel_requests"] > values["slots"]:
        values["parallel_requests"] = values["slots"]
    if values["ubatch_size"] > values["batch_size"]:
        values["ubatch_size"] = values["batch_size"]
    return LocalLlmProfile(**values)


def resolve() -> LocalLlmProfile:
    """Resolve the local model profile from config, payload and launcher env."""
    raw: dict[str, Any] = {}
    explicit_keys: set[str] = set()
    try:
        from modules import orchestrator_config

        raw.update(orchestrator_config.local_llm_config() or {})
        explicit_keys.update((orchestrator_config._section().get("local_llm") or {}).keys())
        document = orchestrator_config._read_yaml() or {}
        raw_profiles = document.get("profiles") or {}
        name = orchestrator_config.active_profile()
        seen: set[str] = set()
        while isinstance(raw_profiles.get(name), dict) and name not in seen:
            seen.add(name)
            node = raw_profiles[name]
            explicit_keys.update((node.get("local_llm") or {}).keys())
            name = str(node.get("extends", "") or "")
    except Exception:
        raw = {}
    try:
        from core.config import load_payload

        payload = load_payload() or {}
        if payload.get("llm_model_llamacpp") and "model" not in explicit_keys:
            raw["model"] = payload.get("llm_model_llamacpp")
        if payload.get("llamacpp_host") and "host" not in explicit_keys:
            raw["host"] = payload.get("llamacpp_host")
    except Exception:
        pass
    if os.environ.get("LLAMACPP_HOST"):
        host = os.environ["LLAMACPP_HOST"]
        port = os.environ.get("LLAMACPP_PORT", "8080")
        raw["host"] = host if "://" in host else f"http://{host}:{port}"
    if os.environ.get("LLAMACPP_CTX"):
        raw["context_tokens"] = os.environ["LLAMACPP_CTX"]
    if os.environ.get("LLAMACPP_NGL"):
        raw["gpu_layers"] = os.environ["LLAMACPP_NGL"]
    if os.environ.get("LLAMACPP_THREADS"):
        raw["threads"] = os.environ["LLAMACPP_THREADS"]
    return _default_profile(**raw)


def public() -> dict[str, Any]:
    """Return the resolved profile plus derived budget and server flags."""
    profile = resolve()
    data = profile.as_dict()
    data["available_input_tokens"] = profile.available_input_tokens()
    data["input_char_limit"] = profile.input_char_limit()
    data["server_flags"] = profile.server_flags()
    return data


def normalize_patch(body: Any) -> dict[str, Any]:
    """Validate an operator patch without writing config.

    Args:
        body: Mapping of editable profile keys to values.

    Returns:
        Normalized mapping ready for persistence.

    Raises:
        ValueError: When the body is not a mapping or a value is invalid.
        KeyError: When a key is not editable.
    """
    if not isinstance(body, dict):
        raise ValueError("local_llm must be an object")
    out: dict[str, Any] = {}
    for raw_key, raw_value in body.items():
        key = str(raw_key or "").strip()
        if key not in EDITABLE:
            raise KeyError(f"local_llm key is not editable: {key}")
        out[key] = _coerce(key, raw_value)
    return out


def save_patch(body: Any) -> dict[str, Any]:
    """Validate and persist a local-model profile patch, then return public.

    Raises:
        ValueError, KeyError: Forwarded from :func:`normalize_patch`.
    """
    patch = normalize_patch(body)
    from modules import orchestrator_config

    orchestrator_config.set_local_llm(patch)
    return public()


def server_flags_from_env() -> str:
    """Return server flags as one shell-safe line for the launcher script."""
    import shlex

    return " ".join(shlex.quote(flag) for flag in resolve().server_flags())


__all__ = [
    "CHARS_PER_TOKEN",
    "DEFAULTS",
    "DEFAULT_HOST",
    "DEFAULT_MODEL",
    "EDITABLE",
    "LocalLlmProfile",
    "normalize_patch",
    "public",
    "resolve",
    "save_patch",
    "server_flags_from_env",
]
