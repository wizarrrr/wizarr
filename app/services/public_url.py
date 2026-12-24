"""The address that invite and password reset links start with, when the
admin reaches Wizarr at a different address from their users."""

import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit

from flask import current_app, request
from flask_babel import gettext as _

from app.models import Settings

EXAMPLE = "https://join.example.com"

# The signs of an address, next to letters and numbers. Not here: spaces,
# control characters, the backslash, quotes and angle brackets.
_SIGNS = frozenset("-._~:/?#[]@!$&()*+,;=%")
# A host name, an IPv4 address or an IPv6 address in brackets, then a port.
_HOST_PORT = re.compile(
    r"(?P<host>\[[0-9a-f:.]+\]|(?:[a-z0-9._-]|[^\x00-\x7f])+)(?::(?P<port>[^:]*))?"
)
_PATH = re.compile(r"(?:[^%\[\]]|%[0-9A-Fa-f]{2})*")
# The first part of the path of the pages whose link an admin can copy.
_PAGES = frozenset(
    ("admin", "j", "join", "login", "reset", "settings", "setup", "wizard")
)


def parse_public_url(value: str) -> str:
    """Return the address *value* in the form that the links need.

    The scheme and the host get small letters: capital letters mean the same
    there, but not in a path. Spaces around the address and each ``/`` at its
    end go away. Raise ``ValueError`` with a message for the admin when *value*
    is not an address, or when it is the link of a page.
    """
    value = value.strip()
    not_correct = ValueError(
        _(
            "This address is not correct. Use an address like %(example)s.",
            example=EXAMPLE,
        )
    )
    # Before urlsplit: it removes tabs and line ends without an error.
    if not all(map(_can_be_in_address, value)):
        raise not_correct
    try:
        parts = urlsplit(value)
    except ValueError:
        raise not_correct from None
    if parts.scheme not in ("http", "https"):
        raise not_correct
    if "@" in parts.netloc:
        raise ValueError(_("Remove the user name and the password from the address."))
    match = _HOST_PORT.fullmatch(parts.netloc.lower())
    if not match or not _is_host(match["host"]) or not _PATH.fullmatch(parts.path):
        raise not_correct
    port = match["port"]
    if port is not None and not (
        re.fullmatch("[0-9]{1,5}", port) and 1 <= int(port) <= 65535
    ):
        raise ValueError(_("The port must be a number from 1 to 65535."))

    folders = parts.path.rstrip("/").split("/")
    page = next((i for i, name in enumerate(folders) if name in _PAGES), None)
    address = f"{parts.scheme}://{match[0]}{'/'.join(folders[:page])}"
    if page is not None or parts.query or parts.fragment:
        raise ValueError(
            _(
                "Give only the address, not a full link. "
                "Use an address like %(example)s.",
                example=address,
            )
        )
    return address


def _can_be_in_address(char: str) -> bool:
    if char.isascii():
        return char.isalnum() or char in _SIGNS
    # Letters, marks and numbers of all languages (https://jöin.example).
    return unicodedata.category(char)[0] in "LMN"


def _is_host(host: str) -> bool:
    try:
        if host.startswith("["):
            ipaddress.IPv6Address(host[1:-1])
            return True
        labels = host.split(".")
        # A browser reads a host with a number at its end as an IPv4 address.
        if labels[-1].isdigit():
            ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return len(host) <= 253 and all(
        0 < len(label) <= 63 and label[0] != "-" and label[-1] != "-"
        for label in labels
    )


def get_public_url() -> str | None:
    setting = Settings.query.filter_by(key="public_url").first()
    return (setting.value if setting else None) or None


def public_link(path: str, fallback_base: str) -> str:
    """*path* on the public address, or on *fallback_base* if there is none.

    The public address has its own folder (https://example.com/wizarr). The
    folder that a proxy gives (X-Forwarded-Prefix), and that ``url_for`` puts
    before the path, goes away then.
    """
    if public_url := get_public_url():
        return public_url + path.removeprefix(request.script_root)
    return fallback_base.rstrip("/") + path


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
