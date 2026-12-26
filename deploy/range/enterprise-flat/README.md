# Enterprise Flat Range (Level 1)

Lightweight flat topology for 32 GB operator hosts: 9 containers covering a
Samba domain controller, mail sink, load balancer/web tier, gateway,
Linux workstation, normalized sensor, background traffic generator and a
credential rotator. Credentials are preconfigured lab fixtures controlled by
`LAB_ADMIN_PASS` and `CREDENTIAL_ROTATION` (`on|off`).

- Compose: `docker-compose.yml` (about 8-10 containers, ~8 GB RAM budget).
- Optional level 2: `docker-compose.full.yml` adds Wazuh Manager,
  Velociraptor and Elasticsearch. It is opt-in and requires **>= 12-16 GB
  RAM** on top of the level-1 stack; never the default.

Bring it up through the existing CLI:

```bash
lab range start enterprise-flat
lab range stop enterprise-flat
```

Copy `.env.example` to `.env` beside the compose file to set the fixture
password or turn credential rotation off.
