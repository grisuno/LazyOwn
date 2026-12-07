"""Tests for finding identity, evidence versioning and retest gates."""

from __future__ import annotations

from modules.loop import findings_flow


def test_finding_id_and_node_id_are_distinct_keys():
    identity = findings_flow.finding_identity(12, "F-12")
    assert identity == {"finding_id": "F-12", "finding_node_id": 12}
    assert findings_flow.finding_identity(12)["finding_id"] == "F00012"


def test_evidence_version_is_content_addressed():
    assert findings_flow.evidence_version("GET /admin -> 200") == findings_flow.evidence_version("GET /admin -> 200")
    assert findings_flow.evidence_version("a") != findings_flow.evidence_version("b")
    assert findings_flow.evidence_version("") == ""


def test_negative_triage_cannot_be_retested():
    assert findings_flow.retest_allowed("identified") is True
    assert findings_flow.retest_allowed("reproduced") is False
    assert findings_flow.retest_allowed("false_positive") is False


def test_transient_and_manual_statuses_stay_retestable():
    assert findings_flow.retest_allowed("inconclusive") is True
    assert findings_flow.retest_allowed("in_progress") is True
    assert findings_flow.retest_allowed("pending") is True
    assert findings_flow.retest_allowed("confirmed") is True
    assert findings_flow.retest_allowed("") is True
    assert findings_flow.retest_allowed("unexpected") is True
    assert findings_flow.retest_allowed("fixed") is False
    assert findings_flow.retest_allowed("resolved") is False
    assert findings_flow.retest_allowed("risk_accepted") is False


def test_non_reproduced_stays_identified():
    assert findings_flow.verdict_to_status("not_reproduced") == "identified"
    assert findings_flow.verdict_to_status("inconclusive") == "identified"
    assert findings_flow.verdict_to_status("reproduced") == "reproduced"


def test_deepen_prompt_stays_on_the_finding():
    prompt = findings_flow.deepen_prompt("SQLi in /search", "payload returned 5 rows")
    assert "same vulnerability" in prompt
    assert "SQLi in /search" in prompt
