# modules/lazy_feeds

LazyFeeds is the vulnerability-intelligence engine. One feed is one lazyaddon
YAML (`lazyaddons/cve_<name>.yaml`) carrying a `feed` block; this package turns
those declarations into local, queryable intelligence and exploit stock.

## Contracts (one file per responsibility)

| File | Contract |
|------|----------|
| `spec.py` | Feed schema, validation and `{placeholder}` endpoint expansion. |
| `registry.py` | Load every `feed` YAML from the addon directories (cached, fail-soft). |
| `http.py` | Bounded cached downloads: conditional GET, byte cap, wall-clock deadline, stale-while-error. |
| `store.py` | Atomic artefacts under `sessions/feeds/` plus a locked HTTP metadata index. |
| `sync.py` | Orchestration: fetch -> parse -> write; a failed sync never replaces a good artefact. |
| `parsers/` | One parser module per feed, pure `parse(documents, params) -> rows`. |
| `stock.py` | Feed rows -> `ExploitSpec` stock with stable `feed_*` ids, prefiltered per target. |
| `intel.py` | CVE / CWE / ATT&CK / product-version fusion from local artefacts only. |
| `playbook.py` | Bug class -> next LazyOwn commands (`config/feed_playbook.yaml`). |
| `render.py` | Plain-text reports shared by the CLI and agents. |

## Feed YAML

```yaml
name: cve_kev
description: "..."
enabled: true
category: "00. Feeds"
module_type: feed
tool:
  name: CISA KEV
  execute_command: python3 -m modules.lazy_feeds sync kev
feed:
  parser: kev
  ttl_sec: 86400
  max_bytes: 268435456
  endpoints:
    - https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json
  params: {}          # {placeholder} values for endpoint templates
  contributes: [vuln_intel]
  stock: false        # true joins the exploit stock
  licence: Public domain (CISA)
```

Adding a feed is adding a YAML file plus (when its data shape is new) one parser
module registered in `parsers/__init__.py`. Never edit the engine for a source.

## Declared feeds

`attack`, `epss`, `exploitdb`, `kev`, `metasploit`, `mitre`, `nuclei`, `nvd`,
`osv`, `pocgithub`, `vulhub` - ported from CVEDeck's Rust importers, one Python
module each.

## Operator surface

```
lazyfeed list
lazyfeed show <name>
lazyfeed sync [name ...] [--force] [--years SET] [--ecosystems SET]
lazyfeed stock [--service S] [--cve C] [--source S] [--limit N]
lazyfeed stage <id> [--run]
lazyfeed intel <cve> [--json]
lazyfeed explain <cwe>
lazyfeed technique <Txxxx>
lazyfeed lab <cve>
lazyfeed versions <product> [version]
```

Each feed is also its own addon command (`cve_kev`, `cve_epss`, ...) that runs
`python3 -m modules.lazy_feeds sync <name>`.

## Stock integration

Stock specs flow into the surfaces that already own exploit dispatch:

- `modules/atomic_exploit/ranking.rank` (atomic CLI, `EDBSelector`, chain sweep)
- `modules/exploit_engine/matching._match_atomic_specs` (`auto_pwn` ranking)
- `modules/exploit_engine/execution._catalogue_spec` (`auto_pwn` execution)
- `atomic_exploit_bridge._resolve_spec_id` (`atomic_exploit run --id`, chains)
- `modules/selection/feed.FeedSelector` (`auto_loop` cascade)

Every seam is guarded: a missing or unreadable feed artefact degrades to the
curated catalogue.

## State

`sessions/feeds/` (git-ignored): `<name>.json` parsed rows, `meta.json` HTTP
validators, `raw/` documents, `staged/` operator-staged artefacts.

## Tests

`tests/test_lazy_feeds_*.py` - offline, fixture-driven, with the HTTP seam
injected.
