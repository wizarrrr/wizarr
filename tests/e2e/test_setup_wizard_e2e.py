"""The setup wizard in a browser: from a fresh install to the dashboard.

Account -> passkey offer -> Jellyfin server (with "Test Connection") ->
libraries -> first invitation -> the idea of Wizarr Cloud -> Done ->
Dashboard. The app runs with CSRF on, in a thread of this process, on the
database of the session app. A small fake Jellyfin API in this process
answers the connection check, the library scan and the user sync.
"""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Page, expect
from werkzeug.serving import make_server

from app import create_app
from app.models import AdminAccount, Invitation, Library, MediaServer, Settings
from tests.conftest import TestConfig

HTMX_ASSET = Path(__file__).resolve().parents[2] / "app/static/js/vendor/htmx.min.js"

# Without the vendor assets, the browser does not load htmx and Alpine.
pytestmark = pytest.mark.skipif(
    not HTMX_ASSET.exists(),
    reason="The assets are not built. Run 'npm ci && npm run build' in app/static.",
)

LIBRARIES = [
    {"Id": "lib-movies", "Name": "Movies"},
    {"Id": "lib-shows", "Name": "Shows"},
]


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


class FakeJellyfin(BaseHTTPRequestHandler):
    """The Jellyfin API calls of the wizard. It records the request paths."""

    paths: ClassVar[list[str]] = []

    def _send(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        FakeJellyfin.paths.append(self.path.split("?", 1)[0])
        if self.path.startswith("/Library/MediaFolders"):
            self._send({"Items": LIBRARIES})
        elif self.path.startswith(("/Users", "/Sessions")):
            self._send([])
        else:
            self._send({})

    def log_message(self, *args):
        pass


@pytest.fixture
def fake_jellyfin():
    FakeJellyfin.paths = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeJellyfin)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def setup_url(app):
    server = make_server("127.0.0.1", 0, create_app(CsrfConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def hosts(page: Page):
    """Each host that a page of this browser asks for something."""
    asked = set()
    page.context.on("request", lambda request: asked.add(urlsplit(request.url).netloc))
    return asked


def test_first_admin_goes_through_the_wizard_to_the_dashboard(
    page: Page, setup_url, fake_jellyfin, session, hosts
):
    # Step 1: the account of the first admin.
    page.goto(f"{setup_url}/setup/")
    expect(page.locator("#setup-progress")).to_contain_text("Step 1 of 5")
    page.fill("input[name='username']", "owner")
    page.fill("input[name='password']", "Passw0rd1234")
    page.fill("input[name='confirm']", "Passw0rd1234")
    page.click("button[type='submit']")

    # The passkey offer. The page uses plain HTTP, so the button is off.
    page.wait_for_url("**/setup/passkey")
    expect(page.locator("h1")).to_have_text("Add a passkey now")
    expect(page.locator("#passkey-list")).to_contain_text("No passkeys registered")
    expect(page.locator("#setup-add-passkey")).to_be_disabled()
    page.click("#setup-continue")

    # Step 2: the type picker, then the fields of Jellyfin.
    page.wait_for_url("**/setup/server")
    expect(page.locator("#setup-progress")).to_contain_text("Step 2 of 5")
    expect(page.locator("#server_url")).to_be_hidden()
    page.locator("label:has(input[value='jellyfin'])").click()
    expect(page.locator("#api_key")).to_be_visible()
    expect(page.locator("#api_key_plex")).to_be_hidden()
    expect(page.locator("#server_name")).to_have_attribute("placeholder", "Jellyfin")
    expect(page.locator("#server_url")).to_have_attribute(
        "placeholder", "http://192.168.1.10:8096"
    )
    page.locator("label:has(input[value='plex'])").click()
    expect(page.locator("#server_url")).to_have_attribute(
        "placeholder", "http://192.168.1.10:32400"
    )
    page.locator("label:has(input[value='jellyfin'])").click()
    page.fill("#server_url", fake_jellyfin)
    page.fill("#api_key", "jf-key")
    page.fill("#external_url", "https://watch.example.com")
    page.fill("#server_name", "Den Jellyfin")
    page.click("#setup-test-connection")
    expect(page.locator("#connection-result")).to_contain_text("Connected")
    assert "/System/Info" in FakeJellyfin.paths
    page.click("#setup-server-save")

    # Step 3: the libraries of the server. "Shows" is not a default.
    page.wait_for_url("**/setup/libraries")
    shows = page.locator("#setup-libraries label.chip", has_text="Shows")
    expect(shows).to_be_visible()
    expect(page.locator("#setup-libraries input:checked")).to_have_count(2)
    shows.click()
    page.click("#setup-libraries-save")

    # Step 4: the first invitation and its link.
    page.wait_for_url("**/setup/invite")
    expect(page.locator("#setup-progress")).to_contain_text("Step 4 of 5")
    page.select_option("#expires", "month")
    page.click("#setup-invite-create")
    expect(page.locator("#link")).to_have_value(re.compile(r"/j/[A-Z0-9]{10}$"))
    page.click("#setup-invite-continue")

    # The idea of Wizarr Cloud. It is not a step, and "Continue" goes on.
    page.wait_for_url("**/setup/cloud")
    expect(page.locator("#setup-progress")).to_contain_text("Step 4 of 5")
    expect(page.locator("h1")).to_have_text("Share Jellyfin outside your home?")
    page.click("#setup-cloud-continue")

    # Step 5: the summary, then the dashboard.
    page.wait_for_url("**/setup/done")
    expect(page.locator("#setup-summary [data-done='true']")).to_have_count(4)
    expect(page.locator("#setup-summary")).to_contain_text(
        "1 library in new invitations"
    )
    page.click("#setup-finish")

    page.wait_for_url(re.compile(r"/admin$"))
    # The whole wizard asked only Wizarr for something.
    assert hosts == {urlsplit(setup_url).netloc}
    expect(page.locator("#serverHealthContainer")).to_contain_text("Den Jellyfin")
    expect(page.locator("[data-needs-you='finish-setup']")).to_have_count(0)
    page.goto(f"{setup_url}/setup/")
    page.wait_for_url(re.compile(r"/admin$"))

    session.expire_all()
    assert [a.username for a in AdminAccount.query.all()] == ["owner"]
    server = MediaServer.query.one()
    assert (server.name, server.url, server.external_url) == (
        "Den Jellyfin",
        fake_jellyfin,
        "https://watch.example.com",
    )
    assert {lib.name: lib.enabled for lib in Library.query.all()} == {
        "Movies": True,
        "Shows": False,
    }
    invitation = Invitation.query.one()
    assert [s.id for s in invitation.servers] == [server.id]


def test_step_2_shows_the_fields_of_the_type_after_back(page: Page, setup_url, session):
    """The browser restores the chosen type after Back, after Alpine started."""
    page.goto(f"{setup_url}/setup/")
    page.fill("input[name='username']", "owner")
    page.fill("input[name='password']", "Passw0rd1234")
    page.fill("input[name='confirm']", "Passw0rd1234")
    page.click("button[type='submit']")
    page.wait_for_url("**/setup/passkey")
    page.goto(f"{setup_url}/setup/server")
    page.locator("label:has(input[value='emby'])").click()
    page.fill("#server_url", "http://192.168.1.5:8096")

    page.click("[data-setup-later]")
    page.wait_for_url("**/setup/done")
    page.go_back()
    page.wait_for_url("**/setup/server")

    expect(page.locator("input[value='emby']")).to_be_checked()
    expect(page.locator("#server_url")).to_be_visible()
    expect(page.locator("#server_url")).to_have_value("http://192.168.1.5:8096")
    expect(page.locator("#api_key")).to_be_visible()
    expect(page.locator("#server_name")).to_have_attribute("placeholder", "Emby")
    expect(page.locator("#setup-server-save")).to_be_enabled()


# ── Between step 4 and step 5: the idea of Wizarr Cloud ──────────────────


@pytest.fixture
def invited(page: Page, setup_url, session):
    """The admin made the first invitation, and its link shows."""

    def start(server_type="jellyfin"):
        page.goto(f"{setup_url}/setup/")
        page.fill("input[name='username']", "owner")
        page.fill("input[name='password']", "Passw0rd1234")
        page.fill("input[name='confirm']", "Passw0rd1234")
        page.click("button[type='submit']")
        page.wait_for_url("**/setup/passkey")
        session.add(
            MediaServer(
                name="Den",
                server_type=server_type,
                url="http://127.0.0.1:9",
                api_key="k",
            )
        )
        setting = Settings.query.filter_by(key="setup_pending").one()
        setting.value = "invite"
        session.commit()
        page.goto(f"{setup_url}/setup/invite")
        page.click("#setup-invite-create")
        expect(page.locator("#link")).to_be_visible()
        return page

    return start


def test_back_reload_and_a_closed_tab_at_the_cloud_page(invited, setup_url):
    page = invited()
    page.click("#setup-invite-continue")
    page.wait_for_url("**/setup/cloud")

    page.reload()
    expect(page.locator("#setup-cloud-continue")).to_be_visible()
    page.go_back()
    page.wait_for_url("**/setup/invite?created=*")
    expect(page.locator("#link")).to_have_value(re.compile(r"/j/[A-Z0-9]{10}$"))
    page.go_forward()
    page.wait_for_url("**/setup/cloud")
    page.click("#setup-cloud-continue")
    page.wait_for_url("**/setup/done")
    page.go_back()
    page.wait_for_url("**/setup/cloud")

    # The admin closes the tab here and opens the wizard again.
    tab = page.context.new_page()
    page.close()
    tab.goto(f"{setup_url}/setup/")
    tab.wait_for_url("**/setup/done")
    expect(tab.locator("#setup-summary")).to_be_visible()


def test_do_this_later_at_the_invitation_also_shows_the_cloud_page(
    invited, setup_url, session
):
    page = invited()
    session.query(Invitation).delete()
    session.commit()
    page.goto(f"{setup_url}/setup/invite")

    page.click("[data-setup-later]")

    page.wait_for_url("**/setup/cloud")
    page.click("#setup-cloud-continue")
    page.wait_for_url("**/setup/done")
    # The invitation is still to do.
    page.goto(f"{setup_url}/setup/")
    page.wait_for_url("**/setup/invite")


def test_the_cloud_link_opens_a_new_tab_and_hides_the_address(invited, hosts):
    page = invited()
    page.click("#setup-invite-continue")
    page.wait_for_url("**/setup/cloud")
    page.wait_for_load_state("networkidle")
    assert "wizarr.dev" not in hosts
    # The test answers for the other site.
    asked = []

    def answer(route):
        asked.append(route.request)
        route.fulfill(body="<p>The other site</p>", content_type="text/html")

    page.context.route("https://wizarr.dev/**", answer)

    with page.context.expect_page() as opened:
        page.click("#setup-cloud-link")

    other = opened.value
    expect(other.locator("p")).to_have_text("The other site")
    assert other.url == "https://wizarr.dev/cloud?from=setup"
    assert "referer" not in asked[0].headers
    assert other.evaluate("[document.referrer, window.opener]") == ["", None]
    assert page.url.endswith("/setup/cloud")


@pytest.mark.parametrize("server_type", ["jellyfin", "cwng"])
def test_a_phone_shows_the_idea_and_the_drawing_at_once(invited, server_type):
    page = invited(server_type)
    page.set_viewport_size({"width": 390, "height": 844})
    page.click("#setup-invite-continue")
    page.wait_for_url("**/setup/cloud")

    drawing = page.locator("#setup-cloud-drawing").bounding_box()

    assert drawing
    assert drawing["y"] + drawing["height"] <= 844
    # The names stay under their part of the drawing, in one line each.
    names = page.locator("#setup-cloud-drawing figcaption span")
    expect(names).to_have_text(["Guests", "Secure tunnel", "Your server"])
    assert {round(name.bounding_box()["height"]) for name in names.all()} == {20}
    page.set_viewport_size({"width": 320, "height": 640})
    assert page.evaluate("document.documentElement.scrollWidth") == 320
