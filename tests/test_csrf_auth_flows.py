"""The sign-in, admin and invitation flows of this branch with CSRF on.

The normal test config turns CSRF off. These tests take the token from the
page, as a csrf_client does: the csrf_token field of a plain form, or the
csrf-token meta tag that request-guard.js sends as the X-CSRFToken header.
"""

import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app import create_app
from app.models import AdminAccount, Settings, User, WebAuthnCredential
from app.services.media import plex as plex_service
from tests.conftest import TestConfig
from tests.test_invite_password_step import (
    FakeMediaClient,
    FakePlexAccount,
    FakePlexClient,
    NoThread,
    _mixed_invite,
)

META_TOKEN = re.compile(r'<meta name="csrf-token" content="([^"]+)"')
FIELD_TOKEN = re.compile(r'name="csrf_token" value="([^"]+)"')
RP_CONFIG = ("localhost", "Wizarr", "https://localhost")
PASSWORD = {
    "password": "StrongPassword123",
    "confirm": "StrongPassword123",
}


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture(scope="module")
def csrf_app(app):
    """An app with CSRF on. It uses the database of the session app."""
    return create_app(CsrfConfig)  # type: ignore[arg-type]


@pytest.fixture
def csrf_client(csrf_app, session):
    return csrf_app.test_client()


def _field_token(response) -> str:
    match = FIELD_TOKEN.search(response.get_data(as_text=True))
    assert match, "the form has no csrf_token field"
    return match.group(1)


def _header(response) -> dict:
    match = META_TOKEN.search(response.get_data(as_text=True))
    assert match, "the page has no csrf-token meta tag"
    return {"X-CSRFToken": match.group(1)}


def _refused(response) -> bool:
    return (
        response.status_code == 400
        and response.headers.get("X-Wizarr-Request-Error") == "csrf"
    )


def _signed_in(csrf_client, account):
    with csrf_client.session_transaction() as sess:
        sess["_user_id"] = account.get_id()
        sess["_fresh"] = True
    page = csrf_client.get("/admin")
    assert page.status_code == 200
    return _header(page)


def test_passkey_two_factor_sign_in(csrf_client, session, admin_user):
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
    login = csrf_client.get("/login")
    two_factor_page = csrf_client.post(
        "/login",
        data={
            "username": "testadmin",
            "password": "TestPass123",
            "csrf_token": _field_token(login),
        },
    )
    assert b'id="back-to-login"' in two_factor_page.data
    token = _header(two_factor_page)

    with (
        patch("app.blueprints.webauthn.routes.get_rp_config", return_value=RP_CONFIG),
        patch(
            "app.blueprints.webauthn.routes.parse_authentication_credential_json",
            return_value=SimpleNamespace(raw_id=b"credential-1"),
        ),
        patch(
            "app.blueprints.webauthn.routes.verify_authentication_response",
            return_value=SimpleNamespace(new_sign_count=1),
        ),
    ):
        assert _refused(csrf_client.post("/webauthn/authenticate/begin", json={}))
        begin = csrf_client.post("/webauthn/authenticate/begin", json={}, headers=token)
        assert begin.status_code == 200
        complete = csrf_client.post(
            "/webauthn/authenticate/complete", json={"credential": {}}, headers=token
        )
        assert complete.get_json() == {"verified": True, "redirect": "/complete-2fa"}

    assert _refused(csrf_client.post("/complete-2fa"))
    assert csrf_client.post("/complete-2fa", headers=token).status_code == 302
    assert csrf_client.get("/admin").status_code == 200


def test_passkey_registration(csrf_client, admin_user):
    token = _signed_in(csrf_client, admin_user)
    hx_url = {"HX-Current-URL": "https://localhost/settings"}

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
        ),
    ):
        assert _refused(
            csrf_client.post(
                "/webauthn/register-start", data={"name": "Key"}, headers=hx_url
            )
        )
        start = csrf_client.post(
            "/webauthn/register-start", data={"name": "Key"}, headers=hx_url | token
        )
        assert start.status_code == 200
        complete = csrf_client.post(
            "/webauthn/register/complete",
            json={"credential": {}},
            headers=hx_url | token,
        )

    assert complete.get_json()["verified"] is True


def test_last_admin_delete_shows_its_error(csrf_client, admin_user):
    token = _signed_in(csrf_client, admin_user)
    url = f"/settings/admins/?delete={admin_user.id}"
    htmx = {"HX-Request": "true"}

    assert _refused(csrf_client.delete(url, headers=htmx))
    response = csrf_client.delete(url, headers=htmx | token)

    assert response.status_code == 200
    assert b"You cannot delete the last admin account." in response.data
    assert AdminAccount.query.count() == 1


def test_setup_page_after_onboarding_has_a_token(csrf_client, session):
    session.add(Settings(key="admin_username", value="owner"))
    session.commit()

    page = csrf_client.get("/setup/")

    assert page.status_code == 403
    assert _field_token(page)


@pytest.fixture
def fake_plex(monkeypatch):
    monkeypatch.setattr(plex_service, "MyPlexAccount", FakePlexAccount)
    monkeypatch.setattr(plex_service, "PlexClient", FakePlexClient)
    monkeypatch.setattr(plex_service, "_invite_user", lambda *args: None)
    monkeypatch.setattr(plex_service, "_post_join_setup", lambda *args: None)
    monkeypatch.setattr(plex_service.threading, "Thread", NoThread)
    monkeypatch.setattr(plex_service, "notify", lambda *args, **kwargs: None)
    monkeypatch.setattr(FakePlexAccount, "during_next_sign_in", None)


def test_mixed_invite_plex_and_password_steps(csrf_client, session, fake_plex):
    _mixed_invite(session, "CSRFMIX1")
    media_client = FakeMediaClient()
    plex_step = {"code": "CSRFMIX1", "token": "token-alice"}

    invite_page = csrf_client.get("/j/CSRFMIX1")
    assert _refused(csrf_client.post("/join", data=plex_step))
    joined = csrf_client.post(
        "/join", data=plex_step | {"csrf_token": _field_token(invite_page)}
    )
    assert joined.headers["Location"] == "/j/CSRFMIX1/password"

    form = csrf_client.get("/j/CSRFMIX1/password")
    with patch(
        "app.services.media.service.get_client_for_media_server",
        return_value=media_client,
    ):
        assert _refused(csrf_client.post("/j/CSRFMIX1/password", data=PASSWORD))
        done = csrf_client.post(
            "/j/CSRFMIX1/password",
            data=PASSWORD | {"csrf_token": _field_token(form)},
        )

    assert done.headers["Location"] == "/wizard/"
    assert media_client.created == ["alice"]
    assert User.query.filter_by(username="alice").count() == 2
