"""Command scope extraction: URLs yield their host, CIDRs stay networks."""

from __future__ import annotations

from core.command_scope import command_scope_refusal, extract_scope_targets


class TestExtractScopeTargets:
    def test_url_host_is_extracted_not_the_url(self):
        hosts, networks = extract_scope_targets("curl -s http://10.0.0.5/x?y=1")
        assert hosts == ["10.0.0.5"]
        assert networks == []

    def test_hostname_url_is_extracted(self):
        hosts, _ = extract_scope_targets("wget https://dc01.redlab.local/stage.ps1")
        assert hosts == ["dc01.redlab.local"]

    def test_cidr_stays_a_network_and_drops_the_base_host(self):
        hosts, networks = extract_scope_targets("nmap -sV 10.0.0.0/24")
        assert networks == ["10.0.0.0/24"]
        assert hosts == []

    def test_plain_ips_and_versions_do_not_collide(self):
        hosts, networks = extract_scope_targets("run 10.1.2.3 then read v1.2.3.4.txt")
        assert "10.1.2.3" in hosts
        assert networks == []

    def test_trailing_punctuation_is_not_part_of_the_host(self):
        hosts, _ = extract_scope_targets("connect http://10.0.0.7/payload),")
        assert hosts == ["10.0.0.7"]


class TestCommandScopeRefusal:
    def test_in_scope_host_is_allowed(self):
        seen: list[str] = []

        def check_host(host: str) -> str:
            seen.append(host)
            return "" if host == "10.0.0.5" else f"scope denied: {host}"

        assert command_scope_refusal("curl http://10.0.0.5/x", check_host, lambda n: "") == ""
        assert seen == ["10.0.0.5"]

    def test_network_is_checked_before_the_base_host(self):
        calls: list[tuple[str, str]] = []

        def check_host(host: str) -> str:
            calls.append(("host", host))
            return ""

        def check_network(network: str) -> str:
            calls.append(("network", network))
            return "scope network denied"

        refusal = command_scope_refusal("nmap 10.0.0.0/24", check_host, check_network)
        assert "network" in refusal
        assert calls == [("network", "10.0.0.0/24")]

    def test_host_checker_exception_fails_closed(self):
        def boom(_host: str) -> str:
            raise RuntimeError("policy store unreadable")

        refusal = command_scope_refusal("curl http://10.0.0.5/x", boom, lambda n: "")
        assert "scope check failed" in refusal

    def test_plain_allow_when_nothing_host_like(self):
        assert command_scope_refusal("echo hello", lambda h: "denied", lambda n: "denied") == ""


class TestPayloadScopeRefusal:
    def _payload(self, monkeypatch, data: dict) -> None:
        import core.config

        monkeypatch.setattr(core.config, "load_payload", lambda *a, **k: dict(data))

    def test_target_outside_scope_is_refused(self, monkeypatch):
        from core.command_scope import payload_scope_refusal

        self._payload(monkeypatch, {"scope": ["10.0.0.5"], "scope_enforcement": "enforce"})
        assert "not authorized" in payload_scope_refusal("curl http://10.9.9.9/x")

    def test_in_scope_target_is_allowed(self, monkeypatch):
        from core.command_scope import payload_scope_refusal

        self._payload(monkeypatch, {"scope": ["10.0.0.5"], "scope_enforcement": "enforce"})
        assert payload_scope_refusal("curl http://10.0.0.5/x") == ""

    def test_denylist_wins_over_allowlist(self, monkeypatch):
        from core.command_scope import payload_scope_refusal

        self._payload(
            monkeypatch,
            {"scope": ["10.0.0.0/24"], "scope_deny": ["10.0.0.5"], "scope_enforcement": "enforce"},
        )
        assert "denied" in payload_scope_refusal("curl http://10.0.0.5/x")

    def test_enforcement_off_allows_anything(self, monkeypatch):
        from core.command_scope import payload_scope_refusal

        self._payload(monkeypatch, {"scope": ["10.0.0.5"], "scope_enforcement": "off"})
        assert payload_scope_refusal("curl http://10.9.9.9/x") == ""

    def test_unreadable_payload_fails_closed(self, monkeypatch):
        import core.config
        from core.command_scope import payload_scope_refusal

        def _boom(*_a, **_k):
            raise RuntimeError("payload unreadable")

        monkeypatch.setattr(core.config, "load_payload", _boom)
        assert "scope check unavailable" in payload_scope_refusal("id")


class TestBuildScopeAuthorizer:
    def test_payload_callback_refuses_out_of_scope_host(self):
        from core.command_scope import build_scope_authorizer

        authorize = build_scope_authorizer({"scope": ["10.0.0.5"], "scope_enforcement": "enforce"})
        assert "not authorized" in authorize("curl http://10.9.9.9/x")

    def test_scope_checker_callback_is_reused(self):
        from core.command_scope import build_scope_authorizer

        authorize = build_scope_authorizer(
            {"scope_enforcement": "enforce"},
            lambda _cmd, target="", force_offensive=False: target == "10.0.0.5",
        )
        assert authorize("nmap 10.0.0.5") == ""
        assert "scope denied" in authorize("nmap 10.9.9.9")
