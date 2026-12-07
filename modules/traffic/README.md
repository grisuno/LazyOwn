# Traffic package

One contract per module for captured traffic.

- `blob_store.py` — content-addressed body storage: small bodies stay inline,
  large bodies spill to `sha256[:2]/<sha256>.bin`, and every read verifies the
  hash and length before returning bytes. Writes are atomic; `TrafficRecorder`
  stores request/response bodies through it (`req_ref`/`resp_ref`) and
  `get_body` materialises the legacy `req_body`/`resp_body` fields.
