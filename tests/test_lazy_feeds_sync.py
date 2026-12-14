"""Contract tests for the sync engine with the HTTP seam injected."""

from __future__ import annotations

import json
import urllib.error

import pytest

import modules.lazy_feeds.sync as sync_engine
from modules.lazy_feeds import http, store
from modules.lazy_feeds.spec import FeedSpec

KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
KEV_DOC = {
    "vulnerabilities": [
        {
            "cveID": "CVE-2021-44228",
            "vendorProject": "Apache",
            "product": "Log4j2",
            "vulnerabilityName": "Log4j RCE",
            "dateAdded": "2021-12-10",
            "dueDate": "2021-12-24",
            "requiredAction": "Patch",
            "knownRansomwareCampaignUse": "Known",
            "notes": "",
        }
    ]
}


class FakeResponse:
    """Minimal urllib response double."""

    def __init__(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
        self._payload = payload
        self.headers = headers or {}
        self._offset = 0
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            chunk = self._payload[self._offset :]
        else:
            chunk = self._payload[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True


@pytest.fixture()
def feed_home(tmp_path, monkeypatch):
    """Isolate feed state in a temp directory and speed up retries."""
    monkeypatch.setattr(store, "FEED_DIR", tmp_path / "feeds")
    monkeypatch.setenv("LAZYOWN_CVE_FEEDS", "1")
    monkeypatch.setattr(http, "RETRY_BACKOFF_SEC", 0)
    monkeypatch.setattr(http, "RETRIES", 1)
    return tmp_path / "feeds"


def _serve(payload: bytes, headers: dict[str, str] | None = None, seen: list | None = None):
    def opener(request, timeout):
        if seen is not None:
            seen.append(request)
        return FakeResponse(payload, headers)

    return opener


class TestSync:
    def test_sync_writes_artifact_and_meta(self, feed_home, monkeypatch) -> None:
        payload = json.dumps(KEV_DOC).encode()
        monkeypatch.setattr(http, "_OPEN", _serve(payload, {"ETag": '"v1"', "Last-Modified": "Mon, 1 Jan 2024 00:00:00 GMT"}))
        result = sync_engine.sync("kev")
        assert result.ok
        assert result.rows == 1
        assert store.load_rows("kev")[0]["cve"] == "CVE-2021-44228"
        meta = store.meta_for(KEV_URL)
        assert meta["etag"] == '"v1"'
        assert meta["sha256"]

    def test_second_sync_is_up_to_date_and_skips_network(self, feed_home, monkeypatch) -> None:
        payload = json.dumps(KEV_DOC).encode()
        monkeypatch.setattr(http, "_OPEN", _serve(payload))
        assert sync_engine.sync("kev").ok
        calls = []
        monkeypatch.setattr(http, "_OPEN", _serve(payload, seen=calls))
        result = sync_engine.sync("kev")
        assert result.ok
        assert result.rows == 1
        assert calls == []

    def test_conditional_get_304_keeps_artifact(self, feed_home, monkeypatch) -> None:
        payload = json.dumps(KEV_DOC).encode()
        monkeypatch.setattr(http, "_OPEN", _serve(payload, {"ETag": '"v1"'}))
        assert sync_engine.sync("kev").ok
        store.update_meta(KEV_URL, fetched_at=0)
        seen = []

        def not_modified(request, timeout):
            seen.append(request)
            raise urllib.error.HTTPError(request.full_url, 304, "Not Modified", {"ETag": '"v1"'}, None)

        monkeypatch.setattr(http, "_OPEN", not_modified)
        result = sync_engine.sync("kev")
        assert result.ok
        assert result.rows == 1
        assert seen and seen[0].headers.get("If-none-match") == '"v1"'
        assert store.load_rows("kev")

    def test_network_failure_falls_back_to_stale_cache(self, feed_home, monkeypatch) -> None:
        payload = json.dumps(KEV_DOC).encode()
        monkeypatch.setattr(http, "_OPEN", _serve(payload))
        assert sync_engine.sync("kev").ok

        def failing(request, timeout):
            raise OSError("offline")

        monkeypatch.setattr(http, "_OPEN", failing)
        result = sync_engine.sync("kev", force=True)
        assert result.ok
        assert any("stale cache" in warning for warning in result.warnings)

    def test_failed_first_sync_writes_nothing(self, feed_home, monkeypatch) -> None:
        def failing(request, timeout):
            raise OSError("offline")

        monkeypatch.setattr(http, "_OPEN", failing)
        result = sync_engine.sync("kev")
        assert not result.ok
        assert not store.artifact_path("kev").exists()
        assert result.warnings

    def test_unknown_feed_raises(self, feed_home) -> None:
        with pytest.raises(sync_engine.FeedSyncError):
            sync_engine.sync("nope")

    def test_unknown_parser_raises(self, feed_home, monkeypatch) -> None:
        from modules.lazy_feeds import registry

        spec = FeedSpec(name="x", parser="no_such_parser", endpoints=("https://example.com/x",))
        monkeypatch.setattr(registry, "get", lambda name, force=False: spec)
        with pytest.raises(sync_engine.FeedSyncError):
            sync_engine.sync("x")

    def test_malformed_document_keeps_previous_artifact(self, feed_home, monkeypatch) -> None:
        payload = json.dumps(KEV_DOC).encode()
        monkeypatch.setattr(http, "_OPEN", _serve(payload))
        assert sync_engine.sync("kev").ok
        before = store.artifact_path("kev").read_text()
        monkeypatch.setattr(http, "_OPEN", _serve(b"not json"))
        result = sync_engine.sync("kev", force=True)
        assert not result.ok
        assert store.artifact_path("kev").read_text() == before

    def test_sync_all_reports_unknown_names(self, feed_home) -> None:
        results = sync_engine.sync_all(["nope"])
        assert len(results) == 1
        assert not results[0].ok
