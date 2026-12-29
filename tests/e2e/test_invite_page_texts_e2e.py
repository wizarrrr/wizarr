"""The words on the invite page in a browser, and the name on the Plex page.

plex.tv is a fake in the browser: no test uses the network.
"""

import json
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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


def _pin(route, status=200, **pin):
    route.fulfill(
        status=status,
        headers={**CORS, "Content-Type": "application/json"},
        body=json.dumps(pin),
    )


# The ways in which plex.tv does not give a PIN.
NO_PIN = {
    "network": lambda route: route.abort(),
    "status": lambda route: _pin(route, 429, id=9, code="bad-code"),
    "no-id": lambda route: _pin(route, code="bad-code"),
    "no-code": lambda route: _pin(route, id=9),
    "no-json": lambda route: route.fulfill(headers=CORS, body="<html>"),
}


class FakePlex:
    """plex.tv in the browser. It records the name in each request for a PIN."""

    def __init__(self, context):
        self.names: list[str | None] = []
        self.headers: set[str | None] = set()
        # The first answers. After them, each request gets a PIN.
        self.answers: list = []
        context.route("https://plex.tv/**", self._answer)
        context.route(
            "https://app.plex.tv/**",
            lambda route: route.fulfill(content_type="text/html", body="Plex"),
        )

    def _answer(self, route):
        self.headers.add(route.request.headers.get("x-plex-product"))
        if route.request.method == "POST":
            query = parse_qs(urlsplit(route.request.url).query)
            assert query["strong"] == ["true"]
            self.names.append(query.get("X-Plex-Product", [None])[0])
            if self.answers:
                self.answers.pop(0)(route)
                return
        _pin(route, id=1, code="pin-code", authToken=None)


@pytest.fixture
def plex(page: Page):
    return FakePlex(page.context)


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


def _open_plex(page: Page, button: str) -> Page:
    """Click *button* and wait for the Plex sign-in page of the good PIN."""
    with page.expect_popup() as popup:
        page.click(button)
    popup.value.wait_for_url("https://app.plex.tv/**")
    fields = parse_qs(popup.value.url.split("#!?", 1)[1])
    assert fields["code"] == ["pin-code"]
    assert fields["context[device][product]"] == ["Wizarr"]
    return popup.value


def _guest(page: Page, site_url, session, name: str | None):
    _invite(session, "plex")
    if name is not None:
        _set(session, "server_name", name)
    page.goto(f"{site_url}/j/{CODE}")


@pytest.mark.parametrize("name", NAMES)
def test_the_pin_of_a_guest_has_the_display_name(
    page: Page, site_url, session, plex, name
):
    _guest(page, site_url, session, name)

    # The page asks for the token of the PIN each second.
    with page.expect_request("https://plex.tv/api/v2/pins/1"):
        _open_plex(page, "[data-plex-join]")

    # One request: the first one was good.
    assert plex.names == [name]
    # fetch() throws for a header with an emoji.
    assert plex.headers == {"Wizarr"}


@pytest.mark.parametrize("name", [None, "Wizarr", "", "😀", "★ ☕"])
def test_the_pin_of_a_guest_has_no_name_without_a_display_name(
    page: Page, site_url, session, plex, name
):
    """Plex removes an emoji, so a name of only emoji is not a name there."""
    _guest(page, site_url, session, name)

    _open_plex(page, "[data-plex-join]")

    assert plex.names == [None]
    assert plex.headers == {"Wizarr"}


@pytest.mark.parametrize("kind", NO_PIN)
def test_a_pin_request_that_fails_is_sent_again_without_the_name(
    page: Page, site_url, session, plex, kind
):
    plex.answers = [NO_PIN[kind]]
    _guest(page, site_url, session, "Kino 😀")

    # The page waits for the token of the PIN of the second request.
    with page.expect_request("https://plex.tv/api/v2/pins/1"):
        _open_plex(page, "[data-plex-join]")

    assert plex.names == ["Kino 😀", None]
    # The invite page and one popup.
    assert len(page.context.pages) == 2
    expect(page.locator("#plex-oauth-error")).to_be_hidden()


@pytest.mark.parametrize("name", ["Kino 😀", "Wizarr"])
@pytest.mark.parametrize("kind", NO_PIN)
def test_a_guest_sees_an_error_when_plex_gives_no_pin(
    page: Page, site_url, session, plex, kind, name
):
    plex.answers = [NO_PIN[kind]] * 3
    _guest(page, site_url, session, name)

    with page.expect_popup() as popup:
        page.click("[data-plex-join]")

    expect(page.locator("#plex-oauth-error")).to_have_text(
        "Plex sign-in failed. Try again, or contact your server admin."
    )
    if not popup.value.is_closed():
        popup.value.wait_for_event("close")
    assert plex.names == (["Kino 😀", None] if name == "Kino 😀" else [None])

    # The next click starts again.
    plex.answers = []
    _open_plex(page, "[data-plex-join]")
    expect(page.locator("#plex-oauth-error")).to_be_hidden()


def test_the_pin_of_the_setup_has_no_name(page: Page, site_url, session, plex):
    _set(session, "server_name", "Kino 😀")
    page.goto(f"{site_url}/setup/")
    page.fill("input[name='username']", "owner")
    page.fill("input[name='password']", "Passw0rd1234")
    page.fill("input[name='confirm']", "Passw0rd1234")
    page.click("button[type='submit']")
    page.wait_for_url("**/setup/passkey")
    page.goto(f"{site_url}/setup/server")
    page.locator("label:has(input[value='plex'])").click()

    _open_plex(page, "#plex-signin")

    assert plex.names == [None]
    assert plex.headers == {"Wizarr"}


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
