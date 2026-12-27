"""CWNG guests the service token cannot see stay in Wizarr.

A reader who later gets upload, edit, delete or admin rights disappears
from the token list, and a delete of that account answers 404. Sync and
expiry keep the guest, the expiry date and the identity, and Home tells
the admin.
"""

import datetime

import pytest

from app.models import Identity, MediaServer, Settings, User
from app.services import expiry
from app.services.cwng_unseen import SETTING_KEY, listed
from app.services.media import client_base
from app.services.media.cwng import CwngClient
from app.services.media.service import (
    delete_user,
    forget_user,
    remove_user_from_server,
)
from tests.cwng_fake import TOKEN, URL, FakeCwng

HX = {"HX-Request": "true"}


@pytest.fixture
def cwng(monkeypatch):
    fake = FakeCwng()
    monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
    return fake


@pytest.fixture
def server(session):
    row = MediaServer(name="Livros", server_type="cwng", url=URL, api_key=TOKEN)
    session.add(row)
    session.commit()
    return row


def _guest(cwng, session, server, *, name="sam", expires=None, identity=None):
    user_id = cwng.add_user(
        name,
        password="Password-1",
        email=f"{name}@example.com",
        roles={"viewer": True, "download": True},
    )
    user = User(
        token=str(user_id),
        username=name,
        email=f"{name}@example.com",
        code="CWNGKEEP",
        server_id=server.id,
        expires=expires,
        identity=identity,
    )
    session.add(user)
    session.commit()
    return user, user_id


def _hide(cwng, user_id):
    cwng.users[user_id]["roles"]["upload"] = True


def test_sync_keeps_a_hidden_guest_and_tells_the_admin(
    app, admin_client, session, server, cwng
):
    expires = datetime.datetime.now(datetime.UTC).replace(
        tzinfo=None
    ) + datetime.timedelta(days=5)
    identity = Identity(primary_username="sam")
    session.add(identity)
    session.commit()
    user, user_id = _guest(cwng, session, server, expires=expires, identity=identity)
    cwng.add_user(
        "reader",
        password="Password-1",
        email="reader@example.com",
        roles={"viewer": True},
    )
    _hide(cwng, user_id)

    with app.app_context():
        CwngClient(media_server=server).list_users()

    session.expire_all()
    kept = session.get(User, user.id)
    assert kept is not None
    assert kept.expires == expires
    assert session.get(Identity, identity.id) is not None
    assert [guest["username"] for guest in listed()] == ["sam"]

    body = admin_client.get("/needs-you-card").get_data(as_text=True)
    assert 'data-needs-you="cwng-unseen"' in body
    assert "sam" in body
    assert "service token cannot see" in body


def test_sync_keeps_the_guest_when_the_token_lists_nobody(app, session, server, cwng):
    expires = datetime.datetime.now(datetime.UTC).replace(
        tzinfo=None
    ) + datetime.timedelta(days=2)
    user, user_id = _guest(cwng, session, server, expires=expires)
    _hide(cwng, user_id)

    with app.app_context():
        CwngClient(media_server=server).list_users()

    session.expire_all()
    kept = session.get(User, user.id)
    assert kept is not None
    assert kept.expires == expires
    assert [guest["username"] for guest in listed()] == ["sam"]


def test_expiry_404_keeps_the_guest_and_tells_the_admin(
    app, admin_client, session, server, cwng, monkeypatch
):
    monkeypatch.setattr(expiry.time, "sleep", lambda _seconds: None)
    expires = datetime.datetime.now(datetime.UTC).replace(
        tzinfo=None
    ) - datetime.timedelta(days=1)
    identity = Identity(primary_username="sam")
    session.add(identity)
    session.commit()
    user, user_id = _guest(cwng, session, server, expires=expires, identity=identity)
    _hide(cwng, user_id)

    with app.app_context():
        deleted = expiry.delete_user_if_expired()

    assert deleted == []
    session.expire_all()
    kept = session.get(User, user.id)
    assert kept is not None
    assert kept.expires == expires
    assert session.get(Identity, identity.id) is not None
    assert cwng.users[user_id]["name"] == "sam"
    body = admin_client.get("/needs-you-card").get_data(as_text=True)
    assert 'data-needs-you="cwng-unseen"' in body
    assert "sam" in body


def test_expiry_204_still_removes_the_guest(app, session, server, cwng, monkeypatch):
    monkeypatch.setattr(expiry.time, "sleep", lambda _seconds: None)
    expires = datetime.datetime.now(datetime.UTC).replace(
        tzinfo=None
    ) - datetime.timedelta(days=1)
    identity = Identity(primary_username="sam")
    session.add(identity)
    session.commit()
    user, _remote_id = _guest(cwng, session, server, expires=expires, identity=identity)
    local_id, identity_id = user.id, identity.id

    with app.app_context():
        deleted = expiry.delete_user_if_expired()

    assert deleted == [local_id]
    session.expire_all()
    assert session.get(User, local_id) is None
    assert session.get(Identity, identity_id) is None
    assert cwng.user("sam") is None
    assert listed() == []


def test_a_visible_guest_clears_the_warning(app, session, server, cwng):
    user, user_id = _guest(cwng, session, server)
    cwng.add_user(
        "reader",
        password="Password-1",
        email="reader@example.com",
        roles={"viewer": True},
    )
    _hide(cwng, user_id)
    with app.app_context():
        CwngClient(media_server=server).list_users()
    assert listed()

    cwng.users[user_id]["roles"]["upload"] = False
    with app.app_context():
        CwngClient(media_server=server).list_users()

    session.expire_all()
    assert session.get(User, user.id) is not None
    assert listed() == []


def test_jellyfin_404_still_counts_as_deleted(app, session, monkeypatch):
    from app.services.media import service

    server = MediaServer(
        name="Movies", server_type="jellyfin", url="http://jelly.lan", api_key="k"
    )
    session.add(server)
    session.flush()
    user = User(
        token="remote-1",
        username="pat",
        email="pat@example.com",
        code="None",
        server_id=server.id,
    )
    session.add(user)
    session.commit()

    class _Gone:
        def delete_user(self, _identifier):
            response = type("R", (), {"status_code": 404})()
            raise __import__("requests").HTTPError(response=response)

    monkeypatch.setattr(service, "get_client_for_media_server", lambda _s: _Gone())
    delete_user(user.id, require_remote=True)
    assert session.get(User, user.id) is None


# ─── The per-server remove follows the same rule ─────────────────────────────


def _unseen_guest(cwng, session, server, name="sam"):
    """A guest that the last sync did not see: listed() has an entry for it."""
    user, remote_id = _guest(cwng, session, server, name=name)
    _hide(cwng, remote_id)
    CwngClient(media_server=server).list_users()
    assert [guest["user_id"] for guest in listed()] == [user.id]
    return user, remote_id


def _entries():
    return Settings.query.filter_by(key=SETTING_KEY).count()


def test_a_remove_from_the_server_with_a_404_keeps_the_guest(
    admin_client, session, server, cwng
):
    user, remote_id = _guest(cwng, session, server)
    _hide(cwng, remote_id)

    response = admin_client.post(
        f"/users/{user.id}/remove-from-server/{server.id}", headers=HX
    )

    session.expire_all()
    assert session.get(User, user.id) is not None
    assert remote_id in cwng.users
    assert [guest["username"] for guest in listed()] == ["sam"]
    body = response.get_data(as_text=True)
    assert "could not be removed" in body
    assert "sam" in body


def test_a_confirmed_remove_from_the_server_deletes_the_guest(
    admin_client, session, server, cwng
):
    user, remote_id = _guest(cwng, session, server)

    admin_client.post(f"/users/{user.id}/remove-from-server/{server.id}", headers=HX)

    session.expire_all()
    assert User.query.count() == 0
    assert remote_id not in cwng.users
    assert listed() == []


# ─── An entry goes with its row ──────────────────────────────────────────────


def _delete_with_the_server(_user, server, admin_client):
    admin_client.delete(f"/settings/servers/?delete={server.id}", headers=HX)


REMOVALS = {
    "only in Wizarr": lambda user, _server, _client: forget_user(user.id),
    "only in Wizarr, on the page": lambda user, _server, client: client.post(
        "/users/remove-from-wizarr", data={"uids": str(user.id)}, headers=HX
    ),
    "from one server": lambda user, server, _client: remove_user_from_server(
        user.id, server.id
    ),
    "everywhere": lambda user, _server, _client: delete_user(user.id),
    "with the server": _delete_with_the_server,
}


@pytest.mark.parametrize("remove", REMOVALS.values(), ids=REMOVALS.keys())
def test_a_removed_guest_leaves_no_entry(admin_client, session, server, cwng, remove):
    user, _remote_id = _unseen_guest(cwng, session, server)

    remove(user, server, admin_client)

    session.expire_all()
    assert User.query.count() == 0
    assert _entries() == 0


def test_a_new_person_with_the_id_of_a_removed_guest_is_not_listed(
    session, server, cwng
):
    """SQLite gives the id of the last row to the next one."""
    user, _remote_id = _unseen_guest(cwng, session, server)
    old_id = user.id
    forget_user(old_id)

    new, _remote_id = _guest(cwng, session, server, name="quinn")

    assert new.id == old_id
    assert listed() == []


def test_the_entry_goes_only_when_the_delete_is_stored(session, server, cwng):
    """With commit=False the caller owns the transaction."""
    user, _remote_id = _unseen_guest(cwng, session, server)

    delete_user(user.id, commit=False)
    session.rollback()

    assert [guest["username"] for guest in listed()] == ["sam"]


@pytest.mark.parametrize("change", ["token", "server", "server type"])
def test_an_entry_of_another_account_is_not_listed(session, server, cwng, change):
    user, _remote_id = _unseen_guest(cwng, session, server)
    if change == "token":
        user.token = "4711"
    elif change == "server":
        other = MediaServer(name="Other", server_type="cwng", url=URL, api_key=TOKEN)
        session.add(other)
        session.flush()
        user.server_id = other.id
    else:
        server.server_type = "kavita"
    session.commit()

    assert listed() == []
