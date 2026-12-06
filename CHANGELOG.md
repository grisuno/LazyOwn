# Changelog

### Features

  * feat(gym): e2e Metasploitable green path — NFS/DNS vectors, legacy TLS/HTTP beacon bootstrap, target-scoped handoff ids (0.5.4)

### Bug Fixes

  * fix(gym): bind CTF evidence per vector, fail closed without a checker, bsb HTTP transport, target-aware OS routing, WinBox entrypoint probe
  * fix(handoff): Linux beacon config carries the per-target client id; C2 health probe retries startup races
  * fix(gym): AD RID lookupsid fallback, DNS recursion probe-only, SMB machine listing and VNC/trace/NFS/SMTP checkers

### Features

  * feat(gym): winbox VM and external AD lab get viz.js nodes (933dbf26) by grisun0
  * feat(world3d): port surface filters, icons and vector panels into the explorer (f6913831) by grisun0
  * feat(bloodhound): golden paths + roast vectors, upload lands in the 3D explorer (8347ff7e) by grisun0
  * feat(world3d): fuse bloodhound intel into C2 views + fix auto_pwn verdicts and platform ranking (582c2c33) by grisun0
  * feat(bof): register the probofs BOF suite (lazyaddon + catalog) (c31607be) by grisun0
  * feat(os): live TTL OS probe for auto_pwn; profiling keeps the os_hint (a19d107d) by grisun0
  * feat(c2,auto_pwn): credential fallback auth + multi-target auto_pwn (97442111) by grisun0
  * feat(bof): desktop capture + view-only RFB VNC pair (T1113/T1021.005) (7e155e3d) by grisun0
  * feat(c2): add DoH beacon, DGA, HTTP profile, cloud exfil (c3a18656) by grisun0
  * feat(ci): bandit baseline ratchet, mutation sandbox and freeze modules metric (a7e37e56) by grisun0
  * feat(cli): wire engagement_state snapshot and make elo parsing fail-soft (9b0739e7) by grisun0
  * feat(c2): per-operator tokens and one-time SSE tickets in the token gate (0e546a76) by grisun0
  * feat(auto-pwn): honest bounded coverage run + beacon C2 preflight (25ad964f) by grisun0
  * feat(loop): token-efficient autonomous-loop audit fixes + scan-banner guard (1d6814d5) by grisun0
  * feat(clean): audited three-tier sessions reclaim with dry-run default (47cf27b2) by grisun0
  * feat(loop): round watchdog abandons stuck workers instead of freezing (0e5b6541) by grisun0
  * feat(mcp): wire the generated CLI tool layer into the MCP server (30d9894f) by grisun0
  * feat(llm): rescue and modernize the lazyllmchat assistant (77c304cb) by grisun0
  * feat(llm): add OpenCode Zen backend to the canonical factory (8f89f937) by grisun0
  * feat(loop): wire coverage mode into the autonomous loop (auto_pwn_cover_all) (cea5655e) by grisun0
  * feat(loop): traceability feeds the process — repeatedly gate-blocked verbs become vetoes (611905ea) by grisun0
  * feat(loop): step 5 — autonomous loops absorb prior-campaign lessons into RL/MoE (249d78e5) by grisun0
  * feat(loop): step 2 — daemon RL reward grants the shell tier via the canonical detector (9f563f7d) by grisun0
  * feat(loop): step 1 — one shell detector, RL shell reward, resumable hashed sessions (813aa0d3) by grisun0
  * feat(loop): share ParquetSelector so auto_loop replays past-success history (129256ee) by grisun0
  * feat(loop): share BridgeSelector so auto_loop reaches the MITRE command catalogue (e7a4b0f0) by grisun0
  * feat(loop,chain): deterministic auditable harness — ledger, evidence, attribution, sidequest (c68ddee3) by grisun0
  * feat(loop,chain): port vetted sapper-v2 ideas into auto_loop/apt_chain (160b2234) by grisun0
  * feat(selection): reach curated lazyscript recipes from the loop (04fbfd8d) by grisun0
  * feat(selection): compile phase techniques into one paced apt_chain (99d307b0) by grisun0
  * feat(orchestrator): first-class pacing tab with sleeper windows (db7771e4) by grisun0
  * feat(loop): make chaining verbs reachable to the planner across phases (00b0730e) by grisun0
  * feat(loop): increment 4 - playbook, adversary and atomic capability selectors (5e504937) by grisun0
  * feat(chain): defense-aware inter-step pacing via shared EdrPacer (9953f2b8) by grisun0
  * feat(daemon): ChainSelector wires the autonomous loop to the vetted chain library (af5e006b) by grisun0
  * feat(loop,chain): live per-step chain state fan-out + operator terminal hints (db7bbb01) by grisun0
  * feat: wire lazycreds and lazyoob into the verb catalog (bda9aa36) by grisun0
  * feat: lazycreds KB, lazyoob canary, AD docker gym, web playbook (2528f22a) by grisun0
  * feat: winbox gym start self-heals and streams every stage (9b9d9b72) by grisun0
  * feat: intel graph svg report appendix, hint fingerprint dedup, lab-only default scope guard, lazykerninc addon for cve-2026-40369 (312dbdd1) by grisun0
  * feat: lazykerninc addon + apt_winbox_kerninc chain for cve-2026-40369 (f3667806) by grisun0
  * feat: intel graph svg report appendix, hint fingerprint dedup, lab-only default scope guard (20a7f710) by grisun0
  * feat(audit): wave 2 - rotative session secrets, sleep obfuscation, configurable persistence, utls JA3 (45ea144b) by grisun0

### Bug Fixes

  * fix(beacon addon): restore upstream sync now that knob fixes are pushed (fcd68b95) by grisun0
  * fix(beacon addon): drop git restore/pull during local testing (5423c7ae) by grisun0
  * fix(stub-render): WinHttp link and LZ_ALLOW_VM-aware template sync (e1ea2f86) by grisun0
  * fix(blacksandbeacon): stage URLs bind c2_bind_address - lhost points at a NIC the target never routes to (372082e7) by grisun0
  * fix(beacon-delivery): bind-aware stage URLs, BYOVD addon, handoff liveness (ed1310ab) by grisun0
  * fix(handoff): winrm delivery survives cmd quirks, loader argv and lab VM guards (20e5bfcb) by grisun0
  * fix(profiling): an emptied world-model host no longer hides scan services (b62497e5) by grisun0
  * fix(c2): keep the surface.html view for /upload_zip uploads (cf071930) by grisun0
  * fix(delivery): PS5.1-safe stage one-liners and WinRM beacon handoff (1e8ad00b) by grisun0
  * fix(crypto): share at-rest state across user and root processes (dc5b688e) by grisun0
  * fix(onboarding): never hijack queued -c runs with the first-run wizard (e8922bcb) by grisun0
  * fix(bof): preserve TLS pinning in compat builds (0b3f596d) by grisun0
  * fix(chains): winbox desktop chain boots and resolves the lab VM (0b50a6a4) by grisun0
  * fix(ci): ci_docker.sh build log to a runner-agnostic temp path (a9828208) by grisun0
  * fix(c2): fail-closed hardening on the audit criticals and highs (3658ac9d) by grisun0
  * fix(ci): docker-parity green loop — sandbox image runs every gate (10e48a7d) by grisun0
  * fix(gates): mypy 6->0, bandit ratchet 3->0, self-sufficient TLS test (dfa61830) by grisun0
  * fix(deception): review hardening - TLS contexts, product-identity claims, flood-proof alerts (80161c58) by grisun0
  * fix(llm): fail-closed playbook shape gate in save_playbook (3e019127) by grisun0
  * fix(secrets): fail closed when secret sealing is unavailable (3bc95b72) by grisun0
  * fix(paths): O_RDWR for '+' modes and deprecate safe_join_under alias (28c3b23a) by grisun0
  * fix(loop): shlex-join repaired commands and retarget user@host tokens (2233b425) by grisun0
  * fix(test): measure heartbeat spacing instead of total run time (3c198b25) by grisun0
  * fix(test): make engine wake test event-driven (513fa317) by grisun0
  * fix(loop): serialize event-store writes to stop concurrent lock errors (5c931521) by grisun0
  * fix(c2): accept operator session on root dashboard (f8f24069) by grisun0
  * fix(ci): example payload carries every operator param, sleep-jitter test isolates the pacer (08f8482b) by grisun0
  * fix(ci): clean-checkout parity — atomic parquet fallback, shipped creds KB, example payload parity, hermetic tests (25aa1b9e) by grisun0
  * fix(ci): full suite green — core lock excludes ml extra, pre-commit mypy 2.4.1, stale-path tests repaired (56364885) by grisun0
  * fix(tests): make the pre-existing red suites green on dev (5f859e5f) by grisun0
  * fix(crypto): remove predictable lazyown:<operator> at-rest key derivation (d0b5d0c1) by grisun0
  * fix(deps): rebuild dependency manifest and locks from pyproject (e52714c5) by grisun0
  * fix(loop): keep a lone initial-access goal pending so the kill chain continues (666431c7) by grisun0
  * fix(loop): credit the initial-access goal from a confirmed foothold (198b24fb) by grisun0
  * fix(exploit): bound credential-reuse retry and skip it once shelled (016ddc85) by grisun0
  * fix(loop): register autopwn_fallback as a valid abort cause (98260627) by grisun0
  * fix(security): remove predictable /tmp artifact paths (CWE-377) (12430e19) by grisun0
  * fix(config): serialize payload.json writers with an advisory file lock (a7c38b96) by grisun0
  * fix(config): seed shell params from payload.json, not drifted literals (2c0136ea) by grisun0
  * fix(cli): register ExploitDB commands and drop duplicated methods (50aca01d) by grisun0
  * fix(llm): capture shell output via contextlib, not manual sys.stdout swap (00001863) by grisun0
  * fix(security): drop dead autoescape-off Jinja2 env; correct secret-key docs (54dec97d) by grisun0
  * fix(tests): stop test_llm_budget shadowing stdlib http via sys.path (65168021) by grisun0
  * fix(security): sanitize BOF object path (CodeQL #1013) (656499bc) by grisun0
  * fix(llm): replace the retired Groq llama-3.3-70b-versatile default (4bde4a1b) by grisun0
  * fix(loop): auto_pwn is the goal-independent foothold fallback, not phrase-gated (5604b43a) by grisun0
  * fix(reward): daemon shares the one detection oracle singleton (9a846dc0) by grisun0
  * fix(reward): daemon shares the one RL trainer singleton + honest TD state (fba8655d) by grisun0
  * fix(loop): bound each vector in coverage mode so one hang never stalls traversal (477cd8d0) by grisun0
  * fix(loop): restore all-Metasploitable-paths coverage — curated vectors + coverage mode (3b16378a) by grisun0
  * fix(security): harden operator channels and payload schema contracts (f6b9f808) by grisun0
  * fix(loop): single-call get_dispatcher + unstick two stale daemon tests (e058bd58) by grisun0
  * fix(loop): make --target authoritative over payload rhost and scope (a05221cd) by grisun0
  * fix(addons): render {api_key} token and stop injecting a placeholder GROQ key (0863e3dd) by grisun0
  * fix(alias): drop unrendered {api_key} export from report alias (6c297672) by grisun0
  * fix(status): never surface placeholder credentials as a finding (9ced65ff) by grisun0
  * fix(loop): early OS detection via the LazyOwn ping verb, not raw OS ping (bd056eac) by grisun0
  * fix(exploit): stop fabricated "SHELL OBTAINED" from benign output (a45e052c) by grisun0
  * fix(selection): rename modules/selectors -> modules/selection (stdlib shadow) (280800e1) by grisun0
  * fix(loop): reject model prose as commands and stop file-name scope false-positives (1528723d) by grisun0
  * fix(chain-match): include lab/gym chains by default so selection actually fires (bc23d60d) by grisun0
  * fix(loop): wire ChainSelector into LazyLoopEngine, not just the daemon (e1be60c0) by grisun0
  * fix: gym chain auto-launch for every scenario with an ip and chain (b4aa48e3) by grisun0
  * fix(c2): decrypt polled commands, configurable stealth, private root staging (9fdb5231) by grisun0
  * fix(c2): decrypt polled commands, configurable stealth, private root staging (fd0071e3) by grisun0
  * fix(implant): bump x/crypto, compress, sys to patched versions (1cf6e7ad) by grisun0
  * fix(implant): bump x/crypto, compress, sys to patched versions (b976b402) by grisun0

### Code Refactoring

  * refactor(core): invert upward process/schema/scope dependencies (68f5d877) by grisun0
  * refactor(utils): drop advisory/llm-pipeline re-exports from the barrel (72a90889) by grisun0
  * refactor(cli): merge *_migrated command modules into canonical phase files (328fef21) by grisun0
  * refactor(security): one shared lenient client-id sanitiser (4e6ef6d6) by grisun0
  * refactor(loop): extract operator control precheck into a single-responsibility contract (7ca7f71f) by grisun0
  * refactor(loop): extract objective bootstrap into a single-responsibility contract (096d4ddc) by grisun0
  * refactor(loop): extract target-OS ground truth into a single-responsibility contract (be44344a) by grisun0
  * refactor(loop): extract daemon RL reward into a single-responsibility contract (5bc06d19) by grisun0
  * refactor(loop): remove subsumed daemon selectors, restore AUTO_CHAIN_SELECTOR knob (5f2c8e5b) by grisun0
  * refactor(loop,chain): pay down auto_loop/apt_chain debt without behavior loss (dc56dadf) by grisun0
  * refactor(loop): increment 6 - daemon consults the one shared brain (2ed55e19) by grisun0
  * refactor(loop): increments 2+5 - migrate cred-spray, orchestrator-administer selectors (43d805c3) by grisun0
  * refactor(loop): increment 3 - route the planner through the shared cascade (80d61562) by grisun0
  * refactor(loop): increment 1 - shared selector brain for the unified loop (382f2112) by grisun0

### Documentation

  * docs(contracts): anti-analysis knobs single home; Windows two-stage WinHttp notes (dc8c5a4d) by grisun0
  * docs: close go deeper gaps from last 33 commits (7d4e86ee) by grisun0
  * docs: refresh counts, catalog drift and size budget (5cd02d6d) by grisun0
  * docs: regenerate utils reference (resolve_alias, lazyown_set_config) (854bb595) by grisun0
  * docs(cli): correct stale "pending" docstrings on active command sets (2b710ccc) by grisun0
  * docs: fix MCP tool-count inconsistency and drop 'undetectable' claim (1c92bec8) by grisun0
  * docs(ai): record the single-singleton RL/oracle contract and honest-TD state (05568daa) by grisun0
  * docs(loop): document the pacing tab, multi-phase verbs and new selectors (aecb8931) by grisun0
  * docs: lab gym toolkit guide (4438b975) by grisun0
  * docs: claude md test file count 312 to 314 (fefd7e65) by grisun0

### Style Changes

  * style: ruff check/format clean across the repo (44ef6bed) by grisun0

### Chores

  * some new addons, exploits, apt_chains, playbooks, edr, and much more (9f8577b0) by grisun0
  * some new addons, exploits, apt_chains, playbooks, edr, and much more (ea92d5d3) by grisun0
  * some new gyms Active directory, improvements in knobs in loader/beacon LazyOwn (c04be752) by grisun0
  * Merge remote-tracking branch 'origin/main' into dev (7ce3e55a) by grisun0
  * some new gyms Active directory, improvements in knobs in loader/beacon LazyOwn (832ef9bc) by grisun0
  * some new gyms Active directory, improvements in knobs in loader/beacon LazyOwn (f89f5b03) by grisun0
  * Update README.md (4de35345) by Grisuno
  * Merge pull request #362 from grisuno/dependabot/github_actions/actions/upload-pages-artifact-5 (56627249) by Grisuno
  * Merge pull request #363 from grisuno/dependabot/github_actions/github/codeql-action-4 (6900ee6d) by Grisuno
  * Merge pull request #364 from grisuno/dependabot/github_actions/actions/setup-python-7 (99f5a621) by Grisuno
  * Merge pull request #365 from grisuno/dependabot/github_actions/docker/build-push-action-7 (62e4773f) by Grisuno
  * Merge pull request #366 from grisuno/dependabot/github_actions/codacy/codacy-analysis-cli-action-4.4.7 (f1675488) by Grisuno
  * Merge pull request #367 from grisuno/dependabot/pip/minor-and-patch-38806a1809 (e87938d3) by Grisuno
  * chore(deps): Bump the minor-and-patch group with 19 updates (6d3ec009) by dependabot[bot]
  * chore(deps): Bump actions/setup-python from 5 to 7 (3c01e757) by dependabot[bot]
  * a brand new GUI C2 and hardening and bug fixing (a72a365f) by grisun0
  * a brand new GUI C2 and hardening and bug fixing (39ccca8c) by grisun0
  * chore(deps): Bump codacy/codacy-analysis-cli-action from 1.1.0 to 4.4.7 (460bbc97) by dependabot[bot]
  * chore(deps): Bump docker/build-push-action from 6 to 7 (44446395) by dependabot[bot]
  * chore(deps): Bump github/codeql-action from 3 to 4 (c67657bc) by dependabot[bot]
  * chore(deps): Bump actions/upload-pages-artifact from 3 to 5 (dbe1b76e) by dependabot[bot]
  * a brand new gui to teamserver (e9a8e576) by grisun0
  * cacti http2shell, hyperloader, bof windows path, and schemas improvements (ed5fffcc) by grisun0
  * compressloader and beacon 2 stages winbox apt chain (6af733a9) by grisun0
  * lazyaddon adding arguments, some do_ commands migratted to lazyaddons, and more hardening (c0e78eed) by grisun0
  * Merge branch 'dev' (b2d35d7b) by grisun0
  * Merge branch 'pp' (3aa6c67f) by grisun0
  * a new engengement state, a flag catalog, and some hardining tests (576e26a9) by grisun0
  * hardening, refactoring, bug fixing, etc (902ad245) by grisun0
  * hardening, refactoring, bug fixing, etc (f634e28a) by grisun0
  * Delete .hermes/plans directory (0ee6ae8d) by Grisuno
  * Update README.md (b0a505e8) by Grisuno
  * fucking gif (f4e54de9) by grisun0
  * chore: untrack demo gifs (af7f3439) by grisun0
  * merge deleting chromadb Merge branch 'dev' into pp (dd479289) by grisun0
  * deleting chromadb (9ac1da75) by grisun0
  * lazybox, session explorer, hardening, gym, etc (afdf1372) by grisun0
  * lazybox, session explorer, hardening, gym, etc (dbf5963d) by grisun0
  * Merge pull request #360 from grisuno/pp (2226cdeb) by Grisuno
  * Merge pull request #359 from grisuno/dev (73a776be) by Grisuno
  * Merge pull request #358 from grisuno/feature/security-codeql-batch2-deps (54effe68) by Grisuno
  * Merge pull request #357 from grisuno/pp (e5cde7ed) by Grisuno
  * Merge pull request #356 from grisuno/dev (a198f2fc) by Grisuno
  * Merge pull request #350 from grisuno/dependabot/github_actions/actions/upload-artifact-7 (2a6ca3fa) by Grisuno
  * Merge pull request #349 from grisuno/dependabot/github_actions/docker/login-action-4 (46798ae0) by Grisuno
  * Merge pull request #348 from grisuno/dependabot/github_actions/docker/metadata-action-6 (7376a064) by Grisuno
  * Merge pull request #347 from grisuno/dependabot/github_actions/docker/setup-qemu-action-4 (c63f2744) by Grisuno
  * Merge pull request #346 from grisuno/dependabot/github_actions/actions/checkout-7 (f1738ee2) by Grisuno
  * Merge pull request #355 from grisuno/feature/security-codeql-batch2-deps (d039f732) by Grisuno
  * ci: hash-pin requirements-dev.txt from the lock, fix ml export EOF newline (708a49b9) by grisun0
  * ci: align mypy job with installed types, drop dev tooling from runtime export (a0768858) by grisun0
  * chore: version parity 0.5.0 (pyproject/version.json/README), MCP count contract fixed (8f2a1ec1) by grisun0
  * chore: ignore timestamped working artefact dirs at repo root (79636894) by grisun0
  * ci: green gates — mypy clean (core+cli), pre-commit all green, agent contract clean (c8031965) by grisun0
  * security: close CodeQL batch (path/cmd injection, ReDoS, TLS floors, legacy SHA-256, clear-text creds) + regen lock (b0f076a0) by grisun0
  * Nuevo: modules/lazybox.py — contrato único que cruza gym × gamificación × inteligencia: - catalogue(): 8 escenarios docker (estado vivo de contenedor) + 19 retos (estado run activo, puntos, ELO) + scoreboard. - challenge_intel(id): world-model (hosts owned/exploited), snapshot kill-chain, shells activos, engagement phase + historial de intentos del reto desde el leaderboard. - scoreboard(): leaderboard del gym + ELO/karma/badges del operador (cli.engagement_hooks). - start/submit/stop: delegan a redteam_gym (una sola capa de agregación, cero scoring duplicado). Blueprint lazyc2/blueprints/lazybox.py: página /lazybox + API (/api/lazybox/catalogue|intel|scoreboard|challenge/start|submit|stop), CSRF + sesión operador. Template neon con 3 pestañas (Catálogo / Inteligencia / Scoreboard), tarjetas con start/submit/stop, panel de intel por reto, karma + badges + leaderboard. Enlace en el nav Ops de base.html. Descomposición: - lazyc2/blueprints/__init__.py gana register_blueprints(app) — casa única de registro compartida por monolito y factory; el bloque de 22 líneas del monolito quedó en una llamada. - gym_bp ya no sondea contenedores por su cuenta: delega el estado de escenarios a lazybox._scenario_rows. - redteam_gym gana leaderboard() público. (72ba6606) by grisun0
  * chore(deps): Bump actions/upload-artifact from 4 to 7 (ec63c5a9) by dependabot[bot]
  * chore(deps): Bump docker/login-action from 3 to 4 (d410dbc9) by dependabot[bot]
  * chore(deps): Bump docker/metadata-action from 5 to 6 (6cfe4f9b) by dependabot[bot]
  * chore(deps): Bump docker/setup-qemu-action from 3 to 4 (aebd454f) by dependabot[bot]
  * chore(deps): Bump actions/checkout from 4 to 7 (4bc6ade7) by dependabot[bot]
  * Reportes - gen_report generate ahora navega loops autónomos (35 runs, 564 comandos verificados contra tus sessions/ reales), beacons, auditoría, métricas de éxito/bloqueo/detección en HTML+MD+JSON (nuevo modules/report_engagement.py). Infraestructura - Dependencias: uv.lock autoritativo (400 paquetes, hash-pinned), requirements*.txt re-exportados desde el lock, scripts/regen_locks.sh reescrito con uv, gate uv lock --check en CI, Dependabot (pip weekly agrupado minor/patch, majors ignorados, actions, docker). - sync_doc_stats --check como hook obligatorio de pre-commit. - ChromaDB apagado por defecto (advisory crítico sin parche): knob orchestrator.chroma.enabled en payload/YAML; session_rag degrada a keyword-fallback, hive_mind a episodic. Por defecto nunca carga. - Advisories GHSA corregidos vía gh (ambos): affected < 0.2.154, patched 0.2.154 (SemVer limpio, alineado con NVD); agradecimiento a EQSTLab fuera de la descripción (sigue en Credits). CVEs offline (adiós scraping) - modules/cve_local.py: snapshot SQLite local (NVD API incremental por lastModStartDate + Exploit-DB CSV). CLI: cve_sync / cve_search <product> [version] --rhost. do_ss persiste el contexto servicio→CVE en el snapshot; re-consultas instantáneas sin red. MITRE v15 - modules/mitre_mapper.py + CLI mitre_coverage [--save]: 63 técnicas / 363 comandos mapeados a la matriz, intersectados con lo ejecutado en los audits → reporte de cobertura de adversario (html/md en sessions/reports/). Arquitectura (DRY/SOLID boy-scout) - MCP progressive disclosure: 3 meta-tools (lazyown_discover, lazyown_inspect_tool_schema, lazyown_execute_verb) → tools/list baja de 837 a 3 (~99% menos contexto en el cliente); todo el catálogo sigue ejecutable vía execute_verb con el mismo perm-gate + hooks. Opt-out: LAZYOWN_MCP_META=0. - Dedup core: core/logging.py retirado (0 consumidores, su test también); SafeRunner.run delega en core.hardening.safe_subprocess_run; contrato de los 3 runners documentado en core/README.md. - Doctrina circuit breaker: docs/llm_circuit_breaker_doctrine.md — el breaker formal ya existía en llm_pool.HealthRegistry (soft 3 fallos → 1m/5m/30m, hard en 401/402, TPD 4h); documentado el contrato de degradación a heurística por consumidor. (b3315838) by grisun0
  * Update requirements-light.txt (54a11b11) by Grisuno
  * afining test, improvements in cve searching, etc del file (78e5ebb8) by grisun0
  * afining test, improvements in cve searching, etc (57255e69) by grisun0
  * afining auto_pwn detections of success (5d7d1862) by grisun0
  * Merge branch 'chore/cleanup-dups-and-docs' into dev (c9275e99) by grisun0
  * Merge branch 'refactor/merge-migrated-commands' into dev (b493ac0c) by grisun0
  * Merge branch 'fix/auto-crypto-fallback' into dev (0c0439d6) by grisun0
  * Merge branch 'fix/requirements-light' into dev (a45f5f5c) by grisun0
  * Merge branch 'feature/repo-hygiene' into dev (6cb26f98) by grisun0
  * chore(cleanup): remove dead mario.py, map duplication, sync doc counts (93d2715d) by grisun0
  * README (e339d09f) by grisun0
  * chore(repo): untrack generated readmenator KB and venv/build strays (471f886d) by grisun0
  * disolving a god objects from auto loop (28b01741) by grisun0
  * sinks/findings.py bug fixing in recon on the auto loop (303746b6) by grisun0
  * lateral movement (f150da92) by grisun0
  * php2shell gym to practice (0136022a) by grisun0
  * auto loop now have lazy loop an api/sdk to llm so can do the task burning less tokens and beacon loop integrated ;) (961091b5) by grisun0
  * Merge branch 'feature/loop-audit-fixes' into dev (e198fa8f) by grisun0
  * auto loop now have lazy loop an api/sdk to llm so can do the task burning less tokens (e2079885) by grisun0
  * auto loop now have lazy loop an api/sdk to llm so can do the task burning less tokens (300a842b) by grisun0
  * beacon loop improvements (a1b38545) by grisun0
  * chore(repo): drop zero-byte junk files, scrub author path from docstring (587d7322) by grisun0
  * chore(scripts): remove completed one-shot command migration tooling (1f371a28) by grisun0
  * chore(mcp): drop regenerable mcp_generated_tools.py, gitignore it (5d43ad54) by grisun0
  * Merge pull request #340 from grisuno/dependabot/pip/python-engineio-4.15.1 (076b79a7) by Grisuno
  * Merge pull request #339 from grisuno/dependabot/pip/btrees-6.5 (4c1aa686) by Grisuno
  * chore(repo): gitignore regenerable readmenator outputs to prevent bloat (075036cd) by grisun0
  * chore(deps): bump dnspython>=2.9.2 and soupsieve>=4.0.0 (b441ff87) by grisun0
  * chore(schema): register new payload keys and backfill placeholder coverage (25ea00d2) by grisun0
  * new lazymode to save tokens and context, exposed the whoale api trhow 2 mcp tools and a lua/python scripting to do the task in one request not ten (0a0d52ce) by grisun0
  * beacon auto loop, autonomous beaconing, autonomous adversary emulation, in one click in viz graph nodes ;) (7f3f8532) by grisun0
  * reports autonomous god object disasabmle (c47b9b68) by grisun0
  * reports autonomous improved (6c4ddbe6) by grisun0
  * readmenator rebuild documentation (acb2fec3) by grisun0
  * Update requirements-light.txt (7f7dcf6b) by Grisuno
  * Update requirements.txt (5f319628) by Grisuno
  * auto loop fallbacks to auto pwn (649de371) by grisun0
  * dev (0236d47a) by grisun0
  * fallbacks seted on auto_pwn not llm this defrades the workflow (af159518) by grisun0
  * dev bug fixing (3617c50f) by grisun0
  * Merge dev into main: security hardening (operator channels, payload schema) + browser_sync + selection bridge (0ad14067) by grisun0
  * apply_identity_headers real path, cookies_for_host() by long name domain, (dbb591f1) by grisun0
  * Leakage cross-path  dead Cookies incomplete Fingerprint and Race start_receiver (539144ab) by grisun0
  * Leakage cross-path  dead Cookies incomplete Fingerprint and Race start_receiver (e76341f1) by grisun0
  * browser plugin to sync cokies to framework and avoid bots restrictions and module browsersync full wired to auto_loop mode (d4039b9f) by grisun0
  * sigdropc yaml fixing (75ee77d2) by grisun0
  * bugfixing (fef35af3) by grisun0
  * finding enrich, wire capture, guard rules 3 new modules to enforce de auto_loop (0b9ce2b9) by grisun0
  * sigdrop (63642abb) by grisun0
  * cleaning the repo (857b1e61) by grisun0
  * Signalman literal (modules/ctf_signalman.py + gym collect), Addons rdp/vnc/redis/mssql, more verbs in on, and much love (ea04a953) by grisun0
  * feature/loop-chain-debt-cleanup (41f1c309) by grisun0
  * improvements in bof implementation blacksandbeacon (bdcea27b) by grisun0
  * improvements in auto_loop (9ff4eca2) by grisun0
  * Lazy adaptative, failure fallback, exploitdb and much much more love (d83ce60a) by grisun0
  * bof delibery throw apt_chain (ecf1a3e5) by grisun0
  * Update beacons-linux-bof.md (68e7b01a) by Grisuno
  * documentation rebuild with readmenator (b62dbcb4) by grisun0
  * decomposing god objects from mcp (9744d2c9) by grisun0
  * auto_loop reinforced harness (49494b47) by grisun0
  * chore(deps): bump btrees from 6.4 to 6.5 (f601aacb) by dependabot[bot]
  * chore(deps): bump python-engineio from 4.14.0 to 4.15.1 (ebc4a664) by dependabot[bot]
  * auto_loop refactor (df8287fc) by grisun0
  * Hexabot, the cyber-pet that accompanies you while you run your autonomous loops. (01e8fcdf) by grisun0
  * php2shell gym and lazy addons ;) (38092124) by grisun0
  * Update README.md (8ad4b380) by Grisuno
  * Update README.md (f6dab289) by Grisuno
  * Update README.md (1331cdc5) by Grisuno
  * Update README.md (7c860555) by Grisuno
  * Update README.md (8e22895c) by Grisuno
  * a brand new integration to exploitdb :D (46d27a09) by grisun0
  * Update requirements-light.txt (44dc2123) by Grisuno
  * Update requirements.txt (6c040ccf) by Grisuno
  * Update requirements-light.txt (59590514) by Grisuno
  * Update requirements.txt (65b5d738) by Grisuno
  * Update requirements.txt (a5254dd0) by Grisuno
  * Update requirements-light.txt (719757d5) by Grisuno
  * Update requirements-light.txt (dbb96a32) by Grisuno
  * Update requirements.txt (848262de) by Grisuno
  * more playbooks, more apts. more chains and more lazyaddons :D (758d772b) by grisun0
  * more playbooks, more apts. more chains and more lazyaddons :D (f6e63e5d) by grisun0
  * lazy_loop from mcp y auto_loop from harness now are one path, improvements in chain ,atch chain runner new selection submodule to adversary chain cred spray playbooks etc. and some new test :P (e4e70152) by grisun0
  * moe improvements (8d7fd346) by grisun0
  * modules/chain_approval.py — PendingStore (sessions/chain_pending.json) + audit trail chain_audit.jsonl con SHA-256 fingerprints, timeout clamped (default 300s), build_c2_approver failure-closed (expiry→deny). Bug catch: mixed-clock (create real vs poll fake) — now_override unified. - CLI: apt_chain approvals [list|approve|deny] [id] + backend selector LAZYOWN_APPROVAL_BACKEND=c2|cli in do_apt_chain . - lazyc2: GET /api/chain_approvals[?status=] + POST /api/chain_approvals/<16hex>/decide (auth+CSRF; 404 id unknown/dup, 400 validación). (9e15d3f7) by grisun0
  * Update README.md (2fa0341b) by Grisuno
  * more ad playbooks to apt_chain, apt_chain improvement to new ad gym, the auto loop (7b86a87a) by grisun0
  * cft ad in local to play :D, lazycreds, lazydorks, lazyshort etc (bcba87ba) by grisun0
  * Update README.md (f8d28947) by Grisuno
  * Update README.md (ee8b752c) by Grisuno
  * Update README.md (ead0f6e2) by Grisuno
  * Update TUTORIAL_5_MINUTES.md (48847323) by Grisuno
  * New ad boxes to pwn improvements in password by default spray, etc (9b87f2ce) by grisun0
  * Update ESSENTIALS.md (7f191dc5) by Grisuno
  * New winbox a windows box a work from totekuh in https://github.com/totekuh/winbox nice work stargaze his proyect gym start winbox_windows_apt to play safe ;) (cc47a519) by grisun0
  * Update README.md (f8e10f93) by Grisuno
  * Update requirements.txt (977c962c) by Grisuno
  * some improvements in llm fallbacks in bots, administred by lazy_orchestator, new banner ;) and better improvements in auto_loop (17c95e1f) by grisun0
  * now the autonomous loop can be launched with 1 click in the lazyc2.py viz.js nodes dashboard (b8b99da8) by grisun0
  * intel fussion and inteligence engine now feed the cve founded in the campaing and the report automated feeded in /report endpoint (566c9f17) by grisun0
  * cve_feed and heat map osinfer now the auto loop don't try launch hcecllbircd on a linux box (0b1990ed) by grisun0
  * Merge pull request #332 from grisuno/pp (f3449e9e) by Grisuno
  * Merge pull request #331 from grisuno/dev (5f88850f) by Grisuno
  * Merge remote-tracking branch 'origin/main' into sync/pp-after-330 (81bc53a1) by grisun0
  * Merge remote-tracking branch 'origin/main' into dev (e3c291a0) by grisun0
  * Merge pull request #330 from grisuno/fix/c2-agent-tmp-staging (8ef93a83) by Grisuno
  * Merge remote-tracking branch 'origin/main' into dev (6d6a48ba) by grisun0
  * Merge pull request #329 from grisuno/main (0558da4d) by Grisuno
  * Merge pull request #328 from grisuno/hotfix/implant-crypto-deps (3a166d5e) by Grisuno
  * Merge remote-tracking branch 'origin/main' into feature/audit-remediation-p0 (8ea1bb2e) by grisun0
  * Update README.md (e2e1a798) by Grisuno
  * Update README.md (763a3759) by Grisuno
  * Update README.md (d85465b3) by Grisuno
  * Update README.md (5446089e) by Grisuno
  * Update README.md (5bbb1d38) by Grisuno
  * Merge pull request #323 from grisuno/dependabot/pip/kiwisolver-1.5.1 (bdf19872) by Grisuno
  * Merge pull request #324 from grisuno/dependabot/pip/executing-2.3.0 (a6040071) by Grisuno
  * Merge pull request #325 from grisuno/dependabot/pip/distlib-0.4.4 (6e05f405) by Grisuno
  * Merge pull request #326 from grisuno/dependabot/pip/python-socketio-5.17.0 (6d72b9a3) by Grisuno
  * Merge pull request #327 from grisuno/dependabot/pip/openai-3.36.1 (b9259234) by Grisuno
  * chore(deps): bump openai from 1.102.0 to 3.36.1 (4a7a4e0f) by dependabot[bot]
  * chore(deps): bump python-socketio from 5.16.3 to 5.17.0 (3a6de6c1) by dependabot[bot]
  * chore(deps): bump distlib from 0.4.0 to 0.4.4 (b7769fd2) by dependabot[bot]
  * chore(deps): bump executing from 2.2.1 to 2.3.0 (593cd364) by dependabot[bot]
  * chore(deps): bump kiwisolver from 1.5.0 to 1.5.1 (2409ded5) by dependabot[bot]
  * bug fixing, deprecated old modules, telegram bug, etc (817a9d06) by grisun0
  * some callbacks in auto_loop, new aliases, new model, bug fixing in the gym (83ed3d48) by grisun0
  * Merge pull request #321 from grisuno/dependabot/pip/setuptools-84.1.0 (18e48f5b) by Grisuno
  * Merge pull request #322 from grisuno/dev (13b717e5) by Grisuno
  * Update README.md (bc776e0b) by Grisuno
  * Update README.md (8d868d44) by Grisuno
  * Update README.md (19bb520a) by Grisuno
  * chore(deps): bump setuptools from 83.0.0 to 84.1.0 (c9524f5d) by dependabot[bot]
  * Update requirements-light.txt (e1da7d2e) by Grisuno

### Tests

  * test: align anchors with the hardened contracts (6e3b3b94) by grisun0
  * test: autostart spawn test filters foreign Popen calls and short-circuits the 5s wait loop (8e417d4c) by grisun0
  * test: skip upstream stager contract when the blacksandbeacon checkout is absent (7e889755) by grisun0
  * test: gate BOF artifact tests on the actual client checkouts (beacon/blacksandbeacon bof dirs), not any external file (3f6b11e3) by grisun0
  * test: skip local-artifact BOF contract tests when external checkouts are absent (862acbab) by grisun0
  * test: check-in hooks grep moves to lazyc2/beacons/service.py (monolith decomposition follow-up) (a5d2bbb2) by grisun0
  * test: skip rocke playbook validation when the atomic-red-team checkout is absent (external/ is not cloned in CI) (6515b56a) by grisun0
  * test(loop): add the record_step shell-reward tests omitted from step 1 (e3464a45) by grisun0
  * test(loop): lock the failed-chain -> planner steering seam (gap #5) (6f1deb97) by grisun0
  * test: A mediator architecture is implemented with a safety harness inspired by Apollo 11. (fafeb3b5) by grisun0


_Generated by [deploynator](https://github.com/grisuno/deploynator)_