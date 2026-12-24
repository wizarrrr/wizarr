"""The "Public Address" setting in a real browser (#1036).

The admin saves the address in Settings > General. Then the copy button of the
invitation list copies a link that starts with it. The app runs in a thread of
this process, on the database of the session app.
"""

import threading

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import Invitation, MediaServer, Settings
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


@pytest.fixture(scope="module")
def admin_url(app):
    server = make_server("127.0.0.1", 0, create_app(TestConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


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
    page.goto(f"{admin_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)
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
