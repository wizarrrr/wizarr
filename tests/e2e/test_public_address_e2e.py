"""The "Public Address" setting in a real browser (#1036).

The admin saves the address in Settings > General. Then the copy button of the
invitation list copies a link that starts with it. The copy button in a dialog
also works on a private address with plain HTTP. The app runs in a thread of
this process, on the database of the session app.
"""

import threading

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import Invitation, MediaServer, Settings, User
from tests.conftest import TestConfig

PUBLIC = "https://join.example.com"
# Record the text that the page copies: a headless browser has no clipboard
# permission by default.
RECORD_CLIPBOARD = """
Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: (text) => { window.__copied = text; return Promise.resolve(); } },
});
"""
# A page on plain HTTP has no Clipboard API: Wizarr copies from a textarea.
# Record the selected text of the element that the browser copies from.
PLAIN_HTTP = """
Object.defineProperty(window, 'isSecureContext', { value: false });
document.addEventListener('copy', ({ target }) => {
    window.__copied = target.value?.slice(target.selectionStart, target.selectionEnd);
});
"""


@pytest.fixture(scope="module")
def admin_url(app):
    server = make_server("127.0.0.1", 0, create_app(TestConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def _sign_in(page: Page, admin_url: str) -> None:
    page.goto(f"{admin_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)


def _open(page: Page, admin_url: str, section: str) -> None:
    page.goto(f"{admin_url}/admin#{section}")
    # A new hash alone does not load the page again.
    page.reload()


def _copied_link(page: Page, admin_url: str) -> str:
    _open(page, admin_url, "invites")
    page.get_by_role("button", name="Copy Link").click()
    expect(page.locator("#invite_table [role=status]")).not_to_be_empty()
    return page.evaluate("window.__copied")


def test_copy_button_of_the_list_uses_the_public_address(
    page: Page, admin_url, admin_user, session
):
    invitation = Invitation(code="COPYME01", used=False)
    invitation.servers.append(
        MediaServer(name="J", server_type="jellyfin", url="http://127.0.0.1:9")
    )
    session.add_all([invitation, Settings(key="server_name", value="Wizarr")])
    session.commit()
    page.add_init_script(RECORD_CLIPBOARD)
    _sign_in(page, admin_url)
    assert _copied_link(page, admin_url) == f"{admin_url}/j/COPYME01"

    _open(page, admin_url, "settings")
    field = page.get_by_label("Public Address")
    save = page.get_by_role("button", name="Save Settings")
    field.fill(f"{PUBLIC}/j/COPYME01")
    save.click()
    expect(page.locator("#field-public_url-error")).to_contain_text(
        f"Give only the address, not a full link. Use an address like {PUBLIC}."
    )
    expect(field).to_have_value(f"{PUBLIC}/j/COPYME01")
    field.fill(f" {PUBLIC}/ ")
    save.click()
    expect(field).to_have_value(PUBLIC)

    assert _copied_link(page, admin_url) == f"{PUBLIC}/j/COPYME01"


def test_copy_button_in_a_dialog_works_on_plain_http(
    page: Page, admin_url, admin_user, session
):
    server = MediaServer(name="J", server_type="jellyfin", url="http://127.0.0.1:9")
    session.add_all([server, Settings(key="public_url", value=PUBLIC)])
    session.flush()
    user = User(username="guest", token="t1", code="", server_id=server.id)
    session.add(user)
    session.commit()
    page.add_init_script(PLAIN_HTTP)
    _sign_in(page, admin_url)

    _open(page, admin_url, f"user/{user.id}")
    page.get_by_role("button", name="Reset password").click()
    page.get_by_role("button", name="Generate Reset Link").click()
    copy = page.locator("#copy-btn")
    copy.click()

    expect(page.locator("#reset-dialog-body [role=status]")).to_have_text("Copied!")
    link = page.locator("#reset-link-input").input_value()
    assert link.startswith(f"{PUBLIC}/reset/")
    assert page.evaluate("window.__copied") == link
    expect(copy).to_be_focused()
