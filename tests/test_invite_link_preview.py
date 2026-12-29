"""The preview that chat apps show for an invite link /j/<code>.

They read og:title and og:description of the page that the link opens. A page
that refuses the code, asks for a password or comes after the join has no
preview.
"""

import datetime
import io
from html.parser import HTMLParser
from pathlib import Path

import pytest
from babel.messages.catalog import Catalog
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations

from app.models import (
    Invitation,
    MediaServer,
    Settings,
    WizardBundle,
    WizardBundleStep,
    WizardStep,
)
from tests.test_invite_password_step import (  # noqa: F401 - fixture
    _mixed_invite,
    _plex_step,
    fake_plex,
)

CODE = "PREVIEW123"
INTERNAL_URL = "http://127.0.0.1:9"
TEXT = "You've been invited to join %(name)s!"
OLD_TEXT = "You've been invited to join the %(name)s server!"
EMPTY = ("", "")
SPECIAL = """Tom & "Jerry's" <Movies> &amp; more"""
NAMES = ["My Cinema", "Family Server", SPECIAL, "100% Fun", "50%", "%(name)s %s"]
PAST = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
CATALOGS = Path(__file__).resolve().parents[1] / "app" / "translations"


class _Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.found = []
        self.title = ""
        self._in_title = False
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "meta" and (dict(attrs).get("property") or "").startswith("og:"):
            self.found.append(attrs)
        self._in_title = tag == "title"

    def handle_data(self, data):
        if self._in_title:
            self.title += data

    def handle_endtag(self, tag):
        self._in_title = False


def _preview(response):
    """The title and the text, as a chat app reads them from the HTML."""
    title, text = _Page(response.get_data(as_text=True)).found
    assert [name for name, _ in title + text] == ["property", "content"] * 2
    assert (title[0][1], text[0][1]) == ("og:title", "og:description")
    return title[1][1], text[1][1]


def _invited_to(name):
    return name, f"You've been invited to join {name}!"


@pytest.fixture
def add(session):
    """Adds rows for the tests."""

    class Add:
        def server(self, name, server_type="jellyfin"):
            server = MediaServer(
                name=name, server_type=server_type, url=INTERNAL_URL, api_key="key"
            )
            session.add(server)
            session.commit()
            return server

        def invite(self, *servers, **fields):
            invitation = Invitation(
                **({"code": CODE, "used": False, "unlimited": True} | fields)
            )
            invitation.servers.extend(servers)
            session.add(invitation)
            session.commit()
            return invitation

        def step(self, server_type="jellyfin", category="pre_invite"):
            step = WizardStep(
                server_type=server_type, category=category, position=0, markdown="# Hi"
            )
            session.add(step)
            session.commit()
            return step

        def bundle(self, *steps):
            bundle = WizardBundle(name="Bundle")
            session.add(bundle)
            session.flush()
            for position, step in enumerate(steps):
                session.add(
                    WizardBundleStep(
                        bundle_id=bundle.id, step_id=step.id, position=position
                    )
                )
            session.commit()
            return bundle.id

        def display_name(self, name):
            session.add(Settings(key="server_name", value=name))
            session.commit()

    return Add()


def _open(client, path, *, code=CODE):
    """Open the invite link. It must lead to *path*."""
    response = client.get(f"/j/{code}", follow_redirects=True)
    assert response.status_code == 200
    assert response.request.path == path
    return response


# ─── The invite page ───────────────────────────────────────────


@pytest.mark.parametrize("server_type", ["jellyfin", "plex"])
@pytest.mark.parametrize("name", NAMES)
def test_invite_page(client, add, name, server_type):
    add.invite(add.server(name, server_type))

    assert _preview(_open(client, f"/j/{CODE}")) == _invited_to(name)


def test_invite_page_without_a_name(client, add):
    add.invite(add.server(""))

    assert _preview(_open(client, f"/j/{CODE}")) == _invited_to("Media Server")


def test_invite_page_of_several_servers(client, add):
    add.invite(add.server("Alpha"), add.server("Beta", "emby"))

    assert _preview(_open(client, f"/j/{CODE}")) == _invited_to("Alpha, Beta")


# ─── The steps before the join ─────────────────────────────────


@pytest.mark.parametrize("name", NAMES)
def test_step_before_the_join_has_the_preview_of_the_invite_page(client, add, name):
    add.invite(add.server(name))
    add.step()

    step = _preview(_open(client, "/wizard/pre-wizard"))
    client.get("/wizard/pre-wizard/complete")

    assert step == _invited_to(name)
    assert step == _preview(_open(client, f"/j/{CODE}"))


def test_step_before_the_join_without_a_name(client, add):
    add.invite(add.server(""))
    add.step()

    preview = _preview(_open(client, "/wizard/pre-wizard"))

    assert preview == _invited_to("Media Server")


def test_step_before_the_join_uses_the_display_name(client, add):
    add.display_name("Our Cinema")
    add.invite(add.server("Alpha"), add.server("Beta", "emby"))
    add.step()

    response = _open(client, "/wizard/combo/pre_invite")

    assert _preview(response) == _invited_to("Our Cinema")
    # The title of the page shows it too.
    assert "Our Cinema</title>" in response.get_data(as_text=True)


def test_step_of_one_of_several_servers_names_only_that_server(client, add):
    add.invite(add.server("Alpha"), add.server("Beta", "emby"))
    add.step("emby")

    response = _open(client, "/wizard/combo/pre_invite")

    assert _preview(response) == _invited_to("Beta")
    assert "Alpha" not in response.get_data(as_text=True)


def test_step_of_a_bundle(client, add):
    server = add.server("Alpha")
    add.invite(server, wizard_bundle_id=add.bundle(add.step()))

    preview = _preview(_open(client, "/wizard/bundle/0"))

    assert preview == _invited_to("Alpha")


def test_step_of_a_bundle_that_shows_no_server_name(client, add):
    server = add.server("Alpha")
    add.invite(server, wizard_bundle_id=add.bundle(add.step("custom")))

    response = _open(client, "/wizard/bundle/0")

    assert _preview(response) == _invited_to("Media Server")
    assert "Alpha" not in response.get_data(as_text=True)


def test_step_of_a_bundle_for_a_server_that_is_not_in_the_invite(client, add):
    add.server("Beta", "emby")
    server = add.server("Alpha")
    add.invite(server, wizard_bundle_id=add.bundle(add.step("emby")))

    preview = _preview(_open(client, "/wizard/bundle/0"))

    assert preview == _invited_to("Media Server")


# ─── Pages without an invitation text ──────────────────────────


@pytest.mark.parametrize("with_steps", [False, True])
@pytest.mark.parametrize(
    "fields",
    [
        {"expires": PAST},
        {"used": True, "unlimited": False},
        {"code": "ANOTHER123"},
    ],
    ids=["expired", "used", "unknown"],
)
def test_refused_code_has_an_empty_preview(client, add, fields, with_steps):
    add.invite(add.server("Alpha"), **fields)
    if with_steps:
        add.step()

    response = client.get(f"/j/{CODE}", follow_redirects=True)

    assert response.status_code == 404
    assert _preview(response) == EMPTY
    assert "Alpha" not in response.get_data(as_text=True)


def test_step_of_an_invite_that_is_no_longer_valid(client, session, add):
    session.add(Settings(key="wizard_acl_enabled", value="false"))
    invitation = add.invite(add.server("Alpha"), add.server("Beta", "emby"))
    add.step()
    _open(client, "/wizard/combo/pre_invite")

    invitation.expires = PAST
    session.commit()

    assert _preview(client.get("/wizard/combo/pre_invite")) == EMPTY


@pytest.mark.usefixtures("fake_plex")
def test_password_page_has_an_empty_preview(client, session):
    _mixed_invite(session, CODE, unlimited=True)

    stranger = client.get(f"/j/{CODE}/password")
    _plex_step(client, CODE)
    guest = client.get(f"/j/{CODE}/password")

    assert (stranger.status_code, guest.status_code) == (404, 200)
    assert _preview(stranger) == _preview(guest) == EMPTY


def test_step_after_the_join_and_help_page_have_an_empty_preview(client, add):
    add.invite(add.server("Alpha"))
    add.step(category="post_invite")
    with client.session_transaction() as visitor:
        visitor["wizard_access"] = CODE

    assert _preview(client.get("/wizard/post-wizard")) == EMPTY
    assert _preview(client.get("/wizard/help")) == EMPTY


# ─── Names in the page title ───────────────────────────────────


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    ("path", "status"),
    [
        (f"/j/{CODE}", 200),
        ("/j/UNKNOWN123", 404),
        ("/login", 200),
        ("/wizard/help", 200),
    ],
    ids=["invite", "refused code", "login", "help"],
)
def test_page_title_shows_names_with_special_characters(
    client, admin_user, add, path, status, name
):
    add.display_name(name)
    add.invite(add.server("Alpha"))

    response = client.get(path)

    assert response.status_code == status
    title = " ".join(_Page(response.get_data(as_text=True)).title.split())
    assert title.endswith(f"- {name}")


@pytest.mark.parametrize("name", NAMES)
def test_step_title_and_error_page_with_special_characters(client, add, name):
    add.display_name(name)
    add.invite(add.server("Alpha"))
    add.step()

    step = _Page(_open(client, "/wizard/pre-wizard").get_data(as_text=True))

    assert step.title.strip().endswith(f"- {name}")
    # The error pages do not show the name.
    assert client.get("/no-such-page").status_code == 404


# ─── Languages ─────────────────────────────────────────────────


def _use_catalog(app, monkeypatch, catalog):
    """Give the app this catalog. The build compiles it in the same way."""
    compiled = io.BytesIO()
    write_mo(compiled, catalog)
    compiled.seek(0)
    monkeypatch.setitem(
        app.extensions["babel"].instance.domain_instance.cache,
        (str(catalog.locale), "messages"),
        Translations(compiled),
    )


@pytest.mark.parametrize(
    ("translations", "expected"),
    [
        ({TEXT: "Neu: %(name)s", OLD_TEXT: "Alt: %(name)s"}, "Neu: Alpha"),
        ({OLD_TEXT: "Alt: %(name)s"}, "Alt: Alpha"),
        ({}, "You've been invited to join Alpha!"),
    ],
    ids=["new sentence", "only the old sentence", "no translation"],
)
def test_language_keeps_its_old_sentence_until_it_has_the_new_one(
    app, client, add, monkeypatch, translations, expected
):
    catalog = Catalog(locale="de")
    for msgid, text in translations.items():
        catalog.add(msgid, text)
    _use_catalog(app, monkeypatch, catalog)
    add.invite(add.server("Alpha"))

    _title, text = _preview(client.get(f"/j/{CODE}?lang=de"))

    assert text == expected


@pytest.mark.parametrize("language", ["ca", "fr", "nl"])
def test_preview_uses_the_catalog_of_weblate(app, client, add, monkeypatch, language):
    with (CATALOGS / language / "LC_MESSAGES" / "messages.po").open("rb") as handle:
        catalog = read_po(handle, locale=language)
    _use_catalog(app, monkeypatch, catalog)
    add.invite(add.server(SPECIAL))
    messages = [catalog.get(TEXT), catalog.get(OLD_TEXT)]
    translated = [m.string for m in messages if m and m.string and not m.fuzzy]

    _title, text = _preview(client.get(f"/j/{CODE}?lang={language}"))

    assert text == translated[0] % {"name": SPECIAL}
