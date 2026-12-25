"""Enable and disable count only when the media server confirms the state.

An identity proxy (for example Authelia or Authentik) can be in front of the
media server. It answers a request with its sign-in page: HTML with status 200,
direct or after a redirect. Before, Audiobookshelf and RomM accounts counted as
disabled then, and the guest still had access.

============== ============================ ==================================
Client         Request                      What confirms the state
============== ============================ ==================================
audiobookshelf PATCH /api/users/{id}        ``user`` in the answer: its ``id``
                                            and ``isActive``
romm           PUT /api/users/{id}          the answer: ``id`` and ``enabled``
jellyfin, emby GET /Users/{id}, then POST   the GET must give the account as
               /Users/{id}/Policy           JSON. The POST has no answer body
                                            (204)
komga          PATCH /api/v2/users/{id},    the account in the list has no
               then GET /api/v2/users       library. More tests are in
                                            test_komga_account_state.py
============== ============================ ==================================
"""

import json
from contextlib import ExitStack

import pytest

from app.extensions import db
from app.models import ExpiredUser, MediaServer, User
from app.services import expiry
from app.services.media import service
from tests.expiry_helpers import add_expired_users
from tests.local_server import local_server

SIGN_IN_PAGE = "<!doctype html><title>Sign in</title><form></form>"
HTML = {"Content-Type": "text/html"}
JSON = {"Content-Type": "application/json"}

CONFIRMED_BY_THE_ANSWER = ["audiobookshelf", "romm"]


def _account(server_type, *, enabled, remote_id="remote-0"):
    """What the server answers to a change of the account."""
    if server_type == "audiobookshelf":
        return {"success": True, "user": {"id": remote_id, "isActive": enabled}}
    return {"id": remote_id, "username": "sam", "enabled": enabled}


@pytest.fixture
def server(session, monkeypatch):
    """Start a server of a type with an answer; give the id of its guest."""
    monkeypatch.setattr(expiry.time, "sleep", lambda _seconds: None)
    with ExitStack() as servers:

        def _server(server_type, answer):
            [user_id] = add_expired_users(
                session, action="disable", server_type=server_type
            )
            url = servers.enter_context(local_server(answer))
            MediaServer.query.one().url = url
            db.session.commit()
            return user_id

        yield _server


def _always(body):
    return lambda *_request: (200, JSON, json.dumps(body))


def _sign_in_page(_method, _path, _headers, _body):
    return 200, HTML, SIGN_IN_PAGE


def _redirect_to_sign_in(_method, path, _headers, _body):
    if path.startswith("/login"):
        return 200, HTML, SIGN_IN_PAGE
    return 302, {"Location": "/login"}, ""


def _is_disabled(user_id):
    db.session.expire_all()
    return db.session.get(User, user_id).is_disabled


def _assert_no_success(user_id):
    """Not for the admin, and not for the expiry job."""
    assert service.disable_user(user_id) is False
    assert expiry.disable_or_delete_user_if_expired() == []
    assert _is_disabled(user_id) is False
    assert ExpiredUser.query.count() == 0

    db.session.get(User, user_id).is_disabled = True
    db.session.commit()
    assert service.enable_user(user_id) is False
    assert _is_disabled(user_id) is True


@pytest.mark.parametrize("answer", [_sign_in_page, _redirect_to_sign_in])
@pytest.mark.parametrize(
    "server_type", [*CONFIRMED_BY_THE_ANSWER, "jellyfin", "emby", "komga"]
)
def test_a_sign_in_page_is_not_a_success(server, server_type, answer):
    _assert_no_success(server(server_type, answer))


@pytest.mark.parametrize("server_type", CONFIRMED_BY_THE_ANSWER)
@pytest.mark.parametrize(
    "body", [{}, [], None, "ok", {"user": None}, {"success": True}, {"enabled": None}]
)
def test_json_that_is_not_the_account_is_not_a_success(server, server_type, body):
    _assert_no_success(server(server_type, _always(body)))


@pytest.mark.parametrize("server_type", CONFIRMED_BY_THE_ANSWER)
def test_another_account_is_not_a_success(server, server_type):
    body = _account(server_type, enabled=False, remote_id="remote-1")
    user_id = server(server_type, _always(body))

    assert service.disable_user(user_id) is False
    assert _is_disabled(user_id) is False


@pytest.mark.parametrize("server_type", CONFIRMED_BY_THE_ANSWER)
def test_the_answer_must_have_the_state_that_was_asked_for(server, server_type):
    """RomM ignores a disable of the account that Wizarr signs in with."""
    user_id = server(server_type, _always(_account(server_type, enabled=True)))

    assert service.disable_user(user_id) is False
    assert expiry.disable_or_delete_user_if_expired() == []
    assert _is_disabled(user_id) is False
    assert service.enable_user(user_id) is True


@pytest.mark.parametrize("server_type", CONFIRMED_BY_THE_ANSWER)
def test_the_account_in_the_new_state_is_a_success(server, server_type):
    user_id = server(server_type, _always(_account(server_type, enabled=False)))

    assert expiry.disable_or_delete_user_if_expired() == [user_id]

    assert _is_disabled(user_id) is True
    assert ExpiredUser.query.count() == 1
    assert service.enable_user(user_id) is False
    assert _is_disabled(user_id) is True


def test_audiobookshelf_keeps_its_request(server):
    seen = []

    def answer(method, path, _headers, body):
        seen.append((method, path, json.loads(body)))
        enabled = seen[-1][2]["isActive"]
        return 200, JSON, json.dumps(_account("audiobookshelf", enabled=enabled))

    user_id = server("audiobookshelf", answer)

    assert service.disable_user(user_id) is True
    assert service.enable_user(user_id) is True

    path = "/api/users/remote-0"
    assert seen == [
        ("PATCH", path, {"isActive": False}),
        ("PATCH", path, {"isActive": True}),
    ]
