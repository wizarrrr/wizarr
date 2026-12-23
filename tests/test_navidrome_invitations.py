"""An invitation makes the Navidrome account through the native API.

The tests go through the real paths: the admin makes the invitation with the
invite sheet (``POST /invite``), and the invitee joins with the public form
(``POST /invitation/process``). The fake server answers as Navidrome does.
``tests/test_navidrome_password_step.py`` has the invitation for Plex and
Navidrome together.
"""

import logging

import pytest
import requests
from sqlalchemy import inspect

from app.extensions import db
from app.models import Invitation, Library, MediaServer, User
from app.services.media import client_base, service
from app.services.media.navidrome import NavidromeClient
from tests.navidrome_fake import PASSWORD, URL, FakeNavidrome, library_puts

INVITEE_PASSWORD = "Invitee-Password-1"  # test fixture, not a real credential
TAKEN = "This username is already taken"
NOT_CREATED = "could not be created"


@pytest.fixture
def navidrome(monkeypatch):
    def install(**kwargs):
        fake = FakeNavidrome(**kwargs)
        monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
        return fake

    return install


@pytest.fixture
def server(session, clear_media_caches):
    row = MediaServer(name="Music", server_type="navidrome", url=URL, api_key=PASSWORD)
    session.add(row)
    session.commit()
    for external_id, name in (("1", "Music Library"), ("2", "Second")):
        session.add(Library(external_id=external_id, name=name, server_id=row.id))
    session.commit()
    return row


def _library(server, name):
    return Library.query.filter_by(server_id=server.id, name=name).one()


def _sheet_invite(admin_client, servers, code, *, libraries=()):
    """Make the invitation as the invite sheet does.

    The sheet has no download switch for Navidrome, so the form has no
    ``allow_downloads`` and the invitation stores False.
    """
    data = {
        "code": code,
        "server_ids": [str(server.id) for server in servers],
        "expires": "never",
        "duration": "",
    }
    if libraries:
        data["library_picker_used"] = "1"
        data["libraries"] = [str(library.id) for library in libraries]
    response = admin_client.post("/invite", data=data, headers={"HX-Request": "true"})
    assert response.status_code == 200
    invitation = Invitation.query.filter_by(code=code).one()
    assert invitation.allow_downloads is False
    return invitation


def _join(client, code, username="sam"):
    return client.post(
        "/invitation/process",
        data={
            "code": code,
            "username": username,
            "email": f"{username}@example.com",
            "password": INVITEE_PASSWORD,
            "confirm_password": INVITEE_PASSWORD,
        },
    )


def _rows(server):
    return {row.username: row for row in User.query.filter_by(server_id=server.id)}


# ─── a Navidrome-only invitation ─────────────────────────────────────────────


def test_an_invitation_from_the_sheet_makes_the_account(
    app, admin_client, session, server, navidrome
):
    fake = navidrome()
    invitation = _sheet_invite(admin_client, [server], "NDONLY01")

    response = _join(app.test_client(), "NDONLY01")

    assert response.status_code == 302, response.get_data(as_text=True)
    account = fake.user("sam")
    assert account["isAdmin"] is False
    assert account["email"] == "sam@example.com"
    assert fake.passwords[account["id"]] == INVITEE_PASSWORD
    row = _rows(server)["sam"]
    # The stored key is the native id.
    assert row.token == account["id"]
    assert row.code == "NDONLY01"
    session.refresh(invitation)
    assert invitation.used is True
    assert not [path for path in fake.paths if "/rest/" in path]


def test_an_invitation_without_a_library_choice_gives_the_enabled_libraries(
    app, admin_client, session, server, navidrome
):
    fake = navidrome()
    _sheet_invite(admin_client, [server], "NDALL001")

    _join(app.test_client(), "NDALL001")

    # Not the Navidrome default, which is library 1 only.
    assert fake.libraries_of("sam") == [1, 2]


def test_an_invitation_gives_only_its_libraries(
    app, admin_client, session, server, navidrome
):
    fake = navidrome()
    second = _library(server, "Second")
    _sheet_invite(admin_client, [server], "NDLIB001", libraries=[second])

    _join(app.test_client(), "NDLIB001")

    assert fake.libraries_of("sam") == [2]


def test_a_library_that_is_off_in_wizarr_is_not_given(
    app, admin_client, session, server, navidrome
):
    fake = navidrome()
    _library(server, "Second").enabled = False
    session.commit()
    _sheet_invite(admin_client, [server], "NDOFF001")

    _join(app.test_client(), "NDOFF001")

    assert fake.libraries_of("sam") == [1]


@pytest.mark.parametrize("multi_library", [True, False])
def test_no_account_when_all_libraries_are_off_in_wizarr(
    app, admin_client, session, server, navidrome, caplog, multi_library
):
    """Never the default libraries of Navidrome, which the admin did not choose."""
    fake = navidrome(multi_library=multi_library)
    for library in Library.query.filter_by(server_id=server.id):
        library.enabled = False
    session.commit()
    invitation = _sheet_invite(admin_client, [server], "NDNONE01")

    with caplog.at_level(logging.ERROR):
        response = _join(app.test_client(), "NDNONE01")

    page = response.get_data(as_text=True)
    assert response.status_code == 200
    assert NOT_CREATED in page
    assert "disabled" not in page
    # The reason is in the log, for the admin.
    assert "disabled" in caplog.text
    assert fake.user("sam") is None
    assert not fake.requests_to("POST", "/api/user")
    assert _rows(server) == {}
    session.refresh(invitation)
    assert invitation.used is False


def test_the_navidrome_default_applies_when_wizarr_knows_no_library(
    app, admin_client, session, server, navidrome, caplog
):
    fake = navidrome()
    Library.query.filter_by(server_id=server.id).delete()
    session.commit()
    _sheet_invite(admin_client, [server], "NDNOLIB1")

    with caplog.at_level(logging.WARNING):
        response = _join(app.test_client(), "NDNOLIB1")

    assert response.status_code == 302, response.get_data(as_text=True)
    # Library 1 has "default for new users" on the fake, as on a new Navidrome.
    assert fake.libraries_of("sam") == [1]
    assert not library_puts(fake)
    warnings = [r for r in caplog.records if "knows no library" in r.getMessage()]
    assert [r.levelno for r in warnings] == [logging.WARNING]


def test_a_server_before_multi_library_takes_the_invitation(
    app, admin_client, session, server, navidrome
):
    """Before v0.58.0 Navidrome has one library, and each user gets it."""
    fake = navidrome(multi_library=False)
    fake.libraries = {1: "Music Library"}
    session.delete(_library(server, "Second"))
    session.commit()
    _sheet_invite(
        admin_client,
        [server],
        "NDOLD001",
        libraries=[_library(server, "Music Library")],
    )

    response = _join(app.test_client(), "NDOLD001")

    assert response.status_code == 302, response.get_data(as_text=True)
    assert fake.user("sam") is not None
    assert "sam" in _rows(server)
    assert not library_puts(fake)


def test_a_library_failure_leaves_no_account(
    app, admin_client, session, server, navidrome
):
    fake = navidrome()
    second = _library(server, "Second")
    invitation = _sheet_invite(admin_client, [server], "NDFAIL01", libraries=[second])
    original = fake._answer

    def answer(method, path, kwargs):
        if method == "PUT" and path.endswith("/library"):
            return 500, "Failed to set user libraries\n"
        return original(method, path, kwargs)

    fake._answer = answer

    response = _join(app.test_client(), "NDFAIL01")

    assert response.status_code == 200
    assert NOT_CREATED in response.get_data(as_text=True)
    assert fake.user("sam") is None
    assert _rows(server) == {}
    session.refresh(invitation)
    assert invitation.used is False


@pytest.mark.parametrize("taken", ["sam", "Sam"])
def test_a_username_that_exists_on_navidrome_gives_a_clear_message(
    app, admin_client, session, server, navidrome, taken
):
    fake = navidrome()
    fake.add_user(taken, password="Password-0", email="first@example.com")
    before = dict(fake.user(taken))
    invitation = _sheet_invite(admin_client, [server], "NDTAKEN1")

    response = _join(app.test_client(), "NDTAKEN1", username="sam")

    assert response.status_code == 200
    assert TAKEN in response.get_data(as_text=True)
    assert fake.user(taken) == before
    assert fake.passwords[before["id"]] == "Password-0"
    assert len(fake.users) == 2
    assert not library_puts(fake)
    assert not fake.requests_to("DELETE")
    assert _rows(server) == {}
    session.refresh(invitation)
    assert invitation.used is False


def test_a_wrong_admin_password_tells_the_invitee_to_ask_the_admin(
    app, admin_client, session, server, navidrome, caplog
):
    fake = navidrome()
    fake.password = "changed-on-navidrome"
    _sheet_invite(admin_client, [server], "NDLOGIN1")

    with caplog.at_level(logging.ERROR):
        response = _join(app.test_client(), "NDLOGIN1")

    page = response.get_data(as_text=True)
    assert NOT_CREATED in page
    assert "refused the password" not in page
    # The reason is in the log, for the admin.
    assert "refused the password" in caplog.text
    assert fake.user("sam") is None


def test_a_join_puts_no_secret_in_the_logs_or_the_database(
    app, admin_client, session, server, navidrome, caplog
):
    fake = navidrome()
    _sheet_invite(admin_client, [server], "NDSECRET")

    with caplog.at_level(logging.DEBUG):
        _join(app.test_client(), "NDSECRET")

    token = next(iter(fake.tokens))
    assert f"POST {URL}/api/user" in caplog.text
    for secret in (INVITEE_PASSWORD, PASSWORD, token):
        assert secret not in caplog.text
    row = _rows(server)["sam"]
    stored = [getattr(row, column.key) for column in inspect(User).columns]
    for secret in (INVITEE_PASSWORD, token):
        assert not [value for value in stored if secret in str(value)]


def test_a_failed_join_puts_no_secret_in_the_page(
    app, admin_client, session, server, navidrome, caplog
):
    fake = navidrome()
    fake.fail["POST", "/api/user"] = requests.ConnectionError(
        f"refused {PASSWORD} {INVITEE_PASSWORD}"
    )
    _sheet_invite(admin_client, [server], "NDSECRE2")

    with caplog.at_level(logging.DEBUG):
        response = _join(app.test_client(), "NDSECRE2")

    for text in (response.get_data(as_text=True), caplog.text):
        assert PASSWORD not in text
        assert f"refused {PASSWORD}" not in text
        assert f"*** {INVITEE_PASSWORD}" not in text


# ─── delete and expiry ───────────────────────────────────────────────────────


def test_delete_from_wizarr_deletes_the_navidrome_account(
    app, admin_client, session, server, navidrome
):
    fake = navidrome()
    _sheet_invite(admin_client, [server], "NDDEL001")
    _join(app.test_client(), "NDDEL001")
    row = _rows(server)["sam"]

    service.delete_user(row.id)

    assert fake.user("sam") is None
    assert fake.user("admin") is not None
    assert _rows(server) == {}


def test_a_row_from_before_this_change_is_deleted_by_its_username(
    session, server, navidrome
):
    fake = navidrome()
    fake.add_user("old")
    row = User(username="old", token="old", email="", code="empty", server_id=server.id)
    session.add(row)
    session.commit()

    service.delete_user(row.id, require_remote=True)

    assert fake.user("old") is None
    assert _rows(server) == {}


def test_a_required_delete_that_fails_keeps_the_row(session, server, navidrome):
    """The expiry job tries again later."""
    fake = navidrome()
    user_id = fake.add_user("old")
    fake.fail["DELETE", f"/api/user/{user_id}"] = (500, {"error": "locked"})
    row = User(username="old", token="old", email="", code="empty", server_id=server.id)
    session.add(row)
    session.commit()

    with pytest.raises(requests.HTTPError):
        service.delete_user(row.id, commit=False, require_remote=True)
    db.session.rollback()

    assert fake.user("old") is not None
    assert "old" in _rows(server)


def test_the_expiry_job_never_deletes_the_wizarr_account(session, server, navidrome):
    fake = navidrome()
    row = User(
        username="admin", token="admin", email="", code="empty", server_id=server.id
    )
    session.add(row)
    session.commit()

    with pytest.raises(ValueError, match="signs in with"):
        service.delete_user(row.id, commit=False, require_remote=True)
    db.session.rollback()

    assert fake.user("admin") is not None
    assert not fake.requests_to("DELETE")


def test_the_client_registry_gives_the_navidrome_client(server):
    assert isinstance(service.get_client_for_media_server(server), NavidromeClient)


def test_a_join_outside_a_request_gives_the_english_message(
    app, session, server, navidrome
):
    """The message of a failed join needs no request (a script, a job, the API)."""
    import threading

    from flask import has_request_context

    from app.models import Invitation as Invite

    fake = navidrome()
    fake.add_user("sam")
    fake.fail["POST", "/api/user"] = (500, {"error": "database is locked"})
    session.add(Invite(code="NDNOREQ1", unlimited=True))
    session.commit()
    server_id = server.id
    results = []

    def join_in_a_thread():
        # A new thread has no request of the test.
        with app.app_context():
            results.append(has_request_context())
            row = db.session.get(MediaServer, server_id)
            client = NavidromeClient(media_server=row)
            for name in ("sam", "kim"):
                results.append(
                    client._do_join(
                        name,
                        INVITEE_PASSWORD,
                        INVITEE_PASSWORD,
                        f"{name}@example.com",
                        "NDNOREQ1",
                    )
                )

    thread = threading.Thread(target=join_in_a_thread)
    thread.start()
    thread.join(timeout=60)

    assert results == [
        False,
        (False, "This username is already taken. Choose another username."),
        (False, "Your account could not be created. Contact the server administrator."),
    ]
