# Live OS inference

`modules/lazy_osinfer.py` is the single "ask the machine" step. It classifies
a target as `linux`, `windows` or unknown from one ping reply, falls back to
banner evidence when ICMP is filtered, and persists a confident verdict on
the asset graph and world model as `os_hint`.

## Contract

| Function | Purpose |
|----------|---------|
| `infer_from_ttl(ttl)` | Initial TTL 64 (Linux/Unix), 128 (Windows), 255 (network gear); 61-64 and 33-60 classify as Linux, 125-128 and 65-124 as Windows, everything else unknown. |
| `infer_from_ping_output(output)` | Parse `ttl=`/`TTL=` from ping stdout into `{os, ttl, reason}`. |
| `infer_from_banner(text)` | Strong markers (`microsoft windows`, `iis/`, `remote desktop`) outrank weak ones (`msrpc`, `microsoft-ds`, `winrm`, `smb`); Linux markers cover `openssh`, `nginx`, `apache`, distro names. |
| `probe_target_os(target, timeout=4.0)` | One `ping -c 1` via `safe_run_argv`, then banners; returns `{os, ttl, reason, remembered}`. |
| `remember_host_os(target, os_name, reason)` | Cache the verdict on the asset graph and world model. |
| `addon_target_os(name)` / `verb_target_os(command)` | OS affinity declared by addons and verbs. |
| `os_compatible(verb_os, host_os)` / `verb_compatible_with_host(command, host_os)` | Gate verbs by host OS. |
| `host_os_for_target(target)` | Read the remembered hint back from the world model. |
| `learn_from_transcripts(target, transcripts)` | Infer from executed step outputs. |
| `merge_os(current, new)` | Combine hints without downgrading a confident verdict. |

## Callers

- `do_ping` (`cli/commands/recon.py`) reuses `infer_from_ping_output` and
  calls `remember_host_os` with the same reason string.
- `auto_pwn` (`cli/commands/pwn.py`) calls `probe_target_os` before
  profiling every target and logs the verdict; an inconclusive probe keeps
  the profile OS unknown instead of guessing.
- `modules/exploit_engine/profiling.py` no longer lets the nmap fallback
  overwrite a confident world-model `os_hint` with the payload `os_id`.
  Nmap data still fills every other field via `setdefault`.

## Consumers

Verb OS compatibility, addon selection, exploit profiling, chains and the
world model all read the same hint. A Windows host with port 445 open is no
longer profiled as Linux because of a stale `payload.json` default.

## Tests

- `tests/test_os_probe.py` (TTL bands, filtered ICMP fallback, banner
  precedence, persistence and profiling merge).

Related: [`docs/recon.md`](recon.md),
[`docs/autonomous-loop.md`](autonomous-loop.md),
[`docs/killchain_contracts.md`](killchain_contracts.md).
