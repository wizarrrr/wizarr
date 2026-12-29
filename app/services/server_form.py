"""The form of a new media server: its check and the new MediaServer.

The "Add Server" dialog of Servers (media_servers blueprint) and the
"Connect your media server" step of the setup wizard (setup blueprint) send
the same fields: server_name, server_type, server_url, external_url,
api_key (server_username and server_password for RomM) and the option
switches. Both use these functions, so a server from the wizard is the same
as a server from the dialog.
"""

import base64
import logging
from collections.abc import Mapping

from flask_babel import gettext as _

from app.extensions import db
from app.models import Library, MediaServer
from app.services import left_out_accounts
from app.services.media.service import (
    check_server_connection,
    invalidate_server_caches,
    list_users_for_server,
)
from app.services.server_address import parse_lines, store
from app.utils.urls import http_url


def typed_values(form: Mapping[str, str]) -> dict[str, str]:
    """The values of *form* that the admin typed, without the password.

    A server form that renders again after a failed connection test shows
    these values, so that the admin does not have to type them again.
    """
    values = dict(form.items())
    values.pop("server_password", None)
    return values


def _clean_key(server_type: str | None, key: str) -> str:
    """*key* without the white space at its start and its end.

    A server refuses a key that was copied with a space. The "key" of
    Navidrome is the password of an account. A password can start or end with
    a space, so it stays exactly as it is.
    """
    return key if server_type == "navidrome" else key.strip()


def read_connection(data: dict) -> None:
    """Put the address and the key that Wizarr uses in *data*.

    Each form of a server uses this function. ``data["server_url"]`` and
    ``data["api_key"]`` lose the white space at the start and the end
    (``_clean_key``). Nothing inside them changes. For RomM, the key is the
    token of server_username and server_password.
    """
    data["server_url"] = (data.get("server_url") or "").strip()
    if key := data.get("api_key"):
        data["api_key"] = _clean_key(data.get("server_type"), key)
    if data.get("server_type") != "romm":
        return
    username = (data.get("server_username") or "").strip()
    password = (data.get("server_password") or "").strip()
    if username and password:
        data["api_key"] = base64.b64encode(f"{username}:{password}".encode()).decode()


def connection_unchanged(server: MediaServer, data: dict) -> bool:
    """True when the form has the stored server type, URL and key of *server*.

    These three decide the connection. With all three unchanged, a save
    changes only the name, the options or the libraries, and a connection
    check has nothing new to say. For RomM the key comes from the typed
    username and password: the form does not show the stored password, so
    an empty password field is a changed key.

    The values are compared as the edit route stores them: a slash more in
    the URL is a new URL, and it is checked. The white space that
    ``read_connection`` removes is not a change, also when the stored URL or
    key still has it: the save removes it. A key that is not there is the
    same as an empty key.
    """
    typed = dict(data)
    read_connection(typed)
    return (
        typed.get("server_type") == server.server_type
        and typed["server_url"] == server.url.strip()
        and (typed.get("api_key") or "")
        == _clean_key(server.server_type, server.api_key or "")
    )


def check_connection(data: dict, *, connect: bool = True) -> tuple[bool, str]:
    """Check the form, then the connection: (ok, error message).

    The external URL comes first, so a bad form makes no request to the
    media server. Pages link to it, so only http and https URLs count. The
    connection check refuses the URLs that the outbound guard refuses
    (app/services/outbound.py).

    With ``connect=False`` only the form is checked. The edit form uses it
    when the connection did not change (``connection_unchanged``), so that
    an admin can rename a server that is offline.
    """
    external_url = (data.get("external_url") or "").strip()
    if external_url and not http_url(external_url):
        return False, _("External URL must start with http:// or https://")
    try:
        parse_lines(data.get("external_urls_by_address"))
    except ValueError as exc:
        return False, str(exc)
    read_connection(data)
    if not connect:
        return True, ""
    return check_server_connection(
        data["server_type"], data["server_url"], data.get("api_key") or ""
    )


def create_server(data: dict, libraries: list[str] | None = None) -> MediaServer:
    """Add the server of a form that check_connection() accepted.

    *libraries* are the external IDs of the libraries that the admin chose.
    After the commit, the caches of the server ID are cleared and the users
    of the server are synced.
    """
    server = MediaServer()
    server.name = data["server_name"]
    server.server_type = data["server_type"]
    server.url = data["server_url"]
    server.api_key = data.get("api_key")
    server.external_url = http_url(data.get("external_url"))
    # Universal options (work for all server types)
    server.allow_downloads = bool(data.get("allow_downloads"))
    server.allow_live_tv = bool(data.get("allow_live_tv"))
    server.allow_mobile_uploads = bool(data.get("allow_mobile_uploads"))
    server.hide_users_from_login = bool(data.get("hide_users_from_login"))
    server.verified = True
    db.session.add(server)
    db.session.flush()  # gives the server its ID
    # Also without the field: a new server can reuse the ID of a deleted one.
    left_out_accounts.clear(server.id)
    store(server.id, parse_lines(data.get("external_urls_by_address")))
    db.session.commit()

    if libraries:
        for fid in libraries:
            lib = Library.query.filter_by(external_id=fid, server_id=server.id).first()
            if lib:
                lib.enabled = True
            else:
                lib = Library()
                lib.external_id = fid
                lib.name = fid
                lib.server_id = server.id
                lib.enabled = True
                db.session.add(lib)
        db.session.commit()

    # A new server can reuse the id of a deleted one. Forget any state that
    # is kept for that id.
    invalidate_server_caches(server.id)

    # Sync the users of the new server. A failure does not stop the creation.
    try:
        list_users_for_server(server)
    except Exception as exc:
        logging.error("Failed to sync users for new server %s: %s", server.name, exc)
    return server
