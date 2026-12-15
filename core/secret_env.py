"""Secret environment isolation for agent shell subprocesses.

Every shell the autonomous loop opens inherits the operator process
environment. A target-induced ``env`` / ``printenv`` would then dump the
operator's LLM keys, cloud credentials or database DSN into untrusted
output. This module answers one question - is an environment variable name
secret-bearing - and builds a scrubbed copy of the environment for child
shells. The application itself keeps reading the original values, so
LazyOwn's own clients never lose their keys.

Ported in spirit from ARTEX Ultra's credential isolation, LazyOwn-native:
no process-wide mutation, only the environment handed to tool subprocesses.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping

SECRET_SUFFIXES = ("_KEY", "_APIKEY", "_TOKEN", "_SECRET", "_PASSWORD", "_PASSWD", "_CREDENTIALS", "_DSN")

SECRET_NAMES = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AZURE_CLIENT_SECRET",
        "COHERE_API_KEY",
        "DATABASE_URL",
        "DEEPSEEK_API_KEY",
        "DOCKER_AUTH_CONFIG",
        "GEMINI_API_KEY",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GOOGLE_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GROQ_API_KEY",
        "HF_TOKEN",
        "HUGGING_FACE_HUB_TOKEN",
        "LANGSMITH_API_KEY",
        "MISTRAL_API_KEY",
        "MONGO_URL",
        "NPM_TOKEN",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "PERPLEXITY_API_KEY",
        "REDIS_URL",
        "REPLICATE_API_TOKEN",
        "TOGETHER_API_KEY",
        "XAI_API_KEY",
    }
)


def is_secret_env_name(name: str) -> bool:
    """Return whether an environment variable name is secret-bearing.

    A known list covers the common credentials; the suffix heuristic
    (``_KEY``, ``_TOKEN``, ``_SECRET``, ``_PASSWORD``...) catches
    provider-specific names without an exhaustive catalogue.

    Args:
        name: Environment variable name.

    Returns:
        True when the variable must not reach a tool subprocess.
    """
    upper = str(name or "").upper()
    if not upper:
        return False
    if upper in SECRET_NAMES:
        return True
    return upper.endswith(SECRET_SUFFIXES)


def secret_env_names_in(environment: Mapping[str, str] | Iterable[str]) -> list[str]:
    """Return the secret-bearing names present in an environment.

    Args:
        environment: A mapping (``os.environ``) or ``KEY=VALUE`` entries.

    Returns:
        Sorted secret-bearing names.
    """
    if isinstance(environment, Mapping):
        names = list(environment.keys())
    else:
        names = [str(entry).split("=", 1)[0] for entry in environment if "=" in str(entry)]
    return sorted({str(name) for name in names if is_secret_env_name(str(name))})


def scrubbed_environment(
    environment: Mapping[str, str] | None = None,
    keep: Iterable[str] = (),
) -> dict[str, str]:
    """Return a copy of the environment without secret-bearing variables.

    Args:
        environment: Source environment; defaults to ``os.environ``.
        keep: Names preserved even when secret-bearing (explicit
            operator opt-in for tools that genuinely need one).

    Returns:
        A new dict safe to hand to a tool subprocess.
    """
    source = dict(os.environ if environment is None else environment)
    allowed = {str(name).upper() for name in keep}
    return {name: value for name, value in source.items() if name.upper() in allowed or not is_secret_env_name(name)}


__all__ = [
    "SECRET_NAMES",
    "SECRET_SUFFIXES",
    "is_secret_env_name",
    "scrubbed_environment",
    "secret_env_names_in",
]
