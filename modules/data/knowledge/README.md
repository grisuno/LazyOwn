# Knowledge pack

Offline security taxonomy data used by `modules/loop/knowledge_pack.py` and the
`knowledge_lookup` loop tool:

- `attack.json`: MITRE ATT&CK Enterprise techniques.
- `wstg.json`: OWASP Web Security Testing Guide tests.
- `cwe.json`: MITRE Common Weakness Enumeration weaknesses.
- `sources.json`: source URL, license, retrieval date, SHA-256 and entry count.
- `NOTICE` and `licenses/`: attribution and the upstream license texts.

The data files are generated from the official sources and are distributed
under their own terms. They are not covered by this repository's AGPL-3.0
license. See `NOTICE` for the attribution of each source.

The runtime never downloads this data: lookup reads these committed files.
