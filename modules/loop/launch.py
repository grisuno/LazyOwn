"""Unified launch schema for the autonomous loop.

One declarative table of option specs is the single source of truth for
CLI parsing (``lazy_runner.parse_loop_line``), web option validation
(``loop_manager.validate_loop_options``), argv rendering
(``loop_manager._loop_command``) and the ``/api/loop/options`` catalogue
read by the Flask console, the GUI and the TUIs.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import asdict, dataclass
from typing import Any

from modules.loop_limits import DEFAULT_ROUNDS, DEFAULT_WORKERS
from core.console import print_warn

SCHEMA_LAUNCH = "loop-launch/v1"
ENGAGEMENT_MODES = ("pentest", "redteam", "ctf")
MODE_HINT = "pentest stops the loop when exploitability is proven; redteam keeps compromising; ctf chases flags"

BUDGET_KEYS = ("rounds", "toolcalls", "findings", "timeout_sec")
BUDGET_MINIMUMS = {"rounds": 1, "toolcalls": 1, "findings": 1, "timeout_sec": 60.0}
BUDGET_TO_ENGINE = {
    "rounds": "max_rounds",
    "toolcalls": "max_toolcalls",
    "findings": "max_findings",
}

SKILL_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
LAB_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
EXPERIMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
MAX_SKILLS = 16


@dataclass(frozen=True)
class OptionSpec:
    """One launch option accepted by the loop commands and the web API."""

    key: str
    flag: str
    description: str
    group: str = "general"
    kind: str = "value"
    value_kind: str = "str"
    default: Any = None
    metavar: str = ""
    aliases: tuple[str, ...] = ()
    choices: tuple[str, ...] = ()
    optional_value: bool = False
    set_value: Any = None
    web: bool = True

    def as_dict(self) -> dict[str, Any]:
        """Return the JSON-safe description served by the options API."""
        data = asdict(self)
        data["choices"] = list(self.choices)
        data["aliases"] = list(self.aliases)
        return data


LOOP_OPTIONS: tuple[OptionSpec, ...] = (
    OptionSpec("target", "--target", "Target IP bound for the run", "scope", metavar="IP"),
    OptionSpec("task_id", "--task", "Continue an existing loop task", "scope", metavar="TASK"),
    OptionSpec("profile", "--profile", "Orchestrator profile name", "scope", metavar="NAME"),
    OptionSpec("rounds", "--rounds", "Maximum rounds", "limits", "value", "int", DEFAULT_ROUNDS, "N", ("--max-steps",)),
    OptionSpec("workers", "--workers", "Worker pool size", "limits", "value", "int", DEFAULT_WORKERS, "N"),
    OptionSpec("timeout", "--timeout", "Wall-clock timeout seconds (0 = none)", "limits", "value", "float", 0.0, "SEC"),
    OptionSpec(
        "step_delay", "--step-delay", "Minimum debounce between worker steps", "limits", "value", "float", 0.0, "SEC"
    ),
    OptionSpec("budget", "--budget", "Per-task budget caps (key=N,...)", "limits", "value", "budget", {}, "CAPS"),
    OptionSpec("max_concurrent", "--max-concurrent", "Target concurrency cap", "limits", "value", "int", 0, "N"),
    OptionSpec(
        "targets_file", "--targets-from-file", "File with one target per line", "scope", "value", "path", "", "FILE"
    ),
    OptionSpec(
        "mode",
        "--mode",
        "Engagement mode",
        "policy",
        "value",
        "enum",
        "",
        "MODE",
        choices=ENGAGEMENT_MODES,
    ),
    OptionSpec(
        "sandbox",
        "--sandbox",
        "Run routable shell verbs inside the task Docker sandbox",
        "policy",
        "value",
        "sandbox",
        "",
        "IMAGE",
        optional_value=True,
    ),
    OptionSpec("no_bootstrap", "--no-bootstrap", "Skip the initial bootstrap probe", "flow", "flag", set_value=True),
    OptionSpec("no_preflight", "--no-preflight", "Skip loop preflight checks", "flow", "flag", set_value=True),
    OptionSpec(
        "progress",
        "--no-progress",
        "Disable the live progress panel",
        "flow",
        "unflag",
        default=True,
        aliases=("--plain",),
        set_value=False,
    ),
    OptionSpec("view", "--view", "Open the live Textual monitor", "flow", "flag", set_value=True),
    OptionSpec("budget_confirm", "--budget-confirm", "Ask before applying budget caps", "flow", "flag", set_value=True),
    OptionSpec(
        "phishing_fallback", "--fallback-phish", "Enable the phishing fallback path", "flow", "flag", set_value=True
    ),
    OptionSpec("turbo", "--turbo", "Enable turbo approvals for this task", "flow", "flag", set_value=True),
    OptionSpec("coverage", "--coverage", "Enable coverage-first planning", "flow", "flag", set_value=True),
    OptionSpec("dreamer", "--dreamer", "Enable dreamer consolidation", "flow", "flag", set_value=True),
    OptionSpec(
        "skills",
        "--skills",
        "Comma-separated loop skill pack ids (default: enabled packs)",
        "skills",
        "value",
        "csv",
        (),
        "IDS",
    ),
    OptionSpec(
        "lab",
        "--lab",
        "Lab or gym scenario bound to the run",
        "skills",
        "value",
        "slug",
        "",
        "NAME",
        aliases=("--gym",),
    ),
    OptionSpec(
        "experiment", "--experiment", "Experiment tag recorded on the task", "research", "value", "slug", "", "TAG"
    ),
    OptionSpec(
        "beacon_client_id",
        "--beacon",
        "Run the complete beacon_loop itinerary for a connected beacon",
        "beacon",
        "value",
        "id",
        "",
        "CLIENT",
    ),
    OptionSpec(
        "beacon_platform",
        "--beacon-platform",
        "Override the beacon platform (linux/windows/macos)",
        "beacon",
        "value",
        "slug",
        "",
        "OS",
    ),
    OptionSpec(
        "dry_run", "--dry-run", "Plan and print the launch without executing", "flow", "flag", default=False, set_value=True
    ),
    OptionSpec(
        "confirm_destructive",
        "--confirm-destructive",
        "Force destructive-action confirmation on for this run",
        "policy",
        "flag",
        set_value=True,
    ),
    OptionSpec(
        "confirm_destructive",
        "--no-confirm-destructive",
        "Skip destructive-action confirmation for this run",
        "policy",
        "unflag",
        set_value=False,
    ),
)

_BY_FLAG: dict[str, OptionSpec] = {}
for _spec in LOOP_OPTIONS:
    _BY_FLAG[_spec.flag] = _spec
    for _alias in _spec.aliases:
        _BY_FLAG[_alias] = _spec


@dataclass
class ParsedLaunch:
    """Result of parsing one launch command line."""

    options: dict[str, Any]
    goal: str = ""


def default_options() -> dict[str, Any]:
    """Return every option default keyed by canonical option name."""
    out: dict[str, Any] = {}
    for spec in LOOP_OPTIONS:
        out[spec.key] = list(spec.default) if isinstance(spec.default, tuple) else spec.default
    out["budget"] = {}
    out["skills"] = []
    return out


def _parse_budget(raw: str) -> dict[str, float]:
    """Parse ``key=N,...`` budget caps with the shared floor clamp."""
    budget: dict[str, float] = {}
    for chunk in str(raw).split(","):
        key, _, raw_value = chunk.strip().partition("=")
        if key not in BUDGET_KEYS or raw_value in ("", None):
            raise ValueError(f"--budget accepts {'/'.join(BUDGET_KEYS)}=N pairs (got {chunk!r})")
        try:
            parsed = float(raw_value)
        except ValueError as exc:
            raise ValueError(f"--budget accepts {'/'.join(BUDGET_KEYS)}=N pairs (got {chunk!r})") from exc
        clamped = max(BUDGET_MINIMUMS[key], parsed)
        if clamped != parsed:
            print_warn(f"[!] budget {key}={parsed:g} below the usable floor; clamped to {clamped:g}")
        budget[key] = clamped
    return budget


def _parse_csv(raw: str) -> tuple[str, ...]:
    """Split a comma-separated list into unique non-empty lowercase tokens."""
    out: list[str] = []
    for token in str(raw or "").split(","):
        value = token.strip().lower()
        if value and value not in out:
            out.append(value)
    return tuple(out)


def _coerce_value(spec: OptionSpec, raw: str, flag: str) -> Any:
    """Coerce one raw flag value for the spec's value kind."""
    kind = spec.value_kind
    if kind == "int":
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            return 0
    if kind == "float":
        try:
            return float(str(raw).strip())
        except (TypeError, ValueError):
            return 0.0
    if kind == "budget":
        return _parse_budget(raw)
    if kind == "enum":
        known = str(raw or "").strip().lower()
        if known not in spec.choices:
            raise ValueError(f"{flag} accepts {'/'.join(spec.choices)} ({MODE_HINT})")
        return known
    if kind == "csv":
        values = _parse_csv(raw)
        bad = [item for item in values if not SKILL_TOKEN_RE.match(item)]
        if bad:
            raise ValueError(f"{flag} has invalid skill id(s): {', '.join(bad)}")
        if len(values) > MAX_SKILLS:
            raise ValueError(f"{flag} accepts at most {MAX_SKILLS} skills")
        return values
    if kind == "slug":
        return str(raw or "").strip()
    return raw


def parse_launch_args(line: str) -> ParsedLaunch:
    """Parse a loop command line using :data:`LOOP_OPTIONS`.

    Args:
        line: Raw command line after the loop verb.

    Returns:
        Parsed options (explicit keys only) and joined positional goal.

    Raises:
        ValueError: Empty line, unknown flag, missing value or bad value.
    """
    raw = (line or "").strip()
    if not raw:
        raise ValueError("usage")
    try:
        parts = shlex.split(raw)
    except ValueError as exc:
        raise ValueError(f"unbalanced quotes: {exc}") from exc
    options: dict[str, Any] = {}
    goal_parts: list[str] = []
    idx = 0
    while idx < len(parts):
        token = parts[idx]
        spec = _BY_FLAG.get(token)
        if spec is None:
            if token.startswith("--"):
                raise ValueError(f"unknown flag: {token}")
            goal_parts.append(token)
            idx += 1
            continue
        if spec.kind in ("flag", "unflag"):
            options[spec.key] = spec.set_value
            idx += 1
            continue
        if spec.optional_value:
            nxt = parts[idx + 1] if idx + 1 < len(parts) else ""
            if nxt and not nxt.startswith("--"):
                options[spec.key] = str(nxt)
                idx += 2
            else:
                options[spec.key] = "default"
                idx += 1
            continue
        if idx + 1 >= len(parts):
            raise ValueError(f"missing value for {token}")
        options[spec.key] = _coerce_value(spec, parts[idx + 1], token)
        idx += 2
    if "skills" in options:
        options["skills"] = list(options["skills"])
    if str(options.get("lab") or "").strip():
        lab = str(options["lab"]).strip()
        if not LAB_SLUG_RE.match(lab):
            raise ValueError("--lab has an invalid shape")
        options["lab"] = lab
    elif "lab" in options:
        options.pop("lab")
    experiment = str(options.get("experiment") or "").strip()
    if experiment:
        if not EXPERIMENT_RE.match(experiment):
            raise ValueError("--experiment has an invalid shape")
        options["experiment"] = experiment
    elif "experiment" in options:
        options.pop("experiment")
    return ParsedLaunch(options=options, goal=" ".join(goal_parts))


def render_option_tokens(options: dict[str, Any]) -> list[str]:
    """Render the newer launch options as shell-safe argv tokens.

    Only the additive options are rendered here (``skills``, ``lab``,
    ``experiment``, ``dry_run``, ``confirm_destructive``); the historical
    flags keep their explicit rendering in ``loop_manager._loop_command``.
    """
    tokens: list[str] = []
    skills = options.get("skills")
    if isinstance(skills, (list, tuple)) and skills:
        tokens.extend(["--skills", shlex.quote(",".join(str(item) for item in skills))])
    lab = str(options.get("lab") or "").strip()
    if lab:
        tokens.extend(["--lab", shlex.quote(lab)])
    experiment = str(options.get("experiment") or "").strip()
    if experiment:
        tokens.extend(["--experiment", shlex.quote(experiment)])
    if options.get("dry_run"):
        tokens.append("--dry-run")
    override = options.get("confirm_destructive")
    if override is True:
        tokens.append("--confirm-destructive")
    elif override is False:
        tokens.append("--no-confirm-destructive")
    return tokens


def normalize_web_options(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize the additive web options.

    Args:
        raw: Untrusted option mapping from the HTTP request.

    Returns:
        A dict carrying only the additive options that were supplied.

    Raises:
        ValueError: One of the values is malformed.
    """
    out: dict[str, Any] = {}
    skills = raw.get("skills")
    if skills not in (None, "", [], ()):
        if isinstance(skills, str):
            tokens = _parse_csv(skills)
        elif isinstance(skills, (list, tuple)):
            tokens = tuple(str(item).strip().lower() for item in skills if str(item).strip())
        else:
            raise ValueError("skills must be a list or comma-separated string")
        bad = [item for item in tokens if not SKILL_TOKEN_RE.match(item)]
        if bad:
            raise ValueError(f"skills has invalid id(s): {', '.join(bad)}")
        if len(tokens) > MAX_SKILLS:
            raise ValueError(f"skills accepts at most {MAX_SKILLS} entries")
        if tokens:
            out["skills"] = list(dict.fromkeys(tokens))
    lab = str(raw.get("lab") or raw.get("gym") or "").strip()
    if lab:
        if not LAB_SLUG_RE.match(lab):
            raise ValueError("lab has an invalid shape")
        out["lab"] = lab
    experiment = str(raw.get("experiment") or "").strip()
    if experiment:
        if not EXPERIMENT_RE.match(experiment):
            raise ValueError("experiment has an invalid shape")
        out["experiment"] = experiment
    if _truthy(raw.get("dry_run")):
        out["dry_run"] = True
    if "confirm_destructive" in raw and raw.get("confirm_destructive") is not None:
        out["confirm_destructive"] = _truthy(raw.get("confirm_destructive"))
    return out


def _truthy(raw: Any) -> bool:
    """Interpret a web boolean; falsey strings are False."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw != 0
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def options_catalog() -> dict[str, Any]:
    """Return the JSON catalogue of launch options for operator surfaces."""
    defaults = default_options()
    try:
        from modules import orchestrator_config

        defaults["confirm_destructive"] = bool(orchestrator_config.confirm_destructive())
    except Exception:
        defaults["confirm_destructive"] = True
    return {
        "schema": SCHEMA_LAUNCH,
        "options": [spec.as_dict() for spec in LOOP_OPTIONS],
        "defaults": defaults,
        "groups": sorted({spec.group for spec in LOOP_OPTIONS}),
        "modes": list(ENGAGEMENT_MODES),
        "budget_keys": list(BUDGET_KEYS),
    }


__all__ = [
    "BUDGET_KEYS",
    "ENGAGEMENT_MODES",
    "LOOP_OPTIONS",
    "OptionSpec",
    "ParsedLaunch",
    "default_options",
    "normalize_web_options",
    "options_catalog",
    "parse_launch_args",
    "render_option_tokens",
]
