"""A session that a logout or a new session id ended stays ended, also when
other requests of the same browser are still running.

The admin pages send htmx requests by themselves (the Home cards, the
polling). Such a request loaded the session before the logout and saved it
again after the logout: the browser got its session cookie back and stayed
signed in (tests/e2e/test_auth_flows_csrf_e2e.py failed on CI at random).

A "late" request below loads its session before the other request and
saves it after it, as a request of the browser that runs at the same time.
The browser keeps the session cookie of the response that comes last.
"""

import time

import pytest
from flask import request

from app.security.session_end import MARKER_PREFIX, NEW_ID, STALE_SECONDS

SESSION_COOKIE = "session"
REMEMBER_COOKIE = "remember_token"
PASSWORD = "TestPass123"
SIGN_IN = {"username": "testadmin", "password": PASSWORD}

# Changes that a request can make to the session that it loaded.
SESSION_CHANGES = {
    "csrf token": ("csrf_token", "token-of-flask-wtf-generate-csrf"),
    "flash message": ("_flashes", [["success", "Saved"]]),
    "flask-login fresh mark": ("_fresh", False),
    "passkey step": ("webauthn_challenge", "challenge"),
}


def _signed_in_client(app, *, remember=False):
    client = app.test_client()
    data = {**SIGN_IN, "remember": "on"} if remember else SIGN_IN
    assert client.post("/login", data=data).status_code == 302
    assert client.get("/admin").status_code == 200
    return client


def _session_cookie(client) -> str:
    cookie = client.get_cookie(SESSION_COOKIE)
    assert cookie is not None
    return cookie.value


def _set_cookie(response, name=SESSION_COOKIE) -> str | None:
    """The value of the cookie *name* that *response* gives the browser, or None."""
    for header in response.headers.getlist("Set-Cookie"):
        key, _, rest = header.partition("=")
        value = rest.split(";", 1)[0]
        if key.strip() == name and value:
            return value
    return None


def _old_session_id(client) -> str:
    """Give the browser a stored session before the sign-in, as /login does."""
    with client.session_transaction() as sess:
        sess["csrf_token"] = "token-of-the-login-page"
    return _session_cookie(client)


def _late_request(app, cookie, other_request, change=None):
    """Load the session of *cookie*, run *other_request*, then save the session.

    Returns the response of the late request.
    """
    interface = app.session_interface
    with app.test_request_context(
        "/needs-you-card", headers={"Cookie": f"{SESSION_COOKIE}={cookie}"}
    ):
        running = interface.open_session(app, request)
        assert running.get("_user_id") or running.get("csrf_token")
        other_request()
        if change:
            key, value = change
            running[key] = value
        response = app.response_class()
        interface.save_session(app, running, response)
    return response


@pytest.mark.parametrize(
    "change", [None, *SESSION_CHANGES.values()], ids=["no change", *SESSION_CHANGES]
)
def test_request_that_ends_after_the_logout_does_not_sign_in_again(
    app, admin_user, change
):
    client = _signed_in_client(app)
    cookie = _session_cookie(client)

    def logout():
        assert client.post("/logout").status_code == 302

    late = _late_request(app, cookie, logout, change)

    assert _set_cookie(late) is None
    # Also a browser that keeps the old cookie (the worst case) is signed out.
    client.set_cookie(SESSION_COOKIE, cookie)
    assert client.get("/admin").status_code == 302
    # A new sign-in works.
    assert client.post("/login", data=SIGN_IN).status_code == 302
    assert client.get("/admin").status_code == 200


def test_request_sent_before_the_logout_response_does_not_sign_in_again(
    app, admin_user
):
    client = _signed_in_client(app, remember=True)
    cookie = _session_cookie(client)
    remember = client.get_cookie(REMEMBER_COOKIE).value
    assert client.post("/logout").status_code == 302
    assert client.get_cookie(REMEMBER_COOKIE) is None

    # The browser sent this request with its old cookies before it got the
    # logout response. The server runs it after the logout.
    in_flight = app.test_client()
    in_flight.set_cookie(SESSION_COOKIE, cookie)
    in_flight.set_cookie(REMEMBER_COOKIE, remember)
    late = in_flight.get("/needs-you-card")

    # Not signed in with the remember cookie, and no cookie signs in later.
    assert late.status_code == 302
    for name in (SESSION_COOKIE, REMEMBER_COOKIE):
        if value := _set_cookie(late, name):
            client.set_cookie(name, value)
    assert client.get("/admin").status_code == 302


@pytest.mark.parametrize(
    "change", [None, SESSION_CHANGES["csrf token"]], ids=["no change", "csrf token"]
)
def test_request_that_ends_after_a_sign_in_keeps_the_new_session(
    app, admin_user, change
):
    client = app.test_client()
    cookie = _old_session_id(client)

    def sign_in():
        assert client.post("/login", data=SIGN_IN).status_code == 302

    late = _late_request(app, cookie, sign_in, change)

    if new_cookie := _set_cookie(late):
        client.set_cookie(SESSION_COOKIE, new_cookie)
    assert client.get("/admin").status_code == 200


def test_request_sent_before_the_sign_in_response_keeps_the_new_session(
    app, admin_user
):
    client = app.test_client()
    cookie = _old_session_id(client)
    assert client.post("/login", data=SIGN_IN).status_code == 302

    # The browser sent this request with the old cookie before it got the
    # sign-in response. Flask-Login sends it to /login with a flash message.
    in_flight = app.test_client()
    in_flight.set_cookie(SESSION_COOKIE, cookie)
    late = in_flight.get("/needs-you-card")

    assert late.status_code == 302
    if new_cookie := _set_cookie(late):
        client.set_cookie(SESSION_COOKIE, new_cookie)
    assert client.get("/admin").status_code == 200


def test_browser_that_kept_the_old_session_id_can_sign_in_later(app, admin_user):
    client = app.test_client()
    cookie = _old_session_id(client)
    assert client.post("/login", data=SIGN_IN).status_code == 302
    # The browser did not get the sign-in response: it has the old cookie.
    browser = app.test_client()
    browser.set_cookie(SESSION_COOKIE, cookie)
    store = app.config["SESSION_CACHELIB"]
    marker = MARKER_PREFIX + cookie
    assert store.get(marker)[0] == NEW_ID

    store.set(marker, (NEW_ID, time.time() - STALE_SECONDS - 1))

    assert browser.post("/login", data=SIGN_IN).status_code == 302
    assert browser.get("/admin").status_code == 200


def test_request_that_ends_after_a_password_change_keeps_the_browser_signed_in(
    app, admin_user
):
    client = _signed_in_client(app)
    cookie = _session_cookie(client)

    def change_password():
        response = client.post(
            "/profile/change-password",
            data={
                "current_password": PASSWORD,
                "new_password": "NewPass456",
                "confirm_password": "NewPass456",
            },
        )
        assert b"Password changed successfully" in response.data

    late = _late_request(app, cookie, change_password)

    if new_cookie := _set_cookie(late):
        client.set_cookie(SESSION_COOKIE, new_cookie)
    assert client.get("/admin").status_code == 200
    # The old session id signs nobody in.
    other_browser = app.test_client()
    other_browser.set_cookie(SESSION_COOKIE, cookie)
    assert other_browser.get("/admin").status_code == 302


def test_password_change_keeps_the_csrf_token_of_the_open_page(app, admin_user):
    client = _signed_in_client(app)
    with client.session_transaction() as sess:
        sess["csrf_token"] = "token-of-the-open-page"
    cookie = _session_cookie(client)

    client.post(
        "/profile/change-password",
        data={
            "current_password": PASSWORD,
            "new_password": "NewPass456",
            "confirm_password": "NewPass456",
        },
    )

    assert _session_cookie(client) != cookie
    with client.session_transaction() as sess:
        assert sess["csrf_token"] == "token-of-the-open-page"


def test_request_that_changes_nothing_still_extends_a_live_session(app, admin_user):
    client = _signed_in_client(app)
    cookie = _session_cookie(client)

    late = _late_request(app, cookie, lambda: None)

    assert _set_cookie(late) == cookie
    assert client.get("/admin").status_code == 200


def test_remember_cookie_signs_in_when_the_session_expired(app, admin_user):
    client = _signed_in_client(app, remember=True)
    # A session id that the store does not have, and that no request ended.
    client.set_cookie(SESSION_COOKIE, "expired-session-id")

    assert client.get("/admin").status_code == 200
    assert _session_cookie(client) != "expired-session-id"


def test_the_check_reads_the_store_only_for_a_session_to_save(
    app, admin_user, monkeypatch
):
    store = app.config["SESSION_CACHELIB"]
    client = _signed_in_client(app)
    reads = []
    real_get = store.get

    def get(key):
        if key.startswith(MARKER_PREFIX):
            reads.append(key)
        return real_get(key)

    monkeypatch.setattr(store, "get", get)

    client.get("/admin")
    assert reads == [MARKER_PREFIX + _session_cookie(client)]
    reads.clear()
    app.test_client().get("/login")
    assert reads == []


def test_flask_session_api_that_the_check_uses(app, admin_user):
    """Fail loudly when Flask-Session changes the API of app/security/session_end.py."""
    client = _signed_in_client(app)
    cookie = _session_cookie(client)
    interface = app.session_interface

    assert callable(interface.regenerate)
    assert callable(interface.should_set_storage)
    with app.test_request_context(
        "/", headers={"Cookie": f"{SESSION_COOKIE}={cookie}"}
    ):
        loaded = interface.open_session(app, request)
    # The session cookie holds the session id (no SESSION_USE_SIGNER).
    assert loaded.sid == cookie
