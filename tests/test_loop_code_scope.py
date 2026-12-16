"""Tests for the code-mode scope gate."""

from __future__ import annotations

from modules.loop import code_scope


class _Store:
    """Task store stub exposing only the scope record."""

    def __init__(self, scope: list[dict]) -> None:
        self.scope = scope

    def get(self, task_id: str) -> dict:
        return {"task_id": task_id, "scope": self.scope}


_SCOPE = [{"kind": "ip", "value": "192.168.56.10"}]


def test_extract_hosts_finds_ipv4_and_url_hosts() -> None:
    script = (
        'TARGET = "192.168.56.10"\n'
        'stage = "http://192.168.56.1:4444/s"\n'
        'api = "https://app.example.com/a"\n'
        'again = "192.168.56.1"\n'
    )
    assert code_scope.extract_hosts(script) == ["192.168.56.1", "app.example.com", "192.168.56.10"]


def test_extract_hosts_ignores_junk_and_versions() -> None:
    script = 'version = "1.2.3"\nlib = "v1.2.3.4.5"\nbad = "999.1.1.1"\nname = "not a host!"\n'
    assert code_scope.extract_hosts(script) == []


def test_extract_hosts_is_capped() -> None:
    script = "\n".join(f'host{i} = "10.0.{i // 250}.{i % 250 + 1}"' for i in range(code_scope.MAX_HOSTS + 10))
    assert len(code_scope.extract_hosts(script)) == code_scope.MAX_HOSTS


def test_out_of_scope_hosts_denies_foreign_targets() -> None:
    script = 'probe("192.168.122.59")\nprobe("192.168.56.10")'
    assert code_scope.out_of_scope_hosts("t0001", _Store(_SCOPE), script) == ["192.168.122.59"]


def test_out_of_scope_hosts_allows_local_and_operator_endpoint() -> None:
    script = 'a = "127.0.0.1"\nb = "localhost"\nc = "http://192.168.56.1:4444/cb"\nd = "192.168.56.10"'
    assert code_scope.out_of_scope_hosts("t0001", _Store(_SCOPE), script, {"lhost": "192.168.56.1"}) == []


def test_out_of_scope_hosts_fails_closed() -> None:
    class Broken:
        def get(self, task_id: str) -> dict:
            raise RuntimeError("corrupt store")

    assert code_scope.out_of_scope_hosts("t0001", Broken(), 'x = "10.1.1.1"') == [code_scope.SCOPE_CHECK_ERROR_HOST]
