# modules/lazy_feeds/parsers

One module per feed source, one uniform contract:

```python
NAME = "kev"

def parse(documents: Sequence[tuple[str, bytes]],
          params: Mapping[str, Any]) -> list[dict[str, Any]]:
    ...
```

- `documents` are the successfully fetched `(url, payload)` pairs of one feed
  (payloads may be gzipped or zipped; `_common` sniffs the magic).
- `params` are the feed YAML parameters merged with CLI overrides.
- Parsers are pure: no network, no filesystem, no globals. Each is testable
  from a byte fixture.
- Rows are plain JSON dicts; each module's docstring documents its row schema.
- `parsers/__init__.py` registers every module in `PARSERS`.

Sources: `attack`, `epss`, `exploitdb`, `kev`, `metasploit`, `mitre`, `nuclei`,
`nvd`, `osv`, `pocgithub`, `vulhub`.
