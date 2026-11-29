# edrs/ — EDR catalogue for stealth testing

One YAML per free-tier / trial EDR that can be installed on a lab guest
(WinBox VM today) to measure the stealth layer of `auto_loop`, `auto_pwn`
and the beacon chains against real detection surfaces.

## Contract

- File name = catalogue key (`edrs/wazuh.yaml` → `edr install wazuh`).
- Discovered by `modules/edr_catalog.load_catalog()` — zero code changes
  to add an EDR: drop `edrs/<name>.yaml`, run `edr list`.
- Required fields: `name`, `agent_url`, `agent_installer`, `install_cmd`,
  `service`, `verify_cmd`, `uninstall_cmd`. Optional: `manager` (Docker
  image for the operator host), `processes`, `notes`, `free_tier`.
- `install_cmd` supports the `{manager_host}` placeholder (substituted
  with the orchestrator `edr.manager_host` or `--host`).

## Commands

```
edr list                    # catalogue table
edr manager <name>          # deploy the manager container (operator host)
edr install <name> [--host IP]   # download MSI + winbox upload + silent install
edr status [name]           # sc query on the guest (default: orchestrator edr.active)
edr uninstall <name>        # silent uninstall on the guest
```

## Rotation

Run `edr uninstall <current>` before `edr install <next>`. First entry:
Wazuh (fully free, unattended MSI). Candidates for the next slots:
CrowdSec, Elastic Defend (trial), Heimdal (trial), Falcon (trial).
