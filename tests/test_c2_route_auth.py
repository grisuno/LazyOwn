"""Guard the C2 route-level auth boundaries.

Every operator-facing dashboard/data endpoint must require authentication.
The intentionally-public surface (beacon channel, phishing victims, login,
health/metrics) must remain open so implant callbacks and campaign links
keep working. This test parses ``lazyc2.py`` with the AST so a missing or
accidentally-removed decorator fails deterministically.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LAZYC2 = REPO_ROOT / "lazyc2.py"
BLUEPRINT_FILES = sorted((REPO_ROOT / "lazyc2" / "blueprints").glob("*.py"))
_BLUEPRINT_GATE = "require_operator_session"

_AUTH_DECORATORS = frozenset(
    {"requires_auth", "requires_auth_or_session", "login_required", "csrf_protect", _BLUEPRINT_GATE}
)

# Operator-facing routes that must reject anonymous access.
PROTECTED_ENDPOINTS: frozenset[str] = frozenset(
    {
        "/graph",
        "/task/<int:task_id>",
        "/gettasks",
        "/tasks",
        "/task/<int:task_id>/edit",
        "/cves",
        "/cve/<int:cve_id>",
        "/cve/<int:cve_id>/edit",
        "/notes",
        "/getnotes",
        "/view_note",
        "/edit_event/<event_name>",
        "/event_config",
        "/event_config_view",
        "/events",
        "/tools",
        "/tools/create",
        "/tools/<toolname>",
        "/tools/<toolname>/update",
        "/tools/<toolname>/delete",
        "/config.json",
        "/surface",
        "/surface_live",
        "/api/surface_live",
        "/data",
        "/lazyphishingai",
        "/webserver-report",
        "/api/intel_graph",
        "/api/attack_graph",
        "/api/world_graph",
        "/api/intel_bundle",
        "/api/attack_bundle",
        "/api/loop_graph",
    }
)

# Intentionally open: beacons use the client_id channel, phishing links must
# be reachable by victims, and auth/bootstrap/health endpoints are public.
PUBLIC_ENDPOINTS: frozenset[str] = frozenset(
    {
        "/command/<client_id>",
        "/download/<path:file_path>",
        "/log/<path:data>",
        "/track/<short_url>",
        "/<short_url>",
        "/s/<filename>",
        "/register",
        "/login",
        "/mfa/verify",
        "/health",
        "/metrics",
    }
)

# Dual-channel file endpoints: anonymous POSTs must be rejected by the
# in-function operator gate and/or the beacon HMAC signature guard, so the
# route stays decorator-free while the channel itself is fail-closed.
DUAL_CHANNEL_ENDPOINTS: frozenset[str] = frozenset(
    {
        "/upload",
        "/download_file",
    }
)

_DUAL_CHANNEL_GUARDS = frozenset({"_operator_gate", "_beacon_signature_guard"})


def _blueprint_guarded(tree: ast.AST) -> bool:
    """Return True when the module applies the session gate to its blueprint."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == _BLUEPRINT_GATE:
            return True
    return False


def _route_decorators() -> dict[str, list[set[str]]]:
    """Map every route path to the gate sets of all its definitions.

    Scans the monolith and every blueprint module. A blueprint that calls
    ``require_operator_session(bp)`` gates all of its routes, so the gate
    is recorded on each of them.
    """
    result: dict[str, list[set[str]]] = {}
    for source in [LAZYC2, *BLUEPRINT_FILES]:
        tree = ast.parse(source.read_text(encoding="utf-8"))
        blueprint_guarded = _blueprint_guarded(tree)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            paths: list[str] = []
            decorators: set[str] = set()
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "route"
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                    and isinstance(dec.args[0].value, str)
                ):
                    paths.append(dec.args[0].value)
                elif isinstance(dec, ast.Name):
                    decorators.add(dec.id)
                elif isinstance(dec, ast.Attribute):
                    decorators.add(dec.attr)
            if blueprint_guarded:
                decorators.add(_BLUEPRINT_GATE)
            for path in paths:
                result.setdefault(path, []).append(set(decorators))
    return result


@pytest.fixture(scope="module")
def routes():
    return _route_decorators()


def test_protected_endpoints_require_auth(routes):
    unprotected = [
        path
        for path in PROTECTED_ENDPOINTS
        if not routes.get(path) or not all(gates & _AUTH_DECORATORS for gates in routes[path])
    ]
    assert unprotected == [], f"operator endpoints missing auth: {unprotected}"


def test_public_endpoints_stay_open(routes):
    protected = [path for path in PUBLIC_ENDPOINTS if any(gates & _AUTH_DECORATORS for gates in routes.get(path, []))]
    assert protected == [], f"public endpoints accidentally locked: {protected}"


def test_dual_channel_endpoints_guard_anonymous_uploads():
    """The shared file channels reject anonymous writes via in-function guards."""
    tree = ast.parse(LAZYC2.read_text(encoding="utf-8"))
    bodies: dict[str, list[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            called: set[str] = set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                    called.add(sub.func.id)
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "route"
                    and isinstance(dec.func.value, ast.Name)
                    and dec.func.value.id == "app"
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                    and dec.args[0].value in DUAL_CHANNEL_ENDPOINTS
                ):
                    bodies[node.name] = list(called)
    missing = [
        path for path in DUAL_CHANNEL_ENDPOINTS if not (set(bodies.get(path.strip("/"), [])) & _DUAL_CHANNEL_GUARDS)
    ]
    assert missing == [], f"dual-channel endpoints missing operator/beacon guards: {missing}"


def test_all_protected_endpoints_exist(routes):
    missing = [path for path in PROTECTED_ENDPOINTS if path not in routes]
    assert missing == [], f"expected endpoints not found: {missing}"
