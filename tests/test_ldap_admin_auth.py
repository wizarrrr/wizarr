"""Unit tests for LDAP admin authentication."""

from unittest.mock import patch

import pytest

from app.blueprints.auth.ldap_auth import handle_ldap_login
from app.models import AdminAccount, LDAPConfiguration, User, WebAuthnCredential
from app.services.ldap.encryption import encrypt_credential
from tests.test_passkey_2fa import _passkey_assertion


@pytest.fixture
def ldap_config(session):
    """Create LDAP configuration with admin authentication enabled."""
    config = LDAPConfiguration(
        enabled=True,
        server_url="ldap://ldap.example.com:389",
        use_tls=True,
        verify_cert=True,
        service_account_dn="cn=wizarr,ou=people,dc=example,dc=com",
        service_account_password_encrypted=encrypt_credential("test_password"),
        user_base_dn="ou=people,dc=example,dc=com",
        user_search_filter="(uid={username})",
        username_attribute="uid",
        email_attribute="mail",
        user_object_class="inetOrgPerson",
        group_base_dn="ou=groups,dc=example,dc=com",
        group_object_class="groupOfUniqueNames",
        group_member_attribute="uniqueMember",
        allow_admin_bind=True,
        admin_group_dn="cn=admins,ou=groups,dc=example,dc=com",
    )
    session.add(config)
    session.commit()
    yield config
    # The session fixture does not delete the LDAP configuration.
    LDAPConfiguration.query.delete()
    session.commit()


@pytest.fixture
def ldap_client():
    """Patch the LDAP client that the login handler makes."""
    with patch("app.blueprints.auth.ldap_auth.LDAPClient") as client_class:
        yield client_class.return_value


def ldap_user(client, uid, mail, group="admins"):
    """Make the LDAP client accept the user, as a member of one group."""
    client.authenticate_user.return_value = (
        True,
        {"dn": f"uid={uid},ou=people,dc=example,dc=com", "uid": uid, "mail": mail},
    )
    client.get_user_groups.return_value = [
        {"dn": f"cn={group},ou=groups,dc=example,dc=com", "cn": group}
    ]


def test_ldap_admin_login_success(ldap_config, ldap_client):
    ldap_user(ldap_client, "admin", "admin@example.com")

    success, message = handle_ldap_login("admin", "password123")

    assert success is True
    assert message == "Login successful"
    admin = AdminAccount.query.filter_by(username="admin").first()
    assert admin is not None
    assert admin.auth_source == "local"  # Supports both local and LDAP auth
    assert admin.external_id == "uid=admin,ou=people,dc=example,dc=com"


def test_ldap_admin_login_invalid_credentials(ldap_config, ldap_client):
    ldap_client.authenticate_user.return_value = (False, {})

    success, message = handle_ldap_login("admin", "wrongpassword")

    assert success is False
    assert "Invalid LDAP credentials" in message


def test_ldap_admin_login_not_in_admin_group(ldap_config, ldap_client):
    ldap_user(ldap_client, "user", "user@example.com", group="users")

    success, message = handle_ldap_login("user", "password123")

    assert success is False
    assert "not authorized as an administrator" in message


def test_ldap_admin_login_existing_account(session, ldap_config, ldap_client):
    """An LDAP login updates the DN of an existing account."""
    existing_admin = AdminAccount(username="admin")
    existing_admin.auth_source = "ldap"
    existing_admin.external_id = "uid=admin,ou=old,dc=example,dc=com"
    session.add(existing_admin)
    session.commit()
    session.expunge_all()  # Load the account again, as a new request does.
    ldap_user(ldap_client, "admin", "new@example.com")

    success, message = handle_ldap_login("admin", "password123")

    assert success is True
    assert message == "Login successful"
    admin = AdminAccount.query.filter_by(username="admin").one()
    assert admin.external_id == "uid=admin,ou=people,dc=example,dc=com"


def test_ldap_admin_login_disabled(session):
    success, message = handle_ldap_login("admin", "password123")

    assert success is False
    assert "not enabled" in message


def test_ldap_admin_login_bind_not_allowed(session, ldap_config):
    ldap_config.allow_admin_bind = False
    session.commit()

    success, message = handle_ldap_login("admin", "password123")

    assert success is False
    assert "not allowed" in message


@pytest.mark.parametrize(
    ("authenticated", "status"),
    [(True, 302), (False, 200)],
)
def test_login_route_with_ldap(client, ldap_config, ldap_client, authenticated, status):
    ldap_user(ldap_client, "admin", "admin@example.com")
    if not authenticated:
        ldap_client.authenticate_user.return_value = (False, {})

    response = client.post(
        "/login",
        data={"username": "admin", "password": "secret", "auth_method": "ldap"},
    )

    assert response.status_code == status
    body = response.get_data(as_text=True)
    assert ("Invalid LDAP credentials" in body) is not authenticated
    with client.session_transaction() as sess:
        assert ("_user_id" in sess) is authenticated


def _signed_in(client) -> bool:
    return client.get("/admin").status_code == 200


def _ldap_sign_in(client, username="admin"):
    return client.post(
        "/login",
        data={"username": username, "password": "secret", "auth_method": "ldap"},
    )


def test_ldap_admin_can_sign_in_a_second_time(app, ldap_config, ldap_client):
    ldap_user(ldap_client, "admin", "admin@example.com")

    for _attempt in (1, 2):
        browser = app.test_client()
        assert _ldap_sign_in(browser).status_code == 302
        assert _signed_in(browser)

    assert AdminAccount.query.filter_by(username="admin").count() == 1


def test_ldap_admin_login_needs_an_admin_group(session, ldap_config, ldap_client):
    ldap_config.admin_group_dn = None
    session.commit()
    ldap_user(ldap_client, "admin", "admin@example.com")

    success, message = handle_ldap_login("admin", "password123")

    assert success is False
    assert "admin group" in message
    assert AdminAccount.query.count() == 0


def test_login_page_explains_the_missing_admin_group(
    client, session, ldap_config, ldap_client
):
    ldap_config.admin_group_dn = None
    session.commit()
    ldap_user(ldap_client, "admin", "admin@example.com")

    response = _ldap_sign_in(client)

    assert response.status_code == 200
    assert b"admin group" in response.data
    assert not _signed_in(client)


def test_ldap_login_never_makes_an_invited_ldap_user_an_admin(
    session, ldap_config, ldap_client
):
    session.add(
        User(
            username="Mallory",
            email="m@example.com",
            token="t",
            code="INV1",
            is_ldap_user=True,
        )
    )
    session.commit()
    ldap_user(ldap_client, "mallory", "m@example.com")

    success, message = handle_ldap_login("mallory", "password123")

    assert success is False
    assert "not authorized as an administrator" in message
    assert AdminAccount.query.count() == 0


def _admin_with_passkey(session) -> AdminAccount:
    admin = AdminAccount(username="admin")
    session.add(admin)
    session.flush()
    session.add(
        WebAuthnCredential(
            admin_account_id=admin.id,
            credential_id=b"credential-1",
            public_key=b"public-key",
            sign_count=0,
            name="Key",
        )
    )
    session.commit()
    return admin


def test_ldap_sign_in_of_an_admin_with_a_passkey_needs_the_passkey(
    client, session, ldap_config, ldap_client
):
    admin = _admin_with_passkey(session)
    ldap_user(ldap_client, "admin", "admin@example.com")

    response = client.post(
        "/login",
        data={
            "username": "admin",
            "password": "secret",
            "auth_method": "ldap",
            "remember": "on",
        },
    )

    assert response.status_code == 200
    assert b'id="back-to-login"' in response.data  # the 2FA page
    assert not _signed_in(client)
    with client.session_transaction() as sess:
        assert sess["pending_2fa_user_id"] == admin.id
        assert sess["pending_2fa_remember"] is True


def test_ldap_sign_in_with_a_passkey_ends_after_the_passkey_step(
    client, session, ldap_config, ldap_client
):
    _admin_with_passkey(session)
    ldap_user(ldap_client, "admin", "admin@example.com")
    assert _ldap_sign_in(client).status_code == 200

    response, _verify = _passkey_assertion(client)
    assert response.status_code == 200

    assert client.post("/complete-2fa").status_code == 302
    assert _signed_in(client)


def test_ldap_settings_need_a_group_for_admin_login(admin_client, session):
    response = admin_client.post(
        "/settings/ldap",
        data={
            "enabled": "y",
            "server_url": "ldap://ldap.example.com:389",
            "user_base_dn": "ou=people,dc=example,dc=com",
            "user_search_filter": "(uid={username})",
            "user_object_class": "inetOrgPerson",
            "username_attribute": "uid",
            "email_attribute": "mail",
            "allow_admin_bind": "y",
            "admin_group_dn": "",
        },
    )

    assert response.status_code == 200
    assert b"Choose an admin group" in response.data
    assert LDAPConfiguration.query.count() == 0
