"""CSRF protection on state-changing requests (app/security/csrf.py).

The normal test config turns CSRF off. These tests use an app with CSRF on.
"""

import hashlib
import re
from datetime import timedelta

import pytest

from app import create_app
from app.models import AdminAccount, ApiKey
from tests.conftest import TestConfig

RAW_KEY = "csrf_test_raw_key_123"
OTHER_ORIGIN = {"Origin": "https://other.example", "Referer": "https://other.example/x"}
WRONG_PASSWORD_CHANGE = {
    "current_password": "not-the-password",
    "new_password": "Changed123",
    "confirm_password": "Changed123",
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


@pytest.fixture
def admin_csrf_client(csrf_client, admin_user):
    with csrf_client.session_transaction() as sess:
        sess["_user_id"] = admin_user.get_id()
        sess["_fresh"] = True
    return csrf_client


def _token(client) -> str:
    """Load a page and read the token from the csrf-token meta tag."""
    html = client.get("/login").get_data(as_text=True)
    match = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
    assert match, "base.html must expose the CSRF token in a meta tag"
    return match.group(1)


def _password_unchanged(session, admin_user) -> bool:
    session.expire_all()
    return session.get(AdminAccount, admin_user.id).check_password("TestPass123")


# ── Refused without a valid token ───────────────────────────────────────────


def test_cross_site_post_without_token_is_refused(
    admin_csrf_client, session, admin_user
):
    resp = admin_csrf_client.post(
        "/profile/change-password",
        data={
            "current_password": "TestPass123",
            "new_password": "Changed456",
            "confirm_password": "Changed456",
        },
        headers=OTHER_ORIGIN,
    )

    assert resp.status_code == 400
    assert resp.headers["X-Wizarr-Request-Error"] == "csrf"
    body = resp.get_data(as_text=True)
    assert "Reload the page and try again" in body
    assert "Traceback" not in body
    assert _password_unchanged(session, admin_user)


@pytest.mark.parametrize(
    "headers",
    [{"X-CSRFToken": "not-a-token"}, {"X-CSRFToken": ""}],
)
def test_bad_token_is_refused(admin_csrf_client, headers):
    resp = admin_csrf_client.post(
        "/profile/change-password", data=WRONG_PASSWORD_CHANGE, headers=headers
    )
    assert resp.status_code == 400


def test_token_of_another_session_is_refused(csrf_app, admin_csrf_client):
    other_token = _token(csrf_app.test_client())

    resp = admin_csrf_client.post(
        "/profile/change-password",
        data={**WRONG_PASSWORD_CHANGE, "csrf_token": other_token},
    )
    assert resp.status_code == 400


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/settings/clean-expired-users"),
        ("post", "/users/bulk-delete"),
        ("post", "/users/remove-from-wizarr"),
        ("post", "/settings/servers/create"),
        ("post", "/invite"),
        ("delete", "/settings/admins/"),
        ("post", "/settings/api-keys/create"),
    ],
)
def test_admin_endpoints_refuse_requests_without_token(admin_csrf_client, method, path):
    resp = getattr(admin_csrf_client, method)(path, headers=OTHER_ORIGIN)
    assert resp.status_code == 400
    assert resp.headers["X-Wizarr-Request-Error"] == "csrf"


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/login", {"username": "testadmin", "password": "TestPass123"}),
        ("/invitation/process", {"code": "ABCDEF"}),
        ("/join", {"code": "ABCDEF", "token": "plex-token"}),
        ("/jf/join", {"code": "ABCDEF"}),
        ("/setup/", {"username": "x", "password": "y"}),
    ],
)
def test_public_forms_refuse_requests_without_token(
    csrf_client, admin_user, path, data
):
    resp = csrf_client.post(path, data=data, headers=OTHER_ORIGIN)
    assert resp.status_code == 400
    assert resp.headers["X-Wizarr-Request-Error"] == "csrf"


# ── Accepted with a valid token ─────────────────────────────────────────────


def test_post_with_token_in_form_field_passes(admin_csrf_client):
    token = _token(admin_csrf_client)

    resp = admin_csrf_client.post(
        "/profile/change-password",
        data={**WRONG_PASSWORD_CHANGE, "csrf_token": token},
    )

    assert resp.status_code == 200
    assert "Current password is incorrect" in resp.get_data(as_text=True)


def test_post_with_token_in_header_passes(admin_csrf_client):
    token = _token(admin_csrf_client)

    resp = admin_csrf_client.post(
        "/profile/change-password",
        data=WRONG_PASSWORD_CHANGE,
        headers={"X-CSRFToken": token},
    )

    assert resp.status_code == 200
    assert "Current password is incorrect" in resp.get_data(as_text=True)


def test_htmx_request_with_token_passes(admin_csrf_client):
    token = _token(admin_csrf_client)

    resp = admin_csrf_client.post(
        "/profile/change-password",
        data=WRONG_PASSWORD_CHANGE,
        headers={"HX-Request": "true", "X-CSRFToken": token},
    )

    assert resp.status_code == 200
    assert "Current password is incorrect" in resp.get_data(as_text=True)


def test_login_form_with_token_signs_in(csrf_client, admin_user):
    token = _token(csrf_client)

    resp = csrf_client.post(
        "/login",
        data={"username": "testadmin", "password": "TestPass123", "csrf_token": token},
    )

    assert resp.status_code == 302


def test_get_requests_need_no_token(csrf_client):
    assert csrf_client.get("/login").status_code == 200
    assert csrf_client.get("/health").status_code == 200


# ── Error responses that the caller can show ────────────────────────────────


def test_htmx_request_without_token_gets_a_fragment(admin_csrf_client):
    resp = admin_csrf_client.post(
        "/profile/change-password",
        data=WRONG_PASSWORD_CHANGE,
        headers={"HX-Request": "true"},
    )

    assert resp.status_code == 400
    assert resp.headers["X-Wizarr-Request-Error"] == "csrf"
    body = resp.get_data(as_text=True)
    assert body.startswith('<div data-request-error="csrf">')
    assert "<html" not in body


def test_json_request_without_token_gets_json(csrf_client):
    resp = csrf_client.post("/webauthn/authenticate/begin", json={})

    assert resp.status_code == 400
    assert resp.get_json()["reason"] == "csrf"
    assert "Reload the page" in resp.get_json()["error"]


def test_error_page_links_back_only_to_this_site(admin_csrf_client):
    resp = admin_csrf_client.post("/profile/change-password", headers=OTHER_ORIGIN)
    body = resp.get_data(as_text=True)

    assert "other.example" not in body
    assert 'href="/"' in body


# ── The REST API ────────────────────────────────────────────────────────────


@pytest.fixture
def raw_api_key(session, admin_user):
    key = ApiKey(
        name="CSRF test key",
        key_hash=hashlib.sha256(RAW_KEY.encode()).hexdigest(),
        created_by_id=admin_user.id,
        is_active=True,
    )
    session.add(key)
    session.commit()
    return RAW_KEY


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/users/99999/disable"),
        ("delete", "/api/users/99999"),
        ("delete", "/api/invitations/99999"),
    ],
)
def test_api_key_requests_need_no_token(csrf_client, raw_api_key, method, path):
    resp = getattr(csrf_client, method)(path, headers={"X-API-Key": raw_api_key})
    assert resp.status_code == 404


def test_api_request_with_session_cookie_needs_a_token(admin_csrf_client):
    """/api/users/<id>/reset-password also accepts the admin session."""
    without = admin_csrf_client.post("/api/users/99999/reset-password")
    assert without.status_code == 400

    token = _token(admin_csrf_client)
    with_token = admin_csrf_client.post(
        "/api/users/99999/reset-password", headers={"X-CSRFToken": token}
    )
    assert with_token.status_code == 404


def _refused_for_csrf(resp) -> bool:
    """A CSRF refusal: the page sends a header, the REST API a JSON message."""
    return resp.status_code == 400 and (
        resp.headers.get("X-Wizarr-Request-Error") == "csrf"
        or b"CSRF token" in resp.data
    )


@pytest.mark.parametrize("presented", ["not-a-key", RAW_KEY])
def test_session_with_a_key_header_still_needs_a_token(
    admin_csrf_client, raw_api_key, presented
):
    """With an admin session, the request needs a token, whatever the key header."""
    resp = admin_csrf_client.post(
        "/api/users/99999/reset-password", headers={"X-API-Key": presented}
    )

    assert _refused_for_csrf(resp)


def test_unknown_key_without_a_session_needs_a_token(csrf_client, raw_api_key):
    resp = csrf_client.post(
        "/api/users/99999/disable", headers={"X-API-Key": "not-a-key"}
    )

    assert _refused_for_csrf(resp)


def test_logout_ends_the_token_and_the_session(csrf_client, admin_user):
    token = _token(csrf_client)
    signed_in = csrf_client.post(
        "/login",
        data={"username": "testadmin", "password": "TestPass123", "csrf_token": token},
    )
    assert signed_in.status_code == 302
    token = _token(csrf_client)  # the sign-in gave the session a new token

    csrf_client.post("/logout", data={"csrf_token": token})

    with csrf_client.session_transaction() as sess:
        assert "csrf_token" not in sess
        assert "_user_id" not in sess
    again = csrf_client.post(
        "/login",
        data={"username": "testadmin", "password": "TestPass123", "csrf_token": token},
    )
    assert _refused_for_csrf(again)
    assert _token(csrf_client) != token


def test_token_from_before_the_sign_in_is_refused_after_it(csrf_client, admin_user):
    """The sign-in gives the session a new CSRF token."""
    old_token = _token(csrf_client)
    signed_in = csrf_client.post(
        "/login",
        data={
            "username": "testadmin",
            "password": "TestPass123",
            "csrf_token": old_token,
        },
    )
    assert signed_in.status_code == 302
    new_admin = {
        "username": "another",
        "password": "Passw0rd1234",
        "confirm": "Passw0rd1234",
    }

    refused = csrf_client.post(
        "/settings/admins/create", data={**new_admin, "csrf_token": old_token}
    )
    accepted = csrf_client.post(
        "/settings/admins/create",
        data={**new_admin, "csrf_token": _token(csrf_client)},
    )

    assert _refused_for_csrf(refused)
    assert accepted.status_code == 302
    assert AdminAccount.query.filter_by(username="another").count() == 1


def _still_signed_in(client) -> bool:
    return client.get("/admin").status_code == 200


def test_get_logout_does_not_sign_out(admin_csrf_client):
    """A GET shows the Logout page. The admin stays signed in."""
    resp = admin_csrf_client.get("/logout")

    assert resp.status_code == 200
    assert _still_signed_in(admin_csrf_client)
    # The page has a sign-out button: a POST form with the token.
    html = resp.get_data(as_text=True)
    assert re.search(r'<form action="/logout" method="post">', html)
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    signed_out = admin_csrf_client.post("/logout", data={"csrf_token": token})
    assert signed_out.status_code == 302
    assert not _still_signed_in(admin_csrf_client)


def test_logout_without_token_is_refused(admin_csrf_client):
    resp = admin_csrf_client.post("/logout", headers=OTHER_ORIGIN)

    assert _refused_for_csrf(resp)
    assert _still_signed_in(admin_csrf_client)


def test_logout_with_token_signs_out(admin_csrf_client):
    token = _token(admin_csrf_client)

    resp = admin_csrf_client.post("/logout", data={"csrf_token": token})

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    assert not _still_signed_in(admin_csrf_client)


def test_logout_with_token_header_signs_out(admin_csrf_client):
    """A fetch() call sends the token as the X-CSRFToken header."""
    token = _token(admin_csrf_client)

    resp = admin_csrf_client.post("/logout", headers={"X-CSRFToken": token})

    assert resp.status_code == 302
    assert not _still_signed_in(admin_csrf_client)


def test_logout_deletes_the_remember_cookie(csrf_client, admin_user):
    csrf_client.post(
        "/login",
        data={
            "username": "testadmin",
            "password": "TestPass123",
            "remember": "on",
            "csrf_token": _token(csrf_client),
        },
    )
    assert csrf_client.get_cookie("remember_token") is not None

    resp = csrf_client.post("/logout", data={"csrf_token": _token(csrf_client)})

    assert resp.status_code == 302
    assert csrf_client.get_cookie("remember_token") is None
    assert not _still_signed_in(csrf_client)


def test_logout_page_without_a_session_goes_to_login(csrf_client):
    resp = csrf_client.get("/logout")

    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


# ── Cookies ─────────────────────────────────────────────────────────────────


def _set_cookies(resp) -> dict[str, str]:
    return {
        header.split("=", 1)[0]: header for header in resp.headers.getlist("Set-Cookie")
    }


def test_session_and_remember_cookies_are_lax_and_http_only(csrf_client, admin_user):
    token = _token(csrf_client)
    resp = csrf_client.post(
        "/login",
        data={
            "username": "testadmin",
            "password": "TestPass123",
            "remember": "on",
            "csrf_token": token,
        },
    )

    cookies = _set_cookies(resp)
    for name in ("session", "remember_token"):
        assert "SameSite=Lax" in cookies[name], cookies[name]
        assert "HttpOnly" in cookies[name], cookies[name]


def test_head_request_stores_no_session(csrf_client):
    """Uptime checks send HEAD /login. Each check must not store a session."""
    head = _set_cookies(csrf_client.head("/login"))
    assert head.get("session", "session=;").startswith("session=;")

    get = _set_cookies(csrf_client.get("/login"))
    assert not get["session"].startswith("session=;")


def test_cookie_lifetimes(csrf_app):
    assert csrf_app.permanent_session_lifetime == timedelta(days=7)
    assert csrf_app.config["REMEMBER_COOKIE_DURATION"] == 30 * 86400
    assert csrf_app.config["WTF_CSRF_TIME_LIMIT"] is None
