"""The emails to guests: an account is active, expired or deleted (#1171).

The tests use the routes, the expiry job and a fake mail server on this
computer (tests/fake_smtp.py). Only the calls to the media servers are fakes.
"""

import datetime
import logging
import re
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
import requests

from app.extensions import db
from app.models import Invitation, Library, MediaServer, Settings, User
from app.services import email as guest_email
from app.services import expiry
from app.services.media import plex as plex_service
from app.services.media.client_base import CLIENTS
from app.services.media.service import forget_user, list_users_for_server
from tests.expiry_helpers import add_expired_users
from tests.fake_smtp import FakeSMTP, fake_smtp, html_of, text_of, wait_until_sent
from tests.test_api_restx import _add_api_key

RAW_KEY = "guest-emails-test-key"
PASSWORD = "Guest-Password-1"  # test fixture, not a real credential
# Nothing listens there, so a call that has no fake fails at once.
INTERNAL_URL = "http://127.0.0.1:9"
ACTIVE = "Your account is now active"
# An account that is no administrator, as Jellyfin, RomM and Audiobookshelf say it.
GUEST = {"Policy": {"IsAdministrator": False}, "role": "viewer", "type": "user"}


# ─── Helpers ─────────────────────────────────────────────────────────────


@pytest.fixture
def mail(admin_client):
    """The fake mail server, with the settings of the admin saved for it."""
    with fake_smtp() as server:
        save_settings(admin_client, server)
        yield server


def save_settings(admin_client, server: FakeSMTP, **changes):
    """Save the form of Settings > Mailing."""
    form = {
        "smtp_enabled": "1",
        "smtp_host": "127.0.0.1",
        "smtp_port": str(server.port),
        "smtp_from_address": "wizarr@example.com",
        "smtp_from_name": "Northside",
        "smtp_language": "en",
        **changes,
    }
    response = admin_client.post(
        "/settings/mailing",
        data={name: value for name, value in form.items() if value is not None},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    return response


def sent(mail: FakeSMTP) -> list:
    """The emails that the server got, after all waiting emails went out."""
    wait_until_sent()
    return mail.messages


def subjects(mail: FakeSMTP) -> list[tuple[str, str]]:
    return [(str(m["To"]), str(m["Subject"])) for m in sent(mail)]


@pytest.fixture
def remote(monkeypatch):
    """The media servers. ``refuses`` has the names of servers that fail.

    ``gone`` has the names of servers that do not have the account any more.
    """
    world = SimpleNamespace(accounts=[], deleted=[], refuses=set(), gone=set())

    def check(server_name):
        if server_name in world.refuses:
            raise requests.ConnectionError("server down")

    def do_join(client, username, _password, _confirm, email, code):
        name = client.server_row.name
        if name in world.refuses:
            return False, "no"
        invitation = Invitation.query.filter_by(code=code).one()
        client.store_joined_user(
            {
                "username": username,
                "email": email,
                "token": f"{name}-{username}",
                "code": code,
                "server_id": client.server_id,
                "expires": expiry.calculate_user_expiry(invitation, client.server_id),
            }
        )
        db.session.commit()
        world.accounts.append((name, username))
        return True, ""

    def create_user(client, username, _password, **_kwargs):
        check(client.server_row.name)
        world.accounts.append((client.server_row.name, username))
        return f"{client.server_row.name}-{username}"

    def delete(client, path, **_kwargs):
        name = client.server_row.name
        check(name)
        if name in world.gone:
            response = requests.Response()
            response.status_code = 404
            raise requests.HTTPError(response=response)
        world.deleted.append((name, path.rsplit("/", 1)[-1]))

    def user_list(client):
        listed = User.query.filter_by(server_id=client.server_id)
        gone = client.server_row.name in world.gone
        return {"admin": {}} | ({} if gone else {u.token: GUEST for u in listed})

    for server_type in ("jellyfin", "romm", "audiobookshelf"):
        client = CLIENTS[server_type]
        monkeypatch.setattr(client, "_do_join", do_join)
        monkeypatch.setattr(client, "create_user", create_user)
        monkeypatch.setattr(client, "delete", delete)
        monkeypatch.setattr(client, "_complete_user_list", user_list)
        monkeypatch.setattr(
            client,
            "disable_user",
            lambda client, _id: client.server_row.name not in world.refuses,
        )
    monkeypatch.setattr(
        CLIENTS["audiobookshelf"], "apply_invite_libraries", lambda *_a, **_k: None
    )
    monkeypatch.setattr(expiry.time, "sleep", lambda _seconds: None)
    return world


@pytest.fixture
def plex(monkeypatch, remote):
    """Plex: the name of the account comes from the token ("token-maya")."""

    class Account:
        def __init__(self, token):
            self.username = token.removeprefix("token-")
            self.email = f"{self.username}@plex.example.com"

    def share(_email, _code, _user_id, server, *_libraries):
        if server.name in remote.refuses:
            raise plex_service.PlexInvitationError("no")

    monkeypatch.setattr(plex_service, "MyPlexAccount", Account)
    monkeypatch.setattr(plex_service, "_invite_user", share)
    monkeypatch.setattr(plex_service, "_post_join_setup", lambda *_args: None)
    return remote


def add_server(name, server_type="jellyfin", **fields):
    server = MediaServer(
        name=name,
        server_type=server_type,
        url=INTERNAL_URL,
        api_key="k",
        **fields,
    )
    db.session.add(server)
    db.session.flush()
    db.session.add(Library(external_id="1", name="Films", server_id=server.id))
    db.session.commit()
    return server


def add_invitation(code, *servers, **fields):
    invitation = Invitation(code=code, used=False, **fields)
    invitation.servers.extend(servers)
    db.session.add(invitation)
    db.session.commit()
    return invitation


def add_user(server, username="maya", email="maya@example.com", **fields):
    user = User(
        username=username,
        email=email,
        token=f"{server.name}-{username}" if server else "none",
        code=fields.pop("code", "OLDCODE"),
        server_id=server.id if server else None,
        **fields,
    )
    db.session.add(user)
    db.session.commit()
    return user.id


def join(guest, code, username="maya", email="maya@example.com"):
    return guest.post(
        "/invitation/process",
        data={
            "code": code,
            "username": username,
            "email": email,
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )


@pytest.fixture
def guest(app):
    """The browser of a guest. ``admin_client`` is the browser of the admin."""
    return app.test_client()


def plex_sign_in(guest, code, name="maya"):
    return guest.post("/join", data={"code": code, "token": f"token-{name}"})


def password_step(guest, code):
    return guest.post(
        f"/j/{code}/password", data={"password": PASSWORD, "confirm": PASSWORD}
    )


def write_lock_is_free(database: str) -> bool:
    connection = sqlite3.connect(database, timeout=0)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        connection.close()


# ─── After the commit ────────────────────────────────────────────────────


@pytest.mark.parametrize("action", ["delete", "disable"])
def test_expiry_sends_after_the_commit_and_without_a_lock(mail, remote, action):
    [user_id] = add_expired_users(db.session, action=action)
    database = db.engine.url.database
    seen = []

    def on_message(_message):
        connection = sqlite3.connect(database)
        row = connection.execute(
            "SELECT is_disabled FROM user WHERE id = ?", (user_id,)
        ).fetchone()
        connection.close()
        seen.append((row, write_lock_is_free(database)))

    mail.on_message = on_message
    assert expiry.disable_or_delete_user_if_expired() == [user_id]

    assert len(sent(mail)) == 1
    assert seen == [(None if action == "delete" else (1,), True)]


def test_no_email_when_the_delete_is_not_saved(mail, remote, monkeypatch):
    [user_id] = add_expired_users(db.session, action="delete")
    commit = db.session.commit

    def failing_commit():
        if remote.deleted and db.session.get(User, user_id) is None:
            raise sqlite3.OperationalError("database is locked")
        commit()

    with monkeypatch.context() as patch:
        patch.setattr(db.session, "commit", failing_commit)
        assert expiry.disable_or_delete_user_if_expired() == []

    assert db.session.get(User, user_id) is not None
    assert sent(mail) == []


# ─── A mail server that does not answer ──────────────────────────────────


def _seconds(mail, action, limit=5):
    """The time that *action* takes. A call that hangs ends after *limit*."""
    start = time.monotonic()
    stop = threading.Timer(limit, mail._stop.set)
    stop.start()
    action()
    stop.cancel()
    return time.monotonic() - start


def test_nobody_waits_for_a_dead_mail_server(
    mail, remote, plex, admin_client, guest, monkeypatch
):
    server = add_server("Films")
    add_invitation("JOIN01", server)
    add_invitation("PLEX01", add_server("Plex", "plex"))
    user_id = add_user(server, "noa", "noa@example.com")
    mail.silent = True
    monkeypatch.setattr("app.services.smtp.TIMEOUT", 0.3, raising=False)

    def everything():
        assert join(guest, "JOIN01").status_code == 302
        assert plex_sign_in(guest, "PLEX01").status_code == 302
        form = {"server_accounts": str(user_id)}
        assert (
            admin_client.post("/users/process-deletion", data=form).status_code == 200
        )

    assert _seconds(mail, everything) < 3
    assert db.session.get(User, user_id) is None
    assert User.query.filter_by(username="maya").count() == 2

    wait_until_sent()
    page = admin_client.get("/settings/mailing", headers={"HX-Request": "true"}).text
    assert "did not answer" in page


def test_the_emails_do_not_change_the_config_of_the_app(mail, remote, guest, app):
    add_invitation("JOIN01", add_server("Films"))
    before = dict(app.config)
    seen = []
    mail.on_message = lambda _message: seen.append(
        {k: v for k, v in app.config.items() if before.get(k) != v}
    )

    join(guest, "JOIN01")

    assert len(sent(mail)) == 1
    assert seen == [{}]


# ─── Each way to join ────────────────────────────────────────────────────


def test_join_form(mail, remote, guest):
    server = add_server("Films", external_url="https://films.example.com")
    add_invitation("JOIN01", server, duration="30")

    assert join(guest, "JOIN01").status_code == 302

    [message] = sent(mail)
    assert message["To"] == "maya@example.com"
    assert message["From"] == "Northside <wizarr@example.com>"
    assert message["Subject"] == f"{ACTIVE} · Films"
    for body in (html_of(message), text_of(message)):
        assert "https://films.example.com" in body
        assert INTERNAL_URL not in body
        assert "maya" in body
        assert "Expiry Date" in body
        assert "OLDCODE" not in body


def test_no_link_without_an_external_address(mail, remote, guest):
    add_invitation("JOIN01", add_server("Films"))

    join(guest, "JOIN01")

    [message] = sent(mail)
    for body in (html_of(message), text_of(message)):
        assert "Open Jellyfin" not in body
        assert INTERNAL_URL not in body


def test_one_email_for_all_servers_of_a_join(mail, remote, guest):
    films = add_server("Films", external_url="https://films.example.com")
    books = add_server("Books", "audiobookshelf", external_url="https://b.example.com")
    games = add_server("Games", "romm")
    add_invitation("JOIN01", films, books, games)
    remote.refuses = {"Games"}

    join(guest, "JOIN01")

    [message] = sent(mail)
    assert message["Subject"] == f"{ACTIVE} · Films and Books"
    for body in (html_of(message), text_of(message)):
        assert "Films" in body and "Books" in body and "Games" not in body
        assert "https://films.example.com" in body and "https://b.example.com" in body


def test_retry_of_a_server_that_failed(mail, remote, guest):
    add_invitation("JOIN01", add_server("Films"), add_server("Games", "romm"))
    remote.refuses = {"Games"}
    join(guest, "JOIN01")
    remote.refuses = set()
    join(guest, "JOIN01")

    assert subjects(mail) == [
        ("maya@example.com", f"{ACTIVE} · Films"),
        ("maya@example.com", f"{ACTIVE} · Games"),
    ]


def test_a_join_that_fails_sends_nothing(mail, remote, plex, guest):
    add_invitation("JOIN01", add_server("Films"))
    add_invitation("PLEX01", add_server("Plex", "plex"))
    remote.refuses = {"Films", "Plex"}

    join(guest, "JOIN01")
    plex_sign_in(guest, "PLEX01")

    assert sent(mail) == []


def test_plex_sign_in(mail, plex, guest):
    add_invitation("PLEX01", add_server("Plex", "plex"), add_server("Plex 2", "plex"))

    assert plex_sign_in(guest, "PLEX01").status_code == 302
    # The same person opens the link one more time: nothing new.
    plex_sign_in(guest, "PLEX01")

    assert subjects(mail) == [("maya@plex.example.com", f"{ACTIVE} · Plex and Plex 2")]


def test_mixed_invitation_gives_one_email_after_the_password_step(mail, plex, guest):
    add_invitation("MIXED1", add_server("Plex", "plex"), add_server("Games", "romm"))

    assert plex_sign_in(guest, "MIXED1").status_code == 302
    assert password_step(guest, "MIXED1").status_code == 302

    assert subjects(mail) == [("maya@plex.example.com", f"{ACTIVE} · Plex and Games")]


def test_retry_in_the_password_step(mail, plex, guest):
    add_invitation(
        "MIXED1",
        add_server("Plex", "plex"),
        add_server("Games", "romm"),
        add_server("Books", "audiobookshelf"),
    )
    plex.refuses = {"Books"}
    plex_sign_in(guest, "MIXED1")
    assert password_step(guest, "MIXED1").status_code == 200
    plex.refuses = set()
    assert password_step(guest, "MIXED1").status_code == 302

    assert subjects(mail) == [
        ("maya@plex.example.com", f"{ACTIVE} · Plex and Games"),
        ("maya@plex.example.com", f"{ACTIVE} · Books"),
    ]


def test_password_step_that_fails_still_tells_about_plex(mail, plex, guest):
    add_invitation("MIXED1", add_server("Plex", "plex"), add_server("Games", "romm"))
    plex.refuses = {"Games"}
    plex_sign_in(guest, "MIXED1")
    password_step(guest, "MIXED1")

    assert subjects(mail) == [("maya@plex.example.com", f"{ACTIVE} · Plex")]


def test_a_person_with_an_account_gets_one_more_server(mail, remote, guest):
    add_user(add_server("Films"))
    add_invitation("JOIN01", add_server("Games", "romm"))

    join(guest, "JOIN01")

    assert subjects(mail) == [("maya@example.com", f"{ACTIVE} · Games")]


def test_the_email_goes_to_the_guest_of_this_join(mail, remote, guest):
    """The user sync can store the row of a guest before the rows of others."""
    server = add_server("Films")
    add_invitation("OPEN01", server, unlimited=True)
    # The sync found the new account of maya. Then noa joined.
    add_user(server, email="empty", code="empty")
    add_user(server, "noa", "noa@example.com", code="OPEN01")

    join(guest, "OPEN01")

    assert subjects(mail) == [("maya@example.com", f"{ACTIVE} · Films")]


@pytest.mark.parametrize("email", [None, "", "empty", "None"])
def test_a_guest_without_an_address_gets_no_email(
    mail, remote, guest, admin_client, email
):
    db.session.add(Settings(key="join_email", value="optional"))
    server = add_server("Films")
    add_invitation("JOIN01", server)
    user_id = add_user(server, "noa", email)

    assert join(guest, "JOIN01", email="").status_code == 302
    admin_client.post("/users/process-deletion", data={"server_accounts": str(user_id)})

    assert db.session.get(User, user_id) is None
    assert sent(mail) == []


# ─── "Deleted" and "expired" tell the truth ──────────────────────────────


def _delete(admin_client, *user_ids):
    return admin_client.post(
        "/users/process-deletion", data={"server_accounts": [str(i) for i in user_ids]}
    )


def test_one_email_for_a_person_with_several_accounts(mail, remote, admin_client):
    films, games = add_server("Films"), add_server("Games", "romm")
    maya = [add_user(films), add_user(games, email="Maya@example.com")]
    noa = add_user(games, "noa", "noa@example.com")

    _delete(admin_client, *maya, noa)

    assert subjects(mail) == [
        ("maya@example.com", "Your account has been deleted · Films and Games"),
        ("noa@example.com", "Your account has been deleted · Games"),
    ]


def test_a_delete_that_the_server_refuses(mail, remote, admin_client):
    films, games = add_server("Films"), add_server("Games", "romm")
    kept, removed = add_user(films), add_user(games)
    remote.refuses = {"Films"}

    _delete(admin_client, kept, removed)

    assert db.session.get(User, kept) is not None
    assert subjects(mail) == [
        ("maya@example.com", "Your account has been deleted · Games")
    ]


def test_a_failed_remote_delete_without_require_remote(mail, remote):
    from app.services.media.service import delete_user, remove_user_from_server

    server = add_server("Films")
    first, second = add_user(server), add_user(server, "noa", "noa@example.com")
    remote.refuses = {"Films"}

    delete_user(first)
    remove_user_from_server(second, server.id)

    assert User.query.count() == 0
    assert sent(mail) == []


def test_an_account_that_the_server_lost_before(mail, remote, admin_client):
    server = add_server("Films")
    first, second = add_user(server), add_user(server, "noa", "noa@example.com")
    remote.gone = {"Films"}

    _delete(admin_client, first)
    admin_client.post(f"/users/{second}/remove-from-server/{server.id}")

    assert User.query.count() == 0
    assert sent(mail) == []


def test_removed_from_wizarr_only(mail, remote, admin_client):
    server = add_server("Films")
    first, second = add_user(server), add_user(server, "noa", "noa@example.com")

    admin_client.post("/users/remove-from-wizarr", data={"uids": str(first)})
    forget_user(second)

    assert User.query.count() == 0
    assert sent(mail) == []


def test_an_account_that_the_user_sync_drops(mail, remote, monkeypatch):
    server = add_server("Films")
    add_user(server, created_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC))
    monkeypatch.setattr(
        CLIENTS["jellyfin"], "_fetch_remote_users", lambda _c: {"x": {"Name": "x"}}
    )
    monkeypatch.setattr(CLIENTS["jellyfin"], "_apply_remote_user", lambda *_args: None)

    list_users_for_server(server)

    assert [user.token for user in User.query] == ["x"]
    assert sent(mail) == []


def test_an_account_that_is_only_in_wizarr(mail, remote, admin_client):
    plex_row = add_user(add_server("Plex", "plex"), email="None")
    local = add_user(None)

    _delete(admin_client, plex_row, local)

    assert User.query.count() == 0
    assert sent(mail) == []


@pytest.mark.parametrize(
    ("server_type", "changes"),
    [
        ("plex", {"admin": None, "_find_plex_user": lambda _c, _email: None}),
        ("kavita", {"_complete_user_list": lambda _c: {}}),
        (
            "navidrome",
            {
                "_native_user": lambda _c, _id: None,
                "_complete_user_list": lambda _c: {},
            },
        ),
    ],
)
def test_other_clients_that_do_not_find_the_account(
    mail, session, admin_client, monkeypatch, server_type, changes
):
    for name, value in changes.items():
        monkeypatch.setattr(CLIENTS[server_type], name, value)

    _delete(admin_client, add_user(add_server("Films", server_type)))

    assert User.query.count() == 0
    assert sent(mail) == []


def test_delete_through_the_api(mail, remote, admin_user, app):
    _add_api_key(db.session, admin_user, RAW_KEY)
    user_id = add_user(add_server("Films"))

    response = app.test_client().delete(
        f"/api/users/{user_id}", headers={"X-API-Key": RAW_KEY}
    )

    assert response.status_code == 200
    assert subjects(mail) == [
        ("maya@example.com", "Your account has been deleted · Films")
    ]


def test_remove_from_one_server(mail, remote, admin_client):
    server = add_server("Films")
    user_id = add_user(server)

    admin_client.post(f"/users/{user_id}/remove-from-server/{server.id}")

    assert subjects(mail) == [
        ("maya@example.com", "Your account has been deleted · Films")
    ]


def test_a_plex_account_itself_is_not_deleted(
    mail, plex, admin_client, monkeypatch, app
):
    monkeypatch.setattr(CLIENTS["plex"], "delete_user", lambda _c, _email: None)
    server = add_server("Plex", "plex")
    _delete(admin_client, add_user(server))
    add_expired_users(db.session, action="delete", server_type="plex")
    expiry.disable_or_delete_user_if_expired()

    deleted, expired = sent(mail)
    for message in (deleted, expired):
        for body in (str(message["Subject"]), html_of(message), text_of(message)):
            assert "account has been" not in body
            assert "account has expired" not in body
    assert deleted["Subject"] == "Your access has been removed · Plex"
    assert expired["Subject"] == "Your access has expired · Server"


def test_expiry_of_several_accounts_of_a_person(mail, remote):
    db.session.add(Settings(key="expiry_action", value="disable"))
    past = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
    for name, server_type in (("Films", "jellyfin"), ("Games", "romm")):
        add_user(add_server(name, server_type), expires=past)

    assert len(expiry.disable_or_delete_user_if_expired()) == 2

    [message] = sent(mail)
    assert message["Subject"] == "Your account has expired · Films and Games"
    assert "your account has been disabled" in text_of(message)


@pytest.mark.parametrize("action", ["delete", "disable"])
def test_no_expired_email_while_the_guest_has_access(mail, remote, action):
    add_expired_users(db.session, action=action)
    remote.refuses = {"Server"}

    assert expiry.disable_or_delete_user_if_expired() == []
    assert sent(mail) == []

    remote.refuses = set()
    expiry.disable_or_delete_user_if_expired()
    expiry.disable_or_delete_user_if_expired()
    assert len(sent(mail)) == 1


def test_two_expiry_runs_at_the_same_time_send_one_email(mail, remote, app):
    add_expired_users(db.session, action="delete")
    start = threading.Barrier(2)

    def run():
        with app.app_context():
            start.wait()
            expiry.disable_or_delete_user_if_expired()

    workers = [threading.Thread(target=run) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    assert len(sent(mail)) == 1


# ─── What a guest can put in an email ────────────────────────────────────


@pytest.mark.parametrize("name", ["evil.example", "bit.ly", "www.evil.com"])
def test_a_name_that_looks_like_a_web_address_is_not_in_the_email(
    mail, remote, guest, name
):
    add_invitation("JOIN01", add_server("Films"))

    assert join(guest, "JOIN01", username=name).status_code == 302

    [message] = sent(mail)
    for body in (str(message), html_of(message), text_of(message)):
        assert name not in body


@pytest.mark.parametrize(
    "name", ['<a href="https://evil.example">x</a>', "https://evil.example", "a@evil"]
)
def test_a_name_from_a_media_server_cannot_add_a_link(mail, remote, admin_client, name):
    _delete(admin_client, add_user(add_server("Films"), name))

    [message] = sent(mail)
    for body in (html_of(message), text_of(message)):
        assert "evil" not in body


def test_no_text_can_add_a_header(mail, remote, guest, admin_client):
    save_settings(admin_client, mail, smtp_from_name="North\r\nBcc: a@example.com")
    add_invitation("JOIN01", add_server("Films\r\nBcc: b@example.com\n\nHello"))

    join(guest, "JOIN01")

    [message] = sent(mail)
    assert message["Bcc"] is None
    assert mail.recipients == ["maya@example.com"]
    assert message["Subject"] == f"{ACTIVE} · Films Bcc: b@example.com Hello"


def test_only_a_correct_address_gets_an_email(mail, remote, admin_client):
    server = add_server("Films")
    _delete(
        admin_client,
        add_user(server, "noa", "a@example.com, b@example.com"),
        add_user(server, "ada", "a@example.com\nBcc: b@example.com"),
        add_user(server, "sam", "a..b@example.com"),
        add_user(server, "kim", "a@example..com"),
        add_user(server),
    )

    assert User.query.count() == 0
    assert [str(message["To"]) for message in sent(mail)] == ["maya@example.com"]


# ─── The log and the admin ───────────────────────────────────────────────


def test_the_log_has_the_user_id_and_not_the_address(
    mail, remote, admin_client, caplog
):
    server = add_server("Films")
    first, second = add_user(server), add_user(server, "noa", "noa@example.com")

    with caplog.at_level(logging.INFO):
        _delete(admin_client, first)
        assert len(sent(mail)) == 1
        mail.refuse["RCPT"] = "550 5.1.1 <noa@example.com> No such user"
        _delete(admin_client, second)
        wait_until_sent()

    lines = [r.getMessage() for r in caplog.records if "mail" in r.getMessage().lower()]
    assert any(re.search(rf"\b{first}\b", line) for line in lines)
    assert any(re.search(rf"\b{second}\b", line) for line in lines)
    assert "@example.com" not in caplog.text


def test_the_admin_sees_an_email_that_failed(mail, remote, guest, admin_client):
    mail.refuse["RCPT"] = "550 5.1.1 No such user"
    add_invitation("JOIN01", add_server("Films"))

    assert join(guest, "JOIN01").status_code == 302
    wait_until_sent()

    page = admin_client.get("/settings/mailing", headers={"HX-Request": "true"}).text
    assert f'"{ACTIVE}" to maya' in page
    assert "550 5.1.1 No such user" in page


def test_nothing_is_sent_while_the_emails_are_off(
    mail, remote, guest, admin_client, monkeypatch
):
    save_settings(admin_client, mail, smtp_enabled=None)
    monkeypatch.setattr(
        guest_email._queue, "submit", lambda *_args: pytest.fail("a new thread")
    )
    server = add_server("Films")
    add_invitation("JOIN01", server)

    join(guest, "JOIN01")
    _delete(admin_client, User.query.one().id)

    assert mail.connections == 0
