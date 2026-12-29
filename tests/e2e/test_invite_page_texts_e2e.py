"""The words on the invite page in a browser, and the Plex sign-in address.

plex.tv is a fake in the browser: no test uses the network.
"""

import json
import threading
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from playwright.sync_api import Page, expect
from werkzeug.serving import make_server

from app import create_app
from app.models import Invitation, MediaServer, Settings
from tests.conftest import TestConfig

HTMX_ASSET = Path(__file__).resolve().parents[2] / "app/static/js/vendor/htmx.min.js"

# Without the vendor assets, the browser does not load bowser and Alpine.
pytestmark = pytest.mark.skipif(
    not HTMX_ASSET.exists(),
    reason="The assets are not built. Run 'npm ci && npm run build' in app/static.",
)

CODE = "WELCOME804"
NAMES = ["Kino 😀", "Čapek", "Films & Series", """The "Den" of O'Neil"""]
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*"}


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
def plex(page: Page):
    """Answer for plex.tv. Record the X-Plex-Product header of each request."""
    products = []

    def pin(route):
        products.append(route.request.headers.get("x-plex-product"))
        route.fulfill(
            headers={**CORS, "Content-Type": "application/json"},
            body=json.dumps({"id": 1, "code": "pin-code", "authToken": None}),
        )

    page.context.route("https://plex.tv/**", pin)
    page.context.route(
        "https://app.plex.tv/**",
        lambda route: route.fulfill(content_type="text/html", body="Plex"),
    )
    return products


def _set(session, key, value):
    Settings.query.filter_by(key=key).delete()
    session.add(Settings(key=key, value=value))
    session.commit()


def _invite(session, server_type):
    server = MediaServer(name="Films", server_type=server_type, url="http://films.lan")
    invitation = Invitation(code=CODE, used=False, unlimited=True)
    invitation.servers = [server]
    session.add(invitation)
    session.commit()


def _product_in_the_plex_address(page: Page, button: str) -> str:
    with page.expect_popup() as popup:
        page.click(button)
    popup.value.wait_for_url("https://app.plex.tv/**")
    query = popup.value.url.split("#!?", 1)[1]
    popup.value.close()
    fields = parse_qs(query)
    assert fields["code"] == ["pin-code"]
    [product] = fields["context[device][product]"]
    return product


def test_the_plex_address_of_a_guest_has_the_display_name(
    page: Page, site_url, session, plex
):
    _invite(session, "plex")

    for name in NAMES:
        _set(session, "server_name", name)
        page.goto(f"{site_url}/j/{CODE}")
        assert _product_in_the_plex_address(page, "[data-plex-join]") == name

    # A header with an emoji stops the request.
    assert set(plex) == {"Wizarr"}


def test_the_plex_address_of_the_setup_keeps_wizarr(
    page: Page, site_url, session, plex
):
    _set(session, "server_name", "Kino 😀")
    page.goto(f"{site_url}/setup/")
    page.fill("input[name='username']", "owner")
    page.fill("input[name='password']", "Passw0rd1234")
    page.fill("input[name='confirm']", "Passw0rd1234")
    page.click("button[type='submit']")
    page.wait_for_url("**/setup/passkey")
    page.goto(f"{site_url}/setup/server")
    page.locator("label:has(input[value='plex'])").click()

    assert _product_in_the_plex_address(page, "#plex-signin") == "Wizarr"
    assert set(plex) == {"Wizarr"}


@pytest.mark.parametrize(
    "message",
    ["W" * 200, ("Welcome to our films and series. " * 7)[:200]],
    ids=["one-word", "sentences"],
)
def test_a_long_welcome_message_stays_in_the_card_of_a_phone(
    page: Page, site_url, session, message
):
    _invite(session, "jellyfin")
    _set(session, "welcome_message", message)
    page.set_viewport_size({"width": 390, "height": 844})

    page.goto(f"{site_url}/j/{CODE}")

    text = page.locator("#page-header p").first
    expect(text).to_have_text(message)
    assert text.evaluate("e => e.scrollWidth <= e.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    expect(page.locator("#accept-invite-btn")).to_be_visible()
