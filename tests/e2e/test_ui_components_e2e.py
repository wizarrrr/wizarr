"""The shared UI behaviour (js/ui/) on the components demo page.

The app runs in a thread of this process, on the database of the session app.
"""

import re
import threading
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from tests.conftest import TestConfig

VENDOR = Path(__file__).resolve().parents[2] / "app/static/js/vendor"

# Without the vendor assets, the browser loads neither htmx nor Alpine.
pytestmark = pytest.mark.skipif(
    not (VENDOR / "alpine.min.js").exists() or not (VENDOR / "htmx.min.js").exists(),
    reason="run npm --prefix app/static run build first",
)


@pytest.fixture(scope="module")
def app_url(app):
    server = make_server("127.0.0.1", 0, create_app(TestConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def demo(page: Page, app_url, admin_user):
    page.goto(f"{app_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)
    page.goto(f"{app_url}/admin/_components")
    page.wait_for_load_state("networkidle")
    return page.locator('[data-theme-scope="light"]')


def test_dialog_opens_and_esc_closes_it(demo, page: Page):
    dialog = demo.locator("#light-dialog")

    demo.get_by_role("button", name="Open dialog").click()
    expect(dialog).to_have_attribute("open", "")
    # Centred, also inside a space-y-* parent.
    box = dialog.bounding_box()
    assert abs(box["y"] + box["height"] / 2 - page.viewport_size["height"] / 2) < 2
    page.keyboard.press("Escape")
    expect(dialog).not_to_have_attribute("open", "")


def test_htmx_swap_opens_the_dialog(demo):
    demo.get_by_role("button", name="Load with htmx").click()

    dialog = demo.locator("#light-htmx-dialog")
    expect(dialog).to_have_attribute("open", "")
    expect(dialog.locator("[data-demo-loaded]")).to_be_visible()


def test_disclosure_and_tabs(demo, page: Page):
    trigger = demo.get_by_role("button", name="Disclosure")
    expect(trigger).to_have_attribute("aria-expanded", "false")
    trigger.click()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(demo.get_by_text("The panel of the disclosure.")).to_be_visible()

    demo.get_by_role("tab", name="Second").click()
    page.keyboard.press("ArrowRight")
    expect(demo.get_by_role("tab", name="Third")).to_have_attribute(
        "aria-selected", "true"
    )
    expect(demo.get_by_role("tabpanel")).to_have_text("Third panel.")


def test_confirm_dialog_cancel_and_continue(demo, page: Page):
    confirm = page.locator("#ui-confirm")

    demo.get_by_role("button", name="uiConfirm()").click()
    expect(confirm).to_have_attribute("open", "")
    confirm.get_by_role("button", name="Cancel").click()
    expect(demo.locator("[data-demo-result]")).to_have_text("You chose Cancel.")

    demo.get_by_role("button", name="Confirm before submit").click()
    expect(confirm.get_by_role("button", name="Delete")).to_be_visible()
    with page.expect_navigation():
        confirm.get_by_role("button", name="Delete").click()
    assert re.search(r"/admin/_components\??$", page.url)


def test_copy_text_shows_copied(demo, page: Page, app_url):
    page.context.grant_permissions(
        ["clipboard-read", "clipboard-write"], origin=app_url
    )

    demo.get_by_role("button", name="Copy").click()

    expect(demo.get_by_text("Copied!")).to_be_visible()
    assert (
        page.evaluate("navigator.clipboard.readText()")
        == "https://wizarr.example/j/DEMO123"
    )
