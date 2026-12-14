"""Contract tests for the feed catalogue schema and endpoint expansion."""

from __future__ import annotations

import pytest

from modules.lazy_feeds import parsers, registry
from modules.lazy_feeds.spec import FeedSpecError, expand_endpoints, parse_feed

EXPECTED_FEEDS = {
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


class TestExpandEndpoints:
    def test_static_endpoint_passes_through(self) -> None:
        assert expand_endpoints(["https://example.com/feed.json"], {}) == ["https://example.com/feed.json"]

    def test_csv_param_expands_to_one_url_per_value(self) -> None:
        urls = expand_endpoints(
            ["https://nvd.nist.gov/feeds/json/cve/2.0/nvdcve-2.0-{years}.json.gz"],
            {"years": "modified,recent"},
        )
        assert urls == [
            "https://nvd.nist.gov/feeds/json/cve/2.0/nvdcve-2.0-modified.json.gz",
            "https://nvd.nist.gov/feeds/json/cve/2.0/nvdcve-2.0-recent.json.gz",
        ]

    def test_list_param_expands(self) -> None:
        urls = expand_endpoints(["https://x.example/{ecosystems}/all.zip"], {"ecosystems": ["PyPI", "npm"]})
        assert urls == ["https://x.example/PyPI/all.zip", "https://x.example/npm/all.zip"]

    def test_missing_param_skips_template(self) -> None:
        assert expand_endpoints(["https://x.example/{ecosystems}/all.zip"], {}) == []

    def test_placeholder_values_are_percent_encoded(self) -> None:
        urls = expand_endpoints(["https://x.example/{ecosystems}/all.zip"], {"ecosystems": "GitHub Actions"})
        assert urls == ["https://x.example/GitHub%20Actions/all.zip"]

    def test_invalid_urls_are_skipped(self) -> None:
        assert expand_endpoints(["ftp://x.example/a"], {}) == []
        assert expand_endpoints(["https://x.example/a b"], {}) == []

    def test_query_string_endpoint_is_valid(self) -> None:
        url = "https://api.github.com/repos/vulhub/vulhub/git/trees/master?recursive=1"
        assert expand_endpoints([url], {}) == [url]


class TestParseFeed:
    def test_non_feed_addon_returns_none(self) -> None:
        assert parse_feed({"name": "nmap", "tool": {}}) is None

    def test_minimal_feed(self) -> None:
        spec = parse_feed(
            {
                "name": "cve_kev",
                "tool": {"name": "CISA KEV"},
                "feed": {
                    "parser": "kev",
                    "endpoints": ["https://example.com/kev.json"],
                    "contributes": ["vuln_intel"],
                },
            }
        )
        assert spec is not None
        assert spec.name == "kev"
        assert spec.title == "CISA KEV"
        assert spec.ttl_sec == 86_400
        assert spec.enabled is True

    def test_invalid_name_rejected(self) -> None:
        with pytest.raises(FeedSpecError):
            parse_feed({"name": "Bad Name!", "feed": {"endpoints": ["https://example.com/x"]}})

    def test_invalid_endpoint_rejected(self) -> None:
        with pytest.raises(FeedSpecError):
            parse_feed({"name": "cve_x", "feed": {"endpoints": ["javascript:alert(1)"]}})

    def test_ttl_and_byte_cap_are_clamped(self) -> None:
        spec = parse_feed(
            {
                "name": "cve_x",
                "feed": {"ttl_sec": 1, "max_bytes": 1, "endpoints": ["https://example.com/x"]},
            }
        )
        assert spec is not None
        assert spec.ttl_sec == 60
        assert spec.max_bytes == 1 << 20


class TestRepositoryCatalogue:
    def test_every_feed_is_declared(self) -> None:
        feeds = registry.load_all(force=True)
        assert set(feeds) == EXPECTED_FEEDS

    def test_every_feed_has_a_registered_parser(self) -> None:
        for name, spec in registry.load_all(force=True).items():
            assert parsers.get(spec.parser) is not None, name

    def test_every_feed_is_enabled_with_endpoints(self) -> None:
        for name, spec in registry.load_all(force=True).items():
            assert spec.enabled, name
            assert spec.endpoints, name
            assert spec.endpoint_urls(), name

    def test_exploit_bearing_feeds_are_marked_stock(self) -> None:
        feeds = registry.load_all(force=True)
        for name in ("exploitdb", "metasploit", "nuclei", "pocgithub", "vulhub"):
            assert feeds[name].stock, name
        for name in ("kev", "epss", "nvd", "osv", "mitre", "attack"):
            assert not feeds[name].stock, name

    def test_get_normalizes_cve_prefix(self) -> None:
        assert registry.get("cve_kev") is not None
        assert registry.get("KEV") is not None
        assert registry.get("nope") is None
