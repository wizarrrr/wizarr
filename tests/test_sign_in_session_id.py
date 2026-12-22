"""Each sign-in gives the browser a new session id and a new CSRF token.

The stored session of the old id is removed. Only the browser that signed in
has the new id.
"""

from unittest.mock import patch

import pytest

from app.models import AdminAccount
from tests.test_cloudflare_access_auth import (  # noqa: F401 (fixture)
    _headers,
    _token,
    access_mode,
)
from tests.test_ldap_admin_auth import ldap_config, ldap_user  # noqa: F401
from tests.test_passkey_2fa import _passkey_assertion, passkey_admin  # noqa: F401

COOKIE = "session"
REMEMBER_COOKIE = "remember_token"
PASSWORD_SIGN_IN = {"username": "testadmin", "password": "TestPass123"}
OLD_CSRF = "csrf-token-of-the-session-before-the-sign-in"


def _session_id_before_sign_in(client) -> str:
    """Give the browser a stored session, as a visit to /login does."""
    with client.session_transaction() as sess:
        sess["before_sign_in"] = True
        sess["csrf_token"] = OLD_CSRF
    return client.get_cookie(COOKIE).value


def _stored(app, sid: str):
    store = app.session_interface
    return store.cache.get(store._get_store_id(sid))


def _assert_new_session_id(app, client, old_sid: str) -> None:
    cookie = client.get_cookie(COOKIE)
    assert cookie is not None
    assert cookie.value != old_sid
    assert _stored(app, old_sid) is None  # the old session file is gone
    stored = _stored(app, cookie.value)
    assert stored is not None
    assert "_user_id" in stored
    assert stored["before_sign_in"] is True  # the other session data stays
    assert stored.get("csrf_token") != OLD_CSRF  # a new CSRF token follows

    other_browser = app.test_client()
    other_browser.set_cookie(COOKIE, old_sid)
    with other_browser.session_transaction() as sess:
        assert "_user_id" not in sess


def test_password_sign_in_gives_a_new_session_id(app, client, admin_user):
    old_sid = _session_id_before_sign_in(client)

    response = client.post("/login", data=PASSWORD_SIGN_IN)

    assert response.status_code == 302
    _assert_new_session_id(app, client, old_sid)
    assert client.get("/admin").status_code == 200


def test_old_session_id_does_not_sign_in(app, client, admin_user):
    old_sid = _session_id_before_sign_in(client)
    client.post("/login", data=PASSWORD_SIGN_IN)

    other_browser = app.test_client()
    other_browser.set_cookie(COOKIE, old_sid)

    assert other_browser.get("/admin").status_code == 302


def test_failed_password_sign_in_keeps_the_session_id(app, client, admin_user):
    old_sid = _session_id_before_sign_in(client)

    client.post("/login", data={**PASSWORD_SIGN_IN, "password": "Wrong"})

    assert client.get_cookie(COOKIE).value == old_sid


@pytest.mark.usefixtures("ldap_config")
def test_ldap_sign_in_gives_a_new_session_id(app, client):
    old_sid = _session_id_before_sign_in(client)

    with patch("app.blueprints.auth.ldap_auth.LDAPClient") as client_class:
        ldap_user(client_class.return_value, "admin", "admin@example.com")
        response = client.post(
            "/login",
            data={"username": "admin", "password": "secret", "auth_method": "ldap"},
        )

    assert response.status_code == 302
    _assert_new_session_id(app, client, old_sid)


@pytest.mark.usefixtures("passkey_admin")
def test_usernameless_passkey_sign_in_gives_a_new_session_id(app, client):
    old_sid = _session_id_before_sign_in(client)

    response, _verify = _passkey_assertion(client)

    assert response.get_json()["verified"] is True
    _assert_new_session_id(app, client, old_sid)


@pytest.mark.usefixtures("passkey_admin")
def test_two_factor_sign_in_gives_a_new_session_id(app, client):
    old_sid = _session_id_before_sign_in(client)
    client.post("/login", data=PASSWORD_SIGN_IN)
    _passkey_assertion(client)

    assert client.post("/complete-2fa").status_code == 302

    _assert_new_session_id(app, client, old_sid)


@pytest.mark.usefixtures("session", "access_mode")
def test_cloudflare_access_sign_in_gives_a_new_session_id(app, client):
    old_sid = _session_id_before_sign_in(client)

    response = client.get("/login", headers=_headers(_token()))

    assert response.status_code == 302
    _assert_new_session_id(app, client, old_sid)


@pytest.mark.usefixtures("session")
def test_disabled_builtin_auth_sign_in_gives_a_new_session_id(app, client, monkeypatch):
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    monkeypatch.setenv("DISABLE_BUILTIN_AUTH", "true")
    old_sid = _session_id_before_sign_in(client)

    assert client.get("/login").status_code == 302

    _assert_new_session_id(app, client, old_sid)


@pytest.mark.usefixtures("session")
def test_first_admin_at_setup_gets_a_new_session_id(app, client):
    old_sid = _session_id_before_sign_in(client)

    response = client.post(
        "/setup/",
        data={
            "username": "firstadmin",
            "password": "StrongPassword1234",
            "confirm": "StrongPassword1234",
        },
    )

    assert response.status_code == 302
    assert AdminAccount.query.filter_by(username="firstadmin").count() == 1
    _assert_new_session_id(app, client, old_sid)


def test_remember_cookie_sign_in_gives_a_new_session_id(app, admin_user):
    first = app.test_client()
    first.post("/login", data={**PASSWORD_SIGN_IN, "remember": "on"})
    remember = first.get_cookie(REMEMBER_COOKIE).value
    browser = app.test_client()
    old_sid = _session_id_before_sign_in(browser)
    browser.set_cookie(REMEMBER_COOKIE, remember)

    assert browser.get("/admin").status_code == 200

    _assert_new_session_id(app, browser, old_sid)
    other_browser = app.test_client()
    other_browser.set_cookie(COOKIE, old_sid)
    assert other_browser.get("/admin").status_code == 302


@pytest.mark.usefixtures("passkey_admin")
def test_password_step_of_two_factor_gives_a_new_session_id(app, client):
    old_sid = _session_id_before_sign_in(client)

    client.post("/login", data=PASSWORD_SIGN_IN)

    new_sid = client.get_cookie(COOKIE).value
    assert new_sid != old_sid
    assert _stored(app, old_sid) is None
    stored = _stored(app, new_sid)
    assert "pending_2fa_user_id" in stored
    assert stored.get("csrf_token") != OLD_CSRF


@pytest.mark.usefixtures("passkey_admin")
def test_two_factor_sign_in_completes_only_with_the_new_session_id(app, client):
    old_sid = _session_id_before_sign_in(client)
    other_browser = app.test_client()
    other_browser.set_cookie(COOKIE, old_sid)
    client.post("/login", data=PASSWORD_SIGN_IN)
    response, _verify = _passkey_assertion(client)
    assert response.get_json()["verified"] is True

    other_browser.post("/complete-2fa")

    assert other_browser.get("/admin").status_code == 302
    assert client.post("/complete-2fa").status_code == 302
    assert client.get("/admin").status_code == 200
