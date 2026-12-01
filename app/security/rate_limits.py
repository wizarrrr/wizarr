"""Rate limits: the per-app switch and the 429 response.

The limits are on the routes (``@limiter.limit``). The key is the client IP
that Flask sees: ``request.remote_addr``, after ProxyFix when
TRUST_PROXY_HEADERS is set. Without trusted proxy headers, all visitors
behind one reverse proxy share one IP. Thus the limits on the public invite
pages let a household join at the same time, and only the sign-in, 2FA and
password routes have strict limits.
"""

import functools
import logging
import math
import time

from flask import current_app, request
from flask_babel import gettext as _
from flask_limiter import RateLimitExceeded

from app.extensions import limiter

from .responses import refused

logger = logging.getLogger("wizarr.security")


@limiter.request_filter
def _limits_off_for_this_app() -> bool:
    """Skip the limits when the config of this app turns them off.

    The limiter object is global, and each init_app() sets its ``enabled``
    flag. This filter makes the config of each app decide (the tests create
    apps with and without limits in one process).
    """
    return not current_app.config.get("RATELIMIT_ENABLED", True)


def _retry_after(error: RateLimitExceeded) -> int:
    """Seconds until the limit that the request went over resets."""
    current = limiter.current_limit
    if current is not None and current.breached:
        # window[0] is the reset time. (RequestLimit.reset_at adds 1 second.)
        return max(1, math.ceil(current.window[0] - time.time()))
    return max(1, int(error.limit.limit.get_expiry()))


def _rate_limited(error: RateLimitExceeded):
    seconds = _retry_after(error)
    return refused(
        429,
        kind="rate-limit",
        template="error/429.html",
        message=_(
            "Too many attempts. Wait %(seconds)s seconds and try again.",
            seconds=seconds,
        ),
        headers={"Retry-After": str(seconds)},
    )


def untrusted_proxy_request() -> bool:
    """True for a request through a reverse proxy when TRUST_PROXY_HEADERS is off.

    Then Wizarr sees the IP of the proxy for all visitors, and the rate
    limits count all visitors together.
    """
    return bool(request.headers.get("X-Forwarded-For")) and not (
        current_app.config.get("TRUST_PROXY_HEADERS")
    )


@functools.cache
def _warn_untrusted_proxy() -> None:
    """Log the warning one time for each process."""
    logger.warning(
        "Requests come through a reverse proxy (X-Forwarded-For), but "
        "TRUST_PROXY_HEADERS is off: Wizarr sees the IP of the proxy for all "
        "visitors. Set TRUST_PROXY_HEADERS=true when only the proxy can reach "
        "Wizarr, so that the rate limits apply to each visitor."
    )


def _note_untrusted_proxy():
    if untrusted_proxy_request():
        _warn_untrusted_proxy()


def init_rate_limits(app):
    """Show a friendly 429 page with a Retry-After header.

    Also log a warning, and show a notice on the admin dashboard, when the
    requests come through a proxy that Wizarr does not trust.
    """
    app.register_error_handler(RateLimitExceeded, _rate_limited)
    app.before_request(_note_untrusted_proxy)
    app.context_processor(lambda: {"proxy_headers_notice": untrusted_proxy_request()})
