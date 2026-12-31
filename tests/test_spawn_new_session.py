"""Spawn sites isolate children in their own session for killpg fencing."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = (
    "core/process.py",
    "modules/command_executor.py",
    "modules/exploitgym_gym.py",
    "modules/winbox_gym.py",
    "modules/bitm_engine.py",
    "skills/mcp_tools/daemon.py",
    "cli/commands/pivoting.py",
    "skills/hermes-lazyown/executor.py",
)


def test_every_popen_in_execution_paths_starts_new_session():
    offenders: list[str] = []
    for rel in FILES:
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name != "Popen":
                continue
            keywords = {kw.arg: kw.value for kw in node.keywords}
            flag = keywords.get("start_new_session")
            interactive_tee = (
                rel == "modules/command_executor.py" and isinstance(flag, ast.Name) and flag.id == "detached"
            )
            if not interactive_tee and not (isinstance(flag, ast.Constant) and flag.value is True):
                offenders.append(f"{rel}:{node.lineno}")
            preexec = keywords.get("preexec_fn")
            if isinstance(preexec, ast.Attribute) and preexec.attr == "setpgrp":
                offenders.append(f"{rel}:{node.lineno} preexec_fn=setpgrp")
    assert offenders == []
