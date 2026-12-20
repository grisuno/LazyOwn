# Capability matrix

Honest inventory of offensive capabilities: what is **native** in this
repository, what is only a **catalogue** of techniques, what is a
**spec** without transport, and what is **external** to another project.
No claim without an implementation and a test that exercises it, and every
offensive capability is published next to its detection artefact.

**Authorized use.** Every capability here is for authorized penetration
tests, isolation labs and assets you own or are explicitly authorized to
test only. See [`SECURITY.md`](../SECURITY.md) and `soul.md`.

Regenerate/validate: `python scripts/check_claims.py README.md --matrix docs/capability-matrix.md`.
The claim lint fails when a README superlative has no same-line evidence, and
when a `native` capability row has no existing detection artefact.

| Capability | State | Implementation | Test | Detection |
|---|---|---|---|---|
| Diskless staging (memfd + execve) | native | `modules/bof_delivery.py` | `tests/test_bof_delivery.py` | `docs/detection/diskless_memfd.yar` |
| Linux BOF execution | external loader, native delivery | `modules/bof_delivery.py` | `tests/test_bof_desktop.py` | `docs/detection/bof_in_memory.yar` |
| Sleep obfuscation | catalogue | `modules/sleep_obfuscation.py` | `tests/test_sleep_obfuscation.py` | `docs/detection/sleep_obfuscation.yar` |
| SOCKS5 proxy | spec | `modules/socks_proxy.py` | `tests/test_socks_proxy.py` | `docs/detection/socks_tunnel.sigma.yml` |
| JA3 fingerprint | profile only | `modules/c2_profile_engine.py` | `tests/test_c2_profile_engine.py` | `docs/detection/c2_beaconing.sigma.yml` |
| Beacon C2 plane | native | `lazyc2/beacons/service.py` | `tests/test_beacons_store.py` | `docs/detection/c2_beaconing.sigma.yml` |
| Autonomous loop | native | `modules/lazy_loop.py` | `tests/test_lazy_loop.py` | `docs/detection/exploitation_attempt.sigma.yml` |
| APT chain engine | native | `modules/chain_runner.py` | `tests/test_chain_runner.py` | `docs/detection/exploitation_attempt.sigma.yml` |
| auto_pwn | native, partial coverage | `modules/autonomous_exploit_engine.py` | `tests/test_atomic_exploit_bridge.py` | `docs/detection/exploitation_attempt.sigma.yml` |
| WinBox gym | native | `modules/winbox_gym.py` | `tests/test_winbox_gym.py` | `docs/detection/exploitation_attempt.sigma.yml` |
| Detection kit (Sigma, Suricata, MISP) | native | `detection_kit/build_kit.py` | `tests/test_detection_kit.py` | `detection_kit/sigma/lazyown_beacon_checkin.yml` |
| EDR measurement oracle | native | `modules/beacon_mutation/oracle.py` | `tests/test_beacon_mutation.py` | `edrs/README.md` |
| EDR profile catalogue | catalogue | `modules/edr_catalog.py` | `tests/test_edr_catalog.py` | `edrs/README.md` |

States: `native` = implemented and exercised here; `catalogue` =
technique inventory without execution; `spec` = contract without I/O;
`external` = implemented in another project, integrated here.

## Notes that keep the labels honest

- **Diskless execution, not invisibility.** The staging payload never lands on
  disk, but the process, memory and network behaviour stay observable. The
  stager forks (`if os.fork(): os._exit(0)`) so the parent exits and the child
  detaches; that is deliberate crash isolation, not stealth. The staging
  doctrine lives in the BlackSandBeacon project, which is fetched on demand
  and is not part of this repository.
- **BOF loader provenance.** The in-memory ELF loader (`RunELF`) is native to
  BlackSandBeacon, not to the LazyOwn Python shell; LazyOwn stages and delivers
  the object.
- **Sleep obfuscation** is a curated technique catalogue plus config
  validation; it does not emit native beacon code.
- **SOCKS5** ships protocol/config/session contracts only; a transport adapter
  (beacon relay) is required and is not shipped here.
- **JA3** is a simulated profile derived from the configured TLS profile, not a
  fingerprint of the traffic the transport actually emits.
