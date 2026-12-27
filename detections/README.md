# LazyOwn defensive detection pack

Project-owned detection material for defenders who need to spot LazyOwn
autonomous-loop activity. The same pack is importable at runtime through
`modules/loop/detection_pack.py` (quarantined/draft in the threat-intel hub,
promoted only after explicit approval) and through the Security Console
**Threat intel -> Import built-in detection pack** button.

## Contents

- `sigma/` — host/log rules for guard audit activity, proxy CA injection,
  external ARTEX-Ultra service launch and beacon stage fetches.
- `yara/` — beacon stub and prompt-fence markers.
- `suricata/` — network fingerprints for external service and C2 check-in.
- `indicators/` — normalized domain indicators for MISP/SIEM import.
- `attack/` — MITRE ATT&CK Navigator layer covering the rule techniques.
- `triage/` — read-only host triage wrapper around
  `modules/loop/host_triage.py` (`--json`, `--ports-from`, `--proc-from`).

All signatures are triage leads: strings and paths are configurable, so absence
of a hit is not proof of a clean host. Use only on systems you own or are
authorized in writing to inspect.
