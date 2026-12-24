"""End-to-end test of the whole journey of a Jellyfin invitee in a browser.

Invite page -> account form -> wizard steps -> done page. The live server
runs in another process, so a small fake Jellyfin API in this process takes
the account requests.
"""

import contextlib
import json
import multiprocessing
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
from playwright.sync_api import Page, expect

# The live_server fixture cannot pickle its server function with "spawn".
with contextlib.suppress(RuntimeError):
    multiprocessing.set_start_method("fork", force=True)

from app.extensions import db
from app.models import (
    Invitation,
    MediaServer,
    User,
    WizardStep,
    invitation_servers,
    invitation_users,
)

HTMX_ASSET = Path(__file__).resolve().parents[2] / "app/static/js/vendor/htmx.min.js"

# Without the vendor assets, the browser does not load htmx and Alpine.
pytestmark = pytest.mark.skipif(
    not HTMX_ASSET.exists(),
    reason="The assets are not built. Run 'npm ci && npm run build' in app/static.",
)

CODE = "JOURNEY01"
SERVER_NAME = "Journey Jellyfin"
EXTERNAL_URL = "https://watch.example.com"


class FakeJellyfin(BaseHTTPRequestHandler):
    """The Jellyfin API calls of a sign-up. It records the new user names."""

    created: ClassVar[list[str]] = []

    def _send(self, status, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/Library/MediaFolders"):
            self._send(200, {"Items": []})
        elif self.path.startswith("/Users/"):
            self._send(200, {"Id": "journey-user", "Policy": {}})
        else:
            self._send(200, {})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/Users/New":
            FakeJellyfin.created.append(body["Name"])
            self._send(200, {"Id": "journey-user", "Name": body["Name"]})
        else:
            self._send(204)

    def log_message(self, *args):
        pass


@pytest.fixture
def fake_jellyfin():
    FakeJellyfin.created = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeJellyfin)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def journey_invite(live_server, fake_jellyfin):
    """A Jellyfin invitation and two steps after the sign-up.

    The live_server fixture has session scope and can use the app of another
    e2e module, so this fixture writes to the database of that app.
    """
    with live_server.app.app_context():
        server = MediaServer(
            name=SERVER_NAME,
            server_type="jellyfin",
            url=fake_jellyfin,
            api_key="journey-key",
            external_url=EXTERNAL_URL,
        )
        invitation = Invitation(code=CODE, used=False, unlimited=True)
        invitation.servers = [server]
        db.session.add(invitation)
        db.session.add_all(
            WizardStep(
                server_type="jellyfin",
                category="post_invite",
                position=position,
                markdown=markdown,
            )
            for position, markdown in enumerate(["# First tip", "# Last tip"])
        )
        db.session.commit()

    yield

    with live_server.app.app_context():
        WizardStep.query.filter_by(server_type="jellyfin").delete()
        db.session.execute(invitation_users.delete())
        db.session.execute(invitation_servers.delete())
        User.query.filter_by(code=CODE).delete()
        Invitation.query.filter_by(code=CODE).delete()
        MediaServer.query.filter_by(name=SERVER_NAME).delete()
        db.session.commit()


def test_jellyfin_invitee_goes_from_the_invite_to_the_done_page(
    page: Page, live_server, journey_invite
):
    # The invite page: one card, one button.
    page.goto(f"{live_server.url()}/j/{CODE}")
    expect(page.locator("h1")).to_have_text("You've been invited!")
    expect(page.locator("#page-header")).to_contain_text(SERVER_NAME)
    expect(page.locator("#form-screen")).to_be_hidden()

    # The account form opens in the same card, with the focus in it.
    page.click("#accept-invite-btn")
    expect(page.locator("#form-screen")).to_be_visible()
    expect(page.locator("#welcome-screen")).to_be_hidden()
    expect(page.locator("input[name='username']")).to_be_focused()
    expect(page.locator("#form-screen [aria-current='step']")).to_contain_text(
        "Account"
    )

    page.fill("input[name='username']", "journeyuser")
    page.fill("input[name='email']", "journey@example.com")
    page.fill("input[name='password']", "JourneyPassword123")
    page.fill("input[name='confirm_password']", "JourneyPassword123")
    page.click("#submit-btn")

    # The wizard: the steps after the sign-up, in the "Setup" part.
    expect(page.locator("#wizard-content")).to_contain_text("First tip")
    assert FakeJellyfin.created == ["journeyuser"]
    expect(page.locator("[aria-current='step']")).to_contain_text("Setup")
    expect(page.locator("#wizard-content")).to_contain_text("Step 1 of 2")

    next_button = page.locator("#wizard-next-btn-desktop")
    next_button.click()
    expect(page.locator("#wizard-content")).to_contain_text("Last tip")
    expect(page.locator("#wizard-content")).to_contain_text("Step 2 of 2")
    expect(page.locator("#wizard-prev-btn-desktop")).to_be_visible()

    # The last step opens the done page.
    expect(next_button).to_have_text("Finish")
    next_button.click()

    page.wait_for_url("**/wizard/complete")
    expect(page.locator("h1")).to_have_text("You're all set")
    expect(page.locator("[aria-current='step']")).to_contain_text("Done")
    open_link = page.get_by_role("link", name="Open Jellyfin")
    expect(open_link).to_have_attribute("href", EXTERNAL_URL)
    expect(page.locator("#wizard-done")).to_contain_text(SERVER_NAME)
