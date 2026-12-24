"""A delete that the media server does not confirm, in a real browser.

The message of a refused delete went to an element that no page has, and the
script of the person page closed the dialog after every answer. So the admin
saw nothing. The app runs in a thread of this process, on the database of the
session app, with CSRF on. A fake stands for the client of each media server.
"""

import re
import threading
from urllib.parse import urlparse

import pytest
import requests
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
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
    page.not_found = []  # type: ignore[attr-defined]
    page.on(
        "response",
        lambda response: (
            response.status == 404
            and page.not_found.append(urlparse(response.url).path)  # type: ignore[attr-defined]
        ),
    )
    return page


class Remote:
    """The media servers. ``down`` has the names of those that do not answer."""

    def __init__(self):
        self.down = set()
        self.deletes = []

    def client_for(self, server):
        name = server.name
        remote = self

        class Client:
            def delete_user(self, user_id):
                remote.deletes.append((name, user_id))
                if name in remote.down:
                    raise requests.ConnectionError("refused")

            def now_playing(self):
                return []

        return Client()


@pytest.fixture
def remote(monkeypatch):
    remote = Remote()
    monkeypatch.setattr(service, "get_client_for_media_server", remote.client_for)
    # People reads the users again when it opens: not part of these tests.
    monkeypatch.setattr(service, "sync_users", lambda *_a, **_kw: False)
    return remote


@pytest.fixture
def servers(session):
    rows = {}
    for name, server_type in (("Movies", "jellyfin"), ("Books", "kavita")):
        rows[name] = MediaServer(
            name=name,
            server_type=server_type,
            url="http://127.0.0.1:9",
            api_key="k",
            verified=True,
        )
    session.add_all(rows.values())
    session.commit()
    return rows


def _user(session, server, name, identity=None):
    user = User(
        token=f"{server.name}-{name}",
        username=name,
        email=f"{name}@example.com",
        code="None",
        server_id=server.id,
        identity=identity,
    )
    session.add(user)
    session.commit()
    return user.id


def _names(session):
    session.expire_all()
    return sorted((u.username, u.server.name) for u in session.query(User))


def _delete_from_person_page(page: Page, admin_url, user_id, *server_names):
    page.goto(f"{admin_url}/admin#user/{user_id}")
    page.locator("#person-page").get_by_role(
        "button", name="Delete", exact=True
    ).click()
    dialog = page.locator("#delete-user-dialog")
    for name in server_names:
        dialog.get_by_label(name).check()
    dialog.locator("#delete_submit_btn").click()
    return dialog


def _expect_people(page: Page):
    expect(page.locator("#content h1")).to_have_text("People")
    expect(page.locator("dialog[open]")).to_have_count(0)
    # The table comes with a second request: all of the page change is done.
    expect(page.locator("#users_page")).to_have_count(1)
    # The page must not load the deleted person again.
    assert [path for path in page.not_found if path.startswith("/user/")] == []  # type: ignore[attr-defined]


def test_a_confirmed_delete_closes_the_dialog_and_opens_people(
    signed_in: Page, admin_url, session, remote, servers
):
    user_id = _user(session, servers["Books"], "sam")

    _delete_from_person_page(signed_in, admin_url, user_id, "Books")

    _expect_people(signed_in)
    assert signed_in.evaluate("location.hash") == "#users"
    assert _names(session) == []


def test_a_refused_delete_stays_in_the_dialog_and_can_be_tried_again(
    signed_in: Page, admin_url, session, remote, servers
):
    user_id = _user(session, servers["Books"], "sam")
    remote.down = {"Books"}

    dialog = _delete_from_person_page(signed_in, admin_url, user_id, "Books")

    expect(dialog).to_have_attribute("open", "")
    expect(dialog.get_by_role("alert")).to_contain_text(
        "1 account could not be removed"
    )
    problem = dialog.locator("[data-delete-problem]")
    expect(problem).to_have_count(1)
    expect(problem).to_contain_text("sam on Books")
    expect(problem).to_contain_text("Wizarr could not reach the server.")
    # The page did not go to People behind the dialog.
    assert signed_in.evaluate("location.hash") == f"#user/{user_id}"
    # The focus stays in the dialog, on the button that does nothing.
    expect(dialog.get_by_role("button", name="Close").last).to_be_focused()
    assert _names(session) == [("sam", "Books")]

    remote.down = set()
    dialog.get_by_role("button", name="Try again").click()

    _expect_people(signed_in)
    assert _names(session) == []


def test_a_mix_shows_the_account_that_stays(
    signed_in: Page, admin_url, session, remote, servers
):
    """The page of the removed account is gone: the dialog leads to the other."""
    identity = Identity(primary_username="sam")
    movies = _user(session, servers["Movies"], "sam", identity)
    books = _user(session, servers["Books"], "sam", identity)
    remote.down = {"Books"}

    dialog = _delete_from_person_page(signed_in, admin_url, movies, "Movies", "Books")

    expect(dialog.locator("[data-delete-problem]")).to_have_count(1)
    expect(dialog.locator("[data-delete-problem]")).to_contain_text("sam on Books")
    expect(dialog).to_contain_text("1 other account was removed.")
    assert _names(session) == [("sam", "Books")]

    dialog.get_by_role("button", name="Close").last.click()

    expect(signed_in.locator("[data-account-id]")).to_have_count(1)
    expect(signed_in.locator(f'[data-account-id="{books}"]')).to_be_visible()
    expect(signed_in.locator("dialog[open]")).to_have_count(0)
    assert signed_in.evaluate("location.hash") == f"#user/{books}"
    assert signed_in.not_found == []  # type: ignore[attr-defined]


def test_the_way_out_removes_the_person_from_wizarr_only(
    signed_in: Page, admin_url, session, remote, servers
):
    user_id = _user(session, servers["Books"], "sam")
    remote.down = {"Books"}
    dialog = _delete_from_person_page(signed_in, admin_url, user_id, "Books")
    expect(dialog).to_contain_text("The account on the server stays.")
    asked = list(remote.deletes)

    dialog.get_by_role("button", name="Remove from Wizarr only").click()

    _expect_people(signed_in)
    assert _names(session) == []
    assert remote.deletes == asked


def test_bulk_delete_shows_the_rest_in_one_message(
    signed_in: Page, admin_url, session, remote, servers
):
    for name in ("alex", "sam"):
        _user(session, servers["Books"], name)
    _user(session, servers["Movies"], "quinn")
    _user(session, servers["Movies"], "robin")
    remote.down = {"Books"}
    signed_in.goto(f"{admin_url}/admin#users")
    table = signed_in.locator("#user_table")
    for name in ("alex", "sam", "quinn"):
        table.get_by_label(f"Select {name}").check()

    signed_in.locator("#link-bar").get_by_role("button", name="Delete").click()
    signed_in.locator("#ui-confirm [data-confirm-button]").click()

    dialog = signed_in.locator("#delete-failed-dialog")
    expect(dialog).to_have_attribute("open", "")
    expect(dialog.get_by_role("alert")).to_contain_text(
        "2 accounts could not be removed"
    )
    expect(dialog.locator("[data-delete-problem]")).to_contain_text(
        [re.compile("alex on Books"), re.compile("sam on Books")]
    )
    expect(dialog).to_contain_text("1 other account was removed.")
    # The table behind the dialog shows who is still there.
    expect(table.locator("[data-person-name]")).to_have_text(["alex", "robin", "sam"])

    dialog.get_by_role("button", name="Remove from Wizarr only").click()

    expect(signed_in.locator("dialog[open]")).to_have_count(0)
    expect(table.locator("[data-person-name]")).to_have_text(["robin"])
    assert _names(session) == [("robin", "Movies")]
