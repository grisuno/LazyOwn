# Range (Cyber Range)

Local training ranges for junior operators. Practice implant deployment,
lateral movement, and exfiltration without touching real networks.

Available profiles:

| Profile | Topology | Containers | RAM budget | Notes |
|---------|----------|------------|------------|-------|
| `ad-mini` | flat | 3 | ~4 GB | Mini Samba AD with fake traffic |
| `enterprise-flat` | flat | 9 | ~8 GB | Level 1 default; optional `docker-compose.full.yml` adds Wazuh/Velociraptor/Elasticsearch (requires >=12-16 GB, opt-in) |
| `segmented-dual` | segmented | 12 | ~10 GB | Two segments + internal firewall/gateway (requires `CAP_NET_ADMIN`) |

Use `lab range start <profile>` and `lab range stop <profile>`. Each profile
declares its compose file, memory budget and readiness requirements in
`modules.lab_runtime.RANGE_PROFILES`; `range_readiness()` fails explicitly
when required capabilities are absent.
