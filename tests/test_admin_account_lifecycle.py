"""An instance always keeps an admin account, and setup runs only once.

The admin list refuses to delete the last admin account. The setup page
creates an admin account only on a fresh install: when onboarding finished
before and the accounts were removed later, the recovery tool must add one.
"""

from app.models import AdminAccount, ApiKey, Settings, WebAuthnCredential

HTMX = {"HX-Request": "true"}
NEW_ADMIN = {
    "username": "newcomer",
    "password": "NewcomerPassword123",
    "confirm": "NewcomerPassword123",
}


def _second_admin(session, username="second"):
    account = AdminAccount(username=username)
    account.set_password("SecondPass123")
    session.add(account)
    session.commit()
    return account


def test_last_admin_cannot_be_deleted(admin_client, admin_user):
    response = admin_client.delete(
        f"/settings/admins/?delete={admin_user.id}", headers=HTMX
    )

    assert response.status_code == 200
    assert b"You cannot delete the last admin account." in response.data
    assert AdminAccount.query.count() == 1
    assert admin_client.get("/admin").status_code == 200


def test_last_admin_cannot_be_deleted_without_htmx(admin_client, admin_user):
    response = admin_client.delete(f"/settings/admins/?delete={admin_user.id}")

    assert response.status_code == 400
    assert AdminAccount.query.count() == 1


def test_deleting_one_of_two_admins_works(admin_client, session, admin_user):
    second = _second_admin(session)
    second_id = second.id

    response = admin_client.delete(
        f"/settings/admins/?delete={second_id}", headers=HTMX
    )

    assert response.status_code == 200
    assert b"You cannot delete" not in response.data
    assert session.get(AdminAccount, second_id) is None
    assert admin_client.get("/admin").status_code == 200


def test_deleting_own_account_signs_this_browser_out(admin_client, session, admin_user):
    _second_admin(session)

    response = admin_client.delete(
        f"/settings/admins/?delete={admin_user.id}", headers=HTMX
    )

    assert response.headers["HX-Redirect"] == "/login"
    assert AdminAccount.query.count() == 1
    assert admin_client.get("/admin").status_code == 302
    with admin_client.session_transaction() as sess:
        assert "_user_id" not in sess


def test_fresh_install_still_onboards(client, session):
    response = client.post("/setup/", data=NEW_ADMIN)

    assert response.status_code == 302
    assert AdminAccount.query.filter_by(username="newcomer").count() == 1


def test_setup_does_not_create_an_account_after_onboarding(client, session):
    # Onboarding finished before; every admin account was removed later.
    session.add(Settings(key="admin_username", value="owner"))
    session.commit()

    page = client.get("/setup/")
    response = client.post("/setup/", data=NEW_ADMIN)

    assert page.status_code == 403
    assert b"recovery tool" in page.data
    assert response.status_code == 403
    assert AdminAccount.query.count() == 0


def _passkey(session, account, credential_id=b"credential-1"):
    session.add(
        WebAuthnCredential(
            admin_account_id=account.id,
            credential_id=credential_id,
            public_key=b"public-key",
            sign_count=0,
            name="Key",
        )
    )
    session.commit()


def test_admin_with_a_passkey_can_be_deleted(admin_client, session, admin_user):
    second = _second_admin(session)
    second_id = second.id
    _passkey(session, second)

    response = admin_client.delete(
        f"/settings/admins/?delete={second_id}", headers=HTMX
    )

    assert response.status_code == 200
    assert session.get(AdminAccount, second_id) is None
    assert WebAuthnCredential.query.count() == 0


def test_refused_delete_keeps_the_passkeys(admin_client, session, admin_user):
    _passkey(session, admin_user)

    response = admin_client.delete(
        f"/settings/admins/?delete={admin_user.id}", headers=HTMX
    )

    assert b"You cannot delete the last admin account." in response.data
    assert WebAuthnCredential.query.count() == 1


def test_admin_that_owns_api_keys_is_not_deleted(admin_client, session, admin_user):
    second = _second_admin(session)
    second_id = second.id
    session.add(ApiKey(name="Key", key_hash="hash-1", created_by_id=second_id))
    session.commit()

    response = admin_client.delete(
        f"/settings/admins/?delete={second_id}", headers=HTMX
    )

    assert response.status_code == 200
    assert b"still belongs to this admin account" in response.data
    assert session.get(AdminAccount, second_id) is not None
