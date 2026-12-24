"""An identity goes with its last account (#1480).

Only the unlink route removed empty identities. The delete paths left the row
in the database, where nothing showed it.
"""

from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from app.extensions import db
from app.models import ActivitySession, Identity, MediaServer, User
from app.services.media import service


@pytest.fixture
def linked(session, monkeypatch):
    """Two accounts of one person, on two servers. Returns the ids."""
    monkeypatch.setattr(service, "get_client_for_media_server", lambda _s: Mock())
    identity = Identity(primary_username="sam", nickname="Sammy")
    servers = [
        MediaServer(name=name, server_type="jellyfin", url=f"http://{name}")
        for name in ("one", "two")
    ]
    session.add_all([identity, *servers])
    session.flush()
    users = [
        User(
            token=f"remote-{server.name}",
            username="sam",
            email="sam@example.com",
            code="CODE",
            server_id=server.id,
            identity=identity,
        )
        for server in servers
    ]
    session.add_all(users)
    session.commit()
    return identity.id, [(user.id, user.server_id) for user in users]


def _delete_user(_client, user_id, _server_id):
    service.delete_user(user_id)


def _delete_user_without_commit(_client, user_id, _server_id):
    service.delete_user(user_id, commit=False)
    db.session.commit()


def _remove_from_server(_client, user_id, server_id):
    assert service.remove_user_from_server(user_id, server_id)


def _delete_modal(client, user_id, _server_id):
    response = client.post(
        "/users/process-deletion", data={"server_accounts": [user_id]}
    )
    assert response.status_code == 200


def _unlink(client, user_id, _server_id):
    assert client.post("/users/unlink", data={"uids": [user_id]}).status_code == 200


@pytest.mark.parametrize(
    "remove",
    [
        _delete_user,
        _delete_user_without_commit,
        _remove_from_server,
        _delete_modal,
        _unlink,
    ],
)
def test_identity_goes_with_its_last_account(admin_client, linked, remove):
    identity_id, [first, last] = linked

    remove(admin_client, *first)
    db.session.expire_all()
    identity = db.session.get(Identity, identity_id)
    assert identity.nickname == "Sammy"
    assert [user.id for user in identity.accounts] == [last[0]]

    remove(admin_client, *last)
    db.session.expire_all()
    assert db.session.get(Identity, identity_id) is None


def test_activity_of_the_identity_stays(session, linked):
    identity_id, accounts = linked
    # A session that has the identity but no account, so that the delete of
    # the account does not delete it too.
    activity = ActivitySession(
        session_id="s1",
        server_id=accounts[0][1],
        user_name="sam",
        media_title="Film",
        started_at=datetime.now(UTC),
        wizarr_identity_id=identity_id,
    )
    session.add(activity)
    session.commit()
    activity_id = activity.id

    for user_id, _server_id in accounts:
        service.delete_user(user_id)

    db.session.expire_all()
    assert db.session.get(Identity, identity_id) is None
    assert db.session.get(ActivitySession, activity_id).wizarr_identity_id is None


def test_other_empty_identities_stay(session, linked):
    _identity_id, [first, last] = linked
    other = Identity(primary_username="someone-else")
    session.add(other)
    session.commit()
    other_id = other.id

    service.delete_user(first[0])
    service.delete_user(last[0])

    assert db.session.get(Identity, other_id) is not None
