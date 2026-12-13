"""MFA QR endpoint authorisation contract.

``/mfa/qr/<username>`` used to hand the TOTP provisioning QR (which
embeds the seed) of *any* user to *any* logged-in user. It now only
serves the caller's own QR unless the caller is an admin.
"""

from __future__ import annotations

import pytest
from flask import Flask
from flask_login import LoginManager


class _User:
    is_authenticated = True

    def __init__(self, username: str, role: str = "operator") -> None:
        self.username = username
        self.role = role
        self.id = 1


class _RbacUser:
    def __init__(self, username: str, role: str = "operator") -> None:
        self.username = username
        self.role = role
        self.mfa_secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


class _Store:
    def __init__(self, users: dict[str, _RbacUser]) -> None:
        self._users = users

    def find_by_username(self, username: str):
        return self._users.get(username)

    def find_by_id(self, user_id: int):
        return self._users.get("operator")


@pytest.fixture
def make_client(monkeypatch):
    import lazyc2.blueprints.auth as auth

    def build(caller: _User, store: _Store):
        monkeypatch.setattr(auth, "current_user", caller)
        monkeypatch.setattr(auth, "_rbac_available", lambda: True)
        monkeypatch.setattr(auth, "_get_rbac_store", lambda: store)
        monkeypatch.setattr(auth, "_get_rbac_user_obj", lambda user: store.find_by_username(user.username))
        app = Flask(__name__)
        app.config.update(TESTING=True, MFA_ISSUER="LazyOwn", SECRET_KEY="test")
        login_manager = LoginManager(app)

        @login_manager.user_loader
        def _load(user_id):
            return caller

        app.register_blueprint(auth.auth_bp)
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["_user_id"] = str(caller.id)
            sess["_fresh"] = True
        return client

    return build


def test_own_qr_is_allowed(make_client):
    store = _Store({"operator": _RbacUser("operator")})
    client = make_client(_User("operator"), store)
    response = client.get("/mfa/qr/operator")
    assert response.status_code == 200
    assert "svg" in response.mimetype


def test_other_users_qr_is_forbidden(make_client):
    store = _Store({"operator": _RbacUser("operator"), "admin": _RbacUser("admin")})
    client = make_client(_User("operator"), store)
    assert client.get("/mfa/qr/admin").status_code == 403


def test_admin_may_read_any_qr(make_client):
    store = _Store({"admin": _RbacUser("admin", role="admin"), "operator": _RbacUser("operator")})
    client = make_client(_User("admin", role="admin"), store)
    assert client.get("/mfa/qr/operator").status_code == 200
