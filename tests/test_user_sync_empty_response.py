"""An empty remote user list must not delete every local user.

list_users() runs automatically when the Users page loads (admin/users.html has a
hidden hx-get with hx-trigger="load"). It guards against the request raising, but
a successful response that yields no users was treated as "the admin unshared
everyone" and pruned every local row.
"""

from contextlib import contextmanager
from unittest.mock import Mock, PropertyMock, patch

import pytest

from app.extensions import db
from app.models import MediaServer, User
from app.services.media.client_base import CLIENTS, MediaClient
from app.services.media.jellyfin import JellyfinClient
from app.services.media.navidrome import NavidromeClient
from app.services.media.plex import PlexClient


def _make_server(session, server_type):
    server = MediaServer(
        name=server_type,
        server_type=server_type,
        url="http://media.local",
        api_key="token",
    )
    session.add(server)
    session.commit()
    return server


def _seed(session, server, names):
    for name in names:
        session.add(
            User(
                token=name,
                username=name,
                email=f"{name}@example.com",
                code="empty",
                server_id=server.id,
            )
        )
    session.commit()


def _client(cls, server):
    """Build a client without running __init__ (no network/credentials)."""
    client = cls.__new__(cls)
    client.server_id = server.id
    return client


def _usernames(server):
    return {u.username for u in User.query.filter_by(server_id=server.id).all()}


@contextmanager
def _plex_remote(remote):
    """Patch the Plex API. The server is shared with ``remote`` (email -> user)."""
    # spec'd deliberately: a bare Mock auto-creates any attribute, which hides
    # typos like self.server.name (PlexServer exposes friendlyName, not name)
    fake_server = Mock(spec=["machineIdentifier", "friendlyName"])
    fake_server.machineIdentifier = "mid"
    with (
        patch.object(PlexClient, "admin", new_callable=PropertyMock) as admin,
        patch.object(
            PlexClient, "server", new_callable=PropertyMock, return_value=fake_server
        ),
        patch.object(PlexClient, "_filter_users_for_server", return_value=remote),
        patch.object(PlexClient, "_sync_user_permissions", return_value=None),
    ):
        admin.return_value.users.return_value = list(remote.values())
        admin.return_value.pendingInvites.return_value = []
        yield


def test_genuine_removal_still_prunes(session):
    """A non-empty remote set must still drop users that are no longer shared."""
    server = _make_server(session, "plex")
    _seed(session, server, ["keep", "gone"])
    # The sync does not prune a Plex row of the last 10 minutes.
    session.execute(db.text("UPDATE user SET created_at = '2026-01-01 00:00:00'"))
    session.commit()

    with _plex_remote({"keep@example.com": Mock(title="keep")}):
        _client(PlexClient, server).list_users()

    assert _usernames(server) == {"keep"}


# ─── The same bug was latent in every other backend ─────────────────────────
#
# Each backend built a dict of remote users, then pruned every local user whose
# key was absent from it. A successful-but-empty fetch made that dict empty and
# deleted everyone. The shared MediaClient.list_users now runs the guard
# (_skip_prune_on_empty_remote) for all of them; these tests drive each real
# backend's fetch hook with an empty remote set and assert the local rows survive.


class _EmptyResp:
    """A successful HTTP response whose body is an empty user list."""

    status_code = 200
    text = "[]"

    def json(self):
        return []

    def raise_for_status(self):
        return None


@contextmanager
def _empty_http(client):
    """The server answers every GET with an empty user list."""
    client.get = lambda *args, **kwargs: _EmptyResp()
    yield


class _EmptyCwngResp:
    """A successful CWNG user list with no reader accounts."""

    status_code = 200
    text = '{"items": []}'

    def json(self):
        return {"items": []}

    def raise_for_status(self):
        return None


@contextmanager
def _empty_cwng(client):
    client.get = lambda *args, **kwargs: _EmptyCwngResp()
    yield


@contextmanager
def _empty_navidrome(client):
    """Navidrome lists users over its native API, after a login."""
    with (
        patch.object(NavidromeClient, "_native_login", return_value="jwt"),
        patch.object(NavidromeClient, "_native_users", return_value=[]),
    ):
        yield


@contextmanager
def _empty_plex(client):
    with _plex_remote({}):
        yield


# One entry for each registered server type: how to make its user fetch succeed
# with no users. The registry test below fails when a backend is registered
# without an entry, so a new backend cannot skip this file by omission.
EMPTY_REMOTE = {
    "plex": _empty_plex,
    "jellyfin": _empty_http,
    "emby": _empty_http,
    "audiobookshelf": _empty_http,
    "komga": _empty_http,
    "kavita": _empty_http,
    "romm": _empty_http,
    "drop": _empty_http,
    "navidrome": _empty_navidrome,
    "cwng": _empty_cwng,
}


def test_every_registered_client_has_an_empty_remote_case():
    assert set(EMPTY_REMOTE) == set(CLIENTS)


@pytest.mark.parametrize("server_type", sorted(EMPTY_REMOTE))
def test_empty_remote_preserves_local_users(session, monkeypatch, server_type):
    """A successful but empty user fetch must not wipe the local rows."""
    server = _make_server(session, server_type)
    _seed(session, server, ["alice", "bob"])
    client = _client(CLIENTS[server_type], server)

    # Record what the guard decides. The rows also survive when the stubbed
    # fetch fails before the guard, and then this test would prove nothing.
    decisions = []
    real_guard = MediaClient._skip_prune_on_empty_remote

    def recording_guard(self, remote_is_empty, known_users):
        decision = real_guard(self, remote_is_empty, known_users)
        decisions.append(decision)
        return decision

    monkeypatch.setattr(MediaClient, "_skip_prune_on_empty_remote", recording_guard)

    with EMPTY_REMOTE[server_type](client):
        client.list_users()

    assert decisions == [True]
    assert _usernames(server) == {"alice", "bob"}


def test_skip_prune_helper_decision(session):
    """The guard skips only when the remote set is empty AND local users exist."""
    server = _make_server(session, "jellyfin")
    client = _client(JellyfinClient, server)
    present = [Mock()]

    assert client._skip_prune_on_empty_remote(True, present) is True
    assert client._skip_prune_on_empty_remote(False, present) is False
    assert client._skip_prune_on_empty_remote(True, []) is False
