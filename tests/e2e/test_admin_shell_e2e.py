"""The admin shell in a real browser: the phone drawer, the theme toggle,
the create-invite sheet and the People tabs. The app runs in a thread of
this process, on the database of the session app, with CSRF on.
"""

import re
import threading

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import Invitation, MediaServer
from tests.conftest import TestConfig


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture(scope="module")
def admin_url(app):
    server = make_server("127.0.0.1", 0, create_app(CsrfConfig), threaded=True)  # type: ignore[arg-type]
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
    return page


def test_phone_drawer_opens_and_closes_after_a_navigation(signed_in: Page, admin_url):
    signed_in.set_viewport_size({"width": 390, "height": 844})
    signed_in.goto(f"{admin_url}/admin")
    menu = signed_in.get_by_role("button", name="Menu")
    people = signed_in.locator(".nav-btn[data-nav-match^='#users']")

    expect(people).to_be_hidden()
    menu.click()
    expect(menu).to_have_attribute("aria-expanded", "true")
    people.click()

    expect(signed_in.locator("#content h1")).to_have_text("People")
    expect(people).to_be_hidden()
    expect(people).to_have_attribute("aria-current", "page")


def test_theme_toggle_has_a_name_and_a_state(signed_in: Page, admin_url):
    signed_in.goto(f"{admin_url}/admin")
    toggle = signed_in.get_by_role("button", name="Dark mode")
    before = toggle.get_attribute("aria-pressed")

    toggle.click()

    expect(toggle).not_to_have_attribute("aria-pressed", before or "")


def test_new_invite_sheet_creates_an_invitation(signed_in: Page, admin_url, session):
    session.add(
        MediaServer(
            name="Sheet Server",
            server_type="jellyfin",
            url="http://sheet.local",
            api_key="k",
            verified=True,
        )
    )
    session.commit()
    signed_in.goto(f"{admin_url}/admin#invites")
    expect(signed_in.locator("#invite_table")).to_contain_text(
        "There are currently no invitations."
    )

    signed_in.click("#sidebar-new-invite")
    sheet = signed_in.locator("#invite-dialog")
    expect(sheet).to_be_visible()
    expect(sheet.get_by_text("You've been invited!")).to_be_visible()
    expect(sheet.locator("text=Expires in 1 day")).to_be_visible()
    sheet.get_by_text("1 week", exact=True).click()
    expect(sheet.locator("text=Expires in 1 week")).to_be_visible()
    sheet.get_by_role("button", name="Create Invitation").click()

    expect(sheet.locator("#link")).to_have_value(re.compile(r"/j/\w+$"))
    code = signed_in.locator("#link").input_value().rsplit("/", 1)[-1]
    # The table of People loads again (refreshInviteTable).
    expect(signed_in.locator("#invite_table")).to_contain_text(code)
    assert session.query(Invitation).filter_by(code=code).count() == 1


def test_people_tabs_switch_and_keep_their_hash(signed_in: Page, admin_url):
    signed_in.goto(f"{admin_url}/admin#users")
    expect(
        signed_in.locator("a.chip[aria-current='page'][href='#users']")
    ).to_be_visible()

    signed_in.click("a.chip[href='#expired']")

    expect(
        signed_in.locator("a.chip[aria-current='page'][href='#expired']")
    ).to_be_visible()
    assert signed_in.url.endswith("/admin#expired")
    expect(signed_in.locator("#expired_users_table")).to_contain_text(
        "No expired users found"
    )


def test_back_returns_to_the_previous_sections(signed_in: Page, admin_url):
    # Each sidebar click adds one history entry, and Back shows the section
    # of the URL hash again, with no page error.
    errors: list[str] = []
    signed_in.on("pageerror", lambda error: errors.append(str(error)))
    signed_in.goto(f"{admin_url}/admin")
    expect(signed_in.locator("#nowPlayingContent")).to_have_count(1)
    start = signed_in.evaluate("history.length")

    signed_in.locator(".nav-btn[data-nav-match^='#users']").click()
    expect(signed_in.locator("#content h1")).to_have_text("People")
    signed_in.locator(".nav-btn[data-nav-match='#servers']").click()
    expect(signed_in.locator("#content h1")).to_have_text("Servers")
    assert signed_in.evaluate("history.length") == start + 2

    signed_in.go_back()
    expect(signed_in.locator("#content h1")).to_have_text("People")
    assert signed_in.evaluate("location.hash") == "#users"
    expect(signed_in.locator(".nav-btn[aria-current='page']")).to_have_text("People")

    signed_in.go_back()
    expect(signed_in.locator("#nowPlayingContent")).to_have_count(1)
    assert signed_in.evaluate("location.hash") in ("", "#")
    expect(signed_in.locator(".nav-btn[aria-current='page']")).to_have_text("Home")
    assert errors == []


def test_keyboard_focus_stays_in_the_new_section(signed_in: Page, admin_url):
    # Enter on a People tab swaps #content, and the tab with the focus goes
    # away. The focus must go to the new section, not to <body>.
    signed_in.goto(f"{admin_url}/admin#users")
    tab = signed_in.locator("a.chip[href='#invites']")
    expect(tab).to_be_visible()
    # htmx binds the tab after the swap settles.
    signed_in.wait_for_load_state("networkidle")
    signed_in.wait_for_function(
        "() => document.querySelector(\"a.chip[href='#invites']\")['htmx-internal-data']"
    )

    tab.focus()
    signed_in.keyboard.press("Enter")

    expect(
        signed_in.locator("a.chip[aria-current='page'][href='#invites']")
    ).to_be_visible()
    signed_in.wait_for_function(
        "() => document.activeElement && document.activeElement.closest('#content')"
    )
    assert signed_in.evaluate("document.activeElement.tagName") == "H1"


def test_phone_drawer_is_modal(signed_in: Page, admin_url):
    # While the drawer is open, Tab stays out of the page behind it, and
    # Escape closes it and gives the focus back to the menu button.
    signed_in.set_viewport_size({"width": 390, "height": 844})
    signed_in.goto(f"{admin_url}/admin#users")
    expect(signed_in.locator("#content h1")).to_have_text("People")
    menu = signed_in.get_by_role("button", name="Menu")

    menu.click()

    inside = "() => !!document.activeElement.closest('aside')"
    signed_in.wait_for_function(inside)
    assert signed_in.evaluate("document.getElementById('main').inert") is True
    for _ in range(25):
        signed_in.keyboard.press("Tab")
        assert not signed_in.evaluate(
            "() => !!document.activeElement.closest('#main, #admin-shell > header')"
        )

    signed_in.keyboard.press("Escape")

    expect(menu).to_have_attribute("aria-expanded", "false")
    expect(menu).to_be_focused()
    assert signed_in.evaluate("document.getElementById('main').inert") is False


def test_skip_link_keeps_the_url(signed_in: Page, admin_url):
    # A "#content" hash in the URL would open Home after a reload.
    signed_in.goto(f"{admin_url}/admin#users")
    expect(signed_in.locator("#content h1")).to_have_text("People")

    signed_in.keyboard.press("Tab")
    expect(signed_in.get_by_role("link", name="Skip to content")).to_be_focused()
    signed_in.keyboard.press("Enter")

    expect(signed_in.locator("#content")).to_be_focused()
    assert signed_in.evaluate("location.hash") == "#users"
