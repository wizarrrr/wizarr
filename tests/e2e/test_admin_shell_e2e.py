"""The admin shell in a real browser: the phone drawer, the theme toggle,
the create-invite sheet and the People tabs. The app runs in a thread of
this process, on the database of the session app, with CSRF on.
"""

import re
import threading

import pytest
from playwright.sync_api import Page, Route, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import Invitation, MediaServer, User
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


FOCUS_IN_DRAWER = "() => !!document.activeElement.closest('aside')"
MAIN_IS_INERT = "document.getElementById('main').inert"


@pytest.fixture
def phone(signed_in: Page):
    signed_in.set_viewport_size({"width": 390, "height": 844})
    return signed_in


def _open_drawer(page: Page):
    page.click("#menu-button")
    page.wait_for_function(FOCUS_IN_DRAWER)
    assert page.evaluate(MAIN_IS_INERT) is True


def _expect_section_with_focus(page: Page, title: str | re.Pattern):
    expect(page.locator("#content h1")).to_have_text(title)
    expect(page.locator("#menu-button")).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#content h1")).to_be_focused()
    assert page.evaluate(MAIN_IS_INERT) is False


def test_phone_drawer_stays_open_when_the_first_section_arrives(phone: Page, admin_url):
    # On a slow connection, the admin opens the menu before Home is there.
    held: list[Route] = []
    phone.route("**/home", lambda route: held.append(route))
    phone.goto(f"{admin_url}/admin")
    _open_drawer(phone)
    assert len(held) == 1
    expect(phone.locator("#content h1")).to_have_count(0)

    held[0].continue_()

    expect(phone.locator("#content h1")).to_have_count(1)
    expect(phone.locator("#menu-button")).to_have_attribute("aria-expanded", "true")
    assert phone.evaluate(FOCUS_IN_DRAWER) is True
    assert phone.evaluate(MAIN_IS_INERT) is True

    phone.locator(".nav-btn[data-nav-match^='#users']").click()

    _expect_section_with_focus(phone, "People")


def test_phone_drawer_closes_for_its_links_and_for_back(phone: Page, admin_url):
    phone.goto(f"{admin_url}/admin#users")
    expect(phone.locator("#content h1")).to_have_text("People")

    _open_drawer(phone)
    phone.locator(".nav-btn[data-nav-match='#servers']").click()
    _expect_section_with_focus(phone, "Servers")

    # The account menu is a menu in the drawer.
    _open_drawer(phone)
    phone.click("#account-menu-button")
    phone.locator(".nav-btn[data-nav-match='#profile']").click()
    _expect_section_with_focus(phone, re.compile("Profile|testadmin"))

    _open_drawer(phone)
    phone.go_back()
    _expect_section_with_focus(phone, "Servers")


@pytest.mark.parametrize("way", ["close button", "scrim"])
def test_phone_drawer_closes_without_a_navigation(phone: Page, admin_url, way):
    phone.goto(f"{admin_url}/admin#users")
    expect(phone.locator("#content h1")).to_have_text("People")
    _open_drawer(phone)

    if way == "scrim":
        phone.mouse.click(380, 400)
    else:
        phone.click("aside button[aria-label='Close']")

    expect(phone.locator("#menu-button")).to_have_attribute("aria-expanded", "false")
    expect(phone.locator("#menu-button")).to_be_focused()
    assert phone.evaluate(MAIN_IS_INERT) is False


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


# The number of open htmx requests for each path. A request ends when it is
# answered (after the swap) or cancelled. A preload has no htmx:beforeSend.
COUNT_OPEN_REQUESTS = """window.openRequests = {};
document.addEventListener('htmx:beforeSend', ({ detail }) => {
    const path = detail.pathInfo.requestPath;
    openRequests[path] = (openRequests[path] ?? 0) + 1;
    detail.xhr.addEventListener('loadend', () => { openRequests[path] -= 1; });
});"""


class LateAnswers:
    """Holds the answers of a section until the test lets them arrive."""

    def __init__(self, page: Page):
        self.page = page
        self.held: dict[str, list[Route]] = {}
        self.holding: set[str] = set()
        self.errors: list[str] = []
        page.add_init_script(COUNT_OPEN_REQUESTS)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("console", self._on_console)

    def _on_console(self, message):
        if message.type == "error":
            self.errors.append(message.text)

    def hold(self, path: str):
        def keep(route: Route):
            if path in self.holding and "hx-preloaded" not in route.request.headers:
                self.held[path].append(route)
            else:
                route.continue_()

        self.holding.add(path)
        if path not in self.held:
            self.held[path] = []
            # The links of the People table add the filters to the URL.
            self.page.route(re.compile(re.escape(path) + r"([?&]|$)"), keep)

    def hold_no_more(self, path: str):
        """New requests get an answer; the held ones still wait."""
        self.holding.discard(path)

    def arrive(self, path: str):
        self.hold_no_more(path)
        while self.held[path]:
            self.held[path].pop(0).continue_()
        self.page.wait_for_function("(path) => openRequests[path] === 0", arg=path)


@pytest.fixture
def late(signed_in: Page):
    answers = LateAnswers(signed_in)
    yield answers
    assert answers.errors == []


def _go(page: Page, hash_: str):
    page.locator(f".nav-btn[data-nav-match^='{hash_}']").first.click()


def _expect_section(page: Page, title: str, hash_: str):
    expect(page.locator("#content h1")).to_have_text(title)
    assert page.evaluate("location.hash") == hash_
    current = page.locator(".nav-btn[aria-current='page']")
    expect(current).to_have_attribute(
        "data-nav-match", re.compile(re.escape(hash_.rstrip("0123456789")))
    )


def test_a_late_home_does_not_replace_a_newer_section(
    signed_in: Page, admin_url, late: LateAnswers
):
    late.hold("/home")
    signed_in.goto(f"{admin_url}/admin")
    _go(signed_in, "#users")
    _expect_section(signed_in, "People", "#users")

    late.arrive("/home")

    _expect_section(signed_in, "People", "#users")


@pytest.mark.parametrize("clicks", [1, 2])
def test_the_second_of_two_fast_links_wins(
    signed_in: Page, admin_url, late: LateAnswers, clicks
):
    signed_in.goto(f"{admin_url}/admin#settings")
    expect(signed_in.locator("#content h1")).to_have_text("Settings")
    late.hold("/users")
    for _ in range(clicks):
        _go(signed_in, "#users")
    _go(signed_in, "#servers")
    _expect_section(signed_in, "Servers", "#servers")

    late.arrive("/users")

    _expect_section(signed_in, "Servers", "#servers")


def test_the_first_link_wins_when_it_is_also_the_last(
    signed_in: Page, admin_url, late: LateAnswers
):
    signed_in.goto(f"{admin_url}/admin#settings")
    expect(signed_in.locator("#content h1")).to_have_text("Settings")
    late.hold("/users")
    late.hold("/settings/servers")
    _go(signed_in, "#users")
    _go(signed_in, "#servers")
    late.hold_no_more("/users")
    _go(signed_in, "#users")
    _expect_section(signed_in, "People", "#users")

    late.arrive("/settings/servers")

    _expect_section(signed_in, "People", "#users")


def test_the_mouse_on_a_second_link_does_not_stop_the_navigation(
    signed_in: Page, admin_url, late: LateAnswers
):
    # The sidebar loads a link in advance while the mouse is on it.
    signed_in.goto(f"{admin_url}/admin#settings")
    expect(signed_in.locator("#content h1")).to_have_text("Settings")
    late.hold("/users")
    _go(signed_in, "#users")
    with signed_in.expect_request_finished(
        lambda request: request.url.endswith("/settings/servers")
    ):
        signed_in.locator(".nav-btn[data-nav-match='#servers']").hover()

    late.arrive("/users")

    _expect_section(signed_in, "People", "#users")


def test_fast_back_and_forward_show_the_section_of_the_url(
    signed_in: Page, admin_url, late: LateAnswers
):
    signed_in.goto(f"{admin_url}/admin#settings")
    expect(signed_in.locator("#content h1")).to_have_text("Settings")
    _go(signed_in, "#users")
    expect(signed_in.locator("#content h1")).to_have_text("People")
    _go(signed_in, "#servers")
    expect(signed_in.locator("#content h1")).to_have_text("Servers")

    late.hold("/users")
    signed_in.go_back()
    signed_in.go_back()
    _expect_section(signed_in, "Settings", "#settings")
    signed_in.go_forward()
    signed_in.go_forward()
    _expect_section(signed_in, "Servers", "#servers")
    late.arrive("/users")
    _expect_section(signed_in, "Servers", "#servers")


def test_back_wins_over_a_late_link(signed_in: Page, admin_url, late: LateAnswers):
    signed_in.goto(f"{admin_url}/admin#users")
    expect(signed_in.locator("#content h1")).to_have_text("People")
    _go(signed_in, "#servers")
    expect(signed_in.locator("#content h1")).to_have_text("Servers")
    late.hold("/profile")
    signed_in.click("#account-menu-button")
    _go(signed_in, "#profile")
    signed_in.go_back()
    _expect_section(signed_in, "People", "#users")

    late.arrive("/profile")

    _expect_section(signed_in, "People", "#users")
    # The late link has no history entry.
    signed_in.go_forward()
    _expect_section(signed_in, "Servers", "#servers")


@pytest.fixture
def person(session):
    server = MediaServer(
        name="S", server_type="jellyfin", url="http://127.0.0.1:9", verified=True
    )
    session.add(server)
    session.flush()
    user = User(username="ada", token="t", code="c", server_id=server.id)
    session.add(user)
    session.commit()
    return user


@pytest.mark.parametrize("way", ["first load", "table", "back"])
def test_a_late_person_page_does_not_replace_a_newer_section(
    signed_in: Page, admin_url, person, late: LateAnswers, way
):
    path = f"/user/{person.id}"
    if way == "first load":
        late.hold(path)
        signed_in.goto(f"{admin_url}/admin#user/{person.id}")
    elif way == "table":
        # This link goes away with the People page.
        signed_in.goto(f"{admin_url}/admin#users")
        late.hold(path)
        signed_in.click("[data-person-name]")
    else:
        signed_in.goto(f"{admin_url}/admin#user/{person.id}")
        expect(signed_in.locator("#person-page")).to_be_visible()
        _go(signed_in, "#settings")
        expect(signed_in.locator("#content h1")).to_have_text("Settings")
        late.hold(path)
        signed_in.go_back()
    _go(signed_in, "#servers")
    _expect_section(signed_in, "Servers", "#servers")

    late.arrive(path)

    _expect_section(signed_in, "Servers", "#servers")


def test_a_late_section_does_not_replace_the_person_page(
    signed_in: Page, admin_url, person, late: LateAnswers
):
    signed_in.goto(f"{admin_url}/admin#users")
    late.hold("/settings/servers")
    expect(signed_in.locator("[data-person-name]")).to_be_visible()
    _go(signed_in, "#servers")
    signed_in.click("[data-person-name]")
    _expect_section(signed_in, "ada", f"#user/{person.id}")

    late.arrive("/settings/servers")

    _expect_section(signed_in, "ada", f"#user/{person.id}")


def test_a_late_delete_ends_but_does_not_replace_a_newer_section(
    signed_in: Page, admin_url, session, person, late: LateAnswers
):
    signed_in.goto(f"{admin_url}/admin#servers")
    path = signed_in.locator("[hx-delete]").get_attribute("hx-delete") or ""
    late.hold(path)
    signed_in.click("[hx-delete]")
    signed_in.locator("#ui-confirm").get_by_role("button", name="Delete").click()
    _go(signed_in, "#users")
    _expect_section(signed_in, "People", "#users")

    late.arrive(path)

    _expect_section(signed_in, "People", "#users")
    session.expire_all()
    assert session.query(MediaServer).count() == 0


def _wait_for_htmx(page: Page, selector: str):
    """htmx binds an element after the swap settles."""
    page.wait_for_function(
        "(s) => document.querySelector(s)?.['htmx-internal-data']", arg=selector
    )


def _open_tab(page: Page, name: str):
    _wait_for_htmx(page, ".settings-nav-btn")
    page.locator(".settings-nav-btn", has_text=name).click()


def _expect_tab(page: Page, name: str, button: str):
    """The marked tab is *name*, and the body has the button of that tab."""
    expect(page.locator(".settings-nav-btn[aria-current='page']")).to_have_text(name)
    body = page.locator("#tab-body")
    expect(body.get_by_role("button", name=button).first).to_be_visible()


def _expect_alerts_tab(page: Page):
    _expect_tab(page, "Alerts", "Add Agent")


def test_a_late_general_tab_does_not_replace_a_newer_tab(
    signed_in: Page, admin_url, late: LateAnswers
):
    # Settings opens the General tab itself.
    late.hold("/settings/general")
    signed_in.goto(f"{admin_url}/admin#settings")
    _open_tab(signed_in, "Alerts")
    _expect_alerts_tab(signed_in)

    late.arrive("/settings/general")

    _expect_alerts_tab(signed_in)


def test_a_late_tab_does_nothing_after_the_admin_left_settings(
    signed_in: Page, admin_url, late: LateAnswers
):
    late.hold("/settings/general")
    signed_in.goto(f"{admin_url}/admin#settings")
    expect(signed_in.locator("#content h1")).to_have_text("Settings")
    _go(signed_in, "#users")
    _expect_section(signed_in, "People", "#users")

    late.arrive("/settings/general")

    # *late* also checks that the console has no error.
    _expect_section(signed_in, "People", "#users")


def test_a_tab_does_not_cancel_a_section(signed_in: Page, admin_url, late: LateAnswers):
    signed_in.goto(f"{admin_url}/admin#settings")
    _expect_tab(signed_in, "General", "Save Settings")
    late.hold("/users")
    _go(signed_in, "#users")
    _open_tab(signed_in, "Alerts")
    _expect_alerts_tab(signed_in)

    late.arrive("/users")

    _expect_section(signed_in, "People", "#users")


def _save_general(page: Page, admin_url, late: LateAnswers, name: str):
    """Save *name* and open the Alerts tab before the answer comes."""
    page.goto(f"{admin_url}/admin#settings")
    page.get_by_label("Display Name").fill(name)
    _wait_for_htmx(page, "#tab-body form")
    late.hold("/settings/general")
    page.get_by_role("button", name="Save Settings").click()


def test_a_late_save_keeps_the_newer_tab(signed_in: Page, admin_url, late: LateAnswers):
    _save_general(signed_in, admin_url, late, "Movie Night")
    _open_tab(signed_in, "Alerts")
    _expect_alerts_tab(signed_in)

    late.arrive("/settings/general")

    _expect_alerts_tab(signed_in)
    _open_tab(signed_in, "General")
    expect(signed_in.get_by_label("Display Name")).to_have_value("Movie Night")


@pytest.mark.parametrize("alerts", ["open", "loading"])
def test_a_late_save_that_failed_shows_its_message(
    signed_in: Page, admin_url, late: LateAnswers, alerts
):
    # The browser accepts a space as a name, the server does not.
    _save_general(signed_in, admin_url, late, " ")
    if alerts == "loading":
        late.hold("/settings/notifications/")
    _open_tab(signed_in, "Alerts")
    if alerts == "open":
        _expect_alerts_tab(signed_in)

    late.arrive("/settings/general")
    if alerts == "loading":
        late.arrive("/settings/notifications/")

    _expect_tab(signed_in, "General", "Save Settings")
    name = signed_in.get_by_label("Display Name")
    expect(name).to_have_accessible_description("This field is required.")
    _open_tab(signed_in, "Alerts")
    _expect_alerts_tab(signed_in)


def test_a_late_delete_that_failed_shows_its_message(
    signed_in: Page, admin_url, late: LateAnswers
):
    signed_in.goto(f"{admin_url}/admin#settings")
    _open_tab(signed_in, "Admins")
    delete = signed_in.locator("#tab-body [hx-delete]")
    path = delete.get_attribute("hx-delete") or ""
    _wait_for_htmx(signed_in, "#tab-body [hx-delete]")
    late.hold(path)
    delete.click()
    signed_in.locator("#ui-confirm").get_by_role("button", name="Delete").click()
    _open_tab(signed_in, "Alerts")
    _expect_alerts_tab(signed_in)

    late.arrive(path)

    _expect_tab(signed_in, "Admins", "Add Admin")
    expect(signed_in.locator("#tab-body").get_by_role("alert")).to_have_text(
        re.compile("You cannot delete the last admin account.")
    )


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


def _shell_layout(page: Page) -> dict[str, tuple[int, int]]:
    """The top and the bottom of the parts of the shell on an open page."""

    def edges(selector: str) -> tuple[int, int]:
        box = page.locator(selector).bounding_box()
        assert box
        return round(box["y"]), round(box["y"] + box["height"])

    layout = {
        "bar": edges("#admin-shell > header"),
        "menu button": edges("#menu-button"),
        "content": edges("#main"),
    }
    page.click("#menu-button")
    layout["drawer close"] = edges("aside button[aria-label='Close']")
    page.locator("#account-menu-button").scroll_into_view_if_needed()
    layout["drawer account"] = edges("#account-menu-button")
    page.keyboard.press("Escape")

    page.click("header button[aria-label='New Invite']")
    sheet = page.locator("#invite-dialog")
    expect(sheet.get_by_role("button", name="Create Invitation")).to_be_visible()
    layout["sheet close"] = edges("#invite-dialog button[aria-label='Close']")
    layout["sheet submit"] = edges("#invite-dialog button[type='submit']")
    page.evaluate("document.getElementById('invite-dialog').close()")

    page.evaluate(
        """() => {
            document.getElementById('ui-confirm-message').style.height = '2000px';
            document.getElementById('ui-confirm').showModal();
        }"""
    )
    layout["tall dialog"] = edges("#ui-confirm")
    return layout


@pytest.mark.parametrize(("top", "bottom"), [(0, 0), (59, 34)])
def test_shell_keeps_clear_of_the_status_bar(
    signed_in: Page, admin_url, session, top, bottom
):
    # An iPhone in full-screen mode draws the page under the status bar and
    # the home indicator (GitHub #696).
    session.add(
        MediaServer(
            name="S", server_type="jellyfin", url="http://127.0.0.1:9", verified=True
        )
    )
    session.commit()
    signed_in.set_viewport_size({"width": 390, "height": 844})
    signed_in.emulate_media(reduced_motion="reduce")
    signed_in.context.new_cdp_session(signed_in).send(
        "Emulation.setSafeAreaInsetsOverride",
        {"insets": {"top": top, "bottom": bottom}},
    )
    signed_in.goto(f"{admin_url}/admin")
    expect(signed_in.locator("#content h1")).to_be_visible()

    layout = _shell_layout(signed_in)

    # The numbers without an inset are the layout of a normal browser tab.
    assert layout == {
        "bar": (0, 64 + top),
        "menu button": (10 + top, 54 + top),
        "content": (top, 844 - bottom),
        "drawer close": (24 + top, 68 + top),
        "drawer account": (784 - bottom, 828 - bottom),
        "sheet close": (12 + top, 56 + top),
        # The space under the buttons is 12 px, or the inset when it is more.
        "sheet submit": (788 - max(0, bottom - 12), 832 - max(0, bottom - 12)),
        "tall dialog": (16 + top, 844 - 16 - bottom),
    }


def _expect_hint_only_for(page: Page, choice, field, value: str, hint: str):
    """The hint shows, also to a screen reader, only for *value*."""
    choice.select_option("discord" if value == "apprise" else "plex")
    expect(page.get_by_text(hint)).to_be_hidden()
    expect(field).to_have_accessible_description("")

    choice.select_option(value)

    expect(page.get_by_text(hint)).to_be_visible()
    expect(field).to_have_accessible_description(re.compile(re.escape(hint)))


@pytest.mark.parametrize(
    ("server_type", "hint"),
    [
        ("navidrome", 'Enter the password of the Navidrome account "admin".'),
        ("cwng", "Paste a Calibre-Web NextGen service token"),
    ],
)
def test_server_form_tells_what_the_key_field_needs(
    signed_in: Page, admin_url, server_type, hint
):
    signed_in.goto(f"{admin_url}/admin#servers")
    signed_in.get_by_role("button", name="Add Server").first.click()

    _expect_hint_only_for(
        signed_in,
        signed_in.locator("#server_type"),
        signed_in.locator("#api_key"),
        server_type,
        hint,
    )


def test_agent_form_tells_how_to_write_a_webhook(signed_in: Page, admin_url):
    signed_in.goto(f"{admin_url}/admin#settings")
    signed_in.locator("[hx-get^='/settings/notifications']").first.click()
    signed_in.get_by_role("button", name="Add Agent").first.click()

    _expect_hint_only_for(
        signed_in,
        signed_in.locator("#create-agent-service"),
        signed_in.locator("#create-agent-url"),
        "apprise",
        "json://host/path",
    )
