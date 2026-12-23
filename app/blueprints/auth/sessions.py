"""Sign-in sessions of the admin pages.

Each sign-in gives the browser a new session id and a new CSRF token
(renew_session): the password step of a passkey sign-in, each completed
sign-in (sign_in), and a sign-in with the "remember me" cookie. The stored
session of the old id is removed.

A password change, a passkey reset or a passkey removal gives the account a
new session token (AdminAccount.rotate_session_token). That ends every
session and remember cookie of the account, also the session of the browser
that made the change. keep_signed_in() signs that browser in again, with a
new session id.

A request of the same browser that loaded the old session and ends later
does not store it again (app/security/session_end.py).
"""

from flask import current_app, g, request, session
from flask_login import current_user, login_user, user_loaded_from_cookie

from app.models import AdminAccount


def renew_session() -> None:
    """Give the session a new id and a new CSRF token.

    The session keeps its other data. Flask-Session removes the stored
    session of the old id and stores the session under the new id at the end
    of the request. The next page gets a new CSRF token. Call it when the
    session has data: regenerate() does not change an empty session.
    """
    field = current_app.config.get("WTF_CSRF_FIELD_NAME", "csrf_token")
    session.pop(field, None)
    g.pop(field, None)  # the token that Flask-WTF keeps for this request
    _new_session_id()


def _new_session_id() -> None:
    """Give the session a new id. The session keeps all its data."""
    current_app.session_interface.regenerate(session)  # ty: ignore[unresolved-attribute]


def sign_in(user, remember: bool = False) -> None:
    """Sign *user* in with a new session id and a new CSRF token."""
    login_user(user, remember=remember)
    renew_session()


@user_loaded_from_cookie.connect
def _renew_after_remember_cookie(_app, **_extra) -> None:
    """A sign-in with the "remember me" cookie also gets a new session id."""
    renew_session()


def remember_cookie_deleted(response):
    """Delete the "remember me" cookie of this browser in *response*.

    The deletion has the attributes of the cookie: a browser changes a
    __Secure- or __Host- cookie only with a Secure Set-Cookie. With
    REMEMBER_COOKIE_SECURE=auto, app/security/cookies.py adds Secure on HTTPS.
    """
    config = current_app.config
    response.delete_cookie(
        config.get("REMEMBER_COOKIE_NAME", "remember_token"),
        domain=config.get("REMEMBER_COOKIE_DOMAIN"),
        path=config.get("REMEMBER_COOKIE_PATH", "/"),
        secure=bool(config.get("REMEMBER_COOKIE_SECURE", False)),
        httponly=bool(config.get("REMEMBER_COOKIE_HTTPONLY", True)),
        samesite=config.get("REMEMBER_COOKIE_SAMESITE"),
    )
    return response


def is_current_admin(account: AdminAccount) -> bool:
    """True when the account is the admin of this request."""
    return isinstance(current_user, AdminAccount) and current_user.id == account.id


def keep_signed_in() -> None:
    """Sign this browser in again with the new session identity.

    The session gets a new id: a request that loaded the session with the old
    identity and ends later cannot store it again. The CSRF token stays,
    because the page that made the change stays open. The remember cookie is
    renewed only when the browser has one.
    """
    account = current_user._get_current_object()  # type: ignore[attr-defined]
    remember_cookie = current_app.config.get("REMEMBER_COOKIE_NAME", "remember_token")
    login_user(account, remember=remember_cookie in request.cookies)
    _new_session_id()
