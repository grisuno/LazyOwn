"""Config, Models, Guard, Pacing and Harness tabs for the orchestrator console."""

from __future__ import annotations

from rich.text import Text
from textual.widgets import DataTable, Input, Static

from cli.orchestrator_assets_common import (
    CONFIG_FIELDS,
    PACING_FIELDS,
    _coerce,
    _payload_assign,
    _payload_value,
    _widget_id,
    format_edr_pause_ranges,
    format_sleeper_windows,
    parse_edr_pause_ranges,
    parse_sleeper_windows,
)


class ConfigModelsGuardMixin:
    """Tab controllers for Config, Models, Guard, Pacing and Harness."""

    def _refresh_skills(self) -> None:
        """Render the loop skill packs with their toggle state."""
        try:
            table = self.query_one("#skills-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("order", "skill", "enabled", "available", "autonomous", "chains", "triggers")
        try:
            from modules.loop import skills

            rows = skills.list_skills()
        except Exception:
            return
        for row in rows:
            table.add_row(
                str(row.get("order", "")),
                f"{row.get('skill_id', '')} - {row.get('label', '')}",
                "on" if row.get("enabled") else "off",
                "yes" if row.get("available") else "no",
                "yes" if row.get("autonomous") else "no",
                ",".join(row.get("chains", [])[:4]),
                ",".join(row.get("phases", [])[:4]),
                key=str(row.get("skill_id", "")),
            )
        self._update_skills_detail(self._selected_row("skills-table"))

    def _update_skills_detail(self, skill_id: str) -> None:
        """Show one skill pack summary in the skills tab."""
        try:
            panel = self.query_one("#skills-detail", Static)
        except Exception:
            return
        if not skill_id:
            panel.update("select a skill row and press space to toggle it")
            return
        try:
            from modules.loop import skills

            row = next((item for item in skills.list_skills() if item.get("skill_id") == skill_id), None)
        except Exception:
            row = None
        if row is None:
            panel.update(f"unknown skill: {skill_id}")
            return
        panel.update(
            Text(
                f"{row.get('skill_id')} | enabled={row.get('enabled')} | available={row.get('available')} "
                f"| requires_lab={row.get('requires_lab')} | requires_creds={row.get('requires_creds')}\n"
                f"{row.get('summary', '')}\n"
                f"phases: {', '.join(row.get('phases', [])) or '-'} | "
                f"chains: {', '.join(row.get('chains', [])) or '-'} | "
                f"commands: {', '.join(row.get('commands', [])) or '-'}"
            )
        )

    def toggle_loop_skill(self, skill_id: str) -> bool:
        """Flip one loop skill pack toggle and repaint the skills table."""
        from modules.loop import skills

        if skills.get_skill(skill_id) is None:
            return False
        disabled = skill_id in skills.disabled_skill_ids()
        try:
            summary = skills.set_enabled(skill_id, disabled)
        except Exception:
            return False
        self._refresh_skills()
        self._update_skills_detail(skill_id)
        return bool(summary.get("enabled"))

    def _refresh_stages(self) -> None:
        """Render the pipeline stages with their firing condition."""
        try:
            table = self.query_one("#stages-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("stage", "enabled", "fires when", "detail")
        try:
            from modules.orchestrator_config import stages

            for name, stage in stages().items():
                table.add_row(name, "on" if stage["enabled"] else "off", stage["fires_when"], stage["label"], key=name)
        except Exception:
            return

    def _refresh_verbs(self) -> None:
        """Render the auto verbs with source, state and keywords."""
        try:
            table = self.query_one("#verbs-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("verb", "enabled", "target", "keywords", "source", "description")
        try:
            from modules.orchestrator_config import effective_verbs

            for entry in effective_verbs():
                table.add_row(
                    entry["name"],
                    "on" if entry["enabled"] else "off",
                    "yes" if entry["needs_target"] else "no",
                    ",".join(entry["keywords"][:4]),
                    entry["source"],
                    entry["description"][:60],
                    key=entry["name"],
                )
        except Exception:
            return

    def _load_payload(self) -> dict:
        """Load the payload mapping (empty on failure)."""
        try:
            from core.config import load_payload

            payload = load_payload(self._payload_path) if self._payload_path else load_payload()
        except Exception:
            return {}
        return dict(payload or {})

    def _load_payload_into_form(self) -> None:
        """Fill the config and pacing inputs with the current payload values."""
        payload = self._load_payload()
        for spec in CONFIG_FIELDS:
            value = _payload_value(payload, spec.key)
            try:
                widget = self.query_one(f"#{_widget_id(spec.key)}", Input)
                widget.value = "" if value is None else str(value)
            except Exception:
                continue
        self._load_pacing_into_form()

    def _load_pacing_into_form(self) -> None:
        """Fill the Pacing tab inputs from the resolved pacing profile."""
        try:
            from modules.orchestrator_config import pacing as _pacing

            resolved = _pacing()
        except Exception:
            resolved = {}
        for spec in PACING_FIELDS:
            leaf = spec.key.rsplit(".", 1)[-1]
            value = resolved.get(leaf)
            if spec.kind == "windows":
                text = format_sleeper_windows(value)
            elif spec.kind == "ranges":
                text = format_edr_pause_ranges(value)
            else:
                text = "" if value is None else str(value)
            try:
                self.query_one(f"#{_widget_id(spec.key)}", Input).value = text
            except Exception:
                continue

    def save_pacing(self, values: dict) -> dict:
        """Validate and persist the Pacing tab fields through set_pacing.

        Every knob is routed through
        :func:`modules.orchestrator_config.set_pacing` so the payload,
        the active profile view and the loop's EdrPacer stay consistent.
        Malformed sleeper windows or pause ranges are rejected and
        reported rather than silently coerced.

        Args:
            values: Mapping of dotted pacing keys to raw operator strings.

        Returns:
            A summary mapping with ``saved`` (count) and ``errors`` (list).
        """
        from modules.orchestrator_config import set_pacing

        saved = 0
        errors: list[str] = []
        for spec in PACING_FIELDS:
            raw = values.get(spec.key)
            if raw is None or str(raw).strip() == "" and spec.kind not in ("windows", "ranges"):
                continue
            leaf = spec.key.rsplit(".", 1)[-1]
            if spec.kind == "windows":
                windows, invalid = parse_sleeper_windows(raw)
                if invalid:
                    errors.append(f"invalid sleeper window(s): {', '.join(invalid)}")
                    continue
                payload_value: object = windows
            elif spec.kind == "ranges":
                ranges, invalid = parse_edr_pause_ranges(raw)
                if invalid:
                    errors.append(f"invalid EDR range(s): {', '.join(invalid)}")
                    continue
                payload_value = {str(level): bounds for level, bounds in ranges.items()}
            else:
                payload_value = _coerce(raw)
            try:
                set_pacing(leaf, payload_value)
                saved += 1
            except (KeyError, OSError, ValueError) as exc:
                errors.append(f"{leaf}: {exc}")
        return {"saved": saved, "errors": errors}

    def save_config(self, values: dict) -> dict:
        """Merge the given keys into the payload and persist it.

        Args:
            values: Mapping of payload keys to new values (strings).

        Returns:
            The updated payload mapping.
        """
        from core.config import save_payload

        payload = self._load_payload()
        specs = {spec.key: spec for spec in CONFIG_FIELDS}
        for key, raw in values.items():
            if raw == "":
                continue
            spec = specs.get(key)
            value = str(raw) if spec is not None and spec.kind == "enum" else _coerce(raw)
            _payload_assign(payload, key, value)
        if self._payload_path:
            save_payload(payload, self._payload_path)
        else:
            save_payload(payload)
        return payload

    def add_model_member(self, name: str, model: str, priority: str = "0") -> str:
        """Append one LLM chain member; returns the stored name."""
        from modules.lazy_engine import LlmPool

        member = LlmPool().add_member(name, model, int(_coerce(priority or 0)))
        self._refresh_models()
        return str(member.get("name", name))

    def remove_model_member(self, name: str) -> bool:
        """Drop one LLM chain member by name."""
        from modules.lazy_engine import LlmPool

        removed = LlmPool().remove_member(name)
        self._refresh_models()
        return bool(removed)

    def set_model_priority(self, name: str, priority: str = "0") -> bool:
        """Change one LLM member's failover rank and repaint the table."""
        from modules.lazy_engine import LlmPool

        try:
            rank = int(str(priority).strip())
        except (TypeError, ValueError):
            return False
        touched = LlmPool().set_priority(name, rank)
        self._refresh_models()
        return bool(touched)

    def set_harness(self, enabled: bool) -> dict:
        """Toggle the deterministic harness from the orchestrator UI.

        Wired through :func:`modules.orchestrator_config.set_harness`
        so payload.json, the active profile and the loop gates stay in
        sync.

        Args:
            enabled: True engages the harness, False disables it.

        Returns:
            The ``{"harness", "profile", "chain"}`` summary or an error
            form with ``{"error": "..."}`` when persistence fails.
        """
        try:
            from modules.orchestrator_config import set_harness as _set_harness

            summary = _set_harness(bool(enabled))
            on_off = "on" if summary.get("harness") else "off"
            self.notify(f"Harness {on_off} (profile={summary.get('profile')})", severity="information")
            return summary
        except Exception as exc:
            self.notify(f"Harness toggle failed: {exc}", severity="error")
            return {"error": str(exc)}

    def add_guard_rule(self, pattern: str, action: str = "ask", reason: str = "") -> bool:
        """Register one guard intercept rule."""
        from modules.lazy_engine import Guard

        Guard().add_rule(pattern, action.lower() or "ask", reason or pattern)
        self._refresh_guard()
        return True

    def remove_guard_rule(self, pattern: str) -> bool:
        """Delete one guard rule by exact pattern."""
        from modules.lazy_engine import Guard

        removed = Guard().remove_rule(pattern)
        self._refresh_guard()
        return bool(removed)

    def _refresh_models(self) -> None:
        """Render the LLM chain into the models table."""
        try:
            table = self.query_one("#models-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("name", "model", "priority")
        try:
            from modules.lazy_engine import LlmPool

            for member in LlmPool().members():
                table.add_row(
                    str(member.get("name", "")),
                    str(member.get("model", "")),
                    str(member.get("priority", 0)),
                    key=str(member.get("name", "")),
                )
        except Exception:
            return

    def _refresh_guard(self) -> None:
        """Render the guard rules into the guard table."""
        try:
            table = self.query_one("#guard-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("pattern", "action", "priority", "reason")
        try:
            from modules.lazy_engine import Guard

            for rule in Guard().rules:
                table.add_row(
                    str(rule.get("pattern", "")),
                    str(rule.get("action", "")),
                    str(rule.get("priority", 0)),
                    str(rule.get("reason", ""))[:60],
                    key=str(rule.get("pattern", "")),
                )
        except Exception:
            return

    def save_guardrails(self, values: dict) -> dict:
        """Merge harness settings into payload and reconfigure the harness.

        Args:
            values: Mapping with optional ``saturation`` and per-tier
                ``cap_core``/``cap_mission``/``cap_support`` strings.

        Returns:
            The persisted guardrails section.
        """
        from core.config import save_payload

        payload = self._load_payload()
        raw_section = payload.get("orchestrator")
        section: dict = raw_section if isinstance(raw_section, dict) else {}
        raw_guard = section.get("guardrails")
        guard: dict = raw_guard if isinstance(raw_guard, dict) else {}
        raw_threshold = str(values.get("saturation", "")).strip()
        if raw_threshold:
            try:
                guard["saturation_threshold"] = min(0.99, max(0.01, float(raw_threshold)))
            except (TypeError, ValueError):
                pass
        raw_caps = guard.get("capacity")
        caps: dict = raw_caps if isinstance(raw_caps, dict) else {}
        for tier in ("core", "mission", "support"):
            raw = str(values.get(f"cap_{tier}", "")).strip()
            if not raw:
                continue
            try:
                caps[tier] = max(1, int(raw))
            except (TypeError, ValueError):
                continue
        guard["capacity"] = caps
        section["guardrails"] = guard
        payload["orchestrator"] = section
        if self._payload_path:
            save_payload(payload, self._payload_path)
        else:
            save_payload(payload)
        from modules.guardrails import global_harness

        global_harness().configure(guard)
        self._refresh_harness()
        return guard

    def warm_restart_harness(self) -> dict:
        """Run the harness warm restart and repaint the table."""
        from modules.guardrails import global_harness

        summary = global_harness().warm_restart("loop.core_round")
        self._refresh_harness()
        self.notify(
            f"Warm restart: restored={summary.get('restored')} restarts={summary.get('restarts')}",
            severity="information",
        )
        return summary

    def rearm_harness(self) -> dict:
        """Re-arm suspended features and clear advisories."""
        from modules.guardrails import global_harness

        summary = global_harness().rearm()
        self._refresh_harness()
        self.notify(
            f"Re-armed: resumed={summary.get('resumed')} cleared={summary.get('cleared')}", severity="information"
        )
        return summary

    def _load_guardrails_into_form(self) -> None:
        """Fill the harness inputs with the payload guardrails section."""
        raw_section = self._load_payload().get("orchestrator")
        section: dict = raw_section if isinstance(raw_section, dict) else {}
        raw_guard = section.get("guardrails")
        guard: dict = raw_guard if isinstance(raw_guard, dict) else {}
        raw_caps = guard.get("capacity")
        caps: dict = raw_caps if isinstance(raw_caps, dict) else {}
        mapping = {
            "cfg-guardrails-saturation": guard.get("saturation_threshold", ""),
            "cfg-guardrails-cap-core": caps.get("core", ""),
            "cfg-guardrails-cap-mission": caps.get("mission", ""),
            "cfg-guardrails-cap-support": caps.get("support", ""),
        }
        for widget_id, value in mapping.items():
            try:
                self.query_one(f"#{widget_id}", Input).value = "" if value in (None, "") else str(value)
            except Exception:
                continue

    def _refresh_harness(self) -> None:
        """Render the harness tiers, features and advisories."""
        try:
            table = self.query_one("#harness-table", DataTable)
            detail = self.query_one("#harness-detail", Static)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("tier", "usage", "capacity", "ratio", "saturated")
        try:
            from modules.guardrails import global_harness

            snapshot = global_harness().describe()
            tiers = snapshot.get("envelope", {}).get("tiers", {})
            for tier in ("core", "mission", "support"):
                row = tiers.get(tier, {})
                table.add_row(
                    tier,
                    str(row.get("usage", 0)),
                    str(row.get("capacity", 0)),
                    str(row.get("ratio", 0.0)),
                    "yes" if row.get("saturated") else "no",
                    key=tier,
                )
            features = snapshot.get("features", {})
            suspended = features.get("suspended", {})
            advisories = snapshot.get("advisories", {}).get("items", [])
            restarts = snapshot.get("checkpoints", {}).get("restarts", 0)
            lines = [
                f"suspended: {', '.join(suspended) or 'none'}",
                f"advisories: {len(advisories)} | warm restarts: {restarts}",
            ]
            lines.extend(f"{item.get('code')}: {item.get('message', '')[:90]}" for item in advisories[:5])
            detail.update(Text("\n".join(lines)))
        except Exception:
            return
