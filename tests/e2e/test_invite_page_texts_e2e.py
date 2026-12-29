"""The words on the invite page in a browser."""

import threading
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from werkzeug.serving import make_server

from app import create_app
from app.models import Invitation, MediaServer, Settings
from tests.conftest import TestConfig

HTMX_ASSET = Path(__file__).resolve().parents[2] / "app/static/js/vendor/htmx.min.js"

# Without the vendor assets, the browser does not load Alpine.
pytestmark = pytest.mark.skipif(
    not HTMX_ASSET.exists(),
    reason="The assets are not built. Run 'npm ci && npm run build' in app/static.",
)

CODE = "WELCOME804"


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture(scope="module")
def site_url(app):
    server = make_server("127.0.0.1", 0, create_app(CsrfConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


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
