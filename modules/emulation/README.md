# modules/emulation

Adversarial-emulation subsystem: one contract per module, one facade for
every surface.

| File | Contract |
|------|----------|
| `frontier.py` | `Frontier` (per-target intent queue), `TodoList`, `TodoItem` (dependency-safe serial steps). Re-exported by `modules.planner` for compatibility. |
| `paths.py` | Lazy path resolution for operations (`orchestrator.emulation.operation_dir` / `LAZYOWN_OPERATIONS_DIR`) and TTP state (`ttp_state_path` / `LAZYOWN_TTP_STATE_PATH`). No filesystem side effects at import. |
| `predicates.py` | Declarative technique requirements (`all`/`any`/`none` fact predicates) from `orchestrator.emulation.technique_requirements`; the planner merges them with its built-in fact table. |
| `executor.py` | `EmulationExecutor`, the thin adapter over `modules.emulation_runner` (one execution contract). |
| `facade.py` | `EmulationService`: the single API consumed by the CLI command set (`op_*`, `ttp_*`, `plan_*`, `emulation_step`), the C2 blueprint (`/api/emulation/*`) and the auto_loop selector (`modules.selection.emulation`). |

## Consumers

- CLI: `cli/commands/caldera.py` (`CalderaCommandSet`).
- C2: `lazyc2/blueprints/emulation.py`.
- auto_loop: `modules/selection/emulation.py` registered in the shared
  cascade (`modules/selection/registry.py`), toggled with
  `orchestrator.selectors.emulation`.

## Configuration

All knobs live in `orchestrator.emulation` (`modules.orchestrator_config.
emulation_config()`), editable from the lazy orchestrator TUI:

- `enabled`, `auto_queue`: master switch and loop auto-queuing.
- `risk_ceiling` (`low|medium|high`): highest technique risk the selector
  and `emulation_step` may run.
- `planner_llm_tiebreak`: allow the planner's LLM tie-break.
- `operation_dir`, `ttp_state_path`: store relocation (empty = defaults).
- `technique_requirements`: per-technique fact predicates.

## Conventions

- Nothing here touches the network at import time; every collaborator is
  injected or lazily resolved.
- New surfaces consume the facade; they never reimplement planning,
  coverage or execution.
