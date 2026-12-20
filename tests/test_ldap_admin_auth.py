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


# ── One directory identity is one admin account ──────────────────────────


def test_ldap_sign_in_with_other_letter_case_needs_the_passkey(
    client, session, ldap_config, ldap_client
):
    """A sign-in as 'ADMIN' uses the account 'admin' and its passkey step."""
    admin = _admin_with_passkey(session)
    session.add(User(username="admin", email="a@example.com", token="t", code="C1"))
    session.commit()
    ldap_user(ldap_client, "admin", "admin@example.com")

    response = _ldap_sign_in(client, username="ADMIN")

    assert response.status_code == 200
    assert b'id="back-to-login"' in response.data  # the 2FA page
    assert not _signed_in(client)
    with client.session_transaction() as sess:
        assert sess["pending_2fa_user_id"] == admin.id
    assert AdminAccount.query.count() == 1


def test_ldap_sign_in_finds_the_account_by_its_directory_dn(
    session, ldap_config, ldap_client
):
    """An account that an earlier sign-in linked to the DN keeps its name."""
    admin = AdminAccount(
        username="jdoe@example.com",
        external_id="UID=jdoe,ou=people,dc=example,dc=com",
    )
    session.add(admin)
    session.commit()
    ldap_user(ldap_client, "jdoe", "jdoe@example.com")

    success, _message = handle_ldap_login("JDoe@Example.com", "password123")

    assert success is True
    assert AdminAccount.query.count() == 1
    assert AdminAccount.query.one().username == "jdoe@example.com"


def test_new_ldap_admin_gets_the_username_of_the_directory(
    session, ldap_config, ldap_client
):
    ldap_user(ldap_client, "jdoe", "jdoe@example.com")

    success, _message = handle_ldap_login("JDOE", "password123")

    assert success is True
    assert [a.username for a in AdminAccount.query.all()] == ["jdoe"]


def test_ldap_sign_in_with_duplicate_accounts_uses_the_one_with_a_passkey(
    client, session, ldap_config, ldap_client, caplog
):
    """Duplicate rows stay. The sign-in uses the account with the passkey."""
    dn = "uid=admin,ou=people,dc=example,dc=com"
    duplicate = AdminAccount(username="ADMIN", external_id=dn)
    session.add(duplicate)
    session.commit()
    admin = _admin_with_passkey(session)
    ldap_user(ldap_client, "admin", "admin@example.com")

    response = _ldap_sign_in(client, username="ADMIN")

    assert b'id="back-to-login"' in response.data  # the 2FA page
    assert not _signed_in(client)
    with client.session_transaction() as sess:
        assert sess["pending_2fa_user_id"] == admin.id
    assert AdminAccount.query.count() == 2
    assert f"{duplicate.id}" in caplog.text
    assert f"{admin.id}" in caplog.text


def test_ldap_sign_in_with_duplicate_accounts_without_passkey_uses_the_oldest(
    session, ldap_config, ldap_client
):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    newer = AdminAccount(username="ADMIN", created_at=now)
    older = AdminAccount(username="admin", created_at=now - timedelta(days=1))
    session.add_all([newer, older])
    session.commit()
    older_id = older.id
    ldap_user(ldap_client, "admin", "admin@example.com")

    with patch("app.blueprints.auth.ldap_auth.sign_in") as login:
        success, _message = handle_ldap_login("Admin", "password123")

    assert success is True
    assert login.call_args.args[0].id == older_id
    assert AdminAccount.query.count() == 2


# ── All forms of one name are one directory user ─────────────────────────

DN = "uid=admin,ou=people,dc=example,dc=com"
NAME_FORMS = [
    "ADMIN",
    "admin ",
    " admin",
    "admin\u00a0",  # no-break space
    "\uff41\uff44\uff4d\uff49\uff4e",  # fullwidth "admin"
    "adm\u0131n",  # dotless i
    "ADM\u0130N",  # capital I with dot
]


def _directory(client, attrs):
    client.authenticate_user.return_value = (True, attrs)
    client.get_user_groups.return_value = [
        {"dn": "cn=admins,ou=groups,dc=example,dc=com", "cn": "admins"}
    ]


def _assert_passkey_step_of(client, admin) -> None:
    assert not _signed_in(client)
    with client.session_transaction() as sess:
        assert sess.get("pending_2fa_user_id") == admin.id
    assert [a.username for a in AdminAccount.query.all()] == ["admin"]


@pytest.mark.parametrize("typed", NAME_FORMS)
@pytest.mark.parametrize(
    "attrs",
    [{"dn": DN, "uid": "admin"}, {"dn": DN}, {"dn": DN, "uid": None}],
    ids=["uid", "no uid", "empty uid"],
)
def test_ldap_sign_in_with_a_normalized_name_needs_the_passkey(
    client, session, ldap_config, ldap_client, typed, attrs
):
    """The directory decides the name: the uid, else the first RDN of the DN."""
    admin = _admin_with_passkey(session)
    _directory(ldap_client, attrs)

    _ldap_sign_in(client, username=typed)

    _assert_passkey_step_of(client, admin)


def test_ldap_sign_in_uses_the_first_value_of_a_multi_valued_uid(
    client, session, ldap_config
):
    from types import SimpleNamespace

    from app.services.ldap.client import LDAPClient

    connection = SimpleNamespace(
        entries=[
            SimpleNamespace(
                uid=SimpleNamespace(value=["admin", "administrator"]),
                mail=SimpleNamespace(value="admin@example.com"),
            )
        ],
        search=lambda **_kwargs: True,
    )

    directory = LDAPClient.__new__(LDAPClient)
    directory.config = ldap_config
    attrs = directory._fetch_user_attributes(connection, DN)
    assert attrs["uid"] == "admin"
    admin = _admin_with_passkey(session)

    with patch("app.blueprints.auth.ldap_auth.LDAPClient") as client_class:
        _directory(client_class.return_value, attrs)
        _ldap_sign_in(client, username="admin ")

    _assert_passkey_step_of(client, admin)


@pytest.mark.parametrize(
    "dn",
    ["uid=,ou=people,dc=example,dc=com", "cn=Doe\\, Jane,ou=people,dc=example,dc=com"],
    ids=["empty RDN value", "escaped RDN value"],
)
def test_ldap_sign_in_without_a_directory_name_is_refused(
    session, ldap_config, ldap_client, dn
):
    _directory(ldap_client, {"dn": dn})

    success, message = handle_ldap_login("jane", "password123")

    assert success is False
    assert "name" in message
    assert AdminAccount.query.count() == 0


@pytest.mark.parametrize(
    ("attrs", "stored"),
    [
        ({"dn": DN, "uid": "\uff41\uff44\uff4d\uff49\uff4e"}, "admin"),
        ({"dn": "uid=JDoe,ou=people,dc=example,dc=com"}, "JDoe"),
        ({"dn": DN, "uid": " admin "}, "admin"),
    ],
)
def test_new_ldap_admin_gets_the_normalized_directory_name(
    session, ldap_config, ldap_client, attrs, stored
):
    _directory(ldap_client, attrs)

    success, _message = handle_ldap_login("typed-name", "password123")

    assert success is True
    assert [a.username for a in AdminAccount.query.all()] == [stored]


# ── The directory name and the DN decide the account ─────────────────────

DIRECTORY_NAMES = [
    # Each case: the attributes of the entry, its DN and the expected name.
    ({"uid": "admin"}, "uid=x,ou=p", "admin"),
    ({"uid": ["Admin ", "other"]}, "uid=x,ou=p", "Admin"),
    ({"uid": []}, "uid=admin,ou=p", "admin"),
    ({"uid": 5}, "uid=x,ou=p", "5"),
    ({}, "uid=admin,ou=people,dc=example,dc=com", "admin"),
    ({}, "UID=Admin ,ou=p", "Admin"),
    ({}, "uid=\uff41\uff44\uff4d\uff49\uff4e,ou=p", "admin"),
    ({}, "uid=admin+cn=John Smith,ou=p", "admin"),
    # Only the first value of the first RDN, and only of the username type.
    ({}, "cn=John Smith+uid=admin,ou=p", ""),
    ({}, "cn=admin,ou=p", ""),
    ({"uid": None}, "ou=admin,dc=example", ""),
    # Only a plain value: no escape, no quotes, no hex form.
    ({}, "cn=Smith\\, John,ou=p", ""),
    ({}, "uid=ad\\+min,ou=p", ""),
    ({}, "uid=\\61dmin,ou=p", ""),
    ({}, "uid=#0461646d696e,ou=p", ""),
    ({}, 'uid="admin",ou=p', ""),
    ({}, "uid=admin\\ ,ou=p", ""),
    ({}, "not a dn", ""),
    ({}, "", ""),
]


@pytest.mark.parametrize(("attrs", "dn", "expected"), DIRECTORY_NAMES)
def test_directory_name(attrs, dn, expected):
    from app.blueprints.auth.ldap_auth import _directory_name

    assert _directory_name(attrs, "uid", dn) == expected


def test_ldap_sign_in_of_a_dn_linked_account_needs_no_directory_name(
    client, session, ldap_config, ldap_client
):
    """Active Directory: no uid attribute, and an RDN with an escaped comma."""
    dn = "CN=Smith\\, John,OU=people,DC=example,DC=com"
    account = AdminAccount(username="jsmith", external_id=dn)
    session.add(account)
    session.commit()
    _directory(ldap_client, {"dn": dn})

    assert _ldap_sign_in(client, username="jsmith").status_code == 302

    assert _signed_in(client)
    with client.session_transaction() as sess:
        assert sess["_user_id"].startswith(f"{account.id}:")


def test_ldap_rdn_of_another_attribute_does_not_name_the_user(
    client, session, ldap_config, ldap_client
):
    """The username attribute is uid. The DN starts with cn=admin."""
    local = AdminAccount(username="admin")
    session.add(local)
    session.commit()
    _directory(ldap_client, {"dn": "cn=admin,ou=people,dc=example,dc=com"})

    response = _ldap_sign_in(client, username="mallory")

    assert b"The directory entry has no username" in response.data
    assert not _signed_in(client)
    assert [a.username for a in AdminAccount.query.all()] == ["admin"]


def test_ldap_sign_in_uses_the_directory_name_not_the_typed_name(
    client, session, ldap_config, ldap_client
):
    """A search filter can find the entry of "mallory" for the text "root"."""
    root = AdminAccount(username="root")
    root.set_password("LocalPass123")
    session.add(root)
    session.commit()
    root_id = root.id
    _directory(
        ldap_client,
        {"dn": "uid=mallory,ou=people,dc=example,dc=com", "uid": "mallory"},
    )

    _ldap_sign_in(client, username="root")

    session.expire_all()
    with client.session_transaction() as sess:
        assert not sess["_user_id"].startswith(f"{root_id}:")
    assert session.get(AdminAccount, root_id).external_id is None
    assert sorted(a.username for a in AdminAccount.query.all()) == ["mallory", "root"]


def test_ldap_invited_user_check_uses_the_directory_name(
    session, ldap_config, ldap_client
):
    session.add(
        User(
            username="root",
            email="r@example.com",
            token="t",
            code="I1",
            is_ldap_user=True,
        )
    )
    session.commit()
    _directory(
        ldap_client,
        {"dn": "uid=mallory,ou=people,dc=example,dc=com", "uid": "mallory"},
    )

    success, _message = handle_ldap_login("root", "password123")

    assert success is True
    assert [a.username for a in AdminAccount.query.all()] == ["mallory"]
