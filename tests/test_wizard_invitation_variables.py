"""The variables of the invitation in a wizard step (#732)."""

import datetime
import re
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest

from app.blueprints.wizard.routes import _render
from app.models import Invitation, MediaServer, Settings, WizardStep

STEP = (
    "Hi {{ guest_name or 'there' }}! M[{{ guest_message }}] "
    "E[{{ invite_expires }}] D[{{ access_days }}]"
)
EXPIRES = datetime.datetime(2099, 12, 31, 12, 0, tzinfo=datetime.UTC)


class _Page(HTMLParser):
    """The text and the tags that a browser reads from HTML."""

    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.text = ""
        self.tags: list[tuple[str, dict]] = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag == "br":
            self.text += "\n"

    def handle_data(self, data):
        self.text += data

    def names(self) -> list[str]:
        return [tag for tag, _attrs in self.tags]


def _step(app, source, **values):
    with app.test_request_context("/"):
        html = _render(SimpleNamespace(content=source), values, "custom")
    assert "Error Loading Step" not in html
    return _Page(html)


# ─── The values are plain text ──────────────────────────────────────────────

NASTY = [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "\"double\" and 'single' & `code`",
    "*one* **two** _three_ ~~four~~",
    "[x](javascript:alert(1))",
    "![x](javascript:alert(1)) <javascript:alert(1)>",
    "[x][1] [1]: javascript:alert(1)",
    "{{ 7 * 7 }} {% raw %} {# note #}",
    '{{ widget:button url="https://example.com" text="x" }}',
    "{: onclick=alert(1) } {.btn}",
    "&lt;b&gt; &#42; \\* C:\\new",
    "# title",
    "1. first",
    "a | b",
    "Zoé 🎬 – Ünal",
    "%(name)s 100%",
    "snake_case_name https://example.com/a_b_c",
]


@pytest.mark.parametrize("value", NASTY)
@pytest.mark.parametrize("name", ["guest_name", "guest_message"])
@pytest.mark.parametrize(
    ("source", "tags"),
    [
        ("{{ NAME }}", ["p"]),
        ("# {{ NAME }}", ["h1"]),
        ("**{{ settings.NAME }}**", ["p", "strong"]),
        ("- {{ NAME }}", ["ul", "li"]),
        ("<p>{{ NAME }}</p>", ["p"]),
        ("|||\n{{ NAME }}\n|||", ["div", "div", "p"]),
        ('<p title="{{ NAME }}">{{ NAME }}</p>', ["p"]),
        ("{% trans who=NAME %}{{ who }}{% endtrans %}", ["p"]),
        ("{{ _('%(who)s', who=NAME) }}", ["p"]),
    ],
)
def test_a_step_shows_the_value_as_it_is(app, name, value, source, tags):
    page = _step(app, source.replace("NAME", name), **{name: value})

    assert page.text.strip() == value
    assert page.names() == tags
    title = page.tags[0][1].get("title", value)
    assert title == value


@pytest.mark.parametrize("value", NASTY)
@pytest.mark.parametrize("card", [False, True])
def test_a_button_shows_the_value_as_it_is(app, value, card):
    source = (
        '{{ widget:button url="https://example.com" text="Hi {{ guest_message }}" }}'
    )
    page = _step(app, f"|||\n{source}\n|||" if card else source, guest_message=value)

    assert page.text.strip() == f"Hi {value}"
    links = [attrs for tag, attrs in page.tags if tag == "a"]
    assert [link["href"] for link in links] == ["https://example.com"]
    assert set(links[0]) == {"href", "class", "style", "target", "rel"}


@pytest.mark.parametrize("line_end", ["\n", "\r\n", "\r", "\u2028"])
@pytest.mark.parametrize("source", ["# {{ guest_message }}", "- {{ guest_message }}"])
def test_a_line_break_stays_in_its_place(app, source, line_end):
    lines = ["One", "", "# Two", "    [x](javascript:alert(1))", "|||", "- a", "|||"]

    page = _step(app, source, guest_message=line_end.join(lines))

    assert [line.strip() for line in page.text.strip().split("\n")] == [
        line.strip() for line in lines
    ]
    assert set(page.names()) <= {"h1", "ul", "li", "br"}


def test_a_line_break_in_a_button_makes_no_card(app):
    source = '{{ widget:button url="https://example.com" text="{{ guest_message }}" }}'

    page = _step(app, source, guest_message="|||\n[x](javascript:alert(1))\n|||")

    assert [a["href"] for tag, a in page.tags if tag == "a"] == ["https://example.com"]


def test_a_variable_without_a_value_is_empty(app):
    source = (
        "{{ guest_name or 'there' }}|{{ guest_message }}|{{ invite_expires }}|"
        "{{ access_days }}|{% if guest_message %}yes{% else %}no{% endif %}"
    )

    assert _step(app, source).text.strip() == "there||||no"
    empty = dict.fromkeys(("guest_name", "guest_message", "invite_expires"), "")
    assert _step(app, source, access_days="", **empty).text.strip() == "there||||no"


def test_the_days_are_a_number(app):
    source = (
        "{% trans count=access_days %}One day{% pluralize %}{{ count }} days"
        "{% endtrans %}{{ ' long' if access_days > 20 }}"
    )
    assert _step(app, source, access_days=30).text.strip() == "30 days long"


# ─── The values come from the invitation of the visitor ─────────────────────


@pytest.fixture
def invite(session):
    server = MediaServer(name="Films", server_type="jellyfin", url="http://films.lan")
    session.add(server)
    for category in ("pre_invite", "post_invite"):
        step = WizardStep(
            server_type="jellyfin", category=category, position=0, markdown=STEP
        )
        session.add(step)
    session.commit()

    def invite(code, **fields):
        invitation = Invitation(code=code, used=False, **fields)
        session.add(invitation)
        invitation.servers.append(server)
        session.commit()

    return invite


def _text(response) -> str:
    assert response.status_code == 200
    # The dates of some languages have special spaces.
    return re.sub(r"\s+", " ", _Page(response.get_data(as_text=True)).text)


def _joined(client, code):
    with client.session_transaction() as guest:
        guest["wizard_access"] = code


@pytest.mark.parametrize("people", [{"max_people": 3}, {"unlimited": True}, {}])
def test_the_steps_show_the_values_of_the_invitation(client, invite, people):
    texts = {"guest_name": "Zoé", "guest_message": "Hello"}
    invite("GUEST001", expires=EXPIRES, duration="30", **texts, **people)
    shown = "Hi Zoé! M[Hello] E[Dec 31, 2099] D[30]"

    assert shown in _text(client.get("/j/GUEST001", follow_redirects=True))
    _joined(client, "GUEST001")
    assert shown in _text(client.get("/wizard/post-wizard"))


@pytest.mark.parametrize("duration", [None, "unlimited"])
def test_an_invitation_without_values(client, invite, duration):
    invite("EMPTY001", duration=duration)

    text = _text(client.get("/j/EMPTY001", follow_redirects=True))

    assert "Hi there! M[] E[] D[]" in text


def test_each_guest_sees_the_name_of_the_open_link(client, invite):
    """Two people of one family use the same browser."""
    invite("ANNA0001", guest_name="Anna")
    invite("BENN0001", guest_name="Ben")
    _joined(client, "ANNA0001")

    assert "Hi Ben!" in _text(client.get("/j/BENN0001", follow_redirects=True))
    assert "Hi Anna!" in _text(client.get("/wizard/post-wizard"))


def test_a_link_that_does_not_work_gives_no_values(client, session, invite):
    session.add(Settings(key="wizard_acl_enabled", value="false"))
    past = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
    invite("EXPIRED1", guest_name="Zoé", expires=past)

    client.get("/j/EXPIRED1")

    assert "Hi there!" in _text(client.get("/wizard/jellyfin/0"))


def test_the_preview_of_an_admin_has_no_values(admin_client, invite):
    invite("GUEST001", guest_name="Zoé")

    assert "Hi there! M[] E[] D[]" in _text(admin_client.get("/wizard/jellyfin/0"))
