"""MediaClient.list_users: the fetch, prune and upsert steps all backends share.

A backend gives only hooks. These tests drive the shared method with a small
fake backend, so they hold for every server type.
"""

import logging
from unittest.mock import patch

import pytest
import requests

from app.models import MediaServer, User
from app.services.media import plex  # noqa: F401  # registers the Plex client
from app.services.media.client_base import CLIENTS, MediaClient
from app.services.media.kavita import KavitaClient
from app.services.media.navidrome import NavidromeClient
from app.services.media.romm import RommClient


class FakeClient(MediaClient):
    """A backend with scripted hooks. It records the order of the calls."""

    def __init__(self, server, remote=None):
        self.server_id = server.id
        self.remote = remote if remote is not None else {}
        self.calls = []
        self.fetch_error = None
        self.context_error = None
        self.apply_error = None

    def _fetch_remote_users(self):
        self.calls.append("fetch")
        if self.fetch_error:
            raise self.fetch_error
        return self.remote

    def _user_sync_context(self, remote_users):
        self.calls.append("context")
        if self.context_error:
            raise self.context_error
        return {"seen": len(remote_users)}

    def _new_user_row(self, remote_user):
        self.calls.append(f"new:{remote_user['name']}")
        return User(username=remote_user["name"], email="", code="empty")

    def _apply_remote_user(self, user, remote_user, context):
        if self.apply_error:
            raise self.apply_error
        user.username = remote_user["name"]
        user.notes = f"context saw {context['seen']}"


# The other abstract methods of MediaClient are not part of the user sync.
FakeClient.__abstractmethods__ = frozenset()


class FakeClientByName(FakeClient):
    """Matches on the username, as Navidrome does."""

    _user_key = "username"

    def _new_user_row(self, remote_user):
        return User(token=f"id-{remote_user['name']}", email="", code="empty")


@pytest.fixture
def server(session):
    row = MediaServer(
        name="fake", server_type="jellyfin", url="http://fake.local", api_key="k"
    )
    session.add(row)
    session.commit()
    return row


def _seed(session, server, tokens):
    for token in tokens:
        session.add(
            User(
                token=token,
                username=f"old-{token}",
                email="",
                code="empty",
                server_id=server.id,
            )
        )
    session.commit()


def _tokens(server):
    return {u.token for u in User.query.filter_by(server_id=server.id).all()}


def test_sync_prunes_adds_and_updates(session, server):
    _seed(session, server, ["keep", "gone"])
    client = FakeClient(server, {"keep": {"name": "Keep"}, "new": {"name": "New"}})

    users = client.list_users()

    assert {u.token: u.username for u in users} == {"keep": "Keep", "new": "New"}
    assert all(u.server_id == server.id for u in users)
    assert all(u.notes == "context saw 2" for u in users)
    # A row is made only for the user that had none.
    assert [c for c in client.calls if c.startswith("new:")] == ["new:New"]
    assert client.remote_errors == 0


def test_remote_calls_come_before_the_first_write(session, server):
    _seed(session, server, ["gone"])
    client = FakeClient(server, {"new": {"name": "New"}})

    client.list_users()

    assert client.calls[:2] == ["fetch", "context"]


def test_failed_fetch_keeps_the_stored_users(session, server):
    _seed(session, server, ["a", "b"])
    client = FakeClient(server, {"a": {"name": "A"}})
    client.fetch_error = ValueError("page 2 of the user list is not a list")

    users = client.list_users()

    assert {u.token for u in users} == {"a", "b"}
    assert _tokens(server) == {"a", "b"}
    # The sync throttle reads this, so that it tries again.
    assert client.remote_errors == 1
    assert client.calls == ["fetch"]


@pytest.mark.parametrize(
    ("error", "traceback_logged"),
    [
        (requests.ConnectionError("refused"), False),
        # Plex wraps a failed sign-in in the built-in ConnectionError.
        (ConnectionError("Unable to connect to Plex servers"), False),
        (KeyError("Id"), True),
    ],
)
def test_failed_fetch_logs_a_traceback_only_for_a_bug(
    session, server, caplog, error, traceback_logged
):
    """A request error is already logged by _request; a bug needs the stack."""
    client = FakeClient(server)
    client.fetch_error = error

    with caplog.at_level(logging.WARNING):
        client.list_users()

    (record,) = [r for r in caplog.records if "failed to list users" in r.message]
    assert bool(record.exc_info) is traceback_logged


def test_failed_context_keeps_the_stored_users(session, server):
    _seed(session, server, ["a", "b"])
    client = FakeClient(server, {"a": {"name": "A"}})
    client.context_error = ConnectionError("library list failed")

    users = client.list_users()

    assert {u.token for u in users} == {"a", "b"}
    assert _tokens(server) == {"a", "b"}
    assert client.remote_errors == 1


def test_empty_remote_does_not_prune(session, server):
    _seed(session, server, ["a", "b"])
    client = FakeClient(server, {})

    users = client.list_users()

    assert {u.token for u in users} == {"a", "b"}
    assert _tokens(server) == {"a", "b"}
    assert client.calls == ["fetch"]


def test_error_while_storing_rolls_back_the_whole_sync(session, server):
    _seed(session, server, ["keep", "gone"])
    client = FakeClient(server, {"keep": {"name": "Keep"}, "new": {"name": "New"}})
    client.apply_error = KeyError("Policy")

    users = client.list_users()

    # No delete and no insert of the failed sync is stored.
    assert {u.token: u.username for u in users} == {
        "keep": "old-keep",
        "gone": "old-gone",
    }
    assert _tokens(server) == {"keep", "gone"}
    # Not a successful sync: the throttle must try again.
    assert client.remote_errors == 1


def test_other_servers_are_not_touched(session, server):
    other = MediaServer(
        name="other", server_type="jellyfin", url="http://other.local", api_key="k"
    )
    session.add(other)
    session.commit()
    _seed(session, other, ["same", "only-there"])
    client = FakeClient(server, {"same": {"name": "Same"}})

    client.list_users()

    assert _tokens(server) == {"same"}
    assert _tokens(other) == {"same", "only-there"}
    assert User.query.filter_by(server_id=other.id, token="same").one().username == (
        "old-same"
    )


def test_user_key_selects_the_matching_column(session, server):
    _seed(session, server, ["keep", "gone"])  # usernames old-keep, old-gone
    client = FakeClientByName(
        server, {"old-keep": {"name": "old-keep"}, "new": {"name": "new"}}
    )

    client.list_users()

    rows = User.query.filter_by(server_id=server.id).all()
    assert {u.username for u in rows} == {"old-keep", "new"}
    assert {u.username: u.token for u in rows} == {"old-keep": "keep", "new": "id-new"}


def test_no_server_row_means_no_sync(session, server):
    client = FakeClient(server, {"a": {"name": "A"}})
    client.server_id = None

    assert client.list_users() == []
    assert client.calls == []


# ─── No backend can opt out ─────────────────────────────────────────────────


@pytest.mark.parametrize("server_type", sorted(CLIENTS))
def test_no_registered_client_overrides_the_shared_sync(server_type):
    """A backend gives hooks. It must not bring its own prune loop."""
    client_cls = CLIENTS[server_type]

    assert client_cls.list_users is MediaClient.list_users
    assert client_cls._get_server_users is MediaClient._get_server_users
    assert client_cls._skip_prune_on_empty_remote is (
        MediaClient._skip_prune_on_empty_remote
    )


# ─── Backend hooks: a fetch that is not complete must not prune ─────────────


class _Resp:
    status_code = 200

    def __init__(self, payload, text="[...]"):
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


def _backend(cls, session, server_type, tokens):
    row = MediaServer(
        name=server_type,
        server_type=server_type,
        url=f"http://{server_type}.local",
        api_key="k",
    )
    session.add(row)
    session.commit()
    _seed(session, row, tokens)
    client = cls.__new__(cls)
    client.server_id = row.id
    return client, row


def test_romm_does_not_prune_with_a_truncated_user_list(session):
    """Page 1 is full and page 2 is not a list: the users of page 2 must stay."""
    tokens = [str(i) for i in range(1, 121)]
    client, row = _backend(RommClient, session, "romm", tokens)
    page_one = [{"id": i, "username": f"u{i}"} for i in range(1, 101)]

    def fake_get(_path, params=None, **_kwargs):
        if params["skip"] == 0:
            return _Resp(page_one)
        return _Resp({"detail": "Internal Server Error"})

    client.get = fake_get

    client.list_users()

    assert _tokens(row) == set(tokens)
    assert client.remote_errors == 1


def test_romm_reads_all_pages(session):
    client, row = _backend(RommClient, session, "romm", ["1", "150", "gone"])
    users = [{"id": i, "username": f"u{i}"} for i in range(1, 151)]

    def fake_get(_path, params=None, **_kwargs):
        return _Resp(users[params["skip"] : params["skip"] + params["take"]])

    client.get = fake_get

    client.list_users()

    assert _tokens(row) == {str(i) for i in range(1, 151)}


def test_kavita_empty_body_is_a_failed_fetch(session):
    """Kavita sends an empty body when its token is expired."""
    client, row = _backend(KavitaClient, session, "kavita", ["1", "2"])
    client.get = lambda *_a, **_kw: _Resp(None, text="")

    users = client.list_users()

    assert {u.token for u in users} == {"1", "2"}
    assert _tokens(row) == {"1", "2"}
    # Not a successful sync: the throttle must try again.
    assert client.remote_errors == 1


def test_navidrome_matches_on_the_username(session):
    client, row = _backend(NavidromeClient, session, "navidrome", ["keep", "gone"])
    # _seed stores the username "old-<token>".
    remote = {
        "users": {
            "user": [
                {"username": "old-keep", "email": "keep@example.com"},
                {"username": "new", "adminRole": True},
            ]
        }
    }

    with patch.object(NavidromeClient, "_subsonic_request", return_value=remote):
        client.list_users()

    rows = {u.username: u for u in User.query.filter_by(server_id=row.id).all()}
    assert set(rows) == {"old-keep", "new"}
    assert rows["old-keep"].token == "keep"  # the stored row is kept
    assert rows["old-keep"].email == "keep@example.com"
    assert rows["new"].token == "new"  # a new row uses the username as token
    assert rows["new"].is_admin is True
