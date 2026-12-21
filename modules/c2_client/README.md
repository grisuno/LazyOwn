# C2 HTTP client

Single home for CLI-to-C2 operator HTTP requests (`modules/c2_client`).

- `C2ClientConfig` carries endpoint, basic auth, TLS verification policy,
  timeout and total attempt count (`DEFAULT_ATTEMPTS = 3`).
- `C2Client` owns one `requests.Session` per shell client and centralizes
  POST transport, bounded exponential-backoff retries with jitter
  (`Retry-After` aware), multipart upload handle rewinds and tasking
  idempotency keys.
- `resolve_tls_verify` resolves `c2_tls_verify` (`auto`, `true`, `false` or
  an explicit CA path) with local `cert.pem` pinning and fail-closed errors
  when no trust anchor is available; only explicit `false` disables TLS
  verification.
- `credentials_sync.py` adopts `.c2_credentials.txt` into shell auth, live
  params and a key-bearing payload, with injected I/O for tests.

The shell wrapper `lazyown.LazyOwnShell._c2_client()` caches one client per
endpoint/auth/TLS tuple. `issue_command_to_c2` and `download_file_from_c2`
force a single attempt so tasking is never duplicated by an ambiguous retry.
