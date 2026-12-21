"""A logout ends the session, also when another request of the same browser
is still running.

The admin pages send htmx requests by themselves (the Home cards, the
polling). Such a request loaded the session before the logout and saved it
again after the logout: the browser got its session cookie back and stayed
signed in (tests/e2e/test_auth_flows_csrf_e2e.py failed on CI at random).
"""

from flask import request

SESSION_COOKIE = "session"


def _signed_in_client(app, admin_user):
    client = app.test_client()
    response = client.post(
        "/login", data={"username": "testadmin", "password": "TestPass123"}
    )
    assert response.status_code == 302
    assert client.get("/admin").status_code == 200
    return client


def _session_cookie(client) -> str:
    cookie = client.get_cookie(SESSION_COOKIE)
    assert cookie is not None
    return cookie.value


def test_request_that_ends_after_the_logout_does_not_sign_in_again(app, admin_user):
    client = _signed_in_client(app, admin_user)
    cookie = _session_cookie(client)
    interface = app.session_interface

    # Request A starts before the logout: it loads the signed-in session.
    with app.test_request_context(
        "/needs-you-card", headers={"Cookie": f"{SESSION_COOKIE}={cookie}"}
    ):
        running = interface.open_session(app, request)
        assert running.get("_user_id")

        assert client.post("/logout").status_code == 302

        # Request A ends after the logout.
        response = app.response_class()
        interface.save_session(app, running, response)

    assert not any(
        header.startswith(f"{SESSION_COOKIE}=")
        for header in response.headers.getlist("Set-Cookie")
    )
    # The browser keeps the old cookie (the worst case): it is signed out.
    client.set_cookie(SESSION_COOKIE, cookie)
    assert client.get("/admin").status_code == 302


def test_request_that_changes_nothing_still_extends_a_live_session(app, admin_user):
    client = _signed_in_client(app, admin_user)
    cookie = _session_cookie(client)

    with app.test_request_context(
        "/needs-you-card", headers={"Cookie": f"{SESSION_COOKIE}={cookie}"}
    ):
        running = app.session_interface.open_session(app, request)
        response = app.response_class()
        app.session_interface.save_session(app, running, response)

    assert any(
        header.startswith(f"{SESSION_COOKIE}=")
        for header in response.headers.getlist("Set-Cookie")
    )
    assert client.get("/admin").status_code == 200
