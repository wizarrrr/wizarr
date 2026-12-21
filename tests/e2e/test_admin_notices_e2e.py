"""The security notices of the admin shell in a real browser.

The duplicate-admins and reverse-proxy notices show above every admin
section, also after a deep link, and "Needs you" on Home lists them too. A
closed proxy notice stays closed and leaves no empty "Needs you" card. The
app runs in a thread of this process, on the database of the session app.
"""

import threading

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import AdminAccount, MediaServer
from tests.conftest import TestConfig


@pytest.fixture(scope="module")
def admin_url(app):
    server = make_server("127.0.0.1", 0, create_app(TestConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def _sign_in(page: Page, admin_url):
    page.goto(f"{admin_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)


def test_deep_link_shows_the_duplicate_admins_notice(
    page: Page, admin_url, admin_user, session
):
    session.add(AdminAccount(username="TestAdmin"))
    session.commit()
    _sign_in(page, admin_url)

    page.goto(f"{admin_url}/admin#users")

    expect(page.locator("#content h1")).to_have_text("People")
    notice = page.locator("#duplicate-admins-notice")
    expect(notice).to_be_visible()
    expect(notice).to_contain_text("TestAdmin")


def test_closed_proxy_notice_leaves_no_empty_needs_you_card(
    page: Page, admin_url, admin_user, session, monkeypatch
):
    # Without a media server, the card also offers to finish the setup. The
    # health check does not reach this server: keep it out of the card too.
    session.add(MediaServer(name="J", server_type="jellyfin", url="http://127.0.0.1:9"))
    session.commit()
    monkeypatch.setattr("app.services.needs_you._offline_servers", list)
    # A request with X-Forwarded-For comes through a proxy; the test app does
    # not trust proxy headers, so the notice shows.
    page.set_extra_http_headers({"X-Forwarded-For": "203.0.113.9"})
    _sign_in(page, admin_url)
    page.goto(f"{admin_url}/admin#users")
    expect(page.locator("#proxy-headers-notice")).to_be_visible()

    page.goto(f"{admin_url}/admin")
    card = page.locator("section[aria-labelledby='needs-you-title']")
    expect(card).to_be_visible()
    expect(card.locator(".badge")).to_have_text("1")

    card.locator("[data-needs-you='proxy']").get_by_role("button", name="Close").click()

    expect(card).to_be_hidden()
    expect(page.locator("#proxy-headers-notice")).to_be_hidden()
    page.reload()
    expect(page.locator("#nowPlayingContent")).to_have_count(1)
    page.wait_for_load_state("networkidle")
    expect(page.locator("section[aria-labelledby='needs-you-title']")).to_be_hidden()
    expect(page.locator("#proxy-headers-notice")).to_be_hidden()
