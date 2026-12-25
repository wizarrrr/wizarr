"""A delete asks only the companion apps of the person's own server.

Some servers number their accounts from 1, so two people on two servers can
have the same account id.
"""

from unittest.mock import Mock

import pytest

from app.models import Connection, MediaServer, User
from app.services.companions.ombi import OmbiClient
from app.services.media import service

SAME_ID = "3"


@pytest.fixture
def people(session):
    """Two servers, each with an Ombi and one person with the same account id."""
    rows = {}
    for name, server_type in (("quinn", "romm"), ("sam", "cwng")):
        server = MediaServer(
            name=f"{name}-server",
            server_type=server_type,
            url=f"http://{name}.example.com",
            api_key="key",
        )
        session.add(server)
        session.flush()
        session.add(
            Connection(
                connection_type="ombi",
                name=f"{name}-ombi",
                url=f"http://{name}-ombi.example.com",
                api_key="key",
                media_server_id=server.id,
            )
        )
        rows[name] = User(
            token=SAME_ID,
            username=name,
            email=f"{name}@example.com",
            code="SAMEID",
            server_id=server.id,
        )
        session.add(rows[name])
    session.commit()
    return rows


@pytest.fixture
def asked(monkeypatch):
    """The (username, connection name) of each delete that Ombi gets."""
    calls = []

    def _delete(_self, username, connection):
        calls.append((username, connection.name))
        return {"status": "success", "message": "deleted"}

    monkeypatch.setattr(OmbiClient, "delete_user", _delete)
    monkeypatch.setattr(service, "get_client_for_media_server", lambda _s: Mock())
    return calls


def _delete_user(user):
    service.delete_user(user.id, require_remote=True)


def _remove_from_server(user):
    assert service.remove_user_from_server(user.id, user.server_id, require_remote=True)


@pytest.mark.parametrize("name", ["quinn", "sam"])
@pytest.mark.parametrize("delete", [_delete_user, _remove_from_server])
def test_only_the_companion_of_the_persons_server_is_asked(
    session, people, asked, delete, name
):
    user_id = people[name].id
    other_id = people["quinn" if name == "sam" else "sam"].id

    delete(people[name])

    assert asked == [(name, f"{name}-ombi")]
    session.expire_all()
    assert session.get(User, user_id) is None
    assert session.get(User, other_id) is not None
