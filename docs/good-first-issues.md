# Good first issues

Small, verifiable, self-contained tasks for new contributors. Each one has a
clear file, an acceptance test and no need to understand the whole kill chain.
Pick one, open a PR against `dev`, and reference the issue number.

## 1. Add a Sigma rule for one more capability
- **Where:** `docs/detection/`
- **Do:** add a Sigma/YAML rule for a capability in
  `docs/capability-matrix.md` that does not yet have a dedicated artifact.
- **Accept:** file exists, valid YAML, referenced from the matrix row, and
  `python scripts/check_claims.py README.md --matrix docs/capability-matrix.md`
  passes.

## 2. Cover `evidence_verdict` edge cases
- **Where:** `tests/test_beacon_loop_evidence.py`
- **Do:** add cases for empty output, whitespace-only output and a marker in
  mixed case.
- **Accept:** `pytest tests/test_beacon_loop_evidence.py` passes.

## 3. Bound the auto_pwn checkpoint file
- **Where:** `modules/autonomous_exploit_engine.py`
- **Do:** cap `attempted_cves` written to the checkpoint (e.g. last 500) so a
  very long coverage run cannot grow the file unbounded.
- **Accept:** a test in `tests/test_auto_pwn_resume.py` asserts the written
  list is bounded.

## 4. Document one `payload.json` knob
- **Where:** `payload.example.json` + `docs/`
- **Do:** pick an `auto_pwn_*` or `beacon_*` knob, add it to the example with
  a comment, and document its valid range and effect.
- **Accept:** the example parses and the doc matches the code default.

## 5. Add a chain step detection assertion
- **Where:** `tests/test_chain_runner.py`
- **Do:** assert a step whose command mentions `socks` carries the SOCKS
  detection artifact after a run.
- **Accept:** the new test passes.

## 6. Tighten the capability-claims lint
- **Where:** `core/claims.py`, `tests/test_capability_honesty.py`
- **Do:** flag a claim language that names a competitor ("first", "only")
  even when the line has a link but the target file does not exist.
- **Accept:** new unit tests pass and the current README stays green.

## 7. Add an authorized-use banner to a detection file
- **Where:** `docs/detection/*.yar`
- **Do:** ensure each YARA rule's `meta` carries `authorized_use`; add any
  missing one.
- **Accept:** a test greps every `.yar` file for `authorized_use`.

## 8. Record a remediation row from a recent fix
- **Where:** `docs/remediation-matrix.md`
- **Do:** take a merged fix from `git log --oneline -30` and add its row
  with the evidence file and regression test.
- **Accept:** every filled row links an existing test file.

## 9. Make the self-red-team job faster
- **Where:** `scripts/self_red_team.sh`
- **Do:** split the security suites into a fast set (runs on PRs) and a
  weekly deep set, so contributors get quick feedback.
- **Accept:** both modes exit green on a clean tree and the workflow calls
  the fast mode on pull requests.

## 10. Add a fuzz seed corpus for the web fuzzer
- **Where:** `modules/lazyown_bprfuzzer.py` tests
- **Do:** add a small, non-destructive seed corpus and a test that the fuzzer
  loads it without network access.
- **Accept:** `pytest` for the new test passes and no network is used.
