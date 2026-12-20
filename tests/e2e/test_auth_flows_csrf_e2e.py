"""The passkey 2FA page and the admin list in a real browser with CSRF on.

request-guard.js must add the token to the passkey fetch() calls of the 2FA
page and to the hx-delete of the admin list. The app runs with CSRF on, in a
thread of this process, on the database of the session app.
"""

import threading

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import WebAuthnCredential
from tests.conftest import TestConfig


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture(scope="module")
def guarded_url(app):
    server = make_server("127.0.0.1", 0, create_app(CsrfConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def _submit_login(page: Page, guarded_url: str, remember: bool = False):
    page.goto(f"{guarded_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    if remember:
        page.check("input[name='remember']")
    page.click("#password-login")


def _cookie_names(page: Page) -> set[str]:
    return {cookie["name"] for cookie in page.context.cookies()}


def test_passkey_button_of_the_2fa_page_sends_the_token(
    page: Page, guarded_url, session, admin_user
):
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
    _submit_login(page, guarded_url)
    expect(page.locator("#back-to-login")).to_be_visible()
    # The server refuses passkeys over plain HTTP, and the page shows that
    # error in an alert. The CSRF check comes before that refusal.
    page.on("dialog", lambda dialog: dialog.dismiss())

    with page.expect_response("**/webauthn/authenticate/begin") as begin:
        page.click("#passkey-login")

    response = begin.value
    assert response.request.header_value("X-CSRFToken")
    assert response.header_value("X-Wizarr-Request-Error") is None
    assert "HTTPS" in response.json()["error"]


def test_last_admin_delete_shows_its_error(page: Page, guarded_url, admin_user):
    _submit_login(page, guarded_url)
    page.wait_for_url(lambda url: "/login" not in url)
    page.goto(f"{guarded_url}/settings/")
    page.evaluate("() => htmx.ajax('GET', '/settings/admins', {target: '#tab-body'})")

    page.click(f"[data-admin-id='{admin_user.id}'] button[hx-delete]")
    # The delete button asks first with the confirm dialog of the page.
    page.click("#ui-confirm [data-confirm-button]")

    expect(page.locator("#tab-body")).to_contain_text(
        "You cannot delete the last admin account."
    )


def test_logout_with_remember_me_signs_out(page: Page, guarded_url, admin_user):
    _submit_login(page, guarded_url, remember=True)
    page.wait_for_url(lambda url: "/login" not in url)
    assert "remember_token" in _cookie_names(page)

    page.goto(f"{guarded_url}/logout")
    page.click("section form[action='/logout'] button")
    page.wait_for_url("**/login")

    assert "remember_token" not in _cookie_names(page)
    page.goto(f"{guarded_url}/admin")
    assert "/login" in page.url


def test_menu_logout_button_signs_out(page: Page, guarded_url, admin_user):
    _submit_login(page, guarded_url, remember=True)
    page.wait_for_url(lambda url: "/login" not in url)
    page.goto(f"{guarded_url}/admin")
    button = page.locator("form[action='/logout'] button[type='submit']").first
    button.locator("xpath=ancestor::div[@x-data][1]//button[1]").first.click()
    expect(button).to_be_visible()

    button.click()
    page.wait_for_url("**/login")

    page.goto(f"{guarded_url}/admin")
    assert "/login" in page.url
