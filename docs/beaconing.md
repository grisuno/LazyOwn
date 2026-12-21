# Beaconing protocol and catalogue

`config/beaconing.yaml` is the single catalogue for every implant family:
Go Linux/Windows/macOS, the Windows C beacon, BlackSandBeacon,
CompressLoader (two-stage) and the BlackSandBeacon fileless/memfd variant.
Future families (`blackzincbeacon`, `black_serpentine_beacon`) use the same
schema and are disabled until implemented.

## Unified protocol

New builds speak `lazybeacon/2`:

- handshake: ephemeral X25519 + ML-KEM-768 (FIPS 203) hybrid KEM;
- session keys: HKDF-SHA256 split into one AES-256 key per direction;
- frames: AES-256-GCM with direction byte, 64-bit monotonic counter and AAD;
- replay protection: bounded per-direction counter window;
- legacy AES-CFB fallback is always disabled by the resolved config.

Implementation: `modules/beacon_protocol.py` (server/Python),
`sessions/implant/beacon_protocol.go` (Go beacon) and the portable C library
`lb2/` vendored into `external/.exploit/beacon` and
`external/.exploit/blacksandbeacon/include/lb2` (X25519 + ML-KEM-768 +
AES-256-GCM + SHA-256/HKDF, no RSA and no hardcoded AES keys). The Windows C
beacon and BlackSandBeacon v4 perform the hybrid handshake and exchange only
sealed frames. The Flask endpoint `POST /api/beacon/handshake` negotiates a
session and returns only an opaque session id plus the public reply;
`GET /api/lazybeacon/poll/<client_id>` and
`POST /api/lazybeacon/report/<client_id>` exchange sealed frames bound to that
session. Session handshakes are held by `modules/lazybeacon_server.py` with
per-direction counters and replay windows.

## Orchestrator configuration

`config/orchestrator.yaml` has a top-level `beaconing:` section resolved by
`modules.orchestrator_config.beaconing_config()` with precedence:

`module fallback < config/orchestrator.yaml beaconing < payload.orchestrator.beaconing`.

The `orchestrator` TUI exposes enable/default beacon/protocol/full-itinerary
and mutation toggles. Beacon defaults (sleep, jitter, transport, route,
stage cap, auto-loop, mutation) live in `config/beaconing.yaml`.

## Creating beacons

- CLI/module: `modules.beacon_creator.create_beacon(request, payload, ...)`.
- Flask API: `GET /api/beacons/catalog`, `POST /api/beacons/create` (auth +
  session/Basic; CSRF on mutations), `GET /api/beacons/created` and
  `DELETE /api/beacons/created/<name>`. The web console is `GET /beacons`
  (linked from the Ops menu) and is driven by the same YAML catalogue.
  Creation returns a build plan (`build.argv`/`build.env`/`cwd`/`target`/
  `artifact`), delivery one-liner, mutation target, protocol contract and
  runtime config; it never executes a build from the web request.
- `go_macos` cross-compiles with `CGO_ENABLED=0` via
  `modules.macos_gym.build_go_beacon()`; the optional macOS gym
  (`gyms/macos_go_beacon.yaml`, scenario `macos-beacon`) reports readiness
  from an operator-supplied QEMU binary/image.

## Autonomous loop

`auto_loop --beacon <client_id> [--beacon-platform linux|windows]` runs the
complete `beacon_loop` itinerary through `modules.lazy_runner` (the same
engine as the standalone `beacon_loop` verb). The loop is authorized by the
payload scope guard and reaches `status=done`, `verdict=success` only after
its evidence/itinerary completes. It can also be launched via the normal
auto-loop handoff when a foothold produces a beacon.

## Mutation and TLA

Every family declares a mutation target/recipe in the catalogue; the
uniform mutation gates are modelled in `tla/BeaconMutation.tla` and the
protocol in `tla/BeaconProtocol.tla` (plus the existing lease/plan-ledger
models). `bash tla/check.sh` runs both holding configs and the deliberate
counterexample witnesses.
