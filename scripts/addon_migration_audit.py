"""Static audit that classifies CLI ``do_*`` commands for addon migration.

This read-only tool performs an AST pass over every ``cli/commands/*.py``
module and classifies each ``do_*`` command into one of three migration
buckets used by the ``do_* -> lazyaddons`` migration:

``thin_wrapper``
    A short command whose body is a single shell-out to an external binary
    via ``self.cmd``/``run_command`` with no interactive prompts, no
    ``subprocess``/``open`` calls, and no loops. Eligible for full
    conversion to a ``lazyaddons/<name>.yaml`` that replaces the method.
    "Short" means at most ``THIN_WRAPPER_MAX_LOGICAL_LINES`` (15) logical
    lines: one shell-out plus the few guards that locate the binary and
    shape its arguments. Past that budget the method usually carries its
    own control flow, so it is classified ``complex`` for a human review
    instead of an automatic conversion.

``interactive_shellout``
    A command that reads operator input through ``input``/``getpass`` and
    then shells out. Eligible for a dual-surface conversion: the original
    interactive method stays and a headless ``<name>_headless`` addon is
    added alongside it.

``complex``
    Anything else. Left as Python code; it feeds the god-object
    decomposition mission instead.

The result is written to ``sessions/addon_migration_ledger.json`` and is the
single source of truth for the migration batches. The script never imports
the framework and never mutates any file other than the ledger.
"""

from __future__ import annotations

import argparse
import ast
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
COMMANDS_DIR = REPO_ROOT / "cli" / "commands"
CATEGORIES_PATH = REPO_ROOT / "modules" / "categories.py"
LEDGER_PATH = REPO_ROOT / "sessions" / "addon_migration_ledger.json"
RATCHET_PATH = REPO_ROOT / "config" / "addon_migration_ratchet.json"
ADDONS_DIR = REPO_ROOT / "lazyaddons"

THIN_WRAPPER_MAX_LOGICAL_LINES = 15
COMMAND_PREFIX = "do_"

SHELL_RUNNER_NAMES = frozenset({"cmd", "run_command"})
INTERNAL_RUNNER_NAMES = frozenset({"onecmd", "onecmd_plus_hooks"})
INPUT_CALL_NAMES = frozenset({"input", "getpass"})
GUARD_CALL_NAMES = frozenset({"check_rhost", "check_lhost", "check_lport"})
DISQUALIFYING_CALL_NAMES = frozenset({"subprocess", "open", "Popen"})
BRANCH_NODE_TYPES = (ast.If, ast.Try, ast.Match, ast.With, ast.AsyncWith)
SINGLE_RUNNER_COUNT = 1

BUCKET_THIN = "thin_wrapper"
BUCKET_INTERACTIVE = "interactive_shellout"
BUCKET_COMPLEX = "complex"


@dataclass
class CommandRecord:
    """One classified ``do_*`` command and the facts needed to migrate it."""

    module: str
    class_name: str
    command: str
    bucket: str
    logical_lines: int
    category: str | None
    shell_binaries: list[str] = field(default_factory=list)
    param_keys: list[str] = field(default_factory=list)
    guards: list[str] = field(default_factory=list)
    has_input: bool = False
    has_subprocess: bool = False
    has_loops: bool = False
    has_file_io: bool = False
    chains_internal: bool = False
    passthrough_line: bool = False
    lossless_replace: bool = False


def _logical_line_count(node: ast.AST) -> int:
    """Return the count of non-blank source statements inside a function body."""
    lines: set[int] = set()
    for child in ast.walk(node):
        line_number = getattr(child, "lineno", None)
        if isinstance(line_number, int):
            lines.add(line_number)
    return len(lines)


def _call_name(call: ast.Call) -> str | None:
    """Return the simple callable name for a call node, or None."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _format_source(node: ast.AST, source: str) -> str:
    """Return the verbatim source slice for a node when available."""
    try:
        segment = ast.get_source_segment(source, node)
    except (ValueError, TypeError):
        segment = None
    return segment or ""


def _module_string_constants(tree: ast.Module) -> dict[str, str]:
    """Return module-level ``NAME = "literal"`` string assignments by name."""
    constants: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not (isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                constants[target.id] = node.value.value
    return constants


def _extract_category(func: ast.FunctionDef, source: str, constants: dict[str, str]) -> str | None:
    """Return the category of a ``with_category`` decorator, resolving names."""
    for decorator in func.decorator_list:
        if not isinstance(decorator, ast.Call):
            continue
        name = _call_name(decorator)
        if name != "with_category":
            continue
        if not decorator.args:
            continue
        argument = decorator.args[0]
        if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
            return argument.value
        if isinstance(argument, ast.Name) and argument.id in constants:
            return constants[argument.id]
        return _format_source(argument, source)
    return None


def _first_shell_binary(call: ast.Call) -> str | None:
    """Return the first shell token passed to a runner call, or None."""
    if not call.args:
        return None
    first = call.args[0]
    text = ""
    if isinstance(first, ast.JoinedStr):
        for value in first.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                text += value.value
            else:
                break
    elif isinstance(first, ast.Constant) and isinstance(first.value, str):
        text = first.value
    stripped = text.strip()
    if not stripped:
        return None
    return stripped.split()[0]


def _runner_passes_line(call: ast.Call) -> bool:
    """Return whether a runner call interpolates the raw ``line`` argument.

    A command that appends the unparsed operator line to the shell string
    cannot be replaced by an addon without a behaviour change: the addon
    argument layer reinterprets ``--flag value`` pairs, which the original
    passed through verbatim. Such commands are not lossless to replace.
    """
    if not call.args:
        return False
    first = call.args[0]
    if not isinstance(first, ast.JoinedStr):
        return False
    for value in first.values:
        if isinstance(value, ast.FormattedValue) and isinstance(value.value, ast.Name):
            if value.value.id == "line":
                return True
    return False


def _param_key(subscript_or_call: ast.AST) -> str | None:
    """Return a payload key from ``self.params[key]`` or ``self.params.get(key)``."""
    if isinstance(subscript_or_call, ast.Subscript):
        value = subscript_or_call.value
        if (
            isinstance(value, ast.Attribute)
            and value.attr == "params"
            and isinstance(subscript_or_call.slice, ast.Constant)
            and isinstance(subscript_or_call.slice.value, str)
        ):
            return subscript_or_call.slice.value
    if isinstance(subscript_or_call, ast.Call):
        func = subscript_or_call.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "get"
            and isinstance(func.value, ast.Attribute)
            and func.value.attr == "params"
            and subscript_or_call.args
            and isinstance(subscript_or_call.args[0], ast.Constant)
            and isinstance(subscript_or_call.args[0].value, str)
        ):
            return subscript_or_call.args[0].value
    return None


def _count_shell_runners(node: ast.AST) -> int:
    """Return how many shell runner calls (``cmd``/``run_command``) live under node."""
    count = 0
    for child in ast.walk(node):
        if isinstance(child, ast.Call) and _call_name(child) in SHELL_RUNNER_NAMES:
            count += 1
    return count


def _uses_line(func: ast.FunctionDef) -> bool:
    """Return whether the command body references its raw ``line`` argument."""
    for child in ast.walk(func):
        if isinstance(child, ast.Name) and child.id == "line":
            return True
    return False


def _is_single_runner_statement(func: ast.FunctionDef) -> bool:
    """Return whether the body is exactly one bare shell runner call.

    Prints, helper calls, assignments or any other statement cannot be
    reproduced by a YAML addon, so a command with more than one statement
    is never a lossless replacement even when it only shells out once.
    """
    statements = [
        statement
        for statement in func.body
        if not (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant))
    ]
    if len(statements) != 1:
        return False
    only = statements[0]
    return (
        isinstance(only, ast.Expr) and isinstance(only.value, ast.Call) and _call_name(only.value) in SHELL_RUNNER_NAMES
    )


def _has_branching(func: ast.FunctionDef) -> bool:
    """Return whether the command body contains any branching or error handling."""
    for child in ast.walk(func):
        if isinstance(child, BRANCH_NODE_TYPES):
            return True
    return False


def _analyse_function(func: ast.FunctionDef, source: str) -> dict[str, object]:
    """Collect the structural facts needed to bucket one command."""
    shell_binaries: list[str] = []
    param_keys: set[str] = set()
    guards: set[str] = set()
    has_input = False
    has_subprocess = False
    has_loops = False
    has_file_io = False
    chains_internal = False
    passthrough_line = False

    for child in ast.walk(func):
        if isinstance(child, (ast.For, ast.While, ast.AsyncFor)):
            has_loops = True
        if isinstance(child, (ast.Subscript, ast.Call)):
            key = _param_key(child)
            if key is not None:
                param_keys.add(key)
        if isinstance(child, ast.Call):
            name = _call_name(child)
            if name in INPUT_CALL_NAMES:
                has_input = True
            if name in GUARD_CALL_NAMES:
                guards.add(name)
            if name in INTERNAL_RUNNER_NAMES:
                chains_internal = True
            if name in SHELL_RUNNER_NAMES:
                binary = _first_shell_binary(child)
                if binary is not None:
                    shell_binaries.append(binary)
                if _runner_passes_line(child):
                    passthrough_line = True
            if name in DISQUALIFYING_CALL_NAMES:
                if name == "open":
                    has_file_io = True
                else:
                    has_subprocess = True
            func_node = child.func
            if isinstance(func_node, ast.Attribute) and isinstance(func_node.value, ast.Name):
                if func_node.value.id == "subprocess":
                    has_subprocess = True

    return {
        "shell_binaries": sorted(set(shell_binaries)),
        "param_keys": sorted(param_keys),
        "guards": sorted(guards),
        "has_input": has_input,
        "has_subprocess": has_subprocess,
        "has_loops": has_loops,
        "has_file_io": has_file_io,
        "chains_internal": chains_internal,
        "passthrough_line": passthrough_line,
        "runner_count": _count_shell_runners(func),
        "uses_line": _uses_line(func),
        "has_branching": _has_branching(func),
        "single_runner_statement": _is_single_runner_statement(func),
    }


def _classify(facts: dict[str, object], logical_lines: int) -> str:
    """Return the migration bucket for one command from its structural facts."""
    shell_binaries = facts["shell_binaries"]
    if facts["has_input"]:
        if shell_binaries and not facts["has_file_io"]:
            return BUCKET_INTERACTIVE
        return BUCKET_COMPLEX
    if (
        logical_lines <= THIN_WRAPPER_MAX_LOGICAL_LINES
        and shell_binaries
        and not facts["has_subprocess"]
        and not facts["has_file_io"]
        and not facts["has_loops"]
        and not facts["chains_internal"]
    ):
        return BUCKET_THIN
    return BUCKET_COMPLEX


def _is_lossless_replace(bucket: str, facts: dict[str, object]) -> bool:
    """Return whether an addon can replace the command with no behaviour change.

    A replacement is only lossless when the command is a thin wrapper, does
    not reinterpret the raw operator line, has no guards, branches, loops or
    extra side calls, and performs exactly one shell-out. Anything richer
    keeps its Python method and may still get a headless twin addon.

    Args:
        bucket: Migration bucket of the command.
        facts: Structural facts from :func:`_analyse_function`.

    Returns:
        True when full replacement preserves every observable behaviour.
    """
    return (
        bucket == BUCKET_THIN
        and not facts["passthrough_line"]
        and not facts["uses_line"]
        and not facts["has_branching"]
        and not facts["guards"]
        and int(facts["runner_count"]) == SINGLE_RUNNER_COUNT
        and len(facts["shell_binaries"]) == SINGLE_RUNNER_COUNT
        and bool(facts["single_runner_statement"])
    )


def audit_module(path: Path, shared_categories: dict[str, str]) -> list[CommandRecord]:
    """Classify every ``do_*`` command defined in one commands module."""
    source = path.read_text(encoding="utf-8", errors="ignore")
    tree = ast.parse(source)
    constants = {**shared_categories, **_module_string_constants(tree)}
    records: list[CommandRecord] = []
    for class_node in ast.walk(tree):
        if not isinstance(class_node, ast.ClassDef):
            continue
        for item in class_node.body:
            if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not item.name.startswith(COMMAND_PREFIX):
                continue
            facts = _analyse_function(item, source)
            logical_lines = _logical_line_count(item)
            bucket = _classify(facts, logical_lines)
            records.append(
                CommandRecord(
                    module=path.name,
                    class_name=class_node.name,
                    command=item.name[len(COMMAND_PREFIX) :],
                    bucket=bucket,
                    logical_lines=logical_lines,
                    category=_extract_category(item, source, constants),
                    shell_binaries=list(facts["shell_binaries"]),
                    param_keys=list(facts["param_keys"]),
                    guards=list(facts["guards"]),
                    has_input=bool(facts["has_input"]),
                    has_subprocess=bool(facts["has_subprocess"]),
                    has_loops=bool(facts["has_loops"]),
                    has_file_io=bool(facts["has_file_io"]),
                    chains_internal=bool(facts["chains_internal"]),
                    passthrough_line=bool(facts["passthrough_line"]),
                    lossless_replace=_is_lossless_replace(bucket, facts),
                )
            )
    return records


def _shared_category_constants() -> dict[str, str]:
    """Return the canonical category name constants from ``modules/categories``."""
    if not CATEGORIES_PATH.exists():
        return {}
    tree = ast.parse(CATEGORIES_PATH.read_text(encoding="utf-8", errors="ignore"))
    return _module_string_constants(tree)


def build_ledger() -> dict[str, object]:
    """Audit every commands module and return the full ledger payload."""
    shared_categories = _shared_category_constants()
    records: list[CommandRecord] = []
    for path in sorted(COMMANDS_DIR.glob("*.py")):
        records.extend(audit_module(path, shared_categories))
    counts: dict[str, int] = {BUCKET_THIN: 0, BUCKET_INTERACTIVE: 0, BUCKET_COMPLEX: 0}
    lossless_thin = 0
    for record in records:
        counts[record.bucket] += 1
        if record.lossless_replace:
            lossless_thin += 1
    return {
        "total": len(records),
        "counts": counts,
        "lossless_thin_replace": lossless_thin,
        "commands": [asdict(record) for record in records],
    }


def convertible_remaining(ledger: dict[str, object]) -> int:
    """Count lossless thin wrappers whose addon replacement does not exist yet."""
    remaining = 0
    for row in ledger.get("commands", []):  # type: ignore[union-attr]
        if not isinstance(row, dict) or not row.get("lossless_replace"):
            continue
        name = str(row.get("command") or "")
        if name and not (ADDONS_DIR / f"{name}.yaml").exists():
            remaining += 1
    return remaining


def _measured_counts(ledger: dict[str, object]) -> dict[str, int]:
    """Return the two ratchet counters for a ledger document."""
    counts = ledger.get("counts", {})
    thin = int(counts.get(BUCKET_THIN, 0)) if isinstance(counts, dict) else 0
    return {"convertible_remaining": convertible_remaining(ledger), BUCKET_THIN: thin}


def read_ratchet(path: Path | None = None) -> dict[str, int]:
    """Read the persisted floors (missing keys default to zero)."""
    target = path or RATCHET_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return {
            "convertible_remaining": int(data.get("convertible_remaining", 0)),
            BUCKET_THIN: int(data.get(BUCKET_THIN, 0)),
        }
    except (OSError, ValueError, TypeError, AttributeError):
        return {"convertible_remaining": 0, BUCKET_THIN: 0}


def check_ratchet(ledger: dict[str, object], path: Path | None = None) -> tuple[bool, dict[str, int], dict[str, int]]:
    """Return (ok, measured, floors); failing when either counter increases."""
    measured = _measured_counts(ledger)
    floors = read_ratchet(path)
    ok = all(measured[key] <= floors.get(key, 0) for key in measured)
    return ok, measured, floors


def update_ratchet(ledger: dict[str, object], path: Path | None = None) -> dict[str, int]:
    """Lower the floors to the measured counts (never raise them)."""
    target = path or RATCHET_PATH
    measured = _measured_counts(ledger)
    current = read_ratchet(target)
    new_floor = {
        key: min(current[key], measured[key]) if current.get(key, 0) > 0 else measured[key]
        for key in measured
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(new_floor, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return new_floor


def main() -> None:
    """Build the ledger, persist it and optionally enforce/update the ratchet."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ratchet", action="store_true", help="fail when the convertible count increases")
    parser.add_argument("--update-ratchet", action="store_true", help="lower the ratchet to the measured count")
    args = parser.parse_args()
    ledger = build_ledger()
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(json.dumps(ledger, indent=2, sort_keys=True), encoding="utf-8")
    counts = ledger["counts"]
    print(f"total do_* commands: {ledger['total']}")
    print(f"  {BUCKET_THIN}: {counts[BUCKET_THIN]}")
    print(f"    of which lossless to replace: {ledger['lossless_thin_replace']}")
    print(f"  {BUCKET_INTERACTIVE}: {counts[BUCKET_INTERACTIVE]}")
    print(f"  {BUCKET_COMPLEX}: {counts[BUCKET_COMPLEX]}")
    print(f"convertible remaining: {convertible_remaining(ledger)}")
    print(f"ledger written to {LEDGER_PATH}")
    if args.update_ratchet:
        print(f"ratchet floor updated to {update_ratchet(ledger)}")
    if args.ratchet:
        ok, measured, floor = check_ratchet(ledger)
        print(f"ratchet check: measured={measured} floors={floor}")
        if not ok:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
