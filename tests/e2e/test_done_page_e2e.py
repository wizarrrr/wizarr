"""The done page on a phone: each button of a server tile is one line.

With two buttons side by side, "Get the app" wrapped to two lines at
390 px. The app runs in a thread of this process, on the database of the
session app; the session of a finished sign-up comes from the test client
of that app.
"""

import threading

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import Invitation, MediaServer
from app.services import server_address
from app.services.invite_code_manager import InviteCodeManager
from tests.conftest import TestConfig

CODE = "DONEPHONE"
TILES = "#wizard-done li[aria-labelledby^='done-server']"
BUTTONS = TILES + " a.btn"
# Longer labels than English, as a translation can be.
LONG_LABELS = {
    "Get the app": "Télécharger l'application",
    "Open Audiobookshelf": "Audiobookshelf öffnen",
}


@pytest.fixture(scope="module")
def done_app(app):
    test_app = create_app(TestConfig)
    server = make_server("127.0.0.1", 0, test_app, threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield test_app, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def finished_signup(page: Page, done_app, session):
    """An invitation for two servers, and a browser at the end of its wizard."""
    test_app, url = done_app
    servers = [
        MediaServer(
            name=name,
            server_type=server_type,
            url="http://192.168.1.20",
            external_url=f"https://{server_type}.example.com",
            api_key="k",
        )
        for name, server_type in (
            ("Family Audiobooks", "audiobookshelf"),
            ("Family Jellyfin", "jellyfin"),
        )
    ]
    invitation = Invitation(code=CODE, unlimited=True)
    invitation.servers.extend(servers)
    session.add_all([*servers, invitation])
    session.commit()

    client = test_app.test_client()
    with client.session_transaction() as sess:
        sess[InviteCodeManager.STORAGE_KEY] = CODE
        sess[InviteCodeManager.PRE_WIZARD_COMPLETE_KEY] = True
        sess["wizard_access"] = CODE
    cookie = client.get_cookie(test_app.config.get("SESSION_COOKIE_NAME", "session"))
    page.context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": url}])
    page.set_viewport_size({"width": 390, "height": 844})
    return url


def _line_counts(page: Page) -> list[tuple[str, int]]:
    """The label of each tile button and its number of lines."""
    return page.evaluate(
        """(selector) => [...document.querySelectorAll(selector)].map((a) => {
            const label = [...a.querySelectorAll('span')].find((s) => s.textContent.trim())
                || a;
            const range = document.createRange();
            range.selectNodeContents(label);
            const tops = new Set([...range.getClientRects()].map((r) => Math.round(r.top)));
            return [a.textContent.trim(), tops.size];
        })""",
        BUTTONS,
    )


def test_tile_buttons_fit_one_line_on_a_phone(page: Page, finished_signup):
    page.goto(f"{finished_signup}/wizard/complete")
    expect(page.locator(TILES)).to_have_count(2)

    counts = _line_counts(page)
    assert len(counts) == 4
    assert all(lines == 1 for _label, lines in counts), counts

    # A translation can be longer: the buttons still have room for it.
    page.evaluate(
        """([selector, labels]) => document.querySelectorAll(`${selector} span, ${selector}`)
            .forEach((node) => {
                for (const child of node.childNodes) {
                    const text = child.nodeType === 3 ? child.textContent.trim() : '';
                    if (labels[text]) child.textContent = labels[text];
                }
            })""",
        [BUTTONS, LONG_LABELS],
    )
    counts = _line_counts(page)
    assert any("Télécharger" in label for label, _lines in counts)
    assert all(lines == 1 for _label, lines in counts), counts


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", "https://jellyfin.example.com"),
        ("localhost", "https://jellyfin.vpn.example.com"),
    ],
)
def test_tile_opens_the_url_for_the_address_of_the_visitor(
    page: Page, finished_signup, session, host, expected
):
    server = MediaServer.query.filter_by(server_type="jellyfin").one()
    server_address.store(server.id, {"localhost": "https://jellyfin.vpn.example.com"})
    session.commit()
    url = finished_signup.replace("127.0.0.1", host)
    page.context.add_cookies(
        [
            {"name": c["name"], "value": c["value"], "url": url}
            for c in page.context.cookies()
        ]
    )

    page.goto(f"{url}/wizard/complete")

    tile = page.locator(TILES).filter(has_text="Family Jellyfin")
    expect(tile.locator("a.btn").first).to_have_attribute("href", expected)
