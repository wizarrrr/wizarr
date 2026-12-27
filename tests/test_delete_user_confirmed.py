"""A delete counts only when the media server confirms it.

``service.delete_user(..., require_remote=True)`` keeps the Wizarr row when
``delete_user`` of the client raises, unless the error is a 404. So each client
must raise when the server did not confirm the delete, and it must not raise a
404 for an account that is still there.

What each client does:

============== ============================ ==========================================
Client         Delete request               "The account is not there"
============== ============================ ==========================================
jellyfin, emby DELETE /Users/{id}           404, and not in GET /Users
audiobookshelf DELETE /api/users/{id}       404, and not in GET /api/users
komga          DELETE /api/v2/users/{id}    404, and not in GET /api/v2/users
romm           DELETE /api/users/{id}       404, and not in GET /api/users
drop           DELETE /api/v1/admin/users/  404, and not in GET /api/v1/admin/users
               {id}
kavita         DELETE /api/Users/delete-    not in GET /api/Users?includePending=true;
               user?userId=&username=       no delete request is sent then
navidrome      DELETE /api/user/{id}        404 for the id, and not in GET /api/user
plex           removeHomeUser, then         not in the user list of plex.tv, or
               removeFriend                 NotFound. A row without an e-mail address
                                            is local only: no request
============== ============================ ==========================================

For all of them:

- A 404 alone is not sufficient: a reverse proxy also answers 404 when the
  server behind it is down.
- A redirect that changes the DELETE to a GET deletes nothing, so it raises.
- An administrator of the server is never deleted (Plex does not list the owner).

All HTTP calls go to fakes, or to a server on this computer.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
import requests
from plexapi.exceptions import BadRequest, NotFound

from app.extensions import db
from app.models import ExpiredUser, MediaServer, User
from app.services import expiry
from app.services.media import client_base, kavita, service
from app.services.media.client_base import NotConfirmedError, ProtectedAccountError
from app.services.media.plex import PlexClient
from tests.expiry_helpers import add_expired_users
from tests.navidrome_fake import PASSWORD, FakeNavidrome

URL = "http://media.lan"


def _response(status, body=None):
    response = requests.Response()
    response.status_code = status
    response.url = URL
    response._content = b"" if body is None else json.dumps(body).encode()
    return response


class FakeServer:
    """A media server with accounts that Wizarr reads by id.

    ``down`` is the answer to each request while the server is down: an error,
    or the status of the reverse proxy before it. ``refuse`` is the status of
    each delete request.
    """

    def __init__(self, list_path, accounts, *, wrap=None, id_field="id"):
        self.list_path = list_path
        self.accounts = accounts
        self.wrap = wrap or (lambda accounts: accounts)
        self.id_field = id_field
        self.down = None
        self.refuse = None
        self.calls = []

    def ids(self):
        return [str(account[self.id_field]) for account in self.accounts]

    def deletes(self):
        return [path for method, path in self.calls if method == "DELETE"]

    def request(self, method, url, **_kwargs):
        path = urlsplit(url).path
        self.calls.append((method, path))
        if isinstance(self.down, Exception):
            raise self.down
        if self.down:
            return _response(self.down)
        if (method, path) == ("GET", self.list_path):
            return _response(200, self.wrap(self.accounts))
        if method == "DELETE":
            return self._delete(path.removeprefix(self.list_path + "/"))
        return _response(405)

    def _delete(self, account_id):
        if self.refuse:
            return _response(self.refuse)
        if account_id not in self.ids():
            return _response(404)
        self.accounts = [
            a for a in self.accounts if str(a[self.id_field]) != account_id
        ]
        return _response(204)


def _policy(is_admin):
    return {"Policy": {"IsAdministrator": is_admin}}


# server type: (path of the list, fields of an account, form of the list)
ID_SERVERS = {
    "jellyfin": ("/Users", _policy, {"id_field": "Id"}),
    "emby": ("/Users", _policy, {"id_field": "Id"}),
    "audiobookshelf": (
        "/api/users",
        lambda is_admin: {"type": "admin" if is_admin else "user"},
        {"wrap": lambda accounts: {"users": accounts}},
    ),
    "komga": (
        "/api/v2/users",
        lambda is_admin: {"roles": ["ADMIN", "USER"] if is_admin else ["USER"]},
        {},
    ),
    "romm": (
        "/api/users",
        lambda is_admin: {
            "role": "admin" if is_admin else "user",
            "username": "someone",
        },
        {},
    ),
    "drop": ("/api/v1/admin/users", lambda is_admin: {"admin": is_admin}, {}),
}


def _use(monkeypatch, fake):
    monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
    monkeypatch.setattr(kavita, "get_http_session", lambda: fake)


def _row(session, server_type, token, *, username="sam", email="sam@example.com"):
    server = MediaServer(name="Media", server_type=server_type, url=URL, api_key="k")
    session.add(server)
    session.flush()
    user = User(
        token=token,
        username=username,
        email=email,
        code="CODE",
        notes="paid until May",
        server_id=server.id,
    )
    session.add(user)
    session.commit()
    return user.id


@pytest.fixture(params=sorted(ID_SERVERS))
def id_server(request, session, monkeypatch):
    """(the fake server, the row of its guest "7"); "1" is its administrator."""
    path, fields, options = ID_SERVERS[request.param]
    id_field = options.get("id_field", "id")
    fake = FakeServer(
        path,
        [{id_field: "1", **fields(True)}, {id_field: "7", **fields(False)}],
        **options,
    )
    _use(monkeypatch, fake)
    return fake, _row(session, request.param, "7")


def _delete(user_id):
    service.delete_user(user_id, require_remote=True)


def _is_kept(user_id):
    db.session.rollback()
    return db.session.get(User, user_id) is not None


# ─── clients that delete by id ───────────────────────────────────────────────


def test_a_confirmed_delete_removes_the_row(id_server):
    fake, user_id = id_server

    _delete(user_id)

    assert not _is_kept(user_id)
    assert fake.ids() == ["1"]


@pytest.mark.parametrize(
    "error", [requests.ConnectionError("refused"), requests.ReadTimeout("slow")]
)
def test_a_server_that_does_not_answer_keeps_the_row(id_server, error):
    fake, user_id = id_server
    fake.down = error

    with pytest.raises(type(error)):
        _delete(user_id)

    assert _is_kept(user_id)


@pytest.mark.parametrize("status", [400, 401, 403, 500, 502])
def test_a_refused_delete_keeps_the_row(id_server, status):
    fake, user_id = id_server
    fake.refuse = status

    with pytest.raises(requests.HTTPError):
        _delete(user_id)

    assert _is_kept(user_id)


def test_an_account_that_is_not_there_counts_as_deleted(id_server):
    fake, user_id = id_server
    fake._delete("7")

    _delete(user_id)

    assert not _is_kept(user_id)


def test_the_404_of_a_proxy_keeps_the_row(id_server):
    """Traefik answers 404 for a host whose container is stopped."""
    fake, user_id = id_server
    fake.down = 404

    with pytest.raises(NotConfirmedError):
        _delete(user_id)

    assert _is_kept(user_id)


def test_a_404_for_an_account_on_the_list_keeps_the_row(id_server):
    fake, user_id = id_server
    fake.refuse = 404

    with pytest.raises(NotConfirmedError):
        _delete(user_id)

    assert _is_kept(user_id)


def test_an_empty_user_list_confirms_nothing(id_server):
    """Each server has at least the account of its administrator."""
    fake, user_id = id_server
    fake.accounts = []

    with pytest.raises(NotConfirmedError):
        _delete(user_id)

    assert _is_kept(user_id)


def test_an_administrator_is_never_deleted(id_server):
    fake, user_id = id_server
    db.session.get(User, user_id).token = "1"
    db.session.commit()

    with pytest.raises(ProtectedAccountError):
        _delete(user_id)

    assert _is_kept(user_id)
    assert fake.deletes() == []


def test_a_redirect_that_drops_the_delete_keeps_the_row(session, monkeypatch):
    """requests follows a 302 with a GET: 200, but nothing was deleted."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, status, body=b"", **headers):
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            seen.append(("GET", self.path))
            account = {"Id": "7", "Policy": {"IsAdministrator": False}}
            self._answer(200, json.dumps([account]).encode())

        def do_DELETE(self):
            seen.append(("DELETE", self.path))
            self._answer(302, Location="/login")

        def log_message(self, *_args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        user_id = _row(session, "jellyfin", "7")
        server = MediaServer.query.one()
        server.url = f"http://127.0.0.1:{httpd.server_port}"
        db.session.commit()

        with pytest.raises(NotConfirmedError):
            _delete(user_id)
    finally:
        httpd.shutdown()
        httpd.server_close()

    assert ("DELETE", "/Users/7") in seen and ("GET", "/login") in seen
    assert _is_kept(user_id)


# ─── Kavita ──────────────────────────────────────────────────────────────────


class FakeKavita:
    """The Kavita user API, as in API/Controllers/UsersController.cs.

    Up to v0.9.1.4, delete-user reads ``username`` and gives 400 for a name
    that it does not have. From v0.9.2 it reads ``userId`` and gives 404. An
    account that did not confirm its e-mail is only in the list with
    ``includePending=true``.
    """

    def __init__(self, version):
        self.by_id = version >= (0, 9, 2)
        self.accounts = [
            {"id": 1, "username": "boss", "email": "b@x.lan", "roles": ["Admin"]},
            {"id": 7, "username": "sam", "email": "sam@x.lan", "roles": ["Login"]},
        ]
        self.down = None
        self.refuse = None
        self.raw_list = None

    def names(self):
        return [account["username"] for account in self.accounts]

    def post(self, _url, **_kwargs):
        if isinstance(self.down, Exception):
            raise self.down
        return _response(200, {"token": "jwt"})

    def request(self, method, url, *, params=None, **_kwargs):
        if isinstance(self.down, Exception):
            raise self.down
        if self.down:
            return _response(self.down)
        parts = urlsplit(url)
        params = {**dict(p.split("=") for p in parts.query.split("&") if p)} | (
            params or {}
        )
        if (method, parts.path) == ("GET", "/api/Users"):
            if self.raw_list is not None:
                return self.raw_list
            pending = params.get("includePending") == "true"
            return _response(
                200, [a for a in self.accounts if pending or not a.get("isPending")]
            )
        if (method, parts.path) == ("DELETE", "/api/Users/delete-user"):
            return self._delete(params)
        return _response(405)

    def _delete(self, params):
        if self.refuse:
            return _response(self.refuse)
        key, missing = ("userId", 404) if self.by_id else ("username", 400)
        field = "id" if self.by_id else "username"
        wanted = str(params.get(key))
        kept = [a for a in self.accounts if str(a[field]) != wanted]
        if len(kept) == len(self.accounts):
            return _response(missing)
        self.accounts = kept
        return _response(200)


@pytest.fixture(params=[(0, 9, 1), (0, 9, 2)], ids=["v0.9.1", "v0.9.2"])
def kavita_server(request, monkeypatch):
    fake = FakeKavita(request.param)
    _use(monkeypatch, fake)
    monkeypatch.setattr(kavita, "_JWT_TOKEN_CACHE", {})
    return fake


def test_kavita_deletes_the_account_with_the_id(session, kavita_server):
    user_id = _row(session, "kavita", "7")

    _delete(user_id)

    assert not _is_kept(user_id)
    assert kavita_server.names() == ["boss"]


@pytest.mark.parametrize(
    "error", [requests.ConnectionError("refused"), 401, 404, 500, 502]
)
def test_kavita_that_is_down_keeps_the_row(session, kavita_server, error):
    kavita_server.down = error
    user_id = _row(session, "kavita", "7")

    with pytest.raises((requests.RequestException, NotConfirmedError)):
        _delete(user_id)

    assert _is_kept(user_id)


@pytest.mark.parametrize("status", [400, 403, 404, 500])
def test_kavita_that_refuses_the_delete_keeps_the_row(session, kavita_server, status):
    kavita_server.refuse = status
    user_id = _row(session, "kavita", "7")

    with pytest.raises((requests.HTTPError, NotConfirmedError)):
        _delete(user_id)

    assert _is_kept(user_id)


@pytest.mark.parametrize("answer", [_response(200), _response(200, [])])
def test_kavita_without_a_user_list_keeps_the_row(session, kavita_server, answer):
    """Kavita can answer 200 with no body when its token is too old."""
    kavita_server.raw_list = answer
    user_id = _row(session, "kavita", "7")

    with pytest.raises((ValueError, NotConfirmedError)):
        _delete(user_id)

    assert _is_kept(user_id)


def test_kavita_does_not_use_the_name_when_the_id_is_gone(session, kavita_server):
    """A new account with the same name is another person."""
    kavita_server.accounts[1]["id"] = 8
    user_id = _row(session, "kavita", "7", username="sam")

    _delete(user_id)

    assert not _is_kept(user_id)
    assert kavita_server.names() == ["boss", "sam"]


def test_kavita_uses_the_current_name_of_the_id(session, kavita_server):
    kavita_server.accounts[1]["username"] = "sam & co"
    kavita_server.accounts.append(
        {"id": 8, "username": "sam", "email": "new@x.lan", "roles": ["Login"]}
    )
    user_id = _row(session, "kavita", "7", username="sam")

    _delete(user_id)

    assert not _is_kept(user_id)
    assert kavita_server.names() == ["boss", "sam"]


def test_kavita_deletes_an_account_that_is_pending(session, kavita_server):
    kavita_server.accounts[1]["isPending"] = True
    user_id = _row(session, "kavita", "7")

    _delete(user_id)

    assert not _is_kept(user_id)
    assert kavita_server.names() == ["boss"]


@pytest.mark.parametrize("key", ["sam", "sam@x.lan"])
def test_kavita_finds_a_row_that_has_no_id(session, kavita_server, key):
    """An old row, or a join where Kavita did not give the id."""
    user_id = _row(session, "kavita", key)

    _delete(user_id)

    assert not _is_kept(user_id)
    assert kavita_server.names() == ["boss"]


def test_kavita_does_not_guess_between_two_accounts(session, kavita_server):
    kavita_server.accounts.append(
        {"id": 8, "username": "sam@x.lan", "email": "o@x.lan", "roles": ["Login"]}
    )
    user_id = _row(session, "kavita", "sam@x.lan")

    with pytest.raises(NotConfirmedError):
        _delete(user_id)

    assert _is_kept(user_id)
    assert len(kavita_server.accounts) == 3


def test_kavita_never_deletes_an_administrator(session, kavita_server):
    user_id = _row(session, "kavita", "1")

    with pytest.raises(ProtectedAccountError):
        _delete(user_id)

    assert _is_kept(user_id)
    assert "boss" in kavita_server.names()


# ─── Navidrome ───────────────────────────────────────────────────────────────


@pytest.fixture
def navidrome(session, monkeypatch):
    fake = FakeNavidrome()
    _use(monkeypatch, fake)
    remote_id = fake.add_user("sam")
    user_id = _row(session, "navidrome", remote_id)
    MediaServer.query.one().api_key = PASSWORD
    db.session.commit()
    return fake, remote_id, user_id


def test_navidrome_that_no_longer_has_the_account_counts_as_deleted(navidrome):
    fake, remote_id, user_id = navidrome
    del fake.users[remote_id]

    _delete(user_id)

    assert not _is_kept(user_id)


@pytest.mark.parametrize("list_answer", [None, (404, "404 page not found")])
def test_navidrome_with_a_404_of_a_proxy_keeps_the_row(navidrome, list_answer):
    fake, remote_id, user_id = navidrome
    # Wizarr has a token from before, so there is no login that fails.
    client_base.CLIENTS["navidrome"](MediaServer.query.one()).check_native_api()
    fake.fail["GET", f"/api/user/{remote_id}"] = (404, "404 page not found")
    if list_answer:
        fake.fail["GET", "/api/user"] = list_answer

    with pytest.raises(NotConfirmedError):
        _delete(user_id)

    assert _is_kept(user_id)


def test_navidrome_never_deletes_an_administrator(navidrome):
    fake, remote_id, user_id = navidrome
    fake.users[remote_id]["isAdmin"] = True

    with pytest.raises(ProtectedAccountError):
        _delete(user_id)

    assert _is_kept(user_id)


# ─── Plex ────────────────────────────────────────────────────────────────────


def _plex(monkeypatch, *, home=False, home_error=None, friend_error=None):
    client = PlexClient.__new__(PlexClient)
    admin = Mock()
    admin.users.return_value = [
        Mock(title="sam", username="sam", email="sam@example.com", id=7, home=home)
    ]
    admin.removeHomeUser.side_effect = home_error
    admin.removeFriend.side_effect = friend_error
    client._admin = admin
    monkeypatch.setattr(service, "get_client_for_media_server", lambda _server: client)
    return admin


def test_plex_that_refuses_to_remove_a_home_user_keeps_the_row(session, monkeypatch):
    """A Home user is not a friend, so removeFriend answers NotFound."""
    refused = BadRequest("(500) internal_server_error")
    _plex(monkeypatch, home=True, home_error=refused, friend_error=NotFound("(404)"))
    user_id = _row(session, "plex", "None")

    with pytest.raises(BadRequest):
        _delete(user_id)

    assert _is_kept(user_id)


def test_plex_still_removes_a_home_user_who_is_a_friend(session, monkeypatch):
    admin = _plex(monkeypatch, home=True, home_error=BadRequest("(400) not home"))
    user_id = _row(session, "plex", "None")

    _delete(user_id)

    admin.removeFriend.assert_called_once()
    assert not _is_kept(user_id)


@pytest.mark.parametrize("email", [None, "", "None"])
@pytest.mark.parametrize("path", ["delete_user", "remove_user_from_server"])
def test_a_plex_row_without_an_email_is_local_only(session, monkeypatch, email, path):
    admin = _plex(monkeypatch, friend_error=AssertionError("no request"))
    user_id = _row(session, "plex", "None", email=email)

    if path == "delete_user":
        _delete(user_id)
    else:
        server_id = MediaServer.query.one().id
        assert service.remove_user_from_server(user_id, server_id, require_remote=True)

    assert not _is_kept(user_id)
    assert admin.mock_calls == []


# ─── the expiry job ──────────────────────────────────────────────────────────


def test_expiry_keeps_a_kavita_guest_and_tries_again(
    session, monkeypatch, kavita_server
):
    monkeypatch.setattr(expiry.time, "sleep", lambda _seconds: None)
    [user_id] = add_expired_users(session, server_type="kavita")
    db.session.get(User, user_id).token = "7"
    db.session.commit()
    kavita_server.down = requests.ConnectionError("refused")

    assert expiry.disable_or_delete_user_if_expired() == []
    assert _is_kept(user_id)
    assert ExpiredUser.query.count() == 0

    kavita_server.down = None
    assert expiry.disable_or_delete_user_if_expired() == [user_id]
    assert not _is_kept(user_id)
    assert ExpiredUser.query.count() == 1
    assert kavita_server.names() == ["boss"]
