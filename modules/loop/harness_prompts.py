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


def _render(body: str, values: dict[str, str]) -> str:
    text = str(body or "")
    for key, value in values.items():
        token = "{{" + str(key) + "}}"
        if token in text:
            text = text.replace(token, str(value))
    return text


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


def resolve(agent: str, override: str = "", values: dict[str, str] | None = None) -> str:
    """Return the effective prompt, preferring a non-empty override.

    Args:
        agent: Lane key.
        override: Operator-supplied body; blank uses the document default.
        values: Template values.

    Returns:
        The rendered prompt, falling back to default when the override is
        blank, references a variable outside the lane catalogue, or renders
        empty.
    """
    text = str(override or "").strip()
    if text and unknown_variables(agent, text, values):
        text = ""
    body = text or str(render_default(agent, values) or "").strip()
    return _render(body, values or {})


def effective(agent: str, values: dict[str, str] | None = None) -> str:
    """Return the prompt body honouring an operator override.

    The override is read from :mod:`modules.loop.prompt_store` at call time
    so edits take effect on the next round without a restart. A missing
    store degrades to the document default.

    Args:
        agent: Lane key.
        values: Template values.

    Returns:
        The effective rendered prompt body.
    """
    body = ""
    try:
        from modules.loop import prompt_store

        body = prompt_store.override(agent)
    except Exception:
        body = ""
    return resolve(agent, body, values)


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
    """Return the wrap-up prompt honouring an operator override.

    Args:
        agent: Lane key.
        family: ``per_run`` or ``task_timeout``.

    Returns:
        The override when set, otherwise the document wrap-up prompt.
    """
    body = ""
    try:
        from modules.loop import prompt_store

        body = prompt_store.wrapup_override(agent, family)
    except Exception:
        body = ""
    return body or wrapup_prompt(agent, family)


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
    "effective_wrapup",
    "goals_scope_tail",
    "render_default",
    "resolve",
    "template_variables",
    "unknown_variables",
    "worker_traffic_tail",
    "wrapup_prompt",
]
