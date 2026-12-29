"""The updates of stored wizard steps at startup (app/services/wizard_migration.py)."""

import re
from pathlib import Path

import frontmatter
import pytest
from babel.messages.extract import extract

from app.models import WizardStep
from app.services.wizard_migration import run_wizard_migrations

STEP_FILES = Path(__file__).resolve().parents[1] / "wizard_steps"
OLD_LINK = "https://komga.org/guides/apps.html"
NEW_LINK = "https://komga.org/docs/category/readers"


@pytest.fixture
def add_step(session, monkeypatch):
    monkeypatch.delenv("TESTING", raising=False)

    def add(markdown: str) -> WizardStep:
        step = WizardStep(
            server_type="komga",
            category="post_invite",
            position=WizardStep.query.count(),
            markdown=markdown,
        )
        session.add(step)
        session.commit()
        return step

    return add


def test_stored_steps_get_the_new_link(add_step):
    button = '{{ widget:button url="%s" text=_("📚 View Compatible Readers") }}'
    default = add_step(f"## Readers\n\n{button % OLD_LINK}")
    edited = add_step(f"My text, [apps]({OLD_LINK}) and my link https://example.com")

    assert run_wizard_migrations() is True
    assert run_wizard_migrations() is True  # each start runs it again

    assert default.markdown == f"## Readers\n\n{button % NEW_LINK}"
    assert (
        edited.markdown
        == f"My text, [apps]({NEW_LINK}) and my link https://example.com"
    )


def test_steps_without_the_old_link_stay_as_they_are(add_step):
    texts = [
        "https://komga.org/guides/",
        "https://example.com/?to=komga.org/guides/apps.html",
        f"[Readers]({NEW_LINK})",
    ]
    steps = [add_step(text) for text in texts]
    before = [step.updated_at for step in steps]

    assert run_wizard_migrations() is True

    assert [step.markdown for step in steps] == texts
    assert [step.updated_at for step in steps] == before


def test_the_default_steps_do_not_have_the_old_link():
    links = {
        link
        for path in STEP_FILES.rglob("*.md")
        for link in re.findall(r'https?://[^\s")]+', path.read_text(encoding="utf-8"))
    }

    assert NEW_LINK in links
    assert OLD_LINK not in links


# ─── The default download steps ───────────────────────────────────────

NAMES = {"plex": "Plex", "jellyfin": "Jellyfin", "emby": "Emby"}
TV_NAMES = {
    "plex": "Apple TV, Fire TV, Roku, Chromecast",
    "jellyfin": "Apple TV, Fire TV, Roku, Chromecast, Android TV",
    "emby": "Apple TV, Fire TV, Roku, Chromecast, Android TV",
}
# The default steps of the releases 2025.5 to v2025.9.7.
FIRST_TITLE = "Join & download <name>"
FIRST_TEXT = """## {{ _("Join & Download <name> for this device") }}

{{ _("Great news! You now have access to our media collection.") }}

{{ _("Planning on watching films on this device? Download the <name> app first.") }}

[{{ _("Download") }}](<url>){target=_blank .btn}"""
FIRST_URLS = {
    "plex": "https://www.plex.tv/en-gb/media-server-downloads/#plex-app",
    "jellyfin": "https://jellyfin.org/downloads",
    "emby": "https://emby.media/download.html",
}
# The default steps of the releases v2025.10.0 to v2026.12.2.
CARD_TITLE = "{{ _('Download <name> Clients') }}"
CARD_TEXT = """## 💾 {{ _('Download <name> Clients') }}

{{ _('<name> has many clients from which you can view our media!') }}

|||
### 📺 {{ _('Watch Anywhere') }}

{{ _('<name> works almost everywhere — install the app on your favourite devices:') }}

- 📱 **{{ _('Mobile') }}**: {{ _('iOS & Android phones/tablets') }}
- 🖥️ **{{ _('Desktop') }}**: {{ _('Windows, macOS, Linux') }}
- 📺 **{{ _('Smart TVs & Streaming Devices') }}**: {{ _('<tvs>') }}
- 🎮 **{{ _('Consoles') }}**: {{ _('PlayStation & Xbox') }}
- 🌐 **{{ _('Web App') }}**: {{ _('Watch instantly in your browser') }}
|||

{{ widget:button url="<url>" text=_("⬇️ Download <name> Clients") }}"""
CARD_URLS = FIRST_URLS | {
    "plex": "https://www.plex.tv/media-server-downloads/#plex-app"
}


def _fill(text: str, server_type: str, url: str = "") -> str:
    for key, value in {
        "<name>": NAMES[server_type],
        "<tvs>": TV_NAMES[server_type],
        "<url>": url,
    }.items():
        text = text.replace(key, value)
    return text


OLD_STEPS = [
    pytest.param(
        server_type,
        _fill(title, server_type),
        _fill(text, server_type, urls[server_type]),
        id=f"{server_type}-{release}",
    )
    for release, title, text, urls in (
        ("2025.5", FIRST_TITLE, FIRST_TEXT, FIRST_URLS),
        ("2025.10", CARD_TITLE, CARD_TEXT, CARD_URLS),
    )
    for server_type in NAMES
]


@pytest.fixture
def download_step(add_step, session):
    def add(server_type: str, title: str, markdown: str) -> WizardStep:
        step = add_step(markdown)
        step.server_type = server_type
        step.title = title
        session.commit()
        return step

    return add


@pytest.mark.parametrize("server_type", sorted(NAMES))
def test_the_default_download_step_is_short(server_type):
    text = frontmatter.load(str(STEP_FILES / server_type / "02_download.md")).content

    assert text == _fill(
        CARD_TEXT.split("|||")[0] + "{{ widget:get_the_app }}", server_type
    )


@pytest.mark.parametrize(("server_type", "title", "text"), OLD_STEPS)
def test_an_old_default_step_becomes_the_new_one(
    download_step, server_type, title, text
):
    new = frontmatter.load(str(STEP_FILES / server_type / "02_download.md"))
    step = download_step(server_type, title, text)

    assert run_wizard_migrations() is True
    # The same as in a new install.
    assert step.markdown == new.content
    assert step.title == new["title"]

    changed = step.updated_at
    assert run_wizard_migrations() is True
    assert (step.markdown, step.updated_at) == (new.content, changed)


@pytest.mark.parametrize(("server_type", "title", "text"), OLD_STEPS)
def test_an_edited_download_step_stays(
    download_step, session, server_type, title, text
):
    steps = [
        download_step(server_type, title, edited)
        for edited in (
            text + "\n\nAsk Sam if you need help.",
            text.replace("Download", "Get", 1),
            text.replace("https://", "http://"),
            # The step editor saves the texts without the translation calls.
            re.sub(r"\{\{ _\(['\"](.*?)['\"]\) \}\}", r"\1", text),
            text + "\n",
        )
    ]
    # An import can change only the title.
    steps.append(download_step(server_type, "Get your app", text))
    # The same text in a bundle is not a default step.
    steps.append(download_step("custom", title, text))
    before = [(step.title, step.markdown, step.updated_at) for step in steps]

    assert run_wizard_migrations() is True

    session.expire_all()
    assert [(step.title, step.markdown, step.updated_at) for step in steps] == before


def test_an_edited_step_keeps_the_translations_of_its_texts():
    # An edited step keeps its card and its button. The default steps do not
    # have these texts now, so the code must have them for the translation files.
    with (STEP_FILES.parent / "app/services/wizard_migration.py").open("rb") as source:
        kept = {message[1] for message in extract("python", source, {"_l": None})}

    for server_type in NAMES:
        card_and_button = _fill(CARD_TEXT, server_type).split("|||", 1)[1]
        texts = re.findall(r"_\(['\"](.*?)['\"]\)", card_and_button)
        assert len(texts) == 13
        assert set(texts) <= kept
