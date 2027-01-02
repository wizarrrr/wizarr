"""The key and the address of a media server: the white space around them, and
a refused key.

The setup wizard, "Add Server", "Edit Server" and "Scan Libraries" read both
with one function (app/services/server_form.py). The requests go to a
small server in this process.
"""

import base64
import json
import logging

import pytest
from structlog.testing import capture_logs

from app.models import AdminAccount, MediaServer
from app.services.media.service import CLIENTS
from tests.local_server import local_server

KEY = "Key with 1 space-42"
TWO_LINES = "FirstPart42\r\nSecondPart42"
PASTED = ["{} ", " {}", "\t{}\r\n", "\u00a0{}\u00a0"]
# The "key" of Navidrome is the password of an account.
WITH_A_KEY = sorted(set(CLIENTS) - {"navidrome"})
ROMM = base64.b64encode(b"admin:Pass-42").decode()
# Drop and Calibre-Web NextGen have their own text for a refused token.
KEY_TYPES = ["jellyfin", "emby", "audiobookshelf", "komga", "kavita"]
NEW_KEY = "Check the key, or create a new key on the server and enter it in Wizarr."


@pytest.fixture
def checks(monkeypatch):
    """Record each connection check. Each check is good, and no user sync runs."""
    calls = []

    def check(server_type, url, key):
        calls.append((server_type, url, key))
        return True, ""

    monkeypatch.setattr("app.services.server_form.check_server_connection", check)
    monkeypatch.setattr("app.services.server_form.list_users_for_server", list)
    return calls


@pytest.fixture
def media_server():
    """A server that answers each path in ``answers`` with a status code.

    A key opens Jellyfin only when it is exactly KEY.
    """
    answers: dict[str, int] = {}

    def answer(_method, path, headers, _body):
        path = path.split("?", 1)[0]
        if path in answers:
            return answers[path], {}, '{"token": "jwt"}'
        if path in ("/System/Info", "/Library/MediaFolders"):
            good = headers["Authorization"] == f'MediaBrowser Token="{KEY}"'
            items = {"Items": [{"Id": "1", "Name": "Movies"}]}
            return (200, {}, json.dumps(items)) if good else (401, {}, "")
        return 200, {}, '{"token": "jwt"}'

    with local_server(answer) as url:
        yield url, answers


def _form(url="http://media.lan", key=KEY, server_type="jellyfin", **fields):
    return {
        "server_name": "Films",
        "server_type": server_type,
        "server_url": url,
        "api_key": key,
        **fields,
    }


def _stored(session, key, url="http://media.lan", server_type="jellyfin"):
    server = MediaServer(name="Old", server_type=server_type, url=url, api_key=key)
    session.add(server)
    session.commit()
    return server


# ─── White space around the key ─────────────────────────────────────────────


@pytest.mark.parametrize("server_type", WITH_A_KEY)
@pytest.mark.parametrize("route", ["/settings/servers/create", "/setup/server"])
def test_a_new_server_gets_the_key_without_the_space(
    admin_client, session, checks, route, server_type
):
    for pasted in PASTED:
        MediaServer.query.delete()
        session.commit()

        admin_client.post(
            route, data=_form(key=pasted.format(KEY), server_type=server_type)
        )

        assert checks.pop() == (server_type, "http://media.lan", KEY)
        assert MediaServer.query.one().api_key == KEY


@pytest.mark.parametrize("server_type", WITH_A_KEY)
def test_an_edit_saves_the_key_without_the_space(
    admin_client, session, checks, server_type
):
    server = _stored(session, "old-key", server_type=server_type)

    admin_client.post(
        f"/settings/servers/{server.id}/edit",
        data=_form(key=f" {KEY}\n", server_type=server_type),
    )

    assert checks == [(server_type, "http://media.lan", KEY)]
    session.refresh(server)
    assert server.api_key == KEY


def test_the_connection_test_of_the_setup_uses_the_clean_key(
    admin_client, session, checks
):
    admin_client.post("/setup/server/test", data=_form(key=f"{KEY} "))

    assert checks == [("jellyfin", "http://media.lan", KEY)]


def test_the_library_scan_uses_the_clean_key(admin_client, media_server):
    url, _answers = media_server

    page = admin_client.post(
        "/settings/scan-libraries", data=_form(url, key=f" {KEY} ")
    ).get_data(as_text=True)

    assert "Movies" in page


def test_the_library_scan_of_romm_uses_the_username_and_password(
    admin_client, monkeypatch
):
    """The same key as the save, also with a key of another type in the form."""
    tokens = []
    monkeypatch.setattr(
        "app.blueprints.settings.routes.scan_media",
        lambda url, token, server_type: tokens.append(token) or {},
    )

    admin_client.post(
        "/settings/scan-libraries",
        data=_form(
            key="typed-for-jellyfin",
            server_type="romm",
            server_username="admin",
            server_password="Pass-42 ",
        ),
    )

    assert tokens == [ROMM]


# ─── The password of Navidrome ──────────────────────────────────────────────


@pytest.mark.parametrize("route", ["/settings/servers/create", "/setup/server"])
def test_a_new_navidrome_gets_the_password_as_typed(
    admin_client, session, checks, route
):
    for password in [f" {KEY}", f"{KEY} ", f"\u00a0{KEY}\u00a0"]:
        MediaServer.query.delete()
        session.commit()

        admin_client.post(route, data=_form(key=password, server_type="navidrome"))

        assert checks.pop() == ("navidrome", "http://media.lan", password)
        assert MediaServer.query.one().api_key == password


def test_an_edit_saves_the_navidrome_password_as_typed(admin_client, session, checks):
    server = _stored(session, KEY, server_type="navidrome")

    admin_client.post(
        f"/settings/servers/{server.id}/edit",
        data=_form(key=f" {KEY} ", server_type="navidrome"),
    )

    assert checks == [("navidrome", "http://media.lan", f" {KEY} ")]
    session.refresh(server)
    assert server.api_key == f" {KEY} "


def test_the_other_checks_use_the_navidrome_password_as_typed(
    admin_client, checks, monkeypatch
):
    monkeypatch.setattr(
        "app.blueprints.settings.routes.scan_media",
        lambda url, token, server_type: checks.append((server_type, url, token)) or {},
    )
    form = _form(key=f" {KEY} ", server_type="navidrome")

    admin_client.post("/setup/server/test", data=form)
    admin_client.post("/settings/scan-libraries", data=form)

    assert checks == [("navidrome", "http://media.lan", f" {KEY} ")] * 2


# ─── White space around the address ─────────────────────────────────────────


@pytest.mark.parametrize("route", ["/settings/servers/create", "/setup/server"])
def test_a_new_server_gets_the_address_without_the_space(
    admin_client, session, checks, route
):
    for pasted in PASTED:
        MediaServer.query.delete()
        session.commit()

        admin_client.post(route, data=_form(pasted.format("http://media.lan/a b")))

        assert checks.pop() == ("jellyfin", "http://media.lan/a b", KEY)
        assert MediaServer.query.one().url == "http://media.lan/a b"


def test_an_edit_saves_the_address_without_the_space(admin_client, session, checks):
    server = _stored(session, KEY)

    admin_client.post(
        f"/settings/servers/{server.id}/edit", data=_form(" http://new.lan\n")
    )

    assert checks == [("jellyfin", "http://new.lan", KEY)]
    session.refresh(server)
    assert server.url == "http://new.lan"


def test_the_other_checks_use_the_clean_address(admin_client, checks, monkeypatch):
    monkeypatch.setattr(
        "app.blueprints.settings.routes.scan_media",
        lambda url, token, server_type: checks.append((server_type, url, token)) or {},
    )
    form = _form(" http://media.lan ")

    admin_client.post("/setup/server/test", data=form)
    admin_client.post("/settings/scan-libraries", data=form)

    assert checks == [("jellyfin", "http://media.lan", KEY)] * 2


@pytest.mark.parametrize("address", [" ", None])
@pytest.mark.parametrize("route", ["/settings/servers/create", "/setup/server"])
def test_a_form_without_an_address_is_refused(admin_client, session, route, address):
    form = _form(address)
    if address is None:
        form.pop("server_url")

    response = admin_client.post(route, data=form)

    assert response.status_code == 200
    assert 'role="alert"' in response.get_data(as_text=True)
    assert MediaServer.query.count() == 0


# ─── A stored key with a space, from before ─────────────────────────────────


def test_a_stored_key_with_a_space_works_after_the_next_save(
    admin_client, session, media_server
):
    url, _answers = media_server
    server = _stored(session, f"{KEY} ", url)
    ping = f"/settings/servers/{server.id}/ping"
    # Wizarr still uses the stored key as it is, so the page tells the truth.
    assert admin_client.get(ping).get_json()["connected"] is False

    response = admin_client.post(
        f"/settings/servers/{server.id}/edit", data=_form(url, key=f"{KEY} ")
    )

    assert response.status_code == 302
    session.refresh(server)
    assert server.api_key == KEY
    assert admin_client.get(ping).get_json()["connected"] is True


# ─── The server refuses the key ─────────────────────────────────────────────


def _refused(client, form, route="/settings/servers/create") -> str:
    response = client.post(route, data=form)
    assert MediaServer.query.count() == 0
    text = response.get_data(as_text=True)
    return text.replace("&#39;", "'").replace("&#34;", '"')


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("server_type", KEY_TYPES)
def test_a_refused_key_is_told_in_simple_words(
    admin_client, media_server, server_type, status
):
    url, answers = media_server
    answers |= dict.fromkeys(
        [
            "/System/Info",
            "/api/libraries",
            "/api/v1/libraries",
            "/api/Plugin/authenticate",
        ],
        status,
    )

    page = _refused(admin_client, _form(url, server_type=server_type))

    assert (
        f"The server did not accept the API key (status code {status}). {NEW_KEY}"
        in page
    )
    assert "Server returned status code" not in page


def test_the_setup_wizard_tells_the_same(client, session, media_server):
    url, answers = media_server
    answers["/System/Info"] = 401
    account = {
        "username": "owner",
        "password": "Passw0rd1234",
        "confirm": "Passw0rd1234",
    }
    client.post("/setup/", data=account)
    assert AdminAccount.query.count() == 1

    for route in ("/setup/server", "/setup/server/test"):
        assert NEW_KEY in _refused(client, _form(url), route)


@pytest.mark.parametrize("status", [401, 403])
def test_plex_tells_that_the_token_is_refused(admin_client, media_server, status):
    url, answers = media_server
    answers["/"] = status

    page = _refused(admin_client, _form(url, server_type="plex"))

    assert (
        f"The server did not accept the Plex token (status code {status}). "
        "Enter a new Plex token." in page
    )


@pytest.mark.parametrize("status", [401, 403])
def test_romm_and_navidrome_do_not_talk_about_a_key(admin_client, media_server, status):
    url, answers = media_server
    answers |= {"/api/platforms": status, "/rest/ping": status}

    romm = _refused(
        admin_client,
        _form(
            url,
            key="",
            server_type="romm",
            server_username="admin",
            server_password="Pass-42",
        ),
    )
    navidrome = _refused(admin_client, _form(url, server_type="navidrome"))

    assert (
        f"The server did not accept the username and password (status code {status}). "
        "Check them and enter them again." in romm
    )
    assert (
        "The server did not accept the sign-in as the Navidrome account 'admin' "
        f"(status code {status}). Enter the password of this account again. "
        "If you use a reverse proxy, let it pass /rest." in navidrome
    )
    assert "did not accept the API key" not in romm + navidrome


@pytest.mark.parametrize(
    ("server_type", "path"),
    [("audiobookshelf", "/ping"), ("kavita", "/api/Health")],
)
def test_a_request_without_the_key_does_not_blame_the_key(
    admin_client, media_server, server_type, path
):
    url, answers = media_server
    answers[path] = 403

    page = _refused(admin_client, _form(url, server_type=server_type))

    assert "Server returned status code 403" in page
    assert "did not accept" not in page


@pytest.mark.parametrize("server_type", [*KEY_TYPES, "romm", "navidrome"])
def test_other_status_codes_keep_their_text(admin_client, media_server, server_type):
    url, answers = media_server
    answers |= dict.fromkeys(
        [
            "/System/Info",
            "/ping",
            "/api/v1/libraries",
            "/api/Health",
            "/api/platforms",
            "/rest/ping",
        ],
        500,
    )

    page = _refused(admin_client, _form(url, server_type=server_type))

    assert "Server returned status code 500" in page


@pytest.mark.parametrize("key", [TWO_LINES, "naïve-ключ"])
@pytest.mark.parametrize("server_type", ["jellyfin", "plex", "komga"])
def test_a_key_that_cannot_be_sent_gets_a_clear_text(
    admin_client, media_server, server_type, key
):
    url, _answers = media_server

    page = _refused(admin_client, _form(url, key=key, server_type=server_type))

    assert (
        "The API key has a character that cannot be sent, for example a line "
        "break. Copy the key again." in page
    )


@pytest.mark.parametrize("key", [f" {KEY}", TWO_LINES, KEY])
@pytest.mark.parametrize("server_type", [*KEY_TYPES, "plex", "navidrome"])
def test_the_key_is_only_in_its_own_field(
    admin_client, media_server, caplog, server_type, key
):
    url, answers = media_server
    answers |= dict.fromkeys(
        [
            "/",
            "/System/Info",
            "/api/libraries",
            "/api/v1/libraries",
            "/api/Plugin/authenticate",
            "/rest/ping",
        ],
        401,
    )

    with caplog.at_level(logging.INFO), capture_logs() as structured:
        page = _refused(admin_client, _form(url, key=key, server_type=server_type))

    outside_the_field = page.replace(f'value="{key}"', "")
    texts = [outside_the_field, caplog.text, str(structured)]
    for part in (KEY, *TWO_LINES.split()):
        assert not [text for text in texts if part in text]
