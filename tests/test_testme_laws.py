"""Formal laws over pure LazyOwn module functions, checked by the testme kernel.

Each law extracts the function under test verbatim from its module, so the
property is proven against the shipped implementation. They formalise
properties that the example-based pytest suite only samples today:
``render_bootstrap`` (tests/test_virtualbox_migrations.py) and
``final_directive`` (tests/test_loop_deadline_settle.py).

Laws over functions that can be imported directly live as ``@law`` items in
tests/test_testme_law_imports.py.

Run with ``pytest --testme tests/test_testme_laws.py`` on Python 3.13+ with
``testme-lean`` installed and a Lean 4 toolchain (``TESTME_LEAN_DIR`` when the
Lean project is not the bundled one).
"""

from __future__ import annotations

from tests._testme_laws import check_law, module_slice

BOF_DELIVERY_MODULE = "modules/bof_delivery.py"
DEADLINE_MODULE = "modules/loop/deadline.py"
OS_INFER_MODULE = "modules/lazy_osinfer.py"
OPS_COMMANDS_MODULE = "cli/ops_commands.py"
VIRTUALBOX_MODULE = "modules/virtualbox_migrations.py"


def test_final_directive_states_final_round() -> None:
    """The final-round directive always names the final round."""
    check_law(
        "final_directive_states_final_round",
        "True",
        "'FINAL ROUND' in final_directive()",
        "rfl",
        module_slice(DEADLINE_MODULE, "final_directive"),
    )


def test_render_bootstrap_echo_header() -> None:
    """The WS1 bootstrap batch always starts from the echo-off header."""
    check_law(
        "render_bootstrap_echo_header",
        "True",
        "'@echo off' in render_bootstrap()",
        "rfl",
        module_slice(VIRTUALBOX_MODULE, "render_bootstrap"),
    )


def test_render_bootstrap_provisions_ws1() -> None:
    """The WS1 bootstrap batch always runs the provisioning script."""
    check_law(
        "render_bootstrap_provisions_ws1",
        "True",
        "'provision-ws1.ps1' in render_bootstrap()",
        "rfl",
        module_slice(VIRTUALBOX_MODULE, "render_bootstrap"),
    )


def test_human_size_bytes() -> None:
    """Sizes below one KiB render as the byte count."""
    check_law(
        "human_size_bytes",
        "True",
        "_human_size(1023) == '1023B'",
        "rfl",
        module_slice(OPS_COMMANDS_MODULE, "_human_size"),
    )


def test_human_size_kibibytes() -> None:
    """Sizes below one MiB render as whole KiB."""
    check_law(
        "human_size_kibibytes",
        "True",
        "_human_size(2048) == '2K'",
        "rfl",
        module_slice(OPS_COMMANDS_MODULE, "_human_size"),
    )


def test_human_size_mibibytes() -> None:
    """Sizes of one MiB and above render as whole MiB."""
    check_law(
        "human_size_mibibytes",
        "True",
        "_human_size(3 * 1024 * 1024) == '3M'",
        "rfl",
        module_slice(OPS_COMMANDS_MODULE, "_human_size"),
    )


def test_add_keeps_the_first_part() -> None:
    """The first part is returned without the delimiter."""
    check_law(
        "add_first_part",
        "True",
        "add('a', '-', 0) == 'a'",
        "rfl",
        module_slice("utils.py", "add"),
    )


def test_add_prefixes_later_parts() -> None:
    """Later parts get the delimiter in front."""
    check_law(
        "add_later_part",
        "True",
        "add('a', '-', 1) == '-a'",
        "rfl",
        module_slice("utils.py", "add"),
    )


def test_desktop_bof_windows() -> None:
    """A windows beacon gets the Windows desktop BOF."""
    check_law(
        "desktop_bof_windows",
        "True",
        "desktop_bof_for_client('windows') == 'desktop_vnc'",
        "rfl",
        module_slice(BOF_DELIVERY_MODULE, "desktop_bof_for_client"),
    )


def test_desktop_bof_linux() -> None:
    """Every non-windows platform gets the Linux desktop BOF."""
    check_law(
        "desktop_bof_linux",
        "True",
        "desktop_bof_for_client('linux_beacon') == 'desktop_vnc_linux'",
        "rfl",
        module_slice(BOF_DELIVERY_MODULE, "desktop_bof_for_client"),
    )


def test_desktop_bof_empty() -> None:
    """An empty platform defaults to the Linux desktop BOF."""
    check_law(
        "desktop_bof_empty",
        "True",
        "desktop_bof_for_client('') == 'desktop_vnc_linux'",
        "rfl",
        module_slice(BOF_DELIVERY_MODULE, "desktop_bof_for_client"),
    )


MERGE_OS_PROOF = (
    "simp [«{name}:ensures/0», merge_os, OS_LINUX, OS_WINDOWS, OS_UNKNOWN, Value.truthy] <;> rfl"
)


def test_merge_os_confident_wins() -> None:
    """A confident new hint overrides the current one."""
    name = "merge_os_confident_wins"
    check_law(
        name,
        "True",
        "merge_os('linux', 'windows') == 'windows'",
        MERGE_OS_PROOF.format(name=name),
        module_slice(OS_INFER_MODULE, "merge_os"),
    )


def test_merge_os_keeps_current() -> None:
    """An empty new hint keeps a confident current value."""
    name = "merge_os_keeps_current"
    check_law(
        name,
        "True",
        "merge_os('windows', '') == 'windows'",
        MERGE_OS_PROOF.format(name=name),
        module_slice(OS_INFER_MODULE, "merge_os"),
    )


def test_merge_os_fills_unknown() -> None:
    """An empty current value adopts the new confident hint."""
    name = "merge_os_fills_unknown"
    check_law(
        name,
        "True",
        "merge_os('', 'linux') == 'linux'",
        MERGE_OS_PROOF.format(name=name),
        module_slice(OS_INFER_MODULE, "merge_os"),
    )


def test_merge_os_unknown_stays() -> None:
    """Two empty hints stay unknown."""
    name = "merge_os_unknown_stays"
    check_law(
        name,
        "True",
        "merge_os('', '') == ''",
        MERGE_OS_PROOF.format(name=name),
        module_slice(OS_INFER_MODULE, "merge_os"),
    )
