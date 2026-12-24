"""The updates of stored wizard steps at startup (app/services/wizard_migration.py)."""

import re
from pathlib import Path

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
