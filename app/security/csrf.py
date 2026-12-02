"""CSRF protection for each state-changing request.

Flask-WTF checks the token on each POST, PUT, PATCH and DELETE request. The
browser sends the token in one of two ways:

* a hidden ``csrf_token`` field in each plain HTML form;
* an ``X-CSRFToken`` header. ``static/js/request-guard.js`` adds it to each
  htmx request and to each same-origin ``fetch()`` call. It reads the token
  from the ``csrf-token`` meta tag in ``base.html``.

Only one type of request does not need a token, see :func:`is_exempt`.
"""

import hashlib
import logging

from flask import current_app, request, session
from flask_babel import gettext as _
from flask_wtf.csrf import CSRFError, CSRFProtect

from .responses import refused

csrf = CSRFProtect()

logger = logging.getLogger("wizarr.security")


def is_exempt() -> bool:
    """Return True for a request that does not need a CSRF token.

    REST API calls (``/api``) with a valid ``X-API-Key`` header and no
    signed-in session. A page on another site cannot add a custom header to a
    request without a CORS preflight, and Wizarr allows no cross-origin
    requests. An API call from a browser that has an admin session needs a
    token, with or without a key header.

    No other route needs an exemption: Wizarr receives no webhooks or POST
    callbacks from other services, and /health is a GET.
    """
    if request.blueprint != "api":
        return False
    presented = request.headers.get("X-API-Key")
    if not presented or session.get("_user_id"):
        return False
    return _known_api_key(presented)


def _known_api_key(presented: str) -> bool:
    """True for an active API key, found as require_api_key finds it."""
    from app.models import ApiKey

    digest = hashlib.sha256(presented.encode("utf-8")).hexdigest()
    return ApiKey.query.filter_by(key_hash=digest, is_active=True).first() is not None


def _check_token():
    config = current_app.config
    if not config.get("WTF_CSRF_ENABLED", True):
        return
    if request.method not in config["WTF_CSRF_METHODS"]:
        return
    if is_exempt():
        return
    csrf.protect()


def _no_session_for_head(response):
    """Do not store a session that only holds the token of a HEAD request.

    A HEAD response has no body, so it cannot use the token that base.html
    made. Uptime checks send HEAD /login: without this, each check stores a
    new session file.
    """
    # Flask-Session adds "_permanent" to each session.
    if request.method == "HEAD" and set(session) - {"_permanent"} == {"csrf_token"}:
        session.clear()
    return response


def _csrf_failed(error: CSRFError):
    logger.info(
        "CSRF check failed for %s %s: %s",
        request.method,
        request.path,
        error.description,
    )
    return refused(
        400,
        kind="csrf",
        template="error/400.html",
        message=_(
            "This page is out of date or your session expired. "
            "Reload the page and try again."
        ),
    )


def init_csrf(app):
    """Check the CSRF token on each state-changing request to *app*."""
    # The Flask-WTF check can exempt a whole route, but not only the API calls
    # with a key. _check_token() does the check instead.
    app.config["WTF_CSRF_CHECK_DEFAULT"] = False
    csrf.init_app(app)
    app.before_request(_check_token)
    app.after_request(_no_session_for_head)
    app.register_error_handler(CSRFError, _csrf_failed)
