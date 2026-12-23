"""MediaClient.list_users: the fetch, prune and upsert steps all backends share.

A backend gives only hooks. These tests drive the shared method with a small
fake backend, so they hold for every server type.
"""

import datetime
import logging
from unittest.mock import patch

import pytest
import requests

from app.extensions import db
from app.models import MediaServer, User
from app.services.media import plex  # noqa: F401  # registers the Plex client
from app.services.media.client_base import CLIENTS, MediaClient
from app.services.media.kavita import KavitaClient
from app.services.media.navidrome import NavidromeClient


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
        self.writes_before_context = bool(db.session.new or db.session.deleted)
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

    # The context hook may make a remote call, so no row may be added or
    # deleted yet: SQLite would hold its write lock during that call.
    assert client.calls[:2] == ["fetch", "context"]
    assert client.writes_before_context is False
    assert _tokens(server) == {"new"}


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


def test_row_stored_during_the_fetch_is_not_pruned(session, server):
    """A join stored the row after the server gave its list (without it)."""
    _seed(session, server, ["keep", "gone"])
    client = FakeClient(server, {"keep": {"name": "Keep"}})
    fetch = client._fetch_remote_users

    def fetch_then_join():
        remote = fetch()
        _seed(session, server, ["joined"])
        return remote

    client._fetch_remote_users = fetch_then_join

    users = client.list_users()

    assert {u.token for u in users} == {"keep", "joined"}
    # The row of the join is not on the fetched list, so it is not updated.
    assert {u.token: u.username for u in users}["joined"] == "old-joined"

    # The next sync knew the row before its fetch, so it prunes the row.
    client._fetch_remote_users = fetch
    assert {u.token for u in client.list_users()} == {"keep"}


def test_row_with_the_id_of_a_deleted_row_is_not_pruned(session, server):
    """SQLite gives the id of the deleted newest row to the next new row."""
    _seed(session, server, ["keep", "last"])
    old_id = User.query.filter_by(token="last").one().id
    client = FakeClient(server, {"keep": {"name": "Keep"}})
    fetch = client._fetch_remote_users

    def fetch_then_delete_and_join():
        remote = fetch()
        User.query.filter_by(token="last").delete()
        session.commit()
        _seed(session, server, ["joined"])
        return remote

    client._fetch_remote_users = fetch_then_delete_and_join

    users = client.list_users()

    assert {u.token: u.id for u in users} == {
        "keep": old_id - 1,
        "joined": old_id,  # the id that the sync read before the fetch
    }


class KeepClient(FakeClient):
    """A backend that keeps rows the server does not list."""

    keep: tuple = ()
    keep_error = None

    def _keys_not_to_prune(self, keys):
        self.calls.append(f"keep:{','.join(sorted(keys))}")
        if self.keep_error:
            raise self.keep_error
        return set(self.keep) & keys


KeepClient.__abstractmethods__ = frozenset()


def test_backend_can_keep_a_row_that_the_server_does_not_list(session, server):
    _seed(session, server, ["a", "kept", "gone"])
    client = KeepClient(server, {"a": {"name": "A"}})
    client.keep = ("kept",)

    client.list_users()

    assert _tokens(server) == {"a", "kept"}
    # After the remote calls and before the first write, one time.
    assert client.calls == ["fetch", "context", "keep:gone,kept"]

    # No row to prune: the backend is not asked.
    client.calls.clear()
    client.keep = ()
    client.remote["kept"] = {"name": "Kept"}
    client.list_users()
    assert client.calls == ["fetch", "context"]


def test_failed_keep_check_prunes_nothing_and_is_no_remote_error(session, server):
    _seed(session, server, ["a", "gone"])
    client = KeepClient(server, {"a": {"name": "A"}, "new": {"name": "New"}})
    client.keep_error = ConnectionError("the invite list failed")

    users = client.list_users()

    # The rest of the sync ran. The fetch was good, so the throttle applies.
    assert {u.token: u.username for u in users} == {
        "a": "A",
        "gone": "old-gone",
        "new": "New",
    }
    assert client.remote_errors == 0


def test_backend_with_a_minimum_age_does_not_prune_a_new_row(session, server):
    _seed(session, server, ["a", "new", "old", "no-time"])
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    ages = {"new": 9, "old": 11}
    for token, minutes in ages.items():
        User.query.filter_by(token=token).update(
            {"created_at": now - datetime.timedelta(minutes=minutes)}
        )
    User.query.filter_by(token="no-time").update({"created_at": None})
    session.commit()
    client = KeepClient(server, {"a": {"name": "A"}})
    client._prune_min_age = datetime.timedelta(minutes=10)

    client.list_users()

    assert _tokens(server) == {"a", "new"}
    # The backend is asked only about the rows that are old enough.
    assert client.calls[-1] == "keep:no-time,old"

    # A new row alone: no row to prune, so no call.
    client.calls.clear()
    client.list_users()
    assert client.calls == ["fetch", "context"]


class _Clock:
    """The clock of client_base. ``forward`` moves it."""

    UTC = datetime.UTC
    timedelta = datetime.timedelta

    def __init__(self):
        self.offset = datetime.timedelta()
        clock = self

        class Now(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.datetime.now(tz) + clock.offset

        self.datetime = Now

    def forward(self, **kwargs):
        self.offset += datetime.timedelta(**kwargs)


@pytest.fixture
def clock(monkeypatch):
    from app.services.media import client_base

    clock = _Clock()
    monkeypatch.setattr(client_base, "datetime", clock)
    return clock


def _set_age(token, **age):
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    User.query.filter_by(token=token).update(
        {"created_at": now - datetime.timedelta(**age)}
    )


def test_row_that_gets_old_during_the_keep_check_is_not_pruned(session, server, clock):
    """The sync decides one time which rows are old enough to prune.

    The row is 9:59 old before the check, so the backend is not asked about
    it. Seconds later it is 10:01 old. It must not go without that check.
    """
    _seed(session, server, ["a", "edge", "old"])
    _set_age("edge", minutes=9, seconds=59)
    _set_age("old", minutes=11)
    session.commit()
    client = KeepClient(server, {"a": {"name": "A"}})
    client._prune_min_age = datetime.timedelta(minutes=10)
    keep_check = client._keys_not_to_prune

    def slow_keep_check(keys):
        clock.forward(seconds=5)
        return keep_check(keys)

    client._keys_not_to_prune = slow_keep_check

    client.list_users()

    assert client.calls[-1] == "keep:old"
    assert _tokens(server) == {"a", "edge"}

    # The next sync asks the backend about the row.
    client.list_users()
    assert client.calls[-1] == "keep:edge"
    assert _tokens(server) == {"a"}


def test_row_that_a_join_takes_during_the_keep_check_is_not_pruned(session, server):
    """The join gives the row a new creation time: it is a new row now."""
    _seed(session, server, ["a", "t1"])
    _set_age("t1", minutes=11)
    session.commit()
    server_id = server.id
    row_id = User.query.filter_by(token="t1").one().id
    client = KeepClient(server, {"a": {"name": "A"}})

    def join_during_the_check(keys):
        client.store_joined_user(
            {
                "token": "t1",
                "username": "guest",
                "email": "g@example.com",
                "code": "CODE1",
                "server_id": server_id,
            }
        )
        session.commit()
        return set()

    client._keys_not_to_prune = join_during_the_check

    users = client.list_users()

    assert {u.token: (u.id, u.code) for u in users}["t1"] == (row_id, "CODE1")


def test_new_row_with_the_key_of_an_old_row_is_not_pruned(session, server):
    _seed(session, server, ["a", "dup", "dup"])
    old_row, new_row = User.query.filter_by(token="dup").order_by(User.id).all()
    old_id, new_id = old_row.id, new_row.id
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    old_row.created_at = now - datetime.timedelta(minutes=11)
    new_row.created_at = now - datetime.timedelta(minutes=1)
    session.commit()
    client = KeepClient(server, {"a": {"name": "A"}})
    client._prune_min_age = datetime.timedelta(minutes=10)

    client.list_users()

    assert client.calls[-1] == "keep:dup"
    assert User.query.filter_by(token="dup").one().id == new_id
    assert old_id != new_id


def test_join_enables_a_disabled_row_that_it_takes(session, server):
    """The expiry job skips a disabled row, so the guest would never expire."""
    _seed(session, server, ["t1"])
    old = datetime.datetime(2020, 1, 1)  # noqa: DTZ001
    User.query.filter_by(token="t1").update({"is_disabled": True, "created_at": old})
    session.commit()
    row_id = User.query.filter_by(token="t1").one().id

    row = FakeClient(server).store_joined_user(
        {
            "token": "t1",
            "username": "guest",
            "email": "g@example.com",
            "code": "CODE1",
            "expires": datetime.datetime(2030, 1, 1),  # noqa: DTZ001
            "server_id": server.id,
        }
    )
    session.commit()

    assert (row.id, row.code, row.is_disabled) == (row_id, "CODE1", False)
    # The account is new, as the row of a join without a sync before it.
    assert row.created_at.year >= 2026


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
    # The sync and the join must use the same lock and the same row lookup.
    assert client_cls.store_joined_user is MediaClient.store_joined_user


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


def test_kavita_empty_body_is_a_failed_fetch(session):
    """Kavita sends an empty body when its token is expired."""
    client, row = _backend(KavitaClient, session, "kavita", ["1", "2"])
    client.get = lambda *_a, **_kw: _Resp(None, text="")

    users = client.list_users()

    assert {u.token for u in users} == {"1", "2"}
    assert _tokens(row) == {"1", "2"}
    # Not a successful sync: the throttle must try again.
    assert client.remote_errors == 1


def test_navidrome_matches_on_the_native_id(session):
    client, row = _backend(NavidromeClient, session, "navidrome", ["keep", "gone"])
    # _seed stores the username "old-<token>". Navidrome renamed the first user.
    remote = [
        {"id": "keep", "userName": "renamed", "email": "keep@example.com"},
        {"id": "2", "userName": "new", "isAdmin": True},
    ]

    with (
        patch.object(NavidromeClient, "_native_login", return_value="jwt"),
        patch.object(NavidromeClient, "_native_users", return_value=remote),
    ):
        client.list_users()

    rows = {u.username: u for u in User.query.filter_by(server_id=row.id).all()}
    assert set(rows) == {"renamed", "new"}
    assert rows["renamed"].token == "keep"  # the stored row is kept
    assert rows["renamed"].email == "keep@example.com"
    assert rows["new"].token == "2"  # a new row has the native id as token
    assert rows["new"].is_admin is True
