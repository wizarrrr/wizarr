"""The "Image" and "Slideshow" blocks of the guide.

{{ widget:image url="..." caption="..." alt="..." }}
{{ widget:slideshow url="..." caption="..." url="..." caption="..." }}
"""

import re
from html.parser import HTMLParser

import pytest

from app.models import MediaServer, Settings, WizardStep

NOTE = "Only admins see this note"
ONE = "https://pictures.example.org/one.png"
TWO = "http://pictures.example.org/two.gif?size=2&v=3"


def _call(widget: str, arguments: str) -> str:
    """The call of a widget in a step."""
    return "{{ widget:" + widget + " " + arguments + " }}"


SLIDESHOW = _call(
    "slideshow",
    f"""
  url="{ONE}" caption="Open the menu"
  url="{TWO}" caption="Tap the star" alt="A yellow star"
""",
)


class _Tags(HTMLParser):
    """Read a page as a browser does: the tags with their attributes."""

    def __init__(self, html: str):
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


@pytest.fixture
def show(app, session, admin_client):
    """Show a step to a guest or to an admin. Give the HTML of the step."""
    session.add(Settings(key="wizard_acl_enabled", value="false"))
    session.add(MediaServer(name="Family", server_type="plex", url="http://plex.lan"))
    step = WizardStep(server_type="plex", category="post_invite", position=0)
    session.add(step)

    def show(markdown: str, *, admin: bool = False) -> str:
        step.markdown = f"Before the block\n\n{markdown}\n\nAfter the block"
        session.commit()
        client = admin_client if admin else app.test_client()
        response = client.get("/wizard/plex/0", headers={"HX-Request": "true"})
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        # The text around a block always stays, also when the block is wrong.
        assert "Before the block" in html
        assert "After the block" in html
        assert "Error Loading Step" not in html
        return html

    return show


def _pictures(html: str) -> list[dict[str, str | None]]:
    """The pictures of the step, without the server logo of the page."""
    return [
        attrs
        for tag, attrs in _Tags(html).tags
        if tag == "img" and "/svg-logos/" not in (attrs["src"] or "")
    ]


def test_an_image_with_a_caption(show):
    html = show(_call("image", f'url="{TWO}" caption="Open the menu"'))

    (picture,) = _pictures(html)
    assert picture["src"] == TWO
    assert picture["alt"] == "Open the menu"
    assert picture["loading"] == "lazy"
    assert re.search(r"<figcaption[^>]*>\s*Open the menu\s*</figcaption>", html)
    assert NOTE not in html


def test_an_image_with_its_own_alt_text(show):
    html = show(_call("image", f'url="{ONE}" alt="The red button"'))

    (picture,) = _pictures(html)
    assert picture["alt"] == "The red button"
    assert "<figcaption" not in html


def test_an_image_without_a_text_has_an_alt_text_and_a_note(show):
    markdown = _call("image", f'url="{ONE}"')

    assert _pictures(show(markdown))[0]["alt"]
    assert NOTE not in show(markdown)
    assert NOTE in show(markdown, admin=True)


def test_a_slideshow(show):
    html = show(SLIDESHOW)

    assert [(p["src"], p["alt"], p["loading"]) for p in _pictures(html)] == [
        (ONE, "Open the menu", "lazy"),
        (TWO, "A yellow star", "lazy"),
    ]
    assert re.findall(r"<figcaption[^>]*>\s*(.*?)\s*</figcaption>", html) == [
        "Open the menu",
        "Tap the star",
    ]
    tags = _Tags(html).tags
    # The keyboard can go to the pictures, and the buttons have names.
    assert [a for _t, a in tags if "data-slides" in a and a["tabindex"] == "0"]
    names = [a.get("aria-label") for t, a in tags if t == "button"]
    assert names == ["Previous picture", "Next picture"]


def test_a_slideshow_with_one_picture_has_no_buttons(show):
    html = show(_call("slideshow", f'url="{ONE}" caption="Open the menu"'))

    assert len(_pictures(html)) == 1
    assert "<button" not in html


def test_the_captions_use_the_variables_of_the_step(show):
    html = show(
        _call("image", f'url="{ONE}" caption="Open {{{{ server_name }}}}"')
        + "\n\n"
        + _call("image", f'url="{TWO}" caption=_("Next")')
    )

    assert [p["alt"] for p in _pictures(html)] == ["Open Family", "Next"]


BAD_ADDRESSES = [
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    " javascript:alert(1)",
    "data:image/svg+xml,<svg onload=alert(1)>",
    "file:///etc/passwd",
    "//pictures.example.org/one.png",
    "/static/one.png",
    "one.png",
    "https://",
    "https://[bad",
    "https://pictures.example.org/a b.png",
    "https://pictures.example.org/<b>.png",
    "",
]


@pytest.mark.parametrize("address", BAD_ADDRESSES)
@pytest.mark.parametrize("widget", ["image", "slideshow"])
def test_a_wrong_address_shows_no_picture(show, widget, address):
    markdown = _call(widget, f'url="{address}" caption="Open the menu"')

    html = show(markdown)
    assert _pictures(html) == []
    assert "Open the menu" not in html
    assert NOTE not in html
    assert "alert(1)" not in html

    preview = show(markdown, admin=True)
    assert NOTE in preview
    assert _pictures(preview) == []


@pytest.mark.parametrize("widget", ["image", "slideshow"])
@pytest.mark.parametrize(
    "arguments",
    [
        # Quotes in the address and in the caption.
        'url="https://pictures.example.org/1.png"onerror="alert(1)" caption="Menu"',
        "url=https://pictures.example.org/1.png'onerror='alert(1) caption=\"Menu\"",
        'url="https://pictures.example.org/1.png" caption="<script>alert(1)</script>"',
        'url="https://pictures.example.org/1.png" caption="\' onload=\'alert(1)"',
        'url="https://pictures.example.org/1.png" caption="Menu" alt="\'><b onclick=x>"',
        'url="https://pictures.example.org/1.png" caption="**bold** [a](javascript:x)"',
        'url="https://pictures.example.org/1.png" caption="|||"',
    ],
)
def test_quotes_and_html_have_no_effect(show, widget, arguments):
    html = show(_call(widget, arguments))

    around = _Tags(show("")).tags
    for tag, attrs in _Tags(html).tags:
        assert not [name for name in attrs if name.startswith("on")]
        if (tag, attrs) not in around:
            assert tag in {"div", "section", "figure", "img", "figcaption"}
    for picture in _pictures(html):
        assert picture["src"].startswith("https://pictures.example.org/1.png")
        assert set(picture) == {"src", "alt", "loading", "decoding", "class"}


def test_a_caption_shows_as_it_is(show):
    caption = "Tap <b>Menu</b> & *then* it's 5 > 3"

    html = show(_call("image", f'url="{ONE}" caption="{caption}"'))

    assert _pictures(html)[0]["alt"] == caption
    assert "<b>" not in html
    assert "<em>" not in html


def test_a_wrong_picture_does_not_hide_the_others(show):
    markdown = SLIDESHOW.replace(ONE, "javascript:alert(1)")

    html = show(markdown)
    assert [p["src"] for p in _pictures(html)] == [TWO]
    assert NOTE not in html

    preview = show(markdown, admin=True)
    assert "Picture 1" in preview
    assert "Picture 2" not in preview


@pytest.mark.parametrize(
    "block",
    [
        "{{ widget:slideshow }}",
        '{{ widget:slideshow caption="No address" }}',
        "{{ widget:image }}",
        # A closing quote is missing.
        '{{ widget:image url="https://pictures.example.org/1.png caption="Menu" }}',
        '{{ widget:slideshow\n  url="https://pictures.example.org/1.png\n}}',
        # Names that the code uses.
        '{{ widget:image server_type="plex" _context="x" self="y" }}',
        '{{ widget:button self="y" server_type="z" }}',
        # A typing error in the name.
        "{{ widget:slidshow }}",
        "{{ widget:<script>alert(1)</script> }}",
        "{{ widget: }}",
        '{{ widget:button url="https://example.org" text="" }}',
    ],
)
def test_an_empty_or_wrong_block(show, block):
    html = show(block)
    assert html == show("")
    assert "widget:" not in html

    preview = show(block, admin=True)
    assert NOTE in preview
    assert "<script>alert" not in preview


def test_a_block_that_fails_does_not_break_the_step(show, monkeypatch):
    from app.services import wizard_widgets

    def fail(*_args, **_kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(
        wizard_widgets.WIDGET_REGISTRY["recently_added_media"], "get_data", fail
    )
    monkeypatch.setattr(wizard_widgets.WIDGET_REGISTRY["slideshow"], "render", fail)

    for block in ("{{ widget:recently_added_media }}", SLIDESHOW):
        assert show(block) == show("")
        preview = show(block, admin=True)
        assert NOTE in preview
        assert "secret detail" not in preview


@pytest.mark.parametrize(
    "content",
    ["", _call("image", 'url="wrong" caption="x"'), _call("nothing", "")],
    ids=["empty", "wrong picture", "unknown block"],
)
def test_a_card_without_content_is_not_there_for_a_guest(show, content):
    card = f"|||\n{content}\n|||"

    assert show(card).split() == show("").split()
    assert NOTE in show(card, admin=True)
