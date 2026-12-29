"""The words on the first page of a guest: the invite page (#804, #1351).

"Welcome message" in Settings > General takes the place of the default text
under the title. The Plex sign-in address gets the Display Name.
"""

import re
from html import unescape

import pytest

from app.models import Invitation, MediaServer, Settings

HTMX = {"HX-Request": "true"}
CODE = "WELCOME804"
STRANGE_NAMES = ["Kino 😀", "Čapek", "Films & Series", """The "Den" of O'Neil"""]
DEFAULT = "Set up your account to get started."
# Text that means something in HTML, Markdown, Jinja and the wizard steps.
CODE_LIKE = (
    "<b>Hi</b> **you** {{ 7 * 7 }} {% raw %} {guest_name} [a](http://b.lan) & co"
)


def _invite(session, server_type="jellyfin"):
    server = MediaServer(name="Films", server_type=server_type, url="http://films.lan")
    invitation = Invitation(code=CODE, used=False, unlimited=True)
    invitation.servers = [server]
    session.add(invitation)
    session.commit()


def _store(session, **values):
    session.add_all(Settings(key=key, value=value) for key, value in values.items())
    session.commit()


def _save(client, **fields):
    data = {
        "server_name": "Home",
        "expiry_action": "delete",
        "join_email": "required",
        "invite_default_expires": "day",
        "invite_default_people": "one",
        **fields,
    }
    return client.post("/settings/general", data=data, headers=HTMX).get_data(
        as_text=True
    )


def _stored() -> str | None:
    row = Settings.query.filter_by(key="welcome_message").first()
    return row.value if row else None


def _texts_after(page: str, title_end: str) -> str:
    """The HTML of the first <p> after *title_end*, on one line."""
    paragraph = re.search(r"<p[^>]*>(.*?)</p>", page.split(title_end, 1)[1], re.DOTALL)
    return " ".join(paragraph.group(1).split())


def _guest_text(client) -> str:
    page = client.get(f"/j/{CODE}").get_data(as_text=True)
    return _texts_after(page, "</h1>")


def _preview_text(admin_client) -> str:
    sheet = admin_client.get("/invite", headers=HTMX).get_data(as_text=True)
    preview = sheet.split('id="invite-preview-title"', 1)[1]
    return _texts_after(preview, "invited!</p>")


# ─── Welcome message ────────────────────────────────────────────────────────


@pytest.mark.parametrize("server_type", ["jellyfin", "plex"])
def test_the_page_and_the_preview_show_the_default_text(
    admin_client, session, server_type
):
    _invite(session, server_type)

    assert _guest_text(admin_client) == DEFAULT
    assert _preview_text(admin_client) == DEFAULT


@pytest.mark.parametrize("server_type", ["jellyfin", "plex"])
def test_the_page_and_the_preview_show_the_message(admin_client, session, server_type):
    _invite(session, server_type)

    _save(admin_client, welcome_message="  Welcome to our films!  ")

    assert _stored() == "Welcome to our films!"
    assert _guest_text(admin_client) == "Welcome to our films!"
    assert _preview_text(admin_client) == "Welcome to our films!"
    assert DEFAULT not in admin_client.get(f"/j/{CODE}").get_data(as_text=True)


@pytest.mark.parametrize("empty", ["", "  \r\n "])
def test_an_empty_message_gives_the_default_text(admin_client, session, empty):
    _invite(session)
    _save(admin_client, welcome_message="Welcome!")

    _save(admin_client, welcome_message=empty)

    assert _stored() == ""
    assert _guest_text(admin_client) == DEFAULT


def test_the_message_is_plain_text(admin_client, session):
    _invite(session)

    _save(admin_client, welcome_message=CODE_LIKE)

    for shown in (_guest_text(admin_client), _preview_text(admin_client)):
        assert "<" not in shown
        assert unescape(shown) == CODE_LIKE


def test_the_message_keeps_its_line_breaks(admin_client, session):
    _invite(session)

    _save(admin_client, welcome_message="Hello!\r\nHave fun.")

    assert _guest_text(admin_client) == "Hello!<br>Have fun."
    assert _preview_text(admin_client) == "Hello!<br>Have fun."


@pytest.mark.parametrize("message", ["é" * 200, "a" * 99 + "\r\n" + "b" * 100])
def test_a_message_of_200_characters_is_saved(admin_client, session, message):
    """A browser counts one character for a line end and sends two."""
    _save(admin_client, welcome_message=message)

    assert _stored() == message.replace("\r\n", "\n")


def test_a_message_of_201_characters_is_refused(admin_client, session):
    _store(session, welcome_message="Welcome!")

    page = _save(admin_client, welcome_message="a" * 201)

    assert "Welcome message: use a text of 200 characters or fewer." in page
    assert "a" * 201 in page  # the admin can make the text shorter
    assert _stored() == "Welcome!"


def test_the_settings_page_shows_the_field(admin_client, session):
    _store(session, welcome_message="Welcome <you>")

    page = admin_client.get("/settings/general", headers=HTMX).get_data(as_text=True)

    field = re.search(
        r'<textarea[^>]*name="welcome_message"[^>]*>(.*?)</textarea>', page, re.DOTALL
    )
    assert 'maxlength="200"' in field.group(0)
    assert unescape(field.group(1)) == "Welcome <you>"
    assert "Welcome message" in page


def test_a_form_without_the_field_keeps_the_message(admin_client, session):
    _store(session, welcome_message="Welcome!")

    _save(admin_client)

    assert _stored() == "Welcome!"


# ─── The default words (#1351) ──────────────────────────────────────────────


def test_the_account_form_tells_what_to_do(client, session):
    _invite(session)

    page = client.get(f"/j/{CODE}").get_data(as_text=True)

    assert _texts_after(page, "Create Account</h2>") == (
        "Choose a username and password."
    )
    assert "magical" not in page
    assert "ultimate" not in page


# ─── The name for the Plex sign-in ──────────────────────────────────────────


def _plex_product(client) -> str:
    page = client.get(f"/j/{CODE}").get_data(as_text=True)
    return unescape(re.search(r'data-plex-product="([^"]*)"', page).group(1))


@pytest.mark.parametrize("name", STRANGE_NAMES)
def test_the_plex_page_has_the_display_name(client, session, name):
    _invite(session, "plex")
    _store(session, server_name=name)

    assert _plex_product(client) == name


@pytest.mark.parametrize("name", [None, "Wizarr", "", " ", "😀", "★ ☕", "𠀋"])
def test_the_plex_page_gets_no_name_without_a_display_name(client, session, name):
    """The name of the media server is not used here: the admin chose no name.

    Plex removes an emoji and a rare letter such as "𠀋", so its page would
    show no name at all.
    """
    _invite(session, "plex")
    if name is not None:
        _store(session, server_name=name)

    assert _plex_product(client) == ""
