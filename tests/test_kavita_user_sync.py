"""Kavita user sync reads the Download role.

``GET /api/Users`` of Kavita returns the role names of each user in
``roles``. Kavita lets a user download with the ``Download`` role or the
``Admin`` role. The sync ignored the roles and stored "downloads allowed" for
every user, also for a user whose invite gave no ``Download`` role (#1537).

All HTTP calls go to fakes. No test uses the network.
"""

import datetime

from app.models import MediaServer, User
from app.services.media.kavita import KavitaClient


class _Resp:
    status_code = 200
    text = "[...]"

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


def _client(session, remote):
    server = MediaServer(
        name="Kavita", server_type="kavita", url="http://kavita.local", api_key="k"
    )
    session.add(server)
    session.commit()
    client = KavitaClient.__new__(KavitaClient)
    client.server_id = server.id
    client.url = server.url
    client.token = server.api_key
    client.get = lambda *_a, **_kw: _Resp(remote)
    return client


def _downloads(client):
    return {
        u.username: u.allow_downloads
        for u in User.query.filter_by(server_id=client.server_id)
    }


def test_sync_reads_the_download_role(session):
    client = _client(
        session,
        [
            {"id": 1, "username": "reader", "roles": ["Login", "Bookmark"]},
            {
                "id": 2,
                "username": "offline",
                "roles": ["Login", "Bookmark", "Download"],
            },
            # Kavita's download policy accepts the Admin role too.
            {"id": 3, "username": "boss", "roles": ["Admin"]},
            {"id": 4, "username": "no-roles", "roles": []},
        ],
    )

    client.list_users()

    assert client.remote_errors == 0
    assert _downloads(client) == {
        "reader": False,
        "offline": True,
        "boss": True,
        "no-roles": False,
    }


def test_sync_follows_a_role_change_in_kavita(session):
    client = _client(
        session,
        [
            {"id": 1, "username": "lost", "roles": ["Login"]},
            {"id": 2, "username": "gained", "roles": ["Login", "Download"]},
        ],
    )
    for token, username, allowed in (("1", "lost", True), ("2", "gained", False)):
        session.add(
            User(
                token=token,
                username=username,
                email=f"{username}@example.com",
                code="empty",
                server_id=client.server_id,
                allow_downloads=allowed,
            )
        )
    session.commit()

    client.list_users()

    assert _downloads(client) == {"lost": False, "gained": True}


def test_sync_keeps_the_stored_value_when_the_payload_has_no_roles(session):
    client = _client(
        session,
        [{"id": 1, "username": "old"}, {"id": 2, "username": "null", "roles": None}],
    )
    session.add(
        User(
            token="1",
            username="old",
            email="old@example.com",
            code="empty",
            server_id=client.server_id,
            allow_downloads=True,
        )
    )
    session.commit()

    client.list_users()

    downloads = _downloads(client)
    assert downloads["old"] is True
    assert not downloads["null"]


def test_sync_keeps_the_wizarr_only_fields(session):
    client = _client(
        session,
        [{"id": 1, "username": "sam-in-kavita", "roles": ["Login", "Bookmark"]}],
    )
    expires = datetime.datetime(2027, 3, 1, 12, 0, tzinfo=datetime.UTC)
    session.add(
        User(
            token="1",
            username="sam",
            email="sam@example.com",
            code="INVITE1",
            server_id=client.server_id,
            expires=expires,
            notes="Pays in March",
            allow_downloads=True,
        )
    )
    session.commit()

    client.list_users()

    session.expire_all()
    user = User.query.filter_by(server_id=client.server_id).one()
    assert user.allow_downloads is False
    # SQLite returns the stored time without a time zone.
    assert user.expires == expires.replace(tzinfo=None)
    assert user.notes == "Pays in March"
    assert user.code == "INVITE1"
    assert user.username == "sam"
    assert user.email == "sam@example.com"
