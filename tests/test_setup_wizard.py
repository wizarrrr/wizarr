"""The first-run setup wizard (app/blueprints/setup/routes.py).

1. Admin account (/setup/), with an optional passkey (/setup/passkey)
2. Connect your media server (/setup/server)
3. Libraries (/setup/libraries)
4. First invite (/setup/invite), then the page about Wizarr Cloud (/setup/cloud)
5. Done (/setup/done)

The tests make no network connections: the connection check, the library
scan and the user sync are patched, or the URL goes to a local listener.
"""

import contextlib
import re
import threading
from html import unescape
from unittest.mock import patch

import pytest
from sqlalchemy import event

from app import create_app
from app.extensions import db
from app.models import (
    AdminAccount,
    Invitation,
    Library,
    MediaServer,
    Settings,
    WizardBundle,
)
from app.services import admin_identity
from app.services.media.client_base import CLIENTS
from tests.conftest import TestConfig
from tests.test_outbound_requests import (  # noqa: F401 (fixtures)
    REFUSED_URLS,
    connections,
    listener,
)

NEW_ADMIN = {"username": "owner", "password": "Passw0rd1234", "confirm": "Passw0rd1234"}
JELLYFIN = {
    "server_type": "jellyfin",
    "server_url": "http://192.168.1.5:8096",
    "api_key": "jf-key",
    "external_url": "https://watch.example.com",
    "hide_users_from_login": "true",
}
CHECK = "app.services.server_form.check_server_connection"
USER_SYNC = "app.services.server_form.list_users_for_server"
SCAN = "app.blueprints.setup.routes.scan_libraries_for_server"
LOGIN = re.compile(r"/login")


@pytest.fixture
def no_sync():
    with patch(USER_SYNC):
        yield


@pytest.fixture
def setup_admin(client, session):
    """A client after step 1: the first admin exists and is signed in."""
    response = client.post("/setup/", data=NEW_ADMIN)
    assert response.status_code == 302
    return client


def _server(session, **values) -> MediaServer:
    server = MediaServer(
        name=values.get("name", "Home Jellyfin"),
        server_type=values.get("server_type", "jellyfin"),
        url="http://192.168.1.5:8096",
        api_key="jf-key",
    )
    session.add(server)
    session.commit()
    return server


def _library(session, server, external_id, enabled=True) -> Library:
    library = Library(
        external_id=external_id, name=external_id.title(), server_id=server.id
    )
    library.enabled = enabled
    session.add(library)
    session.commit()
    return library


def _pending() -> str | None:
    setting = Settings.query.filter_by(key="setup_pending").first()
    return setting.value if setting else None


def _location(response) -> str:
    return response.headers["Location"]


# ── Step 1: the first admin ──────────────────────────────────────────────


def test_fresh_install_shows_step_1(client, session):
    page = client.get("/setup/").get_data(as_text=True)

    assert "Step 1 of 5" in page
    assert 'name="username"' in page
    assert 'name="confirm"' in page
    assert 'aria-current="step"' in page


def test_step_1_signs_the_admin_in_and_offers_a_passkey(client, session):
    response = client.post("/setup/", data={**NEW_ADMIN, "username": "  owner "})

    assert _location(response) == "/setup/passkey"
    account = AdminAccount.query.one()
    assert account.username == "owner"
    assert Settings.query.filter_by(key="admin_username").one().value == "owner"
    assert _pending() == "libraries"
    page = client.get("/setup/passkey").get_data(as_text=True)
    assert "Add a passkey now" in page
    assert 'hx-get="/webauthn/add-form"' in page
    assert 'id="passkey-dialog"' in page
    assert 'href="/setup/server"' in page
    assert client.get("/admin").status_code == 200


def test_step_1_keeps_the_session_flag_out_of_the_session(setup_admin):
    with setup_admin.session_transaction() as sess:
        assert "in_setup" not in sess


def test_step_1_shows_the_form_errors(client, session):
    response = client.post("/setup/", data={**NEW_ADMIN, "confirm": "Other1234"})

    assert response.status_code == 200
    assert "Passwords must match." in response.get_data(as_text=True)
    assert AdminAccount.query.count() == 0


# ── Access: step 1 only without an admin, the other steps for an admin ───

STEP_PAGES = [
    "/setup/passkey",
    "/setup/server",
    "/setup/libraries",
    "/setup/invite",
    "/setup/cloud",
    "/setup/done",
]
STEP_POSTS = [
    "/setup/server",
    "/setup/server/test",
    "/setup/libraries",
    "/setup/libraries/scan",
    "/setup/invite",
    "/setup/finish",
]


def test_setup_after_step_1_needs_a_sign_in(app, setup_admin):
    visitor = app.test_client()

    response = visitor.get("/setup/")

    assert response.status_code == 302
    assert LOGIN.search(_location(response))


@pytest.mark.parametrize("path", STEP_PAGES)
def test_each_step_page_needs_a_sign_in(client, admin_user, path):
    response = client.get(path)

    assert response.status_code == 302
    assert LOGIN.search(_location(response))


@pytest.mark.parametrize("path", STEP_POSTS)
def test_an_anonymous_visitor_cannot_replay_a_step(client, admin_user, path):
    server = _server(db.session)
    _library(db.session, server, "movies")
    form = {**JELLYFIN, "libraries": "movies", "expires": "never"}

    with patch(CHECK) as check, patch(SCAN) as scan:
        response = client.post(path, data=form)

    assert response.status_code == 302
    assert LOGIN.search(_location(response))
    check.assert_not_called()
    scan.assert_not_called()
    assert MediaServer.query.count() == 1
    assert Invitation.query.count() == 0
    assert Library.query.one().enabled is True


@pytest.mark.parametrize("path", STEP_PAGES)
def test_steps_before_the_first_admin_open_step_1(client, session, path):
    response = client.get(path)

    assert _location(response) == "/setup/"


def test_no_step_creates_a_second_admin(app, setup_admin):
    other = {**NEW_ADMIN, "username": "intruder"}

    signed_in = setup_admin.post("/setup/", data=other)
    anonymous = app.test_client().post("/setup/", data=other)

    assert signed_in.status_code == 302
    assert anonymous.status_code == 302
    assert LOGIN.search(_location(anonymous))
    assert [a.username for a in AdminAccount.query.all()] == ["owner"]


def test_admins_removed_after_onboarding_still_get_the_recovery_message(
    client, session
):
    session.add(Settings(key="admin_username", value="owner"))
    session.commit()

    page = client.get("/setup/")
    step = client.get("/setup/server")
    response = client.post("/setup/", data=NEW_ADMIN)

    assert page.status_code == 403
    assert b"recovery tool and choose option 4" in page.data
    assert _location(step) == "/setup/"
    assert response.status_code == 403
    assert AdminAccount.query.count() == 0


@pytest.mark.parametrize("settings_rows", [True, False], ids=["rows", "no-rows"])
def test_two_first_admin_posts_at_the_same_time_make_one_admin(
    app, session, settings_rows
):
    """Both requests see no admin; the conditional UPDATE lets one of them win.

    Without settings rows, both requests also add the admin_username row.
    """
    if settings_rows:
        session.add(Settings(key="admin_username", value=None))
        session.commit()
    barrier = threading.Barrier(2, timeout=15)
    normalized = admin_identity.normalized

    def normalized_after_both_passed_the_check(name):
        # The route calls this after it found no admin account.
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()
        return normalized(name)

    responses = {}

    def post(name):
        response = app.test_client().post(
            "/setup/", data={**NEW_ADMIN, "username": name}
        )
        responses[name] = response.status_code

    with patch.object(
        admin_identity, "normalized", normalized_after_both_passed_the_check
    ):
        threads = [threading.Thread(target=post, args=(n,)) for n in ("alice", "bob")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)

    session.expire_all()
    admins = [account.username for account in AdminAccount.query.all()]
    assert len(admins) == 1
    assert Settings.query.filter_by(key="admin_username").one().value == admins[0]
    loser = "bob" if admins == ["alice"] else "alice"
    assert responses == {admins[0]: 302, loser: 403}


def test_step_1_page_writes_nothing(client, session):
    statements = []

    def capture(_conn, _cursor, statement, *_args):
        if re.match(r"\s*(INSERT|UPDATE|DELETE)", statement, re.IGNORECASE):
            statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", capture)
    try:
        response = client.get("/setup/")
    finally:
        event.remove(db.engine, "before_cursor_execute", capture)

    assert response.status_code == 200
    assert statements == []
    assert Settings.query.count() == 0


# ── Progress from the data, skip and resume ──────────────────────────────


def test_setup_opens_the_first_step_that_is_not_done(setup_admin, session):
    assert _location(setup_admin.get("/setup/")) == "/setup/server"

    _server(session)
    assert _location(setup_admin.get("/setup/")) == "/setup/libraries"

    # Opening step 3 scans the libraries. Step 3 is done only when it is saved.
    with patch(SCAN, return_value=({"movies": "Movies"}, True)):
        setup_admin.post("/setup/libraries/scan")
    assert Library.query.count() == 1
    assert _location(setup_admin.get("/setup/")) == "/setup/libraries"

    setup_admin.post("/setup/libraries", data={"libraries": ["movies"]})
    assert _location(setup_admin.get("/setup/")) == "/setup/invite"

    session.add(Invitation(code="FIRST01", used=False))
    session.commit()
    assert _location(setup_admin.get("/setup/")) == "/setup/done"


def test_do_this_later_skips_a_step(setup_admin, session):
    server_page = setup_admin.get("/setup/server").get_data(as_text=True)
    assert re.search(r'href="/setup/done"[^>]*data-setup-later', server_page)

    _server(session)
    libraries_page = setup_admin.get("/setup/libraries").get_data(as_text=True)
    invite_page = setup_admin.get("/setup/invite").get_data(as_text=True)
    assert re.search(r'href="/setup/invite"[^>]*data-setup-later', libraries_page)
    assert re.search(r'href="/setup/cloud"[^>]*data-setup-later', invite_page)

    # A skipped step is not done: the wizard opens it again.
    done = setup_admin.get("/setup/done").get_data(as_text=True)
    assert 'data-setup-summary="libraries"\n      data-done="false"' in done
    assert _location(setup_admin.get("/setup/")) == "/setup/libraries"


def test_go_to_dashboard_finishes_the_wizard(setup_admin, session):
    _server(session)

    response = setup_admin.post("/setup/finish")

    assert _location(response) == "/admin"
    assert _pending() is None
    assert _location(setup_admin.get("/setup/")) == "/admin"


def test_finish_without_a_server_keeps_step_2_open(setup_admin, session):
    setup_admin.post("/setup/finish")

    assert _location(setup_admin.get("/setup/")) == "/setup/server"


def test_an_install_from_before_the_wizard_goes_to_the_dashboard(admin_client, session):
    """No setup_pending setting: the admin made the first server before."""
    assert _location(admin_client.get("/setup/")) == "/setup/server"

    _server(session)

    assert _location(admin_client.get("/setup/")) == "/admin"


@pytest.mark.parametrize("path", STEP_PAGES)
def test_a_step_page_changes_no_data(setup_admin, session, path):
    server = _server(session)
    _library(session, server, "movies")
    statements = []

    def capture(_conn, _cursor, statement, *_args):
        if re.match(r"\s*(INSERT|UPDATE|DELETE)", statement, re.IGNORECASE):
            statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", capture)
    try:
        response = setup_admin.get(path)
    finally:
        event.remove(db.engine, "before_cursor_execute", capture)

    assert response.status_code == 200
    assert statements == []


def test_the_primary_button_comes_first_in_the_focus_order(setup_admin, session):
    passkey = setup_admin.get("/setup/passkey").get_data(as_text=True)
    _server(session)
    invite = setup_admin.get("/setup/invite").get_data(as_text=True)

    assert passkey.index('id="setup-continue"') < passkey.index("setup-add-passkey")
    assert invite.index('id="setup-invite-create"') < invite.index("data-setup-later")


# ── Step 2: the media server ─────────────────────────────────────────────


def test_step_2_offers_every_registered_server_type(setup_admin):
    page = setup_admin.get("/setup/server").get_data(as_text=True)

    assert "Step 2 of 5" in page
    for server_type in CLIENTS:
        assert f'name="server_type"\n                     value="{server_type}"' in page
    assert 'x-data="serverForm"' in page
    # Text fields, as in the Servers dialog: the server checks the URLs.
    assert re.search(r'type="text"\s+id="server_url"', page)
    assert re.search(r'type="text"\s+id="external_url"', page)
    assert 'data-url-example="http://192.168.1.10:32400"' in page
    assert "data-plex-signin" in page
    assert "js/plex-oauth.js" in page


@pytest.mark.parametrize("page", ["/setup/server", "/settings/servers/create"])
@pytest.mark.parametrize(
    ("server_type", "text"),
    [
        ("navidrome", "the Navidrome account"),
        ("cwng", "Paste a Calibre-Web NextGen service token"),
    ],
)
def test_the_key_field_tells_what_a_server_needs(setup_admin, page, server_type, text):
    html = setup_admin.get(page).get_data(as_text=True)

    hint_id = f"api-key-{server_type}-help"
    hint = re.search(rf'<p id="{hint_id}"(.*?)</p>', html, re.S)
    assert hint
    assert f"x-show=\"type === '{server_type}'\"" in hint.group(1)
    assert text in hint.group(1)
    [described_by] = re.findall(r':aria-describedby="(type[^"]*)"', unescape(html))
    assert f"type === '{server_type}' ? '{hint_id}'" in described_by


def test_test_connection_shows_the_result(setup_admin):
    with patch(CHECK, return_value=(True, "")) as check:
        ok = setup_admin.post("/setup/server/test", data=JELLYFIN)
    with patch(CHECK, return_value=(False, "Unauthorized key")):
        failed = setup_admin.post("/setup/server/test", data=JELLYFIN)

    check.assert_called_once_with("jellyfin", "http://192.168.1.5:8096", "jf-key")
    assert 'data-connection-result="ok"' in ok.get_data(as_text=True)
    assert "Unauthorized key" in failed.get_data(as_text=True)
    assert MediaServer.query.count() == 0


def test_test_connection_needs_a_type_and_a_url(setup_admin):
    with patch(CHECK) as check:
        response = setup_admin.post(
            "/setup/server/test", data={"server_type": "nothing", "server_url": " "}
        )

    body = response.get_data(as_text=True)
    assert "Missing required fields: Server Type, Server URL" in body
    check.assert_not_called()


@pytest.mark.parametrize(("url", "message"), REFUSED_URLS)
def test_test_connection_refuses_the_urls_of_the_guard(
    setup_admin,
    connections,  # noqa: F811 - the imported fixture
    url,
    message,
):
    response = setup_admin.post(
        "/setup/server/test", data={**JELLYFIN, "server_url": url}
    )

    assert message in response.get_data(as_text=True)
    assert connections == []


def test_test_connection_refuses_a_name_that_resolves_to_a_refused_address(
    setup_admin,
    listener,  # noqa: F811 - the imported fixture
    monkeypatch,
):
    """The guarded session checks the address of each connection.

    No test machine has a link-local server, so this test refuses loopback
    for a moment and uses the name "localhost".
    """
    import ipaddress

    from app.services import outbound

    monkeypatch.setattr(
        outbound,
        "BLOCKED_NETWORKS",
        (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")),
    )
    url = f"http://localhost:{listener.port}"

    response = setup_admin.post(
        "/setup/server/test", data={**JELLYFIN, "server_url": url}
    )

    assert "link-local" in response.get_data(as_text=True)
    assert listener.requests == []


def test_test_connection_reaches_a_lan_server(
    setup_admin,
    listener,  # noqa: F811 - the imported fixture
):
    listener.reply("/System/Info", body=b"{}")

    response = setup_admin.post(
        "/setup/server/test", data={**JELLYFIN, "server_url": listener.url}
    )

    assert 'data-connection-result="ok"' in response.get_data(as_text=True)
    assert [r["path"] for r in listener.requests] == ["/System/Info"]


@pytest.mark.parametrize("external_url", ["javascript:alert(1)", "ftp://x.example"])
def test_the_public_address_must_be_http_or_https(setup_admin, external_url):
    form = {**JELLYFIN, "external_url": external_url}

    with patch(CHECK) as check:
        tested = setup_admin.post("/setup/server/test", data=form)
        saved = setup_admin.post("/setup/server", data=form)

    message = "External URL must start with http:// or https://"
    assert message in tested.get_data(as_text=True)
    assert message in saved.get_data(as_text=True)
    check.assert_not_called()
    assert MediaServer.query.count() == 0


def test_step_2_saves_the_server_like_the_servers_dialog(setup_admin, no_sync):
    with patch(CHECK, return_value=(True, "")):
        response = setup_admin.post("/setup/server", data=JELLYFIN)

    assert _location(response) == "/setup/libraries"
    server = MediaServer.query.one()
    assert server.name == "Jellyfin"
    assert server.server_type == "jellyfin"
    assert server.url == "http://192.168.1.5:8096"
    assert server.api_key == "jf-key"
    assert server.external_url == "https://watch.example.com"
    assert server.hide_users_from_login is True
    assert server.allow_downloads is False
    assert server.verified is True
    assert _pending() == "libraries"


def test_step_2_stores_the_options_of_plex(setup_admin, no_sync):
    form = {
        "server_type": "plex",
        "server_url": "http://192.168.1.10:32400",
        "api_key": "plex-token",
        "allow_downloads": "true",
        "allow_mobile_uploads": "true",
    }

    with patch(CHECK, return_value=(True, "")):
        setup_admin.post("/setup/server", data=form)

    server = MediaServer.query.one()
    assert (server.name, server.api_key) == ("Plex", "plex-token")
    assert server.allow_downloads is True
    assert server.allow_mobile_uploads is True
    assert server.allow_live_tv is False


def test_step_2_names_the_server_after_its_type(setup_admin, no_sync):
    form = {"server_type": "romm", "server_url": "http://romm.lan"}

    with patch(CHECK, return_value=(True, "")):
        setup_admin.post("/setup/server", data=form)

    assert MediaServer.query.one().name == "RomM"


def test_step_2_syncs_the_users_of_the_new_server(setup_admin):
    with patch(CHECK, return_value=(True, "")), patch(USER_SYNC) as sync:
        setup_admin.post("/setup/server", data={**JELLYFIN, "server_name": "Den"})

    assert MediaServer.query.one().name == "Den"
    sync.assert_called_once()


def test_step_2_keeps_the_typed_values_after_a_failed_check(setup_admin):
    form = {
        "server_type": "romm",
        "server_url": "http://romm.lan",
        "server_username": "admin",
        "server_password": "typed-secret",
    }

    with patch(CHECK, return_value=(False, "Connection refused")) as check:
        response = setup_admin.post("/setup/server", data=form)

    page = response.get_data(as_text=True)
    assert "Connection refused" in page
    assert 'value="http://romm.lan"' in page
    assert 'value="admin"' in page
    assert "typed-secret" not in page
    assert re.search(r'value="romm"\s+class="sr-only"[^>]*checked', page, re.S)
    # The RomM token comes from the user name and the password.
    check.assert_called_once_with("romm", "http://romm.lan", "YWRtaW46dHlwZWQtc2VjcmV0")
    assert MediaServer.query.count() == 0


def test_step_2_adds_no_second_server(setup_admin, session, no_sync):
    _server(session)

    with patch(CHECK, return_value=(True, "")) as check:
        response = setup_admin.post("/setup/server", data=JELLYFIN)
    page = setup_admin.get("/setup/server").get_data(as_text=True)

    assert _location(response) == "/setup/libraries"
    check.assert_not_called()
    assert MediaServer.query.count() == 1
    assert 'id="setup-server-connected"' in page
    assert "Home Jellyfin" in page


# ── Step 3: the libraries ────────────────────────────────────────────────


def test_steps_3_and_4_need_a_server(setup_admin):
    assert _location(setup_admin.get("/setup/libraries")) == "/setup/server"
    assert _location(setup_admin.get("/setup/invite")) == "/setup/server"
    assert setup_admin.post("/setup/libraries/scan").status_code == 404


def test_step_3_lists_the_libraries_of_the_server(setup_admin, session):
    server = _server(session)
    _library(session, server, "music", enabled=False)
    scan = ({"movies": "Movies", "music": "Music"}, True)

    page = setup_admin.get("/setup/libraries").get_data(as_text=True)
    with patch(SCAN, return_value=scan):
        chips = setup_admin.post("/setup/libraries/scan").get_data(as_text=True)

    assert "Step 3 of 5" in page
    assert 'hx-post="/setup/libraries/scan"' in page
    assert re.search(
        r'value="movies"\s+id="lib-\d+"\s+class="sr-only"\s+checked', chips
    )
    assert re.search(r'value="music"\s+id="lib-\d+"\s+class="sr-only"\s*/>', chips)
    assert Library.query.filter_by(server_id=server.id).count() == 2


def test_step_3_shows_a_failed_scan(setup_admin, session):
    _server(session)

    with patch(SCAN, side_effect=RuntimeError("upstream body")):
        response = setup_admin.post("/setup/libraries/scan")

    body = response.get_data(as_text=True)
    assert "Library scan failed" in body
    assert "upstream body" not in body
    assert "Try again" in body


def test_step_3_saves_the_default_libraries(setup_admin, session):
    server = _server(session)
    _library(session, server, "movies")
    _library(session, server, "music")

    response = setup_admin.post("/setup/libraries", data={"libraries": ["music"]})

    assert _location(response) == "/setup/invite"
    enabled = {lib.external_id: lib.enabled for lib in Library.query.all()}
    assert enabled == {"movies": False, "music": True}
    assert _pending() == "invite"


def test_step_3_keeps_a_finished_wizard_finished(admin_client, session):
    server = _server(session)
    _library(session, server, "movies")

    admin_client.post("/setup/libraries", data={"libraries": ["movies"]})

    assert _pending() is None
    assert _location(admin_client.get("/setup/")) == "/admin"


def test_step_3_needs_one_library(setup_admin, session):
    server = _server(session)
    _library(session, server, "movies")

    response = setup_admin.post("/setup/libraries", data={"libraries": ["other"]})

    assert "Choose at least one library." in response.get_data(as_text=True)
    assert Library.query.one().enabled is True


# ── Step 4: the first invitation ─────────────────────────────────────────


def test_step_4_creates_the_invitation_and_shows_the_link(setup_admin, session):
    server = _server(session)

    response = setup_admin.post("/setup/invite", data={"expires": "month"})

    invitation = Invitation.query.one()
    assert _location(response) == f"/setup/invite?created={invitation.code}"
    assert [s.id for s in invitation.servers] == [server.id]
    assert invitation.unlimited is False
    assert invitation.expires is not None
    page = setup_admin.get(_location(response)).get_data(as_text=True)
    assert f'value="http://localhost/j/{invitation.code}"' in page
    assert 'x-data="copyText"' in page
    assert re.search(r'href="/setup/cloud"[^>]*id="setup-invite-continue"', page)


def test_step_4_unlimited_invitation_with_a_bundle(setup_admin, session):
    _server(session)
    bundle = WizardBundle(name="Family")
    session.add(bundle)
    session.commit()

    page = setup_admin.get("/setup/invite").get_data(as_text=True)
    setup_admin.post(
        "/setup/invite",
        data={
            "expires": "never",
            "unlimited": "true",
            "wizard_bundle_id": str(bundle.id),
        },
    )

    assert 'name="wizard_bundle_id"' in page
    invitation = Invitation.query.one()
    assert invitation.unlimited is True
    assert invitation.expires is None
    assert invitation.wizard_bundle_id == bundle.id


def test_step_4_ignores_unknown_choices(setup_admin, session):
    _server(session)

    setup_admin.post(
        "/setup/invite", data={"expires": "forever", "wizard_bundle_id": "999"}
    )

    invitation = Invitation.query.one()
    assert invitation.wizard_bundle_id is None
    assert invitation.expires is not None


# ── Between step 4 and step 5: the idea of Wizarr Cloud ──────────────────


def _link(page: str, element_id: str) -> dict[str, str]:
    """The attributes of the link with this ID."""
    tag = re.search(rf'<a [^>]*id="{element_id}"[^>]*>', page)
    assert tag, element_id
    return dict(re.findall(r'([\w-]+)="([^"]*)"', unescape(tag[0])))


def test_the_cloud_page_is_only_an_idea_and_goes_on_to_done(setup_admin, session):
    _server(session)

    page = setup_admin.get("/setup/cloud").get_data(as_text=True)

    text = unescape(page)
    # Not a step of its own: the progress stays at the invitation.
    assert "Step 4 of 5" in text
    for words in (
        "Just an idea",
        "Share Jellyfin outside your home?",
        "We're thinking about Wizarr Cloud: one secure address for your guests, "
        "with no open ports, no domain and no VPN. It isn't built yet.",
        "It could also include",
        "The invite, which app to install, and a reminder before their access ends. "
        "No mail server needed.",
        "It would cost about €40 a year. Wizarr itself stays free and open source.",
        "The link opens wizarr.dev. Wizarr sends nothing by itself.",
    ):
        assert words in text, words
    assert _link(page, "setup-cloud-continue")["href"] == "/setup/done"
    # Nothing to fill in, and nothing to send.
    assert not re.search(r"<(form|input|select|textarea)\b", page)


def test_the_cloud_link_tells_the_other_site_nothing(setup_admin, session):
    _server(session)

    page = setup_admin.get("/setup/cloud").get_data(as_text=True)

    link = _link(page, "setup-cloud-link")
    assert link["href"] == "https://wizarr.dev/cloud?from=setup"
    assert link["target"] == "_blank"
    assert link["rel"] == "noopener noreferrer"
    # The page loads nothing from there: the link is the only address.
    assert re.findall(r"https?://[\w.]*wizarr\.dev[^\"'\s<]*", page) == [link["href"]]


def test_the_cloud_page_opens_no_connection(
    setup_admin,
    session,
    connections,  # noqa: F811 - the imported fixture
):
    _server(session)

    assert setup_admin.get("/setup/cloud").status_code == 200

    assert connections == []


@pytest.mark.parametrize("server_type", sorted(CLIENTS))
def test_the_cloud_page_names_the_product_of_the_server(
    setup_admin, session, server_type
):
    _server(session, server_type=server_type, name="Den")

    page = setup_admin.get("/setup/cloud").get_data(as_text=True)

    names = {
        "audiobookshelf": "Audiobookshelf",
        "cwng": "Calibre-Web NextGen",
        "romm": "RomM",
    }
    product = names.get(server_type, server_type.capitalize())
    assert f"Share {product} outside your home?" in unescape(page)
    assert "Den" not in page


def test_the_cloud_page_needs_a_server(setup_admin):
    assert _location(setup_admin.get("/setup/cloud")) == "/setup/server"
    # "Do this later" at the server step goes to Done without this page.
    server_page = setup_admin.get("/setup/server").get_data(as_text=True)
    assert "/setup/cloud" not in server_page
    assert "/setup/cloud" not in setup_admin.get("/setup/done").get_data(as_text=True)


@pytest.mark.parametrize("invited", [True, False], ids=["invited", "later"])
def test_the_cloud_page_does_not_change_where_the_wizard_resumes(
    setup_admin, session, invited
):
    server = _server(session)
    _library(session, server, "movies")
    setup_admin.post("/setup/libraries", data={"libraries": ["movies"]})
    if invited:
        setup_admin.post("/setup/invite", data={"expires": "month"})
    before = (_pending(), _location(setup_admin.get("/setup/")))

    assert setup_admin.get("/setup/cloud").status_code == 200

    # The admin closes the tab here and opens /setup/ again.
    after = (_pending(), _location(setup_admin.get("/setup/")))
    assert after == before
    assert after == ("invite", "/setup/done" if invited else "/setup/invite")


# ── Step 5: done ─────────────────────────────────────────────────────────


def test_step_5_sums_up_the_setup(setup_admin, session):
    server = _server(session)
    _library(session, server, "movies")
    _library(session, server, "music", enabled=False)
    setup_admin.post("/setup/libraries", data={"libraries": ["movies"]})
    session.add(Invitation(code="FIRST01", used=False))
    session.commit()

    page = setup_admin.get("/setup/done").get_data(as_text=True)

    assert "Step 5 of 5" in page
    assert "Home Jellyfin" in page
    assert "1 library in new invitations" in page
    assert "http://localhost/j/FIRST01" in page
    assert 'action="/setup/finish"' in page
    assert page.count('data-done="true"') == 4


def test_step_5_without_a_server_links_to_step_2(setup_admin):
    page = setup_admin.get("/setup/done").get_data(as_text=True)

    assert 'data-setup-summary="server"\n      data-done="false"' in page
    assert 'href="/setup/server"' in page
    assert 'data-setup-summary="invitation"' not in page


# ── CSRF ─────────────────────────────────────────────────────────────────


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture(scope="module")
def csrf_app(app):
    return create_app(CsrfConfig)  # type: ignore[arg-type]


@pytest.mark.parametrize("path", ["/setup/", *STEP_POSTS])
def test_each_step_refuses_a_post_without_a_csrf_token(csrf_app, admin_user, path):
    server = _server(db.session)
    _library(db.session, server, "movies")
    browser = csrf_app.test_client()
    with browser.session_transaction() as sess:
        sess["_user_id"] = admin_user.get_id()

    with patch(CHECK) as check, patch(SCAN) as scan:
        response = browser.post(path, data={**JELLYFIN, "libraries": "movies"})

    assert response.status_code == 400
    assert response.headers["X-Wizarr-Request-Error"] == "csrf"
    check.assert_not_called()
    scan.assert_not_called()
    assert Invitation.query.count() == 0


def test_step_1_with_the_token_of_the_page_creates_the_admin(csrf_app, session):
    browser = csrf_app.test_client()
    page = browser.get("/setup/").get_data(as_text=True)
    token = re.search(r'name="csrf_token" type="hidden" value="([^"]+)"', page)

    response = browser.post("/setup/", data={**NEW_ADMIN, "csrf_token": token[1]})

    assert _location(response) == "/setup/passkey"
    assert AdminAccount.query.count() == 1


# ── Needs you, the dashboard and the removed pieces ──────────────────────


def test_needs_you_offers_to_finish_setup_without_a_server(admin_client, session):
    without = admin_client.get("/needs-you-card").get_data(as_text=True)
    _server(session)
    with patch("app.services.needs_you._offline_servers", return_value=[]):
        with_server = admin_client.get("/needs-you-card").get_data(as_text=True)

    assert 'data-needs-you="finish-setup"' in without
    assert 'href="/setup/"' in without
    assert 'data-needs-you="finish-setup"' not in with_server


def test_dashboard_without_servers_offers_to_add_one(admin_client, session):
    page = admin_client.get("/server-health-card").get_data(as_text=True)

    assert "No servers configured" in page
    assert re.search(r'href="/setup/server"[^>]*data-add-server', page)


def test_the_old_server_settings_route_is_gone(admin_client):
    assert admin_client.get("/settings/server").status_code == 404
    assert admin_client.post("/settings/server").status_code == 404
