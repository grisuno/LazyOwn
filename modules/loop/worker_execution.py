from __future__ import annotations

import os
import re
import shlex
import shutil
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from modules.lazy_loop import ExplorationNode

READ_ONLY_PROBES = frozenset({"nmap", "curl", "dig", "host", "whatweb", "nikto", "enum"})
PROBE_DENIED_FLAGS: dict[str, tuple[str, ...]] = {
    "nmap": ("--script", "--script-args", "--script-args-file", "-oN", "-oX", "-oS", "-oG", "-oA"),
    "curl": (
        "-T",
        "--upload-file",
        "-d",
        "--data",
        "--data-raw",
        "--data-binary",
        "--data-urlencode",
        "-F",
        "--form",
        "-o",
        "--output",
        "-O",
        "--remote-name",
        "-K",
        "--config",
        "-X",
        "--request",
    ),
}
SHELL_METACHARS = re.compile(r"[;&|`$<>()\n\r]")


def _probe_flags_denied(head: str, args: list[str]) -> bool:
    """Return True when a probe carries a flag that is not read-only.

    Args:
        head: Binary basename (``nmap``/``curl``).
        args: Arguments after the binary.

    Returns:
        True when a denied flag (or bundled short form) is present.
    """
    denied = PROBE_DENIED_FLAGS.get(head, ())
    for index, raw_arg in enumerate(args):
        arg = str(raw_arg)
        token = arg.split("=", 1)[0]
        if token in ("-o", "--output"):
            value = arg.split("=", 1)[1] if "=" in arg else (str(args[index + 1]) if index + 1 < len(args) else "")
            if value.strip() == "/dev/null":
                continue
        if arg in ("-o/dev/null", "--output=/dev/null"):
            continue
        if token in denied:
            return True
        for flag in denied:
            if len(flag) == 2 and token.startswith(flag) and token != flag:
                return True
    return False


class WorkerExecutionMixin:
    """Command execution, background jobs and persistent-shell lifecycle for a loop worker.

    Groups the mechanics of actually running a step: dispatch through the
    injected executor or the LazyOwn registry, tracked background jobs, a
    persistent bash session, alias resolution and the small admissibility
    helpers (deny constraints, auto-approval, missing binaries). Every
    method binds to the host ``Worker`` through ``self`` and relies on the
    collaborators set in ``__init__`` (``activity``, ``store``, ``shell``,
    ``_jobs``, ``_shell_session``, ``_shell_queue``).
    """

    def _start_background_job(self, command: str, intent: ExplorationNode, transcripts: list, surface: str = "") -> str:
        """Launch one guarded command as a tracked background job.

        Args:
            command: Command line resolved for the requested surface.
            intent: Intent that owns the job.
            transcripts: Transcript list folded at intent finish.
            surface: Explicit ``lazyown``/``shell`` surface; shell jobs run
                argv-only with ``shell=False`` and lazyown jobs use the cmd2
                verb runner instead of the host bash.

        Returns:
            The model-facing acknowledgment with the job id.
        """
        from modules.lazy_loop import _now

        job_id = f"job_{len(self._jobs) + 1}"
        entry: dict = {"id": job_id, "command": command, "output": [], "done": False, "result": "", "ts": _now()}
        resolved = str(surface or "").strip().lower()
        if resolved not in ("lazyown", "shell"):
            try:
                from modules.loop.command_surface import resolve_tool_command

                resolved = resolve_tool_command(command, resolved).surface or "shell"
            except Exception:
                resolved = "shell"

        def _work() -> None:
            try:
                if resolved == "shell":
                    from modules.auto_registry import execute_argv_streaming
                    from modules.loop.command_surface import shell_argv

                    argv, refusal = shell_argv(command)
                    if refusal:
                        entry["result"] = f"execution failed: shell surface refused: {refusal}"
                    else:
                        entry["result"] = execute_argv_streaming(argv, on_output=entry["output"].append)
                else:
                    shell_obj = getattr(self, "shell", None)
                    if shell_obj is None:
                        entry["result"] = "execution failed: LazyOwn verb needs a shell context for a background job"
                    else:
                        from modules.auto_registry import execute_shell_verb

                        entry["result"] = execute_shell_verb(shell_obj, command, on_output=entry["output"].append)
            except Exception as exc:
                entry["result"] = f"execution failed: {exc}"
            finally:
                entry["done"] = True

        thread = threading.Thread(target=_work, daemon=True, name=job_id)
        entry["thread"] = thread
        self._jobs[job_id] = entry
        thread.start()
        self.activity.emit(
            self.name, "job", f"{job_id} started in background: {command[:160]}", intent_id=intent.node_id
        )
        transcripts.append((command, f"[background {job_id}] started"))
        return (
            f"[SYSTEM] background job {job_id} started. Poll it with job_status('{job_id}') and job_output('{job_id}')."
        )

    def _open_shell_session(self, intent: ExplorationNode) -> str:
        """Start a persistent bash session for the agentic loop.

        The child shell never inherits secret-bearing variables (LLM keys,
        cloud credentials, vault passwords): a target-induced ``env`` would
        otherwise dump them into untrusted output. Operators can keep
        specific names with ``loop_env_passthrough`` or disable the scrub
        with ``loop_scrub_secret_env``.
        """
        import os
        import queue as _queue
        import subprocess

        process = self._shell_session
        if process is not None and process.poll() is None:
            return "shell session already open"
        environment = {**os.environ, "PS1": "", "TERM": "dumb", "LAZYOWN_AUTONOMOUS": "1"}
        payload: dict = {}
        try:
            from core.config import load_payload

            loaded = load_payload()
            if isinstance(loaded, dict):
                payload = loaded
        except Exception as exc:
            self.activity.emit(
                self.name,
                "warning",
                f"payload unreadable ({type(exc).__name__}); scrubbing secrets by default",
                intent_id=intent.node_id,
            )
        if payload.get("loop_scrub_secret_env", True):
            try:
                from core.secret_env import scrubbed_environment

                keep = payload.get("loop_env_passthrough") or ()
                environment = scrubbed_environment(environment, keep=keep)
            except Exception as exc:
                return f"shell unavailable: secret environment scrub failed ({type(exc).__name__}: {exc})"
        self._shell_session = subprocess.Popen(  # noqa: S603 - fixed argv
            ["bash"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True,
            env=environment,
        )
        self._shell_queue = _queue.Queue()

        def _reader() -> None:
            session = self._shell_session
            try:
                if session is not None and session.stdout is not None:
                    for line in session.stdout:
                        self._shell_queue.put(line)
            except Exception:
                return

        threading.Thread(target=_reader, daemon=True, name="shell-reader").start()
        self.activity.emit(self.name, "shell", "persistent shell session opened (bash)", intent_id=intent.node_id)
        return "shell session open; run commands with shell_send(command)"

    def _send_shell(self, command: str, intent: ExplorationNode, timeout_sec: float = 30.0) -> str:
        """Run one guarded command inside the persistent shell session."""
        import os
        import queue as _queue
        import secrets
        import time as _time

        process = self._shell_session
        queue_obj = self._shell_queue
        if process is None or process.stdin is None or queue_obj is None:
            return "no shell session; call shell_open first"
        refusal = self._agent_preflight(intent, command)
        if refusal:
            return refusal
        marker = f"__LAZY_DONE_{os.getpid()}_{_time.time_ns()}_{secrets.token_hex(8)}__"
        try:
            process.stdin.write(f"{command}\nprintf '\\n%s\\n' {marker}\n")
            process.stdin.flush()
        except OSError as exc:
            return f"shell write failed: {exc}"
        deadline = _time.monotonic() + max(1.0, float(timeout_sec or 30.0))
        lines: list[str] = []
        while _time.monotonic() < deadline:
            remaining = max(0.05, min(0.5, deadline - _time.monotonic()))
            try:
                line = queue_obj.get(timeout=remaining)
            except _queue.Empty:
                continue
            if line.strip() == marker:
                output = "".join(lines)[-4000:]
                self.activity.emit(
                    self.name, "shell", f"$ {command[:160]} -> {len(output)} chars", intent_id=intent.node_id
                )
                return output or "(no output)"
            lines.append(line)
        return "timeout waiting for shell output; partial:\n" + "".join(lines)[-2000:]

    def _close_shell_session(self) -> None:
        """Terminate the persistent shell session, if any."""
        import os
        import signal

        process = self._shell_session
        self._shell_session = None
        self._shell_queue = None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except Exception:
            pass
        try:
            process.wait(timeout=2)
        except Exception:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass
        self.activity.emit(self.name, "shell", "persistent shell session closed", intent_id=0)

    def _denied(self, command: str) -> str:
        """Return matching worker-scope deny constraint text or empty string."""
        lowered = (command or "").lower()
        record = self.store.get(self.task_id) or {}
        for item in record.get("constraints", []) or []:
            if str((item or {}).get("scope", "both") or "both") not in ("worker", "both"):
                continue
            if (item or {}).get("type") == "deny" and str(item.get("text", "")).lower() in lowered:
                return str(item.get("text"))
        return ""

    def _auto_approve(self, command: str) -> bool:
        """Auto-approve single read-only probes, hold everything else.

        Only a plain argv line whose head is a known read-only probe (or a
        routable shell verb) is auto-approved. Any shell metacharacter
        disables it: ``nmap x; rm -rf /`` starts like a probe but is not one.
        Binary resolution uses the operator ``PATH`` (``shutil.which``): a
        probe installed anywhere on it, including outside the working
        directory, is eligible; only one resolving inside the working
        directory is rejected.
        """
        text = (command or "").strip()
        if not text or SHELL_METACHARS.search(text):
            return False
        try:
            argv = shlex.split(text)
        except ValueError:
            return False
        if not argv:
            return False
        head = os.path.basename(argv[0])
        if head in READ_ONLY_PROBES:
            if _probe_flags_denied(head, argv[1:]):
                return False
            resolved = shutil.which(head) or ""
            if not resolved:
                return False
            try:
                if Path(resolved).resolve().is_relative_to(Path.cwd().resolve()):
                    return False
            except (OSError, ValueError):
                return False
            return True
        try:
            from modules.auto_registry import is_shell_verb as _is_auto_verb
        except Exception:
            return False
        return _is_auto_verb(text)

    def _missing_tool(self, command: str) -> str:
        """Return the binary a probe needs but the host lacks, else ''.

        Automation verbs run through the shell and their tooling was
        already gated by the registry, so only raw bash probes are
        preflighted here. A recorded replay has no host tooling to check.
        """
        if self._replay_active():
            return ""
        try:
            from modules.auto_registry import is_routable_command, missing_binary

            if is_routable_command(command):
                return ""
            return missing_binary(command)
        except Exception:
            return ""

    def _run(self, command: str, executor, surface: str = "") -> str:
        """Execute one command and bind the outcome to the execution ledger.

        Args:
            command: Command line to execute.
            executor: Worker executor or injected callable.
            surface: Optional explicit ``lazyown``/``shell`` surface.

        Returns:
            Captured output or an execution-error/refusal transcript.
        """
        output = self._dispatch(command, executor, surface=surface)
        try:
            from modules import lazy_taint

            signals = lazy_taint.scan_and_taint(
                str(getattr(self, "task_id", "") or ""), str(output or ""), "worker_output"
            )
            if signals:
                self.activity.emit(
                    self.name,
                    "taint",
                    f"target output carries agent-directed text ({', '.join(s.signal_id for s in signals)}); next call escalated",
                    intent_id=getattr(getattr(self, "_active_intent", None), "node_id", 0),
                )
        except Exception:
            pass
        try:
            from modules import execution_integrity

            target = ""
            try:
                target = (
                    str(self._target_for(self._active_intent) or "") if getattr(self, "_active_intent", None) else ""
                )
            except Exception:
                target = ""
            execution_integrity.record_execution(
                command,
                tool=f"worker_{str(surface or 'auto').strip().lower() or 'auto'}",
                source="loop",
                ok=not str(output or "").startswith("execution failed:"),
                output=str(output or ""),
                task_id=str(getattr(self, "task_id", "") or ""),
                target=target,
            )
        except Exception:
            pass
        return output

    def _dispatch(self, command: str, executor, surface: str = "") -> str:
        """Execute command through the requested surface or legacy executor.

        Args:
            command: Command line to execute.
            executor: Loop executor built by :func:`lazy_runner.build_executor`
                (may expose ``execute_surface``), injected test callable, or
                ``None``.
            surface: Optional explicit ``lazyown``/``shell`` surface. When
                present, the shell path never invokes a host shell string:
                it runs validated argv with ``shell=False``.

        Returns:
            Captured command output or an execution-error/refusal transcript.
        """
        resolved = str(surface or "").strip().lower()
        execute_surface = getattr(executor, "execute_surface", None)
        if resolved == "install":
            from modules.loop.command_surface import resolve_command

            decision = resolve_command(command, "install")
            if not decision.ok:
                return f"execution failed: {decision.blocked}"
            if callable(execute_surface):
                try:
                    return str(execute_surface(command, "install") or "")
                except Exception as exc:
                    return f"execution failed: {exc}"
            from modules.auto_registry import execute_argv_streaming

            return execute_argv_streaming(list(decision.argv))
        if resolved == "shell":
            from modules.loop.command_surface import resolve_command

            decision = resolve_command(command, "shell")
            if not decision.ok:
                return f"execution failed: {decision.blocked}"
            if callable(execute_surface):
                try:
                    return str(execute_surface(command, "shell") or "")
                except Exception as exc:
                    return f"execution failed: {exc}"
            if executor is not None:
                try:
                    return str(executor(command) or "")
                except Exception as exc:
                    return f"execution failed: {exc}"
            from modules.loop.command_surface import execute_shell_argv

            return execute_shell_argv(command)
        if resolved == "lazyown":
            from modules.loop.command_surface import resolve_command

            decision = resolve_command(command, "lazyown")
            if not decision.ok:
                return f"execution failed: {decision.blocked}"
            if callable(execute_surface):
                try:
                    return str(execute_surface(command, "lazyown") or "")
                except Exception as exc:
                    return f"execution failed: {exc}"
            if executor is not None:
                try:
                    return str(executor(command) or "")
                except Exception as exc:
                    return f"execution failed: {exc}"
            if (command or "").startswith("custom tool "):
                try:
                    from modules.custom_tools import run_custom_tool_line

                    return run_custom_tool_line(command)
                except Exception as exc:
                    return f"execution failed: {exc}"
            if getattr(self, "shell", None) is not None:
                try:
                    from modules.auto_registry import execute_shell_verb as _shell_verb
                    from modules.auto_registry import is_routable_command as _routable

                    if _routable(command):
                        return _shell_verb(self.shell, command)
                except Exception as exc:
                    return f"execution failed: {exc}"
            return (
                "execution failed: LazyOwn verb needs a shell context "
                f"(run via auto_loop or lazy_loop from the shell): {command[:120]}"
            )
        if (command or "").startswith("custom tool "):
            if executor is not None:
                try:
                    return str(executor(command) or "")
                except Exception as exc:
                    return f"execution failed: {exc}"
            try:
                from modules.custom_tools import run_custom_tool_line

                return run_custom_tool_line(command)
            except Exception as exc:
                return f"execution failed: {exc}"
        try:
            from modules.auto_registry import is_routable_command as _routable

            routable = _routable(command)
        except Exception:
            routable = False
        if routable:
            if executor is not None:
                try:
                    return str(executor(command) or "")
                except Exception as exc:
                    return f"execution failed: {exc}"
            if getattr(self, "shell", None) is not None:
                try:
                    from modules.auto_registry import execute_shell_verb as _shell_verb

                    return _shell_verb(self.shell, command)
                except Exception as exc:
                    return f"execution failed: {exc}"
            return (
                "execution failed: automation verb needs a shell context "
                f"(run via auto_loop or lazy_loop from the shell): {command[:120]}"
            )
        try:
            if executor is not None:
                result = executor(command)
                return str(result or "")
            from modules.auto_registry import execute_streaming as _stream

            return _stream(command)
        except Exception as exc:
            return f"execution failed: {exc}"

    def _resolved_command(self, command: str) -> str:
        """Expand the first-token shell alias so checks see through it."""
        from utils import resolve_alias

        return resolve_alias(self.shell, command)
