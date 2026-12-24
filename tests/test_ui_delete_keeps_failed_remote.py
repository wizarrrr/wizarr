"""Deleting a user in the UI keeps the row when the server refuses.

The delete dialog and the bulk Delete button removed the Wizarr row even when
the media server could not be reached or refused the delete, so the account
stayed on the server with nothing in Wizarr to find it by. Both now require the
server to confirm (a user the server no longer has counts as gone): a failed
remote delete keeps the local row and says which account was not removed, and
why. "Remove from Wizarr only" is the way out for a server that is gone.
"""

from unittest.mock import Mock

import pytest
import requests
from plexapi.exceptions import Unauthorized
from sqlalchemy.exc import OperationalError

from app.extensions import db
from app.models import AdminAccount, MediaServer, User
from app.services.media import service
from app.services.media.client_base import NotConfirmedError, ProtectedAccountError

HX = {"HX-Request": "true"}
DONE = "ui:close-dialog, usersRemoved"


@pytest.fixture
def admin_client(client, session):
    admin = AdminAccount(username="testadmin")
    admin.set_password("TestPass123")
    session.add(admin)
    session.commit()
    client.post("/login", data={"username": "testadmin", "password": "TestPass123"})
    return client


def _server(session, name):
    row = MediaServer(
        name=name, server_type="audiobookshelf", url="http://x.local", api_key="k"
    )
    session.add(row)
    session.commit()
    return row


def _user(session, server, name):
    user = User(
        token=f"remote-{name}",
        username=name,
        email=f"{name}@example.com",
        code="CODE",
        server_id=server.id,
    )
    session.add(user)
    session.commit()
    return user


def _remote(monkeypatch, behaviour):
    """behaviour: {server name: exception to raise, or None for success}.

    Returns the list of the server names that got a delete request.
    """
    asked = []

    def client_for(server):
        asked.append(server.name)
        fake = Mock()
        error = behaviour.get(server.name)
        if error is None:
            fake.delete_user.return_value = None
        else:
            fake.delete_user.side_effect = error
        return fake

    monkeypatch.setattr(service, "get_client_for_media_server", client_for)
    return asked


def _exists(user_id):
    return db.session.get(User, user_id) is not None


def _post(client, path, field, *ids):
    return client.post(path, data={field: [str(i) for i in ids]}, headers=HX)


@pytest.mark.parametrize(
    ("path", "field", "dialog"),
    [
        ("/users/process-deletion", "server_accounts", "#delete-user-dialog-body"),
        ("/users/bulk-delete", "uids", "#delete-failed-dialog-body"),
    ],
)
class TestDeleteFromTheUi:
    def test_a_failed_remote_delete_keeps_the_row_and_says_so(
        self, admin_client, session, monkeypatch, path, field, dialog
    ):
        abs_ = _server(session, "ABS")
        user = _user(session, abs_, "sam")
        _remote(monkeypatch, {"ABS": RuntimeError("down")})

        resp = _post(admin_client, path, field, user.id)

        assert _exists(user.id)
        body = resp.get_data(as_text=True)
        assert "sam" in body
        assert "ABS" in body
        assert "could not be removed" in body
        assert resp.headers["HX-Retarget"] == dialog
        assert "HX-Trigger-After-Settle" not in resp.headers

    def test_a_confirmed_delete_removes_the_row(
        self, admin_client, session, monkeypatch, path, field, dialog
    ):
        abs_ = _server(session, "ABS")
        user = _user(session, abs_, "sam")
        _remote(monkeypatch, {})

        resp = _post(admin_client, path, field, user.id)

        assert not _exists(user.id)
        assert "HX-Retarget" not in resp.headers
        # The dialog closes, and the person page opens People (person.js).
        assert resp.headers["HX-Trigger"] == "refreshUserTable"
        assert DONE in resp.headers["HX-Trigger-After-Settle"]

    def test_a_user_the_server_no_longer_has_counts_as_deleted(
        self, admin_client, session, monkeypatch, path, field, dialog
    ):
        abs_ = _server(session, "ABS")
        user = _user(session, abs_, "sam")
        gone = requests.HTTPError(response=Mock(status_code=404))
        _remote(monkeypatch, {"ABS": gone})

        _post(admin_client, path, field, user.id)

        assert not _exists(user.id)

    def test_one_failure_does_not_stop_the_others(
        self, admin_client, session, monkeypatch, path, field, dialog
    ):
        broken = _server(session, "Broken")
        fine = _server(session, "Fine")
        keep = _user(session, broken, "sam")
        drop = _user(session, fine, "quinn")
        _remote(monkeypatch, {"Broken": RuntimeError("down")})

        resp = _post(admin_client, path, field, keep.id, drop.id)

        assert _exists(keep.id)
        assert not _exists(drop.id)
        body = resp.get_data(as_text=True)
        assert "sam" in body
        assert "quinn" not in body
        assert "1 other account was removed" in body

    def test_a_server_that_does_not_answer_is_asked_one_time(
        self, admin_client, session, monkeypatch, path, field, dialog
    ):
        """Each try can take the full timeout, and the request has a limit."""
        broken = _server(session, "Broken")
        users = [_user(session, broken, name) for name in ("sam", "quinn", "alex")]
        asked = _remote(monkeypatch, {"Broken": requests.ConnectTimeout("slow")})

        resp = _post(admin_client, path, field, *[user.id for user in users])

        assert asked == ["Broken"]
        body = resp.get_data(as_text=True)
        for user in users:
            assert _exists(user.id)
            assert user.username in body

    def test_a_refused_account_does_not_stop_its_server(
        self, admin_client, session, monkeypatch, path, field, dialog
    ):
        abs_ = _server(session, "ABS")
        users = [_user(session, abs_, name) for name in ("sam", "quinn")]
        asked = _remote(monkeypatch, {"ABS": requests.HTTPError("500")})

        _post(admin_client, path, field, *[user.id for user in users])

        assert asked == ["ABS", "ABS"]


def _status_error(status):
    return requests.HTTPError(response=Mock(status_code=status))


def _behind(cause):
    error = NotConfirmedError("Could not read the user list")
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (requests.ConnectionError("x"), "Wizarr could not reach the server."),
        (requests.ReadTimeout("x"), "Wizarr could not reach the server."),
        (_status_error(502), "Wizarr could not reach the server."),
        (_behind(_status_error(503)), "Wizarr could not reach the server."),
        (_status_error(401), "The server refused the request."),
        (_status_error(403), "The server refused the request."),
        (_behind(_status_error(401)), "The server refused the request."),
        (Unauthorized("(401)"), "The server refused the request."),
        (ProtectedAccountError("x"), "This account is an administrator on the server."),
        (OperationalError("x", {}, Exception()), "Wizarr could not save the change."),
        (_status_error(500), "The server did not confirm that it removed the account."),
        (RuntimeError("x"), "The server did not confirm that it removed the account."),
    ],
)
def test_the_reason_is_in_plain_words(
    admin_client, session, monkeypatch, error, reason
):
    user = _user(session, _server(session, "ABS"), "sam")
    _remote(monkeypatch, {"ABS": error})

    body = _post(admin_client, "/users/bulk-delete", "uids", user.id).get_data(
        as_text=True
    )

    assert reason in body
    assert _exists(user.id)


def test_the_names_are_escaped(admin_client, session, monkeypatch):
    user = _user(session, _server(session, "<b>ABS</b>"), "<img src=x>")
    _remote(monkeypatch, {"<b>ABS</b>": RuntimeError("down")})

    body = _post(admin_client, "/users/bulk-delete", "uids", user.id).get_data(
        as_text=True
    )

    assert "<img src=x>" not in body
    assert "<b>ABS</b>" not in body


@pytest.mark.parametrize("field", ["server_accounts", "uids"])
def test_remove_from_wizarr_only_touches_no_server(
    admin_client, session, monkeypatch, field
):
    gone = _server(session, "Gone")
    user = _user(session, gone, "sam")
    other = _user(session, gone, "quinn")
    asked = _remote(monkeypatch, {})
    companions = Mock()
    monkeypatch.setattr(service, "_delete_from_companion_apps", companions)

    resp = _post(admin_client, "/users/remove-from-wizarr", field, user.id)

    assert resp.status_code == 200
    assert DONE in resp.headers["HX-Trigger-After-Settle"]
    assert not _exists(user.id)
    assert _exists(other.id)
    assert asked == []
    companions.assert_not_called()


def test_remove_from_wizarr_only_needs_an_account(admin_client):
    assert admin_client.post("/users/remove-from-wizarr").status_code == 400


def test_remove_from_wizarr_only_is_a_post_for_admins(client, admin_client, app):
    assert admin_client.get("/users/remove-from-wizarr").status_code == 405
    anonymous = app.test_client().post("/users/remove-from-wizarr", data={"uids": 1})
    assert anonymous.status_code == 302


def test_the_message_offers_the_way_out(admin_client, session, monkeypatch):
    user = _user(session, _server(session, "ABS"), "sam")
    _remote(monkeypatch, {"ABS": RuntimeError("down")})

    body = _post(
        admin_client, "/users/process-deletion", "server_accounts", user.id
    ).get_data(as_text=True)

    assert "Remove from Wizarr only" in body
    assert "The account on the server stays." in body
    assert 'hx-post="/users/remove-from-wizarr"' in body
