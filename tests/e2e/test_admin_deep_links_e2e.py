"""A reload of /admin#<section> opens that section, not the dashboard.

admin.html loads the page of the URL hash into #content. The "/home" loader
must not also run for those hashes: the response that came last replaced the
deep-linked page. The app runs in a thread of this process, on the database
of the session app.
"""

import threading
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from tests.conftest import TestConfig

SECTIONS = {
    "#invites": "/invites",
    "#users": "/users",
    "#expired": "/expired-users",
    "#servers": "/settings/servers",
    "#activity": "/activity",
    "#settings": "/settings",
    "#profile": "/profile",
}


@pytest.fixture(scope="module")
def admin_url(app):
    server = make_server("127.0.0.1", 0, create_app(TestConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def signed_in(page: Page, admin_url, admin_user):
    page.goto(f"{admin_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)
    page.wait_for_load_state("networkidle")
    return page


def _paths_requested_by(page: Page, url: str, wait_for: str, *, reload=False):
    """Open *url* and give the paths of all requests up to the *wait_for* response.

    htmx runs all the "load" triggers of the page in one pass. When the
    response of one loader comes, the request of each other loader is sent.
    """
    paths: list[str] = []
    page.on("request", lambda request: paths.append(urlparse(request.url).path))
    page.goto(url)
    with page.expect_response(lambda response: urlparse(response.url).path == wait_for):
        if reload:
            page.reload()
        else:
            page.goto(url)
    return paths


@pytest.mark.parametrize("hash_", SECTIONS)
def test_reload_of_a_deep_link_opens_its_section(signed_in: Page, admin_url, hash_):
    paths = _paths_requested_by(
        signed_in, f"{admin_url}/admin{hash_}", SECTIONS[hash_], reload=True
    )

    assert "/home" not in paths
    expect(signed_in.locator("#content")).not_to_be_empty()
    expect(signed_in.locator("#nowPlayingContent")).to_have_count(0)


def test_admin_without_a_hash_opens_the_dashboard(signed_in: Page, admin_url):
    paths = _paths_requested_by(signed_in, f"{admin_url}/admin", "/home")

    assert not set(SECTIONS.values()) & set(paths)
    expect(signed_in.locator("#nowPlayingContent")).to_have_count(1)


def test_reload_of_a_person_link_opens_the_person_page(
    signed_in: Page, admin_url, session
):
    from app.models import User

    user = User(token="t-deep", username="deep_link", code="None")
    session.add(user)
    session.commit()

    paths = _paths_requested_by(
        signed_in, f"{admin_url}/admin#user/{user.id}", f"/user/{user.id}", reload=True
    )

    assert "/home" not in paths
    expect(signed_in.locator("#person-page")).to_contain_text("deep_link")
    expect(signed_in.locator(".nav-btn[aria-current='page']")).to_have_text("People")


def test_link_to_a_missing_person_says_so(signed_in: Page, admin_url):
    signed_in.goto(f"{admin_url}/admin#user/999999")

    expect(signed_in.locator("#content")).to_contain_text("Something's missing.")
    signed_in.locator("#content").get_by_role("link", name="Home").click()
    expect(signed_in.locator("#nowPlayingContent")).to_have_count(1)
