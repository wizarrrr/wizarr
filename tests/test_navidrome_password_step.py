"""The password step makes the Navidrome account of a Plex + Navidrome invite.

After the Plex sign-in, ``POST /j/<code>/password`` makes the accounts on the
other servers of the invitation. Navidrome was not in its list of server
types, so the step made no Navidrome account and reported no error.

The admin makes the invitation with the invite sheet (``POST /invite``). The
fake server answers as Navidrome does, and Plex is a fake too.
"""

import pytest

from app.models import Library, MediaServer
from app.services.media import client_base
from tests.navidrome_fake import FakeNavidrome, library_puts
from tests.test_invite_password_step import _plex_step
from tests.test_invite_password_step import fake_plex as fake_plex  # a fixture
from tests.test_navidrome_invitations import (
    INVITEE_PASSWORD,
    _library,
    _rows,
    _sheet_invite,
)
from tests.test_navidrome_invitations import server as server  # a fixture

PLEX_NAME_TAKEN = "Your Plex username is already used by another account"


@pytest.fixture
def navidrome(monkeypatch):
    def install(**kwargs):
        fake = FakeNavidrome(**kwargs)
        monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
        return fake

    return install


@pytest.fixture
def plex_server(session):
    row = MediaServer(
        name="Plex", server_type="plex", url="http://plex:32400", api_key="plex"
    )
    session.add(row)
    session.commit()
    return row


def _password_step(client, code):
    return client.post(
        f"/j/{code}/password",
        data={"password": INVITEE_PASSWORD, "confirm": INVITEE_PASSWORD},
    )


def test_the_password_step_makes_the_navidrome_account(
    app, admin_client, session, server, plex_server, navidrome, fake_plex
):
    fake = navidrome()
    second = _library(server, "Second")
    invitation = _sheet_invite(
        admin_client, [plex_server, server], "NDMIXED1", libraries=[second]
    )
    invitee = app.test_client()

    _plex_step(invitee, "NDMIXED1")
    response = _password_step(invitee, "NDMIXED1")

    assert response.status_code == 302, response.get_data(as_text=True)
    assert response.headers["Location"] == "/wizard/"
    account = fake.user("alice")
    assert account["isAdmin"] is False
    assert account["email"] == "alice@example.com"
    assert fake.passwords[account["id"]] == INVITEE_PASSWORD
    assert fake.libraries_of("alice") == [2]
    row = _rows(server)["alice"]
    assert row.token == account["id"]
    assert row.is_admin is False
    session.refresh(invitation)
    assert invitation.used is True


def test_the_password_step_reports_a_plex_name_that_navidrome_has(
    app, admin_client, session, server, plex_server, navidrome, fake_plex
):
    fake = navidrome()
    fake.add_user("alice", password="Password-0", email="first@example.com")
    before = dict(fake.user("alice"))
    _sheet_invite(admin_client, [plex_server, server], "NDMIXED2")
    invitee = app.test_client()

    _plex_step(invitee, "NDMIXED2")
    response = _password_step(invitee, "NDMIXED2")

    assert response.status_code == 200
    assert PLEX_NAME_TAKEN in response.get_data(as_text=True)
    assert fake.user("alice") == before
    assert fake.passwords[before["id"]] == "Password-0"
    assert _rows(server) == {}
    assert not library_puts(fake)
    assert not fake.requests_to("DELETE")


def test_the_password_step_reports_a_navidrome_failure(
    app, admin_client, session, server, plex_server, navidrome, fake_plex
):
    fake = navidrome()
    fake.fail["POST", "/api/user"] = (500, {"error": "database is locked"})
    _sheet_invite(admin_client, [plex_server, server], "NDMIXED3")
    invitee = app.test_client()

    _plex_step(invitee, "NDMIXED3")
    response = _password_step(invitee, "NDMIXED3")

    assert response.status_code == 200
    assert "could not create your account on Music" in response.get_data(as_text=True)
    assert _rows(server) == {}


def test_the_password_step_makes_no_account_when_all_libraries_are_off(
    app, admin_client, session, server, plex_server, navidrome, fake_plex
):
    fake = navidrome()
    for library in Library.query.filter_by(server_id=server.id):
        library.enabled = False
    session.commit()
    _sheet_invite(admin_client, [plex_server, server], "NDMIXED4")
    invitee = app.test_client()

    _plex_step(invitee, "NDMIXED4")
    response = _password_step(invitee, "NDMIXED4")

    page = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "could not create your account on Music" in page
    assert "disabled" not in page
    assert fake.user("alice") is None
    assert _rows(server) == {}


def test_a_failed_row_commit_deletes_the_new_navidrome_account(
    app, admin_client, session, server, plex_server, navidrome, fake_plex, monkeypatch
):
    """Without the row, the account has no expiry, and a retry finds the name taken."""
    from app.blueprints.public import routes

    fake = navidrome()
    _sheet_invite(admin_client, [plex_server, server], "NDMIXED5")
    invitee = app.test_client()
    _plex_step(invitee, "NDMIXED5")

    real_commit = routes.db.session.commit
    failures = iter([RuntimeError("database is locked")])

    def commit():
        if fake.user("alice") is not None:
            for failure in failures:
                raise failure
        return real_commit()

    monkeypatch.setattr(routes.db.session, "commit", commit)
    response = _password_step(invitee, "NDMIXED5")

    assert response.status_code == 200
    assert "could not create your account on Music" in response.get_data(as_text=True)
    assert fake.user("alice") is None
    assert _rows(server) == {}

    # The invitee tries again, and it works: the name is free.
    response = _password_step(invitee, "NDMIXED5")

    assert response.status_code == 302, response.get_data(as_text=True)
    assert fake.passwords[fake.user("alice")["id"]] == INVITEE_PASSWORD
    assert _rows(server)["alice"].token == fake.user("alice")["id"]


def test_a_failure_after_the_row_is_stored_keeps_the_account(
    app, admin_client, session, server, plex_server, navidrome, fake_plex, monkeypatch
):
    """The row has the expiry of the account, so the account must stay."""
    from app.services import invites

    fake = navidrome()
    _sheet_invite(admin_client, [plex_server, server], "NDMIXED6")
    invitee = app.test_client()
    _plex_step(invitee, "NDMIXED6")

    def fail(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(invites, "mark_server_used", fail)
    _password_step(invitee, "NDMIXED6")

    assert fake.user("alice") is not None
    assert "alice" in _rows(server)
    assert not fake.requests_to("DELETE")
