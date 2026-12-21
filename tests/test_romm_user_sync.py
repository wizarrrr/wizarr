"""RomM user sync: one request, and a paging loop that always ends.

``GET /api/users`` of RomM returns all users as one list and has no paging
parameters. Wizarr sent ``skip`` and ``take`` and asked for the next page
while a page had 100 items. A server with 100 or more users returned all of
them each time, so the loop did not end and the worker hung.

All HTTP calls go to fakes. No test uses the network.
"""

import pytest

from app.models import MediaServer, User
from app.services.media import romm
from app.services.media.romm import RommClient

# A fake stops the sync after this many requests, so that a loop that does
# not end fails the test and does not hang it.
MAX_REQUESTS = 20


class _Resp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _remote(count, first=1):
    return [{"id": i, "username": f"u{i}"} for i in range(first, first + count)]


def _client(session, fake_get, stored=()):
    """Return a RomM client that sends its GET requests to ``fake_get``."""
    server = MediaServer(
        name="RomM", server_type="romm", url="http://romm.local", api_key="token"
    )
    session.add(server)
    session.commit()
    for token in stored:
        session.add(
            User(
                token=token,
                username=f"stored-{token}",
                email=f"{token}@example.com",
                code="empty",
                server_id=server.id,
            )
        )
    session.commit()

    client = RommClient.__new__(RommClient)
    client.server_id = server.id
    client.url = server.url
    client.token = server.api_key
    client.requests = []

    def get(path, params=None, **_kw):
        client.requests.append(dict(params or {}))
        assert len(client.requests) <= MAX_REQUESTS, "the user sync does not end"
        return _Resp(fake_get(dict(params or {})))

    client.get = get
    return client


def _tokens(client):
    return {u.token for u in User.query.filter_by(server_id=client.server_id)}


def _paged(users):
    """Answer like the paged RomM endpoints (``LimitOffsetPage``)."""

    def fake_get(params):
        limit, offset = int(params.get("limit", 50)), int(params.get("offset", 0))
        return {
            "items": users[offset : offset + limit],
            "total": len(users),
            "limit": limit,
            "offset": offset,
        }

    return fake_get


def test_server_without_paging_syncs_150_users_with_one_request(session):
    """The real RomM: all users in each response, paging parameters ignored."""
    remote = _remote(150)
    client = _client(session, lambda _params: remote, stored=["1", "999"])

    users = client.list_users()

    assert client.requests == [{}]
    assert client.remote_errors == 0
    assert len(users) == 150
    # The list is complete, so the user that RomM no longer has is removed.
    assert _tokens(client) == {str(i) for i in range(1, 151)}


def test_paged_server_syncs_all_pages(session):
    client = _client(session, _paged(_remote(150)), stored=["1", "999"])

    client.list_users()

    assert client.remote_errors == 0
    assert _tokens(client) == {str(i) for i in range(1, 151)}
    assert client.requests == [
        {},
        {"offset": 50, "limit": 100},
    ]


def test_repeated_page_raises_and_prunes_nothing(session):
    """A paged answer that ignores the offset must not become a short list."""
    remote = _remote(150)

    def fake_get(_params):
        return {"items": remote[:50], "total": 150, "limit": 50, "offset": 0}

    client = _client(session, fake_get, stored=["1", "120", "999"])

    with pytest.raises(ValueError, match="repeated"):
        client._fetch_remote_users()
    assert len(client.requests) == 2

    client.list_users()

    assert client.remote_errors == 1
    assert _tokens(client) == {"1", "120", "999"}


def test_page_with_more_items_than_asked_raises_and_prunes_nothing(session):
    remote = _remote(400)

    def fake_get(params):
        if not params:
            return {"items": remote[:50], "total": 400, "limit": 50, "offset": 0}
        # 150 new users for a request that asked for 100.
        return {"items": remote[50:200], "total": 400, "limit": 100, "offset": 50}

    client = _client(session, fake_get, stored=["1", "999"])

    with pytest.raises(ValueError, match="more"):
        client._fetch_remote_users()

    client.list_users()

    assert client.remote_errors == 1
    assert _tokens(client) == {"1", "999"}


def test_page_cap_raises_and_prunes_nothing(session, monkeypatch):
    monkeypatch.setattr(romm, "USER_PAGE_CAP", 3)
    client = _client(session, _paged(_remote(1000)), stored=["1", "999"])

    with pytest.raises(ValueError, match="pages"):
        client._fetch_remote_users()
    assert len(client.requests) == 3

    client.list_users()

    assert client.remote_errors == 1
    assert _tokens(client) == {"1", "999"}


def test_paging_that_ends_before_the_total_raises_and_prunes_nothing(session):
    remote = _remote(60)

    def fake_get(params):
        offset = int(params.get("offset", 0))
        return {"items": remote[offset : offset + 50], "total": 150}

    client = _client(session, fake_get, stored=["1", "999"])

    with pytest.raises(ValueError, match="150"):
        client._fetch_remote_users()

    client.list_users()

    assert client.remote_errors == 1
    assert _tokens(client) == {"1", "999"}


def test_wrapped_list_without_total_raises_and_prunes_nothing(session):
    """Without a total, Wizarr cannot know that the list is complete."""
    client = _client(
        session, lambda _params: {"items": _remote(100)}, stored=["1", "999"]
    )

    client.list_users()

    assert client.remote_errors == 1
    assert len(client.requests) == 1
    assert _tokens(client) == {"1", "999"}
