import logging
import os

from flask import (
    Blueprint,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_babel import _
from flask_limiter.util import get_remote_address
from flask_login import login_required, logout_user

from app.extensions import db, limiter
from app.models import AdminAccount, AdminUser
from app.security.rate_limits import untrusted_proxy_request
from app.services import admin_identity, cloudflare_access

from . import two_factor
from .sessions import remember_cookie_deleted, sign_in

auth_bp = Blueprint("auth", __name__)


def _client_ip() -> str:
    """Prefer Cloudflare's header, then X-Forwarded-For, then remote_addr."""
    return (
        request.headers.get("CF-Connecting-IP")
        or (request.headers.get("X-Forwarded-For") or request.remote_addr or "")
        .split(",")[0]
        .strip()
    )


def _sign_in_key() -> str:
    """Rate limit key of a sign-in: the client IP and the typed username.

    The username is in the form in which the sign-in compares names
    (admin_identity), so that names that sign in as one admin share a limit.

    Failed attempts for one username do not block the other admins, also
    when all visitors share one IP (a reverse proxy without
    TRUST_PROXY_HEADERS).
    """
    username = admin_identity.identity_key(request.form.get("username"))[:150]
    return f"{get_remote_address()}|{username}"


def _two_factor_key() -> str:
    """Rate limit key of /complete-2fa: the account that waits for its passkey."""
    pending = two_factor.pending_user_id()
    if pending is None:
        return f"{get_remote_address()}|no-pending-sign-in"
    return f"account|{pending}"


def _not_signed_in(_response) -> bool:
    """Count only the attempts that did not sign in (deduct_when)."""
    return not g.get("sign_in_ok")


def _sign_in_ok() -> None:
    """Mark the request as a correct sign-in, so that no limit counts it."""
    g.sign_in_ok = True


@auth_bp.route("/login", methods=["GET", "POST"])
@limiter.limit(
    "10 per minute;50 per hour",
    methods=["POST"],
    key_func=_sign_in_key,
    deduct_when=_not_signed_in,
)
# All usernames together, for each client IP. Behind a proxy that Wizarr does
# not trust, all visitors have the IP of the proxy, so this limit is off there.
@limiter.limit(
    "100 per hour",
    methods=["POST"],
    deduct_when=_not_signed_in,
    exempt_when=untrusted_proxy_request,
)
def login():
    # Cloudflare Access mode takes precedence over every other login method,
    # including DISABLE_BUILTIN_AUTH: no valid Access token, no admin session.
    if cloudflare_access.enabled():
        claims = cloudflare_access.verified_claims()
        if claims is None:
            return (
                _("Sign in through Cloudflare Access to reach the admin pages."),
                403,
            )
        logging.info(
            "Admin login via Cloudflare Access: %s",
            claims.get("email") or claims.get("common_name") or "unknown",
        )
        sign_in(AdminUser())
        _sign_in_ok()
        return redirect("/")

    if os.getenv("DISABLE_BUILTIN_AUTH", "").lower() == "true":
        sign_in(AdminUser(), remember=bool(request.form.get("remember")))
        _sign_in_ok()
        return redirect("/")

    # A new visit or a new attempt ends any earlier 2FA sign-in.
    two_factor.clear()

    # Pre-compute shared template context
    from app.models import LDAPConfiguration, WebAuthnCredential

    has_passkeys = WebAuthnCredential.query.first() is not None
    ldap_config = LDAPConfiguration.query.first()
    ldap_enabled = bool(
        ldap_config and ldap_config.enabled and ldap_config.allow_admin_bind
    )
    media_server_url = request.cookies.get("wizarr_media_server_url")

    if request.method in ("GET", "HEAD"):
        return render_template(
            "login.html",
            has_passkeys=has_passkeys,
            ldap_enabled=ldap_enabled,
            media_server_url=media_server_url,
            error=request.args.get("error"),
        )

    username = request.form.get("username")
    password = request.form.get("password")
    auth_method = request.form.get("auth_method", "local")

    # ── Handle LDAP authentication ─────────────────────────────────────
    if auth_method == "ldap":
        from .ldap_auth import handle_ldap_login

        success, message = handle_ldap_login(
            username, password, bool(request.form.get("remember"))
        )
        if success:
            _sign_in_ok()
        if success and two_factor.pending_user_id() is not None:
            # The account has a passkey. A passkey assertion must follow.
            return render_template(
                "login.html", show_2fa=True, username=username, has_passkeys=True
            )
        if success:
            return redirect("/")

        return render_template(
            "login.html",
            error=message,
            has_passkeys=has_passkeys,
            ldap_enabled=ldap_enabled,
            media_server_url=media_server_url,
            selected_auth_method=auth_method,
        )

    # ── 1) Multi-admin accounts (preferred) ────────────────────────────
    if (account := admin_identity.account_named(username)) and account.check_password(
        password
    ):
        # Check if this account has passkeys registered - if so, require 2FA
        from app.models import WebAuthnCredential

        _sign_in_ok()
        if WebAuthnCredential.query.filter_by(admin_account_id=account.id).first():
            # The password is correct. A passkey assertion must follow.
            two_factor.start(account.id, bool(request.form.get("remember")))
            return render_template(
                "login.html", show_2fa=True, username=username, has_passkeys=True
            )
        # No passkeys, allow direct login
        sign_in(account, remember=bool(request.form.get("remember")))
        return redirect("/")

    # Log failed login with IP
    logging.warning(
        "AUTH FAIL: Failed login for user %r from %s", username, _client_ip()
    )

    return render_template(
        "login.html",
        error=_("Invalid username or password"),
        has_passkeys=has_passkeys,
        ldap_enabled=ldap_enabled,
        media_server_url=media_server_url,
        selected_auth_method=auth_method,
    )


@auth_bp.route("/complete-2fa", methods=["POST"])
@limiter.limit(
    "10 per minute;50 per hour", key_func=_two_factor_key, deduct_when=_not_signed_in
)
@limiter.limit("100 per hour", deduct_when=_not_signed_in)
def complete_2fa():
    """Sign in an admin after the password check and a verified passkey."""
    user_id, remember = two_factor.consume()
    account = db.session.get(AdminAccount, user_id) if user_id else None

    if account is None:
        from app.models import WebAuthnCredential

        logging.warning(
            f"AUTH FAIL: 2FA sign-in without a verified passkey from {_client_ip()}"
        )
        has_passkeys = WebAuthnCredential.query.first() is not None
        return (
            render_template(
                "login.html",
                error=_("Authentication failed"),
                has_passkeys=has_passkeys,
            ),
            401,
        )

    sign_in(account, remember=remember)
    _sign_in_ok()
    return redirect("/")


# ── Logout ────────────────────────────────────────────────────────────


@auth_bp.route("/logout", methods=["GET", "POST"])
@login_required
def logout():
    """Sign out with a POST, which needs the CSRF token.

    A GET shows a page with the Logout button (the same POST form), and the
    admin stays signed in. Old bookmarks of /logout open that page.
    """
    if request.method != "POST":
        return render_template("logout.html")
    logout_user()
    # The CSRF token and any pending sign-in state end with the session. The
    # response deletes the "remember me" cookie (remember_cookie_deleted),
    # because session.clear() removes the mark that Flask-Login reads for it.
    session.clear()
    return remember_cookie_deleted(redirect(url_for("auth.login")))
