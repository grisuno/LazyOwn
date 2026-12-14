"""Authentication and authorisation blueprint for the LazyOwn C2 server.

Login, logout, registration, MFA setup/verification, profile, and
admin user/tenant management routes. Registered from within
``lazyc2.py`` so that ``url_for('index')`` and other lazyc2.py
routes are available.
"""

from __future__ import annotations

import logging

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash, generate_password_hash

from lazyc2.extensions.decoy import decoy_response

try:
    from modules.lazy_rbac import Role, require_role
except ImportError:
    import enum
    from functools import wraps

    from flask import abort

    class Role(enum.Enum):
        """Minimal role fallback when RBAC module is unavailable.

        Mirrors production role values so import-time decorators resolve.
        Runtime routes still deny via _rbac_available checks.
        """

        ADMIN = "admin"
        OPERATOR = "operator"
        VIEWER = "viewer"
        AUDITOR = "auditor"

        @classmethod
        def valid_roles(cls) -> set[str]:
            """Return valid role values.

            Returns:
                Set of role value strings.
            """
            return {item.value for item in cls}

    def require_role(role: object) -> object:
        """Return a deny-by-default decorator when RBAC is unavailable.

        Args:
            role: Required role name, recorded for audit clarity.

        Returns:
            Decorator that aborts with 403 to fail closed.
        """

        def decorator(view: object) -> object:
            @wraps(view)  # type: ignore[arg-type]
            def wrapper(*args: object, **kwargs: object) -> object:
                abort(403)

            return wrapper

        return decorator


auth_bp = Blueprint("auth", __name__)


def _payload_setting(key: str, default: object = None) -> object:
    """Read one payload.json setting with a default (fail-soft)."""
    try:
        from core.config import load_payload

        return (load_payload() or {}).get(key, default)
    except Exception:
        return default


def _install_token_cookie(response):
    """Attach the session-token cookie when the token gate is active."""
    gate = current_app.extensions.get("lazyown_token_gate")
    if gate is not None and getattr(gate, "enabled", False):
        from lazyc2.security.token_gate import AUTH_COOKIE

        response.set_cookie(AUTH_COOKIE, gate.token or "", **gate.issue_session_cookie_kwargs())
    return response


def _forget_csrf_key() -> None:
    """Drop the current CSRF session key from the session and its policy."""
    try:
        from lazyc2.security.csrf_flow import SESSION_KEY

        policy = current_app.config.get("LAZYOWN_CSRF_POLICY")
        key = session.get(SESSION_KEY)
        if policy is not None and key:
            policy.forget(key)
        session.pop(SESSION_KEY, None)
    except Exception:
        return


def init_auth_bp(app, limiter=None, login_limit: str = "10 per minute", register_limit: str = "5 per minute") -> None:
    """Apply the host rate limits to the mounted auth routes.

    Flask 3 defers blueprint views until registration, so the limits are
    applied to ``app.view_functions`` right after mounting (the limiter
    stores them per endpoint and resolves them per request). The limiter
    stays optional and re-initialisation is idempotent.

    Args:
        app: The Flask application that already mounted ``auth_bp``.
        limiter: The application rate limiter, if any.
        login_limit: Limit string for POST ``/login``.
        register_limit: Limit string for ``/register``.
    """
    if limiter is None or app is None:
        return
    limits = (
        ("login", login_limit, ["POST"]),
        ("register", register_limit, None),
    )
    applied = app.extensions.setdefault("lazyown_limited_endpoints", set())
    for name, limit_string, methods in limits:
        endpoint = f"auth.{name}"
        if not limit_string or endpoint in applied:
            continue
        view = app.view_functions.get(endpoint)
        if view is None:
            continue
        if methods:
            app.view_functions[endpoint] = limiter.limit(limit_string, methods=methods)(view)
        else:
            app.view_functions[endpoint] = limiter.limit(limit_string)(view)
        applied.add(endpoint)


logger = logging.getLogger("lazyc2.blueprints.auth")


# ── Helpers ────────────────────────────────────────────────────────────────


def _rbac_available() -> bool:
    """Check if RBAC is available from app config."""
    return current_app.config.get("RBAC_AVAILABLE", False)


def _get_rbac_store():
    """Resolve the shared RBAC store from the domain module."""
    if not _rbac_available():
        return None
    try:
        from modules.lazy_rbac import get_rbac_store

        return get_rbac_store()
    except Exception:
        return None


def _get_rbac_user_obj(flask_user) -> object | None:
    """Resolve the RBAC user object for a Flask-Login user."""
    store = _get_rbac_store()
    if store is None or flask_user is None:
        return None
    try:
        return store.find_by_id(int(flask_user.id))
    except Exception:
        return None


def _get_tenant_manager():
    """Resolve the shared tenant manager from the domain module."""
    try:
        from modules.lazy_rbac import get_tenant_manager

        return get_tenant_manager()
    except Exception:
        return None


# ── Register ────────────────────────────────────────────────────────────────


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    decoy = decoy_response()
    if decoy:
        return decoy
    if not bool(_payload_setting("c2_open_registration", False)):
        flash("Registration is disabled on this server.", "error")
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        if not username or not password:
            flash("Username and password are mandatory.", "error")
            return redirect(url_for("auth.register"))
        if len(password) < 12:
            flash("Password must be at least 12 chars.", "error")
            return redirect(url_for("auth.register"))

        if _rbac_available():
            from modules.lazy_rbac import ROLE_DEFAULT, Role

            store = _get_rbac_store()
            if store and store.find_by_username(username):
                flash("Username already exists.", "error")
                return redirect(url_for("auth.register"))
            role = Role.ADMIN.value if not any(u.role == Role.ADMIN.value for u in store.load_all()) else ROLE_DEFAULT
            store.create_user(
                username=username,
                password_hash=generate_password_hash(password),
                role=role,
            )
            flash("Registration successful. Please login.", "success")
            return redirect(url_for("auth.login"))

        from lazyc2.extensions.users import load_users, save_users

        users = load_users()
        if any(u["username"] == username for u in users):
            flash("Username already exists.", "error")
            return redirect(url_for("auth.register"))
        ROLE_DEFAULT = current_app.config.get("ROLE_DEFAULT", "viewer")
        new_user = {
            "id": len(users) + 1,
            "username": username,
            "password_hash": generate_password_hash(password),
            "elo": 0,
            "role": ROLE_DEFAULT,
            "mfa_enabled": False,
            "mfa_secret": "",
            "recovery_codes": [],
            "tenant_id": "default",
        }
        users.append(new_user)
        save_users(users)
        flash("Registration successful. Please login.", "success")
        return redirect(url_for("auth.login"))
    return render_template("register.html")


# ── Login ───────────────────────────────────────────────────────────────────


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    decoy = decoy_response()
    if decoy:
        return decoy
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()

        if _rbac_available():
            from lazyc2.models import User

            store = _get_rbac_store()
            rbac_user = store.find_by_username(username) if store else None
            if rbac_user and check_password_hash(rbac_user.password_hash, password):
                user = User(rbac_user.to_dict())
                if rbac_user.mfa_enabled:
                    logout_user()
                    session.clear()
                    session["mfa_pending_user_id"] = user.id
                    session["mfa_user_id"] = user.id
                    session["mfa_verified"] = False
                    return redirect(url_for("auth.mfa_verify"))
                login_user(user)
                session.pop("mfa_pending_user_id", None)
                session.pop("mfa_user_id", None)
                session["mfa_verified"] = True
                if getattr(rbac_user, "must_change_password", False):
                    flash("You must change your one-time password before continuing.", "warning")
                    return redirect(url_for("auth.change_password"))
                flash("Welcome to LazyOwn.", "success")
                return _install_token_cookie(redirect(url_for("auth.profile")))
            flash("Invalid login credentials.", "error")
            return render_template("login.html")

        from lazyc2.extensions.users import load_users

        users = load_users()
        user_data = next((u for u in users if u["username"] == username), None)
        if user_data and check_password_hash(user_data["password_hash"], password):
            from lazyc2.models import User

            login_user(User(user_data))
            if user_data.get("must_change_password"):
                flash("You must change your one-time password before continuing.", "warning")
                return redirect(url_for("auth.change_password"))
            flash("Welcome to LazyOwn.", "success")
            return _install_token_cookie(redirect(url_for("auth.profile")))
        flash("Invalid login credentials.", "error")
    return render_template("login.html")


# ── MFA ─────────────────────────────────────────────────────────────────────


@auth_bp.route("/mfa/setup", methods=["GET", "POST"])
@login_required
def mfa_setup():
    import pyotp

    if not _rbac_available():
        flash("RBAC module not available.", "error")
        return redirect(url_for("auth.profile"))
    decoy = decoy_response()
    if decoy:
        return decoy
    store = _get_rbac_store()
    rbac_user = _get_rbac_user_obj(current_user)
    if not rbac_user:
        flash("User not found.", "error")
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "enable":
            updated = store.enable_mfa(rbac_user.id)
            if updated:
                session["mfa_setup_secret"] = updated.mfa_secret
                session["mfa_setup_username"] = updated.username
                flash("MFA enabled. Scan the QR code with your authenticator app.", "success")
                return redirect(url_for("auth.mfa_setup"))
            flash("Failed to enable MFA.", "error")
        elif action == "disable":
            token = request.form.get("mfa_code", "").strip()
            if rbac_user and rbac_user.verify_totp(token):
                store.disable_mfa(rbac_user.id)
                session.pop("mfa_setup_secret", None)
                flash("MFA disabled.", "success")
                return redirect(url_for("auth.profile"))
            flash("Invalid TOTP code. MFA not disabled.", "error")
        elif action == "disable_recovery":
            code = request.form.get("mfa_code", "").strip()
            if rbac_user and rbac_user.verify_recovery_code(code):
                store.consume_recovery_code(rbac_user.id, code)
                store.disable_mfa(rbac_user.id)
                session.pop("mfa_setup_secret", None)
                flash("MFA disabled via recovery code.", "success")
                return redirect(url_for("auth.profile"))
            flash("Invalid recovery code.", "error")
        elif action == "verify_setup":
            token = request.form.get("mfa_code", "").strip()
            secret = session.get("mfa_setup_secret", "")
            if secret and pyotp.TOTP(secret).verify(token, valid_window=1):
                session.pop("mfa_setup_secret", None)
                flash("MFA setup verified successfully!", "success")
                return redirect(url_for("auth.profile"))
            flash("Invalid TOTP code. Please try again.", "error")

    secret = session.get("mfa_setup_secret", "") or rbac_user.mfa_secret
    recovery_codes = rbac_user.recovery_codes if rbac_user.recovery_codes else []
    qr_url = ""
    if secret:
        try:
            from modules.lazy_rbac import generate_mfa_qr_url

            qr_url = generate_mfa_qr_url(secret, rbac_user.username)
        except Exception:
            pass
    return render_template(
        "mfa_setup.html",
        user=current_user,
        mfa_enabled=rbac_user.mfa_enabled,
        mfa_secret=secret,
        qr_url=qr_url,
        recovery_codes=recovery_codes,
    )


@auth_bp.route("/mfa/qr/<username>")
@login_required
def mfa_qr(username):
    import pyotp

    from modules.lazy_rbac import Role

    rbac_requester = _get_rbac_user_obj(current_user)
    is_admin = bool(rbac_requester) and getattr(rbac_requester, "role", "") == Role.ADMIN.value
    if username != current_user.username and not is_admin:
        abort(403)
    try:
        from modules.lazy_rbac import generate_qr_svg

        store = _get_rbac_store()
        if not store:
            return Response("RBAC not available", status=500)
        user = store.find_by_username(username)
        if not user or not user.mfa_secret:
            return Response("User or MFA secret not found", status=404)
        MFA_ISSUER = current_app.config.get("MFA_ISSUER", "LazyOwn")
        uri = pyotp.totp.TOTP(user.mfa_secret).provisioning_uri(name=user.username, issuer_name=MFA_ISSUER)
        svg = generate_qr_svg(uri)
        return Response(svg, mimetype="image/svg+xml")
    except Exception as e:
        current_app.logger.error("QR generation failed: %s", e)
        return Response("QR generation failed", status=500)


@auth_bp.route("/mfa/verify", methods=["GET", "POST"])
def mfa_verify():
    if not _rbac_available():
        return redirect(url_for("auth.login"))
    decoy = decoy_response()
    if decoy:
        return decoy
    user_id = session.get("mfa_pending_user_id", session.get("mfa_user_id"))
    if not user_id:
        return redirect(url_for("auth.login"))
    store = _get_rbac_store()
    rbac_user = store.find_by_id(int(user_id))
    if not rbac_user:
        session.pop("mfa_pending_user_id", None)
        session.pop("mfa_user_id", None)
        flash("Session expired. Please login again.", "error")
        return redirect(url_for("auth.login"))

    def _complete_login():
        from lazyc2.models import User as _C2User

        logout_user()
        login_user(_C2User(rbac_user.to_dict()))
        session["mfa_verified"] = True
        session.pop("mfa_pending_user_id", None)
        session.pop("mfa_user_id", None)
        return _install_token_cookie(redirect(session.pop("mfa_pending_route", url_for("auth.profile"))))

    if request.method == "POST":
        code = request.form.get("mfa_code", "").strip()
        use_recovery = request.form.get("use_recovery") == "1"
        if use_recovery:
            if rbac_user.verify_recovery_code(code):
                store.consume_recovery_code(rbac_user.id, code)
                pending = _complete_login()
                flash("Authenticated via recovery code.", "success")
                return redirect(pending)
            flash("Invalid recovery code.", "error")
        else:
            if rbac_user.verify_totp(code):
                pending = _complete_login()
                flash("MFA verified successfully.", "success")
                return redirect(pending)
            flash("Invalid TOTP code.", "error")
    return render_template("mfa_verify.html", has_recovery=bool(rbac_user.recovery_codes))


# ── Profile ─────────────────────────────────────────────────────────────────


@auth_bp.route("/profile")
@login_required
def profile():
    decoy = decoy_response()
    if decoy:
        return decoy
    from lazyc2.extensions.users import get_karma_name

    ROLE_DEFAULT = current_app.config.get("ROLE_DEFAULT", "user")
    karma_name = get_karma_name(current_user.elo)
    user_role = getattr(current_user, "role", ROLE_DEFAULT)
    mfa_enabled = getattr(current_user, "mfa_enabled", False)
    rbac_user = _get_rbac_user_obj(current_user)
    if rbac_user:
        user_role = rbac_user.role
        mfa_enabled = rbac_user.mfa_enabled
    return render_template(
        "profile.html",
        user=current_user,
        karma_name=karma_name,
        user_role=user_role,
        mfa_enabled=mfa_enabled,
    )


@auth_bp.route("/logout")
@login_required
def logout():
    decoy = decoy_response()
    if decoy:
        return decoy
    _forget_csrf_key()
    session.pop("mfa_verified", None)
    session.pop("mfa_pending_user_id", None)
    session.pop("mfa_user_id", None)
    session.pop("mfa_setup_secret", None)
    session.pop("mfa_pending_route", None)
    logout_user()
    flash("Successfully logged out.", "success")
    return redirect(url_for("index"))


# ── Password rotation ──────────────────────────────────────────────────────


@auth_bp.route("/profile/change_password", methods=["GET", "POST"])
@login_required
def change_password():
    """Force rotation of the initial one-time admin password.

    Both the RBAC store and the legacy JSON store are updated. The
    ``must_change_password`` flag is cleared once a strong password
    is set.
    """
    decoy = decoy_response()
    if decoy:
        return decoy
    if request.method == "POST":
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not current_password or not new_password:
            flash("All fields are mandatory.", "error")
            return redirect(url_for("auth.change_password"))
        if new_password != confirm_password:
            flash("New passwords do not match.", "error")
            return redirect(url_for("auth.change_password"))
        if len(new_password) < 12:
            flash("Password must be at least 12 chars.", "error")
            return redirect(url_for("auth.change_password"))

        from lazyc2.extensions.users import is_insecure_credential

        username = current_user.username
        if is_insecure_credential(username, new_password):
            flash("Password is too weak or matches a default.", "error")
            return redirect(url_for("auth.change_password"))

        if _rbac_available():
            store = _get_rbac_store()
            rbac_user = store.find_by_id(int(current_user.id))
            if not rbac_user:
                flash("User not found.", "error")
                return redirect(url_for("auth.login"))
            if not check_password_hash(rbac_user.password_hash, current_password):
                flash("Current password is incorrect.", "error")
                return redirect(url_for("auth.change_password"))
            rbac_user.password_hash = generate_password_hash(new_password)
            rbac_user.must_change_password = False
            store.save(rbac_user)
            flash("Password updated successfully.", "success")
            return redirect(url_for("auth.profile"))

        from lazyc2.extensions.users import load_users, save_users

        users = load_users()
        user_data = next((u for u in users if u["username"] == username), None)
        if not user_data:
            flash("User not found.", "error")
            return redirect(url_for("auth.login"))
        if not check_password_hash(user_data["password_hash"], current_password):
            flash("Current password is incorrect.", "error")
            return redirect(url_for("auth.change_password"))
        user_data["password_hash"] = generate_password_hash(new_password)
        user_data["must_change_password"] = False
        save_users(users)
        flash("Password updated successfully.", "success")
        return redirect(url_for("auth.profile"))

    return render_template("change_password.html")


# ── Admin: Users ────────────────────────────────────────────────────────────


@auth_bp.route("/admin/users")
@login_required
@require_role(Role.ADMIN.value)
def admin_users():
    if not _rbac_available():
        flash("RBAC module not available.", "error")
        return redirect(url_for("auth.profile"))
    from modules.lazy_rbac import Role

    decoy = decoy_response()
    if decoy:
        return decoy
    store = _get_rbac_store()
    users_list = store.load_all()
    return render_template("admin_users.html", users=users_list, roles=Role, current_user=current_user)


@auth_bp.route("/admin/users/<int:user_id>/role", methods=["POST"])
@login_required
@require_role(Role.ADMIN.value)
def admin_set_role(user_id):
    if not _rbac_available():
        return jsonify({"error": "RBAC not available"}), 500
    from modules.lazy_rbac import Role

    new_role = request.form.get("role", "").strip()
    if new_role not in Role.valid_roles():
        flash("Invalid role.", "error")
        return redirect(url_for("auth.admin_users"))
    store = _get_rbac_store()
    admin_user = _get_rbac_user_obj(current_user)
    if not admin_user or not admin_user.can_manage_role(new_role):
        flash("You cannot assign this role.", "error")
        return redirect(url_for("auth.admin_users"))
    store.update_role(user_id, new_role)
    flash(f"User role updated to {new_role}.", "success")
    return redirect(url_for("auth.admin_users"))


@auth_bp.route("/admin/users/<int:user_id>/mfa/reset", methods=["POST"])
@login_required
@require_role(Role.ADMIN.value)
def admin_reset_mfa(user_id):
    if not _rbac_available():
        return jsonify({"error": "RBAC not available"}), 500
    store = _get_rbac_store()
    store.disable_mfa(user_id)
    flash("MFA reset for user.", "success")
    return redirect(url_for("auth.admin_users"))


@auth_bp.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@login_required
@require_role(Role.ADMIN.value)
def admin_delete_user(user_id):
    if not _rbac_available():
        return jsonify({"error": "RBAC not available"}), 500
    admin_user = _get_rbac_user_obj(current_user)
    if admin_user and admin_user.id == user_id:
        flash("Cannot delete your own account.", "error")
        return redirect(url_for("auth.admin_users"))
    store = _get_rbac_store()
    store.delete_user(user_id)
    flash("User deleted.", "success")
    return redirect(url_for("auth.admin_users"))


# ── Admin: Tenants ──────────────────────────────────────────────────────────


@auth_bp.route("/admin/tenants")
@login_required
@require_role(Role.ADMIN.value)
def admin_tenants():
    if not _rbac_available():
        flash("RBAC module not available.", "error")
        return redirect(url_for("auth.profile"))
    decoy = decoy_response()
    if decoy:
        return decoy
    tm = _get_tenant_manager()
    tenants = tm.list_tenants()
    active = tm.get_active()
    return render_template(
        "admin_tenants.html",
        tenants=tenants,
        active=active,
        current_user=current_user,
    )


@auth_bp.route("/admin/tenants/create", methods=["POST"])
@login_required
@require_role(Role.ADMIN.value)
def admin_create_tenant():
    if not _rbac_available():
        return jsonify({"error": "RBAC not available"}), 500
    name = request.form.get("name", "").strip()
    if not name:
        flash("Tenant name is required.", "error")
        return redirect(url_for("auth.admin_tenants"))
    tm = _get_tenant_manager()
    try:
        tc = tm.create_tenant(name)
        flash(f'Tenant "{tc.name}" created.', "success")
    except ValueError as e:
        logger.warning("tenant create failed: %s", type(e).__name__)
        flash("Tenant operation failed.", "error")
    return redirect(url_for("auth.admin_tenants"))


@auth_bp.route("/admin/tenants/<tenant_id>/switch", methods=["POST"])
@login_required
@require_role(Role.ADMIN.value)
def admin_switch_tenant(tenant_id):
    if not _rbac_available():
        return jsonify({"error": "RBAC not available"}), 500
    tm = _get_tenant_manager()
    try:
        tc = tm.switch_tenant(tenant_id)
        flash(f'Switched to tenant "{tc.name}". Sessions: {tc.sessions_dir}', "success")
    except ValueError as e:
        logger.warning("tenant switch failed: %s", type(e).__name__)
        flash("Tenant operation failed.", "error")
    return redirect(url_for("auth.admin_tenants"))
