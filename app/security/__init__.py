"""Request integrity: CSRF tokens, rate limits, cookie flags and security headers."""

from .cookies import init_cookies
from .csrf import init_csrf
from .headers import init_headers
from .rate_limits import init_rate_limits
from .session_end import init_session_end


def init_security(app):
    """Turn on the CSRF check, the rate limit responses, the cookie flags and the headers."""
    init_csrf(app)
    init_rate_limits(app)
    # Before init_cookies: it wraps the Flask-Session interface directly.
    init_session_end(app)
    init_cookies(app)
    init_headers(app)
