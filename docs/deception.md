# Deception layers

The doctrine is deliberate: banners cannot be hidden, so the framework lies
instead. Every deception layer presents a plausible fake stack and escalates
any interaction with it as a possible intrusion in progress.

## Layers

| Layer | Module | Operator surface |
|-------|--------|------------------|
| Fake-stack masquerade | `core/masquerade_profiles.py`, `lazyc2/extensions/masquerade.py` | `masquerade status`, `masquerade profiles`, `masquerade show <profile>` |
| Machine-wide shield | `modules/masquerade_proxy.py` | `masquerade proxy start\|stop\|status` |
| Decoy API | `modules/decoy_api.py` | C2 decoy mode `maze`; JSON endpoints with stable per-path fake data |
| Tarpit maze | `modules/tarpit_maze.py` | endless `/intranet` link tree with per-page delay |
| Honeytokens | `modules/honeytokens.py` | `honeytokens plan\|plant\|list\|watch start\|stop\|alerts\|remove` |
| Behavioral ID | `modules/behavior_id.py` | `ss` CVE-context annotations; verdicts from observed protocol behavior |
| Alert backbone | `modules/deception_alerts.py`, `modules/ledger.py` | `deception alerts [layer] [--limit N]`, `deception status`, `deception test [layer]` |

## Fake-stack profiles

`core/masquerade_profiles.py` is the single profile catalogue:
`tomcat9` (default), `iis85`, `nginx125`, `generic`. Each profile declares
wire-level header order, `Server` and `X-Powered-By` values, error-body
style and TLS cipher/ALPN preferences (JA4/JA4S surface). The werkzeug
request handler emits `Server`/`Date` in the profile order and replaces
stock error pages, so banner deletion alone cannot undo the lie.

## Proxy shield

`modules/masquerade_proxy.py` extends the same presentation to every
configured port of the operator endpoint. Scanner peers receive the
sinkhole response (decoy API, then tarpit maze, optional tarpit delay);
operator-allowlisted peers splice through to the configured backend.
`shared_manager()` owns listeners and status.

## Honeytokens

Planted secrets are deterministic, mode `0600` and never overwrite an
existing file: legacy AWS keys, a stale kubeconfig pointing at the decoy,
a deploy SSH key, a backup credentials sheet and a deprecated `.env`.
`HoneyWatcher` watches open/modify events and raises `critical` alerts.
`remove` preserves files whose hash no longer matches the planted content
(an intruder artefact) and reports them.

## Behavioral double-check

`behavior_id.probe_service()` and `assess_claim()` compare a banner claim
against observed protocol family, HTTP header order, malformed-request
status behavior and TLS traits. Verdicts are `confirmed`, `masked`,
`contradicted` or `unknown`, each with a confidence value.
`ss_cve_context.build_for_services` annotates every service row; a
`contradicted` verdict marks a possible tarpit so the planner never takes
the banner-to-CVE shortcut. `behavior_check` config: `enabled`,
`timeout_sec`, `max_services`, `probe_tls`.

## Alert escalation

`emit_alert(layer, source, peer, detail, severity)` writes
`sessions/deception_alerts.jsonl`, prints to console, posts to the loop
worker board and fans out to operator C2 channels. Layers are
`honeytoken`, `decoy`, `tarpit`; a per-(layer, source, peer) cooldown
collapses bursts. `modules/ledger.py` supplies capped, rotating JSONL
append/read primitives for all ledgers.

## Configuration

`payload.json -> orchestrator` (defaults in `config/orchestrator.yaml`):

```yaml
masquerade: {enabled, profile, proxy: {enabled, bind, ports, tls_ports,
             backends, operator_allowlist, tarpit_ms, read_timeout_sec,
             decoy_api: {enabled, latency_ms},
             tarpit_maze: {enabled, links_per_page, page_delay_ms}}}
behavior_check: {enabled, timeout_sec, max_services, probe_tls}
deception: {enabled, cooldown_sec, notify_channels}
honeytokens: {enabled, kinds, root, watch}
```

C2 decoy mode precedence: legacy payload keys, `orchestrator.decoy`,
YAML profile, then `page`. Modes are `off`, `page`, `deny`, `maze`.

## Tests

- `tests/test_behavior_id.py`
- `tests/test_deception_layers.py`
- `tests/test_masquerade_profiles.py`
- `tests/test_masquerade_proxy.py`
- `tests/test_safe_shell_policy.py`

Related: [`docs/SECURITY_CONTRACTS.md`](SECURITY_CONTRACTS.md),
[`docs/covert-channels.md`](covert-channels.md),
[`docs/operator-safeguards.md`](operator-safeguards.md).
