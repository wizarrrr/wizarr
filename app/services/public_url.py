"""The address that invite and password reset links start with, when the
admin reaches Wizarr at a different address from their users."""

from urllib.parse import urlsplit

from flask import current_app, request

from app.models import Settings


def parse_public_url(value: str) -> str:
    """Return *value* without its last ``/``. Raise ``ValueError`` if it isn't
    an http(s) address, or has a user name, a query or a fragment."""
    parts = urlsplit(value)
    if (
        parts.scheme not in ("http", "https")
        or not parts.netloc
        or "@" in parts.netloc
        or parts.query
        or parts.fragment
    ):
        raise ValueError(value)
    return value.rstrip("/")


def get_public_url() -> str | None:
    setting = Settings.query.filter_by(key="public_url").first()
    return (setting.value if setting else None) or None


def public_link(path: str, fallback_base: str) -> str:
    """*path* on the public address, or on *fallback_base* if there is none."""
    return (get_public_url() or fallback_base.rstrip("/")) + path


def browser_base() -> str:
    """The address where the admin has Wizarr open, without a ``/`` at the end."""
    # The browser sends its address in HX-Current-URL: the scheme, the host and
    # the port are right, also behind a proxy. The request can have an internal
    # address (http://127.0.0.1:5690), except when trusted proxy headers
    # (TRUST_PROXY_HEADERS) give the public host. Then a browser address with
    # another host is not needed, and the request decides. The request is also
    # the fallback when the header is missing or is not a web address.
    from_request = request.url_root.rstrip("/")
    try:
        browser = urlsplit(request.headers.get("HX-Current-URL", ""))
        same_host = browser.hostname == urlsplit(from_request).hostname
    except ValueError:
        return from_request
    if browser.scheme not in ("http", "https") or not browser.hostname:
        return from_request
    host_is_trusted = current_app.config.get(
        "TRUST_PROXY_HEADERS"
    ) and request.headers.get("X-Forwarded-Host")
    if host_is_trusted and not same_host:
        return from_request
    # The part before "@" is a user name and a password: never for a guest.
    return f"{browser.scheme}://{browser.netloc.rpartition('@')[2]}"
