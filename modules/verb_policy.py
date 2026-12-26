"""Operational policy tiers for routable shell verbs.

Single home for the derived verb policy: headless-unsafe verbs (interactive
LazyOwn commands that cannot run unattended) and the tier a verb lands in
when combining the catalog risk with its declared manifest cost/noise.
Callers read the tier instead of hardcoding per-command lists.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

NOISE_TIER_THRESHOLD = 0.7
COST_TIER_SECONDS = 300.0
COST_TIER_TOKENS = 2000
TIERS = ("blocked", "noisy", "expensive", "safe")

HEADLESS_UNSAFE_VERBS: dict[str, str] = {
    "getadusers": "use LazyOwn verb 'getadusers_headless' (payload credentials) or surface='shell' with impacket-GetADUsers <domain>/<user> -dc-ip <target> -all",
    "evilwinrm": "use LazyOwn verb 'evilwinrm_headless' or surface='shell' with evil-winrm -i <target> -u <user> -p <password> -n (non-interactive flags)",
    "psexec_py": "use LazyOwn verb 'psexec_py_headless' or surface='shell' with impacket-psexec <target> <command>",
    "adgetpass": "use LazyOwn verb 'adgetpass_headless' with instance/entropy GUIDs, or supply all arguments to the interactive command",
    "ad_ldap_enum": "this LazyOwn verb ignores target flags and opens an interactive credential-file menu; use LazyOwn verb 'ad_ldap_enum_headless' or surface='shell' with python3 external/.exploit/ad_ldap_enum/ad-ldap-enum.py <domain>/<user>:<password>@<target> -o sessions/ad-ldap-enum_, or nxc ldap",
    "cme": "this LazyOwn verb only accepts action words (rid/shares/user/brute/hash) and ignores general flags; use LazyOwn verb 'cme_headless' or surface='shell' with nxc smb <target> ...",
    "ldapsearch": "this LazyOwn verb ignores passed flags and prompts for credentials; use LazyOwn verb 'ldapsearch_headless' or surface='shell' with ldapsearch -x -H ldap://<target> -D <user> -w <password> -b <base>, or nxc ldap",
    "msfconsole": "use a non-interactive LazyOwn verb (automsf/atomic_exploit) instead of the interactive console",
    "shell": "interactive operator shell is unavailable headless; use surface='shell' for one external program",
    "py": "interactive Python REPL is unavailable headless",
    "pyscript": "interactive Python script host is unavailable headless",
    "run_script": "interactive script host is unavailable headless",
    "form": "interactive operator form is unavailable headless",
    "addalias": "interactive alias editor is unavailable headless",
}


_HEADLESS_UNSAFE_VERBS = HEADLESS_UNSAFE_VERBS


def headless_hint(verb: str) -> str:
    """Return the remediation hint for a headless-unsafe verb, or empty."""
    return HEADLESS_UNSAFE_VERBS.get(str(verb or "").strip().lower(), "")


def headless_unsafe_reason(verb: str) -> str:
    """Public API: return the headless-unsafe refusal reason or empty."""
    return HEADLESS_UNSAFE_VERBS.get(str(verb or "").strip().lower(), "")


def is_headless_unsafe(verb: str) -> bool:
    """Return True when the verb needs an interactive operator session."""
    return bool(headless_hint(verb))


def _risk_for(verb: str, entries: Mapping[str, Any] | None = None) -> str:
    if entries is None:
        try:
            from modules.verb_catalog import entries as catalog_entries

            entries = catalog_entries()
        except Exception:
            entries = {}
    row = (entries or {}).get(verb) or {}
    return str(row.get("risk", "") or "").strip().lower()


def _manifest_for(verb: str, manifests: Mapping[str, Any] | None = None) -> Any:
    if manifests is None:
        try:
            from modules.verb_manifest import manifest_for

            return manifest_for(verb)
        except Exception:
            return None
    return (manifests or {}).get(verb)


def verb_tier(
    verb: str,
    *,
    manifest: Any = None,
    risk: str = "",
    entries: Mapping[str, Any] | None = None,
    manifests: Mapping[str, Any] | None = None,
) -> str:
    """Derive the operational tier of one verb.

    Args:
        verb: Verb name (without the ``do_`` prefix).
        manifest: Optional pre-loaded manifest; resolved from the catalog when
            omitted.
        risk: Optional catalog risk override.
        entries: Optional catalog entries mapping.
        manifests: Optional manifest mapping.

    Returns:
        One of :data:`TIERS`: ``blocked`` for headless-unsafe verbs,
        ``noisy`` when manifest noise reaches the threshold, ``expensive``
        when declared cost exceeds the time/token budget, else ``safe``.
    """
    name = str(verb or "").strip().lower()
    if is_headless_unsafe(name):
        return "blocked"
    resolved = manifest if manifest is not None else _manifest_for(name, manifests)
    resolved_risk = str(risk or _risk_for(name, entries) or "").lower()
    if resolved is not None:
        noise = getattr(getattr(resolved, "noise", None), "weight", 0.0) or 0.0
        cost = getattr(resolved, "cost", None)
        seconds = float(getattr(cost, "seconds", 0.0) or 0.0)
        tokens = int(getattr(cost, "tokens", 0) or 0)
        if float(noise) >= NOISE_TIER_THRESHOLD:
            return "noisy"
        if seconds >= COST_TIER_SECONDS or tokens >= COST_TIER_TOKENS:
            return "expensive"
    if resolved_risk in ("exploit", "high", "critical"):
        return "noisy"
    return "safe"


def policy_table(
    entries: Mapping[str, Any] | None = None,
    manifests: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return the derived tier row for every catalogued verb."""
    if entries is None:
        try:
            from modules.verb_catalog import entries as catalog_entries

            entries = catalog_entries()
        except Exception:
            entries = {}
    if manifests is None:
        try:
            from modules.verb_manifest import manifests as loaded_manifests

            manifests = loaded_manifests()
        except Exception:
            manifests = {}
    table: dict[str, dict[str, Any]] = {}
    for name in sorted(entries or {}):
        entry = (entries or {}).get(name) or {}
        manifest = (manifests or {}).get(name)
        tier = verb_tier(name, manifest=manifest, risk=str(entry.get("risk", "")), entries=entries, manifests=manifests)
        table[name] = {
            "tier": tier,
            "risk": str(entry.get("risk", "") or ""),
            "noise": float(getattr(getattr(manifest, "noise", None), "weight", 0.0) or 0.0) if manifest else 0.0,
            "seconds": float(getattr(getattr(manifest, "cost", None), "seconds", 0.0) or 0.0) if manifest else 0.0,
            "hint": headless_hint(name),
        }
    return table


def verb_yields() -> dict[str, dict[str, Any]]:
    """Return measured per-verb yield aggregated from the apt_distil ledger.

    Returns:
        Mapping ``verb -> {attempts, successes, yield}``; empty when the
        local experience ledger is unavailable.
    """
    try:
        from modules.apt_distil import store

        rows = store.action_stats(action_kind="verb")
    except Exception:
        return {}
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        verb = str(row.get("action_id", "") or "").strip()
        if not verb:
            continue
        bucket = buckets.setdefault(verb, {"attempts": 0, "successes": 0, "yield": 0.0})
        attempts = int(row.get("attempts", 0) or 0)
        successes = int(row.get("successes", 0) or 0)
        bucket["attempts"] += attempts
        bucket["successes"] += successes
    for bucket in buckets.values():
        attempts = bucket["attempts"]
        bucket["yield"] = round(bucket["successes"] / attempts, 4) if attempts else 0.0
    return dict(sorted(buckets.items()))


def yield_for(verb: str) -> dict[str, Any] | None:
    """Return the measured yield record for one verb, or None."""
    return dict(verb_yields().get(str(verb or "").strip(), {})) or None


__all__ = [
    "COST_TIER_SECONDS",
    "COST_TIER_TOKENS",
    "NOISE_TIER_THRESHOLD",
    "TIERS",
    "HEADLESS_UNSAFE_VERBS",
    "_HEADLESS_UNSAFE_VERBS",
    "headless_hint",
    "headless_unsafe_reason",
    "is_headless_unsafe",
    "policy_table",
    "verb_tier",
    "verb_yields",
    "yield_for",
]
