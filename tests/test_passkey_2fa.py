"""Passkey second factor for admin accounts.

For an account with a passkey, the correct password only starts the sign-in.
/complete-2fa signs the admin in only when the session also holds a fresh,
verified passkey assertion for that same account.
"""

import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.models import AdminAccount, WebAuthnCredential

CREDENTIAL_ID = b"credential-1"
RP_CONFIG = ("localhost", "Wizarr", "https://localhost")
PENDING_KEYS = (
    "pending_2fa_user_id",
    "pending_2fa_remember",
    "pending_2fa_at",
    "webauthn_2fa_verified",
)


@pytest.fixture
def passkey_admin(admin_user, session):
    session.add(
        WebAuthnCredential(
            admin_account_id=admin_user.id,
            credential_id=CREDENTIAL_ID,
            public_key=b"public-key",
            sign_count=0,
            name="Key",
        )
    )
    session.commit()
    return admin_user


def _sign_in_with_password(client):
    response = client.post(
        "/login", data={"username": "testadmin", "password": "TestPass123"}
    )
    assert response.status_code == 200
    assert b'id="back-to-login"' in response.data  # the 2FA page
    assert client.get("/admin").status_code == 302
    return response


def _passkey_assertion(client, credential_id=CREDENTIAL_ID, verify_error=None):
    """Run the WebAuthn begin and complete steps with a mocked verification."""
    verify_kwargs = (
        {"side_effect": verify_error}
        if verify_error
        else {"return_value": SimpleNamespace(new_sign_count=1)}
    )
    with (
        patch("app.blueprints.webauthn.routes.get_rp_config", return_value=RP_CONFIG),
        patch(
            "app.blueprints.webauthn.routes.parse_authentication_credential_json",
            return_value=SimpleNamespace(raw_id=credential_id),
        ),
        patch(
            "app.blueprints.webauthn.routes.verify_authentication_response",
            **verify_kwargs,
        ) as verify,
    ):
        assert client.post("/webauthn/authenticate/begin", json={}).status_code == 200
        response = client.post(
            "/webauthn/authenticate/complete", json={"credential": {}}
        )
    return response, verify


def _assert_signed_out(client):
    assert client.get("/admin").status_code == 302
    with client.session_transaction() as sess:
        assert "_user_id" not in sess
        for key in PENDING_KEYS:
            assert key not in sess


def test_password_alone_does_not_complete_sign_in(client, passkey_admin):
    _sign_in_with_password(client)

    response = client.post("/complete-2fa")

    assert response.status_code == 401
    _assert_signed_out(client)


def test_stale_passkey_proof_is_rejected(client, passkey_admin):
    _sign_in_with_password(client)
    with client.session_transaction() as sess:
        sess["webauthn_2fa_verified"] = {
            "user_id": passkey_admin.id,
            "at": time.time() - 3600,
        }

    assert client.post("/complete-2fa").status_code == 401
    _assert_signed_out(client)


def test_passkey_proof_must_match_the_pending_account(client, passkey_admin, session):
    other = AdminAccount(username="other", password_hash=passkey_admin.password_hash)
    session.add(other)
    session.commit()
    _sign_in_with_password(client)
    with client.session_transaction() as sess:
        sess["webauthn_2fa_verified"] = {"user_id": other.id, "at": time.time()}

    assert client.post("/complete-2fa").status_code == 401
    _assert_signed_out(client)


def test_expired_pending_sign_in_is_rejected(client, passkey_admin):
    _sign_in_with_password(client)
    with client.session_transaction() as sess:
        sess["pending_2fa_at"] = time.time() - 3600
        sess["webauthn_2fa_verified"] = {
            "user_id": passkey_admin.id,
            "at": time.time(),
        }

    assert client.post("/complete-2fa").status_code == 401
    _assert_signed_out(client)


def test_verified_passkey_completes_sign_in(client, passkey_admin):
    _sign_in_with_password(client)
    session_cookie = client.get_cookie("session").value

    response, verify = _passkey_assertion(client)

    assert response.status_code == 200
    assert response.get_json() == {"verified": True, "redirect": "/complete-2fa"}
    verify.assert_called_once()
    assert client.get("/admin").status_code == 302  # not signed in yet

    response = client.post("/complete-2fa")

    assert response.status_code == 302
    assert response.headers["Location"] == "/"
    assert client.get("/admin").status_code == 200
    assert client.get_cookie("session").value != session_cookie
    with client.session_transaction() as sess:
        assert sess["_user_id"] == passkey_admin.get_id()
        for key in PENDING_KEYS:
            assert key not in sess


def test_failed_passkey_assertion_ends_pending_sign_in(client, passkey_admin):
    _sign_in_with_password(client)

    response, _ = _passkey_assertion(client, verify_error=ValueError("bad"))

    assert response.status_code == 400
    assert client.post("/complete-2fa").status_code == 401
    _assert_signed_out(client)


def test_passkey_of_a_different_account_ends_pending_sign_in(
    client, passkey_admin, session
):
    other = AdminAccount(username="other", password_hash=passkey_admin.password_hash)
    session.add(other)
    session.flush()
    session.add(
        WebAuthnCredential(
            admin_account_id=other.id,
            credential_id=b"credential-2",
            public_key=b"public-key",
            sign_count=0,
            name="Other key",
        )
    )
    session.commit()
    _sign_in_with_password(client)

    response, verify = _passkey_assertion(client, credential_id=b"credential-2")

    assert response.status_code == 403
    verify.assert_not_called()
    assert client.post("/complete-2fa").status_code == 401
    _assert_signed_out(client)


def test_back_to_login_ends_pending_sign_in(client, passkey_admin):
    _sign_in_with_password(client)

    assert client.get("/login").status_code == 200

    with client.session_transaction() as sess:
        for key in PENDING_KEYS:
            assert key not in sess


def test_usernameless_passkey_sign_in_still_works(client, passkey_admin):
    response, verify = _passkey_assertion(client)

    assert response.status_code == 200
    assert response.get_json() == {"verified": True, "redirect": "/admin"}
    verify.assert_called_once()
    assert client.get("/admin").status_code == 200
    with client.session_transaction() as sess:
        assert sess["_user_id"] == passkey_admin.get_id()
        assert "webauthn_2fa_verified" not in sess
