"""Passkeys keep the relying party of their first verified ceremony.

Without WEBAUTHN_RP_ID and WEBAUTHN_ORIGIN, Wizarr takes the RP ID and origin
from the request (the Host or HX-Current-URL header). The first verified
passkey registration or sign-in stores them. Later passkey requests from
another address are refused, while passkeys exist.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.models import Settings, WebAuthnCredential

# Signed-in requests keep Host: localhost, so that the test client sends the
# session cookie, and change the address with HX-Current-URL.
PUBLIC_URL = {"HX-Current-URL": "https://wizarr.example.com/settings"}
OTHER_HOST_URL = {"HX-Current-URL": "https://other.example.net/settings"}
PUBLIC = {"Host": "wizarr.example.com", "X-Forwarded-Proto": "https"}
OTHER_HOST = {"Host": "other.example.net", "X-Forwarded-Proto": "https"}


@pytest.fixture(autouse=True)
def _no_env_config(monkeypatch):
    monkeypatch.delenv("WEBAUTHN_RP_ID", raising=False)
    monkeypatch.delenv("WEBAUTHN_ORIGIN", raising=False)


def _register(client, headers=PUBLIC_URL, complete_headers=None):
    with (
        patch(
            "app.blueprints.webauthn.routes.parse_registration_credential_json",
            return_value=SimpleNamespace(),
        ),
        patch(
            "app.blueprints.webauthn.routes.verify_registration_response",
            return_value=SimpleNamespace(
                credential_id=b"credential-1",
                credential_public_key=b"public-key",
                sign_count=0,
            ),
        ) as verify,
    ):
        # The passkey form of the settings page starts here (HTMX).
        client.post("/webauthn/register-start", data={"name": "Key"}, headers=headers)
        complete = client.post(
            "/webauthn/register/complete",
            json={"credential": {}},
            headers=complete_headers or headers,
        )
    return complete, verify


def _sign_in(client, headers=PUBLIC):
    with (
        patch(
            "app.blueprints.webauthn.routes.parse_authentication_credential_json",
            return_value=SimpleNamespace(raw_id=b"credential-1"),
        ),
        patch(
            "app.blueprints.webauthn.routes.verify_authentication_response",
            return_value=SimpleNamespace(new_sign_count=1),
        ),
    ):
        begin = client.post("/webauthn/authenticate/begin", json={}, headers=headers)
        assert begin.status_code == 200
        return client.post(
            "/webauthn/authenticate/complete",
            json={"credential": {}},
            headers=headers,
        )


def _begin(client, headers):
    return client.post("/webauthn/authenticate/begin", json={}, headers=headers)


def _existing_passkey(session, admin_user):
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


def test_other_host_is_refused_after_the_first_registration(admin_client):
    response, verify = _register(admin_client)
    assert response.status_code == 200
    verify.assert_called_once()

    refused = _begin(admin_client, OTHER_HOST)

    assert refused.status_code == 400
    assert "other.example.net" not in refused.get_data(as_text=True)
    public = _begin(admin_client, PUBLIC)
    assert public.status_code == 200
    assert public.get_json()["rpId"] == "wizarr.example.com"


def test_other_htmx_url_is_refused_after_the_first_registration(admin_client):
    assert _register(admin_client)[0].status_code == 200

    response = admin_client.post(
        "/webauthn/register-start", data={"name": "Second key"}, headers=OTHER_HOST_URL
    )

    assert "other.example.net" not in response.get_data(as_text=True)
    assert "does not match" in response.get_data(as_text=True)


def test_registration_from_another_address_is_refused(admin_client):
    assert _register(admin_client)[0].status_code == 200

    response, verify = _register(admin_client, complete_headers=OTHER_HOST_URL)

    assert response.status_code == 400
    verify.assert_not_called()
    assert WebAuthnCredential.query.count() == 1


def test_first_passkey_sign_in_pins_an_existing_install(client, session, admin_user):
    _existing_passkey(session, admin_user)

    assert _sign_in(client).status_code == 200

    assert _begin(client, OTHER_HOST).status_code == 400
    assert _begin(client, PUBLIC).status_code == 200


def test_failed_sign_in_does_not_pin(client, session, admin_user):
    _existing_passkey(session, admin_user)

    with patch(
        "app.blueprints.webauthn.routes.verify_authentication_response",
        side_effect=ValueError("bad"),
    ):
        assert _begin(client, OTHER_HOST).status_code == 200
        client.post(
            "/webauthn/authenticate/complete",
            json={"credential": {}},
            headers=OTHER_HOST,
        )

    assert Settings.query.filter_by(key="webauthn_rp_id").first() is None
    assert _begin(client, PUBLIC).status_code == 200


def test_environment_variables_take_precedence(
    admin_client, session, admin_user, monkeypatch
):
    assert _register(admin_client)[0].status_code == 200
    monkeypatch.setenv("WEBAUTHN_RP_ID", "auth.example.org")
    monkeypatch.setenv("WEBAUTHN_ORIGIN", "https://auth.example.org")

    response = _begin(admin_client, OTHER_HOST)

    assert response.status_code == 200
    assert response.get_json()["rpId"] == "auth.example.org"


def test_pin_ends_when_no_passkeys_remain(admin_client, session):
    assert _register(admin_client)[0].status_code == 200
    WebAuthnCredential.query.delete()
    session.commit()

    moved_url = {"HX-Current-URL": "https://media.example.org/settings"}
    moved = {"Host": "media.example.org", "X-Forwarded-Proto": "https"}
    response, _ = _register(admin_client, moved_url)

    assert response.status_code == 200
    assert _begin(admin_client, moved).get_json()["rpId"] == "media.example.org"
    assert _begin(admin_client, PUBLIC).status_code == 400


def test_upgraded_install_stores_the_address_from_a_passkey_sign_in_first(
    admin_client, session, admin_user
):
    # A passkey from before Wizarr stored the address: none is stored yet.
    _existing_passkey(session, admin_user)

    refused = admin_client.post(
        "/webauthn/register-start", data={"name": "Key 2"}, headers=OTHER_HOST_URL
    )

    assert b"Sign in with one of the existing passkeys" in refused.data
    assert Settings.query.filter_by(key="webauthn_rp_id").first() is None

    assert _sign_in(admin_client).status_code == 200
    started = admin_client.post(
        "/webauthn/register-start", data={"name": "Key 2"}, headers=PUBLIC_URL
    )

    assert b"Sign in with one of the existing passkeys" not in started.data
    with admin_client.session_transaction() as sess:
        assert "webauthn_challenge" in sess
    assert (
        admin_client.post(
            "/webauthn/register-start", data={"name": "Key 3"}, headers=OTHER_HOST_URL
        ).data.count(b"does not match")
        == 1
    )
