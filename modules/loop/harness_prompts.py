"""Prompt catalogue helpers for the LazyOwn loop harness.

Defaults live in ``config/loop_prompts.yaml`` (loaded through
:mod:`modules.loop.prompt_doc`). Operator overrides live in
:mod:`modules.loop.prompt_store` and are read at call time. Code-owned
boundaries (untrusted-data rules, guardrails) stay appended by their
owners so a prompt override can tune wording but never remove safety.

Every prompt is English. Template variables use ``{{Name}}`` so JSON
examples in the body keep their single braces untouched.
"""

from __future__ import annotations

import hashlib
import re

from modules.loop import prompt_doc

AGENT_KEYS = ("goals", "planner", "worker", "mainagent", "reporter", "retester")
TEMPLATE_RE = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")

GOALS_DEFAULT = prompt_doc.body("goals")
GOALS_SCOPE_TAIL = prompt_doc.tail("goals_scope")
PLANNER_DEFAULT = prompt_doc.body("planner")
WORKER_DEFAULT = prompt_doc.body("worker")
WORKER_TRAFFIC_TAIL = prompt_doc.tail("worker_traffic")
MAIN_AGENT_DEFAULT = prompt_doc.body("mainagent")
REPORTER_DEFAULT = prompt_doc.body("reporter")
RETESTER_DEFAULT = prompt_doc.body("retester")
ARTIFACT_TAIL = prompt_doc.tail("artifact")
PLANNER_ONESHOT = prompt_doc.body("planner_oneshot")

WRAPUP_PER_RUN = {
    agent: prompt_doc.body(f"wrapup:{agent}:per_run")
    for agent in (*AGENT_KEYS, "generic")
    if prompt_doc.body(f"wrapup:{agent}:per_run")
}
WRAPUP_TASK_TIMEOUT = {
    agent: prompt_doc.body(f"wrapup:{agent}:task_timeout")
    for agent in AGENT_KEYS
    if prompt_doc.body(f"wrapup:{agent}:task_timeout")
}


def template_variables(body: str) -> set[str]:
    """Return the ``{{Name}}`` variables referenced by a prompt body."""
    return set(TEMPLATE_RE.findall(str(body or "")))


def _safe_value(value: object) -> str:
    """Return one template value with nested braces neutralised."""
    return str(value).replace("{{", "{ {").replace("}}", "} }")


def _render(body: str, values: dict[str, str]) -> str:
    """Render a template in one pass without re-expanding inserted values."""
    resolved = {str(key): _safe_value(value) for key, value in (values or {}).items()}
    return TEMPLATE_RE.sub(
        lambda match: resolved.get(match.group(1), match.group(0)),
        str(body or ""),
    )


def goals_scope_tail() -> str:
    """Return the goals-lane authorization-scope tail from the document."""
    return prompt_doc.tail("goals_scope")


def worker_traffic_tail() -> str:
    """Return the worker-lane traffic tool tail from the document."""
    return prompt_doc.tail("worker_traffic")


def render_default(agent: str, values: dict[str, str] | None = None) -> str:
    """Render one lane's default prompt with optional template values.

    Args:
        agent: Lane key (``goals``, ``planner``, ``worker``, ``mainagent``,
            ``reporter``, ``retester``).
        values: Template values keyed without braces (``Goal``, ``WorkDir``).

    Returns:
        The rendered prompt body. Unknown agents return an empty string.
    """
    key = str(agent or "").strip().lower()
    if key not in AGENT_KEYS:
        return ""
    return _render(prompt_doc.body(key), values or {})


def unknown_variables(agent: str, body: str, values: dict[str, str] | None = None) -> list[str]:
    """Return referenced variables outside the lane's catalogue.

    Args:
        agent: Lane key.
        body: Candidate prompt body.
        values: Runtime template values.

    Returns:
        Sorted unknown variable names; empty when every reference resolves.
    """
    catalogue = set(values or {}) | template_variables(render_default(agent))
    return sorted(template_variables(body) - catalogue)


def resolve_with_source(
    agent: str, override: str = "", values: dict[str, str] | None = None
) -> tuple[str, str]:
    """Return the rendered prompt plus whether the override or default won.

    Args:
        agent: Lane key.
        override: Operator-supplied body; blank uses the document default.
        values: Template values.

    Returns:
        ``(text, source)`` where ``source`` is ``"override"`` or ``"default"``.
    """
    text = str(override or "").strip()
    if text and unknown_variables(agent, text, values):
        text = ""
    if text:
        body = text
        source = "override"
    else:
        body = str(render_default(agent, values) or "").strip()
        source = "default"
    return _render(body, values or {}), source


def resolve(agent: str, override: str = "", values: dict[str, str] | None = None) -> str:
    """Return the effective prompt, preferring a non-empty override."""
    return resolve_with_source(agent, override, values)[0]


def effective_meta(agent: str, values: dict[str, str] | None = None) -> dict[str, object]:
    """Return the effective prompt with its real source and revision metadata."""
    body = ""
    try:
        from modules.loop import prompt_store

        body = prompt_store.override(agent)
    except Exception:
        body = ""
    text, source = resolve_with_source(agent, body, values)
    version = 0
    if source == "override":
        try:
            from modules.loop import prompt_store

            version = int(prompt_store.current_version(agent) or 0)
        except Exception:
            version = 0
    return {
        "text": text,
        "source": source,
        "version": version,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
    }


def effective(agent: str, values: dict[str, str] | None = None) -> str:
    """Return the prompt body honouring an operator override."""
    return str(effective_meta(agent, values)["text"])


def effective_wrapup_meta(agent: str, family: str = "per_run") -> dict[str, object]:
    """Return the effective wrap-up prompt with source/revision metadata."""
    body = ""
    try:
        from modules.loop import prompt_store

        body = prompt_store.wrapup_override(agent, family)
    except Exception:
        body = ""
    text = body or wrapup_prompt(agent, family)
    source = "override" if body.strip() else "default"
    version = 0
    if source == "override":
        try:
            from modules.loop import prompt_store

            version = int(prompt_store.current_version(f"wrapup:{agent}:{family}") or 0)
        except Exception:
            version = 0
    return {
        "text": text,
        "source": source,
        "version": version,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
    }


def artifact_tail(work_dir: str) -> str:
    """Return the artifact policy tail from the prompt document.

    Args:
        work_dir: Task or per-intent working directory.

    Returns:
        The tail with the directory substituted.
    """
    return _render(prompt_doc.tail("artifact"), {"WorkDir": str(work_dir or ".")})


def wrapup_prompt(agent: str, family: str = "per_run") -> str:
    """Return the settlement prompt for one lane and family.

    Args:
        agent: Lane key.
        family: ``per_run`` (default) or ``task_timeout``.

    Returns:
        The settlement prompt; unknown per-run lanes use the generic prompt.
    """
    key = str(agent or "").strip().lower()
    fam = str(family or "").strip().lower()
    if fam == "task_timeout":
        return prompt_doc.body(f"wrapup:{key}:task_timeout")
    return prompt_doc.body(f"wrapup:{key}:per_run") or prompt_doc.body("wrapup:generic:per_run")


def effective_wrapup(agent: str, family: str = "per_run") -> str:
    """Return the wrap-up prompt honouring an operator override."""
    return str(effective_wrapup_meta(agent, family)["text"])


__all__ = [
    "AGENT_KEYS",
    "ARTIFACT_TAIL",
    "GOALS_DEFAULT",
    "GOALS_SCOPE_TAIL",
    "MAIN_AGENT_DEFAULT",
    "PLANNER_DEFAULT",
    "PLANNER_ONESHOT",
    "REPORTER_DEFAULT",
    "RETESTER_DEFAULT",
    "TEMPLATE_RE",
    "WORKER_DEFAULT",
    "WORKER_TRAFFIC_TAIL",
    "WRAPUP_PER_RUN",
    "WRAPUP_TASK_TIMEOUT",
    "artifact_tail",
    "effective",
    "effective_meta",
    "effective_wrapup",
    "effective_wrapup_meta",
    "resolve_with_source",
    "goals_scope_tail",
    "render_default",
    "resolve",
    "template_variables",
    "unknown_variables",
    "worker_traffic_tail",
    "wrapup_prompt",
]
