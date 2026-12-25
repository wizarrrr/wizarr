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
from app.models import MediaServer, User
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
