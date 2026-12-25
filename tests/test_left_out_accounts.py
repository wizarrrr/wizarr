"""An account that was removed from Wizarr only does not come back by itself."""

import json
from unittest.mock import Mock

import pytest

from app.extensions import db
from app.models import Identity, MediaServer, Settings, User
from app.services import left_out_accounts
from app.services.media import (
    plex,  # noqa: F401  # registers the Plex client
    service,
)
from app.services.media.client_base import CLIENTS, MediaClient, store_joined_user
from tests.test_cwng_unseen_guests import _guest, _hide, cwng  # noqa: F401
from tests.test_cwng_unseen_guests import server as cwng_server  # noqa: F401
from tests.test_plex_pending_invite_sync import world  # noqa: F401


class FakeClient(MediaClient):
    def __init__(self, server, remote):
        self.server_id = server.id
        self.remote = remote

    def _fetch_remote_users(self):
        return {key: key for key in self.remote}

    def _user_sync_context(self, remote_users):
        return None

    def _new_user_row(self, remote_user):
        return User(username=remote_user, email="", code="empty")

    def _apply_remote_user(self, user, remote_user, context):
        user.username = remote_user


FakeClient.__abstractmethods__ = frozenset()


class FakeEmailClient(FakeClient):
    _user_key = "email"

    def _new_user_row(self, remote_user):
        return User(username=remote_user, email="", code="empty", token="None")


def _server(session, name="Films", server_type="jellyfin"):
    server = MediaServer(
        name=name, server_type=server_type, url="http://x", api_key="k", verified=True
    )
    session.add(server)
    session.commit()
    return server


def _sync(server, *remote, client=FakeClient):
    client(server, remote).list_users()


def _names(server):
    db.session.expire_all()
    rows = User.query.filter_by(server_id=server.id).order_by(User.username)
    return [user.username for user in rows]


def _forget(client, server, name, field="server_accounts"):
    user = User.query.filter_by(server_id=server.id, username=name).one()
    response = client.post("/users/remove-from-wizarr", data={field: user.id})
    assert response.status_code == 200


@pytest.mark.parametrize("field", ["server_accounts", "uids"])
def test_the_sync_does_not_add_the_account_again(admin_client, session, field):
    server = _server(session)
    _sync(server, "ana", "bo")

    _forget(admin_client, server, "ana", field)
    assert _names(server) == ["bo"]

    _sync(server, "ana", "bo", "cy")
    assert _names(server) == ["bo", "cy"]


def test_the_key_of_the_client_counts(admin_client, session):
    """Plex accounts have their email address as key."""
    assert CLIENTS["plex"]._user_key == "email"
    server = _server(session, server_type="plex")
    _sync(server, "ana@example.com", "bo@example.com", client=FakeEmailClient)

    _forget(admin_client, server, "ana@example.com")

    _sync(server, "ana@example.com", "bo@example.com", client=FakeEmailClient)
    assert _names(server) == ["bo@example.com"]


def test_the_same_key_on_another_server_stays(admin_client, session):
    films, books = _server(session), _server(session, "Books")
    for server in (films, books):
        _sync(server, "ana")

    _forget(admin_client, films, "ana")

    for server in (films, books):
        _sync(server, "ana")
    assert _names(films) == []
    assert _names(books) == ["ana"]


def test_a_person_who_joins_again_is_managed_again(admin_client, session):
    server = _server(session)
    _sync(server, "ana")
    _forget(admin_client, server, "ana")

    store_joined_user(
        {
            "username": "ana",
            "email": "",
            "code": "NEW",
            "token": "ana",
            "server_id": server.id,
        }
    )
    db.session.commit()

    assert left_out_accounts.keys(server.id) == set()
    _sync(server, "ana")
    assert _names(server) == ["ana"]


def test_an_account_that_the_server_deleted_is_forgotten(admin_client, session):
    server = _server(session)
    _sync(server, "ana", "bo")
    _forget(admin_client, server, "ana")

    _sync(server, "bo")
    assert left_out_accounts.keys(server.id) == set()


def test_an_empty_list_of_the_server_forgets_nothing(admin_client, session):
    server = _server(session)
    _sync(server, "ana")
    _forget(admin_client, server, "ana")

    _sync(server)
    assert left_out_accounts.keys(server.id) == {"ana"}


def test_a_normal_delete_does_not_leave_the_key_out(session, monkeypatch):
    server = _server(session)
    _sync(server, "ana")
    monkeypatch.setattr(service, "get_client_for_media_server", lambda _server: Mock())
    monkeypatch.setattr(service, "_delete_from_companion_apps", Mock())

    service.delete_user(User.query.one().id, require_remote=True)

    assert left_out_accounts.keys(server.id) == set()


def test_the_server_card_adds_the_accounts_again(admin_client, session, monkeypatch):
    server, other = _server(session), _server(session, "Books")
    for srv in (server, other):
        _sync(srv, "ana", "bo")
        _forget(admin_client, srv, "ana")
    monkeypatch.setattr(
        service,
        "get_client_for_media_server",
        lambda srv: FakeClient(srv, ["ana", "bo"]),
    )

    page = admin_client.get("/settings/servers").get_data(as_text=True)
    assert page.count("1 account was removed from Wizarr only.") == 2

    page = admin_client.post(
        f"/settings/servers/{server.id}/add-left-out", follow_redirects=True
    ).get_data(as_text=True)

    assert page.count("1 account was removed from Wizarr only.") == 1
    assert _names(server) == ["ana", "bo"]
    assert _names(other) == ["bo"]


def test_only_an_admin_can_add_the_accounts_again(app, session):
    server = _server(session)
    response = app.test_client().post(f"/settings/servers/{server.id}/add-left-out")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_the_delete_dialog_offers_it(admin_client, session):
    server = _server(session)
    identity = Identity(primary_username="ana")
    session.add(identity)
    session.flush()
    user = User(username="ana", email="", code="", token="ana", server_id=server.id)
    user.identity_id = identity.id
    session.add(user)
    session.commit()

    page = admin_client.get(f"/users/{user.id}/delete-modal").get_data(as_text=True)

    assert 'hx-post="/users/remove-from-wizarr"' in page
    assert "remove them from Wizarr only" in page


def test_a_deleted_server_leaves_no_list(admin_client, session):
    server = _server(session)
    left_out_accounts.add(server.id, "ana")
    session.commit()

    admin_client.delete(f"/settings/servers/?delete={server.id}")

    stored = Settings.query.filter_by(key=left_out_accounts.SETTING_KEY).one()
    assert json.loads(stored.value) == {}


def test_a_stored_value_that_is_not_json_does_not_stop_the_sync(session):
    server = _server(session)
    session.add(Settings(key=left_out_accounts.SETTING_KEY, value="["))
    session.commit()

    _sync(server, "ana")

    assert _names(server) == ["ana"]


def test_a_cwng_account_that_the_token_cannot_see_stays_left_out(
    session,
    cwng,  # noqa: F811
    cwng_server,  # noqa: F811
):
    """CWNG lists readers only. An account that is not listed can still exist."""
    user, account_id = _guest(cwng, session, cwng_server)
    cwng.add_user("bo", password="Password-1", roles={"viewer": True})
    client = CLIENTS["cwng"](media_server=cwng_server)
    service.forget_user(user.id)

    _hide(cwng, account_id)
    client.list_users()
    cwng.users[account_id]["roles"]["upload"] = False
    client.list_users()

    assert _names(cwng_server) == ["bo"]


def test_a_plex_guest_who_accepts_the_invite_later_stays_left_out(world):  # noqa: F811
    (guest,) = world.guest_rows()
    service.forget_user(guest.id)
    world.sync()

    world.accept()
    world.sync()

    assert world.guest_rows() == []


def test_an_account_removed_during_the_sync_stays_left_out(session):
    """The sync reads the list again after its last remote call, in the lock."""
    server = _server(session)
    _sync(server, "ana", "bo", "gone")
    left_out_accounts.add(server.id, "old")
    session.commit()

    class SlowClient(FakeClient):
        def _keys_not_to_prune(self, keys):
            # Another process.
            with db.engine.begin() as other:
                other.execute(db.text("DELETE FROM user WHERE username = 'ana'"))
                other.execute(
                    db.text("UPDATE settings SET value = :value WHERE key = :key"),
                    {
                        "value": json.dumps({str(server.id): ["ana", "old"]}),
                        "key": left_out_accounts.SETTING_KEY,
                    },
                )
            return ()

    _sync(server, "ana", "bo", client=SlowClient)

    assert _names(server) == ["bo"]
    assert left_out_accounts.keys(server.id) == {"ana"}
