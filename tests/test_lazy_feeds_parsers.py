"""Contract tests for each feed parser, driven by byte fixtures."""

from __future__ import annotations

import gzip
import io
import json
import zipfile

from modules.lazy_feeds import parsers
from modules.lazy_feeds.parsers import (
    attack,
    epss,
    exploitdb,
    kev,
    metasploit,
    mitre,
    nuclei,
    nvd,
    osv,
    pocgithub,
    vulhub,
)


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


class TestRegistry:
    def test_every_declared_parser_is_registered(self) -> None:
        assert set(parsers.names()) == {
            "attack",
            "epss",
            "exploitdb",
            "kev",
            "metasploit",
            "mitre",
            "nuclei",
            "nvd",
            "osv",
            "pocgithub",
            "vulhub",
        }


class TestKev:
    def test_rows_are_normalized_and_invalid_ids_skipped(self) -> None:
        payload = json.dumps(
            {
                "vulnerabilities": [
                    {
                        "cveID": "cve-2021-44228",
                        "vendorProject": "Apache",
                        "product": "Log4j2",
                        "vulnerabilityName": "Log4j RCE",
                        "dateAdded": "2021-12-10",
                        "dueDate": "2021-12-24",
                        "requiredAction": "Patch",
                        "knownRansomwareCampaignUse": "Known",
                        "notes": "n",
                    },
                    {"cveID": "not-a-cve", "vendorProject": "x"},
                ]
            }
        ).encode()
        rows = kev.parse([("https://x/kev.json", payload)], {})
        assert len(rows) == 1
        assert rows[0]["cve"] == "CVE-2021-44228"
        assert rows[0]["product"] == "Log4j2"
        assert rows[0]["date_added"] == "2021-12-10T00:00:00"

    def test_malformed_document_yields_no_rows(self) -> None:
        assert kev.parse([("https://x/kev.json", b"{not json")], {}) == []


class TestEpss:
    def test_gzipped_csv_is_parsed_and_deduplicated(self) -> None:
        body = (
            b"#model_version:v1,score_date:2024-01-01T00:00:00+0000\n"
            b"cve,epss,percentile\n"
            b"CVE-2021-44228,0.97,0.99\n"
            b"CVE-2021-44228,0.5,0.5\n"
            b"CVE-2022-0001,bad,0.1\n"
        )
        rows = epss.parse([("https://x/epss.csv.gz", gzip.compress(body))], {})
        assert len(rows) == 1
        assert rows[0] == {"cve": "CVE-2021-44228", "epss": 0.97, "percentile": 0.99}


class TestExploitDb:
    CSV = (
        b"id,file,description,date_published,author,type,platform,codes,port,verified,tags\n"
        b'1,exploits/linux/remote/1.c,"Samba usermap",2007-05-14,anon,remote,linux,"CVE-2007-2447;OSVDB-1",139,1,"samba"\n'
        b"2,exploits/php/webapps/2.py,No cve here,2020-01-01,anon,webapps,php,,80,0,\n"
    )

    def test_one_row_per_cve(self) -> None:
        rows = exploitdb.parse([("https://x/files_exploits.csv", self.CSV)], {})
        assert len(rows) == 1
        assert rows[0]["cve"] == "CVE-2007-2447"
        assert rows[0]["edb_id"] == "1"
        assert rows[0]["verified"] is True
        assert rows[0]["port"] == 139
        assert rows[0]["raw_url"].endswith("/exploits/linux/remote/1.c")

    def test_changed_layout_yields_no_rows(self) -> None:
        assert exploitdb.parse([("https://x/x.csv", b"a,b\n1,2\n")], {}) == []


class TestMetasploit:
    def test_module_with_cve_becomes_rows(self) -> None:
        payload = json.dumps(
            {
                "exploit/multi/samba/usermap_script": {
                    "fullname": "exploit/multi/samba/usermap_script",
                    "name": "Samba usermap",
                    "type": "exploit",
                    "platform": "linux",
                    "rank": "Excellent",
                    "rport": 139,
                    "references": ["CVE-2007-2447", "URL-https://x"],
                    "path": "/modules/exploits/multi/samba/usermap_script.rb",
                    "author": ["hdm"],
                    "disclosure_date": "2007-05-14",
                    "description": "d",
                    "arch": "cmd",
                    "targets": [{"name": "Automatic"}],
                }
            }
        ).encode()
        rows = metasploit.parse([("https://x/msf.json", payload)], {})
        assert len(rows) == 1
        assert rows[0]["cve"] == "CVE-2007-2447"
        assert rows[0]["rank"] == 6
        assert rows[0]["rport"] == 139
        assert rows[0]["url"].startswith("https://github.com/rapid7/metasploit-framework/blob/master/")


class TestNuclei:
    def test_jsonl_rows_and_non_cve_ids_skipped(self) -> None:
        payload = (
            json.dumps(
                {
                    "ID": "CVE-2021-44228",
                    "Info": {
                        "Name": "Log4j",
                        "Severity": "critical",
                        "Description": "d",
                        "Classification": {"CVSSScore": 10.0},
                    },
                    "file_path": "http/cves/2021/CVE-2021-44228.yaml",
                }
            )
            + "\n"
            + json.dumps({"ID": "exposures-config", "Info": {}, "file_path": "x.yaml"})
            + "\n"
            + "not json\n"
        ).encode()
        rows = nuclei.parse([("https://x/cves.json", payload)], {})
        assert len(rows) == 1
        assert rows[0]["severity"] == "critical"
        assert rows[0]["cvss"] == 10.0
        assert rows[0]["raw_url"].endswith("http/cves/2021/CVE-2021-44228.yaml")


class TestPocGithub:
    README = (
        b"### CVE-2026-0006 (2026-03-02)\n"
        b"- [owner/repo](https://github.com/owner/repo)\n"
        b"- [evil](https://evil.example/x)\n"
        b"### not-a-cve\n"
        b"- [x/y](https://github.com/x/y)\n"
    )

    def test_only_github_links_under_cve_headings(self) -> None:
        rows = pocgithub.parse([("https://x/README.md", self.README)], {})
        assert len(rows) == 1
        assert rows[0] == {
            "cve": "CVE-2026-0006",
            "repo": "owner/repo",
            "url": "https://github.com/owner/repo",
            "author": "owner",
            "cve_date": "2026-03-02",
        }


class TestVulhub:
    def test_two_level_cve_directories_become_labs(self) -> None:
        payload = json.dumps(
            {
                "tree": [
                    {"path": "struts2/CVE-2017-5638", "type": "tree"},
                    {"path": "struts2/CVE-2017-5638/README.md", "type": "blob"},
                    {"path": "README.md", "type": "blob"},
                    {"path": "nested/deep/CVE-2017-5638", "type": "tree"},
                ]
            }
        ).encode()
        rows = vulhub.parse([("https://x/tree.json", payload)], {})
        assert len(rows) == 1
        assert rows[0]["cve"] == "CVE-2017-5638"
        assert rows[0]["app"] == "struts2"
        assert rows[0]["readme_url"].endswith("struts2/CVE-2017-5638/README.md")


class TestNvd:
    def test_cve_with_cpe_ranges(self) -> None:
        doc = {
            "vulnerabilities": [
                {
                    "cve": {
                        "id": "CVE-2021-44228",
                        "published": "2021-12-10T10:15:09.143",
                        "lastModified": "2021-12-11T00:00:00",
                        "vulnStatus": "Analyzed",
                        "descriptions": [{"lang": "en", "value": "Log4j RCE"}],
                        "metrics": {
                            "cvssMetricV31": [
                                {
                                    "cvssData": {
                                        "baseScore": 10.0,
                                        "baseSeverity": "CRITICAL",
                                        "vectorString": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H",
                                    }
                                }
                            ]
                        },
                        "weaknesses": [{"description": [{"lang": "en", "value": "CWE-502"}]}],
                        "configurations": [
                            {
                                "nodes": [
                                    {
                                        "cpeMatch": [
                                            {
                                                "vulnerable": True,
                                                "criteria": "cpe:2.3:a:apache:log4j:2.14.1:*:*:*:*:*:*:*",
                                                "versionStartIncluding": "2.0.0",
                                                "versionEndExcluding": "2.15.0",
                                            }
                                        ]
                                    }
                                ]
                            }
                        ],
                        "references": [{"url": "https://example.com/advisory"}],
                    }
                }
            ]
        }
        rows = nvd.parse([("https://x/nvdcve-2.0-modified.json.gz", gzip.compress(json.dumps(doc).encode()))], {})
        assert len(rows) == 1
        row = rows[0]
        assert row["cve"] == "CVE-2021-44228"
        assert row["cvss"] == 10.0
        assert row["severity"] == "critical"
        assert row["cwes"] == ["CWE-502"]
        assert row["products"][0]["product"] == "log4j"
        assert row["products"][0]["ranges"][0]["end_excluding"] == "2.15.0"

    def test_split_cpe_keeps_escaped_colons(self) -> None:
        parts = nvd.split_cpe("cpe:2.3:a:vendor:product\\:name:1.0:*:*:*:*:*:*:*")
        assert parts[3] == "vendor"
        assert parts[4] == "product:name"


class TestOsv:
    def test_zip_members_become_advisories(self) -> None:
        advisory = {
            "id": "GHSA-xxxx",
            "aliases": ["CVE-2021-44228"],
            "summary": "s",
            "details": "d",
            "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N"}],
            "affected": [
                {
                    "package": {"name": "log4j-core", "ecosystem": "Maven"},
                    "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "2.0.0"}, {"fixed": "2.15.0"}]}],
                    "versions": ["2.14.1"],
                }
            ],
        }
        payload = _zip({"GHSA-xxxx.json": json.dumps(advisory).encode()})
        rows = osv.parse([("https://x/Maven/all.zip", payload)], {})
        assert len(rows) == 1
        assert rows[0]["cves"] == ["CVE-2021-44228"]
        assert rows[0]["affected"][0]["package"] == "log4j-core"
        assert rows[0]["affected"][0]["ranges"][0]["events"][1]["fixed"] == "2.15.0"

    def test_bad_zip_yields_no_rows(self) -> None:
        assert osv.parse([("https://x/PyPI/all.zip", b"not a zip")], {}) == []


class TestMitre:
    CWE_CSV = (
        b"'CWE-ID,Name,Weakness Abstraction,Description,Extended Description,Alternate Terms,"
        b"Common Consequences,Detection Methods,Potential Mitigations,Observed Examples,"
        b"Applicable Platforms,Related Attack Patterns,Likelihood of Exploit\n"
        b'89,SQL Injection,Base,"The product constructs SQL from input",ext,,'
        b'"::SCOPE:Confidentiality:IMPACT:Read Application Data::",'
        b'"::METHOD:Automated Static Analysis:DESCRIPTION:Check queries::",'
        b'"::PHASE:Implementation:STRATEGY:Parameterization:DESCRIPTION:Use prepared statements::",'
        b',,"::66::",High\n'
    )
    CAPEC_CSV = (
        b"ID,Name,Description,Likelihood Of Attack,Typical Severity,Execution Flow,"
        b"Prerequisites,Skills Required,Mitigations,Example Instances,Taxonomy Mappings\n"
        b'66,SQL Injection,"An attacker injects SQL",High,High,'
        b'"::STEP:1:PHASE:Explore:DESCRIPTION:Probe:TECHNIQUE:Send quotes::",'
        b"::The target accepts input::,::Ability to send requests::,"
        b"::Use parameterized queries::,::A login form::,"
        b'"::TAXONOMY NAME:ATTACK:ENTRY ID:1190:ENTRY NAME:Exploit Public-Facing Application::"\n'
    )

    def test_packed_cells_split_on_key_boundaries(self) -> None:
        cell = "::PHASE:Architecture and Design:STRATEGY:Parameterization:DESCRIPTION:Use structured mechanisms: e.g. prepared statements.::PHASE:Implementation:PHASE:Operation:DESCRIPTION:Validate.::"
        value = mitre.to_json(mitre.records(cell, ["PHASE", "STRATEGY", "DESCRIPTION"]), ["PHASE"])
        assert value[0]["strategy"] == "Parameterization"
        assert value[0]["description"] == "Use structured mechanisms: e.g. prepared statements."
        assert value[1]["phase"][1] == "Operation"

    def test_cwe_and_capec_rows(self) -> None:
        rows = mitre.parse(
            [
                ("https://cwe.mitre.org/data/csv/1000.csv.zip", _zip({"1000.csv": self.CWE_CSV})),
                ("https://capec.mitre.org/data/csv/1000.csv.zip", _zip({"1000.csv": self.CAPEC_CSV})),
            ],
            {},
        )
        kinds = {row["kind"] for row in rows}
        assert kinds == {"cwe", "capec"}
        cwe = next(row for row in rows if row["kind"] == "cwe")
        assert cwe["id"] == 89
        assert cwe["capec"] == [66]
        capec = next(row for row in rows if row["kind"] == "capec")
        assert capec["attack"] == ["T1190"]


class TestAttack:
    STIX = {
        "type": "bundle",
        "objects": [
            {
                "type": "attack-pattern",
                "id": "attack-pattern--1",
                "name": "Exploit Public-Facing Application",
                "description": "desc",
                "external_references": [
                    {"source_name": "mitre-attack", "external_id": "T1190", "url": "https://attack.mitre.org/T1190"}
                ],
                "kill_chain_phases": [{"phase_name": "initial-access"}],
                "x_mitre_platforms": ["Linux"],
                "x_mitre_is_subtechnique": False,
            },
            {
                "type": "course-of-action",
                "id": "course-of-action--1",
                "name": "Mitigation",
                "description": "m",
                "external_references": [{"source_name": "mitre-attack", "external_id": "M1010"}],
            },
            {
                "type": "relationship",
                "relationship_type": "mitigates",
                "source_ref": "course-of-action--1",
                "target_ref": "attack-pattern--1",
                "description": "how",
            },
        ],
    }

    def test_stix_techniques_and_ctid_mappings(self) -> None:
        ctid = {"mapping_objects": [{"capability_id": "CVE-2021-44228", "attack_object_id": "T1190", "mapping_type": "episodic", "comments": "c"}]}
        rows = attack.parse(
            [
                ("https://x/enterprise-attack.json", json.dumps(self.STIX).encode()),
                ("https://x/kev-enterprise.json", json.dumps(ctid).encode()),
            ],
            {},
        )
        technique = next(row for row in rows if row["kind"] == "technique")
        assert technique["id"] == "T1190"
        assert technique["domain"] == "enterprise"
        assert technique["tactics"] == ["initial-access"]
        assert technique["mitigations"][0]["id"] == "M1010"
        mapping = next(row for row in rows if row["kind"] == "kev_mapping")
        assert mapping["cve"] == "CVE-2021-44228"
        assert mapping["technique"] == "T1190"
