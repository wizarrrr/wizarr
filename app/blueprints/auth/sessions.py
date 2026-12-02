"""Keep the current browser signed in when its admin account changes.

A password change, a passkey reset or a passkey removal gives the account a
new session token (AdminAccount.rotate_session_token). That ends every
session and remember cookie of the account, also the session of the browser
that made the change. This module signs that browser in again.
"""

from flask import current_app, request
from flask_login import current_user, login_user

from app.models import AdminAccount


def is_current_admin(account: AdminAccount) -> bool:
    """True when the account is the admin of this request."""
    return isinstance(current_user, AdminAccount) and current_user.id == account.id


def keep_signed_in() -> None:
    """Sign this browser in again with the new session identity.

    The remember cookie is renewed only when the browser has one.
    """
    account = current_user._get_current_object()  # type: ignore[attr-defined]
    remember_cookie = current_app.config.get("REMEMBER_COOKIE_NAME", "remember_token")
    login_user(account, remember=remember_cookie in request.cookies)
