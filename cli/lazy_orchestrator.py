"""Orchestrator admin console for the autonomous loop.

A Textual TUI in the spirit of the marketplace configurator:

- Now: kill-chain phase + current loop stage + what the loop is executing
  right now (task, workers, live activity tail);
- Config: every payload knob the runner reads (rounds, workers,
  heartbeat, verb timeout, agentic flags, NOA, proxy);
- Pipeline: orchestrator stages with enable/disable toggles;
- Verbs: auto-verb registry with a searchable command picker;
- Triggers: scheduler triggers with YAML seeds + runtime controls;
- Playbooks/Gyms/Chains/BOFs/Beacon loop/Profiles: YAML asset tabs managed
  by the ``OrchestratorAssetsMixin`` (Beacon loop edits the editable
  ``config/beacon_loop.yaml`` action ladder); Models and Guard rules live here.
- Models: the LLM failover chain (add/remove members);
- Guard: the intercept rules (add/remove).

Edits persist straight to ``payload.json`` (or a sandbox path in tests)
through ``core.config``; playbook changes are confined to the playbooks
directory and written atomically.
"""

from __future__ import annotations

import re
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
)

from cli.orchestrator_assets_tabs import CONFIG_FIELDS, PACING_FIELDS, OrchestratorAssetsMixin, _widget_id
from cli.tui_forms import (
    ConfirmModal,
    FormModal,
    SearchSelectModal,
    TextEditorModal,
)
from modules.jsonl_tail import JsonlTail

POLL_SEC = 0.5
NOW_LINES = 400
STAGE_LABELS = (
    ("lazy_scope", "scope"),
    ("lazy_asset", "assets"),
    ("lazy_enrich", "enrich"),
    ("lazy_planner", "plan"),
    ("lazy_frontier", "queue"),
    ("lazy_worker", "work"),
    ("lazy_guard", "guard"),
    ("lazy_traffic", "traffic"),
    ("lazy_finding", "find"),
    ("lazy_retest", "retest"),
    ("lazy_compact", "compact"),
    ("lazy_trace", "trace"),
)


def discover_shell_commands() -> list[str]:
    """Return every routable shell command name.

    The pre-built ``cli/command_index.json`` catalogue is authoritative
    when present. When it is stale or missing the source tree is scanned
    with the same ``do_*`` method convention cmd2 uses.

    Returns:
        Sorted unique command names without the ``do_`` prefix.
    """
    names: set[str] = set()
    try:
        from cli.palette import all_commands

        for row in all_commands():
            name = str(row.get("name", ""))
            if name.startswith("do_") and len(name) > 3:
                names.add(name[3:])
    except Exception:
        names.clear()
    if not names:
        root = Path(__file__).resolve().parent.parent
        sources = [root / "lazyown.py", *(root / "cli" / "commands").glob("*.py")]
        pattern = re.compile(r"^\s*def do_([A-Za-z][A-Za-z0-9_]*)\s*\(", re.MULTILINE)
        for source in sources:
            try:
                text = source.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            names.update(pattern.findall(text))
    return sorted(names)


def command_descriptions() -> dict[str, str]:
    """Return ``{command: summary}`` from the palette index when available."""
    try:
        from cli.palette import all_commands

        return {
            str(row["name"])[3:]: str(row.get("summary") or "")
            for row in all_commands()
            if str(row.get("name", "")).startswith("do_") and len(str(row["name"])) > 3
        }
    except Exception:
        return {}


def verb_candidates() -> list[tuple[str, str]]:
    """Return searchable ``(verb, description)`` pairs for the picker.

    Built-in and operator-defined auto verbs come first because they are
    the primary loop surface; every remaining shell command follows.
    """
    from modules.orchestrator_config import effective_verbs

    descriptions = command_descriptions()
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    try:
        entries = effective_verbs()
    except Exception:
        entries = []
    for entry in entries:
        name = str(entry.get("name", "")).strip()
        if not name or name in seen:
            continue
        source = "custom verb" if entry.get("source") == "custom" else "auto verb"
        detail = str(entry.get("description") or "").strip() or descriptions.get(name, "")
        pairs.append((name, f"[{source}] {detail}".strip()))
        seen.add(name)
    for name in discover_shell_commands():
        if name in seen:
            continue
        pairs.append((name, descriptions.get(name, "shell command")))
        seen.add(name)
    return pairs


class LazyOrchestratorApp(OrchestratorAssetsMixin, App[None]):
    """Admin console: Now / Config / Verbs / Chains / Models / Guard / Harness."""

    CSS = """
    #now-killchain { height: 3; border: round $accent; padding: 0 1; }
    #now-stage { height: 3; border: round $warning; padding: 0 1; }
    #now-status { height: 5; border: round $primary; padding: 0 1; }
    #now-log { height: 1fr; border: round $primary; }
    #config-status { height: 3; color: $text-muted; }
    #chains-detail, #profiles-detail, #playbooks-detail, #gyms-detail, #bofs-detail { height: 10;
        border: round $secondary; padding: 0 1; }
    #beacon-actions-detail { height: 6; border: round $secondary; padding: 0 1; }
    DataTable { height: 1fr; }
    .modal-box { width: 70; height: auto; padding: 1 2; background: $surface;
                 border: round $accent; }
    .modal-box-wide { width: 100; height: 38; padding: 1 2; background: $surface;
                      border: round $accent; }
    .modal-title { text-style: bold; padding-bottom: 1; }
    .modal-label { padding-top: 1; }
    .modal-hint { color: $text-muted; padding-top: 1; }
    .modal-error { color: $error; padding-top: 1; }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh", "Refresh"),
        Binding("s", "save_config", "Save config"),
        Binding("t", "seed_triggers", "Seed triggers"),
        Binding("space", "toggle_item", "Toggle"),
        Binding("a", "add_item", "Add"),
        Binding("e", "edit_item", "Edit"),
        Binding("d", "delete_item", "Delete"),
        Binding("x", "run_cron_item", "Run cron"),
    ]

    def __init__(
        self,
        payload_path: str | Path | None = None,
        task_id: str = "",
        shell: object | None = None,
        param_root: str | Path | None = None,
    ) -> None:
        """Bind the console to a payload file and an optional task.

        Args:
            payload_path: Optional payload file override (tests).
            task_id: Task identifier the console attaches to.
            shell: Optional parent shell, used to push newly declared
                parameters into the live ``params`` dict so they are
                substitutable in the same session.
            param_root: Optional repository root override for the
                parameter registry (sandboxed tests).
        """
        super().__init__()
        self._payload_path = Path(payload_path) if payload_path else None
        self._chains_dir_override: Path | None = None
        self._playbooks_dir_override: Path | None = None
        self._bofs_dir_override: Path | None = None
        self._param_root_override: Path | None = Path(param_root) if param_root else None
        self.task_id = task_id
        self.shell = shell
        self._tail: JsonlTail | None = None
        self._tail_task = ""
        self._now_lines: list[str] = []
        self._worker_command: dict[str, str] = {}

    def _param_root(self) -> Path | None:
        """Return the parameter registry root override, if any."""
        return self._param_root_override

    def compose(self) -> ComposeResult:
        """Build the four panes."""
        yield Header(show_clock=True)
        with TabbedContent(id="tabs"):
            with TabPane("Now", id="tab-now"):
                with Vertical():
                    yield Static("killchain: --", id="now-killchain")
                    yield Static("stage: --", id="now-stage")
                    yield Static("waiting for a task...", id="now-status")
                    yield RichLog(markup=False, highlight=False, max_lines=NOW_LINES, id="now-log")
            with TabPane("Config", id="tab-config"):
                with VerticalScroll():
                    for spec in CONFIG_FIELDS:
                        yield Static(spec.label, classes="modal-label")
                        yield Input(placeholder=spec.placeholder, id=_widget_id(spec.key))
                    yield Button("Save config", id="config-save", variant="primary")
                    yield Static("", id="config-status")
            with TabPane("Prompts", id="tab-prompts"):
                with Vertical():
                    yield DataTable(id="prompts-table")
                    yield Static(
                        "auto-loop prompts: select a row; edit opens the body editor, clear restores the default",
                        id="prompts-detail",
                    )
                    with Horizontal():
                        yield Button("Edit prompt", id="prompts-edit", variant="primary")
                        yield Button("Restore previous", id="prompts-restore", variant="default")
                        yield Button("Clear override", id="prompts-clear", variant="warning")
            with TabPane("Pacing", id="tab-pacing"):
                with VerticalScroll():
                    yield Static(
                        "jitter and sleeper controls for the autonomous loop",
                        classes="modal-label",
                    )
                    for spec in PACING_FIELDS:
                        yield Static(spec.label, classes="modal-label")
                        yield Input(placeholder=spec.placeholder, id=_widget_id(spec.key))
                    yield Button("Save pacing", id="pacing-save", variant="primary")
                    yield Static("", id="pacing-status")
            with TabPane("Pipeline", id="tab-pipeline"):
                yield DataTable(id="stages-table")
            with TabPane("Verbs", id="tab-verbs"):
                yield DataTable(id="verbs-table")
            with TabPane("Triggers", id="tab-triggers"):
                with Vertical():
                    yield DataTable(id="triggers-table")
                    yield Static("seeded YAML triggers refresh the table", id="triggers-detail")
            with TabPane("Cron", id="tab-cron"):
                with Vertical():
                    yield DataTable(id="cron-table")
                    yield Static(
                        "persistent campaign cron jobs (SQLite); space toggles, a adds, x runs, d removes",
                        id="cron-detail",
                    )
            with TabPane("Playbooks", id="tab-playbooks"):
                with Vertical():
                    yield DataTable(id="playbooks-table")
                    yield Static("select a playbook to preview it", id="playbooks-detail")
            with TabPane("Gyms", id="tab-gyms"):
                with Vertical():
                    yield DataTable(id="gyms-table")
                    yield Static("select a gym to preview its state", id="gyms-detail")
            with TabPane("Chains", id="tab-chains"):
                with Vertical():
                    yield DataTable(id="chains-table")
                    yield Static("select a chain to preview its steps", id="chains-detail")
            with TabPane("BOFs", id="tab-bofs"):
                with Vertical():
                    yield DataTable(id="bofs-table")
                    yield Static(
                        "BOF YAML contracts; space stages the compiled artifact",
                        id="bofs-detail",
                    )
            with TabPane("Beacon loop", id="tab-beacon"):
                with Vertical():
                    yield DataTable(id="beacon-actions-table")
                    yield Static(
                        "beacon loop action ladder (config/beacon_loop.yaml); a adds, e edits, d removes",
                        id="beacon-actions-detail",
                    )
                    with Horizontal():
                        yield Button("Add action", id="beacon-add", variant="primary")
                        yield Button("Edit action", id="beacon-edit", variant="default")
                        yield Button("Remove action", id="beacon-delete", variant="warning")
            with TabPane("Profiles", id="tab-profiles"):
                with Vertical():
                    yield DataTable(id="profiles-table")
                    yield Static("select a profile to activate it", id="profiles-detail")
            with TabPane("Models", id="tab-models"):
                yield DataTable(id="models-table")
            with TabPane("Params", id="tab-params"):
                with Vertical():
                    yield DataTable(id="params-table")
                    yield Static(
                        "operator parameters are reusable by every addon: name them generically",
                        id="params-detail",
                    )
            with TabPane("Guard", id="tab-guard"):
                yield DataTable(id="guard-table")
            with TabPane("Harness", id="tab-harness"):
                with VerticalScroll():
                    yield DataTable(id="harness-table")
                    yield Static("", id="harness-detail")
                    yield Static("Saturation threshold (0.01-0.99)", classes="modal-label")
                    yield Input(placeholder="0.85", id="cfg-guardrails-saturation")
                    yield Static("Capacity per tier (core, mission, support)", classes="modal-label")
                    yield Input(placeholder="10000", id="cfg-guardrails-cap-core")
                    yield Input(placeholder="2000", id="cfg-guardrails-cap-mission")
                    yield Input(placeholder="512", id="cfg-guardrails-cap-support")
                    with Horizontal():
                        yield Button("Save harness", id="harness-save", variant="primary")
                        yield Button("Warm restart", id="harness-restart", variant="warning")
                        yield Button("Re-arm", id="harness-rearm", variant="default")
            with TabPane("Skills", id="tab-skills"):
                with Vertical():
                    yield DataTable(id="skills-table")
                    yield Static(
                        "loop skill packs in improvement order; select a row and press space to toggle",
                        id="skills-detail",
                    )
        yield Footer()

    def on_mount(self) -> None:
        """Load the payload into the form and refresh the data tables."""
        self.title = "lazy_orchestrator"
        self._load_payload_into_form()
        self._refresh_stages()
        self._refresh_prompts()
        self._refresh_verbs()
        self._refresh_triggers()
        self._refresh_cron()
        self._refresh_playbooks()
        self._refresh_gyms()
        self._refresh_chains()
        self._refresh_bofs()
        self._refresh_beacon_actions()
        self._refresh_profiles()
        self._refresh_models()
        self._refresh_params()
        self._refresh_guard()
        self._load_guardrails_into_form()
        self._refresh_harness()
        self._refresh_skills()
        self.set_interval(POLL_SEC, self._poll_now)

    def toggle_stage(self, name: str) -> bool:
        """Flip one pipeline stage on/off and persist it."""
        from modules.orchestrator_config import set_stage, stage_enabled

        enabled = not stage_enabled(name)
        set_stage(name, enabled)
        self._refresh_stages()
        return enabled

    def toggle_verb(self, name: str) -> bool:
        """Flip one auto verb on/off and persist it in its owning layer."""
        from modules.orchestrator_config import upsert_verb, verb_enabled
        from modules.verb_catalog import catalog_enabled, catalog_source, set_enabled

        source = catalog_source(name)
        if source is not None:
            enabled = not bool(catalog_enabled(name))
            set_enabled(name, enabled)
            self._refresh_verbs()
            return enabled
        enabled = not verb_enabled(name)
        upsert_verb(name, enabled=enabled)
        self._refresh_verbs()
        return enabled

    def add_auto_verb(
        self,
        name: str,
        keywords: str = "",
        needs_target: str = "true",
        description: str = "",
        phases: str = "",
    ) -> dict:
        """Register a new operator-defined auto verb."""
        from modules.orchestrator_config import upsert_verb

        entry = upsert_verb(
            name,
            enabled=True,
            keywords=[word.strip() for word in str(keywords).split(",") if word.strip()],
            phases=[phase.strip() for phase in str(phases).split(",") if phase.strip()],
            needs_target=str(needs_target).strip().lower() not in ("false", "no", "0", "off"),
            description=description or f"operator-defined verb {name}",
            custom=True,
        )
        self._refresh_verbs()
        return entry

    def remove_auto_verb(self, name: str) -> bool:
        """Delete a custom verb, or disable a built-in one."""
        from modules.orchestrator_config import remove_verb

        removed = remove_verb(name)
        self._refresh_verbs()
        return bool(removed)

    def _resolve_task(self) -> str:
        """Pick the requested task or the newest running/running-ish one."""
        if self.task_id:
            return self.task_id
        try:
            from modules.lazy_engine import TaskStore

            tasks = TaskStore().list()
        except Exception:
            return ""
        for record in reversed(tasks):
            if str(record.get("status", "")) in ("running", "queued", "paused"):
                self.task_id = str(record.get("task_id", ""))
                return self.task_id
        if tasks:
            self.task_id = str(tasks[-1].get("task_id", ""))
        return self.task_id

    def _poll_now(self) -> None:
        """Tail the active task's activity into the Now pane."""
        import modules.lazy_loop as _loop

        task_id = self._resolve_task()
        if not task_id:
            try:
                self.query_one("#now-killchain", Static).update(Text("killchain: --"))
                self.query_one("#now-stage", Static).update(Text("stage: --"))
                self.query_one("#now-status", Static).update(Text("waiting for a task..."))
            except Exception:
                pass
            return
        if self._tail is None or self._tail_task != task_id:
            self._tail_task = task_id
            self._tail = JsonlTail(_loop._store_path(f"activity_{task_id}.jsonl"))
            self._worker_command = {}
            self._now_lines = []
        records = self._tail.read_new(limit=50) if self._tail else []
        try:
            log = self.query_one("#now-log", RichLog)
        except Exception:
            log = None
        stage_name = ""
        for record in records:
            kind = str(record.get("kind", "event"))
            worker = str(record.get("worker", "engine"))
            text = " ".join(str(record.get("text", "")).split())[:200]
            line = f"[{kind}] {worker}: {text}"
            if log is not None:
                log.write(Text(line))
            self._now_lines.append(line)
            if kind == "tool":
                self._worker_command[worker] = text
            elif kind in ("finish", "settle"):
                self._worker_command.pop(worker, None)
            low = text.lower()
            if not stage_name and any(
                s in low
                for s in (
                    "lazy_scope",
                    "lazy_asset",
                    "lazy_enrich",
                    "lazy_planner",
                    "lazy_frontier",
                    "lazy_worker",
                    "lazy_guard",
                    "lazy_traffic",
                    "lazy_finding",
                    "lazy_retest",
                    "lazy_compact",
                    "lazy_trace",
                    "lazy_report",
                )
            ):
                for s in (
                    "lazy_scope",
                    "lazy_asset",
                    "lazy_enrich",
                    "lazy_planner",
                    "lazy_frontier",
                    "lazy_worker",
                    "lazy_guard",
                    "lazy_traffic",
                    "lazy_finding",
                    "lazy_retest",
                    "lazy_compact",
                    "lazy_trace",
                    "lazy_report",
                ):
                    if s in low:
                        stage_name = s
                        break
        try:
            kc = self.query_one("#now-killchain", Static)
            st = self.query_one("#now-stage", Static)
            status = self.query_one("#now-status", Static)
        except Exception:
            return
        try:
            from modules.killchain import KillChain

            phase = KillChain.current_phase()
            phases = list(KillChain.phases())
            labels = KillChain.phase_labels()
            parts = []
            for p in phases:
                if p == phase:
                    parts.append(f"[{labels.get(p, p)}●]")
                elif phases.index(p) < phases.index(phase):
                    parts.append(f"[{labels.get(p, p)}✓]")
                else:
                    parts.append(f"[{labels.get(p, p)} ]")
            kc.update(Text(" ".join(parts)))
        except Exception:
            kc.update(Text("killchain: --"))
        if stage_name:
            st.update(Text(f"stage: {stage_name}"))
        else:
            if self._now_lines:
                st.update(Text("stage: running"))
            else:
                st.update(Text("stage: --"))
        latest = self._now_lines[-1] if self._now_lines else "no activity yet"
        workers = ", ".join(f"{name}={cmd[:40]}" for name, cmd in list(self._worker_command.items())[:4]) or "idle"
        status.update(Text(f"task {task_id}\nworkers: {workers}\nlast: {latest[:160]}"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle the config and harness buttons."""
        if event.button.id == "config-save":
            self._submit_config_save()
            return
        if event.button.id == "pacing-save":
            self._submit_pacing_save()
            return
        if event.button.id == "prompts-edit":
            self._edit_selected_prompt()
            return
        if event.button.id == "prompts-restore":
            self._restore_selected_prompt()
            return
        if event.button.id == "prompts-clear":
            self._clear_selected_prompt()
            return
        if event.button.id == "beacon-add":
            self._add_beacon_action_dialog()
            return
        if event.button.id == "beacon-edit":
            self._edit_beacon_action_dialog()
            return
        if event.button.id == "beacon-delete":
            self._delete_beacon_action_dialog()
            return
        if event.button.id == "harness-save":
            self._submit_harness_save()
            return
        if event.button.id == "harness-restart":
            self.warm_restart_harness()
            return
        if event.button.id == "harness-rearm":
            self.rearm_harness()

    def _submit_config_save(self) -> None:
        """Persist the config form values into the payload."""
        values = {}
        for spec in CONFIG_FIELDS:
            try:
                values[spec.key] = str(self.query_one(f"#{_widget_id(spec.key)}", Input).value).strip()
            except Exception:
                continue
        self.save_config(values)
        try:
            self.query_one("#config-status", Static).update(
                Text(f"saved {len([v for v in values.values() if v])} key(s) to payload")
            )
        except Exception:
            pass

    def _submit_pacing_save(self) -> None:
        """Validate and persist the Pacing tab fields, then report status."""
        values = {}
        for spec in PACING_FIELDS:
            try:
                values[spec.key] = str(self.query_one(f"#{_widget_id(spec.key)}", Input).value).strip()
            except Exception:
                continue
        summary = self.save_pacing(values)
        errors = summary.get("errors") or []
        if errors:
            message = Text("; ".join(errors))
        else:
            message = Text(f"saved {summary.get('saved', 0)} pacing knob(s) to payload")
        try:
            self.query_one("#pacing-status", Static).update(message)
        except Exception:
            pass
        self._load_pacing_into_form()

    def _submit_harness_save(self) -> None:
        """Persist the harness form values and reconfigure the harness."""
        keys = ("saturation", "cap_core", "cap_mission", "cap_support")
        widget_ids = {
            "saturation": "cfg-guardrails-saturation",
            "cap_core": "cfg-guardrails-cap-core",
            "cap_mission": "cfg-guardrails-cap-mission",
            "cap_support": "cfg-guardrails-cap-support",
        }
        values = {}
        for name, widget_id in widget_ids.items():
            try:
                values[name] = str(self.query_one(f"#{widget_id}", Input).value).strip()
            except Exception:
                values[name] = ""
        guard = self.save_guardrails(values)
        try:
            self.query_one("#harness-detail", Static).update(
                Text(f"harness saved: threshold={guard.get('saturation_threshold')} capacity={guard.get('capacity')}")
            )
        except Exception:
            pass

    def action_refresh(self) -> None:
        """Reload tables and form from disk."""
        self._refresh_stages()
        self._refresh_prompts()
        self._refresh_verbs()
        self._refresh_triggers()
        self._refresh_cron()
        self._refresh_playbooks()
        self._refresh_gyms()
        self._refresh_chains()
        self._refresh_bofs()
        self._refresh_beacon_actions()
        self._refresh_profiles()
        self._refresh_models()
        self._refresh_params()
        self._refresh_guard()
        self._load_payload_into_form()
        self._refresh_skills()

    def action_seed_triggers(self) -> None:
        """Seed triggers from config/orchestrator.yaml."""
        try:
            res = self.seed_triggers_from_yaml()
            try:
                panel = self.query_one("#triggers-detail", Static)
                panel.update(Text(f"seeded from YAML: {res}"))
            except Exception:
                pass
        except Exception as exc:
            try:
                panel = self.query_one("#triggers-detail", Static)
                panel.update(Text(f"seed triggers failed: {exc}"))
            except Exception:
                pass

    def _refresh_params(self) -> None:
        """Render the shared parameter catalog into the params table."""
        try:
            table = self.query_one("#params-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("name", "kind", "default", "source", "description")
        try:
            from core.param_registry import list_params

            for param in list_params(include_builtin=True):
                table.add_row(
                    param.name,
                    param.kind,
                    str(param.default)[:40],
                    param.source,
                    param.description[:80],
                    key=param.name,
                )
        except Exception:
            return

    def create_param(
        self,
        name: str,
        kind: str = "string",
        default: str = "",
        description: str = "",
        category: str = "general",
    ) -> dict:
        """Declare a reusable parameter and publish it to the live shell.

        Args:
            name: Parameter name; generic names only.
            kind: Payload field kind.
            default: Default value.
            description: Help text shown to the operator.
            category: Payload schema category.

        Returns:
            Mapping describing the created parameter.
        """
        from core.param_registry import create_param, sync_shell_params

        param = create_param(
            name,
            kind=kind,
            default=default,
            description=description,
            category=category,
            root=self._param_root(),
        )
        if self.shell is not None:
            sync_shell_params(self.shell, root=self._param_root())
        self._refresh_params()
        return {
            "name": param.name,
            "kind": param.kind,
            "default": param.default,
            "description": param.description,
        }

    def update_param(
        self,
        name: str,
        default: str | None = None,
        description: str | None = None,
    ) -> dict:
        """Update a declared parameter and repaint the table.

        Args:
            name: Parameter name.
            default: New default value; ``None`` keeps the current one.
            description: New description; ``None`` keeps the current one.

        Returns:
            Mapping describing the updated parameter.
        """
        from core.param_registry import update_param

        param = update_param(
            name,
            default=default,
            description=description,
            root=self._param_root(),
        )
        self._refresh_params()
        return {
            "name": param.name,
            "kind": param.kind,
            "default": param.default,
            "description": param.description,
        }

    def delete_param(self, name: str) -> bool:
        """Delete an operator parameter and drop it from the live shell.

        Args:
            name: Parameter name.

        Returns:
            ``True`` when the parameter was removed.
        """
        from core.param_registry import delete_param

        try:
            delete_param(name, root=self._param_root())
        except KeyError:
            self.notify(f"{name} is a builtin parameter and cannot be deleted", severity="warning")
            return False
        shell = self.shell
        params = getattr(shell, "params", None) if shell is not None else None
        if isinstance(params, dict):
            params.pop(name, None)
        self._refresh_params()
        return True

    def list_loop_prompts(self) -> list[dict]:
        """Return the editable auto-loop prompt catalogue."""
        from modules.loop import loop_prompts

        return loop_prompts.catalog()

    def set_loop_prompt(self, prompt_id: str, text: str, note: str = "") -> dict:
        """Validate and persist one prompt override, then refresh the table."""
        from modules.loop import loop_prompts

        result = loop_prompts.set_override(prompt_id, text, source="lazy_orchestrator", note=note)
        self._refresh_prompts()
        return result

    def clear_loop_prompt(self, prompt_id: str) -> bool:
        """Clear one prompt override, then refresh the table."""
        from modules.loop import loop_prompts

        cleared = loop_prompts.clear_override(prompt_id)
        self._refresh_prompts()
        return cleared

    def list_loop_prompt_versions(self, prompt_id: str, limit: int = 50) -> list[dict]:
        """Return stored prompt revisions newest first."""
        from modules.loop import loop_prompts

        return loop_prompts.versions(prompt_id, limit=limit)

    def restore_loop_prompt(self, prompt_id: str, version: int) -> dict:
        """Reactivate one stored prompt revision and refresh the table."""
        from modules.loop import loop_prompts

        result = loop_prompts.restore_version(prompt_id, version)
        self._refresh_prompts()
        return result

    def _refresh_prompts(self) -> None:
        """Render the prompt catalogue table."""
        try:
            table = self.query_one("#prompts-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("id", "group", "lane", "kind", "overridden", "version", "label")
        try:
            for entry in self.list_loop_prompts():
                table.add_row(
                    entry["id"],
                    entry["group"],
                    entry["lane"],
                    entry["kind"],
                    "yes" if entry.get("overridden") else "no",
                    f"{entry.get('version', 0)}/{entry.get('versions', 0)}",
                    str(entry.get("label", ""))[:60],
                    key=entry["id"],
                )
        except Exception:
            return

    def _edit_selected_prompt(self) -> None:
        """Open the text editor for the selected prompt body."""
        prompt_id = self._selected_row("prompts-table")
        if not prompt_id:
            return
        try:
            from modules.loop import loop_prompts

            entry = loop_prompts.preview(prompt_id)
        except Exception as exc:
            self.notify(f"prompt unavailable: {exc}", severity="error")
            return

        def _done(text: str | None) -> None:
            if text is None:
                return
            try:
                self.set_loop_prompt(prompt_id, text)
                self.notify(f"prompt {prompt_id} saved")
            except ValueError as exc:
                self.notify(f"prompt rejected: {exc}", severity="error")

        body = str(entry.get("override") or entry.get("default") or "")
        self.push_screen(
            TextEditorModal(
                f"Prompt {prompt_id}",
                body,
                validator=lambda text: loop_prompts.validate(prompt_id, text),
                language="markdown",
                save_label="Save prompt",
            ),
            _done,
        )

    def _restore_selected_prompt(self) -> None:
        """Reactivate the revision before the current one, if any."""
        prompt_id = self._selected_row("prompts-table")
        if not prompt_id:
            return
        try:
            from modules.loop import loop_prompts, prompt_store

            current = prompt_store.current_version(prompt_id)
            rows = [row for row in loop_prompts.versions(prompt_id, limit=50) if int(row.get("version", 0)) != current]
            if not rows:
                self.notify(f"prompt {prompt_id} has no previous version")
                return
            target = rows[0]
            self.restore_loop_prompt(prompt_id, int(target.get("version", 0)))
            self.notify(f"prompt {prompt_id} restored to version {target.get('version')}")
        except Exception as exc:
            self.notify(f"restore rejected: {exc}", severity="error")

    def _clear_selected_prompt(self) -> None:
        """Restore the default body for the selected prompt."""
        prompt_id = self._selected_row("prompts-table")
        if not prompt_id:
            return
        if self.clear_loop_prompt(prompt_id):
            self.notify(f"prompt {prompt_id} restored to default")
        else:
            self.notify(f"prompt {prompt_id} has no override")

    def _selected_row(self, table_id: str) -> str:
        """Return the row key of the selected row, or empty string."""
        try:
            table = self.query_one(f"#{table_id}", DataTable)
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
            return str(key.value or "")
        except Exception:
            return ""

    def action_toggle_item(self) -> None:
        """Toggle the selected stage, auto verb, or chain."""
        tab = self._active_tab()
        if tab == "tab-pipeline":
            name = self._selected_row("stages-table")
            if name:
                self.toggle_stage(name)
        elif tab == "tab-verbs":
            name = self._selected_row("verbs-table")
            if name:
                self.toggle_verb(name)
        elif tab == "tab-triggers":
            try:
                trigger_id = int(self._selected_row("triggers-table"))
            except ValueError:
                return
            self.toggle_trigger(trigger_id)
        elif tab == "tab-cron":
            name = self._selected_row("cron-table")
            if name:
                self.toggle_cron(name)
        elif tab == "tab-chains":
            name = self._selected_row("chains-table")
            if name:
                self.toggle_chain(name)
        elif tab == "tab-gyms":
            name = self._selected_row("gyms-table")
            if name:
                self.toggle_gym(name)
        elif tab == "tab-profiles":
            name = self._selected_row("profiles-table")
            if name:
                self.activate_profile(name)
        elif tab == "tab-bofs":
            name = self._selected_row("bofs-table")
            if name:
                self.stage_bof_file(name)
        elif tab == "tab-skills":
            name = self._selected_row("skills-table")
            if name:
                self.toggle_loop_skill(name)

    def action_save_config(self) -> None:
        """Save the form values (keyboard shortcut)."""
        values = {}
        for spec in CONFIG_FIELDS:
            try:
                values[spec.key] = str(self.query_one(f"#{_widget_id(spec.key)}", Input).value).strip()
            except Exception:
                continue
        self.save_config(values)

    def _active_tab(self) -> str:
        """Return the active tab id."""
        try:
            return str(self.query_one("#tabs", TabbedContent).active)
        except Exception:
            return ""

    def action_add_item(self) -> None:
        """Open the add modal for the active tab."""
        tab = self._active_tab()
        if tab == "tab-triggers":

            def _picked_kind(value: str | None) -> None:
                if not value:
                    return

                def _done_trigger(values: dict | None) -> None:
                    if values is None:
                        return
                    self.add_trigger(value, values.get("every_sec", "0"), values.get("arg", ""))

                defaults = {"every_sec": "0", "arg": ""}
                self.push_screen(
                    FormModal(
                        f"Configure trigger {value}",
                        [("every_sec", "Interval seconds (0 = event)", "0"), ("arg", "Argument", "")],
                        defaults=defaults,
                    ),
                    _done_trigger,
                )

            self.push_screen(
                SearchSelectModal(
                    "Add trigger - choose a kind",
                    self.trigger_kind_options(),
                    placeholder="search trigger kind",
                ),
                _picked_kind,
            )
        elif tab == "tab-cron":

            def _done_cron(values: dict | None) -> None:
                if not values:
                    return
                name = str(values.get("name", "") or "").strip()
                schedule = str(values.get("schedule", "") or "").strip()
                kind = str(values.get("kind", "command") or "command").strip().lower()
                raw = str(values.get("payload", "") or "").strip()
                if kind == "command":
                    payload: dict = {"command": raw}
                elif kind == "chain":
                    bits = raw.split("|")
                    payload = {"chain": bits[0].strip(), "target": (bits[1] if len(bits) > 1 else "").strip()}
                else:
                    payload = {"goal": raw}
                try:
                    job = self.add_cron(name, schedule, kind, payload, values.get("misfire", "skip") or "skip")
                    self.notify(f"cron {job['name']} saved ({job['schedule']})")
                except Exception as exc:
                    self.notify(f"cron rejected: {exc}", severity="error")

            self.push_screen(
                FormModal(
                    "Add cron job",
                    [
                        ("name", "Job name", "nightly-recon"),
                        ("kind", "Kind (command|chain|task)", "command"),
                        ("schedule", "Schedule (HH:MM, every:N, 5-field cron)", "every:3600"),
                        ("payload", "Command, chain|target or goal", "lazynmap"),
                        ("misfire", "Misfire (skip|run_once)", "skip"),
                    ],
                    defaults={"kind": "command", "misfire": "skip"},
                ),
                _done_cron,
            )
        elif tab == "tab-models":

            def _done(values: dict | None) -> None:
                if values and values.get("name"):
                    self.add_model_member(values["name"], values.get("model", ""), values.get("priority", "0"))

            self.push_screen(
                FormModal(
                    "Add LLM member",
                    [
                        ("name", "Name", "groq-cloud"),
                        ("model", "Model", "groq:llama-3.3-70b-versatile"),
                        ("priority", "Priority", "5"),
                    ],
                ),
                _done,
            )
        elif tab == "tab-params":

            def _done_param(values: dict | None) -> None:
                if not (values and values.get("name")):
                    return
                try:
                    self.create_param(
                        values["name"],
                        values.get("kind", "string"),
                        values.get("default", ""),
                        values.get("description", ""),
                        values.get("category", "general"),
                    )
                except ValueError as exc:
                    self.notify(f"parameter not created: {exc}", severity="error")

            self.push_screen(
                FormModal(
                    "New shared parameter",
                    [
                        ("name", "Name (generic, reusable)", "c2_profile"),
                        ("kind", "Kind (string|integer|boolean|url)", "string"),
                        ("default", "Default value", ""),
                        ("description", "Description", "operator-declared parameter"),
                        ("category", "Category", "general"),
                    ],
                    defaults={"kind": "string", "category": "general"},
                ),
                _done_param,
            )
        elif tab == "tab-guard":

            def _done_rule(values: dict | None) -> None:
                if values and values.get("pattern"):
                    self.add_guard_rule(values["pattern"], values.get("action", "ask"), values.get("reason", ""))

            self.push_screen(
                FormModal(
                    "Add guard rule",
                    [
                        ("pattern", "Regex pattern", r"curl.*\|\s*(sh|bash)"),
                        ("action", "Action (allow|ask|deny)", "ask"),
                        ("reason", "Reason", "remote pipe"),
                    ],
                ),
                _done_rule,
            )
        elif tab == "tab-beacon":
            self._add_beacon_action_dialog()
        elif tab == "tab-verbs":

            def _picked(value: str | None) -> None:
                if not value:
                    return

                def _done_verb(values: dict | None) -> None:
                    if values and values.get("verb"):
                        self.add_auto_verb(
                            values["verb"],
                            values.get("keywords", ""),
                            values.get("needs_target", "true"),
                            values.get("description", ""),
                            values.get("phases", ""),
                        )

                defaults = {
                    "verb": value,
                    "keywords": value.replace("_", " "),
                    "needs_target": "true",
                    "phases": "",
                    "description": "",
                }
                self.push_screen(
                    FormModal(
                        f"Configure verb {value}",
                        [
                            ("verb", "Shell command name", "myscan"),
                            ("keywords", "Comma-separated keywords", "myscan, custom scan"),
                            ("phases", "Comma-separated kill-chain phases", "recon, exploit"),
                            ("needs_target", "Carries target (true|false)", "true"),
                            ("description", "Description", "operator-defined verb"),
                        ],
                        defaults=defaults,
                    ),
                    _done_verb,
                )

            self.push_screen(
                SearchSelectModal(
                    "Add auto verb - choose a command or verb",
                    verb_candidates(),
                    placeholder="search command or auto verb",
                ),
                _picked,
            )
        elif tab == "tab-playbooks":

            def _done_new(values: dict | None) -> None:
                if not (values and values.get("filename")):
                    return
                try:
                    self.create_playbook_file(
                        values["filename"],
                        values.get("name", ""),
                        values.get("description", ""),
                        values.get("platforms", "linux"),
                    )
                except (FileExistsError, ValueError) as exc:
                    self.notify(f"playbook not created: {exc}", severity="error")

            self.push_screen(
                FormModal(
                    "New playbook",
                    [
                        ("filename", "File name (e.g. apt_demo)", "apt_demo"),
                        ("name", "APT name", "Demo APT"),
                        ("description", "Description", "adversary emulation plan"),
                        ("platforms", "Comma-separated platforms", "linux, windows"),
                    ],
                    defaults={"platforms": "linux"},
                ),
                _done_new,
            )
        elif tab == "tab-gyms":

            def _done_new_gym(values: dict | None) -> None:
                if not (values and values.get("id")):
                    return
                from modules.redteam_gym import create_gym

                phases = [part.strip() for part in str(values.get("phases", "")).split(",") if part.strip()]
                try:
                    result = create_gym(
                        values["id"],
                        name=values.get("name", ""),
                        scenario=values.get("scenario", "metasploitable"),
                        objective=values.get("objective", ""),
                        description=values.get("description", ""),
                        difficulty=values.get("difficulty", "easy"),
                        chain=values.get("chain", ""),
                        phases=phases or None,
                        max_points=int(values.get("max_points", "1000") or 1000),
                        elo_bonus=int(values.get("elo_bonus", "100") or 100),
                    )
                except ValueError as exc:
                    self.notify(f"gym not created: {exc}", severity="error")
                    return
                if not result.get("success"):
                    self.notify(f"gym not created: {result.get('error', '')}", severity="error")
                    return
                self._refresh_gyms()

            self.push_screen(
                FormModal(
                    "New gym definition",
                    [
                        ("id", "Gym ID (file stem)", "my_gym"),
                        ("name", "Display name", "My Gym"),
                        ("scenario", "Lab scenario or range", "metasploitable"),
                        ("objective", "Objective", "Root the target"),
                        ("difficulty", "Difficulty (easy|medium|hard)", "easy"),
                        ("chain", "Optional APT chain", ""),
                        ("phases", "Comma-separated phases", "enum, exploit"),
                        ("max_points", "Max points", "1000"),
                        ("elo_bonus", "ELO bonus", "100"),
                    ],
                    defaults={"difficulty": "easy", "phases": "enum, exploit"},
                ),
                _done_new_gym,
            )
        elif tab == "tab-chains":

            def _done_chain(playbook: str | None) -> None:
                if playbook:
                    self.generate_chain(playbook)

            self.push_screen(
                SearchSelectModal(
                    "Generate chain from playbook",
                    self.playbook_candidates(),
                    placeholder="search playbook engine key",
                ),
                _done_chain,
            )
        elif tab == "tab-bofs":

            def _done_bof(values: dict | None) -> None:
                if not (values and values.get("filename")):
                    return
                try:
                    self.create_bof_file(
                        values["filename"],
                        values.get("name", ""),
                        values.get("description", ""),
                        values.get("client", "blacksandbeacon"),
                    )
                except (FileExistsError, ValueError) as exc:
                    self.notify(f"bof not created: {exc}", severity="error")

            self.push_screen(
                FormModal(
                    "New BOF configuration",
                    [
                        ("filename", "File name (e.g. my_bof)", "my_bof"),
                        ("name", "BOF name", "my_bof"),
                        ("description", "Capability description", "BOF capability"),
                        ("client", "Delivering client (beacon|blacksandbeacon)", "blacksandbeacon"),
                    ],
                    defaults={"client": "blacksandbeacon"},
                ),
                _done_bof,
            )

    def action_edit_item(self) -> None:
        """Edit the selected playbook YAML, LLM member priority or parameter."""
        tab = self._active_tab()
        if tab == "tab-beacon":
            self._edit_beacon_action_dialog()
            return
        if tab == "tab-playbooks":
            filename = self._selected_row("playbooks-table")
            if filename:
                self._edit_playbook(filename)
            return
        if tab == "tab-bofs":
            filename = self._selected_row("bofs-table")
            if filename:
                self._edit_bof(filename)
            return
        if tab == "tab-gyms":
            gym_id = self._selected_row("gyms-table")
            if gym_id:
                self._edit_gym(gym_id)
            return
        if tab == "tab-params":
            name = self._selected_row("params-table")
            if not name:
                return
            current = ""
            current_desc = ""
            try:
                from core.param_registry import load_entries

                entry = load_entries().get(name)
                if entry is None:
                    self.notify(f"{name} is a builtin parameter and cannot be edited", severity="warning")
                    return
                current = str(entry.default)
                current_desc = entry.description
            except Exception:
                return

            def _done_param(values: dict | None) -> None:
                if values is None:
                    return
                self.update_param(name, values.get("default", current), values.get("description", current_desc))

            self.push_screen(
                FormModal(
                    f"Edit parameter {name}",
                    [
                        ("default", "Default value", current),
                        ("description", "Description", current_desc),
                    ],
                ),
                _done_param,
            )
            return
        if tab != "tab-models":
            return
        try:
            table = self.query_one("#models-table", DataTable)
            row_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
            name = str(row_key.value or "")
        except Exception:
            return
        if not name:
            return

        def _done(values: dict | None) -> None:
            if values and values.get("priority") is not None:
                self.set_model_priority(name, values.get("priority", "0"))

        current = ""
        try:
            from modules.lazy_engine import LlmPool

            for member in LlmPool().members():
                if str(member.get("name", "")) == name:
                    current = str(member.get("priority", 0))
        except Exception:
            pass
        self.push_screen(
            FormModal(
                f"Priority for {name}",
                [("priority", "Priority (higher runs first)", current or "0")],
            ),
            _done,
        )

    def action_delete_item(self) -> None:
        """Delete the selected row in the active tab."""
        tab = self._active_tab()
        if tab == "tab-beacon":
            self._delete_beacon_action_dialog()
            return
        if tab == "tab-models":
            try:
                table = self.query_one("#models-table", DataTable)
                row_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
                if row_key.value:
                    self.remove_model_member(str(row_key.value))
            except Exception:
                return
        elif tab == "tab-guard":
            try:
                table = self.query_one("#guard-table", DataTable)
                row_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
                if row_key.value:
                    self.remove_guard_rule(str(row_key.value))
            except Exception:
                return
        elif tab == "tab-verbs":
            name = self._selected_row("verbs-table")
            if name:
                self.remove_auto_verb(name)
        elif tab == "tab-playbooks":
            filename = self._selected_row("playbooks-table")
            if not filename:
                return

            def _confirmed(answer: bool | None) -> None:
                if answer:
                    self.delete_playbook_file(filename)

            self.push_screen(
                ConfirmModal(f"Delete {filename}?", "The YAML file is removed from playbooks/."),
                _confirmed,
            )
        elif tab == "tab-bofs":
            filename = self._selected_row("bofs-table")
            if not filename:
                return

            def _confirmed_bof(answer: bool | None) -> None:
                if answer:
                    self.delete_bof_file(filename)

            self.push_screen(
                ConfirmModal(f"Delete {filename}?", "The YAML file is removed from bofs/."),
                _confirmed_bof,
            )
        elif tab == "tab-gyms":
            gym_id = self._selected_row("gyms-table")
            if not gym_id:
                return

            def _confirmed_gym(answer: bool | None) -> None:
                if not answer:
                    return
                from modules.redteam_gym import delete_gym

                result = delete_gym(gym_id)
                if not result.get("success"):
                    self.notify(f"gym not deleted: {result.get('error', '')}", severity="error")
                    return
                self._refresh_gyms()

            self.push_screen(
                ConfirmModal(f"Delete gym {gym_id}?", "The YAML definition is removed from gyms/."),
                _confirmed_gym,
            )
        elif tab == "tab-chains":
            name = self._selected_row("chains-table")
            if name:
                self.remove_chain(name)
        elif tab == "tab-params":
            name = self._selected_row("params-table")
            if not name:
                return

            def _confirmed_param(answer: bool | None) -> None:
                if answer:
                    self.delete_param(name)

            self.push_screen(
                ConfirmModal(
                    f"Delete parameter {name}?",
                    "The declaration is removed from params/operator.yaml.",
                ),
                _confirmed_param,
            )
        elif tab == "tab-triggers":
            try:
                trigger_id = int(self._selected_row("triggers-table"))
            except ValueError:
                return

            def _confirmed_trigger(answer: bool | None) -> None:
                if answer:
                    self.remove_trigger(trigger_id)

            self.push_screen(
                ConfirmModal(f"Delete trigger {trigger_id}?", "The store row (and any YAML seed) stays for next sync."),
                _confirmed_trigger,
            )
        elif tab == "tab-cron":
            name = self._selected_row("cron-table")
            if not name:
                return

            def _confirmed_cron(answer: bool | None) -> None:
                if answer:
                    self.remove_cron(name)

            self.push_screen(
                ConfirmModal(f"Delete cron job {name}?", "The persistent SQLite job is removed."),
                _confirmed_cron,
            )

    def action_run_cron_item(self) -> None:
        """Run the selected cron job now from the Cron tab."""
        if self._active_tab() != "tab-cron":
            return
        name = self._selected_row("cron-table")
        if not name:
            return
        try:
            result = self.run_cron(name)
            self.notify(f"cron {name}: {result.get('status', 'done')} {str(result.get('detail', ''))[:120]}")
        except Exception as exc:
            self.notify(f"cron run failed: {exc}", severity="error")


def run_orchestrator_console(task_id: str = "", shell: object | None = None) -> None:
    """Launch the admin console (attach mode).

    Args:
        task_id: Task identifier the console attaches to.
        shell: Optional parent shell, used to publish newly declared
            parameters into the live ``params`` dict.
    """
    app = LazyOrchestratorApp(task_id=task_id, shell=shell)
    app.run()


__all__ = ["LazyOrchestratorApp", "FormModal", "run_orchestrator_console"]
