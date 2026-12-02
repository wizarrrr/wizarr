"""Request integrity: CSRF tokens and rate limits."""

from .cookies import init_cookies
from .csrf import init_csrf
from .rate_limits import init_rate_limits


def init_security(app):
    """Turn on the CSRF check, the rate limit responses and the cookie flags."""
    init_csrf(app)
    init_rate_limits(app)
    init_cookies(app)
