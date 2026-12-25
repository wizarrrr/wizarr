"""The address of a media server that a visitor can open.

Some users reach Wizarr and the media servers on one network (at home, a VPN),
others on another one (the internet, a second VPN), with other names. A server
has one external URL. An admin can add more of them, each one for an address of
Wizarr: a visitor who opened Wizarr on that address gets that URL.

The URLs are in one row of ``Settings``, as JSON:
``{"<server id>": {"<address of Wizarr>": "<external URL>"}}``.
"""

import json
import logging
from urllib.parse import urlsplit

from flask import has_request_context, request
from flask_babel import gettext as _

from app.extensions import db
from app.models import MediaServer, Settings
from app.utils.urls import http_url

SETTING_KEY = "external_urls_by_address"


def parse_lines(text: str | None) -> dict[str, str]:
    """Read the field of the server form: ``address = URL``, one on each line.

    The address is a host name or an IP address, with a port if needed. A
    full address (``https://join.example.com/``) also works: only its host
    and port count. Raise ``ValueError`` with a message for the admin when a
    line is not correct.
    """
    urls: dict[str, str] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        address, separator, url = line.partition("=")
        host = _host(address)
        external_url = http_url(url)
        if not separator or not host or not external_url:
            raise ValueError(
                _(
                    "This line is not correct: %(line)s. Use a line like %(example)s.",
                    line=line,
                    example="join.example.com = https://media.example.com",
                )
            )
        if host in urls:
            raise ValueError(
                _("The address %(address)s is there more than once.", address=host)
            )
        urls[host] = external_url
    return urls


def _host(address: str) -> str | None:
    """The host and the port of *address* in small letters, or None."""
    address = address.strip().lower()
    if "://" not in address:
        address = f"//{address}"
    try:
        parts = urlsplit(address)
        port = parts.port  # raises for a port that is not a number
        host = parts.hostname or ""
        if ":" not in host:
            # A browser sends an international name in ASCII (xn--...).
            host = host.encode("idna").decode()
    except ValueError:
        return None
    if not host or "@" in parts.netloc or "*" in host or any(map(str.isspace, host)):
        return None
    if ":" in host:
        host = f"[{host}]"
    # A browser does not send the standard port of the scheme.
    standard = {"http": (80,), "https": (443,)}.get(parts.scheme, (80, 443))
    if port is None or port in standard:
        return host
    return f"{host}:{port}"


def _stored() -> dict[str, dict[str, str]]:
    setting = Settings.query.filter_by(key=SETTING_KEY).first()
    if not setting or not setting.value:
        return {}
    try:
        value = json.loads(setting.value)
    except ValueError:
        logging.warning("The setting %s is not valid JSON.", SETTING_KEY)
        return {}
    return value if isinstance(value, dict) else {}


def as_lines(server_id: int) -> str:
    """The URLs of a server in the form that ``parse_lines`` reads."""
    urls = _stored().get(str(server_id), {})
    return "\n".join(f"{address} = {url}" for address, url in urls.items())


def store(server_id: int, urls: dict[str, str]) -> None:
    """Set the URLs of a server. An empty *urls* removes them. No commit."""
    stored = _stored()
    before = stored.pop(str(server_id), {})
    if urls == before:
        return
    if urls:
        stored[str(server_id)] = urls
    setting = Settings.query.filter_by(key=SETTING_KEY).first()
    if setting is None:
        setting = Settings(key=SETTING_KEY)
        db.session.add(setting)
    setting.value = json.dumps(stored)


def external_url_for_visitor(server: MediaServer) -> str | None:
    """The external URL of *server* for the person who sent this request.

    The visitor only selects one of the URLs that the admin typed: a false
    ``Host`` header cannot give another URL.
    """
    if has_request_context() and (urls := _stored().get(str(server.id))):
        host = request.host.lower()
        # A line without a port is for all ports.
        without_port = _host(host.rpartition(":")[0]) if ":" in host else None
        for address in (host, without_port):
            if address and address in urls:
                return urls[address]
    return server.external_url
