"""Shared constants and coercers for the orchestrator asset tabs.

Single home for the payload field specs (``CONFIG_FIELDS`` /
``PACING_FIELDS``), the widget-id scheme and the pacing/EDR window
parsers used by every tab mixin.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ConfigField:
    """One editable payload knob."""

    key: str
    label: str
    placeholder: str = ""
    kind: str = "text"


CONFIG_FIELDS = (
    ConfigField("plan_heartbeat_seconds", "Heartbeat seconds", "600"),
    ConfigField("verb_timeout", "Verb timeout seconds", "300"),
    ConfigField("agent_tool_calling", "Agentic tool calling", "true"),
    ConfigField("agent_max_iterations", "Agent max iterations", "6"),
    ConfigField("loop_lazymode_repair_attempts", "Code-mode script repair attempts", "3", kind="number"),
    ConfigField(
        "loop_lazymode_creds_in_prompt",
        "Show credential availability in loop prompts (secrets never rendered)",
        "false",
        kind="bool",
    ),
    ConfigField("noa_compaction", "NOA raw archiving", "false"),
    ConfigField("max_concurrent", "Max concurrent tasks", "0"),
    ConfigField("proxy_autostart", "Recorder proxy autostart", "true"),
    ConfigField("proxy_port", "Recorder proxy port", "8080"),
    ConfigField("gym_cleanup_on_exit", "Gym cleanup on exit", "false"),
    ConfigField("agent_backend", "Main agent backend", "native"),
    ConfigField("loop_engine", "Loop engine (harness|classic)", "harness", kind="enum"),
    ConfigField("orchestrator.handoff.enabled", "Beacon handoff enabled", "true", kind="bool"),
    ConfigField(
        "orchestrator.handoff.on_live_beacon",
        "Handoff on live beacon (new_id|reuse|skip)",
        "reuse",
        kind="enum",
    ),
    ConfigField(
        "orchestrator.handoff.extra_deploy_probability", "Extra beacon deploy risk probability", "0.5", kind="number"
    ),
    ConfigField("orchestrator.credential_probe.enabled", "Credential probe pacing enabled", "true", kind="bool"),
    ConfigField("orchestrator.credential_probe.window_sec", "Credential probe window seconds", "900", kind="number"),
    ConfigField(
        "orchestrator.credential_probe.max_attempts_per_account",
        "Credential probe max attempts/account",
        "1",
        kind="number",
    ),
    ConfigField(
        "orchestrator.credential_probe.lockout_threshold",
        "Credential probe domain lockout threshold",
        "0",
        kind="number",
    ),
    ConfigField(
        "orchestrator.credential_probe.strict_host_key", "Credential probe strict SSH host key", "true", kind="bool"
    ),
    ConfigField("orchestrator.external_agents.external_agent.enabled", "External agent enabled", "true", kind="bool"),
    ConfigField(
        "orchestrator.external_agents.external_agent.source_ref",
        "External agent pinned commit",
        "827018d47f3966404848d55c8d3411f29e77e298",
    ),
    ConfigField("orchestrator.external_agents.external_agent.bind_host", "External agent bind host", "127.0.0.1"),
    ConfigField(
        "orchestrator.external_agents.external_agent.port", "External agent UI/API port", "8787", kind="number"
    ),
    ConfigField(
        "orchestrator.external_agents.external_agent.proxy_port", "External agent proxy port", "8788", kind="number"
    ),
    ConfigField(
        "orchestrator.external_agents.external_agent.allow_remote",
        "External agent allow remote bind",
        "false",
        kind="bool",
    ),
    ConfigField(
        "orchestrator.external_agents.external_agent.database_mode",
        "External agent DB mode (external|docker)",
        "external",
        kind="enum",
    ),
    ConfigField(
        "orchestrator.external_agents.external_agent.database_dsn_env",
        "External agent DB DSN env var",
        "LAZY_EXTERNAL_AGENT_DSN",
    ),
    ConfigField(
        "orchestrator.external_agents.external_agent.database_port",
        "External agent Docker DB port",
        "5433",
        kind="number",
    ),
    ConfigField(
        "orchestrator.external_agents.external_agent.setup_token_env",
        "External agent setup-token env var",
        "LAZY_EXTERNAL_AGENT_SETUP_TOKEN",
    ),
    ConfigField("orchestrator.external_agents.external_agent.health_path", "External agent health path", "/api/health"),
    ConfigField("orchestrator.handoff.rounds", "Beacon loop rounds", "16", kind="number"),
    ConfigField("c2_require_beacon_hmac", "Require beacon HMAC", "true"),
    ConfigField("auto_privesc_on_checkin", "Auto privesc on check-in", "false"),
    ConfigField("auto_discover_on_checkin", "Auto discover on check-in", "false"),
    ConfigField("rotate_keys_on_boot", "Rotate keys on boot", "true"),
    ConfigField("sleep_jit_enabled", "Sleep jitter enabled", "true"),
    ConfigField("sleep_jit_pct_min", "Sleep jitter min pct", "30"),
    ConfigField("sleep_jit_pct_max", "Sleep jitter max pct", "60"),
    ConfigField("sleep_activation_delay_min", "Activation delay min", "0s"),
    ConfigField("sleep_activation_delay_max", "Activation delay max", "0s"),
    ConfigField("persistence_cron_schedule", "Persistence cron schedule", "*/5 * * * *"),
    ConfigField("persistence_service_name", "Persistence service name", "sysmaint"),
    ConfigField("auto_pwn_stealth", "auto_pwn stealth (low|medium|high|paranoid)", "low"),
    ConfigField("auto_pwn_enable_pivot", "auto_pwn auto pivot", "false"),
    ConfigField("auto_pwn_enable_privesc", "auto_pwn auto privesc", "false"),
    ConfigField("auto_pwn_cover_all", "auto_pwn coverage mode (--all)", "false"),
    ConfigField("auto_pwn_foothold_cap", "auto_pwn foothold cap", "8"),
    ConfigField("auto_pwn_coverage_max_vectors", "auto_pwn coverage max vectors", "80"),
    ConfigField("loop_windows_mutation_fallback", "Windows mutation fallback", "false", kind="bool"),
    ConfigField("auto_pwn_vector_timeout_sec", "auto_pwn vector timeout sec", "45"),
    ConfigField("auto_pwn_retry_budget_sec", "auto_pwn retry budget sec", "180"),
    ConfigField("auto_pwn_confidence_floor", "auto_pwn confidence floor (0-1)", "0.65"),
    ConfigField("auto_pwn_port_confidence", "auto_pwn port confidence (0-1)", "0.9"),
    ConfigField("c2_decoy_mode", "C2 decoy mode (off|page|deny|maze)", "page", kind="enum"),
    ConfigField("c2_operator_ip_allowlist", "C2 operator IP allowlist", "127.0.0.1"),
    ConfigField("orchestrator.decoy.mode", "Loop decoy mode (off|page|deny|maze)", "page", kind="enum"),
    ConfigField("orchestrator.honeytokens.enabled", "Honeytokens planted", "false", kind="bool"),
    ConfigField("orchestrator.honeytokens.canary_url", "Honeytoken canary callback URL", ""),
    ConfigField("orchestrator.prompt_packs.enabled", "Prompt packs enabled", "false", kind="bool"),
    ConfigField("orchestrator.prompt_packs.targets", "Prompt pack targets (comma separated)", ""),
    ConfigField("orchestrator.prompt_packs.legacy_signatures", "Prompt pack legacy signatures (comma)", ""),
    ConfigField("orchestrator.mrhyde.enabled", "Mr Hyde campaign hider (Linux beacon)", "false", kind="bool"),
    ConfigField("orchestrator.masquerade.enabled", "Masquerade shield (fake stack)", "true", kind="bool"),
    ConfigField("orchestrator.masquerade.profile", "Masquerade profile", "tomcat9"),
    ConfigField("orchestrator.masquerade.proxy.enabled", "Machine-wide masquerade proxy", "false", kind="bool"),
    ConfigField("orchestrator.affinity.enabled", "Provider session affinity", "false", kind="bool"),
    ConfigField("orchestrator.affinity.header_mode", "Affinity header mode (off|auto|custom)", "off", kind="enum"),
    ConfigField("orchestrator.affinity.header", "Affinity header name (custom)", ""),
    ConfigField(
        "orchestrator.affinity.prompt_cache_key", "Affinity prompt cache key (off|auto|session)", "off", kind="enum"
    ),
    ConfigField("orchestrator.behavior_check.enabled", "Banner behavior double-check", "true", kind="bool"),
    ConfigField(
        "orchestrator.confirm_destructive",
        "Confirm destructive actions (bypass when off)",
        "true",
        kind="bool",
    ),
    ConfigField("orchestrator.emulation.enabled", "Adversarial emulation enabled", "true", kind="bool"),
    ConfigField("orchestrator.emulation.auto_queue", "Emulation auto-queue from loop", "true", kind="bool"),
    ConfigField(
        "orchestrator.emulation.risk_ceiling", "Emulation risk ceiling (low|medium|high)", "medium", kind="enum"
    ),
    ConfigField("orchestrator.emulation.planner_llm_tiebreak", "Emulation planner LLM tie-break", "false", kind="bool"),
    ConfigField("orchestrator.selectors.emulation", "Emulation selector enabled", "true", kind="bool"),
    ConfigField("orchestrator.environment.LAZYOWN_AUTONOMOUS", "LAZYOWN_AUTONOMOUS", "false", kind="bool"),
    ConfigField("orchestrator.environment.AUTO_CHAIN_SELECTOR", "AUTO_CHAIN_SELECTOR", "true", kind="bool"),
    ConfigField("orchestrator.environment.AUTO_CHAIN_SELECTOR_LAB", "AUTO_CHAIN_SELECTOR_LAB", "true", kind="bool"),
    ConfigField(
        "orchestrator.environment.AD_LAB_INSTALL_PATH",
        "AD lab install path",
        "sessions/ad-training-lab",
    ),
    ConfigField(
        "orchestrator.environment.GYM_INSTALL_PATH",
        "Gym storage path (heavy exports on another disk)",
        "sessions/gym-storage",
    ),
    ConfigField("orchestrator.loop_intel.task_brief.enabled", "Loop task brief in prompts", "true", kind="bool"),
    ConfigField("orchestrator.loop_intel.execution_guards.enabled", "Loop poll/fail guards", "true", kind="bool"),
    ConfigField("orchestrator.loop_intel.execution_guards.poll_repeat", "Poll guard repeats", "3", kind="number"),
    ConfigField("orchestrator.loop_intel.execution_guards.fail_repeat", "Fail guard repeats", "3", kind="number"),
    ConfigField(
        "orchestrator.loop_intel.execution_guards.shadow", "Guard shadow mode (detect only)", "false", kind="bool"
    ),
    ConfigField("orchestrator.loop_intel.tool_rag.enabled", "Tool RAG projection", "false", kind="bool"),
    ConfigField("orchestrator.loop_intel.tool_rag.top_k", "Tool RAG top-k", "12", kind="number"),
    ConfigField("orchestrator.loop_intel.context_telemetry.enabled", "Context telemetry", "false", kind="bool"),
    ConfigField("orchestrator.loop_intel.cache_prefix.enabled", "Cache-prefix prompt ordering", "true", kind="bool"),
    ConfigField("orchestrator.loop_intel.coverage_frontier.enabled", "Coverage frontier block", "true", kind="bool"),
    ConfigField("orchestrator.loop_intel.dreamer.enabled", "Dreamer consolidation", "false", kind="bool"),
    ConfigField("orchestrator.loop_intel.triage_model.enabled", "Advisory finding triage", "false", kind="bool"),
    ConfigField("orchestrator.loop_intel.triage_model.min_confidence", "Triage min confidence", "0.5", kind="number"),
    ConfigField("orchestrator.loop_intel.noise_governor.enabled", "Target noise governor", "false", kind="bool"),
    ConfigField("orchestrator.loop_intel.noise_governor.rps", "Noise governor req/s per host", "2", kind="number"),
    ConfigField("orchestrator.loop_intel.ask_operator.enabled", "Worker can ask the operator", "true", kind="bool"),
    ConfigField("orchestrator.loop_intel.runtime_guard.enabled", "Unified runtime risk guard", "true", kind="bool"),
    ConfigField("orchestrator.loop_intel.runtime_guard.mode", "Runtime guard mode (enforce/warn/off)", "enforce"),
    ConfigField(
        "orchestrator.loop_intel.runtime_guard.chain_enabled",
        "Runtime guard on chain steps",
        "true",
        kind="bool",
    ),
    ConfigField(
        "orchestrator.loop_intel.runtime_guard.exploit_enabled",
        "Runtime guard on auto_pwn exploit vectors",
        "true",
        kind="bool",
    ),
    ConfigField(
        "orchestrator.loop_intel.runtime_guard.fail_closed",
        "Runtime guard fails closed",
        "true",
        kind="bool",
    ),
    ConfigField(
        "orchestrator.loop_intel.runtime_guard.read_only_first_contact",
        "Read-only first contact on unknown targets",
        "true",
        kind="bool",
    ),
    ConfigField("orchestrator.loop_intel.egress_guard.enabled", "Egress allowlist guard", "true", kind="bool"),
    ConfigField("orchestrator.loop_intel.egress_guard.mode", "Egress guard mode (enforce/monitor/off)", "monitor"),
    ConfigField("orchestrator.loop_intel.output_language.language", "Auto-loop output language", "en"),
    ConfigField(
        "orchestrator.loop_intel.workspace.allow_delete",
        "Workspace browser allows delete",
        "false",
        kind="bool",
    ),
    ConfigField("orchestrator.beaconing.enabled", "Beaconing catalogue enabled", "true", kind="bool"),
    ConfigField("orchestrator.beaconing.default_beacon", "Default beacon family", "go_linux"),
    ConfigField("orchestrator.beaconing.protocol", "Beacon protocol (hybrid_pq)", "hybrid_pq", kind="enum"),
    ConfigField(
        "orchestrator.beaconing.auto_loop_require_full_itinerary",
        "auto_loop requires complete beacon itinerary",
        "true",
        kind="bool",
    ),
    ConfigField("orchestrator.beaconing.mutation_enabled", "Beacon mutation enabled", "true", kind="bool"),
    ConfigField(
        "orchestrator.loop_intel.ask_operator.timeout_sec", "Operator question timeout (s)", "900", kind="number"
    ),
)


PACING_FIELDS = (
    ConfigField("orchestrator.pacing.enabled", "Loop pacing enabled", "true", kind="bool"),
    ConfigField("orchestrator.pacing.jitter_pct_min", "Loop jitter min pct", "0", kind="number"),
    ConfigField("orchestrator.pacing.jitter_pct_max", "Loop jitter max pct", "10", kind="number"),
    ConfigField("orchestrator.pacing.max_delay_sec", "Loop max delay sec", "300", kind="number"),
    ConfigField("orchestrator.pacing.round_sleep_sec", "Loop round sleep sec", "0", kind="number"),
    ConfigField(
        "orchestrator.pacing.sleeper_windows",
        "Sleeper windows (HH:MM-HH:MM, comma-separated)",
        "22:00-06:00",
        kind="windows",
    ),
    ConfigField(
        "orchestrator.pacing.edr_pause_ranges",
        "EDR pause ranges (level:low-high, comma-separated)",
        "1:2-5,2:5-15",
        kind="ranges",
    ),
)


def _coerce(raw) -> int | float | bool | str:
    """Coerce a form string into bool/int when it clearly is one."""
    text = str(raw).strip().lower()
    if text in ("true", "yes", "on"):
        return True
    if text in ("false", "no", "off"):
        return False
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return raw


def parse_sleeper_windows(raw: str) -> tuple[list[str], list[str]]:
    """Parse a comma-separated sleeper-window string.

    Each window must match ``HH:MM-HH:MM`` (validated against
    :data:`modules.orchestrator_config.SLEEPER_WINDOW_RE`). The parser is
    lenient on surrounding whitespace and empty entries.

    Args:
        raw: Operator text such as ``"22:00-06:00, 12:00-13:00"``.

    Returns:
        A ``(valid, invalid)`` pair: the accepted windows and the tokens
        that failed validation.
    """
    from modules.orchestrator_config import SLEEPER_WINDOW_RE

    valid: list[str] = []
    invalid: list[str] = []
    for token in str(raw or "").split(","):
        window = token.strip()
        if not window:
            continue
        if SLEEPER_WINDOW_RE.match(window):
            valid.append(window)
        else:
            invalid.append(window)
    return valid, invalid


def format_sleeper_windows(value: object) -> str:
    """Render stored sleeper windows as an editable comma-separated string."""
    if isinstance(value, (list, tuple)):
        return ", ".join(str(window) for window in value)
    return "" if value is None else str(value)


def parse_edr_pause_ranges(raw: str) -> tuple[dict[int, list[float]], list[str]]:
    """Parse ``level:low-high`` pause ranges from a compact string.

    Args:
        raw: Operator text such as ``"1:2-5,2:5-15"``.

    Returns:
        A ``(ranges, invalid)`` pair where ``ranges`` maps a defense level
        to a ``[low, high]`` pair with ``0 <= low <= high`` and ``invalid``
        holds the tokens that failed to parse.
    """
    ranges: dict[int, list[float]] = {}
    invalid: list[str] = []
    for token in str(raw or "").split(","):
        entry = token.strip()
        if not entry:
            continue
        try:
            level_text, bounds = entry.split(":", 1)
            low_text, high_text = bounds.split("-", 1)
            level = int(level_text.strip())
            low = float(low_text.strip())
            high = float(high_text.strip())
        except (ValueError, AttributeError):
            invalid.append(entry)
            continue
        if 0 <= low <= high:
            ranges[level] = [low, high]
        else:
            invalid.append(entry)
    return ranges, invalid


def format_edr_pause_ranges(value: object) -> str:
    """Render stored EDR pause ranges as an editable compact string."""
    if not isinstance(value, dict):
        return "" if value is None else str(value)
    parts: list[str] = []
    for level in sorted(value, key=lambda item: str(item)):
        bounds = value[level]
        try:
            low, high = bounds[0], bounds[1]
        except (TypeError, IndexError, KeyError):
            continue
        low_text = int(low) if float(low).is_integer() else low
        high_text = int(high) if float(high).is_integer() else high
        parts.append(f"{level}:{low_text}-{high_text}")
    return ",".join(parts)


def _payload_value(payload: dict, key: str):
    """Read one payload value by plain or dotted key."""
    node: object = payload
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _payload_assign(payload: dict, key: str, value: object) -> None:
    """Write one payload value by plain or dotted key."""
    parts = key.split(".")
    node = payload
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def _widget_id(key: str) -> str:
    """Return a textual-safe widget id for one config key."""
    return f"cfg-{key.replace('.', '-')}"
