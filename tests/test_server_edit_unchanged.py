"""The Servers edit form saves without a connection check when nothing of the
connection changed.

The check ran on each save. An admin whose server was offline, or whose
Navidrome is behind a reverse proxy that passes only ``/rest``, could not
rename the server or change its libraries. The server type, the URL and the
key decide the connection: when all three are the stored values, the check
has nothing new to say.
"""

import base64

import pytest

from app.extensions import db
from app.models import Library, MediaServer

SERVER_TYPES = ["navidrome", "jellyfin", "plex", "kavita", "audiobookshelf"]


@pytest.fixture
def checks(monkeypatch):
    """Record each connection check. Each check fails, as for an offline server."""
    calls = []

    def check(server_type, url, key):
        calls.append((server_type, url, key))
        return False, "Connection refused"

    monkeypatch.setattr("app.services.server_form.check_server_connection", check)
    return calls


def _server(session, server_type="navidrome", api_key="stored-key"):
    server = MediaServer(
        name="Old Name",
        server_type=server_type,
        url="http://media.local:4533",
        api_key=api_key,
        verified=True,
    )
    session.add(server)
    session.commit()
    session.add_all(
        [
            Library(external_id="1", name="One", server_id=server.id, enabled=True),
            Library(external_id="2", name="Two", server_id=server.id, enabled=True),
        ]
    )
    session.commit()
    return server


def _form(server, **changes):
    return {
        "server_name": "New Name",
        "server_type": server.server_type,
        "server_url": server.url,
        "external_url": "",
        "api_key": server.api_key or "",
        **changes,
    }


def _edit(admin_client, server, form):
    return admin_client.post(f"/settings/servers/{server.id}/edit", data=form)


@pytest.mark.parametrize("server_type", SERVER_TYPES)
def test_a_rename_of_an_offline_server_is_saved(
    admin_client, session, checks, server_type
):
    server = _server(session, server_type)

    response = _edit(admin_client, server, {**_form(server), "libraries": "2"})

    assert response.status_code in {302, 303}
    assert checks == []
    db.session.refresh(server)
    assert server.name == "New Name"
    assert (server.server_type, server.url, server.api_key) == (
        server_type,
        "http://media.local:4533",
        "stored-key",
    )
    enabled = {lib.name: lib.enabled for lib in server.libraries}
    assert enabled == {"One": False, "Two": True}


def test_a_server_without_a_key_is_saved(admin_client, session, checks):
    server = _server(session, api_key=None)

    response = _edit(admin_client, server, _form(server))

    assert response.status_code in {302, 303}
    assert checks == []


@pytest.mark.parametrize(
    "change",
    [
        {"server_url": "http://other.local:4533"},
        {"api_key": "other-key"},
        {"server_type": "jellyfin"},
        # The route stores the typed URL with its slash, so this is a change.
        {"server_url": "http://media.local:4533/"},
        {"api_key": "stored key"},
        # The password of Navidrome can start or end with a space.
        {"api_key": "stored-key "},
        {"api_key": " stored-key"},
        {"server_type": "Navidrome"},
    ],
    ids=[
        "url",
        "key",
        "type",
        "url-slash",
        "key-inside",
        "password-space-after",
        "password-space-before",
        "type-case",
    ],
)
def test_a_change_of_the_connection_is_checked(admin_client, session, checks, change):
    server = _server(session)

    response = _edit(admin_client, server, _form(server, **change))

    assert len(checks) == 1
    assert response.status_code == 200
    assert "Connection refused" in response.get_data(as_text=True)
    db.session.refresh(server)
    assert server.name == "Old Name"
    assert (server.server_type, server.url, server.api_key) == (
        "navidrome",
        "http://media.local:4533",
        "stored-key",
    )


@pytest.mark.parametrize("stored", ["stored-key", "stored-key ", "\tstored-key"])
@pytest.mark.parametrize("typed", ["stored-key", " stored-key\n"])
def test_white_space_around_the_key_is_not_a_change(
    admin_client, session, checks, stored, typed
):
    server = _server(session, "jellyfin", api_key=stored)

    response = _edit(admin_client, server, _form(server, api_key=typed))

    assert response.status_code in {302, 303}
    assert checks == []
    db.session.refresh(server)
    assert (server.name, server.api_key) == ("New Name", "stored-key")


@pytest.mark.parametrize("password", ["pass-word ", " pass-word", " pass word "])
def test_a_rename_keeps_the_navidrome_password_with_its_spaces(
    admin_client, session, checks, password
):
    server = _server(session, api_key=password)

    response = _edit(admin_client, server, _form(server))

    assert response.status_code in {302, 303}
    assert checks == []
    db.session.refresh(server)
    assert (server.name, server.api_key) == ("New Name", password)


ADDRESS = "http://media.local:4533"


@pytest.mark.parametrize("stored", [ADDRESS, f"{ADDRESS} ", f"\t{ADDRESS}"])
@pytest.mark.parametrize("typed", [ADDRESS, f" {ADDRESS}\n"])
def test_white_space_around_the_address_is_not_a_change(
    admin_client, session, checks, stored, typed
):
    server = _server(session)
    server.url = stored
    session.commit()

    response = _edit(admin_client, server, _form(server, server_url=typed))

    assert response.status_code in {302, 303}
    assert checks == []
    db.session.refresh(server)
    assert (server.name, server.url) == ("New Name", ADDRESS)


def test_a_bad_external_url_is_refused_without_a_connection_change(
    admin_client, session, checks
):
    server = _server(session)

    response = _edit(
        admin_client, server, _form(server, external_url="javascript:alert(1)")
    )

    assert response.status_code == 200
    assert "External URL must start with" in response.get_data(as_text=True)
    assert checks == []
    db.session.refresh(server)
    assert server.name == "Old Name"


def test_a_romm_form_without_the_password_is_checked(admin_client, session, checks):
    """The RomM form does not show the stored password, so the key is not known."""
    key = base64.b64encode(b"romm-admin:s3cret-pass").decode()
    server = _server(session, "romm", api_key=key)
    form = _form(server, server_username="romm-admin", server_password="")
    form.pop("api_key")

    _edit(admin_client, server, form)

    assert len(checks) == 1
    db.session.refresh(server)
    assert server.api_key == key


def test_a_romm_form_with_the_stored_credentials_is_saved(
    admin_client, session, checks
):
    key = base64.b64encode(b"romm-admin:s3cret-pass").decode()
    server = _server(session, "romm", api_key=key)
    form = _form(server, server_username="romm-admin", server_password="s3cret-pass")
    form.pop("api_key")

    response = _edit(admin_client, server, form)

    assert response.status_code in {302, 303}
    assert checks == []
    db.session.refresh(server)
    assert (server.name, server.api_key) == ("New Name", key)
