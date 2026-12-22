# Covert C2 channels

Covert transport layer for beacon traffic: DNS-over-HTTPS, algorithmic domain
rotation, malleable HTTP/TLS profiles and cloud-storage exfiltration. These
channels are native modules, not separate implants; every one of them reuses
the beacon tasking and outcome-bus contracts.

## Commands

All commands read their arguments from `payload.json` and `self.params`.

| Command | Source | Purpose |
|---------|--------|---------|
| `doh_beacon` | `cli/commands/dns_exfil.py` | Run a DNS-over-HTTPS beacon against an operator-controlled domain. |
| `dns_beacon` | `cli/commands/dns_exfil.py` | Classic DNS TXT beacon. |
| `dns_beacon_status` | `cli/commands/dns_exfil.py` | Inspect a running beacon. |
| `dns_exfil_listen` | `cli/commands/dns_exfil.py` | Authoritative listener for DNS TXT tasking. |
| `cloud_exfil` | `cli/commands/dns_exfil.py` | Upload staged loot through a cloud provider; queue on failure. |
| `http_exfil_server` | `cli/commands/dns_exfil.py` | Receive HTTP POST exfiltration. |
| `smb_exfil` | `cli/commands/dns_exfil.py` | SMB exfiltration path. |
| `exfil_start_server` | `cli/commands/dns_exfil.py` | Start the combined exfiltration listener. |

## Modules

| Module | Contract |
|--------|----------|
| `modules/doh_beacon.py` | `DoHBeacon.check_in()` and `send_result(command, output, exit_code)` tunnel heartbeats, tasking and results inside DNS TXT queries carried over HTTPS to a JSON-API resolver (`cloudflare-dns.com`, `dns.google`). Fernet payload encryption, DGA domain rotation, rotating URIs and user-agent pools. `run()` owns the sleep/jitter loop. |
| `modules/dga.py` | `DgaGenerator` derives deterministic domains from a shared secret and a time window (`window_seconds`, `current_window`, `domain_for`, `current_domain`, `domain_schedule`, `validate_domain`). `decoy_pool()` supplies plausible non-routable noise; `generate_seed()` creates a new secret. |
| `modules/c2_profile_engine.py` | Extended malleable C2 profiles: `HttpProfile` (URI pool, user-agent pool, body wrap/unwrap), `TlsProfile` (cipher list, ALPN, JA3 preview), `DnsProfile` (query subdomain encoding), `SmbProfile`, `WebSocketProfile`. `ProfileRotator` advances profiles with cooldown windows; `ProfileEngine.validate_all()` fails closed on bad profiles; `from_payload()` is the composition root. |
| `modules/cloud_exfil.py` | `CloudExfilConfig.from_payload()` reads `payload.json -> cloud_exfil` (`enabled`, `provider` in `gdrive`/`onedrive`/`dropbox`, `tokens`, `queue_dir`, `timeout_s`, `extra_headers`). `CloudExfilManager.upload()` and `flush_queue()` stage failed uploads on disk and append outcomes to a JSONL audit log. |

## Wire and detection surface

- MITRE: T1071.004 (DNS), T1572 (protocol tunneling), T1102.002
  (bidirectional communication), T1567 (exfiltration over web service).
- A DoH check-in looks like ordinary HTTPS resolver traffic; the detection
  story is domain age, query entropy, TXT volume and JA3/JA4 drift rather
  than a known C2 port. Ready-made indicators live in
  [`detection_kit/`](../detection_kit/README.md).
- Hardening (`3658ac9d`, `39ccca8c`): TLS contexts are explicit, product
  identity claims are bounded, and authenticated C2 calls fail closed.
  Operator credentials are never logged.

## Configuration

```yaml
lazyaddons/doh_beacon_addon.yaml:
  params: domain (required), resolver, sleep, jitter, dga_seed
  env: DOMAIN, RESOLVER, DGA_SEED
payload.json:
  cloud_exfil: {enabled, provider, tokens, queue_dir, timeout_s, extra_headers}
  orchestrator: {profiles, c2_profile_engine}
```

## Tests

- `tests/test_lazy_covert_channels.py` covers DoH TXT unwrap, DGA window
  determinism, profile validation and cloud-exfil queue behaviour.

Related: [`docs/c2.md`](c2.md), [`docs/exfil.md`](exfil.md),
[`docs/deception.md`](deception.md), [`docs/related-projects.md`](related-projects.md).
