"""The legacy single-admin sign-in (Settings rows) no longer exists.

Before AdminAccount, the admin credentials were the Settings rows
``admin_username`` and ``admin_password``. A migration copied them into
AdminAccount. Only AdminAccount passwords sign an admin in now, and the
legacy ``"admin"`` session identity works only in the modes that sign in
without a Wizarr account (DISABLE_BUILTIN_AUTH and Cloudflare Access).
"""

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import create_engine, text
from werkzeug.security import check_password_hash, generate_password_hash

from app import create_app
from app.config import BaseConfig
from app.models import AdminAccount, Settings, WebAuthnCredential
from tests.test_cloudflare_access_auth import (  # noqa: F401 (fixture)
    _headers,
    _token,
    access_mode,
)

SETUP_PASSWORD = "SetupPassword123"
NEW_PASSWORD = "ChangedPassword456"
REVISION = "20261201_clear_legacy_admin_password"


def _set_up_admin(client):
    response = client.post(
        "/setup/",
        data={
            "username": "owner",
            "password": SETUP_PASSWORD,
            "confirm": SETUP_PASSWORD,
        },
    )
    assert response.status_code == 302
    assert client.get("/admin").status_code == 200


def _sign_in(client, password):
    return client.post("/login", data={"username": "owner", "password": password})


def test_setup_does_not_store_the_password_in_settings(client, session):
    _set_up_admin(client)

    assert Settings.query.filter_by(key="admin_username").one().value == "owner"
    legacy = Settings.query.filter_by(key="admin_password").first()
    assert legacy is None or legacy.value is None


def test_setup_password_stops_working_after_a_password_change(client, session):
    _set_up_admin(client)
    response = client.post(
        "/profile/change-password",
        data={
            "current_password": SETUP_PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
    )
    assert b"Password changed successfully" in response.data
    client.post("/logout")

    _sign_in(client, SETUP_PASSWORD)

    assert client.get("/admin").status_code == 302

    _sign_in(client, NEW_PASSWORD)

    assert client.get("/admin").status_code == 200


def test_setup_password_stops_working_after_the_account_is_deleted(client, session):
    _set_up_admin(client)
    client.post("/logout")
    AdminAccount.query.delete()
    session.commit()

    _sign_in(client, SETUP_PASSWORD)

    assert client.get("/admin").status_code == 302


def test_old_password_cannot_skip_the_passkey(client, session):
    _set_up_admin(client)
    account = AdminAccount.query.filter_by(username="owner").one()
    session.add(
        WebAuthnCredential(
            admin_account_id=account.id,
            credential_id=b"credential-1",
            public_key=b"public-key",
            sign_count=0,
            name="Key",
        )
    )
    account.set_password(NEW_PASSWORD)
    session.commit()
    client.post("/logout")

    _sign_in(client, SETUP_PASSWORD)

    assert client.get("/admin").status_code == 302


def test_legacy_session_identity_is_refused(client, admin_user):
    with client.session_transaction() as sess:
        sess["_user_id"] = "admin"
        sess["_fresh"] = True

    assert client.get("/admin").status_code == 302


def test_legacy_session_identity_works_without_builtin_auth(
    client, session, monkeypatch
):
    monkeypatch.setenv("DISABLE_BUILTIN_AUTH", "true")

    assert client.post("/login").status_code == 302
    assert client.get("/admin").status_code == 200


def test_disable_builtin_auth_still_signs_in_when_admin_accounts_exist(
    client, admin_user, monkeypatch
):
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    monkeypatch.setenv("DISABLE_BUILTIN_AUTH", "true")

    assert client.get("/login").status_code == 302
    assert client.get("/admin").status_code == 200


@pytest.mark.usefixtures("access_mode")
def test_cloudflare_access_still_signs_in_when_admin_accounts_exist(client, admin_user):
    token = _token()

    assert client.get("/login", headers=_headers(token)).status_code == 302
    assert client.get("/admin", headers=_headers(token)).status_code == 200
    assert client.get("/admin").status_code != 200  # no token, no admin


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


def test_migration_removes_the_stored_legacy_password(engine):
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO settings (key, value) VALUES"
                " ('admin_username', 'owner'), ('admin_password', 'scrypt:old')"
            )
        )

    upgrade(revision=REVISION)

    with engine.connect() as conn:
        rows = dict(conn.execute(text("SELECT key, value FROM settings")).all())
    assert rows.get("admin_username") == "owner"
    assert rows.get("admin_password") is None


def _add_admin_account(conn, username):
    conn.execute(
        text(
            "INSERT INTO admin_account (username, password_hash, created_at)"
            " VALUES (:username, 'scrypt:current', '2026-01-01')"
        ),
        {"username": username},
    )


def test_migration_keeps_an_install_that_has_only_the_legacy_admin(engine):
    legacy_hash = generate_password_hash("LegacyPass123", "scrypt")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO settings (key, value) VALUES"
                " ('admin_username', 'owner'), ('admin_password', :hash)"
            ),
            {"hash": legacy_hash},
        )

    upgrade(revision=REVISION)

    with engine.connect() as conn:
        admins = conn.execute(
            text("SELECT username, password_hash FROM admin_account")
        ).all()
        legacy = conn.execute(
            text("SELECT value FROM settings WHERE key = 'admin_password'")
        ).first()
    assert [username for username, _hash in admins] == ["owner"]
    assert check_password_hash(admins[0][1], "LegacyPass123")
    assert legacy is None


def test_migration_adds_no_admin_when_an_admin_account_exists(engine):
    with engine.begin() as conn:
        _add_admin_account(conn, "current")
        conn.execute(
            text(
                "INSERT INTO settings (key, value) VALUES"
                " ('admin_username', 'owner'), ('admin_password', 'scrypt:old')"
            )
        )

    upgrade(revision=REVISION)

    with engine.connect() as conn:
        usernames = conn.execute(text("SELECT username FROM admin_account")).scalars()
        assert list(usernames) == ["current"]


def test_downgrade_leaves_a_legacy_password_that_matches_nothing(engine):
    with engine.begin() as conn:
        _add_admin_account(conn, "current")
        conn.execute(
            text(
                "INSERT INTO settings (key, value) VALUES"
                " ('admin_username', 'current'), ('admin_password', 'scrypt:old')"
            )
        )
    upgrade(revision=REVISION)

    downgrade(revision=f"{REVISION}-1")

    with engine.connect() as conn:
        value = conn.execute(
            text("SELECT value FROM settings WHERE key = 'admin_password'")
        ).scalar_one()
    assert value == ""
    assert not check_password_hash(value, "")
