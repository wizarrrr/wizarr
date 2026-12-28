"""The emails to guests: an account is active, expired or deleted (#1171).

The tests use the routes, the expiry job and a fake mail server on this
computer (tests/fake_smtp.py). Only the calls to the media servers are fakes.
"""

import datetime
import logging
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from types import SimpleNamespace

import pytest
import requests
from plexapi.exceptions import NotFound
from sqlalchemy.exc import IntegrityError, OperationalError

from app.extensions import db
from app.models import Invitation, Library, MediaServer, Settings, User
from app.services import email as guest_email
from app.services import expiry, invites
from app.services.media import plex as plex_service
from app.services.media.client_base import CLIENTS
from app.services.media.service import (
    delete_user,
    forget_user,
    list_users_for_server,
    remove_user_from_server,
)
from tests.expiry_helpers import add_expired_users
from tests.fake_smtp import FakeSMTP, fake_smtp, html_of, text_of, wait_until_sent
from tests.test_api_restx import _add_api_key

RAW_KEY = "guest-emails-test-key"
PASSWORD = "Guest-Password-1"  # test fixture, not a real credential
# Nothing listens there, so a call that has no fake fails at once.
INTERNAL_URL = "http://127.0.0.1:9"
JELLYFIN_APPS = "https://jellyfin.org/downloads/clients/"
AUDIOBOOKSHELF_APPS = "https://www.audiobookshelf.org/"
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


def web_links(message) -> list[list[str]]:
    """The web addresses in the HTML and in the text of an email."""
    return [
        re.findall(r'href="(http[^"]*)"', html_of(message)),
        re.findall(r": (http\S*)", text_of(message)),
    ]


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
            _not_found_over_http()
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


def _not_found(_user):
    raise NotFound("not there")


def _not_found_over_http():
    response = requests.Response()
    response.status_code = 404
    raise requests.HTTPError(response=response)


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
    monkeypatch.setattr("app.services.smtp.TIMEOUT", 0.3)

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


# ─── A fault in the emails ───────────────────────────────────────────────


def _broken(*_args, **_kwargs):
    raise RuntimeError("the fault of maya@example.com")


@pytest.mark.parametrize(
    "fault",
    ["_is_on", "is_address", "_one_line", "http_url", "_note", "plex_join", "_outbox"],
)
def test_a_fault_in_the_emails_changes_nothing_else(
    mail, plex, guest, admin_client, app, monkeypatch, caplog, fault
):
    films, games = add_server("Films"), add_server("Games", "romm")
    plex_server = add_server("Plex", "plex")
    add_invitation("JOIN01", films)
    add_invitation("PLEX01", plex_server)
    add_invitation("MIXED1", plex_server, games)
    deleted, removed = add_user(films, "noa"), add_user(films, "ada")
    broken = SimpleNamespace(flag=_broken, set_flag=_broken, add=_broken)
    monkeypatch.setattr(
        guest_email, fault, broken if fault in ("plex_join", "_outbox") else _broken
    )

    assert join(guest, "JOIN01").status_code == 302
    assert plex_sign_in(guest, "PLEX01").status_code == 302
    # The invitation is for one person.
    assert plex_sign_in(app.test_client(), "PLEX01", "sam").status_code == 404
    assert plex_sign_in(guest, "MIXED1", "kim").status_code == 302
    assert password_step(guest, "MIXED1").status_code == 302
    _delete(admin_client, deleted)
    admin_client.post(f"/users/{removed}/remove-from-server/{films.id}")

    assert sorted((u.username, u.server.name) for u in User.query) == [
        ("kim", "Games"),
        ("kim", "Plex"),
        ("maya", "Films"),
        ("maya", "Plex"),
    ]
    assert "RuntimeError" in caplog.text
    assert "the fault of" not in caplog.text


@pytest.mark.parametrize("fault", ["_is_on", "is_address", "_note", "_outbox"])
@pytest.mark.parametrize("action", ["delete", "disable"])
def test_a_fault_in_the_emails_does_not_change_the_expiry(
    mail, remote, monkeypatch, action, fault
):
    [user_id] = add_expired_users(db.session, action=action)
    broken = SimpleNamespace(add=_broken) if fault == "_outbox" else _broken
    monkeypatch.setattr(guest_email, fault, broken)

    assert expiry.disable_or_delete_user_if_expired() == [user_id]

    user = db.session.get(User, user_id)
    assert user is None if action == "delete" else user.is_disabled


def test_the_emails_do_not_save_the_rows_of_the_caller(mail, remote):
    """An error in these rows belongs to the caller, with a session that works."""
    server = add_server("Films")
    user = db.session.get(User, add_user(server))
    db.session.add(User(username="noa", token=None, server_id=server.id))

    account = guest_email.account_of(user)

    assert account and account.address == "maya@example.com"
    with pytest.raises(IntegrityError):
        db.session.flush()
    db.session.rollback()


# ─── A mail server with a fault ──────────────────────────────────────────


@pytest.fixture
def short_times(monkeypatch):
    monkeypatch.setattr("app.services.smtp.TIMEOUT", 0.3)
    monkeypatch.setattr("app.services.smtp.TOTAL", 0.8, raising=False)


def _delete_guests(admin_client, server, names):
    """One request for each guest."""
    for name in names:
        _delete(admin_client, add_user(server, name, f"{name}@example.com"))


def test_the_waiting_emails_do_not_try_a_dead_server_again(
    mail, remote, admin_client, monkeypatch
):
    monkeypatch.setattr("app.services.smtp.TIMEOUT", 2)
    server = add_server("Films")
    mail.silent = True

    seconds = _seconds(
        mail,
        lambda: (
            _delete_guests(admin_client, server, ["maya", "noa", "ada", "sam"]),
            wait_until_sent(),
        ),
        limit=12,
    )

    assert mail.connections == 1
    assert seconds < 6
    page = admin_client.get("/settings/mailing", headers={"HX-Request": "true"}).text
    assert "did not answer" in page

    # An email that comes later tries again.
    mail.silent = False
    _delete_guests(admin_client, server, ["kim"])
    assert subjects(mail) == [
        ("kim@example.com", "Your account has been deleted · Films")
    ]


def test_answers_that_never_end_stop_the_emails_for_a_short_time(
    mail, remote, admin_client, short_times
):
    server = add_server("Films")
    mail.drip = "MAIL"
    names = [f"guest{i}" for i in range(12)]

    seconds = _seconds(
        mail,
        lambda: (_delete_guests(admin_client, server, names), wait_until_sent()),
        limit=10,
    )

    # Two connections: a new connection that takes no message is the last one.
    assert mail.connections == 2
    assert seconds < 7


EXPIRED = "Your account has expired · Server"


@pytest.mark.parametrize("point", ["MAIL", "RCPT", "DATA"])
def test_a_server_that_closes_after_10_messages(mail, remote, point):
    add_expired_users(db.session, action="delete", count=30)
    mail.close_at = {point: 10}

    expiry.disable_or_delete_user_if_expired()

    assert sorted(subjects(mail)) == sorted(
        (f"user{i}@example.com", EXPIRED) for i in range(30)
    )
    assert mail.connections == 3


def test_a_server_that_says_goodbye_after_10_messages(mail, remote, monkeypatch):
    """The answer 421 also closes the connection."""
    add_expired_users(db.session, action="delete", count=15)

    def goodbye(_message):
        if len(mail.messages) == 9:
            mail.refuse["DATA"] = "421 4.7.0 Too many messages"

    mail.on_message = goodbye
    connect = mail.process_request
    monkeypatch.setattr(
        mail,
        "process_request",
        lambda *args: (mail.refuse.pop("DATA", None), connect(*args)),
    )
    expiry.disable_or_delete_user_if_expired()

    assert len(sent(mail)) == 15
    assert max(Counter(mail_to for mail_to, _ in subjects(mail)).values()) == 1


def test_a_text_that_the_server_has_does_not_go_out_again(mail, remote):
    """The server got the text and closed. The guest can have the email."""
    add_expired_users(db.session, action="delete", count=10)
    mail.close_at = {"TEXT": 1}

    expiry.disable_or_delete_user_if_expired()

    assert Counter(to for to, _ in subjects(mail)) == Counter(
        f"user{i}@example.com" for i in range(10)
    )
    assert mail.connections == 5
    assert Settings.query.filter_by(key="smtp_last_failure").one().value


@pytest.mark.parametrize(("point", "texts"), [("MAIL", 0), ("TEXT", 2)])
def test_a_server_that_takes_nothing(mail, remote, point, texts):
    add_expired_users(db.session, action="delete", count=10)
    mail.close_at = {point: 0}

    expiry.disable_or_delete_user_if_expired()

    assert len(sent(mail)) == texts
    assert mail.connections == 2


def test_the_next_email_after_a_refused_text(mail, remote):
    """RSET ends the message before, or a strict server refuses the next one."""
    add_expired_users(db.session, action="delete", count=2)
    mail.refuse["DATA"] = "554 5.7.1 No"

    expiry.disable_or_delete_user_if_expired()
    wait_until_sent()

    assert mail.commands[:9] == ["EHLO", *["MAIL", "RCPT", "DATA", "RSET"] * 2]


def test_an_email_that_cannot_be_made_does_not_stop_the_next_one(
    mail, remote, monkeypatch, caplog
):
    add_expired_users(db.session, action="delete", count=2)
    make = guest_email._guest_message

    def broken(settings, event, accounts):
        if accounts[0].username == "user0":
            _broken()
        return make(settings, event, accounts)

    monkeypatch.setattr(guest_email, "_guest_message", broken)
    expiry.disable_or_delete_user_if_expired()

    assert subjects(mail) == [("user1@example.com", EXPIRED)]
    assert "RuntimeError" in caplog.text
    assert "the fault of" not in caplog.text


def test_no_database_connection_is_in_use_while_the_server_answers(mail, remote):
    add_expired_users(db.session, action="delete", count=2)
    pool, seen = db.engine.pool, []
    test_is_ready = threading.Event()

    def on_message(_message):
        test_is_ready.wait(5)
        seen.append(pool.checkedout())

    mail.on_message = on_message
    expiry.disable_or_delete_user_if_expired()
    db.session.remove()
    test_is_ready.set()

    assert len(sent(mail)) == 2
    assert seen == [0, 0]


# ─── Off, and the stop of Wizarr ─────────────────────────────────────────


@pytest.mark.parametrize("one_request", [True, False])
def test_an_email_that_waits_when_the_admin_turns_the_emails_off(
    mail, remote, admin_client, one_request
):
    server = add_server("Films")
    first, second = add_user(server), add_user(server, "noa", "noa@example.com")
    arrived, off = threading.Event(), threading.Event()
    mail.on_message = lambda _message: (arrived.set(), off.wait(5))

    for user_ids in [[first, second]] if one_request else [[first], [second]]:
        _delete(admin_client, *user_ids)
    assert arrived.wait(5)
    save_settings(admin_client, mail, smtp_enabled=None)
    off.set()

    assert [str(message["To"]) for message in sent(mail)] == ["maya@example.com"]


def test_an_email_after_a_fork(mail, remote, admin_client, monkeypatch):
    """A fork copies the outbox with its thread, but the thread does not run."""
    thread = threading.Thread(target=int)
    thread.start()
    thread.join()
    monkeypatch.setattr(guest_email._outbox, "_thread", thread)

    _delete(admin_client, add_user(add_server("Films")))

    assert len(sent(mail)) == 1


STOP = """
import logging, time
from email.message import EmailMessage
from flask import Flask
from app.services import email, smtp

logging.basicConfig()
server = smtp.MailServer("127.0.0.1", {port}, starttls=False)
message = EmailMessage()
message["From"] = message["To"] = "maya@example.com"
email._letter = lambda *_args: (server, message)
email._outbox.add(Flask("app"), [("deleted", [])] * 12)
time.sleep(0.5)
print("stop", time.time(), flush=True)
"""


@pytest.mark.parametrize("silent", [True, False])
def test_a_stop_waits_only_a_short_time_for_the_emails(mail, silent):
    mail.silent = silent
    mail.on_message = lambda _message: time.sleep(0.05)

    result = subprocess.run(  # noqa: S603 - our own code
        [sys.executable, "-c", STOP.format(port=mail.port)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    seconds = time.time() - float(result.stdout.split("stop ")[1])

    assert mail.connections == 1
    assert seconds < 7
    lines = [line for line in result.stderr.splitlines() if "stops" in line]
    if not silent:
        assert len(mail.messages) == 12 and lines == []
        return
    assert len(lines) == 1 and lines[0].endswith(": 12")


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
        assert INTERNAL_URL not in body
        assert "maya" in body
        assert "Expiry Date" in body
        assert "OLDCODE" not in body
    links = ["https://films.example.com", JELLYFIN_APPS]
    assert web_links(message) == [links, links]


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
    links = [
        "https://films.example.com",
        JELLYFIN_APPS,
        "https://b.example.com",
        AUDIOBOOKSHELF_APPS,
    ]
    assert web_links(message) == [links, links]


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


def test_no_email_when_wizarr_does_not_know_the_new_account(
    mail, remote, guest, monkeypatch
):
    """Not to noa, who used the same invitation before."""
    server = add_server("Films")
    add_invitation("OPEN01", server, unlimited=True)
    add_user(server, "noa", "noa@example.com", code="OPEN01")
    monkeypatch.setattr(invites, "find_joined_user", lambda *_a, **_k: None)

    assert join(guest, "OPEN01").status_code == 302

    assert sent(mail) == []


def _locked():
    return OperationalError("UPDATE", None, Exception("database is locked"))


def test_no_email_when_the_join_is_not_saved(mail, remote, guest, monkeypatch):
    add_invitation("JOIN01", add_server("Films"))
    account_of = guest_email.account_of
    copies = []

    def copy(user):
        copies.append(account_of(user))
        monkeypatch.setattr(db.session, "commit", failing_commit)
        return copies[-1]

    def failing_commit():
        monkeypatch.undo()
        raise _locked()

    monkeypatch.setattr(guest_email, "account_of", copy)
    join(guest, "JOIN01")

    assert copies and copies[0].address == "maya@example.com"
    assert sent(mail) == []


def test_one_email_when_wizarr_repairs_the_join(mail, remote, guest, monkeypatch):
    """The end of the claim marks the place again (invites._end_claim)."""
    add_invitation("PEOPLE", add_server("Films"), max_people=2)
    mark, calls = invites._mark_place_used, []

    def locked_one_time(*args):
        calls.append(args)
        if len(calls) == 1:
            raise _locked()
        mark(*args)

    monkeypatch.setattr(invites, "_mark_place_used", locked_one_time)
    join(guest, "PEOPLE")

    assert len(calls) == 2
    assert subjects(mail) == [("maya@example.com", f"{ACTIVE} · Films")]


def test_two_marks_of_one_join_give_one_email(mail, remote):
    server = add_server("Films")
    invitation = add_invitation("OPEN01", server, unlimited=True)
    user = db.session.get(User, add_user(server, code="OPEN01"))

    with guest_email.collect():
        invites.mark_server_used(invitation, server.id, user)
        invites.mark_server_used(invitation, server.id, user)

    [message] = sent(mail)
    assert text_of(message).count("Films") == 2  # the summary and one account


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


@pytest.mark.parametrize("refuses", [True, False])
@pytest.mark.parametrize("one_server", [True, False])
def test_a_remote_delete_without_require_remote(mail, remote, refuses, one_server):
    server = add_server("Films")
    user_id = add_user(server)
    remote.refuses = {"Films"} if refuses else set()

    with guest_email.collect():
        if one_server:
            remove_user_from_server(user_id, server.id)
        else:
            delete_user(user_id)

    assert User.query.count() == 0
    assert len(sent(mail)) == (0 if refuses else 1)


@pytest.mark.parametrize("one_server", [True, False])
def test_no_deleted_email_when_the_delete_is_not_saved(
    mail, remote, monkeypatch, one_server
):
    server = add_server("Films")
    user_id = add_user(server)

    def failing_commit():
        raise _locked()

    with (
        monkeypatch.context() as patch,
        pytest.raises(OperationalError),
        guest_email.collect(),
    ):
        patch.setattr(db.session, "commit", failing_commit)
        if one_server:
            remove_user_from_server(user_id, server.id)
        else:
            delete_user(user_id)
    db.session.rollback()

    assert db.session.get(User, user_id) is not None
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
    with guest_email.collect():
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

    with guest_email.collect():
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
        # Another request removed the account after the lookup.
        (
            "plex",
            {
                "admin": SimpleNamespace(removeFriend=_not_found),
                "_find_plex_user": lambda _c, _email: SimpleNamespace(home=False),
            },
        ),
        ("kavita", {"_complete_user_list": lambda _c: {}}),
        (
            "navidrome",
            {
                "_native_user": lambda _c, _id: None,
                "_complete_user_list": lambda _c: {},
            },
        ),
        (
            "navidrome",
            {
                "_native_user": lambda _c, _id: {
                    "id": "x",
                    "userName": "maya",
                    "isAdmin": False,
                },
                "_native_request": lambda *_args: _not_found_over_http(),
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


def test_no_expired_email_when_the_account_was_gone_before(mail, remote):
    add_expired_users(db.session, action="delete")
    remote.gone = {"Server"}

    assert len(expiry.disable_or_delete_user_if_expired()) == 1

    assert User.query.count() == 0
    assert sent(mail) == []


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


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("maya", True),
        ("o'neil-smith_2", True),
        ("Zoë", True),
        ("a" * 32, True),
        ("a" * 33, False),
        ("two words", False),
        ("Call 555 0199 now your account is locked", False),
    ],
)
def test_the_name_in_the_email(mail, remote, admin_client, name, shown):
    _delete(admin_client, add_user(add_server("Films"), name))

    [message] = sent(mail)
    text = text_of(message).replace("\r\n", "\n")
    assert text.startswith(f"Hello {name},\n" if shown else "Hello,\n")
    assert ("Username: " in text) is shown
    assert "Server: Films\n" in text and "Email: maya@example.com" in text
    html = html_of(message).replace("&#39;", "'")
    assert (name in html) is shown
    assert (">Username<" in html) is shown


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


def test_the_saved_failure_has_no_address(mail, remote, admin_client):
    mail.refuse["RCPT"] = "550 5.1.1 <maya@example.com> No such user"

    _delete(admin_client, add_user(add_server("Films")))
    wait_until_sent()

    failure = Settings.query.filter_by(key="smtp_last_failure").one().value
    assert failure and "No such user" in failure
    assert "maya@example.com" not in failure


def test_a_mailbox_does_not_answer_these_emails(mail, remote, admin_client):
    _delete(admin_client, add_user(add_server("Films")))

    [message] = sent(mail)
    assert message["Auto-Submitted"] == "auto-generated"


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
        guest_email._outbox, "add", lambda *_args: pytest.fail("a new thread")
    )
    server = add_server("Films")
    add_invitation("JOIN01", server)

    join(guest, "JOIN01")
    _delete(admin_client, User.query.one().id)

    assert mail.connections == 0
