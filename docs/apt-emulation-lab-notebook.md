# APT Emulation Laboratory Notebook

This notebook template records measured ablations from
`scripts/benchmark_ablations.py`. Each run writes three artifacts under
`sessions/benchmarks/` (gitignored):

- `ablations_<run_id>.jsonl`: one row per feature x cell x enabled/disabled.
- `ablations_<run_id>_summary.json`: means, deltas, protocol and artifacts.
- `lab_notebook_<run_id>.md`: rendered notebook table, matrix summary and
  the epoch learning-curve section.

## Features measured

`credit`, `sensor_priors`, `model_gate`, `world_block`, `apt_persona`,
`risk_budget`, `episode_memory`.

Each feature is toggled off/on against the same deterministic scaffold cells
and the means for time-to-owned, tokens-to-owned, TTD, TTP precision/recall,
repair rate and false-finding rate are compared. The same run also executes
the topology (flat/segmented) x persona x defender matrix and folds its
aggregates and cross-persona technique convergence into the notebook.
The same rows are folded through `modules/apt_distil/epochs.py`
(`summarize` + `render_summary`) and the resulting epoch curve (epochs,
average wall/commands/detections, success rate, deltas, per-epoch rows) is
embedded in the notebook and stored under the summary `epochs` key.

## Commands

```bash
# Full manual run (n=20 matrix seeds by default via benchmark, seed=1 here):
python scripts/benchmark_ablations.py --seeds 1

# Quick bounded run:
python scripts/benchmark_ablations.py --seeds 1 \
  --personas APT28,APT44 --topologies flat,segmented \
  --defender-modes sensor_only,agent --capabilities baseline

# Matrix only:
python scripts/benchmark_apt_emulation.py --seeds 20
```

## Honesty rules

- Scaffold results are deterministic exploratory measurements; the summary
  sets `claim_allowed=false` with an explicit note.
- No frontier claim is made unless the same feature delta is measured on a
  booted live range with the protocol in `docs/apt-emulation-benchmark.md`.
- A feature with no meaningful delta is reported as such; absence of a
  measured delta is not evidence of a benefit.
- Goal and scope digests are recorded per row so persona comparisons remain
  auditable.
- Game-theoretic framing (fictitious play, Stackelberg, signaling) is
  explicitly future work, not implemented.
