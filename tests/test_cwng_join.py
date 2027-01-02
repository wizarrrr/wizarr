"""Joins on Calibre-Web NextGen: the email, retries, other servers and secrets.

The requests of the real client go to ``FakeCwng``, which answers as the
source of CWNG does. ``test_cwng_invitations.py`` has the roles.
"""

import datetime
import logging

import pytest
import requests

from app.extensions import db
from app.models import Invitation, MediaServer, Settings, User
from app.services import invites
from app.services.media import client_base
from app.services.media.cwng import CwngClient
from tests.cwng_fake import PASSWORD_REFUSED, TOKEN, URL, FakeCwng
from tests.test_invite_password_step import _plex_step
from tests.test_invite_password_step import fake_plex as fake_plex  # a fixture

CODE = "CWNGJOIN"
PASSWORD = "Invitee-Password-1"
OFFLINE = requests.ConnectionError("offline")


@pytest.fixture
def cwng(monkeypatch):
    fake = FakeCwng()
    monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
    monkeypatch.setattr(client_base, "notify", lambda *args, **kwargs: None)
    return fake


@pytest.fixture
def jellyfin(monkeypatch):
    """The names of the accounts that the Jellyfin client made."""
    made = []

    def create_user(_client, username, _password):
        made.append(username)
        return f"jellyfin-{username}"

    class Policy:
        def json(self):
            return {"Policy": {}}

    client = client_base.CLIENTS["jellyfin"]
    monkeypatch.setattr(client, "create_user", create_user)
    monkeypatch.setattr(client, "_set_specific_folders", lambda *args: None)
    monkeypatch.setattr(client, "set_policy", lambda *args: None)
    monkeypatch.setattr(client, "get", lambda *args, **kwargs: Policy())
    return made


def _invite(*server_types, allow_downloads=False, server_default=False, **fields):
    invitation = Invitation(
        code=CODE, used=False, allow_downloads=allow_downloads, **fields
    )
    for server_type in server_types:
        invitation.servers.append(
            MediaServer(
                name="Books" if server_type == "cwng" else server_type.title(),
                server_type=server_type,
                url=URL if server_type == "cwng" else f"http://{server_type}.lan",
                api_key=TOKEN if server_type == "cwng" else "key",
                allow_downloads=server_default,
            )
        )
    db.session.add(invitation)
    db.session.commit()
    return invitation


def _join(browser, name="sam", email=None, password=PASSWORD):
    data = {
        "code": CODE,
        "username": name,
        "password": password,
        "confirm_password": password,
    }
    if email is not None:
        data["email"] = email
    return browser.post("/invitation/process", data=data)


def _password_step(browser, password=PASSWORD):
    return browser.post(
        f"/j/{CODE}/password", data={"password": password, "confirm": password}
    )


def _rows(server_type="cwng"):
    db.session.expire_all()
    return (
        User.query.join(MediaServer)
        .filter(MediaServer.server_type == server_type)
        .order_by(User.id)
        .all()
    )


def _creates(cwng):
    return [
        kwargs["json"]
        for method, path, kwargs in cwng.calls
        if (method, path) == ("POST", "/api/v1/admin/users")
    ]


# ─── The email ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("setting", ["optional", "hidden"])
def test_two_guests_without_an_email_can_join(app, session, cwng, setting):
    """CWNG stores no email as NULL, so more than one account can have none."""
    session.add(Settings(key="join_email", value=setting))
    _invite("cwng", unlimited=True)

    assert _join(app.test_client(), "sam").status_code == 302
    assert _join(app.test_client(), "quinn").status_code == 302

    assert ["email" in payload for payload in _creates(cwng)] == [False, False]
    assert [(row.username, row.email) for row in _rows()] == [
        ("sam", None),
        ("quinn", None),
    ]


def test_a_sync_does_not_change_a_guest_without_an_email(app, session, cwng):
    session.add(Settings(key="join_email", value="hidden"))
    _invite("cwng", duration="7")
    _join(app.test_client())
    expires = _rows()[0].expires
    assert expires is not None

    CwngClient(media_server=MediaServer.query.one()).list_users()

    [row] = _rows()
    assert (row.username, row.email, row.expires) == ("sam", None, expires)


# ─── Names ───────────────────────────────────────────────────────────────────


def test_a_name_in_other_letters_is_taken(app, session, cwng):
    """The account belongs to somebody else: the guest must choose another name."""
    owner = cwng.add_user("Sam", password="Owner-Password-1", email="sam@lan.example")
    invitation = _invite("cwng")
    browser = app.test_client()

    refused = _join(browser, "sAM", "new@example.com")

    assert refused.status_code == 200
    assert b"This username is already taken" in refused.data
    assert _rows() == []
    assert cwng.passwords[owner] == "Owner-Password-1"
    db.session.refresh(invitation)
    assert invitation.used is False
    assert _join(browser, "quinn", "new@example.com").status_code == 302


def test_the_guest_sees_why_cwng_refused_the_password(app, session, cwng):
    """An admin can set stricter rules than the join form knows."""
    _invite("cwng")
    browser = app.test_client()
    cwng.min_length = 30

    refused = _join(browser, email="sam@example.com")

    assert refused.status_code == 200
    assert "comply with password validation rules" in refused.get_data(as_text=True)
    assert _rows() == []
    cwng.min_length = 8
    assert _join(browser, email="sam@example.com").status_code == 302


# ─── With another form server ────────────────────────────────────────────────


def test_one_join_makes_both_accounts(app, session, cwng, jellyfin):
    _invite("cwng", "jellyfin", duration="7")

    assert _join(app.test_client(), email="sam@example.com").status_code == 302

    assert jellyfin == ["sam"]
    [books], [movies] = _rows("cwng"), _rows("jellyfin")
    assert cwng.passwords[int(books.token)] == PASSWORD
    assert books.expires is not None
    assert (books.email, movies.email) == ("sam@example.com", "sam@example.com")


def test_two_servers_without_an_email_are_one_person(app, session, cwng, jellyfin):
    session.add(Settings(key="join_email", value="hidden"))
    _invite("cwng", "jellyfin", unlimited=True)

    assert _join(app.test_client()).status_code == 302

    [books], [movies] = _rows("cwng"), _rows("jellyfin")
    assert books.identity_id is not None
    assert books.identity_id == movies.identity_id


@pytest.mark.parametrize("people", [None, 2])
def test_a_guest_can_try_again_after_cwng_was_down(
    app, session, cwng, jellyfin, people
):
    invitation = _invite("jellyfin", "cwng", max_people=people)
    browser = app.test_client()
    cwng.down = OFFLINE

    # Jellyfin made its account, so the guest continues with that one.
    assert _join(browser, email="sam@example.com").status_code == 302
    assert (len(_rows("jellyfin")), len(_rows("cwng"))) == (1, 0)
    cwng.down = None
    assert _join(browser, email="sam@example.com").status_code == 302

    assert jellyfin == ["sam"]
    assert [row.username for row in _rows()] == ["sam"]
    if people:
        assert invites.places_used([invitation]) == {invitation.id: 1}


# ─── A number of people ──────────────────────────────────────────────────────


def test_a_failed_join_takes_no_place(app, session, cwng):
    invitation = _invite("cwng", max_people=2)
    cwng.down = OFFLINE
    first = app.test_client()

    assert _join(first, "sam", "sam@example.com").status_code == 200
    assert invites.places_used([invitation]) == {invitation.id: 0}
    cwng.down = None

    assert _join(first, "sam", "sam@example.com").status_code == 302
    assert _join(app.test_client(), "quinn", "q@example.com").status_code == 302
    assert _join(app.test_client(), "alex", "a@example.com").status_code == 404
    assert [row.username for row in _rows()] == ["sam", "quinn"]


# ─── After a Plex sign-in ────────────────────────────────────────────────────


@pytest.mark.parametrize("server_default", [False, True])
@pytest.mark.parametrize("allowed", [False, True])
@pytest.mark.parametrize("plex", [False, True])
def test_the_invitation_decides_about_downloads(
    app, session, cwng, fake_plex, plex, allowed, server_default
):
    """The same rule with and without Plex: the switch of the invitation."""
    servers = ("plex", "cwng") if plex else ("cwng",)
    _invite(*servers, allow_downloads=allowed, server_default=server_default)
    browser = app.test_client()

    if plex:
        _plex_step(browser, CODE, plex_user="sam")
        response = _password_step(browser)
    else:
        response = _join(browser, email="sam@example.com")

    assert response.status_code == 302
    assert cwng.user("sam")["roles"]["download"] is allowed
    assert _rows()[0].allow_downloads is allowed


def test_the_password_step_says_why_cwng_refused(app, session, cwng, fake_plex):
    _invite("plex", "cwng", duration="7")
    browser = app.test_client()
    _plex_step(browser, CODE, plex_user="sam")
    cwng.min_length = 30

    refused = _password_step(browser)

    assert refused.status_code == 200
    page = refused.get_data(as_text=True)
    assert "could not create your account on Books" in page
    assert PASSWORD_REFUSED.replace("'", "&#39;") in page
    cwng.min_length = 8
    assert _password_step(browser).status_code == 302
    [row] = _rows()
    assert row.username == "sam"
    assert row.expires is not None


@pytest.mark.parametrize("people", [None, 2])
def test_the_password_step_works_again_after_cwng_was_down(
    app, session, cwng, fake_plex, people
):
    _invite("plex", "cwng", max_people=people)
    browser = app.test_client()
    _plex_step(browser, CODE, plex_user="sam")
    cwng.down = OFFLINE

    assert _password_step(browser).status_code == 200
    assert _rows() == []
    cwng.down = None

    assert _password_step(browser).status_code == 302
    assert [row.username for row in _rows()] == ["sam"]
    assert _password_step(browser).status_code == 404


# ─── An account that Wizarr could not store ──────────────────────────────────


@pytest.mark.parametrize("plex", [False, True])
def test_an_account_without_a_row_is_deleted(
    app, session, cwng, fake_plex, monkeypatch, plex
):
    """Without a row it has no expiry, and a retry finds the name taken."""

    def fail(*args, **kwargs):
        raise RuntimeError("database is locked")

    _invite(*(("plex", "cwng") if plex else ("cwng",)))
    browser = app.test_client()
    if plex:
        _plex_step(browser, CODE, plex_user="sam")

    with monkeypatch.context() as patch:
        patch.setattr(client_base, "store_joined_user", fail)
        failed = (
            _password_step(browser) if plex else _join(browser, email="sam@example.com")
        )
    assert failed.status_code == 200
    assert cwng.user("sam") is None
    assert "locked" not in failed.get_data(as_text=True)

    again = _password_step(browser) if plex else _join(browser, email="sam@example.com")
    assert again.status_code == 302
    assert [row.username for row in _rows()] == ["sam"]


# ─── The token stays in Wizarr ───────────────────────────────────────────────

ANSWERS = {
    "offline": OFFLINE,
    "slow": requests.ReadTimeout("slow"),
    "revoked token": (401, {"error": {"code": "unauthorized", "message": "Invalid"}}),
    "error": (500, "Internal Server Error"),
    "proxy": (502, "<html>Bad gateway</html>"),
    "sign-in page": (200, "<html>Sign in</html>"),
    "other JSON": (200, {"status": "ok"}),
    "no object": (200, []),
}


@pytest.mark.parametrize("answer", ANSWERS.values(), ids=ANSWERS.keys())
@pytest.mark.parametrize("plex", [False, True])
def test_a_failed_join_makes_no_row_and_shows_no_secret(
    app, session, cwng, fake_plex, caplog, plex, answer
):
    caplog.set_level(logging.DEBUG)
    _invite(*(("plex", "cwng") if plex else ("cwng",)))
    browser = app.test_client()
    if plex:
        _plex_step(browser, CODE, plex_user="sam")
    cwng.down = answer

    response = (
        _password_step(browser) if plex else _join(browser, email="sam@example.com")
    )

    assert response.status_code == 200
    assert _rows() == []
    page = response.get_data(as_text=True)
    for secret in (TOKEN, PASSWORD):
        assert secret not in page
        assert secret not in caplog.text


def test_a_refusal_without_a_reason_shows_the_status(app, session, cwng):
    _invite("cwng")
    cwng.down = (403, "<html>Forbidden</html>")

    refused = _join(app.test_client(), email="sam@example.com")

    assert "Calibre-Web NextGen returned HTTP 403" in refused.get_data(as_text=True)


def test_expired_invitation_makes_no_account(app, session, cwng):
    yesterday = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
    _invite("cwng", expires=yesterday)

    assert _join(app.test_client(), email="sam@example.com").status_code == 404
    assert _creates(cwng) == []
