"""Rules for the URLs that an admin gives Wizarr to call.

Admins point Wizarr at media servers, companion apps and notification
services. These are often on the admin's own network (192.168.x.x, 10.x.x.x,
localhost, a Docker host name or a Tailscale 100.x.y.z address), so private,
loopback and CGNAT addresses stay allowed. Wizarr refuses only:

* a scheme other than http or https;
* a link-local address (169.254.0.0/16, fe80::/10), the AWS IPv6 metadata
  address (fd00:ec2::254) or the Alibaba Cloud metadata address
  (100.100.100.200). Cloud metadata services use these addresses. Media
  servers do not. An IPv6 address that carries one of these IPv4 addresses
  (IPv4-mapped, IPv4-compatible, NAT64 64:ff9b::/96, 6to4 2002::/16) is
  refused too.

One link-local address is allowed: 169.254.1.2, the host machine under
rootless Podman. An IPv6 address that carries it is still refused.

``url_error`` checks the text of a URL when an admin sends a form.
``guarded_session`` checks the address that each connection really goes to,
so it also refuses a host name that resolves to a refused address. It follows
a redirect only to the same scheme, host and port, or from http to https on
the same host and the default ports. The media clients share one guarded
session (``client_base.get_http_session``). When a proxy is set (HTTP_PROXY),
the proxy makes the connection, and Wizarr checks only the URL text.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from flask_babel import gettext as _
from requests.adapters import HTTPAdapter
from requests.sessions import SessionRedirectMixin
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import LocationParseError
from urllib3.util import parse_url
from wtforms.validators import ValidationError

ALLOWED_SCHEMES = frozenset({"http", "https"})

BLOCKED_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)

# Rootless Podman gives the host machine this address, so that the name
# host.containers.internal works (--map-guest-addr, see --network pasta in
# https://docs.podman.io/en/latest/markdown/podman-run.1.html).
PODMAN_HOST_ADDRESS = ipaddress.IPv4Address("169.254.1.2")

# IPv6 ranges whose last 32 bits are an IPv4 address. IPv4-mapped (::ffff:0:0/96)
# and 6to4 (2002::/16) have their own properties on IPv6Address.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")


class BlockedURLError(requests.exceptions.InvalidURL):
    """Wizarr refused to send a request to this URL."""


class BlockedAddress(Exception):
    """Raised by ``check_peer`` when a connection reaches a refused address.

    It is not an OSError, so urllib3 does not retry it or wrap it.
    ``_GuardedAdapter.send`` changes it into a ``BlockedURLError``.
    """


def _blocked_message() -> str:
    return _(
        "Wizarr does not connect to link-local or cloud metadata addresses "
        "(169.254.x.x, fe80::/10, fd00:ec2::254, 100.100.100.200). Use the LAN "
        "address or the host name of the server."
    )


def _addresses_to_check(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Return *address* and the IPv4 address that it carries, if any."""
    if isinstance(address, ipaddress.IPv4Address):
        return [address]
    embedded = address.ipv4_mapped or address.sixtofour
    if embedded is None and (address in _NAT64 or address in _IPV4_COMPATIBLE):
        embedded = ipaddress.IPv4Address(int(address) & 0xFFFF_FFFF)
    return [address] if embedded is None else [address, embedded]


def _address_is_blocked(host: str) -> bool:
    """Return True when *host* is an IP address that ``BLOCKED_NETWORKS`` refuses.

    ``PODMAN_HOST_ADDRESS`` is the only exception.
    A host name returns False: this function does not resolve names. Old IPv4
    forms such as ``2852039166`` or ``0xa9.0xfe.0xa9.0xfe`` are checked, because
    the system resolver accepts them as addresses.
    """
    # Remove an IPv6 zone (fe80::1%eth0) and the trailing dot of a full name.
    host = host.split("%", 1)[0].rstrip(".")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            address = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return False
    if address == PODMAN_HOST_ADDRESS:
        return False
    return any(
        candidate in network
        for candidate in _addresses_to_check(address)
        for network in BLOCKED_NETWORKS
    )


def _ascii_host(host: str) -> str:
    """Return *host* as requests sends it: IDNA-encoded when it is not ASCII.

    IDNA maps, for example, circled or full-width digits to ASCII digits.
    """
    if host.isascii():
        return host
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


def url_error(url: str | None, *, check_scheme: bool = True) -> str | None:
    """Return the reason Wizarr refuses to call *url*, or None if it is allowed.

    This function looks only at the text of the URL. It checks a literal IP
    address but does not resolve a host name. ``guarded_session`` checks the
    resolved address when it connects.

    Set *check_scheme* to False for URLs that are not HTTP URLs, for example
    Apprise URLs (``discord://...``). The host is still checked.
    """
    text = (url or "").strip()
    # A URL with a backslash or a control character is refused, so that the
    # host checked here is the host that urllib3 connects to.
    if "\\" in text or any(ord(char) < 0x20 or ord(char) == 0x7F for char in text):
        return _("The URL is not valid.")
    try:
        parts = urlsplit(text)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for a port that is not a number
    except ValueError:
        return _("The URL is not valid.")
    if check_scheme and parts.scheme.lower() not in ALLOWED_SCHEMES:
        return _("The URL must start with http:// or https://.")
    if check_scheme and not host:
        return _("The URL must include a host name or an IP address.")
    if host and _address_is_blocked(_ascii_host(host)):
        return _blocked_message()
    return None


def host_error(host: str) -> str | None:
    """As ``url_error``, for a host name or an IP address without a scheme."""
    if _address_is_blocked(_ascii_host(host)):
        return _blocked_message()
    return None


class OutboundURL:
    """WTForms validator that applies ``url_error``. An empty field passes."""

    def __call__(self, form, field):  # noqa: ARG002 - WTForms signature
        if field.data and (problem := url_error(field.data)):
            raise ValidationError(problem)


# ---------------------------------------------------------------------------
# Guarded HTTP session
# ---------------------------------------------------------------------------


def check_peer(sock: socket.socket) -> socket.socket:
    """Return *sock*, or close it and raise when its other end is a refused address."""
    if _address_is_blocked(sock.getpeername()[0]):
        sock.close()
        raise BlockedAddress
    return sock


class _GuardedHTTPConnection(HTTPConnection):
    def _new_conn(self) -> socket.socket:
        return check_peer(super()._new_conn())


class _GuardedHTTPSConnection(HTTPSConnection):
    def _new_conn(self) -> socket.socket:
        return check_peer(super()._new_conn())


class _GuardedHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _GuardedHTTPConnection  # ty: ignore[invalid-assignment]


class _GuardedHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _GuardedHTTPSConnection  # ty: ignore[invalid-assignment]


# A URL in the text of an error: an absolute URL, or the path that urllib3
# shows after "url: ".
_URL_IN_TEXT = re.compile(
    r"""(?:\b[a-z][a-z0-9+.-]*://|(?<=url: )/)[^\s'"<>()]*""", re.IGNORECASE
)


def _without_credentials(match: re.Match) -> str:
    url = match.group(0)
    try:
        parts = urlsplit(url)
    except ValueError:
        return re.split(r"[?#;]", url, maxsplit=1)[0]
    netloc = parts.netloc.rpartition("@")[2]
    path = parts.path.split(";", 1)[0]
    return urlunsplit((parts.scheme, netloc, path, "", ""))


def redact_urls(text: str) -> str:
    """Remove the user info, the query and the fragment of each URL in *text*.

    Some media clients send a credential in the query of a request (the
    Subsonic u, t and s, the apiKey of Kavita). Error texts and log lines
    show the URL without it.
    """
    return _URL_IN_TEXT.sub(_without_credentials, text)


def redact_exception(exc: BaseException) -> BaseException:
    """Remove URL credentials from the text of *exc* and its chained errors.

    Changes the exception in place, so that its type and attributes stay.
    Returns *exc*.
    """
    pending, seen = [exc], set()
    while pending:
        error = pending.pop()
        if error is None or id(error) in seen:
            continue
        seen.add(id(error))
        error.args = tuple(redact_urls(str(arg)) for arg in error.args)
        pending += [error.__cause__, error.__context__]
    return exc


class _RedactedErrorResponse(requests.Response):
    """A response whose raise_for_status() text has no URL credentials."""

    def raise_for_status(self):
        try:
            super().raise_for_status()
        except requests.HTTPError as exc:
            redact_exception(exc)
            raise


class _GuardedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {  # ty: ignore[invalid-assignment]
            "http": _GuardedHTTPConnectionPool,
            "https": _GuardedHTTPSConnectionPool,
        }

    def send(self, request, *args, **kwargs):
        try:
            return super().send(request, *args, **kwargs)
        except BlockedAddress:
            raise BlockedURLError(_blocked_message(), request=request) from None
        except requests.RequestException as exc:
            redact_exception(exc)
            raise

    def build_response(self, req, resp):
        response = super().build_response(req, resp)
        response.__class__ = _RedactedErrorResponse
        return response


def _origin(url: str) -> tuple[str, str, int] | None:
    """Return ``(scheme, host, port)`` as urllib3 reads *url*, or None."""
    try:
        parts = parse_url(url)
    except LocationParseError:
        return None
    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES or not parts.host:
        return None
    port = parts.port or (443 if scheme == "https" else 80)
    return scheme, parts.host.lower().rstrip("."), port


def _is_plex_tv(host: str) -> bool:
    return host == "plex.tv" or host.endswith(".plex.tv")


def _redirect_allowed(
    source: tuple[str, str, int] | None, target: tuple[str, str, int] | None
) -> bool:
    if source is None or target is None:
        return False
    if source == target:
        return True
    source_scheme, source_host, source_port = source
    target_scheme, target_host, target_port = target
    if source_host == target_host:
        # A reverse proxy that sends http to https on the default ports.
        return (source_scheme, source_port, target_scheme, target_port) == (
            "http",
            80,
            "https",
            443,
        )
    # The Plex client signs in to plex.tv through the shared media session.
    # Plex's own hosts can send each other there, over https only.
    return (
        _is_plex_tv(source_host)
        and _is_plex_tv(target_host)
        and target_scheme == "https"
    )


def _refuse_redirect_to_other_origin(response, *args, **kwargs):  # noqa: ARG001
    """Response hook: stop before requests follows a redirect to another origin.

    requests removes only the Authorization header when it follows a redirect
    to another host, and no header when only the port changes. This hook keeps
    headers such as X-Plex-Token, X-Emby-Token or X-API-Key on the origin that
    the request was for.
    """
    # Decode the Location header as requests does before it follows it.
    location = SessionRedirectMixin().get_redirect_target(response)
    if location is None:
        return
    target = None if "\\" in location else urljoin(response.url, location)
    if target is None or not _redirect_allowed(_origin(response.url), _origin(target)):
        raise BlockedURLError(
            _(
                "The server redirected to a different host or port. Wizarr "
                "does not follow it. Enter the address that the server "
                "redirects to."
            ),
            response=response,
        )


def guarded_session(
    session: requests.Session | None = None, **adapter_kwargs
) -> requests.Session:
    """Return *session* (or a new one) with the checks in this module added.

    *adapter_kwargs* go to the HTTPAdapter, for example ``pool_maxsize``. Use
    the session only for calls that follow redirects: a redirect to another
    origin raises ``BlockedURLError``.
    """
    session = requests.Session() if session is None else session
    adapter = _GuardedAdapter(**adapter_kwargs)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.hooks["response"].append(_refuse_redirect_to_other_origin)
    return session


def request(method: str, url: str, **kwargs) -> requests.Response:
    """Like ``requests.request``, with ``url_error`` and ``guarded_session``."""
    if problem := url_error(url):
        raise BlockedURLError(problem)
    with guarded_session() as session:
        return session.request(method, url, **kwargs)


def get(url: str, **kwargs) -> requests.Response:
    return request("get", url, **kwargs)


def post(url: str, **kwargs) -> requests.Response:
    return request("post", url, **kwargs)
