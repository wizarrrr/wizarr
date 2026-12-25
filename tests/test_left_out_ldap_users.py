"""A directory user stays while an account that was removed from Wizarr only
can need it.

"Remove from Wizarr only" promises that the person keeps the password and the
access. An account that signs in with LDAP loses both without its directory
user, for example a Jellyfin account that uses the LDAP plugin.
"""

import logging

import pytest

from app.extensions import db
from app.models import LDAPConfiguration, MediaServer, User
from app.services import left_out_accounts
from app.services.ldap.client import ldap_username
from app.services.media import service
from tests.test_left_out_accounts import FakeClient
from tests.test_plex_pending_invite_sync import world  # noqa: F401

NAME = "Sam"


class Directory:
    """The LDAP directory. It stands for LDAPClient."""

    def __init__(self):
        self.users = {ldap_username(NAME)}

    def __call__(self, _config):
        return self

    def find_user_dn(self, username):
        name = ldap_username(username)
        return f"uid={name}" if name in self.users else None

    def delete_user(self, user_dn):
        self.users.remove(user_dn.removeprefix("uid="))
        return True, ""


@pytest.fixture
def directory(session, monkeypatch):
    directory = Directory()
    monkeypatch.setattr("app.services.ldap.client.LDAPClient", directory)
    session.add(
        LDAPConfiguration(
            enabled=True,
            server_url="ldap://ldap.example.com",
            service_account_dn="uid=wizarr,dc=example,dc=com",
            service_account_password_encrypted="x",
            user_base_dn="ou=people,dc=example,dc=com",
        )
    )
    session.commit()
    yield directory
    # The session fixture does not delete the LDAP configuration.
    LDAPConfiguration.query.delete()
    db.session.commit()


class Remote:
    """The media servers. ``accounts`` has the names on each server."""

    def __init__(self):
        self.accounts = {}
        self.down = False

    def client_for(self, server):
        remote = self

        class Client(FakeClient):
            def _fetch_remote_users(self):
                if remote.down:
                    raise ConnectionError("refused")
                return super()._fetch_remote_users()

            def delete_user(self, name):
                remote.accounts[server.id].remove(name)

        return Client(server, remote.accounts[server.id])


@pytest.fixture
def remote(monkeypatch, clear_media_caches):
    remote = Remote()
    monkeypatch.setattr(service, "get_client_for_media_server", remote.client_for)
    return remote


@pytest.fixture
def servers(session, remote):
    """Films and Books. Sam is an LDAP user with an account on both."""
    rows = [
        MediaServer(name=name, server_type=kind, url="http://x", api_key="k")
        for name, kind in (("Films", "jellyfin"), ("Books", "audiobookshelf"))
    ]
    session.add_all(rows)
    session.commit()
    for server in rows:
        remote.accounts[server.id] = [NAME, "bo"]
        service.sync_users(server, force=True)
    User.query.filter_by(username=NAME).update({"is_ldap_user": True})
    session.commit()
    return rows


def _sam(server):
    db.session.expire_all()
    return User.query.filter_by(server_id=server.id, username=NAME).one()


def _remove_from_wizarr_only(client, user):
    response = client.post("/users/remove-from-wizarr", data={"uids": user.id})
    assert response.status_code == 200


def test_the_directory_user_stays_for_a_left_out_account(
    admin_client, directory, servers, caplog
):
    films, books = servers
    _remove_from_wizarr_only(admin_client, _sam(films))

    with caplog.at_level(logging.INFO):
        service.delete_user(_sam(books).id, require_remote=True)

    assert directory.users == {"sam"}
    lines = [r for r in caplog.records if "Kept the LDAP user" in r.getMessage()]
    assert len(lines) == 1


def test_a_left_out_account_without_ldap_keeps_no_directory_user(
    admin_client, session, directory, servers
):
    films, books = servers
    _sam(films).is_ldap_user = False
    session.commit()
    _remove_from_wizarr_only(admin_client, _sam(films))

    service.delete_user(_sam(books).id, require_remote=True)

    assert directory.users == set()


def test_the_directory_user_stays_when_the_account_is_gone(
    admin_client, directory, servers, remote
):
    films, books = servers
    _remove_from_wizarr_only(admin_client, _sam(films))
    service.delete_user(_sam(books).id, require_remote=True)

    remote.accounts[films.id].remove(NAME)
    service.sync_users(films, force=True)

    assert left_out_accounts.keys(films.id) == set()
    assert directory.users == {"sam"}


@pytest.mark.parametrize("down", [False, True], ids=["server up", "server down"])
def test_an_account_that_is_added_again_is_an_ldap_user_again(
    admin_client, directory, servers, remote, down
):
    films, books = servers
    _remove_from_wizarr_only(admin_client, _sam(films))

    # When the server does not answer, a later sync adds the account.
    remote.down = down
    page = admin_client.post(
        f"/settings/servers/{films.id}/add-left-out", follow_redirects=True
    ).get_data(as_text=True)
    assert "Add to Wizarr again" not in page
    remote.down = False
    if not down:
        assert _sam(films).is_ldap_user

    service.delete_user(_sam(books).id, require_remote=True)
    assert directory.users == {"sam"}

    service.sync_users(films, force=True)
    assert _sam(films).is_ldap_user
    assert (
        not User.query.filter_by(server_id=films.id, username="bo").one().is_ldap_user
    )

    service.delete_user(_sam(films).id, require_remote=True)
    assert directory.users == set()


def test_a_plex_guest_who_joins_again_is_an_ldap_user_again(world):  # noqa: F811
    world.accept()
    (guest,) = world.guest_rows()
    guest.is_ldap_user = True
    db.session.commit()
    service.forget_user(guest.id)

    world.join()

    (guest,) = world.guest_rows()
    assert guest.is_ldap_user
    assert left_out_accounts.keys(guest.server_id) == set()
