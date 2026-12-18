"""Tool-enforced proof binding for small local models."""

from __future__ import annotations

from types import SimpleNamespace

from modules.loop import worker_agentic as wa


class _Traffic:
    def __init__(self):
        self.rows = [
            {
                "digest": "d-proof",
                "command": "nmap --script smb2-security-mode -p445 10.0.0.5",
                "output": "SMB signing disabled",
            },
            {"digest": "d-noise", "command": "id", "output": "uid=0(root)"},
        ]
        self.bound = []

    def read(self, limit=2000):
        return list(self.rows)[-limit:]

    def bind(self, finding_id, digest, graph, role="supporting", note=""):
        self.bound.append((finding_id, digest, role, note))
        return True


class _Worker(wa.WorkerAgenticMixin):
    def __init__(self):
        self.traffic = _Traffic()

    def _auto_bind_body_hits(self, finding, seed):
        return 0


def test_report_finding_auto_binds_matching_traffic_as_proof():
    worker = _Worker()
    finding = SimpleNamespace(node_id=12)
    bound = worker._auto_bind_finding_traffic(finding, "SMB signing disabled")
    assert bound == 1
    assert worker.traffic.bound[0][0] == 12
    assert worker.traffic.bound[0][1] == "d-proof"
    assert worker.traffic.bound[0][2] == "proof"


def test_report_finding_auto_bind_skips_unrelated_evidence():
    worker = _Worker()
    bound = worker._auto_bind_finding_traffic(SimpleNamespace(node_id=12), "totally unrelated phrase")
    assert bound == 0 and worker.traffic.bound == []


def test_text_protocol_preserves_confidence_and_traffic_signals():
    fact = wa._parse_text_tool('{"tool": "record_fact", "text": "445 open", "confidence": "observed"}')
    assert fact == {"tool": "record_fact", "text": "445 open", "confidence": "observed"}
    signals = wa._parse_text_tool('{"tool": "traffic_signals", "host": "app.example.test", "limit": 5}')
    assert signals == {"tool": "traffic_signals", "host": "app.example.test", "limit": 5}
