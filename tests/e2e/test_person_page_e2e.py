"""The person page in a real browser: its dialogs, the back link and delete.

#person-page loads itself again after a save (closeModal). Its htmx
attributes must not reach the buttons and links inside it: an inherited
hx-select="#person-page" made each dialog body and the People page empty.
The app runs in a thread of this process, on the database of the session
app, with CSRF on.
"""

import threading
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.jinja_filters import local_date
from app.models import Identity, MediaServer, User
from app.services.media import service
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
    page.wait_for_load_state("networkidle")
    return page


@pytest.fixture
def jellyfin_person(session):
    """A person with a Jellyfin account, so the page has "Reset password".

    The page and the dialogs read only the database: the closed port is
    never called.
    """
    server = MediaServer(
        name="Person Jellyfin",
        server_type="jellyfin",
        url="http://127.0.0.1:9",
        api_key="k",
        verified=True,
    )
    session.add(server)
    session.flush()
    user = User(
        token="t-person",
        username="pat.person",
        email="pat@example.com",
        code="None",
        server_id=server.id,
    )
    session.add(user)
    session.commit()
    return user


@pytest.fixture
def local_person(session):
    """A person with one local account: a delete makes no media server call."""
    user = User(token="t-local", username="lou.local", code="None")
    session.add(user)
    session.commit()
    return user


def _open_person(page: Page, admin_url, user):
    page.goto(f"{admin_url}/admin#user/{user.id}")
    expect(page.locator("#person-page h1")).to_have_text(user.username)


@pytest.mark.parametrize(
    ("button", "dialog", "content"),
    [
        ("Edit nickname", "#nickname-dialog", "input[name='nickname']"),
        ("Reset password", "#reset-dialog", "button:has-text('Generate Reset Link')"),
        ("Delete", "#delete-user-dialog", "#delete_submit_btn"),
    ],
)
def test_person_page_dialogs_show_their_form(
    signed_in: Page, admin_url, jellyfin_person, button, dialog, content
):
    _open_person(signed_in, admin_url, jellyfin_person)

    signed_in.locator("#person-page").get_by_role(
        "button", name=button, exact=True
    ).click()

    expect(signed_in.locator(f"{dialog}[open]")).to_be_visible()
    expect(signed_in.locator(f"{dialog} {content}")).to_be_visible()


def test_back_link_opens_people(signed_in: Page, admin_url, jellyfin_person):
    _open_person(signed_in, admin_url, jellyfin_person)

    signed_in.locator("#person-page").get_by_role("link", name="People").click()

    expect(signed_in.locator("#content h1")).to_have_text("People")
    expect(signed_in.locator("#person-page")).to_have_count(0)
    assert signed_in.evaluate("location.hash") == "#users"


def test_delete_goes_back_to_people(signed_in: Page, admin_url, local_person, session):
    user_id = local_person.id
    missing: list[str] = []
    signed_in.on(
        "response",
        lambda response: (
            response.status == 404 and missing.append(urlparse(response.url).path)
        ),
    )
    _open_person(signed_in, admin_url, local_person)

    signed_in.locator("#person-page").get_by_role(
        "button", name="Delete", exact=True
    ).click()
    dialog = signed_in.locator("#delete-user-dialog")
    dialog.get_by_label("Local").check()
    dialog.locator("#delete_submit_btn").click()

    expect(signed_in.locator("#content h1")).to_have_text("People")
    expect(signed_in.locator("#delete-user-dialog[open]")).to_have_count(0)
    assert signed_in.evaluate("location.hash") == "#users"
    signed_in.wait_for_load_state("networkidle")
    assert f"/user/{user_id}" not in missing
    session.expire_all()
    assert session.get(User, user_id) is None


def test_a_disabled_account_gets_a_new_date_and_is_enabled(
    signed_in: Page, admin_url, jellyfin_person, session, monkeypatch
):
    remote = Mock(**{"enable_user.return_value": False, "now_playing.return_value": []})
    monkeypatch.setattr(service, "get_client_for_media_server", lambda _s: remote)
    now = datetime.now(UTC).replace(tzinfo=None, second=0, microsecond=0)
    old_date, new_date = now - timedelta(days=2), now + timedelta(days=9)
    jellyfin_person.is_disabled, jellyfin_person.expires = True, old_date
    session.commit()
    user_id = jellyfin_person.id

    def stored():
        session.expire_all()
        user = session.get(User, user_id)
        return user.is_disabled, user.expires

    _open_person(signed_in, admin_url, jellyfin_person)
    card = signed_in.locator(f'[data-account-id="{user_id}"]')
    expect(card).to_contain_text("Disabled")
    card.get_by_role("button", name="Enable account").click()
    dialog = signed_in.locator("#enable-dialog[open]")
    date = dialog.get_by_label("Expiry date", exact=True)
    submit = dialog.get_by_role("button", name="Enable account")

    # A date in the past: the message is in the dialog, and the date stays.
    typed = local_date(old_date, "%Y-%m-%dT%H:%M")
    date.fill(typed)
    submit.click()
    expect(dialog.get_by_role("alert")).to_contain_text("This date is in the past.")
    expect(date).to_have_value(typed)
    remote.enable_user.assert_not_called()

    # The server refuses: the same place, and the admin can try again.
    date.fill(local_date(new_date, "%Y-%m-%dT%H:%M"))
    submit.click()
    expect(dialog.get_by_role("alert")).to_contain_text("Person Jellyfin refused")
    assert stored() == (True, old_date)

    # "No expiry date" takes the date away, and gives it back.
    dialog.get_by_label("No expiry date").check()
    expect(date).to_be_hidden()
    dialog.get_by_label("No expiry date").uncheck()
    expect(date).to_be_visible()

    remote.enable_user.return_value = True
    submit.click()

    # The page loads again without the dialog.
    expect(signed_in.locator("dialog[open]")).to_have_count(0)
    expect(card).to_contain_text("Active")
    expect(signed_in.get_by_role("button", name="Enable account")).to_have_count(0)
    assert stored() == (False, new_date)


def test_person_page_fits_a_phone(signed_in: Page, admin_url, session):
    # The grid of the page had no column size, so the minimum width of the
    # account card (switches, library chips, expiry) made it wider than the
    # screen of a phone.
    from app.models import ActivitySession, Library

    server = MediaServer(
        name="Northside Plex",
        server_type="plex",
        url="http://127.0.0.1:9",
        api_key="k",
        verified=True,
    )
    session.add(server)
    session.flush()
    for i, name in enumerate(["Movies", "TV Shows", "Kids", "Anime", "Music"]):
        session.add(Library(external_id=f"lib-{i}", name=name, server_id=server.id))
    now = datetime.now(UTC)
    user = User(
        token="t-phone",
        username="mateo",
        email="mateo@example.com",
        code="None",
        server_id=server.id,
        expires=now + timedelta(days=2),
    )
    session.add(user)
    session.flush()
    session.add_all(
        ActivitySession(
            server_id=server.id,
            session_id=f"fit-{i}",
            user_name=user.username,
            media_title=f"Film number {i}",
            media_type="movie",
            started_at=now - timedelta(hours=i),
            active=False,
            wizarr_user_id=user.id,
        )
        for i in range(6)
    )
    session.commit()
    signed_in.set_viewport_size({"width": 390, "height": 844})
    _open_person(signed_in, admin_url, user)
    signed_in.wait_for_load_state("networkidle")
    # The width of the text depends on the font (SF on this Mac, Inter on
    # Linux) and the language. Wider letters stand for a wider font: the
    # columns of the grid must still keep the width of the grid.
    signed_in.add_style_tag(content="#person-page { letter-spacing: 0.25em; }")

    widths = signed_in.evaluate(
        """() => {
            const grid = document.querySelector('#person-page > .grid');
            return [grid.getBoundingClientRect().width,
                    ...[...grid.children].map((c) => c.getBoundingClientRect().width)];
        }"""
    )
    assert max(widths[1:]) <= widths[0] + 0.5


# The boxes of one row of the members list. "start" and "end" follow the
# direction of the text, so the same rules apply to right-to-left languages.
ROW_BOXES = """(row) => {
    const rtl = getComputedStyle(row).direction === 'rtl';
    const box = (element) => {
        const { left, right, width, height } = element.getBoundingClientRect();
        return { start: rtl ? -right : left, end: rtl ? -left : right, width, height };
    };
    const name = row.querySelector('[data-person-name]');
    const arrow = row.querySelector('.btn-icon');
    return {
        card: box(row),
        target: box(row.querySelector('label')),
        checkbox: box(row.querySelector('input')),
        picture: box(name.parentElement.previousElementSibling),
        name: box(name),
        email: box(name.nextElementSibling),
        arrow: box(arrow),
        icon: box(arrow.querySelector('svg')),
    };
}"""


# The middle of each part of the status line of one row: the badge, the expiry
# date and the server icons. Parts with the same middle are on one line.
STATUS_LINE = """(row) => {
    const middle = (element) => {
        const { top, height } = element.getBoundingClientRect();
        return top + height / 2;
    };
    const badge = row.querySelector('.badge');
    const icons = [...badge.parentElement.querySelectorAll('img')].map(middle);
    return { texts: [middle(badge), middle(badge.nextElementSibling)], icons };
}"""

# True when a tap on the arrow target opens the arrow at its middle and near
# each corner (the corners are round).
ARROW_GETS_ALL_TAPS = """(row) => {
    const arrow = row.querySelector('.btn-icon');
    arrow.scrollIntoView({ block: 'center' });
    const { left, top, width, height } = arrow.getBoundingClientRect();
    return [[8, 2], [width - 8, 2], [2, height / 2], [width / 2, height / 2],
            [width - 2, height / 2], [8, height - 2], [width - 8, height - 2]]
        .every(([x, y]) => arrow.contains(document.elementFromPoint(left + x, top + y)));
}"""


@pytest.fixture
def two_server_person(session, jellyfin_person):
    """The Jellyfin person with a second account, on an Emby server."""
    server = MediaServer(
        name="Person Emby",
        server_type="emby",
        url="http://127.0.0.1:9",
        api_key="k",
        verified=True,
    )
    identity = Identity(nickname="Pat Person")
    session.add_all([server, identity])
    session.flush()
    jellyfin_person.identity_id = identity.id
    session.add(
        User(
            token="t-person-emby",
            username="pat.second",
            code="None",
            server_id=server.id,
            identity_id=identity.id,
        )
    )
    session.commit()
    return jellyfin_person


def _open_members(page: Page, admin_url, user):
    """Open the members list and give the row of the person."""
    # A sync can load the table again and clear the selection.
    page.route("**/hx/users/sync", lambda route: route.fulfill())
    page.goto(f"{admin_url}/admin#users")
    row = page.locator(f'#user_table [data-user-id="{user.id}"]')
    expect(row).to_be_visible()
    return row


@pytest.mark.parametrize("direction", ["ltr", "rtl"])
@pytest.mark.parametrize(("width", "height"), [(393, 852), (320, 640)])
def test_members_row_has_space_and_full_targets_on_a_phone(
    signed_in: Page, admin_url, two_server_person, session, width, height, direction
):
    # The checkbox touched the picture, and the arrow touched the card edge:
    # the width of a table column made these two cells too narrow.
    two_server_person.email = "pat.person.with.a.very.long.address@example.com"
    session.commit()
    signed_in.set_viewport_size({"width": width, "height": height})
    row = _open_members(signed_in, admin_url, two_server_person)
    signed_in.evaluate("dir => { document.documentElement.dir = dir; }", direction)

    box = row.evaluate(ROW_BOXES)

    assert box["checkbox"]["start"] - box["card"]["start"] >= 8
    assert box["picture"]["start"] - box["checkbox"]["end"] >= 8
    assert box["card"]["end"] - box["icon"]["end"] >= 8
    for target in ("target", "arrow"):
        assert box[target]["width"] >= 44
        assert box[target]["height"] >= 44
    # Nothing lies over another part: checkbox, picture, name, arrow.
    assert box["target"]["end"] <= box["picture"]["start"]
    assert box["picture"]["end"] <= box["name"]["start"]
    assert box["name"]["end"] <= box["arrow"]["start"]
    assert box["email"]["end"] <= box["arrow"]["start"]
    # The status line goes below the arrow target, but takes no tap from it.
    assert row.evaluate(ARROW_GETS_ALL_TAPS)
    assert signed_in.evaluate(
        """() => [document.documentElement, document.getElementById('main')]
            .every((e) => e.scrollWidth <= e.clientWidth)"""
    )


@pytest.mark.parametrize(("person", "icons"), [("two servers", 2), ("disabled", 1)])
def test_members_status_is_one_line_on_a_phone(
    signed_in: Page, admin_url, two_server_person, session, person, icons
):
    if person == "disabled":
        user = User(
            token="t-disabled",
            username="dana.disabled",
            code="None",
            server_id=two_server_person.server_id,
            is_disabled=True,
        )
        session.add(user)
        session.commit()
    else:
        user = two_server_person
    signed_in.set_viewport_size({"width": 393, "height": 852})

    line = _open_members(signed_in, admin_url, user).evaluate(STATUS_LINE)

    assert len(line["icons"]) == icons
    middles = line["texts"] + line["icons"]
    assert max(middles) - min(middles) <= 2, line


def test_members_server_icons_wrap_together(
    signed_in: Page, admin_url, two_server_person
):
    # The icon of the second server was alone on a new line.
    signed_in.set_viewport_size({"width": 320, "height": 640})

    line = _open_members(signed_in, admin_url, two_server_person).evaluate(STATUS_LINE)

    assert len(line["icons"]) == 2
    assert max(line["icons"]) - min(line["icons"]) <= 2, line
    assert min(line["icons"]) - min(line["texts"]) > 10, line


def test_members_row_taps_on_a_phone(signed_in: Page, admin_url, jellyfin_person):
    signed_in.set_viewport_size({"width": 393, "height": 852})
    row = _open_members(signed_in, admin_url, jellyfin_person)
    checkbox = row.get_by_role("checkbox")

    def tap_beside_the_middle(offset):
        # Read the position each time: the bar of the selection moves the row.
        checkbox.scroll_into_view_if_needed()
        box = checkbox.bounding_box()
        assert box
        signed_in.mouse.click(
            box["x"] + box["width"] / 2 + offset, box["y"] + box["height"] / 2
        )

    # 20 px from the middle is the edge of a target of 44 px.
    tap_beside_the_middle(-20)
    expect(checkbox).to_be_checked()
    expect(signed_in.locator("#link-bar")).to_be_visible()
    tap_beside_the_middle(20)
    expect(checkbox).not_to_be_checked()

    row.locator("[data-person-name]").click(position={"x": 2, "y": 10})
    expect(signed_in.locator("#person-page h1")).to_have_text(jellyfin_person.username)
