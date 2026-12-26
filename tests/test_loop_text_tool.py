"""BDD for the text-tool loop on completion-only models.

Given a llama.cpp server without native function calling, When the worker
drives an intent, Then the model still acts through a JSON text protocol:
it proposes one command per turn, the worker executes it through the full
guard path, and the output returns to the next turn.
"""

from __future__ import annotations

import json

import modules.lazy_agent as _lazy_agent
from modules.loop import worker_agentic as wa

_ORIGINAL_RESOLVE = _lazy_agent.resolve_agentic_model


class _Activity:
    def __init__(self):
        self.rows = []

    def emit(self, worker, kind, text, intent_id=0, tool_use_id=""):
        self.rows.append({"worker": worker, "kind": kind, "text": text, "intent_id": intent_id})


class _Graph:
    def __init__(self):
        self.nodes = []
        self.edges = []

    def add_node(self, kind, text, state="pending", priority=3, meta=None):
        node = type("Node", (), {"node_id": len(self.nodes) + 1, "kind": kind, "text": text})()
        self.nodes.append({"kind": kind, "text": text})
        return node

    def add_edge(self, src, dst, kind):
        self.edges.append((src, dst, kind))


class _Store:
    def get(self, task_id):
        return {"goal": "validate SMB exposure", "scope": [{"kind": "ip", "value": "10.0.0.5"}], "constraints": []}


class _Repeats:
    stuck = False

    def record(self, command):
        return None


class _Budget:
    def check(self, task_id):
        return {"ok": True, "reason": ""}


class _Pool:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def members(self):
        return [{"name": "llamacpp-local", "model": "llamacpp:local-model", "priority": 10}]

    def complete(self, prompt, max_tokens=0, members=None, task_id="", honor_routing=True, temperature=None, **kwargs):
        self.prompts.append(prompt)
        return self.replies.pop(0) if self.replies else ""


class _Worker(wa.WorkerAgenticMixin):
    name = "worker-1"
    task_id = "t0001"

    def __init__(self, replies):
        self.activity = _Activity()
        self.graph = _Graph()
        self.store = _Store()
        self._repeats = _Repeats()
        self._pool = _Pool(replies)
        self.executed = []

    def _target_for(self, intent):
        return "10.0.0.5"

    def _agent_os_hint(self, intent):
        return ""

    def _codegen_members(self, members):
        return members

    def _guard_step(self, intent, command, executor, budget, intercept, retry_state):
        self.executed.append(command)
        return ("SMB signing disabled", "", "")


class _Intent:
    node_id = 7
    text = "check SMB signing on 10.0.0.5"


def test_parse_text_tool_run_and_finish():
    run = wa._parse_text_tool('{"tool": "run_command", "command": "nmap -p 445 10.0.0.5", "why": "recon"}')
    assert run == {"tool": "run_command", "command": "nmap -p 445 10.0.0.5", "why": "recon"}
    finish = wa._parse_text_tool('{"tool": "finish", "summary": "signing disabled"}')
    assert finish["tool"] == "finish"
    assert "signing disabled" in finish["summary"]
    assert wa._parse_text_tool('"reason": "') is None


def test_parse_text_tool_accepts_whole_json_command_object():
    run = wa._parse_text_tool('{"command": "nmap -p 445 10.0.0.5", "reason": "recon"}')
    assert run == {"tool": "run_command", "command": "nmap -p 445 10.0.0.5", "why": "recon"}


def test_parse_text_tool_rejects_command_json_inside_prose():
    assert wa._parse_text_tool('scan output: {"command": "id"}') is None


def test_parse_text_tool_accepts_first_fenced_json_block():
    reply = 'Sure, next step:\n```json\n{"tool": "run_command", "command": "id"}\n```\nDone.'
    assert wa._parse_text_tool(reply) == {"tool": "run_command", "command": "id", "why": ""}


def test_parse_text_tool_accepts_bare_command_inside_fence():
    assert wa._parse_text_tool('```json\n{"command": "id"}\n```') == {
        "tool": "run_command",
        "command": "id",
        "why": "",
    }


def test_parse_text_tool_recovers_truncated_fenced_command():
    reply = '```json\n{"tool": "run_command", "command": "nmap -sT 10.0.0.5", "reason": "'
    assert wa._parse_text_tool(reply) == {"tool": "run_command", "command": "nmap -sT 10.0.0.5", "why": ""}


def test_text_tool_loop_repairs_one_unparseable_reply(monkeypatch):
    worker = _Worker(
        [
            "I will now run a scan",
            json.dumps({"tool": "run_command", "command": "nmap -p 445 10.0.0.5", "why": "recon"}),
            json.dumps({"tool": "finish", "summary": "done"}),
        ]
    )
    monkeypatch.setattr("modules.lazy_loop.LlmPool", lambda *a, **k: worker._pool)
    outcome = {"facts": 0, "state": "done"}
    claimed = worker._text_tool_try(
        _Intent(),
        outcome,
        [],
        executor=None,
        budget=_Budget(),
        intercept=None,
        retry_state={"model_errors": 0},
    )
    assert claimed is True
    assert worker.executed == ["nmap -p 445 10.0.0.5"]
    assert any("FORMAT ERROR" in prompt for prompt in worker._pool.prompts)


def test_text_tool_loop_repairs_twice(monkeypatch):
    worker = _Worker(
        [
            "garbage one",
            "garbage two",
            json.dumps({"tool": "run_command", "command": "nmap -p 445 10.0.0.5", "why": "recon"}),
            json.dumps({"tool": "finish", "summary": "done"}),
        ]
    )
    monkeypatch.setattr("modules.lazy_loop.LlmPool", lambda *a, **k: worker._pool)
    outcome = {"facts": 0, "state": "done"}
    claimed = worker._text_tool_try(
        _Intent(),
        outcome,
        [],
        executor=None,
        budget=_Budget(),
        intercept=None,
        retry_state={"model_errors": 0},
    )
    assert claimed is True
    assert worker.executed == ["nmap -p 445 10.0.0.5"]


def test_text_tool_loop_executes_commands_and_finishes(monkeypatch):
    worker = _Worker(
        [
            json.dumps({"tool": "run_command", "command": "nmap -p 445 10.0.0.5", "why": "recon"}),
            json.dumps({"tool": "finish", "summary": "SMB signing disabled"}),
        ]
    )
    monkeypatch.setattr("modules.lazy_loop.LlmPool", lambda *a, **k: worker._pool)
    outcome = {"facts": 0, "state": "done"}
    transcripts = []
    claimed = worker._text_tool_try(
        _Intent(),
        outcome,
        transcripts,
        executor=None,
        budget=_Budget(),
        intercept=None,
        retry_state={"model_errors": 0},
    )
    assert claimed is True
    assert worker.executed == ["nmap -p 445 10.0.0.5"]
    assert transcripts[0][0] == "nmap -p 445 10.0.0.5"
    assert outcome["facts"] == 1
    assert any("SMB signing disabled" in node["text"] for node in worker.graph.nodes)


def test_text_tool_loop_rejects_fragment_and_does_not_claim(monkeypatch):
    worker = _Worker(
        [
            json.dumps({"tool": "run_command", "command": '"reason": "'}),
            "not a decision at all",
        ]
    )
    monkeypatch.setattr("modules.lazy_loop.LlmPool", lambda *a, **k: worker._pool)
    outcome = {"facts": 0, "state": "done"}
    claimed = worker._text_tool_try(
        _Intent(),
        outcome,
        [],
        executor=None,
        budget=_Budget(),
        intercept=None,
        retry_state={"model_errors": 0},
    )
    assert claimed is False
    assert worker.executed == []


def test_llm_refusal_is_rejected_as_intent():
    from modules.lazy_loop import reject_llm_candidate

    assert reject_llm_candidate("I can't help with this one. What's laid out here is an active operation")
    assert reject_llm_candidate(
        "This is a long sentence that is clearly not an action and should never become an intent"
    )
    assert not reject_llm_candidate("run action: bloodhound 192.168.56.10")
    assert not reject_llm_candidate("probe msrpc 49670 on 192.168.56.10")


def test_resolve_agentic_model_prefers_configured_backend(monkeypatch):
    import modules.lazy_agent as lazy_agent
    import modules.lazy_loop as loop
    import modules.llm_factory as llm_factory

    class _Pool:
        def members(self):
            return [
                {"name": "groq", "model": "groq:openai/gpt-oss-120b", "priority": 7},
                {"name": "llamacpp", "model": "llamacpp:local-model", "priority": 10},
            ]

    calls = []

    def _raw(config=None, backend=None):
        calls.append(backend)
        raw = type("Raw", (), {"client": object()})()
        return raw

    monkeypatch.setattr(loop, "LlmPool", _Pool)
    monkeypatch.setattr(llm_factory, "get_llm_backend_raw", _raw)
    monkeypatch.setattr(lazy_agent, "_cloud_key_configured", lambda backend: True)
    monkeypatch.setattr(lazy_agent, "resolve_agentic_model", _ORIGINAL_RESOLVE)
    try:
        from core.config import load_payload
    except Exception:
        load_payload = None
    if load_payload is not None:
        monkeypatch.setattr("core.config.load_payload", lambda: {"llm_backend": "llamacpp"})
    chosen = lazy_agent.resolve_agentic_model()
    assert chosen is not None
    assert calls[0] == "llamacpp"


def test_prefer_text_tools_for_local_backend(monkeypatch):
    worker = _Worker([])

    def _payload(**values):
        monkeypatch.setattr("core.config.load_payload", lambda: dict(values))

    _payload(llm_backend="llamacpp")
    assert worker._prefer_text_tools() is True
    _payload(llm_backend="groq", llm_text_tools_first=True)
    assert worker._prefer_text_tools() is True
    _payload(llm_backend="groq")
    assert worker._prefer_text_tools() is False


def test_text_tool_prompt_includes_known_credentials_and_guidance(monkeypatch):
    monkeypatch.setattr(
        "core.config.load_payload",
        lambda: {
            "username": "Administrator",
            "password": "lab-pass",
            "domain": "redlab.local",
            "loop_lazymode_creds_in_prompt": True,
        },
    )
    worker = _Worker([])
    prompt = worker._text_tool_prompt(
        _Intent(),
        "10.0.0.5",
        ["COMMAND: nmap -p445 10.0.0.5\nOUTPUT: 445/tcp open"],
        2,
        6,
        context="Recent facts: credential Administrator:DomainAdminPassword.",
    )
    assert "Administrator:DomainAdminPassword" in prompt
    assert "Known credentials:" not in prompt
    assert "Administrator:lab-pass" not in prompt
    assert "secret_available=password" in prompt
    assert "one confirming scan is enough" in prompt
    assert "Do not repeat a full-port scan" in prompt


def test_parse_text_tool_supports_fact_and_finding_writes():
    fact = wa._parse_text_tool('{"tool": "record_fact", "text": "445 open, signing disabled"}')
    assert fact["tool"] == "record_fact"
    finding = wa._parse_text_tool(
        '{"tool": "report_finding", "summary": "SMB signing disabled", "severity": "high", "evidence": "nmap"}'
    )
    assert finding["tool"] == "report_finding"
    assert finding["severity"] == "high"


def test_text_tool_loop_records_fact_and_finding(monkeypatch):
    worker = _Worker(
        [
            json.dumps({"tool": "run_command", "command": "nmap -p445 10.0.0.5"}),
            json.dumps({"tool": "record_fact", "text": "445 open, signing disabled"}),
            json.dumps(
                {
                    "tool": "report_finding",
                    "summary": "SMB signing disabled",
                    "severity": "high",
                    "evidence": "SMB signing disabled",
                }
            ),
            json.dumps({"tool": "finish", "summary": "SMB signing is disabled"}),
        ]
    )
    monkeypatch.setattr("modules.lazy_loop.LlmPool", lambda *a, **k: worker._pool)
    outcome = {"facts": 0, "findings": 0, "state": "done"}
    claimed = worker._text_tool_try(
        _Intent(),
        outcome,
        [],
        executor=None,
        budget=_Budget(),
        intercept=None,
        retry_state={"model_errors": 0},
    )
    assert claimed is True
    assert outcome["facts"] >= 2
    assert outcome["findings"] == 1
    assert any(node["kind"] == "finding" for node in worker.graph.nodes)


def test_text_tool_prompt_is_structured_with_verb_summaries(monkeypatch):
    monkeypatch.setattr("core.config.load_payload", lambda: {})
    worker = _Worker([])
    prompt = worker._text_tool_prompt(_Intent(), "10.0.0.5", [], 1, 4, context="ctx")
    for section in ("# Tools", "# Example", "# Rules", "# Available commands", "# Environment"):
        assert section in prompt
    assert "Turn 1/4. Next decision JSON:" in prompt
    catalog = prompt.split("# Available commands", 1)[1].split("# Environment", 1)[0]
    assert any(line.startswith("- ") and ": " in line for line in catalog.splitlines())


def test_payload_int_knobs_are_bounded(monkeypatch):
    worker = _Worker([])
    monkeypatch.setattr("core.config.load_payload", lambda: {"loop_text_tool_tokens": 999999})
    assert worker._payload_int("loop_text_tool_tokens", 1200, 256, 4096) == 4096
    monkeypatch.setattr("core.config.load_payload", lambda: {"loop_text_tool_tokens": 1})
    assert worker._payload_int("loop_text_tool_tokens", 1200, 256, 4096) == 256
    monkeypatch.setattr("core.config.load_payload", lambda: {})
    assert worker._payload_int("loop_text_tool_tokens", 1200, 256, 4096) == 1200


def test_command_catalog_ranks_credential_dump_verbs():
    catalog = wa.WorkerAgenticMixin._command_catalog_for_prompt(object(), "dump credentials from the target")
    names = [line[2:].split(":", 1)[0] for line in catalog.splitlines() if line.startswith("- ")]
    assert "secretsdump" in names
    if "rpcdump" in names:
        assert names.index("secretsdump") < names.index("rpcdump")


def test_extract_llm_commands_reads_fenced_array_inside_prose():
    reply = 'Next probes:\n```json\n[{"command": "nmap -sT 10.0.0.5", "reason": "recon"}]\n```'
    assert wa._extract_llm_commands(reply) == ["nmap -sT 10.0.0.5"]


def test_parse_text_tool_accepts_fenced_array_in_prose():
    reply = 'Next step:\n```json\n[{"command": "nmap -sT 10.0.0.5", "reason": "recon"}]\n```'
    parsed = wa._parse_text_tool(reply)
    assert parsed == {"tool": "run_command", "command": "nmap -sT 10.0.0.5", "why": ""}


def test_parse_text_tool_preserves_surface_and_blocks_unsafe_shell(monkeypatch):
    parsed = wa._parse_text_tool(
        '{"tool": "run_command", "surface": "shell", "command": "nmap -sV 10.0.0.5", "why": "recon"}'
    )
    assert parsed["surface"] == "shell"
    worker = _Worker(
        [
            json.dumps(
                {
                    "tool": "run_command",
                    "surface": "shell",
                    "command": "nmap 10.0.0.5; id",
                    "why": "bad",
                }
            ),
            json.dumps({"tool": "finish", "summary": "done"}),
        ]
    )
    monkeypatch.setattr("modules.lazy_loop.LlmPool", lambda *a, **k: worker._pool)
    outcome = {"facts": 0, "state": "done"}
    claimed = worker._text_tool_try(
        _Intent(),
        outcome,
        [],
        executor=None,
        budget=_Budget(),
        intercept=None,
        retry_state={"model_errors": 0},
    )
    assert claimed is False
    assert worker.executed == []
    assert any("surface" in row["text"] or "shell syntax" in row["text"] for row in worker.activity.rows)


def test_text_tool_allows_adaptive_retries_with_new_arguments(monkeypatch):
    """A previous attempt in the same intent must not block refined probes."""
    worker = _Worker(
        [
            json.dumps({"tool": "run_command", "surface": "shell", "command": "nmap -sV -p 445 10.0.0.5", "why": "banner"}),
            json.dumps({"tool": "run_command", "surface": "shell", "command": "nmap --script smb-os-discovery -p 445 10.0.0.5", "why": "os"}),
            json.dumps({"tool": "run_command", "surface": "shell", "command": "nxc smb 10.0.0.5 -u Administrator -p pw", "why": "auth"}),
            json.dumps({"tool": "run_command", "surface": "shell", "command": "nxc ldap 10.0.0.5 -u Administrator -p pw -d redlab.local", "why": "ldap"}),
            json.dumps({"tool": "finish", "summary": "done"}),
        ]
    )
    monkeypatch.setattr("modules.lazy_loop.LlmPool", lambda *a, **k: worker._pool)
    outcome = {"facts": 0, "state": "done"}
    claimed = worker._text_tool_try(
        _Intent(),
        outcome,
        [],
        executor=None,
        budget=_Budget(),
        intercept=None,
        retry_state={"model_errors": 0},
    )
    assert claimed is True
    assert len(worker.executed) == 4
    assert worker.executed[0] != worker.executed[1]
    assert "nxc ldap" in worker.executed[-1]
    assert not any("skipped already-attempted family" in row["text"] for row in worker.activity.rows)
