---
name: finding-evidence
description: Record and verify vulnerability findings with verbatim evidence, proof-of-exploitation levels, bound traffic and proof-gated goals.
---

# Finding Evidence Discipline

A reported issue is not confirmed until it is triggered and proven. Facts are exploration knowledge; findings are confirmed vulnerabilities with reproducible evidence.

## Facts vs findings

- `record_fact`: exploration, negative results, hypotheses, capabilities. Mark confidence `observed` or `inferred`; observe output before claiming a fact.
- `report_finding`: only an actually triggered vulnerability with a concrete PoC and measured impact. Never report version/CVE guesses as confirmed.
- Attach asset ids and traffic refs when available; check existing findings first to avoid duplicates.

## Verification

- Declare `poe_level`: 1 error/timing, 2 structural difference, 3 data extraction, 4 critical impact. Verified findings need at least L3.
- Supply exact `evidence_quotes` copied from captured output or bound proof bodies; quotes must match verbatim after whitespace normalization.
- Keep `baseline`/`proof`/`verification`/`supporting` traffic roles distinct.
- Retest reproduces, fixes, or returns inconclusive; uncertainty is never a fix claim.

## Proof-gated goals

- `prove_goal` requires a same-task fact or finding with evidence; unbound findings cannot close a goal.
- Route exhaustion requires `record_coverage` with a complete discovery artifact, not a shallow 404.
- Keep scope, deny constraints and approval gates ahead of every test.
