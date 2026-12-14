"""Contract tests for CVE/CWE/ATT&CK/version intelligence fusion."""

from __future__ import annotations

import pytest

from modules.lazy_feeds import intel, stock, store


@pytest.fixture()
def feed_home(tmp_path, monkeypatch):
    """Seed intel artefacts in a temp feed home and reset the caches."""
    monkeypatch.setattr(store, "FEED_DIR", tmp_path / "feeds")
    monkeypatch.setattr(intel, "_CACHE", {})
    monkeypatch.setattr(stock, "_ROW_CACHE", {"stamp": None, "rows": None})
    monkeypatch.setattr(stock, "_INDEX_CACHE", {"stamp": None, "index": None})
    monkeypatch.setattr(stock, "_RESOLVED", {})
    store.save_rows(
        "kev",
        [
            {
                "cve": "CVE-2021-44228",
                "vendor": "Apache",
                "product": "Log4j2",
                "name": "Apache Log4j2 RCE",
                "date_added": "2021-12-10T00:00:00",
                "due": "2021-12-24T00:00:00",
                "action": "Patch",
                "ransomware": "Known",
                "notes": "",
            }
        ],
    )
    store.save_rows("epss", [{"cve": "CVE-2021-44228", "epss": 0.97, "percentile": 0.99}])
    store.save_rows(
        "nvd",
        [
            {
                "cve": "CVE-2021-44228",
                "description": "Log4j RCE",
                "published": "2021-12-10T10:15:09",
                "modified": "",
                "status": "Analyzed",
                "cvss": 10.0,
                "cvss_vector": "CVSS:3.1/AV:N",
                "severity": "critical",
                "cwes": ["CWE-502"],
                "products": [
                    {
                        "vendor": "apache",
                        "product": "log4j",
                        "ranges": [
                            {
                                "criteria": "cpe:2.3:a:apache:log4j:*",
                                "version": "*",
                                "start_including": "2.0.0",
                                "start_excluding": "",
                                "end_including": "",
                                "end_excluding": "2.15.0",
                            }
                        ],
                    }
                ],
                "refs": [],
            }
        ],
    )
    store.save_rows(
        "mitre",
        [
            {
                "kind": "cwe",
                "id": 502,
                "name": "Deserialization of Untrusted Data",
                "abstraction": "Base",
                "description": "The product deserializes untrusted data.",
                "mitigations": [{"phase": "Implementation", "description": "Use safe formats."}],
                "detection": [],
                "capec": [66],
            },
            {
                "kind": "capec",
                "id": 66,
                "name": "SQL Injection",
                "description": "d",
                "attack": ["T1190"],
            },
        ],
    )
    store.save_rows(
        "attack",
        [
            {
                "kind": "technique",
                "id": "T1190",
                "name": "Exploit Public-Facing Application",
                "domain": "enterprise",
                "tactics": ["initial-access"],
                "platforms": ["Linux"],
                "description": "d",
                "detection": "det",
                "url": "https://attack.mitre.org/techniques/T1190",
                "sub": False,
                "mitigations": [{"id": "M1010", "name": "Mitigation", "description": "m", "how": "h"}],
            },
            {
                "kind": "kev_mapping",
                "cve": "CVE-2021-44228",
                "technique": "T1190",
                "mapping_type": "episodic",
                "comment": "c",
            },
        ],
    )
    store.save_rows(
        "vulhub",
        [
            {
                "cve": "CVE-2017-5638",
                "app": "struts2",
                "path": "struts2/CVE-2017-5638",
                "url": "https://github.com/vulhub/vulhub/tree/master/struts2/CVE-2017-5638",
                "readme_url": "https://raw.githubusercontent.com/vulhub/vulhub/master/struts2/CVE-2017-5638/README.md",
            }
        ],
    )
    store.save_rows(
        "exploitdb",
        [
            {
                "cve": "CVE-2021-44228",
                "edb_id": "50592",
                "file": "linux/remote/50592.py",
                "title": "Log4j RCE",
                "date": "",
                "author": "a",
                "kind": "remote",
                "platform": "linux",
                "port": 0,
                "verified": True,
                "tags": "log4j",
                "url": "https://www.exploit-db.com/exploits/50592",
                "raw_url": "https://gitlab.com/exploit-database/exploitdb/-/raw/main/linux/remote/50592.py",
            }
        ],
    )
    return tmp_path / "feeds"


class TestCveIntel:
    def test_fuses_every_feed(self, feed_home) -> None:
        record = intel.cve_intel("cve-2021-44228")
        assert record["cve"] == "CVE-2021-44228"
        assert record["kev"]["product"] == "Log4j2"
        assert record["epss"]["epss"] == 0.97
        assert record["nvd"]["cvss"] == 10.0
        assert record["cwes"] == ["CWE-502"]
        assert record["cwe_details"][0]["id"] == 502
        assert [row["id"] for row in record["capec"]] == [66]
        assert "T1190" in record["techniques"]
        assert record["exploits"]["exploitdb"]
        assert record["stock_ids"]
        assert record["heat"] == "hot"

    def test_invalid_id_reports_error(self, feed_home) -> None:
        record = intel.cve_intel("nope")
        assert record["cve"] == ""
        assert "error" in record

    def test_render_sections(self, feed_home) -> None:
        from modules.lazy_feeds import render

        text = render.render_intel(intel.cve_intel("CVE-2021-44228"))
        assert "CVE-2021-44228" in text
        assert "[evidence]" in text
        assert "[exploits]" in text
        assert "[next commands]" in text


class TestExplain:
    def test_cwe_record_with_capec_and_commands(self, feed_home) -> None:
        record = intel.explain("CWE-502")
        assert record["cwe"]["name"] == "Deserialization of Untrusted Data"
        assert record["capec"][0]["id"] == 66
        assert "T1190" in record["techniques"]
        assert record["commands"] == ["lazy_poc list"]

    def test_by_keyword(self, feed_home) -> None:
        assert intel.explain("deserialization")["cwe"]["id"] == 502

    def test_unknown(self, feed_home) -> None:
        assert intel.explain("CWE-99999")["cwe"] is None


class TestTechnique:
    def test_rows_mitigations_and_capec(self, feed_home) -> None:
        record = intel.technique("T1190")
        assert record["rows"][0]["name"] == "Exploit Public-Facing Application"
        assert record["mitigations"][0]["id"] == "M1010"
        assert record["capec"][0]["id"] == 66

    def test_numeric_form(self, feed_home) -> None:
        assert intel.technique("1190")["rows"]

    def test_unknown(self, feed_home) -> None:
        assert intel.technique("T9999")["rows"] == []


class TestLab:
    def test_vulhub_lab_and_command(self, feed_home) -> None:
        record = intel.lab("CVE-2017-5638")
        assert record["labs"][0]["path"] == "struts2/CVE-2017-5638"
        assert any("docker compose up -d" in command for command in record["commands"])

    def test_unknown_lab(self, feed_home) -> None:
        assert intel.lab("CVE-1999-0001")["labs"] == []


class TestVersions:
    def test_version_inside_nvd_range(self, feed_home) -> None:
        rows = intel.versions("log4j", "2.14.1")
        assert any(row["cve"] == "CVE-2021-44228" and row["source"] == "nvd" for row in rows)

    def test_version_outside_range(self, feed_home) -> None:
        rows = intel.versions("log4j", "2.16.0")
        assert all(row["cve"] != "CVE-2021-44228" for row in rows)

    def test_unknown_product(self, feed_home) -> None:
        assert intel.versions("", "1.0") == []


class TestPlaybook:
    def test_cwe_mapping(self) -> None:
        from modules.lazy_feeds import playbook

        assert playbook.commands_for_cwes(["CWE-89"]) == ["sqlmap", "lazy_poc list"]

    def test_intel_commands_include_stock_and_lab(self, feed_home) -> None:
        from modules.lazy_feeds import playbook

        record = intel.cve_intel("CVE-2021-44228")
        commands = playbook.commands_for_intel(record)
        assert any(command.startswith("atomic_exploit run --id feed_") for command in commands)

    def test_unknown_class_falls_back(self) -> None:
        from modules.lazy_feeds import playbook

        assert playbook.commands_for_cwes(["CWE-1"], "no signal") == []
