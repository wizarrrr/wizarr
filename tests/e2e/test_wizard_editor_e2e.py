"""The wizard step editor (Settings > Wizard) in the admin shell.

The step dialog is a native <dialog> that htmx fills; the Markdown editor
(tiny-mde) starts after the swap. The app runs in a thread of this process,
on the database of the session app.
"""

import re
import threading
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.extensions import db
from app.models import MediaServer, WizardBundle, WizardBundleStep, WizardStep
from tests.conftest import TestConfig

VENDOR = Path(__file__).resolve().parents[2] / "app/static/js/vendor"

# Without the vendor assets, the browser loads neither htmx nor Alpine.
pytestmark = pytest.mark.skipif(
    not (VENDOR / "alpine.min.js").exists() or not (VENDOR / "htmx.min.js").exists(),
    reason="run npm --prefix app/static run build first",
)


@pytest.fixture(scope="module")
def app_url(app):
    server = make_server("127.0.0.1", 0, create_app(TestConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def steps(session):
    session.add(
        MediaServer(name="Plex", server_type="plex", url="http://plex", api_key="k")
    )
    steps = [
        WizardStep(
            server_type="plex",
            category=category,
            position=0,
            title=title,
            markdown=f"# {title}",
        )
        for category, title in (("pre_invite", "Rules"), ("post_invite", "Welcome"))
    ]
    session.add_all(steps)
    session.commit()
    return {step.title: step.id for step in steps}


@pytest.fixture
def editor(page: Page, app_url, admin_user, steps):
    page.goto(f"{app_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)
    # The login lands on /admin: a new hash alone does not load the page again.
    page.goto(f"{app_url}/admin#settings")
    page.reload()
    page.locator('[hx-get="/settings/wizard/"]').first.click()
    expect(page.locator("#tab-body ol[data-sortable]").first).to_be_attached()
    return page


def _row(page: Page, title: str):
    return page.locator("li[data-id]", has_text=title)


def test_edit_step_in_the_dialog(editor: Page, steps):
    dialog = editor.locator("#step-modal")

    _row(editor, "Welcome").get_by_role("button", name="Edit step").click()

    expect(dialog).to_have_attribute("open", "")
    expect(dialog.get_by_role("heading", name="Edit Wizard Step")).to_be_visible()
    # tiny-mde replaces the textarea, inside the dialog.
    markdown = dialog.get_by_role("textbox", name="Markdown")
    expect(markdown).to_have_class(re.compile(r"\bTinyMDE\b"))
    expect(markdown).to_contain_text("Welcome")
    expect(dialog.locator("textarea[name=markdown]")).to_be_hidden()

    dialog.get_by_role("button", name="Card").click()
    expect(markdown).to_contain_text("Card Title")

    dialog.get_by_label("Title").fill("Welcome aboard")
    dialog.get_by_role("button", name="Save").click()

    expect(dialog).not_to_have_attribute("open", "")
    expect(_row(editor, "Welcome aboard")).to_be_visible()
    step = db.session.get(WizardStep, steps["Welcome"])
    db.session.refresh(step)
    assert "Card Title" in step.markdown


def test_dialog_shows_the_next_step_after_close(editor: Page):
    dialog = editor.locator("#step-modal")

    _row(editor, "Welcome").get_by_role("button", name="Edit step").click()
    expect(dialog.get_by_role("textbox", name="Markdown")).to_contain_text("Welcome")
    editor.keyboard.press("Escape")
    expect(dialog).not_to_have_attribute("open", "")

    _row(editor, "Rules").get_by_role("button", name="Edit step").click()
    # One editor with the new step: not the old text, not a second textarea.
    expect(dialog.get_by_role("textbox", name="Markdown")).to_contain_text("Rules")
    expect(dialog.get_by_role("textbox", name="Markdown")).to_have_class(
        re.compile(r"\bTinyMDE\b")
    )


def test_dialog_form_with_errors_stays_open(editor: Page):
    dialog = editor.locator("#step-modal")

    editor.get_by_role("button", name="Create Step").first.click()
    expect(dialog.get_by_role("heading", name="Add a new wizard step")).to_be_visible()
    markdown = dialog.get_by_role("textbox", name="Markdown")
    expect(markdown).to_be_visible()
    # An empty Markdown text: the server shows the form again, in the dialog.
    dialog.get_by_role("button", name="Save").click()

    expect(dialog.locator("#markdown-error")).to_be_visible()
    expect(dialog).to_have_attribute("open", "")
    # Only the editor shows, not also its textarea.
    expect(dialog.get_by_role("textbox", name="Markdown")).to_have_class(
        re.compile(r"\bTinyMDE\b")
    )


def test_delete_asks_in_the_confirm_dialog(editor: Page, steps):
    confirm = editor.locator("#ui-confirm[open]")

    _row(editor, "Rules").get_by_role("button", name="Delete step").click()
    expect(confirm).to_be_visible()
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    expect(_row(editor, "Rules")).to_be_visible()

    _row(editor, "Rules").get_by_role("button", name="Delete step").click()
    confirm.get_by_role("button", name="Delete").click()
    expect(_row(editor, "Rules")).to_have_count(0)
    # The empty category shows its empty state.
    expect(editor.get_by_text("No pre-invite steps configured")).to_be_visible()
    assert db.session.get(WizardStep, steps["Rules"]) is None


def _drag(page: Page, item: str, onto: str, url: str):
    """Drag the step *item* by its handle to the end of the step *onto*."""
    handle = _row(page, item).locator(".drag").bounding_box()
    below = _row(page, onto).bounding_box()
    with page.expect_response(url) as response:
        page.mouse.move(handle["x"] + 20, handle["y"] + 20)
        page.mouse.down()
        page.mouse.move(below["x"] + 30, below["y"] + below["height"] - 5, steps=20)
        page.mouse.up()
    assert response.value.ok


def test_drag_step_to_the_other_category(editor: Page, steps):
    target = editor.locator('ol[data-category="pre_invite"]')

    _drag(editor, "Welcome", "Rules", "**/settings/wizard/reorder")

    expect(target.locator("li[data-id]")).to_have_count(2)
    expect(editor.get_by_text("No post-invite steps configured")).to_be_visible()
    step = db.session.get(WizardStep, steps["Welcome"])
    db.session.refresh(step)
    assert step.category == "pre_invite"


def test_drag_bundle_step_to_the_other_category(editor: Page, session):
    bundle = WizardBundle(name="Family")
    rows = [
        WizardStep(
            server_type="custom",
            category=category,
            position=0,
            title=title,
            markdown="x",
        )
        for category, title in (("pre_invite", "Rules"), ("post_invite", "Kids"))
    ]
    session.add(bundle)
    session.add_all(rows)
    session.flush()
    session.add_all(
        WizardBundleStep(bundle_id=bundle.id, step_id=step.id, position=index)
        for index, step in enumerate(rows)
    )
    session.commit()
    editor.locator('[data-tab="custom"]').click()
    target = editor.locator('ol[data-sortable="bundle"][data-category="pre_invite"]')
    expect(target).to_be_visible()

    _drag(editor, "Kids", "Rules", f"**/settings/wizard/bundle/{bundle.id}/reorder")

    expect(target.locator("li[data-id]")).to_have_count(2)
    expect(editor.get_by_text("No post-invite steps configured")).to_be_visible()
    db.session.refresh(rows[1])
    assert rows[1].category == "pre_invite"
    order = WizardBundleStep.query.filter_by(bundle_id=bundle.id).order_by(
        WizardBundleStep.position
    )
    assert [row.step_id for row in order] == [rows[0].id, rows[1].id]


def test_preset_form_shows_the_fields_of_the_preset(editor: Page):
    dialog = editor.locator("#step-modal")

    editor.get_by_role("button", name="Add Preset").click()
    expect(dialog.get_by_label("Discord Server ID")).to_be_visible()
    expect(dialog.get_by_label("Seerr/Ombi URL")).to_be_hidden()

    dialog.get_by_label("Preset").select_option("overseerr_requests")
    expect(dialog.get_by_label("Discord Server ID")).to_be_hidden()
    expect(dialog.get_by_label("Seerr/Ombi URL")).to_be_visible()


def test_import_with_replace_asks_first(editor: Page):
    dialog = editor.locator("#step-modal")
    requests: list[str] = []
    editor.on("request", lambda request: requests.append(request.method))

    editor.get_by_role("button", name="Import").click()
    dialog.get_by_label("JSON File").set_input_files(
        files=[{"name": "steps.json", "mimeType": "application/json", "buffer": b"{}"}]
    )
    dialog.get_by_label("Replace Existing").check()
    requests.clear()
    dialog.get_by_role("button", name="Import Steps").click()

    confirm = editor.locator("#ui-confirm[open]")
    expect(confirm).to_be_visible()
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    assert "POST" not in requests
    expect(dialog).to_have_attribute("open", "")

    with editor.expect_response("**/settings/wizard/import") as response:
        dialog.get_by_role("button", name="Import Steps").click()
        confirm.get_by_role("button", name="Import Steps").click()
    assert response.value.request.method == "POST"
    # The file has no steps: the list shows the error, and the dialog closes.
    expect(dialog).not_to_have_attribute("open", "")
    expect(editor.locator("#tab-body [role=alert]").first).to_contain_text(
        "Import failed"
    )


def _add_blocks(dialog, page: Page) -> None:
    """Press the three new buttons of the "Add..." row, and save."""
    markdown = dialog.get_by_role("textbox", name="Markdown")
    expect(markdown).to_have_class(re.compile(r"\bTinyMDE\b"))
    row = dialog.get_by_role("group", name="Add...")
    for label, text in (
        ("Image", "widget:image"),
        ("Slideshow", "picture-2.jpg"),
        ("Get the app", "widget:get_the_app"),
    ):
        row.get_by_role("button", name=label, exact=True).click()
        expect(markdown).to_contain_text(text)
    dialog.get_by_role("button", name="Save").click()
    expect(dialog).not_to_have_attribute("open", "")


def _expect_blocks(page: Page, url: str) -> None:
    """The examples of the buttons work: no note for the admin."""
    page.route(
        "https://example.com/**",
        lambda route: route.fulfill(content_type="image/svg+xml", body="<svg/>"),
    )
    page.goto(url)
    expect(page.locator("#wizard-content figure img")).to_have_count(3)
    expect(page.locator("[data-slide-position]")).to_have_text("1 of 2")
    expect(page.locator("[data-get-the-app]")).to_be_visible()
    expect(page.locator("[data-admin-note]")).to_have_count(0)


def test_the_new_blocks_in_a_default_step(editor: Page, app_url):
    _row(editor, "Rules").get_by_role("button", name="Edit step").click()

    _add_blocks(editor.locator("#step-modal"), editor)

    _expect_blocks(editor, f"{app_url}/wizard/plex/0")


def test_the_new_blocks_in_a_bundle_step(editor: Page, app_url, session):
    step = WizardStep(
        server_type="custom",
        category="post_invite",
        position=0,
        title="Kids",
        markdown="x",
    )
    bundle = WizardBundle(name="Family")
    session.add_all([bundle, step])
    session.flush()
    session.add(WizardBundleStep(bundle_id=bundle.id, step_id=step.id, position=0))
    session.commit()
    editor.locator('[data-tab="custom"]').click()
    _row(editor, "Kids").get_by_role("button", name="Edit step").click()

    _add_blocks(editor.locator("#step-modal"), editor)

    _expect_blocks(editor, f"{app_url}/wizard/bundle-preview/{bundle.id}/0")
