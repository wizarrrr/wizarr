"""The Secure attribute of the session and "remember me" cookies.

With SESSION_COOKIE_SECURE=auto or REMEMBER_COOKIE_SECURE=auto (the default),
the cookie gets the Secure attribute on each request that Flask sees as HTTPS
(request.is_secure, which follows X-Forwarded-Proto only with
TRUST_PROXY_HEADERS). A plain-HTTP install keeps cookies that work. Explicit
true or false values go to Flask, Flask-Session and Flask-Login unchanged.

Flask-Session sets the session cookie in save_session(), after all
after_request functions, so the wrapper below changes the cookies there.

Behind an HTTPS reverse proxy without TRUST_PROXY_HEADERS, Flask sees plain
HTTP and the "auto" cookies get no Secure attribute. The admin dashboard then
shows a notice (insecure_cookie_notice).
"""

import re

from flask import current_app, request

_SECURE = re.compile(r";\s*secure\s*(;|$)", re.IGNORECASE)


def _auto_cookie_names(app) -> set[str]:
    config = app.config
    names = set()
    if config.get("SESSION_COOKIE_SECURE_AUTO"):
        names.add(config.get("SESSION_COOKIE_NAME", "session"))
    if config.get("REMEMBER_COOKIE_SECURE_AUTO"):
        names.add(config.get("REMEMBER_COOKIE_NAME", "remember_token"))
    return names


def add_secure_on_https(app, response) -> None:
    """Add Secure to the "auto" cookies of an HTTPS response."""
    if not request.is_secure:
        return
    names = _auto_cookie_names(app)
    cookies = response.headers.getlist("Set-Cookie")
    if not names or not cookies:
        return
    changed = []
    for cookie in cookies:
        name = cookie.split("=", 1)[0].strip()
        if name in names and not _SECURE.search(cookie):
            cookie = f"{cookie}; Secure"
        changed.append(cookie)
    response.headers.setlist("Set-Cookie", changed)


def session_cookie_secure() -> bool:
    """True when the session cookie of this response has the Secure attribute."""
    config = current_app.config
    return bool(
        config.get("SESSION_COOKIE_SECURE")
        or (config.get("SESSION_COOKIE_SECURE_AUTO") and request.is_secure)
    )


class SecureCookieSessionInterface:
    """Wrap the session interface and add Secure to the "auto" cookies."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def open_session(self, app, req):
        return self._inner.open_session(app, req)

    def save_session(self, app, session, response):
        result = self._inner.save_session(app, session, response)
        add_secure_on_https(app, response)
        return result


def https_proxy_not_trusted() -> bool:
    """True when a proxy says HTTPS but the "auto" cookies get no Secure."""
    forwarded = request.headers.get("X-Forwarded-Proto", "")
    return (
        forwarded.split(",")[0].strip().lower() == "https"
        and not request.is_secure
        and bool(_auto_cookie_names(current_app))
    )


def init_cookies(app) -> None:
    app.session_interface = SecureCookieSessionInterface(app.session_interface)  # type: ignore[assignment]
    app.context_processor(lambda: {"insecure_cookie_notice": https_proxy_not_trusted()})
