from modules import lazy_fallback
from modules.failure_verdict import classify_failure


def _overlay(tmp_path, body):
    path = tmp_path / "fallbacks.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_overlay_parses_and_drops_unknown(tmp_path):
    path = _overlay(
        tmp_path,
        """
families:
  - match: ["dcsync"]
    alternatives:
      - technique_id: win_adcs_enum
        reason: "cert path"
        requires_services: ["ldap"]
        requires_credentials: true
      - technique_id: does_not_exist
        reason: "drop me"
  - match: []
    alternatives:
      - technique_id: win_adcs_enum
""",
    )
    parsed = lazy_fallback.load_overlay(path)
    assert len(parsed) == 1
    assert parsed[0].match == ("dcsync",)
    assert [alt.technique_id for alt in parsed[0].alternatives] == ["win_adcs_enum"]
    assert parsed[0].alternatives[0].requires_services == ("ldap",)
    assert parsed[0].alternatives[0].requires_credentials is True


def test_overlay_malformed_is_empty(tmp_path):
    path = _overlay(tmp_path, "families: not-a-list\n")
    assert lazy_fallback.load_overlay(path) == ()
    assert lazy_fallback.load_overlay(tmp_path / "absent.yaml") == ()


def test_arbiter_uses_overlay_after_curated(tmp_path):
    path = _overlay(
        tmp_path,
        """
families:
  - match: ["dcsync"]
    alternatives:
      - technique_id: win_adcs_enum
        reason: "cert path"
        requires_services: ["ldap"]
""",
    )
    overlay = lazy_fallback.load_overlay(path)
    arbiter = lazy_fallback.AdaptiveFallbackArbiter(graph=(), overlay=overlay)
    verdict = classify_failure("dcsync", "access denied")
    missing = arbiter.suggest("dcsync 10.0.0.5", verdict, services=None, has_credentials=True)
    assert missing is None
    found = arbiter.suggest("dcsync 10.0.0.5", verdict, services=frozenset({"ldap"}), has_credentials=True)
    assert found is not None
    assert found.technique_id == "win_adcs_enum"
    assert arbiter.suggest("dcsync 10.0.0.5", verdict, services=frozenset({"ldap"}), has_credentials=True) is None


def test_default_arbiter_unchanged_without_overlay(monkeypatch):
    monkeypatch.setattr(lazy_fallback, "overlay_path", lambda: None)
    arbiter = lazy_fallback.AdaptiveFallbackArbiter()
    assert arbiter._graph == lazy_fallback.FALLBACK_GRAPH
