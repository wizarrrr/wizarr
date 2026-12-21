"""The "What's new" dialog in a real browser: an admin from before the
upgrade sees it after the sign-in, "Show me" opens People, and after a
reload it does not open again. The app runs in a thread of this process, on
the database of the session app, with CSRF on.
"""

import threading

import pytest
from playwright.sync_api import Page, expect
from werkzeug.serving import make_server

from app import create_app
from app.models import MediaServer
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
def old_install(admin_user, session):
    """An install from before the upgrade: a server, and an admin account
    with no edition yet."""
    session.add(
        MediaServer(
            name="Home Server",
            server_type="jellyfin",
            url="http://jellyfin.invalid",
            api_key="k",
            verified=True,
        )
    )
    admin_user.whats_new_seen = None
    session.commit()


def _sign_in(page: Page, admin_url):
    page.goto(f"{admin_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")


@pytest.fixture
def upgraded(page: Page, admin_url, old_install):
    """The admin of the old install signs in."""
    _sign_in(page, admin_url)
    return page


def _seen(page: Page):
    return page.expect_response(
        lambda r: r.url.endswith("/whats-new/seen") and r.request.method == "POST"
    )


def test_show_me_opens_people_and_the_dialog_stays_closed(
    upgraded: Page, admin_user, session
):
    page = upgraded
    dialog = page.get_by_role("dialog", name="Welcome to the new Wizarr")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("heading", name="Home and Needs you")).to_be_visible()
    dialog.get_by_role("button", name="Next").click()
    people = dialog.get_by_role("heading", name="People", exact=True)
    expect(people).to_be_visible()

    with _seen(page) as seen:
        dialog.get_by_role("link", name="Show me").filter(visible=True).click()

    assert seen.value.status == 204
    expect(dialog).to_be_hidden()
    expect(page.locator("#content h1")).to_have_text("People")
    assert page.url.endswith("/admin#users")
    expect(page.locator("#content h1")).to_be_focused()

    page.reload()

    expect(page.locator("#content h1")).to_have_text("People")
    expect(page.locator("#whats-new-loader")).to_have_count(0)
    expect(dialog).to_be_hidden()
    session.refresh(admin_user)
    assert admin_user.whats_new_seen is not None


def test_escape_dismisses_and_the_account_menu_opens_it_again(upgraded: Page):
    page = upgraded
    dialog = page.get_by_role("dialog", name="Welcome to the new Wizarr")
    expect(dialog).to_be_visible()

    with _seen(page) as seen:
        page.keyboard.press("Escape")

    assert seen.value.status == 204
    expect(dialog).to_be_hidden()
    page.reload()
    expect(page.locator("#content h1")).to_be_visible()
    expect(dialog).to_be_hidden()

    page.locator("#account-menu-button").click()
    page.get_by_role("button", name="What's new").click()

    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("heading", name="Home and Needs you")).to_be_visible()
    dialog.get_by_role("button", name="Got it").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#account-menu-button")).to_be_focused()

    # A second open on the same page: one arrow key moves one card.
    page.locator("#account-menu-button").click()
    page.get_by_role("button", name="What's new").click()
    expect(dialog.get_by_role("heading", name="Home and Needs you")).to_be_visible()
    page.keyboard.press("ArrowRight")
    expect(dialog.get_by_role("heading", name="People", exact=True)).to_be_visible()


def test_arrow_keys_work_after_a_click_on_the_title(upgraded: Page):
    page = upgraded
    dialog = page.get_by_role("dialog", name="Welcome to the new Wizarr")
    expect(dialog).to_be_visible()

    # The title takes no focus: the focus goes to the <dialog>, outside the
    # cards.
    page.locator("#whats-new-title").click()
    assert page.evaluate(
        "!document.querySelector('[x-data=\"whatsNew\"]').contains(document.activeElement)"
    )
    page.keyboard.press("ArrowRight")

    expect(dialog.get_by_role("heading", name="People", exact=True)).to_be_visible()
    page.keyboard.press("ArrowLeft")
    expect(dialog.get_by_role("heading", name="Home and Needs you")).to_be_visible()
