# Reporting

`modules/reporting` keeps CSV/reporting merge logic out of `lazyown.py`.

- `csv_merge.py` provides `process_scan_csv` and `process_vuln_csv` with the
  historic semicolon-delimited merge behavior; `LazyOwnShell` keeps thin
  wrapper methods for command/callback compatibility.
