# modules/recommendations

Domain layer for next-best-action fusion:

- `engine.py` - `RecommendationEngine`, signals protocol, `Proposal`,
  `Recommendation`, `RecommendationContext` and category priors. Pure stdlib;
  CLI and MCP consumers import the engine from here (the old
  `cli/recommendation.py` path is a compatibility re-export shim).
- `tables.py` - static `_KILL_CHAIN_NEXT` and `_PHASE_PRIORITY` adjacency and
  phase-priority tables shared by `cli/reactive_hints.py`,
  `cli/command_chain.py` and the kill-chain signal.

CLI-specific adapters that read the graph index, exploration scans or rich
renderers stay under `cli/` and inject their data into the domain engine.
