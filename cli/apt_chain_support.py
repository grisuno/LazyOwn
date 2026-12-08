"""Parsing, printing and replanning support for the ``apt_chain`` CLI.

Keeps ``cli.commands.command_and_control`` thin: argument
parsing, step selection, checkpoint/resume wiring, result rendering and
the reactive replanner live here. Options are parsed manually so any
unknown flag fails loudly instead of being silently swallowed.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field
from typing import Any, cast

from modules.chain_approval import approval_backend, build_c2_approver
from modules.chain_registry import Chain, ChainStep
from modules.chain_runner import ChainRunResult, ReplanContext
from modules.chain_state import list_checkpoints

_TOKEN_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
_VAR_PREFIXES = ("--var",)
_FLAGS_NO_VALUE = frozenset({"--dry-run", "--json", "--continue", "--replan", "--adaptive", "--no-checkpoint"})
_FLAGS_WITH_VALUE = frozenset(
    {
        "--target",
        "--timeout",
        "--step",
        "--from-step",
        "--to-step",
        "--resume",
        "--playbook",
        "--chain",
        "--var",
        "--limit",
    }
)
_ADMIN_ACTIONS = frozenset(
    {"list", "show", "validate", "enable", "disable", "checkpoints", "resume", "synth", "approvals"}
)
_MAX_JSON_VALUES = 64
_ADMIN_VALUED_FLAGS = frozenset({"--techniques", "--playbook", "--target", "--limit"})


def _apply_limit(args: ChainArgs, value: str) -> None:
    """Parse one ``--limit`` integer into the args, erroring loudly."""
    try:
        args.limit = max(1, int(value))
    except ValueError:
        args.errors.append(f"--limit needs an integer (got {value!r})")


def _parse_admin_flags(args: ChainArgs, tokens: list[str]) -> None:
    """Split admin tokens into positionals, valued flags and plain flags."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in _ADMIN_VALUED_FLAGS:
            value = tokens[index + 1] if index + 1 < len(tokens) else ""
            index += 2
            if not value or value.startswith("-"):
                args.errors.append(f"missing value for {token}")
                continue
            if token == "--techniques":
                args.techniques = [part.strip() for part in value.split(",") if part.strip()]
            elif token == "--playbook":
                args.playbook = value
            elif token == "--target":
                args.target = value
            elif token == "--limit":
                _apply_limit(args, value)
            continue
        if token.startswith("-") and token not in _FLAGS_NO_VALUE:
            args.errors.append(f"unknown option for {args.admin_action}: {token}")
            index += 1
            continue
        args.admin_args.append(token)
        index += 1


def _token_name_ok(name: str) -> bool:
    """True when a name matches the chain token grammar."""
    return bool(name) and (name[0].isalpha() or name[0] == "_") and set(name) <= _TOKEN_NAME_CHARS


@dataclass
class ChainArgs:
    """Parsed ``apt_chain`` invocation."""

    admin_action: str = ""
    admin_args: list[str] = field(default_factory=list)
    positional: list[str] = field(default_factory=list)
    dry_run: bool = False
    json_out: bool = False
    continue_all: bool = False
    replan: bool = False
    adaptive: bool = False
    no_checkpoint: bool = False
    target: str = ""
    timeout: float = 0.0
    limit: int = 0
    vars: dict[str, str] = field(default_factory=dict)
    step_ids: list[str] = field(default_factory=list)
    from_step: str = ""
    to_step: str = ""
    resume_run_id: str = ""
    playbook: str = ""
    chain_override: str = ""
    techniques: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def parse_chain_args(line: str) -> ChainArgs:
    """Parse one ``apt_chain`` command line into structured args.

    Unknown dash-flags become errors: the old silent-swallow behavior
    hid operator intent and is gone.
    """
    args = ChainArgs()
    try:
        parts = shlex.split(line or "")
    except ValueError as exc:
        args.errors.append(f"unbalanced quotes: {exc}")
        return args
    if not parts:
        return args
    if parts[0].lower() in _ADMIN_ACTIONS:
        args.admin_action = parts[0].lower()
        _parse_admin_flags(args, parts[1:])
        if args.admin_action in ("list", "approvals", "synth") and "--json" in [part.lower() for part in parts[1:]]:
            args.json_out = True
        return args
    index = 0
    while index < len(parts):
        token = parts[index]
        if token == "--var":
            value = parts[index + 1] if index + 1 < len(parts) else ""
            index += 2
            name, _, raw = value.partition("=")
            if not value or not _token_name_ok(name.strip()) or raw == "":
                args.errors.append(f"--var needs key=value (got {value!r})")
            else:
                args.vars[name.strip()] = raw
            continue
        if token in _FLAGS_NO_VALUE:
            if token == "--dry-run":
                args.dry_run = True
            elif token == "--json":
                args.json_out = True
            elif token == "--continue":
                args.continue_all = True
            elif token == "--replan":
                args.replan = True
            elif token == "--adaptive":
                args.adaptive = True
            elif token == "--no-checkpoint":
                args.no_checkpoint = True
            index += 1
            continue
        if token in _FLAGS_WITH_VALUE or (token.startswith("-") and token != "-"):
            value = parts[index + 1] if index + 1 < len(parts) else ""
            index += 2
            if token in ("--json",):
                args.json_out = True
                continue
            if token.startswith("-") and token not in _FLAGS_WITH_VALUE:
                args.errors.append(f"unknown option: {token}")
                continue
            if not value or value.startswith("-"):
                args.errors.append(f"missing value for {token}")
                continue
            _set_value(args, token, value)
            continue
        args.positional.append(token)
        index += 1
    return args


def _set_value(args: ChainArgs, flag: str, value: str) -> None:
    """Assign one valued option onto the args struct."""
    if flag == "--target":
        args.target = value
    elif flag == "--chain":
        args.chain_override = value.lower()
    elif flag == "--resume":
        args.resume_run_id = value
    elif flag == "--from-step":
        args.from_step = value
    elif flag == "--to-step":
        args.to_step = value
    elif flag == "--playbook":
        args.playbook = value
    elif flag == "--step":
        args.step_ids = [part.strip() for part in value.split(",") if part.strip()]
    elif flag == "--limit":
        _apply_limit(args, value)
    elif flag == "--timeout":
        try:
            args.timeout = float(value)
        except ValueError:
            args.errors.append(f"--timeout needs seconds (got {value!r})")


def _synth_from_playbook(playbook: str, target: str) -> dict[str, Any]:
    """Lower one named APT playbook into a written chain; admin payload."""
    try:
        from modules.apt_playbooks import AptPlaybookEngine
        from modules.playbook_chain import playbook_to_chain, write_playbook_chain

        loaded = AptPlaybookEngine().get(playbook)
    except Exception as exc:
        return {"ok": False, "error": f"playbook lowering unavailable: {exc}"}
    if loaded is None:
        return {"ok": False, "error": f"unknown playbook: {playbook}"}
    chain, errors = playbook_to_chain(loaded, target=target)
    if chain is None:
        return {"ok": False, "action": "synth", "errors": errors}
    try:
        path = write_playbook_chain(chain)
    except OSError as exc:
        return {"ok": False, "action": "synth", "errors": [f"write failed: {exc}"]}
    return {
        "ok": True,
        "action": "synth",
        "name": chain.name,
        "path": path,
        "steps": len(chain.steps),
        "errors": errors,
        "notes": [f"lowered from playbook {loaded.apt_name}"],
    }


def resolve_invocation(
    positionals: list[str],
    target_seed: str = "",
    preset_target: str = "",
    playbook_engine: Any = None,
    playbook_seed: str = "",
    policy: str = "strict",
) -> tuple[str, str, str, str]:
    """Classify positional tokens into chain, target and playbook override.

    Single classification shared by the ``apt_chain`` CLI command and the
    loop stepwise adapter. Both surfaces share one classification table
    (chain file, target-shaped token, known playbook, ``apt_<name>``
    fallback) while keeping their two codified policies:

    - ``strict`` (CLI): a chain must exist as a file; bare tokens are
      targets when they parse as hosts, playbook names otherwise.
    - ``lenient`` (loop): the first positional is always the chain name
      unless it is an address and no target is known; later tokens only
      supply the target (first match wins).

    Args:
        positionals: Free tokens left after flag parsing.
        target_seed: Fallback target (``rhost``); a positional target
            replaces it when ``--target`` is not preset.
        preset_target: ``--target`` flag value; suppresses positional
            target capture.
        playbook_engine: AptPlaybookEngine (or None) for playbook lookup.
        playbook_seed: ``--playbook`` flag value; kept unless a positional
            token resolves to a playbook override first.
        policy: ``strict`` (CLI rules) or ``lenient`` (loop rules).

    Returns:
        ``(chain_name, target, playbook_override, disabled_chain)``.
        ``disabled_chain`` is a strict-policy name whose YAML exists but
        is disabled; callers decide the UX (the CLI warns and stops).
    """
    from modules.auto_registry import _looks_like_target
    from modules.chain_registry import CHAINS_DIR
    from modules.chain_registry import get as get_chain

    def chain_file_exists(name: str) -> bool:
        """True when chains/<name>.yaml exists, even if disabled."""
        return (CHAINS_DIR / f"{name}.yaml").is_file()

    chain_name = "apt_chain"
    target = target_seed
    playbook_override = playbook_seed or ""
    disabled = ""
    for index, token in enumerate(positionals):
        lowered = token.lower()
        if policy == "lenient":
            if index == 0:
                try:
                    import ipaddress

                    ipaddress.ip_address(token.split("/")[0])
                    is_address = True
                except ValueError:
                    is_address = False
                if is_address and not target:
                    target = token
                else:
                    chain_name = lowered
                continue
            if not target:
                if chain_file_exists(lowered):
                    continue
                if _looks_like_target(token):
                    target = token
                    break
            continue
        if chain_file_exists(lowered):
            if get_chain(lowered) is None:
                disabled = lowered
                continue
            chain_name = lowered
        elif not preset_target and _looks_like_target(token):
            target = token
        elif playbook_engine is not None and playbook_engine.get(token) is not None:
            if chain_file_exists(f"apt_{lowered}"):
                chain_name = f"apt_{lowered}"
            else:
                playbook_override = playbook_override or lowered
        elif get_chain(f"apt_{lowered}") is not None:
            chain_name = f"apt_{lowered}"
        else:
            playbook_override = playbook_override or lowered
    return chain_name, target, playbook_override, disabled


def resolve_admin(args: ChainArgs) -> dict[str, Any]:
    """Execute an admin action against the registry and checkpoint store."""
    from modules.chain_registry import CHAINS_DIR, scan_all, set_enabled, validate_chain
    from modules.chain_registry import get as get_chain

    if args.admin_action == "list":
        rows = scan_all(chains_dir=CHAINS_DIR)
        view = rows if len(rows) <= _MAX_JSON_VALUES else rows[:_MAX_JSON_VALUES]
        return {"ok": True, "action": "list", "rows": view}
    if args.admin_action == "checkpoints":
        return {"ok": True, "action": "checkpoints", "rows": list_checkpoints(limit=args.limit or 10)}
    if args.admin_action == "synth":
        playbook = args.playbook or (args.admin_args[0].strip() if args.admin_args else "")
        target = ""
        if len(args.admin_args) > 1:
            target = args.admin_args[1].strip()
        elif args.target.strip():
            target = args.target.strip()
        if not target:
            return {"ok": False, "error": "synth needs a target (positional, --target or rhost)"}
        if args.playbook and not args.techniques:
            return _synth_from_playbook(playbook, target)
        try:
            from modules.chain_synth import facts_for_target, synth_chain_data, write_generated_chain
        except Exception as exc:
            return {"ok": False, "error": f"chain synth unavailable: {exc}"}
        facts = facts_for_target(target)
        data, notes = synth_chain_data(
            playbook,
            target,
            facts.get("services", []),
            has_creds=bool(facts.get("has_creds")),
            os_hint=str(facts.get("os_hint", "")),
            techniques=args.techniques,
        )
        notes = list(notes)
        chain_name = str(data.get("name", ""))
        try:
            from modules.chain_family import default_registry, family_signature

            registry = default_registry()
            transfer = registry.transfer_note(facts)
            if transfer:
                notes.insert(0, transfer)
            if chain_name:
                registry.record_association(family_signature(facts), chain_name, target)
        except Exception:
            pass
        file_path, errors = write_generated_chain(data, CHAINS_DIR)
        return {
            "ok": file_path is not None,
            "action": "synth",
            "name": chain_name,
            "path": str(file_path) if file_path else "",
            "steps": len(data.get("steps", [])),
            "errors": errors,
            "notes": notes[:24],
        }
    if args.admin_action == "approvals":
        action_token = ""
        if args.admin_args:
            action_token = args.admin_args[0].strip().lower()
        else:
            return {"ok": False, "error": "usage: apt_chain approvals [list|approve|deny] [id]"}
        from modules.chain_approval import PendingStore

        store = PendingStore()
        store.expire_stale()
        if action_token in ("list", ""):
            rows = store.list()
            if args.json_out or len(rows) > _MAX_JSON_VALUES:
                rows = rows[:_MAX_JSON_VALUES]
            return {"ok": True, "action": "approvals", "rows": rows}
        if action_token in ("approve", "deny"):
            request_id = args.admin_args[1].strip() if len(args.admin_args) > 1 else ""
            if not request_id:
                return {"ok": False, "error": f"usage: apt_chain approvals {action_token} <id>"}
            record = store.decide(request_id, action_token == "approve", decided_by="cli")
            if record is None:
                return {"ok": False, "error": f"no pending approval id={request_id}"}
            return {
                "ok": True,
                "action": "approvals",
                "id": record.get("id", ""),
                "status": record.get("status", ""),
                "chain": record.get("chain", ""),
                "step_id": record.get("step_id", ""),
            }
        return {"ok": False, "error": f"unsupported approvals action: {action_token}"}
    name = (args.admin_args[0] if args.admin_args else "").strip().lower()
    if not name:
        return {"ok": False, "error": f"usage: apt_chain {args.admin_action} <chain>"}
    path = CHAINS_DIR / f"{name}.yaml"
    if not path.is_file():
        return {"ok": False, "error": f"chain file not found: {name}"}
    try:
        import yaml

        with path.open("r", encoding="utf-8", errors="replace") as handle:
            data = yaml.safe_load(handle)
    except Exception as exc:
        return {"ok": False, "error": f"unreadable: {exc}"}
    errors = (
        validate_chain(data, filename=path.stem, chains_dir=CHAINS_DIR) if isinstance(data, dict) else ["not a mapping"]
    )
    if args.admin_action == "validate":
        chain = get_chain(name, chains_dir=CHAINS_DIR)
        steps = [entry.get("run", "") for entry in (data.get("steps") or []) if isinstance(entry, dict)]
        return {
            "ok": not errors,
            "action": "validate",
            "name": name,
            "errors": errors,
            "steps": steps[:32],
            "enabled": bool(chain is not None),
        }
    if args.admin_action == "show":
        return {
            "ok": True,
            "action": "show",
            "name": name,
            "steps": [entry for entry in (data.get("steps") or []) if isinstance(entry, dict)][:32],
            "defaults": data.get("defaults", {}) if isinstance(data, dict) else {},
            "extends": data.get("extends", "") if isinstance(data, dict) else "",
            "description": data.get("description", "") if isinstance(data, dict) else "",
            "errors": errors,
        }
    if args.admin_action in ("enable", "disable"):
        if errors and args.admin_action == "enable":
            return {"ok": False, "error": f"chain invalid: {'; '.join(errors)}"}
        flipped = set_enabled(name, args.admin_action == "enable", chains_dir=CHAINS_DIR)
        return {"ok": flipped, "action": args.admin_action, "name": name, "error": "" if flipped else "flip failed"}
    return {"ok": False, "error": f"unsupported admin action: {args.admin_action}"}


def select_step_ids(chain: Chain, args: ChainArgs) -> tuple[set[str] | None, list[str]]:
    """Resolve --step/--from-step/--to-step into one id set."""
    errors: list[str] = []
    wanted: set[str] | None = None
    known_ids = [step.identifier for step in chain.steps]
    if args.step_ids:
        wanted = set()
        for token in args.step_ids:
            if token in known_ids:
                wanted.add(token)
            else:
                errors.append(f"--step id not found: {token}")
    if args.from_step or args.to_step:
        start = 0
        end = len(chain.steps)
        if args.from_step:
            if args.from_step in known_ids:
                start = known_ids.index(args.from_step)
                wanted = set()
            else:
                errors.append(f"--from-step id not found: {args.from_step}")
        if args.to_step:
            if args.to_step in known_ids:
                end = known_ids.index(args.to_step) + 1
                wanted = set()
            else:
                errors.append(f"--to-step id not found: {args.to_step}")
        if wanted is not None:
            wanted |= {step.identifier for step in chain.steps[start:end]}
    return (wanted if wanted is not None else None), errors


def adversarial_continue(chain: Chain) -> Chain:
    """Return a copy of the chain where every step continues on error."""
    import dataclasses

    steps = [dataclasses.replace(step, continue_on_error=True) for step in chain.steps]
    return dataclasses.replace(chain, steps=steps)


def render_result(result: ChainRunResult) -> list[str]:
    """Render one chain result as operator lines (JSON mode prints dict)."""
    from modules.failure_verdict import classify_outcome

    lines = [f"[apt_chain] chain={result.name} target={result.target} run_id={result.run_id or '-'}"]
    for outcome in result.steps:
        if outcome.status in ("skipped", "dry-run"):
            lines.append(f"[apt_chain] {outcome.status}: {outcome.run} ({outcome.reason})")
        elif outcome.ok:
            verdict = f" [{outcome.verdict}]" if outcome.verdict else ""
            lines.append(f"[apt_chain] ok{verdict}: {outcome.run}")
            if outcome.missing_fields:
                lines.append(f"    missing fields: {', '.join(outcome.missing_fields)}")
            if outcome.output:
                lines.extend(f"    {part[:220]}" for part in outcome.output.splitlines()[:24])
        else:
            lines.append(f"[apt_chain] {outcome.status}: {outcome.run} ({outcome.reason})")
            if outcome.status in ("failed", "timeout"):
                failure = classify_outcome(outcome)
                hint = " stop: no further attempts" if failure.is_hard_stop else ""
                lines.append(
                    f"    classified {failure.failure_class.value} -> {failure.action.value} ({failure.reason}){hint}"
                )
    for branch in result.branches:
        lines.append(f"[apt_chain] branch: {branch}")
    if result.aborted:
        lines.append(f"[apt_chain] aborted: {result.reason}")
    done = sum(1 for outcome in result.steps if outcome.ok)
    lines.append(
        f"[apt_chain] chain finished: {done}/{len(result.steps)} step(s) ok"
        " - a green run line means the step was issued, not that the target fell."
    )
    if result.verdicts:
        lines.append(
            "[apt_chain] chain "
            + ("evidence proven" if result.chain_proven else "evidence unproven")
            + f": {', '.join(f'{key}={value}' for key, value in result.verdicts.items())}"
        )
    try:
        from modules.lazy_deviations import DeviationLedger

        scope = f"chain:{result.name}:{result.run_id or ''}"
        deviations = DeviationLedger().list(scope=scope, limit=8)
        if deviations:
            lines.append("[apt_chain] deviations (planned -> actual):")
            for row in deviations:
                lines.append(f"    {row.planned} -> {row.actual} ({row.reason})")
    except Exception:
        pass
    return lines


def render_admin(payload: dict[str, Any], action: str) -> list[tuple[str, str]]:
    """Render an ``apt_chain`` admin payload as severity-tagged operator lines.

    Keeps table and summary formatting out of the command handler. Each entry
    is a ``(level, text)`` pair where level is one of ``msg``, ``warn``,
    ``error`` or ``succ`` so the caller maps it to the matching printer.

    Args:
        payload: The dict returned by :func:`resolve_admin`.
        action: The admin verb that produced the payload.

    Returns:
        Ordered ``(level, text)`` lines ready for the caller to print.
    """
    import json

    lines: list[tuple[str, str]] = []
    if not payload.get("ok", False):
        lines.append(("error", f"[apt_chain] {action}: {payload.get('error', 'failed')}"))
        for error in payload.get("errors") or []:
            lines.append(("warn", f"    - {error}"))
        return lines

    rows = payload.get("rows") or []
    resolved = payload.get("action")
    if resolved == "list":
        lines.append(("msg", f"{'chain':<44} {'ok':<5} {'on':<4} {'steps':<6} playbook"))
        lines.append(("msg", "-" * 78))
        for row in rows:
            lines.append(
                (
                    "msg",
                    f"{str(row.get('name', ''))[:43]:<44} {str(row.get('valid', ''))[:4]:<5} "
                    f"{str(row.get('enabled', ''))[:3]:<4} {str(row.get('steps', ''))[:5]:<6} "
                    f"{row.get('playbook', '')}",
                )
            )
    elif resolved == "checkpoints":
        if not rows:
            lines.append(("warn", "[apt_chain] no checkpoints (runs via apt_chain without --no-checkpoint)."))
        for row in rows:
            lines.append(
                (
                    "msg",
                    f"{row.get('run_id', ''):<62} {row.get('chain', ''):<24} "
                    f"state={row.get('state', ''):<10} target={row.get('target', '')}",
                )
            )
    elif resolved == "show":
        lines.append(("msg", f"[apt_chain] {payload.get('name')}: {payload.get('description') or '(no description)'}"))
        lines.append(
            (
                "msg",
                f"    extends: {payload.get('extends') or '(base)'}  defaults: {json.dumps(payload.get('defaults', {}))}",
            )
        )
        for step in payload.get("steps", []) or []:
            lines.append(("msg", f"    - {step.get('id', step.get('run'))}: {step.get('run', '')}"))
        for error in payload.get("errors") or []:
            lines.append(("warn", f"    - {error}"))
    elif resolved == "synth":
        if payload.get("path"):
            lines.append(("succ", f"[apt_chain] generated {payload.get('name', '')} ({payload.get('steps', 0)} steps)"))
            lines.append(("msg", f"    file: {payload.get('path')}"))
            lines.append(("msg", "    run it: apt_chain " + str(payload.get("name", ""))))
            for note in (payload.get("notes") or [])[:24]:
                lines.append(("msg", f"    • {note}"))
        else:
            lines.append(("error", f"[apt_chain] synth failed: {payload.get('error', 'validation')}"))
    elif resolved == "approvals" and rows:
        lines.append(("msg", f"{'id':<18} {'status':<9} {'chain':<24} {'step':<20} command"))
        lines.append(("msg", "-" * 88))
        for row in rows:
            lines.append(
                (
                    "msg",
                    f"{str(row.get('id', ''))[:17]:<18} {str(row.get('status', ''))[:8]:<9} "
                    f"{str(row.get('chain', ''))[:23]:<24} {str(row.get('step_id', ''))[:19]:<20} "
                    f"{str(row.get('command', ''))[:60]}",
                )
            )
    elif payload.get("errors"):
        for error in payload["errors"]:
            lines.append(("warn", f"    - {error}"))
    else:
        lines.append(("succ", f"[apt_chain] {action} ok: {payload.get('name', '')}"))
    return lines


def build_cli_approver(printer, input_fn=None):
    """Return an approver baked for interactive operators.

    Autonomous mode (``LAZYOWN_AUTONOMOUS=1``) auto-approves and logs
    the decision; interactive mode asks the operator failure-closed.
    """
    autonomous = os.environ.get("LAZYOWN_AUTONOMOUS", "") == "1"

    def approve(step_id: str, command: str) -> bool:
        if autonomous:
            printer(f"[apt_chain] auto-approved confirm step {step_id} (autonomous mode)")
            return True
        ask = input_fn or input
        try:
            answer = ask(f"[apt_chain] confirm step {step_id}?\n  {command}\n  approve [y/N] ")
        except (EOFError, KeyboardInterrupt):
            return False
        return str(answer).strip().lower() in ("y", "yes")

    return approve


def _step_from_alternative(alternative: Any, outcome: Any, target: str) -> ChainStep:
    """Build one safe replan step from an adaptive fallback alternative."""
    outcome_slug = "".join(char if char.isalnum() else "_" for char in str(getattr(outcome, "id", "") or "step"))
    technique_slug = "_".join(part for part in re.split(r"[^a-z0-9_]+", str(alternative.technique_id).lower()) if part)
    step_id = f"lazyalt_{outcome_slug}_{technique_slug}"[:64].rstrip("_") or "lazyalt_step"
    safe_target = "".join(char for char in target if char.isalnum() or char in "._-")[:120]
    command = f"python3 modules/atomic_exploit_bridge.py run --id {alternative.technique_id} --rhost {safe_target}"
    return ChainStep(
        run=command[:300],
        id=step_id,
        phase="replan",
        description=f"lazy adaptive: {str(alternative.reason)[:80]} [{alternative.technique_id}]",
        timeout=300,
        continue_on_error=True,
    )


def _observed_conditions(target: str) -> tuple[frozenset[str] | None, bool | None]:
    """Read observed services and credential evidence for one host.

    Returns:
        ``(services, has_credentials)``; ``(None, None)`` means the fact
        store is unavailable, which fails every gated candidate closed.
    """
    try:
        from skills.lazyown_facts import FactStore

        facts = FactStore().get_host(target)
    except Exception:
        return None, None
    if facts is None:
        return frozenset(), False
    services = frozenset(
        str(service.service).lower() for service in facts.services if getattr(service, "state", "") == "open"
    )
    return services, bool(facts.credentials)


def build_adaptive_replanner():
    """Return a replanner driven by ``modules.lazy_fallback``.

    On a fallback-eligible step failure the arbiter proposes the next
    untried Atomic technique whose service and credential prerequisites
    are observable; the runner's insert cap bounds total churn. Lockout
    and scope verdicts insert nothing, by contract.
    """
    from modules.failure_verdict import classify_outcome
    from modules.lazy_fallback import AdaptiveFallbackArbiter

    arbiter = AdaptiveFallbackArbiter()

    def replan(context: ReplanContext) -> None:
        outcome = context.outcome
        if outcome is None or outcome.status not in ("failed", "timeout"):
            return
        verdict = classify_outcome(outcome)
        if not verdict.is_fallback_eligible:
            return
        target = str(context.variables.get("target", "") or "").strip()
        if not target:
            return
        services, has_credentials = _observed_conditions(target)
        alternative = arbiter.suggest(
            outcome.run,
            verdict,
            services=services,
            has_credentials=has_credentials,
        )
        if alternative is None:
            return
        step = _step_from_alternative(alternative, outcome, target)
        context.insert_step(step)

    return replan


def compose_replanners(replanners: list):
    """Return one replanner running every non-None replanner in order.

    Args:
        replanners: List of replanner callables or None entries.

    Returns:
        A composed callable; None when the list has no replanner.
    """
    active = [replanner for replanner in replanners if callable(replanner)]
    if not active:
        return None

    def composed(context: ReplanContext) -> None:
        for replanner in active:
            replanner(context)

    return composed


def build_reactive_replanner():
    """Return a replanner driven by ``modules.reactive_engine``."""

    def replan(context: ReplanContext) -> None:
        from modules.reactive_engine import get_engine

        engine = get_engine()
        outcome = context.outcome
        if outcome is None or not outcome.output:
            return
        try:
            decisions = engine.analyse(outcome.output, command=outcome.run, platform=_platform())
        except Exception:
            return
        for decision in decisions:
            command = (_decision_command(decision) or "").strip()
            if not command or command.lower().startswith("apt_chain"):
                continue
            step = _step_from_decision(command, outcome, len(context.executed_ids))
            if step is not None:
                context.insert_step(step)

    return replan


def _decision_command(decision: Any) -> str:
    """Extract one actionable command from a reactive decision."""
    for attribute in ("command", "suggestion", "fix", "cmd"):
        value = getattr(decision, attribute, "")
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _step_from_decision(command: str, outcome: Any, executed_count: int):
    """Build one safe replan step from a suggested command."""
    from modules.chain_registry import ChainStep

    head = (command.split() or ["replan"])[0].lower()
    slug = "".join(char if char.isalnum() else "_" for char in head).strip("_")[:20] or "replan"
    if not _token_name_ok(slug) or slug.isdigit():
        slug = "replan"
    after = getattr(outcome, "id", "") if hasattr(outcome, "id") else str(executed_count)
    after_slug = "".join(char if char.islower() or char.isdigit() else "_" for char in str(after)) or "step"
    clean_id = re.sub(r"_+", "_", f"replan_{after_slug}_{slug}")[:64].rstrip("_")
    if not _token_name_ok(clean_id):
        clean_id = "replan_step"
    return ChainStep(
        run=command[:300],
        id=clean_id,
        phase="replan",
        description=f"reactive replan after {after or 'step'}",
        timeout=300,
    )


def _recent_changes_block(target: str) -> str:
    """Recent world changes on the target for one LLM recovery prompt.

    Args:
        target: Target address the chain ran against.

    Returns:
        ``"Recent world changes (last 7 days):\n- ...\n"`` or empty.
    """
    import time as _time

    try:
        from modules import lazy_world_diff

        rows = lazy_world_diff.recent_changes(lazy_world_diff.SESSIONS_DIR, days=7, host=target or "")[:5]
    except Exception:
        return ""
    if not rows:
        return ""
    lines = []
    for row in rows:
        age_days = max(0.0, (_time.time() - float(row.get("detected", 0) or 0)) / 86400.0)
        lines.append(
            f"- {row.get('kind', 'change')} on {row.get('ip', '')} port {row.get('port', '')} ({age_days:.1f}d ago)"
        )
    return "Recent world changes (last 7 days):\n" + "\n".join(lines) + "\n"


def build_llm_recovery_chain(result: ChainRunResult, target: str = "", task_id: str = "") -> Chain | None:
    """Ask the LLM pool for a temporary recovery chain after a failed run.

    The prompt carries the original objective shape (chain name and
    target), the steps that already succeeded and the failed steps with
    their last errors. The model proposes up to three alternative shell
    commands; each becomes a ``continue_on_error`` step so one bad
    suggestion cannot abort the whole recovery. Returns None when the
    pool is unavailable or replies nothing usable.
    """
    failed = [outcome for outcome in result.steps if not outcome.ok]
    if not failed:
        return None
    from modules.mediation import MediationDomains, resolve
    from modules.mediation.chain_mediator import ChainMediator

    pool = cast(ChainMediator, resolve(MediationDomains.CHAIN)).llm()
    if not pool.has_members():
        return None
    ok_ids = [outcome.id for outcome in result.steps if outcome.ok][:8]
    failed_lines = "\n".join(
        f"- {outcome.id}: {outcome.run[:160]} ({outcome.status}: {outcome.reason[:120]})" for outcome in failed[:5]
    )
    changes_block = _recent_changes_block(target or result.target)
    prompt = (
        f"The APT chain '{result.name}' against {target or result.target} failed.\n"
        f"Steps already ok: {', '.join(ok_ids) or 'none'}.\n"
        f"Failed steps:\n{failed_lines}\n"
        f"{changes_block}"
        "Propose up to 3 alternative shell commands that recover the objective, "
        "one per line, no numbering, no explanations. Use only tools installed "
        "on this host. Never leave the authorized target. Never use sudo."
    )
    try:
        from modules.guardrails import TaskClass, global_harness

        reply = (
            global_harness().run_guarded(TaskClass.MISSION, pool.complete, prompt, max_tokens=300, task_id=task_id)
            or ""
        )
    except Exception:
        return None
    commands: list[str] = []
    for raw in reply.splitlines():
        command = raw.strip().strip("`").strip()
        head = command.split(maxsplit=1)[0].lower() if command else ""
        if len(command) < 4 or len(command) > 300 or command.startswith("#"):
            continue
        if head in ("sudo", "apt_chain"):
            continue
        if command not in commands:
            commands.append(command)
        if len(commands) >= 3:
            break
    if not commands:
        return None
    steps = [
        ChainStep(
            run=command,
            id=f"recovery_{index + 1}",
            phase="replan",
            description=f"LLM recovery step {index + 1}",
            timeout=300,
            continue_on_error=True,
        )
        for index, command in enumerate(commands)
    ]
    return Chain(
        name=f"{result.name}_recovery",
        description=f"LLM-generated recovery for {result.name}",
        defaults={"target": target or result.target},
        steps=steps,
    )


def _platform() -> str:
    """Guess the loop platform from the payload configuration."""
    import json

    config_path = os.path.join(os.getcwd(), "payload.json")
    try:
        with open(config_path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        return "windows" if str(payload.get("os", "") or "").lower().startswith("windows") else "linux"
    except Exception:
        return "linux"


__all__ = [
    "ChainArgs",
    "approval_backend",
    "build_adaptive_replanner",
    "build_c2_approver",
    "build_cli_approver",
    "build_llm_recovery_chain",
    "build_reactive_replanner",
    "compose_replanners",
    "parse_chain_args",
    "render_admin",
    "render_result",
    "resolve_admin",
    "resolve_invocation",
    "select_step_ids",
]
