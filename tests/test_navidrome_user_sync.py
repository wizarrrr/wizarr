"""The Navidrome user sync lists the users through the native API.

The Subsonic ``getUsers`` of Navidrome returns only the account that makes the
request (server/subsonic/users.go, GetUsers). The shared sync loop deletes each
stored user that is not in the list, so a sync through ``getUsers`` deleted
the Wizarr row of every other Navidrome user, with its expiry date, its notes
and its invitation links.

The complete list comes from the native API: ``POST /auth/login`` gives a
token, and ``GET /api/user`` with the header ``x-nd-authorization`` returns
all users to an administrator.

The fake server below answers as Navidrome does on both APIs, so the same
tests show the old behaviour on a tree that still calls ``getUsers``.
"""

import datetime as dt
import json
import logging
from urllib.parse import urlsplit

import pytest
import requests

from app.models import Invitation, MediaServer, User
from app.services.media import client_base
from app.services.media.navidrome import NavidromeClient

ND = "http://navidrome.lan:4533"
PASSWORD = "nd-admin-password"  # test fixture, not a real credential
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhZG1pbiJ9.c2lnbmF0dXJl"

NATIVE_USERS = [
    {"id": "u-1", "userName": "admin", "name": "Admin", "email": "", "isAdmin": True},
    {
        "id": "u-2",
        "userName": "alice",
        "name": "Alice",
        "email": "alice@example.com",
        "isAdmin": False,
    },
    {
        "id": "u-3",
        "userName": "Bob",
        "name": "Bob",
        "email": "bob@example.com",
        "isAdmin": False,
    },
]

LOGIN_OK = {
    "id": "u-1",
    "name": "Admin",
    "username": "admin",
    "isAdmin": True,
    "token": JWT,
}


def _response(url, status=200, body=None, headers=None):
    response = requests.Response()
    response.status_code = status
    response.url = url
    response.encoding = "utf-8"
    if isinstance(body, str):
        response._content = body.encode()
        response.headers["Content-Type"] = "text/html"
    else:
        response._content = json.dumps(body).encode()
        response.headers["Content-Type"] = "application/json"
    response.headers.update(headers or {})
    return response


class FakeNavidrome:
    """Answer the login, the native user list and the Subsonic ``getUsers``.

    ``login`` and ``users`` are each ``(status, body)``, ``(status, body,
    headers)`` or an exception to raise.
    """

    def __init__(self, login=None, users=None):
        self.login = login or (200, LOGIN_OK)
        self.users = users or (
            200,
            NATIVE_USERS,
            {"X-Total-Count": str(len(NATIVE_USERS))},
        )
        self.calls = []

    @property
    def paths(self):
        return [path for _method, path, _kwargs in self.calls]

    def request(self, method, url, **kwargs):
        path = urlsplit(url).path
        self.calls.append((method.upper(), path, kwargs))
        if path == "/auth/login":
            return self._answer(url, self.login)
        if path == "/api/user":
            sent = kwargs.get("headers", {}).get("x-nd-authorization")
            if sent != f"Bearer {JWT}":
                return _response(url, 401, {"error": "Not authenticated"})
            return self._answer(url, self.users)
        if path == "/rest/getUsers":
            # Navidrome returns only the account that makes the request.
            only_self = {"username": "admin", "adminRole": True, "email": ""}
            body = {
                "subsonic-response": {"status": "ok", "users": {"user": [only_self]}}
            }
            return _response(url, 200, body)
        return _response(url, 404, "<html>not found</html>")

    @staticmethod
    def _answer(url, spec):
        if isinstance(spec, Exception):
            raise spec
        return _response(url, *spec)


@pytest.fixture
def server(session, clear_media_caches):
    row = MediaServer(name="nd", server_type="navidrome", url=ND, api_key=PASSWORD)
    session.add(row)
    session.commit()
    return row


@pytest.fixture
def navidrome(monkeypatch):
    def install(**kwargs):
        fake = FakeNavidrome(**kwargs)
        monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
        return fake

    return install


EXPIRES = dt.datetime.fromisoformat("2027-03-01T12:00:00")


def _seed(session, server):
    """Store the three users. ``alice`` has an expiry, notes and an invitation."""
    invitation = Invitation(code="INVITE1", used=True)
    session.add(invitation)
    for name in ("admin", "alice", "Bob"):
        session.add(
            User(
                token=name,
                username=name,
                email=f"{name.lower()}@stored.example",
                code="INVITE1" if name == "alice" else "empty",
                server_id=server.id,
            )
        )
    session.commit()
    alice = User.query.filter_by(server_id=server.id, username="alice").one()
    alice.expires = EXPIRES
    alice.notes = "Pays each year"
    invitation.users.append(alice)
    invitation.used_by = alice
    session.commit()
    return alice.id


def _rows(server):
    users = User.query.filter_by(server_id=server.id).all()
    return {user.username: user for user in users}


def _assert_seed_is_intact(server, alice_id):
    rows = _rows(server)
    assert set(rows) == {"admin", "alice", "Bob"}
    alice = rows["alice"]
    assert alice.id == alice_id
    assert alice.expires == EXPIRES
    assert alice.notes == "Pays each year"
    assert alice.code == "INVITE1"
    assert [inv.code for inv in alice.used_invitations] == ["INVITE1"]
    assert Invitation.query.filter_by(code="INVITE1").one().used_by_id == alice_id


def test_sync_stores_all_users_of_the_server(session, server, navidrome):
    navidrome()

    users = NavidromeClient(media_server=server).list_users()

    assert {user.username for user in users} == {"admin", "alice", "Bob"}
    rows = _rows(server)
    assert set(rows) == {"admin", "alice", "Bob"}
    assert rows["admin"].is_admin is True
    assert rows["alice"].is_admin is False
    assert rows["alice"].email == "alice@example.com"
    # A new row keeps the username as its token, as before.
    assert rows["Bob"].token == "Bob"


def test_sync_logs_in_and_sends_the_token_in_the_navidrome_header(
    session, server, navidrome
):
    fake = navidrome()

    NavidromeClient(media_server=server).list_users()

    assert [(method, path) for method, path, _kw in fake.calls] == [
        ("POST", "/auth/login"),
        ("GET", "/api/user"),
    ]
    login, listing = fake.calls[0][2], fake.calls[1][2]
    assert login["json"] == {"username": "admin", "password": PASSWORD}
    assert listing["headers"]["x-nd-authorization"] == f"Bearer {JWT}"
    # No paging parameters: Navidrome then returns all users in one answer.
    assert not listing.get("params")


def test_stored_user_with_expiry_and_notes_survives_a_sync(session, server, navidrome):
    """On a tree that syncs through getUsers, two of the three rows are deleted."""
    alice_id = _seed(session, server)
    navidrome()

    client = NavidromeClient(media_server=server)
    client.list_users()

    assert client.remote_errors == 0
    assert sorted(_rows(server)) == ["Bob", "admin", "alice"]
    _assert_seed_is_intact(server, alice_id)


def test_sync_never_calls_getusers(session, server, navidrome):
    _seed(session, server)
    fake = navidrome()

    NavidromeClient(media_server=server).list_users()

    assert fake.paths
    assert not [path for path in fake.paths if path.startswith("/rest")]


def test_sync_removes_a_user_that_navidrome_no_longer_has(session, server, navidrome):
    _seed(session, server)
    navidrome(users=(200, NATIVE_USERS[:2], {"X-Total-Count": "2"}))

    NavidromeClient(media_server=server).list_users()

    assert set(_rows(server)) == {"admin", "alice"}


def test_usernames_match_exactly(session, server, navidrome):
    """The stored rows match by the exact name, so ``Bob`` is not ``bob``."""
    _seed(session, server)
    renamed = [*NATIVE_USERS[:2], {**NATIVE_USERS[2], "userName": "bob"}]
    navidrome(users=(200, renamed, {"X-Total-Count": "3"}))

    NavidromeClient(media_server=server).list_users()

    assert set(_rows(server)) == {"admin", "alice", "bob"}


def test_an_empty_navidrome_email_keeps_the_stored_email(session, server, navidrome):
    _seed(session, server)
    navidrome()

    NavidromeClient(media_server=server).list_users()

    rows = _rows(server)
    assert rows["admin"].email == "admin@stored.example"
    assert rows["alice"].email == "alice@example.com"


def _users_without(key):
    return [*NATIVE_USERS[:2], {k: v for k, v in NATIVE_USERS[2].items() if k != key}]


# Each case is one way for the native API to fail or to give a list that is
# not complete. None of them may delete a stored user.
BAD_REMOTES = {
    "login refused": {"login": (401, {"error": "Invalid username or password"})},
    "login rate limited": {"login": (429, "Too Many Requests")},
    "login server error": {"login": (500, {"error": "Unknown error"})},
    "login not reachable": {"login": requests.ConnectionError("refused")},
    "login without a token": {"login": (200, {"id": "u-1", "isAdmin": True})},
    "login with an empty token": {"login": (200, {**LOGIN_OK, "token": ""})},
    "login token is not a string": {"login": (200, {**LOGIN_OK, "token": 7})},
    "login is not JSON": {"login": (200, "<html>Sign in</html>")},
    "login is a list": {"login": (200, [JWT])},
    "login is not an administrator": {"login": (200, {**LOGIN_OK, "isAdmin": False})},
    # An old Navidrome, or a reverse proxy that passes only /rest.
    "no native login": {"login": (404, "<html>not found</html>")},
    "no native user list": {"users": (404, "<html>not found</html>")},
    "list server error": {"users": (500, {"error": "boom"})},
    "list forbidden": {"users": (403, {"error": "Permission denied"})},
    "list not reachable": {"users": requests.ConnectionError("reset")},
    "list times out": {"users": requests.ReadTimeout("timed out")},
    "list is not JSON": {"users": (200, "<html>Navidrome</html>")},
    "list is an object": {"users": (200, {"users": NATIVE_USERS})},
    "list is null": {"users": (200, None)},
    "entry is not an object": {"users": (200, [*NATIVE_USERS[:2], "Bob"])},
    "entry without a username": {"users": (200, _users_without("userName"))},
    "entry with an empty username": {
        "users": (200, [*NATIVE_USERS[:2], {**NATIVE_USERS[2], "userName": ""}])
    },
    "entry with a username that is not a string": {
        "users": (200, [*NATIVE_USERS[:2], {**NATIVE_USERS[2], "userName": 3}])
    },
    "same username two times": {"users": (200, [*NATIVE_USERS[:2], NATIVE_USERS[1]])},
    "partial page": {"users": (200, NATIVE_USERS[:1], {"X-Total-Count": "3"})},
    "total is not a number": {"users": (200, NATIVE_USERS, {"X-Total-Count": "many"})},
}


@pytest.mark.parametrize("case", sorted(BAD_REMOTES))
def test_a_failed_or_incomplete_list_never_prunes(
    session, server, navidrome, caplog, case
):
    alice_id = _seed(session, server)
    fake = navidrome(**BAD_REMOTES[case])
    client = NavidromeClient(media_server=server)

    with caplog.at_level(logging.DEBUG):
        users = client.list_users()

    assert {user.username for user in users} == {"admin", "alice", "Bob"}
    _assert_seed_is_intact(server, alice_id)
    # The sync counts as failed, so the throttle tries again.
    assert client.remote_errors >= 1
    # No fall back to getUsers, which would prune.
    assert not [path for path in fake.paths if path.startswith("/rest")]
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert PASSWORD not in logged
    assert JWT not in logged


@pytest.mark.parametrize("case", sorted(BAD_REMOTES))
def test_fetch_raises_for_a_failed_or_incomplete_list(session, server, navidrome, case):
    navidrome(**BAD_REMOTES[case])

    with pytest.raises(Exception) as error:
        NavidromeClient(media_server=server)._fetch_remote_users()

    assert PASSWORD not in str(error.value)
    assert JWT not in str(error.value)


def test_an_empty_list_never_prunes(session, server, navidrome):
    alice_id = _seed(session, server)
    fake = navidrome(users=(200, [], {"X-Total-Count": "0"}))

    users = NavidromeClient(media_server=server).list_users()

    assert {user.username for user in users} == {"admin", "alice", "Bob"}
    _assert_seed_is_intact(server, alice_id)
    assert not [path for path in fake.paths if path.startswith("/rest")]


def test_no_password_means_no_request(session, server, navidrome):
    alice_id = _seed(session, server)
    fake = navidrome()
    client = NavidromeClient(media_server=server)
    client.token = None

    client.list_users()

    assert fake.calls == []
    _assert_seed_is_intact(server, alice_id)


@pytest.mark.parametrize("token", ["bad\r\ntoken", "two words", "tökén"])
def test_a_token_that_is_not_a_jwt_is_never_sent(
    session, server, navidrome, caplog, token
):
    """A token with other characters could come back in an error text."""
    alice_id = _seed(session, server)
    fake = navidrome(login=(200, {**LOGIN_OK, "token": token}))
    client = NavidromeClient(media_server=server)

    with caplog.at_level(logging.DEBUG):
        client.list_users()
    with pytest.raises(ValueError) as error:
        client._fetch_remote_users()

    assert "/api/user" not in fake.paths
    assert token not in str(error.value)
    assert token not in "\n".join(r.getMessage() for r in caplog.records)
    _assert_seed_is_intact(server, alice_id)


def test_error_text_has_no_password_and_no_token(session, server, navidrome):
    """A transport error that repeats the secrets does not pass them on."""
    echo = requests.ConnectionError(f"failed with {PASSWORD} and Bearer {JWT}")
    navidrome(users=echo)

    with pytest.raises(requests.ConnectionError) as error:
        NavidromeClient(media_server=server)._fetch_remote_users()

    assert PASSWORD not in str(error.value)
    assert JWT not in str(error.value)
