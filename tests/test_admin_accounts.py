import pytest


def test_admin_login(client, admin_user):
    """POST /login authenticates an AdminAccount and redirects home."""
    resp = client.post(
        "/login", data={"username": "testadmin", "password": "TestPass123"}
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/")


def test_admin_password_change_uses_configured_policy(
    admin_client, session, admin_user
):
    from app.models import Settings

    session.add(Settings(key="password_min_length", value="20"))
    session.add(Settings(key="password_require_uppercase", value="true"))
    session.commit()
    password = "short but valid"

    response = admin_client.post(
        "/profile/change-password",
        data={
            "current_password": "TestPass123",
            "new_password": password,
            "confirm_password": password,
        },
    )

    assert b'<ul class="list-disc ps-5">' in response.data
    assert b"<li>At least 20 characters</li>" in response.data
    assert b"<li>At least one uppercase letter</li>" in response.data
    assert b'id="new-password-help" hx-swap-oob="outerHTML"' in response.data
    assert admin_user.check_password("TestPass123")


def test_admin_create_hides_policy_help_when_password_is_invalid(admin_client):
    response = admin_client.post(
        "/settings/admins/create",
        data={
            "username": "policy-admin",
            "password": "short",
            "confirm": "short",
        },
    )

    assert b'<ul id="create-admin-password-error"' in response.data
    assert b"<li>At least 15 characters</li>" in response.data
    assert b'id="create-admin-password-help"' not in response.data


def test_admin_login_rejects_a_wrong_password(client, admin_user):
    resp = client.post("/login", data={"username": "testadmin", "password": "Wrong"})
    assert resp.status_code == 200
    assert "Invalid username or password" in resp.get_data(as_text=True)


def test_head_login_does_not_log_auth_fail(client, caplog):
    """HEAD /login (used by uptime checks) must not be treated as a failed login attempt."""
    resp = client.head("/login")
    assert resp.status_code == 200
    assert "AUTH FAIL" not in caplog.text


def test_admin_login_accepts_the_username_in_other_letter_case(client, admin_user):
    resp = client.post(
        "/login", data={"username": "TestAdmin", "password": "TestPass123"}
    )
    assert resp.status_code == 302
    assert client.get("/admin").status_code == 200


def test_login_in_other_letter_case_needs_the_passkey(client, session, admin_user):
    from app.models import WebAuthnCredential

    session.add(
        WebAuthnCredential(
            admin_account_id=admin_user.id,
            credential_id=b"credential-1",
            public_key=b"public-key",
            sign_count=0,
            name="Key",
        )
    )
    session.commit()

    resp = client.post(
        "/login", data={"username": "TESTADMIN", "password": "TestPass123"}
    )

    assert resp.status_code == 200
    assert b'id="back-to-login"' in resp.data  # the 2FA page
    assert client.get("/admin").status_code != 200


def test_each_duplicate_name_keeps_its_own_password(client, session, admin_user):
    from app.models import AdminAccount

    other = AdminAccount(username="TESTADMIN")
    other.set_password("OtherPass456")
    session.add(other)
    session.commit()

    resp = client.post(
        "/login", data={"username": "TESTADMIN", "password": "OtherPass456"}
    )

    assert resp.status_code == 302
    with client.session_transaction() as sess:
        assert sess["_user_id"].startswith(f"{other.id}:")


def test_new_admin_cannot_take_a_name_in_other_letter_case(
    admin_client, session, admin_user
):
    from app.models import AdminAccount

    resp = admin_client.post(
        "/settings/admins/create",
        data={
            "username": "TestAdmin",
            "password": "StrongPassw0rd1234",
            "confirm": "StrongPassw0rd1234",
        },
    )

    assert b"Username already exists" in resp.data
    assert AdminAccount.query.count() == 1


def test_rename_cannot_take_a_name_in_other_letter_case(
    admin_client, session, admin_user
):
    from app.models import AdminAccount

    other = AdminAccount(username="other")
    session.add(other)
    session.commit()

    taken = admin_client.post(
        f"/settings/admins/{other.id}/edit", data={"username": "TESTADMIN"}
    )
    own = admin_client.post(
        f"/settings/admins/{admin_user.id}/edit", data={"username": "TestAdmin"}
    )

    assert b"Username already taken" in taken.data
    assert own.status_code == 302
    assert session.get(AdminAccount, other.id).username == "other"
    assert session.get(AdminAccount, admin_user.id).username == "TestAdmin"


@pytest.mark.parametrize(
    ("stored", "typed", "same"),
    [
        ("Stra\u00dfe", "strasse", True),
        ("strasse", "STRASSE", True),
        ("sam", "\u017fam", True),  # long s
        ("kate", "\u212aate", True),  # Kelvin sign
        ("admin", "admin\u00a0", True),  # no-break space
        ("admin", "\uff41\uff44\uff4d\uff49\uff4e", True),  # fullwidth
        ("admin", "adm\u0131n", False),  # dotless i is another letter
        ("admin", "ADM\u0130N", False),  # so is capital I with dot
    ],
)
def test_admin_login_compares_normalized_names(client, session, stored, typed, same):
    from app.models import AdminAccount

    account = AdminAccount(username=stored)
    account.set_password("LocalPass123")
    session.add(account)
    session.commit()

    client.post("/login", data={"username": typed, "password": "LocalPass123"})

    assert (client.get("/admin").status_code == 200) is same


@pytest.mark.parametrize(
    "new", ["ADMIN", " admin", "\uff41\uff44\uff4d\uff49\uff4e", "\u212adm"]
)
def test_new_admin_name_is_compared_in_normalized_form(admin_client, session, new):
    from app.models import AdminAccount

    session.add_all([AdminAccount(username="admin"), AdminAccount(username="kdm")])
    session.commit()

    resp = admin_client.post(
        "/settings/admins/create",
        data={
            "username": new,
            "password": "StrongPassw0rd1234",
            "confirm": "StrongPassw0rd1234",
        },
    )

    assert b"Username already exists" in resp.data
    assert AdminAccount.query.count() == 3


def test_new_admin_name_is_stored_normalized(admin_client, session):
    from app.models import AdminAccount

    admin_client.post(
        "/settings/admins/create",
        data={
            "username": "\uff4e\uff45\uff57",  # fullwidth "new"
            "password": "StrongPassw0rd1234",
            "confirm": "StrongPassw0rd1234",
        },
    )

    assert AdminAccount.query.filter_by(username="new").count() == 1


# ── Duplicate accounts ───────────────────────────────────────────────────


def _duplicates(session):
    from app.models import AdminAccount

    dn = "uid=admin,ou=people,dc=example,dc=com"
    admin = AdminAccount(username="admin")
    admin.set_password("LocalPass123")
    upper = AdminAccount(username="ADMIN", external_id=dn)
    upper.set_password("DupPass12345")
    linked = AdminAccount(username="directory-admin", external_id=dn.upper())
    session.add_all([admin, upper, linked])
    session.commit()
    return admin, upper, linked


def test_dashboard_lists_duplicate_admin_accounts(admin_client, session, admin_user):
    admin, upper, linked = _duplicates(session)

    html = admin_client.get("/admin").get_data(as_text=True)

    assert 'id="duplicate-admins-notice"' in html
    for account in (admin, upper, linked):
        assert f"{account.username} (#{account.id})" in html
    assert f"testadmin (#{admin_user.id})" not in html


def test_dashboard_has_no_duplicate_notice_without_duplicates(admin_client):
    html = admin_client.get("/admin").get_data(as_text=True)

    assert 'id="duplicate-admins-notice"' not in html


def test_password_sign_in_to_a_duplicate_logs_a_warning(client, session, caplog):
    _admin, upper, _linked = _duplicates(session)

    client.post("/login", data={"username": "ADMIN", "password": "DupPass12345"})

    assert client.get("/admin").status_code == 200  # its own password works
    assert any(
        "one sign-in identity" in m and str(upper.id) in m for m in caplog.messages
    )
