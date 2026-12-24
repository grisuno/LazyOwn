# Changelog

## 0.5.5

### Highlights

  * Loop policy resolution model with TLA+ invariants, liveness fairness and counterexample configs.
  * Headless mode now keeps stdout JSON-only and suppresses startup registration noise.
  * Syntax highlighting for LLM scripts in the loop console, CLI and beacon loop.
  * Security hardening for path confinement, SHA-256 identifiers and audited shell execution.
  * Version parity across version.json, pyproject, README, docs and release tooling.

### Features

  * feat(loop): resolve lazymode settings from orchestrator profiles (0cd92d67) by grisun0
  * feat(sdk): expose BOF catalog and delivery via lazy.bof (8350ab9e) by grisun0
  * feat(beacon): summarize evidence verdicts by killchain phase (1cc54083) by grisun0
  * feat(gym): gate epoch success by finalization and phase verdicts (a8c23fd0) by grisun0
  * feat(addons): add headless wrappers and resolve name collisions (52d11221) by grisun0
  * feat(loop): lease fencing, beacon mutation instruments, c2 client and reporting csv (f14ed6bc) by grisun0
  * feat(doc): update READMEs, scripts/sync_doc_stats.py Security.md, etc (b8a77c9d) by grisun0
  * feat(edr): add mutation lab, Blister loader and Linux EDR profiles (ea278b06) by grisun0
  * feat(llm): native Bedrock gateway support for the Anthropic backend (3acf453c) by grisun0
  * feat(loop): native ScopeSentry ASM sync into the asset graph (991d8f3d) by grisun0
  * feat(android): ADB client surface with validated endpoint and serial (da6b31b7) by grisun0
  * feat(llm): affinity policy preview on CLI and C2 (8f2d86aa) by grisun0
  * feat(llm): provider session affinity for prompt caches (cce8dbce) by grisun0
  * feat(loop): intent context tool hands linked evidence to the worker (4379f300) by grisun0
  * feat(loop): retest verdicts require a specific negative control (99416c41) by grisun0
  * feat(loop): hierarchical budget gates the planner round (e680bf07) by grisun0
  * feat(loop): turbo never answers an ask that shadows a deny (e00642f6) by grisun0
  * feat(loop): refuse argv allow rules for code-running programs (f4ad1440) by grisun0
  * feat(loop): execution guards record facts and honour shadow and turbo (15f2a876) by grisun0
  * feat(loop): carry code-owned untrusted-data rules in planner and worker prompts (a75c6b23) by grisun0
  * feat(loop): validate prompt overrides against the lane catalogue (c3780427) by grisun0
  * feat(loop): harden planning-wait validation (8fdebf8b) by grisun0
  * feat(loop): gate finish_plan on the coverage frontier (ec7c0139) by grisun0
  * feat(loop): ARTEX worker-trace memory tools (f7f9bcfc) by grisun0
  * feat(loop): planner todo marks and advance guidance (84853178) by grisun0
  * feat(loop): normalize discovery coverage hosts (d7f5ab78) by grisun0
  * feat(loop): scanner-grade noise profile prompt (ef62a05f) by grisun0
  * feat(loop): expose lease_status and wait_for_lease tools (26f7df45) by grisun0
  * feat(loop): bounded server-side lease wait with mutation runner (9d72dbd1) by grisun0
  * feat(loop): adopt ARTEX loop intelligence contracts (a69b3e52) by grisun0
  * feat(addons): audit + parity harness for do_* -> lazyaddons migration (29acf3be) by grisun0
  * feat(beacon): optional Mr Hyde campaign hider in the beacon loop (913d5abf) by grisun0
  * feat(security): capability honesty, C2 hardening and crown-jewel wiring (b2856f5a) by grisun0
  * feat(lab): load ad-training-lab from GitHub and expose its machine inventory (bf3c1a62) by grisun0
  * feat(pivot): reverse chisel/ligolo tunnel with fallback (9791c744) by grisun0
  * feat(lateral): AD training lab lateral arsenal (exploits, playbook, chains) (3c4f4c3c) by grisun0
  * feat(lateral): operator-side pivot in beacon_loop (760b9f38) by grisun0
  * feat(lateral): beacon lateral planner and Go implant lateral/socks capabilities (ac89bf8c) by grisun0
  * feat(lab): YAML-driven artefact provisioning with HTTPS redirect guard (d9e177f6) by grisun0

### Bug Fixes

  * fix(security): harden wildcard binds and bandit gate (f0e688ae) by grisun0
  * fix(gym): honor explicit target when starting challenges (e8a9bd61) by grisun0
  * fix(loop): scope-gate code-mode scripts before execution (634e6bc9) by grisun0
  * fix(loop): reap running tasks whose recorded owner process is gone (c5505a62) by grisun0
  * fix(winbox): drain the pty master before closing, fixing a stream race (d980864d) by grisun0
  * fix(security): harden corpus calibration, replay scope and overlays (05a50a09) by grisun0
  * fix(security): close the audit findings across loop, C2 and chains (f3c1e0f5) by grisun0
  * fix(handoff): never inherit the operator TTY in detached workers (b2ca8f39) by grisun0
  * fix(addons): clone win_shellcode over HTTPS (697b587f) by grisun0
  * fix(addons): repair broken grisuno addon wiring (5e5ac7f1) by grisun0
  * fix(discovery): wait for network discovery and raise handoff rounds (3518c2bf) by grisun0
  * fix(pivot): wait for the reverse tunnel and suppress competing lateral commands (d009fbe1) by grisun0
  * fix(pivot): keep ligolo config and cert cache under sessions/pivot (e772a03d) by grisun0
  * fix(lateral): use the impacket-wmiexec binary name (c8ed07bf) by grisun0
  * fix(relay_capture): default --ca-ip to rhost and isolate loot per mode (bb9a0d30) by grisun0

### Code Refactoring

  * refactor(modules): consolidate JSON, graph and gym catalogue helpers (c1c294fa) by grisun0
  * refactor(cli): share flag parsing and external lab helpers (0cf0ab24) by grisun0

### Documentation

  * docs(release): refresh README counts and restore 0.5.4 version parity (bb71132a) by grisun0
  * docs(changelog): restore release history and record 0.5.4 fixes (e3e2ddd1) by grisun0

### Chores

  * Merge branch 'pp' (a0e6408a) by grisun0
  * Merge branch 'dev' (29676bab) by grisun0
  * Merge branch 'dev' into pp (11915ce8) by grisun0
  * a brand new protocol to beaconing (f78a70f3) by grisun0
  * Merge branch 'dev' into pp (827c0e18) by grisun0
  * Merge remote-tracking branch 'origin/main' into dev (81b98acd) by grisun0
  * chore(Licence): A Brand new licence and beacon mutation engine ported to linux, and blackwraith compile on victim technique ported from whitewraith to black sand beacon (fedc1b3f) by grisun0
  * Merge branch 'dev' into pp (9e2dea13) by grisun0
  * chore(Licence): A Brand new licence and beacon mutation engine ported to linux, and blackwraith compile on victim technique ported from whitewraith to black sand beacon (912569e1) by grisun0
  * Merge pull request #379 from grisuno/chore/sync-license (ed73afb7) by Grisuno
  * chore(license): sync AGPL-NOAI-1.0 from template (24b9201f) by grisun0
  * Merge branch 'dev' into pp (f7b151a9) by grisun0
  * Merge branch 'dev' into pp (67aa1d6a) by grisun0
  * Merge pull request #377 from grisuno/dev (1fa4ae55) by Grisuno
  * tla: loop lifecycle, chain approval and token budget models; beholder redelivery fixes; testme laws for detection and plugin tiers (0ee7613c) by grisun0
  * Merge branch 'pp' (1549f123) by grisun0
  * dirtywrap, lazyexploit y lazyaddons, iisnemesis enabled to test in auto loop, auto loop more features lazymode more attempts configurable in lazy_orchestator, apt_distil, and much much more (cb443c1d) by grisun0
  * git add .Merge branch 'pp' git com# Por favor ingresa un mensaje de commit que explique por qué es necesaria esta fusión, (36d21f66) by grisun0
  * a brand new view of auto loop (055a3025) by grisun0
  * Merge branch 'pp' (b72c6a47) by grisun0
  * a brand new view of auto loop dashboard (4f5e7aa4) by grisun0
  * Merge branch 'pp' (2cfb20f4) by grisun0
  * a brand new view of auto loop dashboard (f360bfa8) by grisun0
  * tool calling method improve inspired in opencode, cve finder (d62df4c1) by grisun0
  * tool calling method improve inspired in opencode, cve finder (515bec5d) by grisun0
  * Merge pull request #376 from grisuno/dependabot/pip/minor-and-patch-2ae49c613f (37b614cb) by Grisuno
  * chore(deps): Bump the minor-and-patch group with 12 updates (ec91170d) by dependabot[bot]
  * recover discarded suites, split god objects, align lock and lint (bffc8340) by grisun0
  * Merge remote-tracking branch 'origin/main' (75c8a79a) by grisun0
  * keep cmd2 history out of the checkout and read it correctly (81ca83e5) by grisun0
  * lazyartex addon, lazy taint + secret env isolation, layering fixes, more recovered suites (8724e1bb) by grisun0
  * harden remaining sinks and recover 378 deleted test suites (d5bcd23a) by grisun0
  * Merge pull request #375 from grisuno/dependabot/docker/python-3.13-slim (2f61b85d) by Grisuno
  * merge pp: union of C2 blueprints, scrypt-only keyring, codeql path/regex/bind/hash fixes (9b61ee28) by grisun0
  * chore(deps): Bump python from 3.11-slim to 3.13-slim (0d227a49) by dependabot[bot]
  * new creator of sources (358f5aaf) by grisun0
  * Update README.md (800228c4) by Grisuno
  * new honneypot, new lazyaddons, namesiis poc, new tools, and much much more love (77b98b97) by grisun0
  * new honneypot, new lazyaddons, namesiis poc, new tools, and much much more love (950ef3b2) by grisun0
  * new honneypot, new lazyaddons, namesiis poc, new tools, and much much more love (1aabcd37) by grisun0
  * new honneypot, new lazyaddons, namesiis poc, new tools, and much much more love (efd44017) by grisun0
  * Update README.md (3d05db61) by Grisuno
  * some fixes in the new features: render command, yamls lazyaddons, and much more (a98ca654) by grisun0
  * god objects decompresed, a brand new look template, and migratin from do commands to declarative yaml or lazyaddons (19991343) by grisun0
  * the new sacred timeline in campaings let you know how the campaigns works (5958df67) by grisun0
  * sessions explorer and campaings timeline awesome audit tools (ebe605c3) by grisun0
  * 2 new banners :D (ec4b61f7) by grisun0
  * Update README.md (64b90a99) by Grisuno
  * Update README.md (9b85b305) by Grisuno
  * Merge branch 'pp' (ab4c1ffb) by grisun0
  * New configs in lazy_orchestator, new module platforms, some do commands now are lazyaddons to slim our code, some improvements in the last commit line (60f0c168) by grisun0
  * New configs in lazy_orchestator, new module platforms, some do commands now are lazyaddons to slim our code, some improvements in the last commit line (8eddc5f5) by grisun0
  * some new calibrated auto_loop with the work of @misc{cruz2026airds001,   author       = {Renzon Cruz},   title        = {AIR-DS-2026-001: ARTEX vs Mizan Chain},   year         = {2026},   publisher    = {Agentic Incident Response},   howpublished = {\url{https://huggingface.co/datasets/r3nzsec/air-ds-2026-001-artex-mizan-chain}},   note         = {Version 1.0.0} } thanks you bro :D (8f225696) by grisun0
  * some new calibrated auto_loop with the work of @misc{cruz2026airds001,   author       = {Renzon Cruz},   title        = {AIR-DS-2026-001: ARTEX vs Mizan Chain},   year         = {2026},   publisher    = {Agentic Incident Response},   howpublished = {\url{https://huggingface.co/datasets/r3nzsec/air-ds-2026-001-artex-mizan-chain}},   note         = {Version 1.0.0} } thanks you bro :D (fa8d916c) by grisun0
  * Merge pull request #374 from grisuno/pp (75e729bf) by Grisuno
  * Merge pull request #372 from grisuno/dev (3f03adb2) by Grisuno
  * make serve changes not serve the payload the compressloader (db6a44b9) by grisun0
  * Merge pull request #368 from grisuno/dependabot/github_actions/docker/setup-buildx-action-4 (f1c6d67b) by Grisuno
  * Merge pull request #369 from grisuno/dependabot/github_actions/gitleaks/gitleaks-action-3 (fca223e9) by Grisuno
  * Merge pull request #370 from grisuno/dependabot/github_actions/actions/configure-pages-6 (c7fe2fe5) by Grisuno
  * Merge pull request #371 from grisuno/dependabot/pip/minor-and-patch-e481ba444a (6b9689ca) by Grisuno
  * auto loops improvements, trafic module port reclaim, worker agent, planner agent, llm router, cold graph and alot of new features (0675ffa9) by grisun0
  * chore(deps): Bump the minor-and-patch group with 26 updates (50c41ec0) by dependabot[bot]
  * lab-ad-training and improvements in beacon loop and lateral movement (47e75667) by grisun0
  * chore(deps): Bump actions/configure-pages from 5 to 6 (2f6df496) by dependabot[bot]
  * chore(deps): Bump gitleaks/gitleaks-action from 2 to 3 (f40256a1) by dependabot[bot]
  * chore(deps): Bump docker/setup-buildx-action from 3 to 4 (4986777b) by dependabot[bot]
  * gym yaml unified (7ff9a6de) by grisun0

### Tests

  * test(payload): pin hostname regex and ALPC build probe (488b6fea) by grisun0


_Generated by [deploynator](https://github.com/grisuno/deploynator)_