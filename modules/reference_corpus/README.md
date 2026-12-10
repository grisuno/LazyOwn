# modules/reference_corpus

Local-only reference corpus: ingestion, normalisation, prior aggregation and
the operator artefacts derived from them. The corpus itself is operator
telemetry stored outside the repository under the heavy-asset storage root;
nothing here ships corpus content.

The package is split by responsibility so each file has one contract:

| Module | Responsibility |
|--------|----------------|
| `config.py` | Corpus root and settings resolution (`reference_root`, `reference_corpus_config`). |
| `events.py` | Stable event schema, vendor field mapping, timestamp parsing, weak-label windows. |
| `normalization.py` | Secret masking, host pseudonymisation, benchmark artefact scrubbing. |
| `ingestion.py` | Bounded raw readers, mapping loaders, per-file ingestion into `derived/events`. |
| `priors.py` | Relative-rate aggregation, technique matching, calibration, coverage gaps. |
| `planner_priors.py` | Tool-class yield priors from replay indexes and the verb ledger. |
| `lessons.py` | Lessons distilled from loop traffic, ranked into prompt blocks. |
| `remote.py` | Pattern-scoped dataset fetch and SHA256SUMS verification. |
| `export.py` | Defence-eval rule rendering and labelled-window export. |
| `status.py` | Readiness summary for the corpus root. |
| `__init__.py` | Historical single-module import surface; re-exports every submodule name. |

Consumers keep importing from `modules.reference_corpus`; the facade keeps that
contract while the implementation stays split.
