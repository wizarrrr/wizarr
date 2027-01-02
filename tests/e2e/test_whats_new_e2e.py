"""The "What's new" dialog in a real browser: an admin from before the
upgrade sees it after the sign-in, "Show me" opens People, and after a
reload it does not open again. The app runs in a thread of this process, on
the database of the session app, with CSRF on.

The tests of the dialog itself use the first edition (old_install). The
tests at the end use the latest edition, with its card for another site.
"""

import threading

import pytest
from playwright.sync_api import Page, expect
from werkzeug.serving import make_server

from app import create_app
from app.models import MediaServer, WizardStep
from app.services import whats_new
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
def home_server(session):
    session.add(
        MediaServer(
            name="Home Server",
            server_type="jellyfin",
            url="http://jellyfin.invalid",
            api_key="k",
            verified=True,
        )
    )
    session.commit()


@pytest.fixture
def old_install(home_server, admin_user, session, monkeypatch):
    """An install from before the upgrade: a server, and an admin account
    with no edition yet. Only the first edition exists, so that a new edition
    does not change the cards of these tests."""
    monkeypatch.setattr(whats_new, "EDITIONS", whats_new.EDITIONS[:1])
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


def test_show_me_closes_the_phone_menu_under_the_dialog(upgraded: Page):
    page = upgraded
    dialog = page.get_by_role("dialog", name="Welcome to the new Wizarr")
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    page.set_viewport_size({"width": 390, "height": 844})
    menu = page.locator("#menu-button")
    menu.click()
    page.click("#account-menu-button")
    page.click("#whats-new-button")
    dialog.get_by_role("button", name="Next").click()
    people = dialog.get_by_role("heading", name="People", exact=True)
    expect(people).to_be_visible()

    dialog.get_by_role("link", name="Show me").filter(visible=True).click()

    expect(page.locator("#content h1")).to_have_text("People")
    expect(menu).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#content h1")).to_be_focused()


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


def test_does_not_open_on_top_of_another_dialog(
    page: Page, admin_url, old_install, admin_user, session
):
    # Hold the cards until the create-invite sheet is open.
    held = []
    page.route("**/whats-new", lambda route: held.append(route))
    posts = []

    def record_seen(request):
        if request.url.endswith("/whats-new/seen"):
            posts.append(request)

    page.on("request", record_seen)
    _sign_in(page, admin_url)
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    assert held, "the shell did not load the cards"

    page.click("#sidebar-new-invite")
    sheet = page.locator("#invite-dialog")
    expect(sheet).to_be_visible()
    with page.expect_response("**/whats-new"):
        held[0].continue_()
    page.wait_for_function(
        "!document.getElementById('whats-new-loader').classList.contains('htmx-request')"
    )

    whats_new = page.locator("#whats-new")
    expect(whats_new).not_to_have_attribute("open", "")
    expect(page.locator("#whats-new-body")).to_be_empty()
    # A load that starts while the sheet is open sends no request.
    page.evaluate(
        "htmx.ajax('GET', '/whats-new', "
        "{source: '#whats-new-loader', target: '#whats-new-body'})"
    )
    page.wait_for_timeout(300)
    assert len(held) == 1
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    expect(whats_new).not_to_have_attribute("open", "")
    assert not posts
    session.refresh(admin_user)
    assert admin_user.whats_new_seen is None

    # The next full page load shows it.
    page.unroute("**/whats-new")
    page.reload()
    expect(page.get_by_role("dialog", name="Welcome to the new Wizarr")).to_be_visible()


def test_waits_for_a_click_that_started_before_it_opened(
    page: Page, admin_url, old_install
):
    held = []
    page.route("**/whats-new", lambda route: held.append(route))
    _sign_in(page, admin_url)
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    assert held, "the shell did not load the cards"

    # The admin presses the mouse on People. The cards arrive before the
    # mouse goes up.
    box = page.locator(".nav-btn[data-nav-match^='#users']").bounding_box()
    assert box
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    with page.expect_response("**/whats-new"):
        held[0].continue_()
    page.wait_for_function(
        "!document.getElementById('whats-new-loader').classList.contains('htmx-request')"
    )
    expect(page.locator("#whats-new")).not_to_have_attribute("open", "")
    page.unroute("**/whats-new")
    page.mouse.up()

    # The click reached People, then the dialog opens.
    expect(page.locator("#content h1")).to_have_text("People")
    dialog = page.get_by_role("dialog", name="Welcome to the new Wizarr")
    expect(dialog).to_be_visible()


# ── The latest edition, for an admin who closed the first one ──────────────


@pytest.fixture
def closed_the_first(page: Page, admin_url, home_server, admin_user, session):
    admin_user.whats_new_seen = whats_new.EDITIONS[0].id
    session.commit()
    _sign_in(page, admin_url)
    return page


def _go_to(dialog, title):
    dialog.get_by_role("button", name=title, exact=True).click()
    expect(dialog.get_by_role("heading", name=title)).to_be_visible()


def test_the_link_to_another_site_does_not_close_the_dialog(
    closed_the_first: Page, admin_user, session
):
    page = closed_the_first
    dialog = page.get_by_role("dialog", name="New in Wizarr")
    expect(dialog).to_be_visible()
    asked, seen_posts = [], []

    def answer(route):
        asked.append(route.request)
        route.fulfill(body="<p>The other site</p>", content_type="text/html")

    page.context.route("https://wizarr.dev/**", answer)
    page.on(
        "request",
        lambda r: seen_posts.append(r) if r.url.endswith("/whats-new/seen") else None,
    )
    _go_to(dialog, "An idea: Wizarr Cloud")
    expect(dialog.get_by_role("link", name="Show me")).to_have_count(0)
    assert not asked

    with page.context.expect_page() as opened:
        dialog.get_by_role("link", name="Tell us").click()

    other = opened.value
    expect(other.locator("p")).to_have_text("The other site")
    assert other.url == "https://wizarr.dev/cloud?from=whats-new"
    assert "referer" not in asked[0].headers
    assert other.evaluate("[document.referrer, window.opener]") == ["", None]
    other.close()
    # The admin comes back to the same card. Nothing counts as "seen" yet.
    expect(dialog.get_by_role("heading", name="An idea: Wizarr Cloud")).to_be_visible()
    assert not seen_posts
    session.refresh(admin_user)
    assert admin_user.whats_new_seen == whats_new.EDITIONS[0].id

    with _seen(page) as seen:
        dialog.get_by_role("button", name="Got it").click()

    assert seen.value.status == 204
    page.reload()
    expect(page.locator("#content h1")).to_be_visible()
    expect(page.locator("#whats-new-loader")).to_have_count(0)
    session.refresh(admin_user)
    assert admin_user.whats_new_seen == whats_new.latest_id()


@pytest.mark.parametrize(
    ("title", "opens"),
    [
        ("One link for several people", "#invite-dialog #label"),
        ("Emails to your guests", "#tab-body #mail-settings"),
        ("A better guide", "#tab-body #steps-jellyfin-post_invite"),
        ("Two more servers", "#content h1:text-is('Servers')"),
    ],
)
def test_show_me_opens_the_page_of_each_card(
    closed_the_first: Page, session, title, opens
):
    page = closed_the_first
    session.add(
        WizardStep(
            server_type="jellyfin",
            category="post_invite",
            position=0,
            title="Welcome",
            markdown="# Welcome",
        )
    )
    session.commit()
    dialog = page.get_by_role("dialog", name="New in Wizarr")
    expect(dialog).to_be_visible()
    _go_to(dialog, title)

    dialog.locator("[data-whats-new-show]").filter(visible=True).click()

    expect(page.locator(opens)).to_be_visible()
    expect(dialog).to_be_hidden()
