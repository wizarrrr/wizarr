"""The bundle list of an admin and the help page with a public bundle (#1579).

The copy button of a public bundle copies the link with the address that
the admin sees. The action buttons of a bundle stay on one line on a wide
screen. A long bundle name does not make the help page wider than a phone.
The app runs in a thread of this process, on the database of the session app.
"""

import threading
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import Settings, WizardBundle, WizardBundleStep, WizardStep
from tests.conftest import TestConfig

VENDOR = Path(__file__).resolve().parents[2] / "app/static/js/vendor"

# Without the vendor assets, the browser loads neither htmx nor Alpine.
pytestmark = pytest.mark.skipif(
    not (VENDOR / "alpine.min.js").exists() or not (VENDOR / "htmx.min.js").exists(),
    reason="run npm --prefix app/static run build first",
)

LONG_WORD = "Supercalifragilisticexpialidociousmusicandbooksguide"  # 52 letters
# Record the text that the page copies: a headless browser has no clipboard
# permission by default.
RECORD_CLIPBOARD = """
window.__copied = [];
Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: (text) => { window.__copied.push(text); return Promise.resolve(); } },
});
"""


@pytest.fixture(scope="module")
def app_url(app):
    server = make_server("127.0.0.1", 0, create_app(TestConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def _bundle(session, name: str, *, is_public: bool) -> int:
    bundle = WizardBundle(
        name=name, description="How to listen on each device", is_public=is_public
    )
    step = WizardStep(
        server_type="custom",
        category="post_invite",
        position=WizardStep.query.count(),
        title="Welcome",
        markdown="# Welcome",
    )
    session.add_all([bundle, step])
    session.flush()
    session.add(WizardBundleStep(bundle_id=bundle.id, step_id=step.id, position=0))
    session.commit()
    return bundle.id


@pytest.fixture
def bundle_ids(session):
    return {
        "public": _bundle(session, "Music guide", is_public=True),
        "private": _bundle(session, "Family", is_public=False),
    }


def _open_bundle_list(page: Page, app_url: str) -> None:
    page.goto(f"{app_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)
    # The login lands on /admin: a new hash alone does not load the page again.
    page.goto(f"{app_url}/admin#settings")
    page.reload()
    page.locator('[hx-get="/settings/wizard/"]').first.click()
    page.locator('[data-tab="custom"]').click()
    expect(page.locator("[data-public-bundle]")).to_be_visible()


def test_copy_button_copies_the_public_link(
    page: Page, app_url, admin_user, session, bundle_ids
):
    session.add(Settings(key="wizard_acl_enabled", value="false"))
    session.commit()
    page.add_init_script(RECORD_CLIPBOARD)
    _open_bundle_list(page, app_url)
    buttons = page.get_by_role("button", name="Copy the public link")
    expect(buttons).to_have_count(1)  # the private bundle has no link

    buttons.click()

    expect(page.locator("[data-copy-path] [role=status]")).to_have_text(
        "Link has been copied to clipboard!"
    )
    link = f"{app_url}/wizard/guide/{bundle_ids['public']}/0"
    assert page.evaluate("window.__copied") == [link]
    # The copied link opens the guide for a visitor.
    visitor = page.context.browser.new_context()
    try:
        guide = visitor.new_page()
        assert guide.goto(link).status == 200
        expect(guide.locator("#wizard-content")).to_contain_text("Welcome")
    finally:
        visitor.close()


@pytest.mark.parametrize("width", [1280, 1440])
@pytest.mark.parametrize("protected", [False, True])
def test_bundle_actions_stay_on_one_line_on_a_wide_screen(
    page: Page, app_url, admin_user, session, bundle_ids, width, protected
):
    """A public bundle has one more button and, when protected, a long note."""
    session.add(Settings(key="wizard_acl_enabled", value=str(protected).lower()))
    session.commit()
    page.set_viewport_size({"width": width, "height": 900})
    _open_bundle_list(page, app_url)

    for header in page.locator("#tab-body header").all():
        boxes = [
            button.bounding_box()
            for button in header.locator(".btn").all()
            if button.is_visible()
        ]
        tops = {round(box["y"] + box["height"] / 2) for box in boxes if box}
        title = header.locator("h2").bounding_box()
        assert len(boxes) >= 5
        assert len(tops) == 1, f"The buttons wrap at {width} px: {sorted(tops)}"
        # The buttons are next to the name, not under the text.
        assert title is not None
        assert abs(tops.pop() - (title["y"] + title["height"] / 2)) < 24


@pytest.mark.parametrize("width", [320, 390])
def test_long_bundle_name_stays_in_the_help_page_on_a_phone(
    page: Page, app_url, session, width
):
    session.add(Settings(key="wizard_acl_enabled", value="false"))
    session.commit()
    _bundle(session, LONG_WORD, is_public=True)
    page.set_viewport_size({"width": width, "height": 844})

    page.goto(f"{app_url}/wizard/help")

    link = page.get_by_role("link", name=f"Open {LONG_WORD}")
    expect(link).to_be_visible()
    box = link.bounding_box()
    assert box is not None
    assert box["x"] >= 0
    assert box["x"] + box["width"] <= width
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    # The text stays in its button.
    assert link.evaluate("el => el.scrollWidth <= el.clientWidth")
