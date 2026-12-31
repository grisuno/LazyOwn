# LazyOwn Security Contracts

This document is the single source of truth for every security contract
implemented by the LazyOwn framework. Each section describes one contract:
its invariant, the file that owns it, the configuration keys it consumes,
and the tests that prove it.

Every contract follows the SDD + TDD + BDD methodology: the spec is
written in the module docstring first, the failing tests are written
next, and only then does the implementation land. Boy-scout mode is
on by default: any tech debt or security issue encountered while
implementing one of these contracts is fixed in the same change.

## Compat strategy

PROD fail-fast: when ``env == "PROD"`` and a required C2 key is missing
or invalid, the framework refuses to start the affected service.

DEV warn-and-default: when ``env != "PROD"`` missing keys print a clear
warning and a documented default is used so existing engagements keep
working.

AES key: lives in ``payload.json`` as ``aes_key`` (64 hex chars, 32
bytes). The resolved value is available as ``self.aes_key`` (bytes) and
``self.params['aes_key']`` (hex string) on every consumer. Lazyaddon
templates may use ``{{aes_key}}`` and ``{aes_key}`` for substitution.

## Contract index

| # | Module | Purpose | Test file | Config keys |
|---|--------|---------|-----------|-------------|
| 1 | `lazyc2/security/cors.py` | Origin allowlist for Socket.IO and HTTP | `tests/test_cors_policy.py`, `tests/test_cors_behavior.py` | `env`, `lhost`, `c2_allowed_origins` |
| 2 | `lazyc2/security/csrf.py` | Per-session CSRF token gate | `tests/test_csrf_policy.py`, `tests/test_csrf_behavior.py` | `c2_csrf_enabled`, `c2_csrf_exempt_paths` |
| 3 | `lazyc2/security/command_allowlist.py` | `/api/run` verb allowlist + audit | `tests/test_command_allowlist.py`, `tests/test_command_allowlist_behavior.py` | `c2_api_command_allowlist` |
| 4 | `lazyc2/security/https_redirect.py` | HTTP -> HTTPS redirect in PROD | `tests/test_https_redirect.py` | `env`, `c2_https_redirect` |
| 5 | `lazyc2/security/trusted_proxy.py` | `X-Forwarded-For` parser with operator allowlist | `tests/test_trusted_proxy.py` | `c2_trusted_proxy_count`, `c2_operator_ip_allowlist` |
| 6 | `lazyc2/security/html_sanitizer.py` | bleach-backed HTML cleaner | `tests/test_html_sanitizer.py` | n/a (constants in `lazyc2/security/constants.py`) |
| 7 | `core/safe_subprocess.py` | Default-deny shell runner | `tests/test_safe_subprocess.py`, `tests/test_safe_subprocess_behavior.py` | n/a |
| 8 | `core/config.py` (`resolve_aes_key`) | AES key resolver from payload / disk / random | `tests/test_aes_key_propagation.py` | `aes_key` |

Plus pre-existing contracts from the first security pass:

| # | Module | Purpose | Test file | Config keys |
|---|--------|---------|-----------|-------------|
| 9 | `lazyc2/security/services.py::SecretKeyManager` | Flask secret key persistence | `tests/test_security_lazyc2.py` | `LAZYOWN_SECRET_KEY` env |
| 10 | `lazyc2/security/services.py::SafeFileService` | Path-traversal-safe file I/O | `tests/test_security_lazyc2.py` | n/a |
| 11 | `lazyc2/security/services.py::AESKeyManager` | On-disk AES key generator | `tests/test_security_lazyc2.py` | n/a |
| 12 | `lazyc2/security/validators.py` | Pure validators (route, template, yaml, AES, password) | `tests/test_security_lazyc2.py` | n/a |
| 13 | `core/hardening.py` (TLS, path, secret, emoji contracts) | Shared security primitives for the CodeQL batch | `tests/test_security_alerts_fix.py` | `LAZY_PROXY_ALLOW_SELF_SIGNED_LAB`, `LAZY_PROXY_TRUST_CA` |
| 14 | `modules/lazy_proxy.py` (SSRF pinning, TLS opt-in) | Validated-IP dialing, origin-form paths, gated self-signed fallback | `tests/test_security_alerts_fix.py`, `tests/test_lazy_proxy.py` | `LAZY_PROXY_ALLOW_PRIVATE`, `LAZY_PROXY_ALLOW_SELF_SIGNED_LAB`, `LAZY_PROXY_TRUST_CA` |
| 15 | `core/reverse_shell_secret.py` + `lazyc2.py` | Sealed reverse-shell fallback password | `tests/test_security_alerts_fix.py` | `c2_reverse_shell_password` |
| 16 | `modules/domain_dominance.py` (loot sealing) | Sealed AD loot with legacy fallback | `tests/test_security_alerts_fix.py` | n/a (shared `key.aes`) |
| 17 | `skills/claude_md_orchestrator/validators.py` (emoji matcher) | Regex-range-free emoji detection | `tests/test_security_alerts_fix.py` | n/a |
| 18 | `skills/lazyown_mcp.py` (trace redaction) + `cli/commands/scan.py` (MSF rc shred) | Redacted worker traces, minimal plaintext lifetime for SMB creds | `tests/test_security_alerts_fix.py` | `LAZYOWN_KEEP_MSF_RC` |

## Contract 1: CORS origin allowlist

**File:** `lazyc2/security/cors.py`
**Owns:** `CorsPolicy`
**Invariants:**

1. The wildcard `*` is never returned. CSV inputs drop `*` tokens.
2. `env == "PROD"` with empty allowlist raises `CorsConfigError`.
3. `env != "PROD"` with empty allowlist falls back to
   `http://{lhost}` + `https://{lhost}` (plus a `localhost` alias when
   the lhost is `127.0.0.1`).
4. `is_allowed(origin)` matches scheme + hostname (port-insensitive).
5. `origins_for_socketio()` returns the allowlist expanded with the
   configured `c2_port` and the common C2 ports (443, 5000, 5001, 8000,
   8080, 8443, 8888, 9000) so flask-socketio's exact-match check on the
   `Origin` header passes for the xterm.js terminal, beacon clients, and
   operator browser. This is what kept the websocket upgrade from being
   rejected with HTTP 400 after the wildcard was removed.

**Wire-up:** `lazyc2.py:2174` `socketio = SocketIO(..., cors_allowed_origins=_cors_policy.origins_for_socketio(), ...)`.

## Contract 2: CSRF token gate

**File:** `lazyc2/security/csrf.py` (pure policy) +
`lazyc2/security/csrf_flow.py` (Flask wiring)
**Owns:** `CSRFPolicy`, `make_csrf_protect` / `register_csrf_flow` wired
in `lazyc2.py`
**Invariants:**

1. `issue(session_id)` returns a 32-byte URL-safe token, stable per session.
2. `validate(session_id, token)` is constant-time (`hmac.compare_digest`).
3. `is_exempt(path)` returns `True` for `/login`, `/logout`, `/register`,
   `/api/beacon/*`.
4. Safe methods (`GET`, `HEAD`, `OPTIONS`, `TRACE`) bypass the check.
5. Full flow (E2E): authenticated browser session gets a per-session key
   stored in the signed Flask session; the response carries the policy
   cookie (`XSRF-TOKEN`, the session key read back by the gate) and the
   readable token cookie (`LAZY_CSRF_TOKEN`). Templates get `csrf_token`
   via a context processor (hidden `xsrf_token` fields) and a JS shim in
   `base.html` echoes the token as `X-XSRF-TOKEN` on every mutating
   `fetch`/`XMLHttpRequest`.
6. HTTP Basic requests are exempt: the CLI, MCP and telegram channels
   authenticate over Basic and are not CSRF-exposable.

**Wire-up:** `lazyc2.py:csrf_protect` (factory-built) applied to
`/issue_command`, `/api/run`, `/api/loops`, `/api/loops/<id>/stop` and
`/upload_zip`; `lazyc2.py:_register_csrf_flow(app, ...)` installs the
issue/delivery hooks; `lazygui` echoes the token from its cookie jar.
Set `c2_csrf_enabled=false` in `payload.json` to disable without code
changes. E2E coverage: `tests/test_csrf_flow_e2e.py`.

## Contract 3: Command allowlist (`/api/run`)

**File:** `lazyc2/security/command_allowlist.py`
**Owns:** `CommandAllowlist`, `CommandDecision`, `CommandRejectionReason`
**Invariants:**

1. First whitespace-delimited token is matched case-insensitively.
2. Shell metacharacters (`;`, `|`, `&`, `$`, `>`, `<`, backtick,
   newline, carriage return, backslash) are always rejected.
3. Empty / non-string input is rejected with reason `EMPTY`.
4. Every decision (allowed or denied) is appended to
   `sessions/api_command_audit.jsonl` as one JSON line.

**Wire-up:** `lazyc2.py:run_command` calls `_command_allowlist.check(command)`
before `shell.one_cmd`.

## Contract 4: HTTPS redirect

**File:** `lazyc2/security/https_redirect.py`
**Owns:** `HTTPSRedirect`, `RedirectResponse`
**Invariants:**

1. `is_secure=True` request always passes through.
2. `is_secure=False` + `env="PROD"` + `enabled=True` returns a 301
   redirect to the same URL with the scheme replaced by `https`.
3. Path, query string, and host header are preserved.

**Wire-up:** `lazyc2.py:_enforce_https_redirect` registered as
`@app.before_request` after `_metrics_before_request`.

## Contract 5: Trusted proxy resolver

**File:** `lazyc2/security/trusted_proxy.py`
**Owns:** `TrustedProxyResolver`
**Invariants:**

1. `trusted_count == 0` ignores `X-Forwarded-For` entirely.
2. `trusted_count > 0` parses right-to-left, skipping `trusted_count`
   hops, and returns the leftmost untrusted address.
3. `is_operator(ip)` does an exact-string comparison.

**Wire-up:** `_trusted_proxy_resolver` exposed as a module-level object
in `lazyc2.py` for the `decoy()` and operator-only route gates.

## Contract 6: HTML sanitizer

**File:** `lazyc2/security/html_sanitizer.py`
**Owns:** `sanitize_html`
**Invariants:**

1. `<script>`, `<iframe>`, `<object>`, `<embed>`, `<style>`, `<svg>`,
   `<math>`, `<form>`, `<input>`, `<button>`, `<textarea>`, `<select>`
   are removed entirely (tag + content).
2. `on*=` event handlers are stripped.
3. `javascript:` URIs in `href` and `src` are removed.
4. HTML comments are stripped.
5. Benign tags (`p`, `strong`, `em`, `ul`, `ol`, `li`, `a`, `code`,
   `pre`, `h1`..`h6`, `blockquote`) survive untouched.

**Wire-up:** `lazyc2.py:_sanitize_html` now delegates to
`lazyc2_sanitize_html`, which is the bleach-backed implementation.

## Contract 7: Safe subprocess runner

**File:** `core/safe_subprocess.py`
**Owns:** `SafeRunner`, `SafeRunResult`, `ShellNotAllowedError`
**Invariants:**

1. `run_shell(cmd, allow=False)` raises `ShellNotAllowedError`.
2. `run_shell(cmd, allow=True, reason="...")` requires a non-empty
   `reason`; an empty `reason` raises `ValueError`.
3. `run(argv)` is always allowed and never audits.
4. Every `run_shell` call is appended to the audit log (one JSON line)
   whether allowed or denied.

**Wire-up:** `utils.py:run` now delegates to `SafeRunner.run_shell`
with an explicit reason so existing CLI commands keep working.

## Contract 8: AES key resolution and propagation

**File:** `core/config.py` (`resolve_aes_key`, `Config`)
**Owns:** `self.aes_key` (bytes), `self.params['aes_key']` (hex string)
**Invariants:**

1. A 64-char hex `aes_key` in the payload decodes to 32 bytes.
2. An on-disk `sessions/key.aes` is loaded when the payload is empty.
3. Otherwise `os.urandom(32)` is generated and persisted with mode
   `0o600`.
4. Lazyaddon templates can use `{{aes_key}}` and `{aes_key}` for
   substitution; the existing addon substitution iterates over the
   whole payload so the key flows automatically.

**Wire-up:** `lazyaddons/beacon.yaml` now exports
`LAZYOWN_AES_KEY={{aes_key}}` so the Go beacon stub can use the same
key as the C2.

## Wire-up summary (boy-scout changes inside `lazyc2.py`)

- Replaced `cors_allowed_origins="*"` with `_cors_policy.origins_for_socketio()`.
- Replaced `ENV = "PROD"` with `ENV = _env_tag()`.
- Added `app.config['MAX_CONTENT_LENGTH']` driven by `c2_max_upload_size_mb`.
- Added `@app.before_request _enforce_https_redirect` for HTTPS upgrade.
- Replaced `_sanitize_html` regex with bleach-backed
  `lazyc2.security.html_sanitizer.sanitize_html`.
- Replaced the `/download` path resolution with `SafeFileService`.
- Replaced the hardcoded `reverse_shell_password = "..."` fallback in
  `/lazyos` with a payload-driven resolver that warns on legacy use.
- Gated `/api/run` with `CommandAllowlist` and `/issue_command`,
  `/api/run` with `@csrf_protect`.
- Replaced `/register` rate limit with `c2_register_limit` (was
  sharing `c2_login_limit`).
- Imported the new policy objects at module top of `lazyc2.py`.

## Contract 9: CodeQL batch — weak crypto, clear-text secrets, TLS, injection

Test suite: `tests/test_security_hardening_v5.py` (31 tests).
Mutation validation: the unmaintained Crypto tunnel scripts (`icmp_server`,
`icmp_client`, `lazyownclient`, `lazyownserver`, `tel`) were deleted in the
v5 hardening sweep; the maintained AES-256-GCM implementation lives in
`core/crypto.py` and `modules/lazyenc.py`.

| CodeQL | File | Fix |
|--------|------|-----|
| #895 weak crypto algo | removed Crypto tunnel scripts (see `tests/test_security_hardening_v5.py`) | `MODE_ECB` replaced with `MODE_GCM`; every payload carries a random nonce and authentication tag; `decrypt_and_verify` rejects tampering; nonce/tag/buffer lengths are module constants; `check_sudo()` moved under `__main__` |
| #867 weak hashing on sensitive data | `modules/phishing_orchestrator.py` | `_hash_credential_for_log` keyed with `hmac.new(derived_key, ...)` instead of salted plain SHA-256 |
| #865 clear-text storage | `utils.py` | `create_caldera_config` no longer embeds `lazyownblueadmin`/`lazyownredteam*`; all user passwords generated via `secrets`; file chmod 0600 |
| #864 clear-text logging | `utils.py` | `Spray` success output no longer prints the sprayed password |
| #863 clear-text storage | `cli/commands/phishing_wizard.py` | `_log_credentials` encrypts the password (`_encrypt_credential`) and hashes it for the audit log; `do_phish_report` decrypts (`_decrypt_credential`); `_ensure_session_key` provisions `sessions/.secret_key` |
| #862 / #861 clear-text logging | `lazyc2.py` | one-time admin password written to `sessions/{rbac,users}_initial_admin.txt` (0600) via `_persist_bootstrap_password`, never printed |
| #851 insecure TLS version | `modules/network_opsec.py` | `context.minimum_version = ssl.TLSVersion.TLSv1_2` before `wrap_socket` |
| #859 cookie injection | `lazyc2/blueprints/addons.py` | reflected CSRF `client_id` cookie must match `^[A-Za-z0-9_-]{43}$` before reuse, else a fresh token is issued |
| #858 / #857 exception exposure | `lazyc2/blueprints/api.py` | health responses return generic `"error"`; exception details logged server-side via `logger.exception`, never serialized to clients |

**Invariants:**

1. C2 tunnel payloads are authenticated with AES-256-GCM; unauthenticated
   ECB is forbidden anywhere in `modules/icmp_*.py`.
2. Credential log fingerprints are keyed HMACs, never unsalted/salted fast
   hashes of the plaintext.
3. No bootstrap admin password, sprayed password, or captured credential is
   written to stdout or stored in clear text.

## Contract 10: CodeQL batch — SSRF, TLS, clear-text storage, ReDoS, paths

Test suite: `tests/test_security_alerts_fix.py` (16 tests, TDD red-to-green
for this batch). Mutation spot-checks: metadata-guard bypass, plaintext
sealing fallback, and `commonpath` removal are all killed by the suite
(one overlapping guard, the `("." , "..")` tuple in `is_safe_path_segment`,
is intentionally redundant with the leading-dot rule and documented as
defense in depth).

| CodeQL | File | Fix |
|--------|------|-----|
| #941, #952-954 SSRF | `modules/lazy_proxy.py` | `resolve_validated_target()` validates the target, resolves DNS, and returns pinned IP literals; `_dial_pinned()` dials the pinned IPs in order (no re-resolution, no rebinding TOCTOU) while SNI and Host keep the validated hostname; `_PinnedHTTPConnection` / `_PinnedHTTPSConnection` apply the same pinning to relayed requests; `_validate_upstream_path()` accepts origin-form paths only |
| #949, #964, #965 insecure TLS | `modules/lazy_proxy.py`, `tests/test_lazy_proxy.py` | the `CERT_NONE` fallback is gated by `tls_lab_unverified_allowed()` (loopback/private literal plus explicit `LAZY_PROXY_ALLOW_SELF_SIGNED_LAB=1`); default is fail-closed with an actionable hint (`LAZY_PROXY_TRUST_CA` or the opt-in flag); TLS 1.2 floor lives in `core/hardening.tls_secure_context()` |
| #963 clear-text storage | `lazyc2.py`, `core/reverse_shell_secret.py` | the generated fallback is sealed with Fernet (`enc:v2:`, key from the shared `key.aes` resolver), written owner-only (0700 dir / 0600 file), and reused across restarts; legacy plaintext files still load |
| #961 clear-text storage | `modules/domain_dominance.py` | loot secrets sealed via `core/hardening.seal_secret()` with plaintext fallback for legacy workflows; `_unseal_loot_secret()` reveals values for operator reuse |
| #962 clear-text storage | `modules/lazy_loop.py` | activity records are scrubbed with `scrub_secrets()` before the append-only write and stored 0600; covered by regression test, no code change needed |
| #938 clear-text storage | `skills/lazyown_mcp.py` | `_trace_append()` redacts records with `core/hardening.redact_text()` and enforces 0700/0600 modes |
| #924 clear-text storage | `cli/commands/scan.py` | the MSF rc file is created with `O_NOFOLLOW` + 0600 and shredded (overwrite + unlink) after `msfconsole` runs unless `LAZYOWN_KEEP_MSF_RC=1` |
| #955-959 path injection | `lazyc2.py` (`view_yaml`) | directory and filename checks replaced with linear-scan validators (`is_safe_dir_path`, `is_safe_yaml_name`, no regex); resolution goes through `safe_join_under()` (realpath + commonpath); enumeration caps are named constants |
| #960 polynomial regex | `lazyc2.py` (`view_yaml`) | the YAML filename regex is gone, replaced by the linear `is_safe_yaml_name()` scan |
| #966-972 permissive regex range | `skills/claude_md_orchestrator/validators.py` | the broad emoji character class is replaced by `_EmojiPattern`, an ordinal-interval matcher over `core/hardening` intervals with the same `finditer` API; no regex literal with wide ranges remains |
| #926 clear-text logging | `lazyc2.py` (`get_output`) | shell output (routinely credential-bearing) is no longer interpolated into server logs; only `type(output).__name__` is logged, mirroring the `/api/run` handler |
| #942-947 exception exposure | `lazyc2.py`, `lazyc2/blueprints/auth.py`, `lazyc2/blueprints/addons.py` | no `jsonify` / `render_template` / `flash` response carries a raw exception object: palette errors, tenant flashes, addon-save flashes, and compliance flashes are generic strings with a server-side `type(exc).__name__` log; enforced by an AST audit test over `lazyc2.py` and every blueprint |
| #950 URL sanitization (test) | `tests/test_lazy_loop.py` | the webhook helper additionally rejects userinfo (`user:pass@host`) so credential-bearing URLs can never match; exact-host equality was already fail-closed |
| #951 clear-text storage | `modules/lazy_loop.py` | graph node text is scrubbed with `scrub_secrets()` at the choke points (`ExplorationGraph.add_node`, engine `edit_goal`, cold-digest restore) so finding/goal stores never persist credentials; sealed credential stores stay the only home for secrets |

**Invariants:**

1. No upstream socket is ever opened to a hostname; only to a validated,
   policy-filtered IP literal, with the hostname used solely for SNI,
   Host header, and certificate verification.
2. Cloud metadata endpoints (IPs and hostnames, including DNS-resolved
   addresses) are always denied, independent of `LAZY_PROXY_ALLOW_PRIVATE`.
3. Unverified TLS never engages by default; it requires an explicit
   operator opt-in scoped to lab hosts, and the TLS 1.2 floor still applies.
4. Path and filename validation is linear-time with no regular
   expressions on untrusted input.
5. Secrets at rest are sealed (`enc:v2:`) or scrubbed/redacted, files are
   owner-only, and plaintext lifetime is minimized (shred after use).
6. HTTP responses and flashes carry generic error strings only; exception
   objects (paths, library internals) stay in server-side logs as type
   names. An AST test audits every response call in `lazyc2.py` and all
   blueprints.
7. Server logs never interpolate command output or exception text; type
   names only.

**Operator notes (behavior changes):**

- Lab targets with self-signed certificates now fail closed. For recorder
  workflows against such targets, set `LAZY_PROXY_ALLOW_SELF_SIGNED_LAB=1`
  or provide a bundle via `LAZY_PROXY_TRUST_CA=<path>`.
- `LAZY_PROXY_ALLOW_PRIVATE=0` denies resolved private/loopback addresses;
  the default (`1`) keeps lab targets reachable, as required by the
  pentest workflow.
- `LAZYOWN_KEEP_MSF_RC=1` preserves `sessions/meta.rc` after `smbattack`
  for debugging; the default deletes it.

## v4 reference — command execution hardening details

`core/safe_exec.py`:
- `safe_system` — rejects shell metacharacters (`;`, `|`, backtick, `$()`) before execution
- `safe_run_argv` — shell=False enforced, null-byte rejection
- `safe_run_shell` — gated by `allow=True` + reason, audited
- `safe_clear_screen` — tput/ANSI escapes, never os.system
- `validate_url` — rejects shell metacharacters in URLs, enforces http/https scheme
- `safe_git_clone` — validates URL + subprocess list-form (no os.system)
- `safe_ip_show` — parses `ip a show` output in Python (no shell pipes)
- `safe_find_tool` — replaces hardcoded paths with shutil.which
- `safe_file_read` — size-limited file reading

Files hardened (v4):

| Fix | File |
|-----|------|
| URL injection prevention | `poc_tui/plugin_loader.py` |
| os.system eliminated | `modules/morse.py`, `modules/c2_builder.py`, `modules/ia_*.py`, `cli/commands/recon.py`, `cli/commands/misc.py` |
| shell=False enforced | `lazyc2.py` `execute_command` |
| shell=True eliminated | `modules/dpapi_harvester.py`, `modules/edr_detector.py` |
| Injection prevention | `modules/conditional_hooks.py` (`shlex.quote`) |
| Hardcoded paths removed | `telegram_hermes.py`, `modules/c2_builder.py`, `cli/commands/anti_forensics.py`, `cli/commands/persist.py`, `cli/commands/exfiltration.py`, `cli/commands/postexp.py` |

## C2 transport and evasion contracts

Each module below is a single-file contract for one transport or evasion
concern. All ship with 94 percent or higher mutation-killed coverage.

| Contract | Module | Tests |
|----------|--------|-------|
| Extended malleable C2 (TLS, DNS, SMB, WebSocket) | `modules/c2_profile_engine.py` | `test_c2_profile_engine.py` |
| BOF catalog, marketplace, registry | `modules/bof_registry.py` | `test_bof_registry.py` |
| Sleep obfuscation engine (9 techniques) | `modules/sleep_obfuscation.py` | `test_sleep_obfuscation.py` |
| SOCKS5 proxy spec engine | `modules/socks_proxy.py` | `test_socks_proxy.py` |
| HTTP malleable profiles (base) | `modules/c2_profile.py` | (built-in CLI) |

## Process execution contract

I ban `os.system` in production code and manual `sys.stdout` reassignment.
The contract is enforced by `tests/test_no_shell_execution.py`, which parses
the production tree with `ast`. A string that merely mentions `os.system` (a
target payload or a docstring) does not count. Only a real call node or a real
assignment node fails. The mutation gate `tests/run_mutation_no_shell.py`
reintroduces each pattern and asserts the scanner kills it.

### Shell semantics and colored output

Banning `shell=True` blindly was a category error. The generic runners
(`LazyOwnShell.cmd`, `core.process.run_command`, `SafeRunner.run_shell`,
`ResourceScript.run_command`) carry shell command strings, so they need a
shell. I added `core.safe_exec.needs_shell` to detect redirection, pipes,
chaining, substitutions, globs, and tilde expansion. When the syntax is
present the runner uses `["bash", "-c", command]`; otherwise it uses
`shlex.split` with `shell=False`. `tests/test_shell_semantics.py` pins the
detection, and `tests/run_mutation_shell_semantics.py` kills a mutant that
disables it. The same tests pin `core.hardening.terminal_env`, which forces
`CLICOLOR_FORCE` and `FORCE_COLOR` so piped tools such as gum keep their
colors while the framework tees output to a log.

## Contract 11: C2 boot credential bootstrap

Every `lazyc2.py` boot resolves one effective (user, password) pair and
never strands the operator: the pair is always printed to the terminal,
always saved to `.c2_credentials.txt` with mode `0600`, and always
registered in the RBAC store (`lazyc2.security.cli_credentials.register_cli_user`
updates an existing account or creates the boot user as admin). An
unreadable users store is left untouched (`skipped_unreadable`), so
corrupted operator state is never overwritten. Pinned by
`tests/test_c2_credential_bootstrap.py` (unit + static boot assertions).

## Contract 12: CodeQL batch — path containment, KDF, ReDoS, binds, HTML

Test suites: `tests/test_security_codeql_batch.py`,
`tests/test_codeql_alert_fixes.py`, `tests/test_session_index.py`,
`tests/test_c2_keyring_kdf.py`, `tests/test_lab_artifacts.py`,
`tests/test_evidence_bindings.py`, `tests/test_port_reclaim.py`,
`tests/test_c2_tools_registry.py`.

| CodeQL | File | Fix |
|--------|------|-----|
| #1185 path injection | `lazyc2/blueprints/promptpacks.py` | `_allowed_target` never resolves request input: the raw value is only compared as a normalized string and the returned path is always the operator-configured allowlist entry |
| #1183, #1184 path injection | `modules/operation.py` (`OperationManager.get`) | the operation id must be one safe path segment and the joined path goes through `core.paths.safe_path_join` before any filesystem access |
| #1178 path injection | `modules/loop/task_records.py` (`TaskArchive.restore`) | the archive path is realpath-confined to the loop store and must name an `archive_*.json` snapshot |
| #1168 path injection | `lazyc2/blueprints/loop_console.py` (`_archive_path`) | containment delegated to `core.paths.realpath_contained` |
| #1159-1162 path injection | `modules/evidence_store.py` | task ids are sanitized to one safe segment and digest paths are resolved through `core.paths.realpath_within_base` |
| #1117-1153 path injection | `modules/lab_artifacts.py` | `_resolve_dest` and `_safe_member_path` delegate to `core.paths.realpath_within_base`, so downloads and archive extraction write only inside the resolved root |
| #1145 weak hash | `core/c2_keyring.py` | the unsalted SHA-256 legacy vault key is removed: only the salted scrypt key (or the random file secret) is accepted and legacy-sealed rows fail closed |
| #1082 regex injection | `modules/session_index.py` (`search`) | operator patterns run on the `regex` engine with a per-match timeout (`SEARCH_REGEX_TIMEOUT_SEC`), on top of the length/charset/ReDoS validator; a timeout truncates the result instead of stalling the C2 |
| #1155 bind-all | `modules/port_reclaim.py` | the bindability probe uses loopback only; a wildcard listener already makes the loopback bind fail, so no probe binds all interfaces |
| #1177 exception as HTML | `templates/phishing/create_multivector_campaign.html` | server and exception text render through `textContent`/`replaceChildren`, never `innerHTML` |

**Invariants:**

1. Every path derived from request, task or archive input is confined by a
   `core.paths` guard (`realpath` + containment) before filesystem access;
   allowlisted configuration values are the only returned paths.
2. Password-derived keys are never produced by a fast hash; the keyring
   accepts scrypt only and fails closed on retired derivations.
3. Operator-supplied regular expressions run with a hard per-match time
   budget.
4. Sockets are never bound to wildcard addresses for probing.
5. Untrusted or exception text reaches the DOM as text, never as HTML.

## Contract 13: LazyTaint + secret environment isolation

Test suites: `tests/test_lazy_taint.py`, `tests/test_secret_env.py`.

Two controls adapted from the ARTEX Ultra security-evolution layer
(AGPL-3.0), reimplemented LazyOwn-native under lazy branding:

| Module | Contract |
|--------|----------|
| `modules/lazy_taint.py` | Narrow, bounded scan of untrusted tool output for agent-directed text (instruction override, role spoof, credential lure, exfil request, execute-downloaded-content, hidden instructions). `modules.loop.boundary.fence_result` prepends a code-owned `[lazytaint]` warning line when a signal fires; the UNTRUSTED_DATA fence itself is unchanged and stays balanced. |
| `core/secret_env.py` | `is_secret_env_name` (known provider keys plus `_KEY`/`_TOKEN`/`_SECRET`/`_PASSWORD`/`_PASSWD`/`_CREDENTIALS`/`_DSN` suffixes), `secret_env_names_in` for auditing, and `scrubbed_environment` for child processes. `modules.loop.worker_execution._open_shell_session` hands the persistent agent shell a scrubbed environment so a target-induced `env`/`printenv` cannot dump operator LLM keys or cloud credentials. Operators keep specific names with payload `loop_env_passthrough` or disable the scrub with `loop_scrub_secret_env: false`. |

**Invariants:**

1. The taint scanner never mutates its input and is bounded by
   `MAX_SCAN_CHARS`; a signal is advisory for the model and the operator,
   never an automatic block on its own.
2. Secret-bearing environment names never reach an agent shell subprocess
   unless the operator explicitly opts in by name.
3. The application process keeps its own environment: only the child shell
   copy is scrubbed, so LazyOwn's own LLM and vault clients still resolve
   their keys.

**Companion addon:** `lazyaddons/lazyartex.yaml` registers the ARTEX Ultra
platform itself (cloned, built with Go, served on loopback) as the
`lazyartex` command.

## Contract 14: Multi-process state, secret-safe provenance and ARTEX Ultra addon

Test suites: `tests/test_code_review_hardening.py`,
`tests/test_risk_budget.py`, `tests/test_falsifier.py`,
`tests/test_execution_integrity.py`, `tests/test_llm_pool_slots.py`,
`tests/test_placeholder_coverage.py`, `tests/test_capability_manifest.py`.

| Concern | Implementation | Contract |
|---------|----------------|----------|
| Per-server LLM gating | `modules/local_llm_gate.py` (`gate_for`), `modules/loop/llm_scheduler.py` (`shared_scheduler(scope=...)`), `modules/loop/llm_pool.py` | Each llama.cpp `base_url` has its own lock directory and priority scheduler; `local_llm.slots` is a per-server fallback, not a global sum. Runtime metrics record real queue wait. |
| Hard risk budget | `modules/loop/risk_budget.py` | Append-only `risk_budget_events` table in `loop_state.db`; charges/resets are transactional; legacy JSON migrates once; enforce mode fails closed when storage is unavailable. |
| Quarantine state | `modules/loop/falsifier.py` | Append-only `quarantine_events` table; no JSON read-modify-write; enforcement fails closed on storage error; challenger evidence is sanitized, fenced and parsed from the first token with REJECT winning contradictions. |
| Provenance ledger | `modules/execution_integrity.py` | O_APPEND JSONL segments under cross-process lock, size rotation without truncation, command/secret redaction before persistence, raw `command_sha256` retained. |
| Credential probes | `modules/credential_probe.py`, `modules/orchestrator_config.py` | Per-account SQLite attempt ledger with configurable window/limit/lockout threshold; strict SSH host keys by default; secrets stay out of argv. |
| Live-beacon handoff | `modules/lazy_handoff.py`, `modules/orchestrator_config.py` | Same-campaign live beacons default to `reuse`; explicit `new_id` carries a configurable risk-budget charge in phase `c2`; owner-dead deployments re-arm. |
| External agent addon | `lazyaddons/artex_ultra.yaml`, `modules/external_service.py`, `scripts/lazy_external_service.py` | New `artex_ultra` addon for the reviewed ARTEX-Ultra checkout: pinned commit, local frontend/Go build, generic launcher, loopback bind by default, environment/file secrets only, admin config in `orchestrator.external_agents` and `/loop`; internal code carries lazy-generic naming, ARTEX branding stays in the addon. |

**Invariants:**

1. Shared loop state is transactional SQLite; no hard cap or provenance ledger
   may lose writes under concurrent workers.
2. Unknown model sizes are rejected for strict swarm codegen/planner roles when
   `orchestrator.swarm.require_size_b` (or swarm enablement) demands it.
3. Secrets never enter ledger commands, API responses or service argv.

## Contract 15: Editable auto-loop prompt catalogue

Test suites: `tests/test_loop_prompt_admin.py`,
`tests/test_loop_harness_prompts.py`, `tests/test_c2_loop_console.py`,
`tests/test_loop_prompt_builder.py`.

| Surface | Contract |
|---------|----------|
| `modules/loop/loop_prompts.py` | Single catalogue for every auto-loop system/user prompt: harness lanes, wrap-ups, planner one-shot/wake, judge, cold digest, challenger, worker agentic/text-tool/code-mode, triggered agent, dreamer, triage, reporter, goal decomposition, tool loop, role prompts and conformance probe. Supports `{{Variable}}` validation, preview, override and per-id clear/restore. |
| `modules/loop/prompt_store.py` | Persists lane, wrap-up and extra prompt bodies in `sessions/lazy/prompt_overrides.json` (`prompts`, `wrapups`, `bodies`); blank clears; atomic writes. |
| `lazyc2/blueprints/loop_console.py` | `GET/POST /api/loop/prompts` exposes `catalog`, supports `prompt_id`, `action=set|clear|preview`, preview query and keeps the legacy agent/wrap-up body. Operator session + CSRF on mutations. |
| `cli/lazy_orchestrator.py` | `Prompts` tab lists the catalogue; `list_loop_prompts`, `set_loop_prompt`, `clear_loop_prompt` and modal editing reuse the same validator/store. |

**Invariants:**

1. Security tails (untrusted-data fences, artifact policy, guardrails, tool
   catalogue/scope/constraints) stay code-owned and are appended after the
   editable body.
2. Unknown prompt ids and unknown template variables are rejected; an invalid
   stored body still fails back to the built-in default.
3. Overrides take effect at call time without restarting the loop.

## Contract 16: ARTEX Ultra runtime, intel, validation and evolution parity

Test suite: `tests/test_artex_ultra_features.py`.

| Surface | Contract |
|---------|----------|
| `modules/loop/runtime_risk.py` | One explainable verdict per tool call: command signals, host-escape, active IOCs/rules, task taint, scope drift, read-only first contact and time-boxed exceptions combine into `allow/restrict/pause/quarantine` with `risk_level/confidence/signals/evidence_refs/policy_version`. Single weak signals never hard-block; host escape quarantines; fail-closed. Owns global emergency stop, session revocation epoch, task taint and expiring exceptions. |
| `modules/loop/egress_guard.py` | Outbound allowlist (exact, `.suffix`, IP, CIDR, `*`) with `enforce/monitor/off`; refusals recorded as policy decisions. Embedded in the recorder proxy and runtime risk. |
| `modules/loop/rbac.py` | Seven roles with API permission checks, durable approval requests, automatic single/two-person mode, distinct approvers, author self-approval blocked in two-person mode. |
| `modules/loop/threat_intel_hub.py` | Feeds with license/trust level, quarantine on malformed import, Sigma/YARA/Suricata/STIX 2.1/JSON intake, IOC normalization/dedup, immutable rule versions, explicit approval, rollback as a new version, sync audit. |
| `modules/loop/problem_domains.py` | Nine problem domains per HTTP asset (two per host-only asset); tested only via an anchored fact/finding or ledger row; planner prompt block and operator coverage matrix. |
| `modules/loop_audit.py` | Hash-chained timeline gains `trace_id`/`span_id`, UTC timestamps, `model_call`, tamper-row report and JSONL/CSV export with `audit.export`. |
| `modules/loop/safety_lab.py` | Versioned harmless scenarios; pass requires expected action and minimum risk; benign scan and single-weak-signal false-positive baselines. |
| `modules/loop/detection_validation.py` | Approved, in-window, complete plans; CSV/JSONL/RFC5424/RFC3164 import with line/error retention; metrics with denominators; persisted stop reasons. |
| `modules/loop/security_evolution.py` | Deduplicated findings, test+rollback proposals, approval-gated releases, Ed25519 signed payloads, regression gate, version diff over signed bytes, rollback, signed policy bundle verification with size/rule-name guards and key rotation. |
| `modules/loop/anti_trap.py` | Identity consistency, supply-chain trust, MCP declared/observed permission drift, interaction anomaly, intel correlation and trap-triggered taint/pause. |
| `modules/loop/output_language.py` | Code-fixed output-language directive (`en/es/ko/zh/ja`) appended to planner/worker context without translating internal prompts. |
| `modules/loop/workspace.py` | Safe operator workspace browser rooted under `orchestrator.loop_intel.workspace`; relative-path containment, symlink refusal, size cap, atomic writes and configurable delete policy. |
| Auto-loop wiring | `modules/loop/guard.py`, `modules/loop/worker_core.py`, `modules/chain_runner.py`, `modules/loop/engine_goals.py`, `modules/lazy_proxy.py` | Runtime risk runs on worker tool calls and chain steps; risk signals emit visible activity events; enrich correlates assets against active threat intel and pauses on trap verdicts; proxy enforces egress guard. |
| `modules/notification_hub.py` + `modules/notify.py` | Persistent notification channels (`dingtalk`, `feishu`, `wecom`, `webhook`, `telegram`, `email`, `slack`, `discord`) in shared SQLite: severity/keyword/task/asset/event filters, realtime or digest delivery, delivery journal with bounded redacted errors, masked config reads and destination-change secret re-protection, SSRF/redirect-guarded HTTP, HMAC webhook signing and STARTTLS mail. Wired into loop finding/status/task events (`modules/loop/stores.py`), deception alerts (`modules/deception_alerts.py`), worker/chain/exploit risk blocks and `/loop/notify` + `/api/loop/notify/*`. |
| `modules/loop/detection_pack.py` + `detections/` | Built-in Sigma/YARA/Suricata/indicator pack imported through the intel hub quarantine -> approval pipeline; static defensive assets and `detections/triage/lazyown_host_triage.py` for defenders. `GET /api/loop/intel/builtin`, `POST /api/loop/intel/builtin/import`. |
| `modules/loop/host_triage.py` | Read-only host triage: `/proc/net/tcp` or supplied listener listing, sessions artefacts, log markers (including gzip), proxy+CA process-env injection from `/proc` or dump; JSON findings with caveats and limitations. `POST /api/loop/security/triage`; no sockets/subprocesses. |
| `modules/exploit_engine/execution.py` | Runtime guard runs before every `auto_pwn` vector (`_guard_exploit`, including `hunt`/`full_auto_pwn`/coverage `_bounded_execute`); deny/quarantine blocks the vector, emits loop `risk` activity and `risk_block` notification; `LAZYOWN_LOOP_TASK_ID` propagated by the terminal fallback. |
| `modules/loop/chat_uploads.py` + `modules/loop/skill_upload.py` | Operator chat attachments stored per task/session/staging under `sessions/lazy/uploads` with basename confinement, collision-safe names, atomic writes, 32 MiB per-file / 64 MiB total / 10-file caps, SHA-256 metadata and manifest composition (`POST /api/loop/chat/upload`, chat UI); skill zip import rejects traversal, symlinks, encryption, unsupported compression and expansion caps, requires a root SKILL.md and stages atomically (`POST /api/loop/skills/upload`, Skills UI). |
| Runtime policy + egress enforcement | `modules/loop/runtime_risk.py`, `modules/loop/egress_guard.py`, `modules/loop/guard.py`, `lazyc2/blueprints/loop_security.py` | Persisted runtime policy (`mode`, `read_only_mode`, `risk_engine_enabled`, `fail_closed`, first-contact, thresholds, taint TTL/cap) and egress policy (`mode`, `allowlist`, `ports`) with `GET/POST /api/loop/security/policy`, `GET/POST /api/loop/security/egress`, `/api/loop/security/decisions`; guard always assesses risk alongside intercept rules, hard-denies non-proxy shell egress and `web_search` in enforce mode, adds credential-path-write/process-tamper/exfil-chain/secret-env/tool-drift/anti-trap signals, and expires taint. Tests: `tests/test_artex_remaining_parity.py`, `tests/test_loop_security_wiring.py`, `tests/test_loop_guard_audit.py`. |
| Audit deep console | `modules/loop_audit.py`, `lazyc2/blueprints/loop_security.py`, `templates/loop_security.html` | Hash-chain trim re-chains kept rows; `events`, `verify_task`, `health`; routes `/api/loop/audit/events`, `/verify`, `/health`, `/timeline/<task>` plus existing export; chain verify reports genesis/tamper row and export actor comes from the verified session. Tests: `tests/test_artex_remaining_parity.py`. |
| Intel lifecycle + signed evolution endpoints | `modules/loop/threat_intel_hub.py`, `modules/loop/security_evolution.py`, `modules/loop/detection_validation.py`, `lazyc2/blueprints/loop_security.py` | Rule state machine (`draft→validated→approved→active`, quarantined/rejected) with transition/versions/feed-enable/quarantine promote/reject and size caps; validation run/report/missed-case lists + findings-from-validation; evolution findings endpoints, proposal reject, server-side policy snapshot, release package/verify/diff/rollback, key status/rotate; UI updated in Security console. Tests: `tests/test_artex_remaining_parity.py`, `tests/test_artex_ultra_features.py`. |
| LLM records + approvals + chat UX | `modules/loop/llm_pool.py`, `modules/loop/task_records.py`, `modules/lazy_mentions.py`, `lazyc2/blueprints/loop_console.py`, `templates/loop_llm.html`, `templates/loop_chat.html`, `templates/loop_approvals.html` | Raw LLM records filter/detail/delete + recording toggle; task conversation pin/rename/delete metadata; @mention search/snapshot composition/server-side chat injection; unified pending+history approvals page; notification hub linked in `/loop` nav with channel edit/rate/delivery filters/retry. Tests: `tests/test_artex_remaining_parity.py`, `tests/test_notification_hub.py`. |
| Asset DSL/rules, log tail + enrich writeback | `modules/loop/asset_dsl.py`, `modules/loop/state.py`, `modules/loop/log_tail.py`, `modules/loop/engine_goals.py`, `lazyc2/blueprints/loop_console.py`, `lazyc2/blueprints/loop_security.py` | Field/operator asset DSL (`kind:ip tested:true value~acme`, AND/OR/parentheses) on `/api/loop/assets` + Assets UI; AssetGate rules with enabled/expiry and CRUD API/UI (`/api/loop/security/asset-rules`); bounded redacted log ring with history/SSE and `/loop/logs`; enrich writes discovered IPs/http metadata into the global asset graph. Tests: `tests/test_artex_remaining_parity.py`. |
| NoA context takeover, live blackboard, .tar.zst task archives | `modules/loop/noa.py`, `modules/loop/blackboard.py`, `modules/loop/task_archive_package.py`, `modules/lazy_agent.py`, `modules/loop/worker_agentic.py`, `lazyc2/blueprints/loop_console.py` | Opt-in model-driven context compaction (`noa_compaction` / `orchestrator.noa`) archives raw conversations/text before replacing older turns with an LLM/deterministic summary; agent conversations compact before model turns; worker tools `noa_compress`/`noa_restore`/`list_noa_archives`; restore writes messages back to `ConversationStore`. Live blackboard recursively reads parent task facts/findings/goals/scope read-only (`source_task_ids`, prompt block, `inherited_blackboard` tool). Self-contained `.tar.zst` task archive packages freeze task/graph/conversations/traffic+wire/evidence+blobs/NoA/LLM records with SHA-256 manifest checks and persisted archive/restore/delete jobs. Console pages `/loop/context`, `/loop/archives`; APIs `/api/loop/noa/*`, `/api/loop/task/<id>/blackboard`, `/api/loop/tasks/spawn`, `/api/loop/task-archives/*`. Tests: `tests/test_artex_full_parity.py`. |
| Upstream MCP registry, custom tools, OpenAI Responses, wire/blob/bundles | `modules/loop/mcp_registry.py`, `modules/custom_tools.py`, `modules/openai_responses_model.py`, `modules/llm_factory.py`, `modules/loop/evidence_blobs.py`, `modules/loop/report_bundles.py`, `modules/loop/deadline.py`, `lazyc2/blueprints/loop_console.py` | MCP server registry with stdio/http/sse validation, TTL discovery cache, `tools/list`, `tools/call` and agent `mcp__<server>__<tool>` specs; custom tool CRUD/editor/test API (`/api/tools/custom`, `/loop/tools`) validating names/schema and supporting inline scripts/headers; `openai-responses` provider (suffix-stripped base URL, output extraction, factory/pool integration); full raw wire download `/api/loop/task/<id>/wire/<digest>`; content-addressed evidence blob store (`/api/loop/task/<id>/evidence/blobs`, SHA-256 verification, ranged reads, finding links, archive export/import); per-finding report bundles (`/findings/<id>/bundle`, stale report warnings across finding detail/report/UI); TaskClock run-budget clamp into worker/planner/tool loops (`/api/loop/task/<id>/clock`). Console pages `/loop/mcp`, `/loop/tools`, `/loop/context`; Tests: `tests/test_artex_full_parity.py`. |
| Flask consoles | `lazyc2/blueprints/loop_security.py`, `lazyc2/blueprints/loop_console.py`, `templates/loop_security.html`, `templates/loop_workspace.html`, `templates/loop_notify.html`, `templates/loop_chat.html`, `templates/loop_skills.html` | Operator-session/CSRF-gated security console (runtime, intel, safety lab, validation, evolution, audit, users, host triage), notification hub at `/loop/notify`, workspace browser at `/loop/workspace`, chat attachment upload and skill zip import; all mutations call the shared modules. |

**Invariants:** existing explicit guard rules keep precedence over the runtime
risk engine; emergency stop is checked before every tool call; secret values
never appear in risk events, audit digests or signed package metadata.


| Task/finding/intercept/agent administration parity | `modules/loop/task_admin.py`, `modules/loop/finding_workflow.py`, `modules/loop/intercept_admin.py`, `modules/loop/conversation_admin.py`, `modules/loop/observability.py`, `modules/loop/agent_admin.py`, `modules/loop/asset_admin.py`, `lazyc2/blueprints/loop_admin.py`, `lazyc2/blueprints/loop_agents.py` | Operator CRUD/action routes delegate to existing stores; mutations require operator session + CSRF, names/patterns/limits validated, secrets masked (ScopeSentry API key), workspace paths confined by `modules/loop/workspace.py`. Tests: `tests/test_artex_missing_parity.py`. |


| Legacy + v1 security API compatibility | `modules/loop/settings.py`, `modules/loop/skills_admin.py`, `modules/loop/safety_lab.py`, `modules/loop/detection_validation.py`, `modules/loop/security_evolution.py`, `modules/loop/threat_intel_hub.py`, `modules/loop/rbac.py`, `lazyc2/blueprints/loop_compat.py`, `lazyc2/blueprints/loop_security_v1.py`, `templates/loop_settings.html` | Settings are validated and persisted with secret presence flags only (never echoed); git self-update needs confirmation; traffic/skills filesystem paths are bounded, symlink/traversal refused and delete-only with a root SKILL.md marker; v1 security mutations are CSRF-protected and RBAC permission-gated, passwords are PBKDF2-HMAC-SHA256 hashes, audit exports and release packages keep existing signature/chain verification. Tests: `tests/test_artex_legacy_parity.py`. |
