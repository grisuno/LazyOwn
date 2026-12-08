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
