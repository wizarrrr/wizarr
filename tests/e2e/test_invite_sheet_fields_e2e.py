"""The fields of the create-invite sheet and the names in the invitation list,
in a real browser.

A field that is outside the form, or that a closed part disables, does not
reach the server. So these tests fill the sheet and read the database. The app
runs in a thread of this process, on the database of the session app.
"""

import threading
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import (
    Invitation,
    MediaServer,
    Settings,
    User,
    WizardStep,
    invitation_users,
)
from tests.conftest import TestConfig

VENDOR = Path(__file__).resolve().parents[2] / "app/static/js/vendor"

# Without the vendor assets, the browser loads neither htmx nor Alpine.
pytestmark = pytest.mark.skipif(
    not (VENDOR / "alpine.min.js").exists() or not (VENDOR / "htmx.min.js").exists(),
    reason="run npm --prefix app/static run build first",
)
PHONE = {"width": 390, "height": 844}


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
def server(session):
    server = MediaServer(
        name="Films", server_type="jellyfin", url="http://127.0.0.1:9", verified=True
    )
    session.add_all([server, Settings(key="server_name", value="Home")])
    session.commit()
    return server


@pytest.fixture
def signed_in(page: Page, admin_url, admin_user):
    page.goto(f"{admin_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)
    page.wait_for_load_state("networkidle")
    return page


def _open(page: Page, admin_url: str, section: str) -> None:
    page.goto(f"{admin_url}/admin#{section}")
    # A new hash alone does not load the page again.
    page.reload()


def _open_sheet(page: Page, admin_url: str):
    _open(page, admin_url, "invites")
    page.locator("#newInviteBtn").click()
    sheet = page.locator("#invite-dialog[open]")
    expect(sheet.get_by_role("heading", name="Create Invitation")).to_be_visible()
    return sheet


def test_the_sheet_sends_all_its_new_fields(
    signed_in: Page, admin_url, server, session
):
    session.add(
        WizardStep(
            server_type="jellyfin",
            category="pre_invite",
            position=0,
            markdown="# Hi {{ guest_name or 'there' }}!\n\n{{ guest_message }}",
        )
    )
    session.commit()
    page = signed_in
    sheet = _open_sheet(page, admin_url)

    # The usual sheet: the label shows, the other options are closed.
    advanced = sheet.get_by_role("button", name="Advanced Options")
    expect(advanced).to_have_attribute("aria-expanded", "false")
    expect(sheet.get_by_label("Name of the guest")).to_be_hidden()
    sheet.get_by_text("1 week", exact=True).click()
    sheet.get_by_label("Label").fill("Cousin of Anna")
    advanced.click()
    sheet.get_by_label("Duration").fill("30")
    sheet.get_by_text("A number of people", exact=True).click()
    sheet.get_by_role("spinbutton", name="Number of people").fill("3")
    sheet.get_by_label("Name of the guest").fill("Zoé <b>*x*</b>")
    sheet.get_by_label("Message for the guest").fill("Hello\n[x](javascript:alert(1))")

    # A mistake: the sheet shows the error and keeps all choices.
    sheet.get_by_role("switch", name="Allow Downloads").check()
    session.add(Invitation(code="TAKEN001", used=False))
    session.commit()
    code = sheet.get_by_label("Invite Code String")
    code.fill("TAKEN001")
    create = sheet.get_by_role("button", name="Create Invitation")
    create.click()
    error = sheet.get_by_role("alert")
    expect(error).to_have_text("Invalid or duplicate code")
    expect(error).to_be_in_viewport()
    expect(advanced).to_have_attribute("aria-expanded", "true")
    expect(sheet.get_by_label("Label")).to_have_value("Cousin of Anna")
    expect(sheet.get_by_role("spinbutton", name="Number of people")).to_have_value("3")
    expect(sheet.get_by_role("switch", name="Allow Downloads")).to_be_checked()
    code.fill("FIELDS01")
    create.click()
    expect(sheet.get_by_text("Successfully generated an Invitation!")).to_be_visible()

    session.expire_all()
    invitation = Invitation.query.filter_by(code="FIELDS01").one()
    assert invitation.label == "Cousin of Anna"
    assert invitation.guest_name == "Zoé <b>*x*</b>"
    assert invitation.guest_message == "Hello\n[x](javascript:alert(1))"
    assert invitation.duration == "30"
    assert invitation.max_people == 3
    assert invitation.allow_downloads is True
    assert (invitation.expires - invitation.created).days == 7
    # The list behind the sheet loads again, with the label.
    expect(page.locator("#invite_table")).to_contain_text("Cousin of Anna")

    # The guest reads the texts as they are. The label is not on the page.
    page.context.clear_cookies()
    page.goto(f"{admin_url}/j/FIELDS01")
    step = page.locator("#wizard-content")
    expect(step.get_by_role("heading", name="Hi Zoé <b>*x*</b>!")).to_be_visible()
    expect(step).to_contain_text("[x](javascript:alert(1))")
    expect(step.locator("a[href^='javascript']")).to_have_count(0)
    assert "Cousin of Anna" not in page.content()


def test_the_sheet_starts_with_the_defaults_of_the_settings(
    signed_in: Page, admin_url, server, session
):
    page = signed_in
    _open(page, admin_url, "settings")
    page.get_by_label("Expiration").select_option(label="1 month")
    page.get_by_label("Duration").fill("90")
    number = page.locator("#field-invite_default_max_people")
    expect(number).to_be_hidden()
    page.get_by_label("Who can use the link").select_option(label="A number of people")
    number.fill("4")
    with page.expect_response("**/settings/general") as saved:
        page.get_by_role("button", name="Save Settings").click()
    assert saved.value.request.method == "POST"
    # The page after the save shows the number again.
    expect(number).to_have_value("4")

    sheet = _open_sheet(page, admin_url)

    expect(sheet.get_by_role("radio", name="1 month")).to_be_checked()
    # The preview uses the default too.
    expect(sheet.get_by_text("Expires in 1 month")).to_be_visible()
    expect(sheet.get_by_label("Duration")).to_have_value("90")
    expect(sheet.get_by_role("radio", name="A number of people")).to_be_checked()
    expect(sheet.get_by_role("spinbutton", name="Number of people")).to_have_value("4")

    sheet.get_by_text("Unlimited", exact=True).click()
    expect(sheet.locator("#max_people")).to_be_hidden()
    sheet.get_by_role("button", name="Create Invitation").click()
    expect(sheet.get_by_text("Successfully generated an Invitation!")).to_be_visible()
    session.expire_all()
    invitation = Invitation.query.one()
    assert (invitation.unlimited, invitation.max_people) == (True, None)
    assert invitation.duration == "90"
    assert (invitation.expires - invitation.created).days == 30


def test_the_names_on_a_phone(signed_in: Page, admin_url, server, session):
    invitation = Invitation(code="PEOPLE01", unlimited=True, used=True)
    invitation.servers.append(server)
    session.add(invitation)
    session.flush()
    for number in range(12):
        user = User(
            token=f"t{number}",
            username=f"guest{number:02}",
            email=f"guest{number:02}@example.com",
            code="PEOPLE01",
            server_id=server.id,
        )
        session.add(user)
        session.flush()
        session.execute(
            invitation_users.insert().values(
                invite_id=invitation.id, user_id=user.id, server_id=server.id
            )
        )
    session.commit()
    page = signed_in
    page.set_viewport_size(PHONE)
    _open(page, admin_url, "invites")
    row = page.locator("#invite_table [data-invite-people]")

    more = row.get_by_role("button", name="Show all 12 names")
    expect(more.get_by_text("+7")).to_be_visible()
    expect(row.get_by_role("link")).to_have_count(5)
    more.click()
    expect(more).to_have_attribute("aria-expanded", "true")
    expect(row.get_by_role("link")).to_have_count(12)
    # The page does not become wider than the phone.
    assert page.evaluate("document.documentElement.scrollWidth") <= PHONE["width"]
    more.click()
    expect(row.get_by_role("link")).to_have_count(5)
    more.click()

    row.get_by_role("link", name="guest11").click()
    expect(page.locator("#person-page h1")).to_have_text("guest11")
    assert page.evaluate("location.hash").startswith("#user/")
