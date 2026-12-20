# Beacon mutation subsystem

Mutation recipes and lab evaluation for the Windows `beacon` lazyaddon.

The subsystem never edits `external/.exploit/beacon`, `lazyaddons/beacon.yaml`
or `payload.json`. It copies the beacon source tree into a temporary sandbox
under `sessions/beacon_mutations/work/`, applies a YAML recipe (parameter
overrides, build environment and unified source patches), compiles, and tests
the candidate against the configured WinBox EDR lab.

Recipes are stored in:

- `config/beacon_mutations/*.yaml` — versioned seed recipes.
- `sessions/beacon_mutations/profiles/*.yaml` — promoted winning recipes.
- `sessions/beacon_mutations/reports/*.jsonl` — evaluation audit logs.

## Recipe contract

```yaml
schema: lazyown.beacon-mutation/v1
id: my_recipe
randomize: true
params:
  anti_analysis:
    skip_debugger: 1
    allow_vm_build: true
  min_jitter_pct: 20
  max_jitter_pct: 55
env:
  AA_SKIP_BIOS: "1"
patches:
  - path: gen_beacon.sh
    sha256: <sha256 of the unpatched sandbox file>
    diff: |
      --- a/gen_beacon.sh
      +++ b/gen_beacon.sh
      @@ -1,1 +1,1 @@
      -old
      +new
```

With `randomize: true` each candidate derives a fresh seed, compiled nonce
injected into `beacon.c`/`stub.c`, XOR key, sleep/jitter and client suffix
from that seed. The seed is stored in the report so a winning binary hash
can be reproduced. Randomization changes build hashes without touching the
repository source.

The last-resort Windows handoff stage is armed with
`loop_windows_mutation_fallback: true` in `payload.json` and runs only after
`agent_beacon`, `compressloader`, `CVE-2022-22077` and `beacon.exe` fail to
produce a check-in.


## Lab reachability and detection

When the C2 bind interface is on a different subnet than the target's route
to the host (WinBox on libvirt while the C2 listens on the AD-lab vboxnet),
the engine starts a transparent TCP relay on the reachable host interface for
the C2/HTTP ports and builds candidates against that address. The C2 itself is
not restarted and the gym keeps running.

By default the oracle does not create or restore VM snapshots: it captures a
baseline EDR query before launch and evaluates only new alerts after the
candidate runs. Set `loop_windows_mutation_snapshot: true` in `payload.json`
to opt into snapshot-per-candidate isolation. Defender/EDR queries run through
`-EncodedCommand` so PowerShell pipelines keep their quoting under WinBox
guest-agent execution.

The full operator guide, Blister sequence and WhiteWraith/EDR lab findings
live in [`docs/beacon-mutation.md`](../../docs/beacon-mutation.md) and
[`docs/whitewraith-edr-lab.md`](../../docs/whitewraith-edr-lab.md).
