"""Mutation-engine CommandSet for Windows beacon recipes."""

from __future__ import annotations

import json
import shlex
import shutil
from pathlib import Path

import cmd2

from cli.commands._base import LazyOwnCommandSet
from modules.beacon_mutation.recipes import RecipeStore
from modules.beacon_mutation.service import FALLBACK_FLAG, MutationEngine, fallback_enabled
from utils import exploitation_category, print_error, print_msg, print_succ, print_warn

REPORTS_TAIL = 5


def matrix_rows(store: RecipeStore, run_id: str = "") -> list[dict[str, object]]:
    """Collect technique-by-sensor matrix rows from stored mutation reports."""
    reports_dir = store.reports_dir
    reports = sorted(reports_dir.glob("*.jsonl")) if reports_dir.is_dir() else []
    if run_id:
        reports = [path for path in reports if path.stem == run_id]
    rows: list[dict[str, object]] = []
    for path in reports:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                record = json.loads(line)
            except (TypeError, ValueError):
                continue
            decision = record.get("decision") or {}
            matrix = dict(decision.get("matrix") or {})
            if not matrix:
                continue
            matrix["run_id"] = path.stem
            matrix["candidate_id"] = record.get("candidate_id", "")
            matrix["recipe_id"] = record.get("recipe_id", "")
            matrix["accepted"] = decision.get("accepted")
            matrix["reasons"] = decision.get("reasons") or []
            rows.append(matrix)
    return rows


class BeaconMutationCommandSet(LazyOwnCommandSet):
    """Manage and run sandboxed beacon mutation recipes."""

    phase = "postexp"
    category = exploitation_category

    def _llm_complete(self, prompt: str, max_tokens: int = 1200) -> str:
        try:
            from modules.llm_factory import complete

            model = str(self.params.get("model", "auto") or "auto")
            return complete(model, prompt, max_tokens=max_tokens)
        except Exception:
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
            beacon_mutate matrix [run_id]
            beacon_mutate run [recipe_id] [--edr NAME] [--candidates N]
                             [--machine NAME] [--target IP]

        Recipes are YAML files under ``config/beacon_mutations/``. Promoted
        winners land in ``sessions/beacon_mutations/profiles/``. Builds happen
        only inside ``sessions/beacon_mutations/work/``; repository and lazyaddon
        sources are never modified.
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
                print_msg(f"{recipe.id:<28} randomize={recipe.randomize} patches={len(recipe.patches)}")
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
            self._matrix(store, rest[0] if rest else "")
            return
        if action == "run":
            self._run(rest)
            return
        print_error(
            "Usage: beacon_mutate status | seeds | profiles | show <id> | export <id> | "
            "remove <id> | matrix [run_id] | run [id]"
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

    def _matrix(self, store: RecipeStore, run_id: str = "") -> None:
        """Print the sensor/configuration matrix from mutation reports."""
        rows = matrix_rows(store, run_id)
        if not rows:
            print_warn("no matrix rows in mutation reports" + (f" for run {run_id}" if run_id else ""))
            return
        print_msg(json.dumps({"matrix": rows}, indent=2))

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
            print_warn(f"no active Windows gym machine; falling back to rhost {fallback}: {error}")
            return fallback
        print_error(error or "no active Windows gym machine for mutation run")
        return None

__all__ = ["BeaconMutationCommandSet", "matrix_rows"]
