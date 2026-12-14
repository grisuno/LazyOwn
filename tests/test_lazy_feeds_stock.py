"""Contract tests for the feed-backed exploit stock."""

from __future__ import annotations

import pytest

from modules.atomic_exploit.parser import ExploitSpec
from modules.lazy_feeds import stock, store


@pytest.fixture()
def feed_home(tmp_path, monkeypatch):
    """Seed stock artefacts in a temp feed home and reset the caches."""
    monkeypatch.setattr(store, "FEED_DIR", tmp_path / "feeds")
    monkeypatch.setattr(stock, "_ROW_CACHE", {"stamp": None, "rows": None})
    monkeypatch.setattr(stock, "_INDEX_CACHE", {"stamp": None, "index": None})
    monkeypatch.setattr(stock, "_RESOLVED", {})
    store.save_rows(
        "kev",
        [{"cve": "CVE-2007-2447", "vendor": "Samba", "product": "Samba", "name": "Samba RCE"}],
    )
    store.save_rows(
        "metasploit",
        [
            {
                "cve": "CVE-2007-2447",
                "fullname": "exploit/multi/samba/usermap_script",
                "title": "Samba usermap",
                "path": "exploit/multi/samba/usermap_script.rb",
                "kind": "exploit",
                "platform": "linux",
                "rank": 6,
                "rank_name": "Excellent",
                "rport": 139,
                "author": "hdm",
                "date": "2007-05-14",
                "url": "https://github.com/rapid7/metasploit-framework/blob/master/modules/exploits/multi/samba/usermap_script.rb",
                "raw_url": "",
                "arch": "cmd",
                "targets": [],
            }
        ],
    )
    store.save_rows(
        "nuclei",
        [
            {
                "cve": "CVE-2021-44228",
                "template": "CVE-2021-44228",
                "name": "Log4j RCE",
                "severity": "critical",
                "cvss": 10.0,
                "description": "d",
                "path": "http/cves/2021/CVE-2021-44228.yaml",
                "url": "",
                "raw_url": "",
            }
        ],
    )
    store.save_rows(
        "pocgithub",
        [{"cve": "CVE-2021-44228", "repo": "owner/log4j-poc", "url": "https://github.com/owner/log4j-poc", "author": "owner", "cve_date": ""}],
    )
    store.save_rows(
        "nvd",
        [
            {
                "cve": "CVE-2021-44228",
                "description": "Log4j RCE",
                "cvss": 10.0,
                "severity": "critical",
                "cwes": ["CWE-502"],
                "products": [{"vendor": "apache", "product": "log4j", "ranges": []}],
            }
        ],
    )
    return tmp_path / "feeds"


SMB_SERVICES = [{"name": "smb", "product": "Samba", "version": "3.0.20", "port": "139"}]
HTTP_SERVICES = [{"name": "http", "product": "Apache Log4j", "version": "2.14.1", "port": "8080"}]


class TestStockSpecs:
    def test_metasploit_row_becomes_runnable_spec(self, feed_home) -> None:
        specs = stock.stock_specs(SMB_SERVICES)
        assert len(specs) == 1
        spec = next(iter(specs.values()))
        assert spec.id.startswith("feed_metasploit_")
        assert spec.cve == "CVE-2007-2447"
        assert spec.probe_only is False
        assert spec.exec_shell_port == 139
        assert "msfconsole" in spec.requires_binaries
        assert "use exploit/multi/samba/usermap_script" in spec.commands[0].run
        assert "{rhost}" in spec.commands[0].run
        assert "samba" in spec.products

    def test_ids_are_stable(self, feed_home) -> None:
        first = next(iter(stock.stock_specs(SMB_SERVICES)))
        second = next(iter(stock.stock_specs(SMB_SERVICES)))
        assert first == second

    def test_nuclei_row_is_a_detection_spec(self, feed_home) -> None:
        specs = stock.stock_specs(HTTP_SERVICES)
        spec = next(spec for spec in specs.values() if spec.source == "feed:nuclei")
        assert spec.id.startswith("feed_nuclei_")
        assert spec.commands[0].run == "nuclei -target {rhost} -id CVE-2021-44228 -silent -no-color"
        assert spec.severity == "critical"

    def test_poc_row_is_review_only(self, feed_home) -> None:
        specs = stock.stock_specs(HTTP_SERVICES)
        poc = next(spec for spec in specs.values() if spec.source == "feed:pocgithub")
        assert poc.probe_only is True
        assert poc.commands[0].run.startswith("git clone --depth 1 https://github.com/owner/log4j-poc")

    def test_no_hints_no_spec(self, feed_home) -> None:
        store.save_rows("pocgithub", [{"cve": "CVE-1999-0001", "repo": "x", "url": "https://github.com/x/y"}])
        stock._ROW_CACHE.update({"stamp": stock._artefact_stamp(), "rows": None})
        specs = stock.stock_specs([{"name": "ftp", "product": "vsftpd", "version": "2.3", "port": "21"}])
        assert all(spec.cve != "CVE-1999-0001" for spec in specs.values())

    def test_merged_specs_never_overwrites_curated(self, feed_home) -> None:
        curated = ExploitSpec(id="curated_one", confidence=0.9, services=["smb"])
        merged = stock.merged_specs({"curated_one": curated}, SMB_SERVICES)
        assert merged["curated_one"] is curated
        assert any(key.startswith("feed_") for key in merged)


class TestResolveAndStage:
    def test_resolve_spec_round_trips(self, feed_home) -> None:
        spec = next(iter(stock.stock_specs(SMB_SERVICES).values()))
        resolved = stock.resolve_spec(spec.id)
        assert resolved is not None
        assert resolved.id == spec.id
        assert resolved.commands[0].run == spec.commands[0].run

    def test_resolve_unknown_and_non_feed_ids(self, feed_home) -> None:
        assert stock.resolve_spec("feed_nope_123") is None
        assert stock.resolve_spec("vsftpd_backdoor") is None

    def test_stage_dry_run_lists_commands_without_executing(self, feed_home, monkeypatch) -> None:
        spec = next(iter(stock.stock_specs(SMB_SERVICES).values()))
        calls = []
        monkeypatch.setattr("core.safe_exec.safe_run_shell", lambda *a, **k: calls.append(a))
        result = stock.stage(spec.id)
        assert result["ok"] is True
        assert result["executed"] is False
        assert result["commands"] == [spec.commands[0].run]
        assert calls == []

    def test_stage_run_executes_commands(self, feed_home, monkeypatch) -> None:
        spec = next(iter(stock.stock_specs(SMB_SERVICES).values()))

        class Proc:
            stdout = "done"
            stderr = ""

        calls = []
        monkeypatch.setattr("core.safe_exec.safe_run_shell", lambda command, **k: (calls.append(command), Proc())[1])
        result = stock.stage(spec.id, run=True)
        assert result["executed"] is True
        assert calls == [spec.commands[0].run]
        assert result["output"] == "done"

    def test_stage_unknown_id(self, feed_home) -> None:
        result = stock.stage("feed_nope_123")
        assert result["ok"] is False


class MatchSpec:
    def test_spec_matches_its_service_and_product(self, feed_home) -> None:
        from modules.atomic_exploit.ranking import match_score

        spec = next(iter(stock.stock_specs(SMB_SERVICES).values()))
        assert match_score(spec, "smb", "Samba", "3.0.20", os_hint="linux") > 0
        assert match_score(spec, "http", "nginx", "1.2", os_hint="linux") == 0


class TestEngineSeams:
    def test_execution_resolves_feed_spec(self, feed_home) -> None:
        from modules.exploit_engine.execution import _catalogue_spec

        spec = next(iter(stock.stock_specs(SMB_SERVICES).values()))
        resolved = _catalogue_spec(spec.id)
        assert resolved is not None
        assert resolved.id == spec.id

    def test_atomic_rank_includes_stock(self, feed_home) -> None:
        from modules.atomic_exploit.ranking import rank

        rows = rank([{"name": "smb", "product": "Samba", "version": "3.0.20", "port": "139"}])
        assert any(str(row["id"]).startswith("feed_") for row in rows)

    def test_bridge_resolves_feed_spec(self, feed_home) -> None:
        from modules.atomic_exploit_bridge import _resolve_spec_id

        spec = next(iter(stock.stock_specs(SMB_SERVICES).values()))
        resolved = _resolve_spec_id(spec.id)
        assert resolved is not None
        assert resolved.id == spec.id
