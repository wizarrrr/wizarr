"""A random id for a browser, in a cookie of its own.

An invitation for a number of people uses it to know which browser took a
place. The session is not the right store for this: each request writes the
whole session at its end, so two requests of one browser at the same time lose
the changes of one of them. This cookie does not change between two requests.

The database gets only the SHA-256 of the id.
"""

import hashlib
import secrets

from flask import after_this_request, has_request_context, request

from app.security.cookies import session_cookie_secure

COOKIE = "wizarr_browser"
MAX_AGE = 7 * 86400  # 7 days, from the last page or join


def _id() -> str | None:
    # keep() stores a new id here: the cookie comes with the next request.
    return request.environ.get(COOKIE) or request.cookies.get(COOKIE)


def current() -> str | None:
    """The SHA-256 of the id of this browser, or None when it has no id."""
    value = _id() if has_request_context() else None
    return hashlib.sha256(value.encode()).hexdigest() if value else None


def keep() -> None:
    """Give this browser an id, or keep its id for 7 more days."""
    value = request.environ[COOKIE] = _id() or secrets.token_urlsafe(32)

    @after_this_request
    def set_cookie(response):
        response.set_cookie(
            COOKIE,
            value,
            max_age=MAX_AGE,
            secure=session_cookie_secure(),
            httponly=True,
            samesite="Lax",
        )
        return response
