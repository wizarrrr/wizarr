"""Admin sessions end when the account's credentials change.

The session identity of an AdminAccount holds a session token. A password
change, a passkey reset or removal, or the deletion of the account ends the
other sessions and remember cookies of that account. The browser that made
the change stays signed in.
"""

from unittest.mock import patch

import pytest
from flask_migrate import upgrade
from sqlalchemy import create_engine, text

from app import create_app
from app.config import BaseConfig
from app.models import AdminAccount, WebAuthnCredential
from tests.test_ldap_admin_auth import ldap_config, ldap_user  # noqa: F401

PASSWORD = "TestPass123"
NEW_PASSWORD = "NewStrongerPass456"
REVISION = "20261201_admin_session_token"


def _browser(app, username="testadmin", password=PASSWORD, *, remember=False):
    """A browser that signed in with the login form."""
    browser = app.test_client()
    data = {"username": username, "password": password}
    if remember:
        data["remember"] = "on"
    assert browser.post("/login", data=data).status_code == 302
    assert browser.get("/admin").status_code == 200
    return browser


def _browser_for(app, account):
    """A browser with a session for the account, as after a passkey sign-in."""
    browser = app.test_client()
    with browser.session_transaction() as sess:
        sess["_user_id"] = account.get_id()
        sess["_fresh"] = True
    assert browser.get("/admin").status_code == 200
    return browser


def _restart(browser):
    """Remove the session cookie and keep the remember cookie."""
    browser.delete_cookie("session")
    return browser


def _signed_in(browser):
    return browser.get("/admin").status_code == 200


def _admin(session, username, *, password=PASSWORD):
    account = AdminAccount(username=username)
    if password:
        account.set_password(password)
    session.add(account)
    session.commit()
    return account


def test_password_change_ends_the_other_sessions(app, admin_user):
    changer = _browser(app, remember=True)
    other = _browser(app)
    other_remembered = _browser(app, remember=True)

    response = changer.post(
        "/profile/change-password",
        data={
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
    )

    assert b"Password changed successfully" in response.data
    assert _signed_in(changer)
    assert _signed_in(_restart(changer))
    assert not _signed_in(other)
    assert not _signed_in(_restart(other_remembered))


def test_password_set_by_another_admin_ends_the_sessions(app, session, admin_user):
    _admin(session, "second")
    target = _browser(app, "second", remember=True)
    editor = _browser(app)
    account = AdminAccount.query.filter_by(username="second").one()

    editor.post(
        f"/settings/admins/{account.id}/edit",
        data={"username": "second", "password": NEW_PASSWORD, "confirm": NEW_PASSWORD},
    )

    assert _signed_in(editor)
    assert not _signed_in(target)
    assert not _signed_in(_restart(target))


def test_own_edit_keeps_this_session(app, admin_user):
    browser = _browser(app, remember=True)
    other = _browser(app)

    browser.post(
        f"/settings/admins/{admin_user.id}/edit",
        data={
            "username": "testadmin",
            "password": NEW_PASSWORD,
            "confirm": NEW_PASSWORD,
        },
    )

    assert _signed_in(browser)
    assert _signed_in(_restart(browser))
    assert not _signed_in(other)


def test_session_of_a_deleted_account_does_not_carry_over_to_a_new_one(
    app, session, admin_user
):
    deleted = _admin(session, "leaver")
    deleted_id = deleted.id
    leaver = _browser(app, "leaver", remember=True)
    editor = _browser(app)

    editor.delete(f"/settings/admins/?delete={deleted_id}")
    # SQLite gives the highest free id again to the next account.
    newcomer = _admin(session, "newcomer")
    assert newcomer.id == deleted_id

    assert not _signed_in(leaver)
    assert not _signed_in(_restart(leaver))


def test_passkey_reset_ends_the_sessions_of_a_passkey_only_account(
    app, session, admin_user
):
    account = _admin(session, "passkeyonly", password=None)
    session.add(
        WebAuthnCredential(
            admin_account_id=account.id,
            credential_id=b"credential-1",
            public_key=b"public-key",
            sign_count=0,
            name="Key",
        )
    )
    session.commit()
    target = _browser_for(app, account)
    editor = _browser(app)

    editor.post(f"/settings/admins/{account.id}/reset-passkeys")

    assert _signed_in(editor)
    assert not _signed_in(target)


def test_removing_own_passkey_ends_only_the_other_sessions(app, session, admin_user):
    credential = WebAuthnCredential(
        admin_account_id=admin_user.id,
        credential_id=b"credential-1",
        public_key=b"public-key",
        sign_count=0,
        name="Key",
    )
    session.add(credential)
    session.commit()
    browser = _browser_for(app, admin_user)
    other = _browser_for(app, admin_user)

    assert browser.delete(f"/webauthn/credentials/{credential.id}").status_code == 200

    assert _signed_in(browser)
    assert not _signed_in(other)


@pytest.mark.usefixtures("ldap_config")
def test_ldap_admin_session_ends_when_another_admin_sets_a_password(
    app, session, admin_user
):
    ldap_browser = app.test_client()
    with patch("app.blueprints.auth.ldap_auth.LDAPClient") as client_class:
        ldap_user(client_class.return_value, "ldapadmin", "ldap@example.com")
        response = ldap_browser.post(
            "/login",
            data={"username": "ldapadmin", "password": "secret", "auth_method": "ldap"},
        )
    assert response.status_code == 302
    assert _signed_in(ldap_browser)
    account = AdminAccount.query.filter_by(username="ldapadmin").one()
    editor = _browser(app)

    editor.post(
        f"/settings/admins/{account.id}/edit",
        data={
            "username": "ldapadmin",
            "password": NEW_PASSWORD,
            "confirm": NEW_PASSWORD,
        },
    )

    assert not _signed_in(ldap_browser)


def test_session_identity_from_before_the_upgrade_is_refused(client, admin_user):
    with client.session_transaction() as sess:
        sess["_user_id"] = str(admin_user.id)
        sess["_fresh"] = True

    assert not _signed_in(client)


@pytest.fixture
def engine(tmp_path):
    """Give a new database at the revision before the migration."""
    db_url = f"sqlite:///{tmp_path / 'migration.db'}"

    class Config(BaseConfig):
        TESTING = True
        SQLALCHEMY_DATABASE_URI = db_url

    app = create_app(Config)  # type: ignore[arg-type]
    engine = create_engine(db_url)
    with app.app_context():
        upgrade(revision=f"{REVISION}-1")
        yield engine
    engine.dispose()


def test_migration_gives_each_account_its_own_session_token(engine):
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO admin_account (username, password_hash, created_at,"
                " auth_source) VALUES ('one', 'x', '2026-01-01', 'local'),"
                " ('two', NULL, '2026-01-01', 'local')"
            )
        )

    upgrade(revision=REVISION)

    with engine.connect() as conn:
        tokens = [
            row[0]
            for row in conn.execute(text("SELECT session_token FROM admin_account"))
        ]
    assert len(tokens) == 2
    assert all(tokens)
    assert tokens[0] != tokens[1]
