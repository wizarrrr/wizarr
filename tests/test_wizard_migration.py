"""The updates of stored wizard steps at startup (app/services/wizard_migration.py)."""

import re
from pathlib import Path

import frontmatter
import pytest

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


# ─── The "Get the app" block in the default download steps ────────────

BLOCK = "{{ widget:get_the_app }}"
OLD_BUTTONS = {
    "plex": '{{ widget:button url="https://www.plex.tv/media-server-downloads/#plex-app" text=_("⬇️ Download Plex Clients") }}',
    "jellyfin": '{{ widget:button url="https://jellyfin.org/downloads" text=_("⬇️ Download Jellyfin Clients") }}',
    "emby": '{{ widget:button url="https://emby.media/download.html" text=_("⬇️ Download Emby Clients") }}',
}
# The default step of the releases 2025.5 to v2025.9.7.
FIRST_STEP = """## {{{{ _("Join & Download {name} for this device") }}}}

{{{{ _("Great news! You now have access to our media collection.") }}}}

{{{{ _("Planning on watching films on this device? Download the {name} app first.") }}}}

"""
FIRST_BUTTONS = {
    "plex": '[{{ _("Download") }}](https://www.plex.tv/en-gb/media-server-downloads/#plex-app){target=_blank .btn}',
    "jellyfin": '[{{ _("Download") }}](https://jellyfin.org/downloads){target=_blank .btn}',
    "emby": '[{{ _("Download") }}](https://emby.media/download.html){target=_blank .btn}',
}


def _default(server_type: str) -> str:
    path = STEP_FILES / server_type / "02_download.md"
    return frontmatter.load(str(path)).content


@pytest.fixture
def download_step(add_step, session):
    def add(server_type: str, markdown: str) -> WizardStep:
        step = add_step(markdown)
        step.server_type = server_type
        session.commit()
        return step

    return add


@pytest.mark.parametrize("server_type", sorted(OLD_BUTTONS))
def test_an_old_default_step_becomes_the_new_one(download_step, server_type):
    new = _default(server_type)
    assert new.count(BLOCK) == 1
    step = download_step(server_type, new.replace(BLOCK, OLD_BUTTONS[server_type]))

    assert run_wizard_migrations() is True
    assert step.markdown == new

    changed = step.updated_at
    assert run_wizard_migrations() is True
    assert (step.markdown, step.updated_at) == (new, changed)


@pytest.mark.parametrize("server_type", sorted(FIRST_BUTTONS))
def test_the_first_default_step_gets_the_block(download_step, server_type):
    text = FIRST_STEP.format(name=server_type.title())
    step = download_step(server_type, text + FIRST_BUTTONS[server_type])

    assert run_wizard_migrations() is True

    assert step.markdown == text + BLOCK


@pytest.mark.parametrize("server_type", sorted(OLD_BUTTONS))
def test_an_edited_download_step_stays(download_step, session, server_type):
    old = _default(server_type).replace(BLOCK, OLD_BUTTONS[server_type])
    texts = [
        old + "\n\nAsk Sam if you need help.",
        old.replace("Download", "Get", 1),
        old.replace("https://", "http://"),
        # The step editor saves the texts without the translation calls.
        re.sub(r"\{\{ _\('(.*?)'\) \}\}", r"\1", old),
        old + "\n",
    ]
    steps = [download_step(server_type, text) for text in texts]
    # The same text in a bundle is not a default step.
    steps.append(download_step("custom", old))
    before = [(step.markdown, step.updated_at) for step in steps]

    assert run_wizard_migrations() is True

    session.expire_all()
    assert [(step.markdown, step.updated_at) for step in steps] == before


def test_an_edited_step_keeps_the_translation_of_its_button():
    # The editor keeps `_("...")` in the button. The default steps do not have
    # these texts now, so the code must have them for the translation files.
    source = (STEP_FILES.parent / "app/services/wizard_migration.py").read_text(
        encoding="utf-8"
    )
    for name in ("Plex", "Jellyfin", "Emby"):
        assert f'_l("⬇️ Download {name} Clients")' in source
