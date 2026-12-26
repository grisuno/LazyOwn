# Segmented Dual-Org Range

Two isolated bridge segments (`seg_a` 10.20.10.0/24 and `seg_b`
10.20.20.0/24) joined by an internal firewall and an edge gateway, with a
shared edge network for sensor, credential rotator and edge load balancer.
About 12 containers fit a 32 GB host (~10 GB budget).

The `firewall` and `gateway` containers require `CAP_NET_ADMIN` so they can
enable forwarding and install inter-segment rules. Readiness validation
fails explicitly when the compose file loses that capability; the profile
never degrades silently to a flat network.

```bash
lab range start segmented-dual
lab range stop segmented-dual
```

Copy `.env.example` to `.env` beside the compose file to tune the fixture
password, credential rotation (`CREDENTIAL_ROTATION=on|off`) or traffic
interval.
