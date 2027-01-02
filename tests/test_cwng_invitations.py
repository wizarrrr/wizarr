"""Invitations create a CWNG reader with the guest's password and email."""

import pytest

from app.models import Invitation, MediaServer, User
from app.services.media import client_base
from tests.cwng_fake import TOKEN, URL, FakeCwng
from tests.test_invite_password_step import fake_plex as fake_plex  # a fixture

INVITEE_PASSWORD = "Invitee-Password-1"


@pytest.fixture
def cwng(monkeypatch):
    fake = FakeCwng()
    monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
    return fake


@pytest.fixture
def server(session):
    row = MediaServer(
        name="Books",
        server_type="cwng",
        url=URL,
        api_key=TOKEN,
        allow_downloads=False,
    )
    session.add(row)
    session.commit()
    return row


def _invite(admin_client, server, code, *, allow_downloads=False):
    data = {
        "code": code,
        "server_ids": [str(server.id)],
        "expires": "never",
        "duration": "",
    }
    if allow_downloads:
        data["allow_downloads"] = "true"
    response = admin_client.post("/invite", data=data, headers={"HX-Request": "true"})
    assert response.status_code == 200
    return Invitation.query.filter_by(code=code).one()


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


def test_invitation_creates_a_reader(app, admin_client, server, cwng):
    _invite(admin_client, server, "CWNGONLY1", allow_downloads=True)

    response = _join(app.test_client(), "CWNGONLY1")

    assert response.status_code == 302, response.get_data(as_text=True)
    account = cwng.user("sam")
    assert account is not None
    assert account["email"] == "sam@example.com"
    assert account["roles"]["viewer"] is True
    assert account["roles"]["download"] is True
    assert account["roles"]["passwd"] is True
    assert cwng.passwords[account["id"]] == INVITEE_PASSWORD
    row = User.query.filter_by(server_id=server.id, username="sam").one()
    assert row.token == str(account["id"])
    assert row.code == "CWNGONLY1"


def test_invitation_without_downloads(app, admin_client, server, cwng):
    _invite(admin_client, server, "CWNGNODL1", allow_downloads=False)

    response = _join(app.test_client(), "CWNGNODL1")

    assert response.status_code == 302, response.get_data(as_text=True)
    assert cwng.user("sam")["roles"]["download"] is False
    assert cwng.user("sam")["roles"]["viewer"] is True
    assert cwng.user("sam")["roles"]["passwd"] is True


def test_mixed_plex_password_step_creates_the_cwng_account(
    app, admin_client, session, server, cwng, fake_plex
):
    from tests.test_invite_password_step import _plex_step

    plex = MediaServer(
        name="Plex", server_type="plex", url="http://plex:32400", api_key="plex"
    )
    session.add(plex)
    session.commit()
    data = {
        "code": "CWNGMIX1",
        "server_ids": [str(plex.id), str(server.id)],
        "expires": "never",
        "duration": "",
        "allow_downloads": "true",
    }
    response = admin_client.post("/invite", data=data, headers={"HX-Request": "true"})
    assert response.status_code == 200

    invitee = app.test_client()
    _plex_step(invitee, "CWNGMIX1")
    response = invitee.post(
        "/j/CWNGMIX1/password",
        data={"password": INVITEE_PASSWORD, "confirm": INVITEE_PASSWORD},
    )

    assert response.status_code == 302, response.get_data(as_text=True)
    account = cwng.user("alice")
    assert account is not None
    assert account["email"] == "alice@example.com"
    assert account["roles"]["viewer"] is True
    assert cwng.passwords[account["id"]] == INVITEE_PASSWORD
    row = User.query.filter_by(server_id=server.id, username="alice").one()
    assert row.token == str(account["id"])
