"""The API keeps a user when the media server did not do the work.

``DELETE /api/users/<id>`` answered "deleted" when the server refused, and
``POST /api/users/<id>/disable`` deleted the user when the disable failed for
any reason, also when the server was only offline. Now both answer 502 and
keep the user. Only a server type that has no disable at all still falls back
to a delete, from the same list as the expiry job.
"""

from unittest.mock import Mock

import pytest
import requests
from sqlalchemy.exc import OperationalError

from app.blueprints.api import api_routes
from app.extensions import db
from app.models import MediaServer, User
from app.services.expiry import get_server_disable_capabilities
from app.services.media import service
from tests.test_api_restx import _add_api_key

# Not "api_key" in the name: CodeQL reads its hash as a password hash.
RAW_KEY = "wizarr-test-key"
HEADERS = {"X-API-Key": RAW_KEY}

CAN_DISABLE = sorted(t for t, can in get_server_disable_capabilities().items() if can)
CANNOT_DISABLE = sorted(
    t for t, can in get_server_disable_capabilities().items() if not can
)


@pytest.fixture
def key(session, admin_user):
    _add_api_key(session, admin_user, RAW_KEY)


def _user(session, server_type="jellyfin"):
    server = MediaServer(
        name="Media", server_type=server_type, url="http://x.local", api_key="k"
    )
    session.add(server)
    session.flush()
    user = User(
        token="remote-1",
        username="sam",
        email="sam@example.com",
        code="CODE",
        server_id=server.id,
    )
    session.add(user)
    session.commit()
    return user.id


@pytest.fixture
def remote(monkeypatch):
    client = Mock()
    client.delete_user.return_value = None
    client.disable_user.return_value = True
    monkeypatch.setattr(service, "get_client_for_media_server", lambda _s: client)
    return client


def _get(user_id):
    db.session.expire_all()
    return db.session.get(User, user_id)


ERRORS = [
    requests.ConnectionError("refused"),
    requests.HTTPError(response=Mock(status_code=403)),
    RuntimeError("no"),
]


@pytest.mark.parametrize("error", ERRORS)
def test_a_failed_delete_answers_502_and_keeps_the_user(
    client, session, key, remote, error
):
    user_id = _user(session)
    remote.delete_user.side_effect = error

    response = client.delete(f"/api/users/{user_id}", headers=HEADERS)

    assert response.status_code == 502
    assert response.get_json() == {
        "error": "The media server did not confirm the delete. "
        "User sam was not deleted and stays in Wizarr."
    }
    assert _get(user_id) is not None


def test_a_confirmed_delete_answers_as_before(client, session, key, remote):
    user_id = _user(session)

    response = client.delete(f"/api/users/{user_id}", headers=HEADERS)

    assert response.status_code == 200
    assert response.get_json() == {"message": "User sam deleted successfully"}
    assert _get(user_id) is None


def test_a_user_the_server_no_longer_has_is_deleted(client, session, key, remote):
    user_id = _user(session)
    remote.delete_user.side_effect = requests.HTTPError(response=Mock(status_code=404))

    response = client.delete(f"/api/users/{user_id}", headers=HEADERS)

    assert response.status_code == 200
    assert _get(user_id) is None


def test_a_database_error_is_not_a_server_error(
    client, session, key, remote, monkeypatch
):
    user_id = _user(session)
    monkeypatch.setattr(
        service, "_delete_user_row", Mock(side_effect=OperationalError("x", {}, None))
    )

    response = client.delete(f"/api/users/{user_id}", headers=HEADERS)

    assert response.status_code == 500
    assert _get(user_id) is not None


@pytest.mark.parametrize("server_type", CAN_DISABLE)
def test_a_failed_disable_never_deletes(client, session, key, remote, server_type):
    user_id = _user(session, server_type)
    remote.disable_user.return_value = False

    response = client.post(f"/api/users/{user_id}/disable", headers=HEADERS)

    assert response.status_code == 502
    assert response.get_json() == {
        "error": "The media server did not confirm the disable. "
        "User sam was not disabled and stays in Wizarr."
    }
    remote.delete_user.assert_not_called()
    assert _get(user_id).is_disabled is False


def test_a_disable_works_as_before(client, session, key, remote):
    user_id = _user(session)

    response = client.post(f"/api/users/{user_id}/disable", headers=HEADERS)

    assert response.status_code == 200
    assert response.get_json() == {"message": "User sam disabled successfully"}
    remote.delete_user.assert_not_called()
    assert _get(user_id).is_disabled is True


@pytest.mark.parametrize("server_type", CANNOT_DISABLE)
def test_a_server_type_without_disable_deletes(
    client, session, key, remote, server_type
):
    user_id = _user(session, server_type)

    response = client.post(f"/api/users/{user_id}/disable", headers=HEADERS)

    assert response.status_code == 200
    assert response.get_json() == {
        "message": "User sam deleted (disable not supported by server)"
    }
    remote.disable_user.assert_not_called()
    assert _get(user_id) is None


@pytest.mark.parametrize("server_type", CANNOT_DISABLE)
def test_that_delete_must_be_confirmed_too(client, session, key, remote, server_type):
    user_id = _user(session, server_type)
    remote.delete_user.side_effect = requests.ConnectionError("refused")

    response = client.post(f"/api/users/{user_id}/disable", headers=HEADERS)

    assert response.status_code == 502
    assert _get(user_id) is not None


def test_the_api_docs_name_the_502(client):
    paths = client.get("/api/swagger.json").get_json()["paths"]

    assert "502" in paths["/users/{user_id}"]["delete"]["responses"]
    disable = paths["/users/{user_id}/disable"]["post"]
    assert "502" in disable["responses"]
    assert "never deletes" in disable["description"]


def test_the_api_uses_the_list_of_the_expiry_job():
    assert api_routes.get_server_disable_capabilities is get_server_disable_capabilities
