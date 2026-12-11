"""Prior campaign memory never satisfies a current-campaign evidence gate."""

from __future__ import annotations

from modules import lazy_findings
from modules.sinks.findings import ledger_for


def _event(provenance: str) -> dict:
    return {
        "kind": "exploit",
        "host": "10.0.0.99",
        "task_id": "t0001",
        "title": "root shell on 10.0.0.99",
        "severity": "critical",
        "success": True,
        "shell": True,
        "command": "id",
        "output": "uid=0(root) interactive shell obtained",
        "metadata": {"provenance": provenance},
    }


def test_prior_event_never_becomes_a_finding():
    assert lazy_findings.row_from_event(_event("prior")) is None
    row = lazy_findings.row_from_event(_event("campaign"))
    assert row is not None
    assert row["state"] == "confirmed"


def test_prior_confirmed_row_never_satisfies_access_gates():
    from modules.lazy_loop import _ledger_side_hits, _target_foothold_proven

    ledger = ledger_for("t0001")
    prior = dict(lazy_findings.row_from_event(_event("campaign")))
    prior["id"] = "prior-1"
    prior["finding_ref"] = "prior-1"
    prior["metadata"] = {"provenance": "prior"}
    ledger.append(prior)

    assert _ledger_side_hits("t0001", ["10.0.0.99"], "10.0.0.5") is False
    assert _target_foothold_proven("10.0.0.99", "t0001") is False

    campaign = dict(lazy_findings.row_from_event(_event("campaign")))
    campaign["id"] = "campaign-1"
    campaign["finding_ref"] = "campaign-1"
    ledger.append(campaign)

    assert _ledger_side_hits("t0001", ["10.0.0.99"], "10.0.0.5") is True
    assert _target_foothold_proven("10.0.0.99", "t0001") is True
