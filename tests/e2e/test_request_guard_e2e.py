"""The CSRF token in a real browser (static/js/request-guard.js).

The app runs with CSRF on, in a thread of this process, on the database of
the session app.
"""

import threading

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from tests.conftest import TestConfig

WRONG_CHANGE = {
    "current_password": "wrong",
    "new_password": "ChangedPassword123",
    "confirm_password": "ChangedPassword123",
}


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture(scope="module")
def guarded_url(app):
    server = make_server("127.0.0.1", 0, create_app(CsrfConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def signed_in(page: Page, guarded_url, admin_user):
    """Sign in through the login form (a plain form with a csrf_token field)."""
    page.goto(f"{guarded_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)
    return page


def _open_profile(page: Page):
    page.evaluate(
        "() => htmx.ajax('GET', '/profile', {target: 'body', swap: 'beforeend'})"
    )
    page.fill("#current-password", WRONG_CHANGE["current_password"])
    page.fill("#new-password", WRONG_CHANGE["new_password"])
    page.fill("#confirm-password", WRONG_CHANGE["confirm_password"])


def test_htmx_post_sends_the_token(signed_in: Page):
    _open_profile(signed_in)

    signed_in.click("form[hx-post='/profile/change-password'] button[type=submit]")

    expect(signed_in.locator("#password-result")).to_contain_text(
        "Current password is incorrect"
    )


def test_fetch_sends_the_token_and_a_bare_request_is_refused(signed_in: Page):
    statuses = signed_in.evaluate(
        """async (fields) => {
            const body = new URLSearchParams(fields);
            const viaFetch = await fetch('/profile/change-password', {method: 'POST', body});
            const bare = await new Promise((resolve) => {
                const xhr = new XMLHttpRequest();
                xhr.open('POST', '/profile/change-password');
                xhr.setRequestHeader('Content-Type', 'application/x-www-form-urlencoded');
                xhr.onload = () => resolve(xhr.status);
                xhr.send(body.toString());
            });
            return [viaFetch.status, bare];
        }""",
        WRONG_CHANGE,
    )

    assert statuses == [200, 400]


def test_stale_token_shows_a_banner(signed_in: Page):
    _open_profile(signed_in)
    signed_in.evaluate(
        "() => document.querySelector('meta[name=csrf-token]').content = 'stale'"
    )

    signed_in.click("form[hx-post='/profile/change-password'] button[type=submit]")

    banner = signed_in.locator("#request-guard-banner")
    expect(banner).to_contain_text("Reload the page and try again")
    expect(signed_in.locator("#password-result")).to_be_empty()


def test_token_is_not_sent_to_another_origin(page: Page, guarded_url):
    seen = {}

    def plex(route):
        seen.update(route.request.headers)
        route.fulfill(
            status=201,
            headers={"Access-Control-Allow-Origin": "*"},
            body="{}",
        )

    page.route("https://plex.tv/**", plex)
    page.goto(f"{guarded_url}/login")

    page.evaluate("() => fetch('https://plex.tv/api/v2/pins', {method: 'POST'})")

    assert seen, "the request to plex.tv did not run"
    assert "x-csrftoken" not in {name.lower() for name in seen}
