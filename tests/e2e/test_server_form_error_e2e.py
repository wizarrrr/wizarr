"""A refused "Add Server" or "Edit Server" in a browser: the admin sees the
error, and the form shows only the fields of the chosen server type.

The media server is a small server in this process. It refuses each key.
"""

import threading
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from werkzeug.serving import make_server

from app import create_app
from app.models import MediaServer
from tests.conftest import TestConfig
from tests.local_server import local_server

HTMX_ASSET = Path(__file__).resolve().parents[2] / "app/static/js/vendor/htmx.min.js"

# Without the vendor assets, the browser does not load htmx and Alpine.
pytestmark = pytest.mark.skipif(
    not HTMX_ASSET.exists(),
    reason="The assets are not built. Run 'npm ci && npm run build' in app/static.",
)

PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1280, "height": 900}
REFUSED_JELLYFIN = "The server did not accept the API key (status code 401)."
REFUSED_ROMM = "The server did not accept the username and password (status code 401)."
# Each part of the form that only some server types show.
PARTS = {
    "key": "#api_key",
    "navidrome help": "#api-key-navidrome-help",
    "cwng help": "#api-key-cwng-help",
    "romm": "#romm-options",
    "switches": "#media-server-options",
    "live tv": "#allow_live_tv",
    "uploads": "#allow_mobile_uploads",
    "hide users": "#hide_users_from_login",
}
JELLYFIN = {"key", "switches", "live tv", "hide users"}
PLEX = {"key", "switches", "live tv", "uploads"}


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture(scope="module")
def site_url(app):
    server = make_server("127.0.0.1", 0, create_app(CsrfConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def refusing():
    with local_server(lambda *_: (401, {}, "")) as url:
        yield url


@pytest.fixture(params=[PHONE, DESKTOP], ids=["phone", "desktop"])
def servers_page(request, page: Page, site_url, admin_user):
    """The Servers page of a signed-in admin."""

    def open_page():
        page.goto(f"{site_url}/admin#servers")
        expect(page.locator("#content h1")).to_have_text("Servers")
        return page

    page.set_viewport_size(request.param)
    page.goto(f"{site_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)
    return open_page


def _stored(session, server_type, url):
    session.add(
        MediaServer(name="Den", server_type=server_type, url=url, api_key="old-key")
    )
    session.commit()


def _expect_parts(page: Page, shown: set[str]):
    for name, selector in PARTS.items():
        part = page.locator(selector)
        (expect(part).to_be_visible if name in shown else expect(part).to_be_hidden)()


def _expect_the_error(page: Page, text: str):
    error = page.locator("#server-dialog [role='alert']")
    expect(error).to_contain_text(text)
    # In view without a scroll by hand, below the title of the dialog.
    expect(error).to_be_in_viewport(ratio=1)
    expect(page.locator("#server-dialog-title")).to_be_in_viewport(ratio=1)
    # A screen reader reads it.
    expect(error).to_be_focused()


def test_add_server_shows_the_error_and_the_fields_of_the_type(servers_page, refusing):
    page = servers_page()
    page.get_by_role("button", name="Add Server").first.click()
    _expect_parts(page, PLEX)
    page.select_option("#server_type", "jellyfin")
    typed = {
        "#server_name": "Den Jellyfin",
        "#server_url": refusing,
        "#external_url": "https://media.example.com",
        "#api_key": "typed-key",
    }
    for selector, value in typed.items():
        page.fill(selector, value)
    page.check("#allow_downloads")
    page.uncheck("#hide_users_from_login")

    # The second refused answer replaces a form with an error.
    for _ in range(2):
        with page.expect_response("**/settings/servers/create"):
            page.get_by_role("button", name="Test & Add").click()

        _expect_the_error(page, REFUSED_JELLYFIN)
        _expect_parts(page, JELLYFIN)
        expect(page.locator("#server_type")).to_have_value("jellyfin")
        for selector, value in typed.items():
            expect(page.locator(selector)).to_have_value(value)
        expect(page.locator("#allow_downloads")).to_be_checked()
        expect(page.locator("#hide_users_from_login")).not_to_be_checked()

    # The type picker still works.
    page.select_option("#server_type", "navidrome")
    _expect_parts(page, {"key", "navidrome help"})


def test_the_example_address_fits_the_server_type(servers_page):
    page = servers_page()
    page.get_by_role("button", name="Add Server").first.click()
    address = page.locator("#server_url")
    expect(address).to_have_attribute("placeholder", "http://192.168.1.10:32400")

    page.select_option("#server_type", "jellyfin")
    expect(address).to_have_attribute("placeholder", "http://192.168.1.10:8096")


def test_enter_in_a_field_shows_the_error_too(servers_page, refusing):
    """htmx gives the focus back to the field. The error gets it after that."""
    page = servers_page()
    page.get_by_role("button", name="Add Server").first.click()
    page.fill("#server_name", "Den RomM")
    page.select_option("#server_type", "romm")
    page.fill("#server_url", refusing)
    page.fill("#server_username", "maya")
    page.fill("#server_password", "typed-password")
    page.press("#server_password", "Enter")

    _expect_the_error(page, REFUSED_ROMM)
    _expect_parts(page, {"romm"})
    expect(page.locator("#server_username")).to_have_value("maya")


@pytest.mark.parametrize(
    ("server_type", "shown"),
    [("jellyfin", JELLYFIN), ("navidrome", {"key", "navidrome help"})],
)
def test_edit_server_shows_the_error_and_the_fields_of_the_type(
    servers_page, session, refusing, server_type, shown
):
    _stored(session, server_type, refusing)
    page = servers_page()
    page.get_by_role("button", name="Edit Server").click()
    _expect_parts(page, shown)
    page.fill("#server_name", "New name")
    page.fill("#api_key", "new-key")
    page.locator("#server-dialog button[type='submit']").click()

    _expect_the_error(page, "The server did not accept the")
    _expect_parts(page, shown)
    expect(page.locator("#server_type")).to_have_value(server_type)
    expect(page.locator("#server_name")).to_have_value("New name")
    expect(page.locator("#api_key")).to_have_value("new-key")


def test_a_dialog_that_opens_again_shows_the_fields_of_the_type(
    servers_page, session, refusing
):
    _stored(session, "jellyfin", refusing)
    page = servers_page()
    add = page.get_by_role("button", name="Add Server").first
    edit = page.get_by_role("button", name="Edit Server")
    close = page.locator("#server-dialog").get_by_role("button", name="Cancel")

    for button, shown in ((add, PLEX), (edit, JELLYFIN), (add, PLEX)):
        with page.expect_response("**/settings/servers/**"):
            button.click()
        expect(page.locator("#server-dialog")).to_be_visible()
        _expect_parts(page, shown)
        expect(page.locator("#server-dialog [role='alert']")).to_have_count(0)
        page.select_option("#server_type", "romm")
        _expect_parts(page, {"romm"})
        close.click()
        expect(page.locator("#server-dialog")).to_be_hidden()


def test_a_good_save_closes_the_dialog(servers_page, session, refusing):
    """The answer of a good save replaces the page, not the dialog body."""
    _stored(session, "jellyfin", refusing)
    page = servers_page()
    page.get_by_role("button", name="Edit Server").click()
    page.fill("#server_name", "New name")
    page.locator("#server-dialog button[type='submit']").click()

    expect(page.locator("#servers_grid h2")).to_have_text("New name")
    expect(page.locator("#server-dialog")).to_be_hidden()
