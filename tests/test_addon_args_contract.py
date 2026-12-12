"""Rendering contract of the shared addon ``execute_command`` engine.

One module renders every addon command template (CLI, TUI plugin
loader, C2 surface), so its quoting and validation edges are security
boundaries: values may come from scan data or an LLM, never only from a
human typing at the prompt.
"""

from __future__ import annotations

import pytest

from core.addon_args import render_command


class TestWhitespaceCollapse:
    def test_double_space_inside_a_value_survives(self):
        """Collapsing whitespace must not touch substituted values."""
        rendered = render_command("echo {arg1}", {}, {"arg1": "a  b"})
        assert rendered == "echo 'a  b'"

    def test_prequoted_value_is_not_double_quoted(self):
        """A value that is already one quoted word stays one word."""
        rendered = render_command("echo {arg1}", {}, {"arg1": "'a b'"})
        assert rendered == "echo ''\"'\"'a b'\"'\"''"


class TestControlCharacter:
    @pytest.mark.parametrize(
        "ctx",
        [
            {"arg1": "x\nrm -rf /"},
            {"arg1": "x\x00y"},
            {"arg1": "x\ry"},
        ],
    )
    def test_control_chars_in_ctx_are_rejected(self, ctx):
        """Context values reach the shell too, so they get the same guard."""
        with pytest.raises(ValueError):
            render_command("echo {arg1}", ctx)

    def test_control_chars_in_cli_args_are_rejected(self):
        with pytest.raises(ValueError):
            render_command("echo {arg1}", {}, {"arg1": "x\nrm -rf /"})

    def test_clean_values_still_render(self):
        assert render_command("echo {arg1}", {"arg1": "safe"}) == "echo safe"


class TestQuoteClassic:
    def test_classic_values_are_quoted_for_unattended_surfaces(self):
        """Headless addons feed scan data/LLM output to the shell."""
        rendered = render_command(
            "ssh {user}@{rhost} -p {port}",
            {"user": "root; rm -rf /", "rhost": "10.0.0.5", "port": "22"},
            quote_classic=True,
        )
        assert rendered == "ssh 'root; rm -rf /'@10.0.0.5 -p 22"

    def test_classic_values_stay_raw_by_default(self):
        """Existing templates pre-quote, so the default must not change."""
        assert render_command("echo {value}", {"value": "a b"}) == "echo a b"

    def test_argument_namespace_is_always_quoted(self):
        assert render_command("echo {arg1}", {}, {"arg1": "a b; id"}) == "echo 'a b; id'"


class TestUnresolved:
    def test_unresolved_argN_drops_with_its_flag(self):
        assert render_command("tool -w {arg1} -x", {}) == "tool -x"

    def test_unresolved_classic_stays_verbatim(self):
        assert render_command("tool {target}", {}) == "tool {target}"
