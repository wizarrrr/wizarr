"""Invitation signup must never change an LDAP entry that already exists.

The tests use the in-memory LDAP server of ldap3 (MOCK_SYNC), so they find
entries with real filters and check passwords with real binds.
"""

from unittest.mock import Mock, patch

import pytest
from ldap3 import MOCK_SYNC, MODIFY_REPLACE, Connection, Server
from ldap3.core.exceptions import LDAPBindError

from app.extensions import db
from app.models import Invitation, LDAPConfiguration, MediaServer, Settings, User
from app.services.invites import is_invite_valid
from app.services.ldap.client import LDAPClient
from app.services.ldap.encryption import encrypt_credential
from app.services.ldap.invitation_ldap import InvitationLDAPHandler
from app.services.ldap.user_sync import convert_user_to_ldap

BASE_DN = "ou=people,dc=example,dc=com"
SERVICE_DN = f"uid=wizarr,{BASE_DN}"
SERVICE_PASSWORD = "service-secret"
ALICE_DN = f"uid=alice,{BASE_DN}"
ALICE_PASSWORD = "alice-old-secret"
NEW_PASSWORD = "Invitee-Pass1"
TAKEN_MESSAGE = b"This username is already taken"


class FakeDirectory:
    """An in-memory LDAP server that LDAPClient connects to."""

    def __init__(self):
        self.server = Server("fake-ldap")
        self._seed = Connection(self.server, client_strategy=MOCK_SYNC)

    def add(self, dn: str, uid: str, password: str, mail: str = "") -> None:
        attributes = {
            "objectClass": ["inetOrgPerson"],
            "uid": uid,
            "userPassword": password,
        }
        if mail:
            attributes["mail"] = mail
        self._seed.strategy.add_entry(dn, attributes)

    def connect(self, _server, user=None, password=None, auto_bind=False, **_kwargs):
        conn = Connection(
            self.server, user=user, password=password, client_strategy=MOCK_SYNC
        )
        # The ldap3 mock has no RFC 3062 password modify operation.
        conn.extend.standard.modify_password = lambda dn, _old, new: conn.modify(
            dn, {"userPassword": [(MODIFY_REPLACE, [new])]}
        )
        if auto_bind and not conn.bind():
            raise LDAPBindError(str(conn.result))
        return conn

    def can_bind(self, dn: str, password: str) -> bool:
        conn = Connection(
            self.server, user=dn, password=password, client_strategy=MOCK_SYNC
        )
        return conn.bind()

    def has_entry(self, dn: str) -> bool:
        return dn in self.server.dit

    def mail(self, dn: str) -> list:
        return list(self.server.dit[dn].get("mail", []))


@pytest.fixture
def directory():
    fake = FakeDirectory()
    fake.add(SERVICE_DN, "wizarr", SERVICE_PASSWORD)
    fake.add(ALICE_DN, "alice", ALICE_PASSWORD, mail="alice@example.com")
    with (
        patch("app.services.ldap.client.Server", return_value=fake.server),
        patch("app.services.ldap.client.Connection", side_effect=fake.connect),
    ):
        yield fake


@pytest.fixture
def ldap_config(session):
    config = LDAPConfiguration(
        enabled=True,
        server_url="ldap://ldap.example.com:389",
        use_tls=False,
        service_account_dn=SERVICE_DN,
        service_account_password_encrypted=encrypt_credential(SERVICE_PASSWORD),
        user_base_dn=BASE_DN,
        user_search_filter="(uid={username})",
        username_attribute="uid",
        email_attribute="mail",
        user_object_class="inetOrgPerson",
    )
    session.add(config)
    session.commit()
    yield config
    # The session fixture does not delete the LDAP configuration.
    db.session.rollback()
    LDAPConfiguration.query.delete()
    db.session.commit()


@pytest.fixture
def ldap_invitation(session):
    server = MediaServer(
        name="Jellyfin", server_type="jellyfin", url="http://jellyfin.local"
    )
    invitation = Invitation(code="LDAPINV1", used=False, create_ldap_user=True)
    invitation.servers.append(server)
    session.add_all([server, invitation])
    session.commit()
    return invitation


@pytest.fixture
def media_client():
    client = Mock()
    client.join.return_value = (True, "")
    with patch(
        "app.services.invitation_flow.workflows.get_client_for_media_server",
        return_value=client,
    ):
        yield client


def _sign_up(client, username: str, email: str = "invitee@example.com"):
    return client.post(
        "/invitation/process",
        data={
            "code": "LDAPINV1",
            "username": username,
            "email": email,
            "password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
    )


@pytest.mark.parametrize(
    ("username", "dn", "password"),
    [
        ("alice", ALICE_DN, ALICE_PASSWORD),
        # LDAP compares uid values without case.
        ("Alice", ALICE_DN, ALICE_PASSWORD),
        # The service account that Wizarr binds with.
        ("wizarr", SERVICE_DN, SERVICE_PASSWORD),
    ],
    ids=["same-case", "other-case", "service-account"],
)
def test_signup_refuses_existing_directory_user(
    client,
    ldap_config,
    ldap_invitation,
    directory,
    media_client,
    username,
    dn,
    password,
):
    response = _sign_up(client, username, email="other_person@example.com")

    assert response.status_code == 200
    assert TAKEN_MESSAGE in response.data
    # The entry keeps its password and its e-mail address.
    assert directory.can_bind(dn, password)
    assert not directory.can_bind(dn, NEW_PASSWORD)
    assert b"other_person@example.com" not in directory.mail(dn)
    # No media server account is made.
    media_client.join.assert_not_called()
    assert User.query.count() == 0


def test_signup_refuses_user_in_a_sub_branch_of_the_base_dn(
    client, ldap_config, ldap_invitation, directory, media_client
):
    bob_dn = f"uid=bob,ou=staff,{BASE_DN}"
    directory.add(bob_dn, "bob", "bob-secret")

    response = _sign_up(client, "bob")

    assert TAKEN_MESSAGE in response.data
    assert not directory.has_entry(f"uid=bob,{BASE_DN}")
    assert directory.can_bind(bob_dn, "bob-secret")
    media_client.join.assert_not_called()


def test_signup_with_a_new_username_creates_the_directory_user(
    client, ldap_config, ldap_invitation, directory, media_client
):
    response = _sign_up(client, "NewPerson")

    assert response.status_code == 302
    assert directory.can_bind(f"uid=newperson,{BASE_DN}", NEW_PASSWORD)
    media_client.join.assert_called_once()


def test_signup_without_an_email_creates_an_entry_without_mail(
    client, session, ldap_config, ldap_invitation, directory, media_client
):
    session.add(Settings(key="join_email", value="hidden"))
    session.commit()

    response = _sign_up(client, "bob", email="ignored@example.com")

    assert response.status_code == 302
    assert directory.can_bind(f"uid=bob,{BASE_DN}", NEW_PASSWORD)
    assert directory.mail(f"uid=bob,{BASE_DN}") == []


def test_create_user_never_changes_an_existing_entry(ldap_config, directory):
    success, message = LDAPClient(ldap_config).create_user(
        username="alice", email="other_person@example.com", password=NEW_PASSWORD
    )

    assert success is False
    assert "already exists" in message
    assert directory.can_bind(ALICE_DN, ALICE_PASSWORD)
    assert directory.mail(ALICE_DN) == [b"alice@example.com"]


def _local_user(session, username: str) -> User:
    user = User(username=username, email=f"{username}@example.com", token="t", code="")
    session.add(user)
    session.commit()
    return user


def test_convert_to_ldap_refuses_to_overwrite_an_existing_entry(
    session, ldap_config, directory
):
    user = _local_user(session, "alice")

    success, message = convert_user_to_ldap(user.id, create_in_ldap=True)

    assert success is False
    assert "already exists in LDAP" in message
    assert directory.can_bind(ALICE_DN, ALICE_PASSWORD)
    assert db.session.get(User, user.id).is_ldap_user is False


def test_convert_to_ldap_links_an_existing_entry_without_creating_it(
    session, ldap_config, directory
):
    user = _local_user(session, "alice")

    success, _message = convert_user_to_ldap(user.id, create_in_ldap=False)

    assert success is True
    assert db.session.get(User, user.id).is_ldap_user is True
    assert directory.can_bind(ALICE_DN, ALICE_PASSWORD)


def test_convert_to_ldap_creates_a_missing_entry(session, ldap_config, directory):
    user = _local_user(session, "erin")

    success, _message = convert_user_to_ldap(user.id, create_in_ldap=True)

    assert success is True
    assert directory.has_entry(f"uid=erin,{BASE_DN}")
    assert db.session.get(User, user.id).is_ldap_user is True


GENERIC_LDAP_ERROR = b"Your account could not be created"


def test_failed_media_join_leaves_no_directory_user(
    client, ldap_config, ldap_invitation, directory, media_client
):
    media_client.join.return_value = (False, "User or e-mail already exists.")

    for name in ("ghost1", "ghost2", "ghost3"):
        response = _sign_up(client, name)
        assert response.status_code == 200
        assert not directory.has_entry(f"uid={name},{BASE_DN}")

    assert is_invite_valid("LDAPINV1") == (True, "okay")
    # The same username works on the next attempt.
    media_client.join.return_value = (True, "")
    assert _sign_up(client, "ghost1").status_code == 302
    assert directory.can_bind(f"uid=ghost1,{BASE_DN}", NEW_PASSWORD)


def test_directory_user_stays_when_one_media_server_succeeds(
    client, session, ldap_config, ldap_invitation, directory, media_client
):
    second = MediaServer(name="Emby", server_type="emby", url="http://emby.local")
    ldap_invitation.servers.append(second)
    session.add(second)
    session.commit()
    media_client.join.side_effect = [(True, ""), (False, "Emby is down")]

    response = _sign_up(client, "partial")

    assert response.status_code == 302
    assert directory.can_bind(f"uid=partial,{BASE_DN}", NEW_PASSWORD)


def test_failed_ldap_creation_shows_a_generic_message(
    client, ldap_config, ldap_invitation, directory, media_client
):
    detail = "LDAP error: insufficientAccessRights uid=wizarr,ou=people"
    with patch(
        "app.services.ldap.invitation_ldap.LDAPClient.create_user",
        return_value=(False, detail),
    ):
        response = _sign_up(client, "newperson")

    assert response.status_code == 200
    assert GENERIC_LDAP_ERROR in response.data
    assert b"insufficientAccessRights" not in response.data
    assert b"uid=wizarr" not in response.data
    media_client.join.assert_not_called()


def test_remove_created_user_deletes_only_the_entry_it_created(
    ldap_config, ldap_invitation, directory
):
    handler = InvitationLDAPHandler(ldap_invitation)

    # Nothing was created with this handler: nothing is deleted.
    assert handler.remove_created_user() is False
    assert directory.has_entry(ALICE_DN)

    assert handler.create_ldap_user("newbie", "n@example.com", NEW_PASSWORD)[0]
    assert directory.has_entry(f"uid=newbie,{BASE_DN}")

    assert handler.remove_created_user() is True
    assert not directory.has_entry(f"uid=newbie,{BASE_DN}")
    assert directory.has_entry(ALICE_DN)
    # A second call does nothing.
    assert handler.remove_created_user() is False


def test_group_search_escapes_the_user_dn(session, ldap_config, directory):
    """The user DN is a value in the group filter: '*' and ')' have no meaning."""
    ldap_config.group_base_dn = "ou=groups,dc=example,dc=com"
    db.session.commit()
    directory._seed.strategy.add_entry(
        "cn=admins,ou=groups,dc=example,dc=com",
        {"objectClass": ["groupOfNames"], "cn": "admins", "member": [ALICE_DN]},
    )
    client = LDAPClient(ldap_config)

    assert [group["cn"] for group in client.get_user_groups(ALICE_DN)] == ["admins"]
    assert client.get_user_groups(f"uid=*,{BASE_DN}") == []
    assert client.get_user_groups(f"uid=zed)(cn=admins,{BASE_DN}") == []
