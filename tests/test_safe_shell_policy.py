"""Tests for the shell-operator policy resolver and run_command wiring."""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.safe_exec import CommandInjectionError, resolve_shell_policy  # noqa: E402


class TestResolveShellPolicy:
    def test_no_operators_yields_list_argv(self):
        argv, use_shell = resolve_shell_policy("searchsploit tomcat9 -j")
        assert argv == ["searchsploit", "tomcat9", "-j"]
        assert use_shell is False

    def test_quoting_respected_without_shell(self):
        argv, use_shell = resolve_shell_policy("echo 'a b' c")
        assert argv == ["echo", "a b", "c"]
        assert use_shell is False

    def test_operators_yield_shell_true(self):
        for command in (
            "echo hi | tr a-z A-Z",
            "ls > /tmp/f",
            "a && b",
            "a; b",
            "echo $(id)",
            "echo `id`",
        ):
            _argv, use_shell = resolve_shell_policy(command)
            assert use_shell is True, command

    def test_empty_yields_no_shell(self):
        argv, use_shell = resolve_shell_policy("")
        assert argv == []
        assert use_shell is False

    def test_null_byte_rejected(self):
        with pytest.raises(CommandInjectionError):
            resolve_shell_policy("echo\x00evil")

    def test_oversized_rejected(self):
        from core.safe_exec import _MAX_COMMAND_LENGTH

        with pytest.raises(ValueError):
            resolve_shell_policy("x" * (_MAX_COMMAND_LENGTH + 1))

    def test_shell_path_is_auditable(self, caplog):
        import logging

        with caplog.at_level(logging.DEBUG, logger="core.safe_exec"):
            resolve_shell_policy("echo hi | wc -l")
        assert any("shell=True" in record.message for record in caplog.records)


class TestRunCommandWiring:
    def test_external_tool_with_args_streams_verbatim(self):
        import lazyown

        class Fake:
            def __init__(self):
                self.output = ""

        fake = Fake()
        lazyown.LazyOwnShell.run_command(fake, "printf 'verbatim line\\n'")
        assert fake.output == "verbatim line\n"

    def test_pipe_path_runs_through_shell(self):
        import lazyown

        class Fake:
            def __init__(self):
                self.output = ""

        fake = Fake()
        lazyown.LazyOwnShell.run_command(fake, "echo hi | tr a-z A-Z")
        assert "HI" in fake.output

    def test_argv_sequence_runs_as_list_form(self):
        import lazyown

        class Fake:
            def __init__(self):
                self.output = ""

        fake = Fake()
        lazyown.LazyOwnShell.run_command(fake, ["python3", "-c", "print('argv ok')"])
        assert "argv ok" in fake.output

    def test_argv_sequence_keeps_argument_boundaries(self):
        import lazyown

        class Fake:
            def __init__(self):
                self.output = ""

        fake = Fake()
        lazyown.LazyOwnShell.run_command(fake, ["python3", "-c", "import sys; print(sys.argv[1])", "two words"])
        assert "two words" in fake.output

    def test_stderr_streams_without_deadlock(self):
        import lazyown

        class Fake:
            def __init__(self):
                self.output = ""

        fake = Fake()
        script = "import sys; print('out1'); print('err-boom', file=sys.stderr)"
        lazyown.LazyOwnShell.run_command(fake, f'python3 -c "{script}"')
        assert "out1" in fake.output
        assert "err-boom" in fake.output
