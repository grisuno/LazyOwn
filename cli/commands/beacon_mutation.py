"""Mutation-engine CommandSet for Windows beacon recipes."""

from __future__ import annotations

import json
import shlex
import shutil
import time
from pathlib import Path

import cmd2

from cli.commands._base import LazyOwnCommandSet
from modules.beacon_mutation.longevity import LINEAGE_CLUSTER_BOUNDARY, longevity_summary
from modules.beacon_mutation.matrix import (
    ORACLE_SCOPE_LAB,
    SURFACE_UNKNOWN,
    collect_matrix_rows,
    filter_promotable,
    render_markdown,
    summarize_rows,
)
from modules.beacon_mutation.recipes import LINUX_TARGET, RecipeStore
from modules.beacon_mutation.service import FALLBACK_FLAG, MutationEngine, fallback_enabled
from utils import exploitation_category, print_error, print_msg, print_succ, print_warn

REPORTS_TAIL = 5
MATRIX_SCOPE_NOTICE = (
    "lab-only measurement log: a row is valid only for the recorded sensor, "
    "version, policy, connectivity and runtime; it is not an evasion claim"
)


def matrix_rows(store: RecipeStore, run_id: str = "") -> list[dict[str, object]]:
    """Collect normalized matrix rows from stored mutation reports."""
    return collect_matrix_rows(store.reports_dir, run_id)


class BeaconMutationCommandSet(LazyOwnCommandSet):
    """Manage and run sandboxed beacon mutation recipes."""

    phase = "postexp"
    category = exploitation_category

    def _llm_complete(self, prompt: str, max_tokens: int = 1200) -> str:
        model = str(self.params.get("model", "") or "").strip()
        if not model:
            backend = str(self.params.get("llm_backend", "auto") or "auto").strip().lower()
            if backend not in ("", "auto"):
                backend_model = str(self.params.get(f"llm_model_{backend}", "") or "").strip()
                model = f"{backend}:{backend_model}" if backend_model else backend
        model = model or "auto"
        started = time.monotonic()
        try:
            from modules.llm_factory import complete

            reply = str(complete(model, prompt, max_tokens=max_tokens) or "")
            print_msg(
                f"LLM proposal response: model={model} chars={len(reply)} elapsed={time.monotonic() - started:.1f}s"
            )
            return reply
        except Exception as exc:
            print_warn(f"LLM proposal call failed for model {model}: {str(exc)[:160]}")
            return ""

    @cmd2.with_category(exploitation_category)
    def do_beacon_mutate(self, line: str):
        """Run and manage sandboxed beacon mutation recipes.

        Usage:
            beacon_mutate status
            beacon_mutate seeds
            beacon_mutate profiles
            beacon_mutate show <recipe_id>
            beacon_mutate export <recipe_id> [destination]
            beacon_mutate remove <recipe_id>
            beacon_mutate matrix [run_id] [--summary] [--markdown] [--published]
            beacon_mutate run [recipe_id] [--edr NAME] [--candidates N]
                             [--machine NAME] [--target IP]

        Recipes are YAML files under ``config/beacon_mutations/`` for the
        Windows ``beacon`` (``target: beacon``) and the Linux
        ``blacksandbeacon`` BlackWraith variant (``target: blacksandbeacon``).
        Promoted winners land in ``sessions/beacon_mutations/profiles/``.
        Builds happen only inside ``sessions/beacon_mutations/work/``;
        repository and lazyaddon sources are never modified.
        """
        try:
            parts = shlex.split((line or "").strip())
        except ValueError as exc:
            print_error(f"bad arguments: {exc}")
            return
        action = parts[0].lower() if parts else "status"
        rest = parts[1:]
        store = RecipeStore()
        if action == "status":
            self._status(store)
            return
        if action == "seeds":
            for recipe in store.list_seeds():
                print_msg(
                    f"{recipe.id:<28} target={recipe.target:<14} randomize={recipe.randomize} "
                    f"patches={len(recipe.patches)}"
                )
            return
        if action == "profiles":
            profiles = store.list_profiles()
            if not profiles:
                print_warn("no promoted profiles yet")
                return
            for recipe in profiles:
                print_msg(f"{recipe.id:<28} digest={recipe.digest()[:12]} randomize={recipe.randomize}")
            return
        if action == "show" and rest:
            self._show(store, rest[0])
            return
        if action == "export" and rest:
            self._export(store, rest[0], rest[1] if len(rest) > 1 else "")
            return
        if action == "remove" and rest:
            if store.delete_profile(rest[0]):
                print_succ(f"removed profile {rest[0]}")
            else:
                print_error(f"profile not found: {rest[0]}")
            return
        if action == "matrix":
            self._matrix(store, rest)
            return
        if action == "run":
            self._run(rest)
            return
        print_error(
            "Usage: beacon_mutate status | seeds | profiles | show <id> | export <id> | "
            "remove <id> | matrix [run_id] [--summary] [--markdown] [--published] | run [id]"
        )

    def _status(self, store: RecipeStore) -> None:
        latest = store.latest_profile()
        payload = dict(getattr(self, "params", {}) or {})
        print_msg(f"fallback_flag : {FALLBACK_FLAG}={fallback_enabled(payload)}")
        print_msg(f"store         : {store.root}")
        print_msg(f"seeds         : {len(store.list_seeds())}")
        print_msg(f"profiles      : {len(store.list_profiles())}")
        print_msg(f"latest        : {latest.id if latest else 'none'}")
        reports = sorted(store.reports_dir.glob("*.jsonl")) if store.reports_dir.is_dir() else []
        print_msg(f"reports       : {len(reports)}")
        for path in reports[-REPORTS_TAIL:]:
            print_msg(f"  {path.name}")

    def _show(self, store: RecipeStore, recipe_id: str) -> None:
        for candidate in (store.profiles_dir / f"{recipe_id}.yaml", store.seeds_dir / f"{recipe_id}.yaml"):
            if candidate.is_file():
                print_msg(candidate.read_text(encoding="utf-8"))
                return
        print_error(f"recipe not found: {recipe_id}")

    def _export(self, store: RecipeStore, recipe_id: str, destination: str) -> None:
        source = store.profiles_dir / f"{recipe_id}.yaml"
        if not source.is_file():
            print_error(f"profile not found: {recipe_id}")
            return
        target = Path(destination) if destination else store.seeds_dir / f"{recipe_id}.yaml"
        if target.is_dir():
            target = target / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        print_succ(f"exported {recipe_id} -> {target}")

    def _matrix(self, store: RecipeStore, args: list[str]) -> None:
        """Print matrix rows, per-configuration summary or a Markdown table."""
        run_id = ""
        summary = False
        markdown = False
        published = False
        for token in args:
            lowered = token.lower()
            if lowered == "--summary":
                summary = True
            elif lowered == "--markdown":
                markdown = True
            elif lowered == "--published":
                published = True
            elif lowered.startswith("--"):
                print_error(f"unknown matrix flag: {token}")
                return
            elif not run_id:
                run_id = token
        rows = matrix_rows(store, run_id)
        if published:
            rows = filter_promotable(rows)
        if not rows:
            suffix = f" for run {run_id}" if run_id else ""
            if published:
                print_warn("no promotable matrix rows" + suffix)
            else:
                print_warn("no matrix rows in mutation reports" + suffix)
            return
        scope = {"oracle_scope": ORACLE_SCOPE_LAB, "notice": MATRIX_SCOPE_NOTICE}
        if markdown:
            table = render_markdown(rows, only_promotable=published)
            if not table:
                print_warn("no promotable matrix rows for Markdown output")
                return
            notice = (
                f"{MATRIX_SCOPE_NOTICE}\n\n{table}\n\n"
                f"{json.dumps({'scope': scope, 'longevity': longevity_summary(rows), 'caveats': self._matrix_caveats()}, indent=2)}"
            )
            print_msg(notice)
            return
        if summary:
            print_msg(
                json.dumps(
                    {
                        "summary": summarize_rows(rows),
                        "longevity": longevity_summary(rows),
                        "scope": scope,
                        "caveats": self._matrix_caveats(),
                    },
                    indent=2,
                )
            )
            return
        print_msg(json.dumps({"matrix": rows, "scope": scope, "caveats": self._matrix_caveats()}, indent=2))

    @staticmethod
    def _matrix_caveats() -> dict[str, object]:
        """Return the fixed boundary caveats attached to matrix output."""
        return {
            "detection_surface_default": SURFACE_UNKNOWN,
            "technique_invariant_detections": ("artifact mutation does not change process/memory/network detections"),
            "oracle_feedback": "available only inside the controlled lab",
            "telemetry_retention": "telemetry is recorded even when no alert fires",
            "lineage_cluster": LINEAGE_CLUSTER_BOUNDARY,
        }

    def _run(self, rest: list[str]) -> None:
        recipe_id = ""
        edr = ""
        candidates: int | None = None
        target_selector = ""
        index = 0
        while index < len(rest):
            token = rest[index]
            if token == "--edr" and index + 1 < len(rest):
                edr = rest[index + 1]
                index += 2
                continue
            if token == "--candidates" and index + 1 < len(rest):
                try:
                    candidates = int(rest[index + 1])
                except ValueError:
                    print_error("--candidates expects an integer")
                    return
                index += 2
                continue
            if token in ("--target", "--machine", "-m") and index + 1 < len(rest):
                target_selector = rest[index + 1]
                index += 2
                continue
            if not recipe_id:
                recipe_id = token
            index += 1
        payload = dict(getattr(self, "params", {}) or {})
        platform = self._recipe_platform(recipe_id, edr)
        if platform:
            payload["_edr_platform"] = platform
        target = self._resolve_target(target_selector, payload)
        if target is None:
            return
        engine = MutationEngine(
            llm_complete=self._llm_complete,
            max_candidates=candidates or 6,
        )
        report = engine.run(
            target=target,
            payload=payload,
            sessions_dir=Path("sessions"),
            edr_name=edr,
            recipe_id=recipe_id,
        )
        print_msg(json.dumps(report.to_mapping(), indent=2))
        if report.accepted:
            print_succ(f"accepted profile: {report.profile_id}")
        else:
            print_warn(f"mutation run finished without acceptance: {report.reason}")

    def _recipe_platform(self, recipe_id: str, edr_name: str) -> str:
        """Resolve target platform from the recipe, then the EDR profile."""
        if recipe_id:
            store = RecipeStore()
            for recipe in store.list_seeds() + store.list_profiles():
                if recipe.id == recipe_id:
                    return "linux" if recipe.target == LINUX_TARGET else "windows"
            path = Path(recipe_id)
            if path.is_file():
                from modules.beacon_mutation.recipes import load_recipe

                try:
                    recipe = load_recipe(path)
                except Exception:
                    recipe = None
                if recipe is not None:
                    return "linux" if recipe.target == LINUX_TARGET else "windows"
        if edr_name:
            try:
                from modules import edr_catalog

                profile = edr_catalog.get(edr_name)
                if profile is not None:
                    return str(profile.platform or "").strip().lower()
            except Exception:
                return ""
        return ""

    def _resolve_target(self, selector: str, payload: dict) -> str | None:
        """Resolve the oracle target from an explicit selector or active gym."""
        from modules import edr_targets

        machine, error = edr_targets.resolve_machine(selector, payload)
        if machine is not None and machine.ip:
            print_msg(f"Mutation target: {machine.name} ({machine.ip}, {machine.transport})")
            return machine.ip
        if selector:
            print_error(error or f"cannot resolve mutation target: {selector}")
            return None
        fallback = str(payload.get("rhost", "") or "").strip()
        if fallback:
            label = "Linux" if payload.get("_edr_platform") == "linux" else "Windows"
            print_warn(f"no active {label} gym machine; falling back to rhost {fallback}: {error}")
            return fallback
        print_error(error or "no active gym machine for mutation run")
        return None


__all__ = ["BeaconMutationCommandSet", "matrix_rows"]
