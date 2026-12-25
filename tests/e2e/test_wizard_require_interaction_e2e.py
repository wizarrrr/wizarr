"""End-to-end tests for wizard steps that require interaction.

On such a step, the Next button stays blocked until the user clicks a link in
the step. After that click, the Next button must open the next step. This must
work when the step opens with a full page load and when htmx swaps it in.
A step without a link and without a button has nothing to click, so its Next
button is open.
"""

import contextlib
import multiprocessing
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

# The live_server fixture cannot pickle its server function with "spawn".
with contextlib.suppress(RuntimeError):
    multiprocessing.set_start_method("fork", force=True)

from app.extensions import db
from app.models import MediaServer, Settings, WizardStep

HTMX_ASSET = Path(__file__).resolve().parents[2] / "app/static/js/vendor/htmx.min.js"

# Without the vendor assets, the browser does not load htmx and no step loads.
pytestmark = pytest.mark.skipif(
    not HTMX_ASSET.exists(),
    reason="htmx is not built. Run 'npm ci && npm run build' in app/static.",
)

# No seeded or bundled steps use this server type.
SERVER_TYPE = "gatetest"
TWO_GATES = "gatetwo"
NO_LINK = "gatenolink"
NEXT_BUTTON = "#wizard-next-btn-desktop"
STEP_LINK = "#wizard-content .prose a"


def _install_steps(live_server, server_type, steps):
    """Add the steps of *server_type*, then remove them after the test.

    The live_server fixture has session scope. It can use the app of another
    e2e module, so this writes to the database of that app.
    """
    with live_server.app.app_context():
        acl = Settings.query.filter_by(key="wizard_acl_enabled").one_or_none()
        acl_created = acl is None
        if acl is None:
            acl = Settings(key="wizard_acl_enabled")
            db.session.add(acl)
        old_acl_value = acl.value
        acl.value = "false"
        # The public wizard shows the guides of the server types that have a
        # server (public_wizard_guides).
        db.session.add(
            MediaServer(
                name="Gate test", server_type=server_type, url="http://gate.lan"
            )
        )
        for position, (markdown, require_interaction) in enumerate(steps):
            db.session.add(
                WizardStep(
                    server_type=server_type,
                    category="post_invite",
                    position=position,
                    markdown=markdown,
                    require_interaction=require_interaction,
                )
            )
        db.session.commit()

    yield

    with live_server.app.app_context():
        WizardStep.query.filter_by(server_type=server_type).delete()
        MediaServer.query.filter_by(server_type=server_type).delete()
        acl = Settings.query.filter_by(key="wizard_acl_enabled").one()
        if acl_created:
            db.session.delete(acl)
        else:
            acl.value = old_acl_value
        db.session.commit()


@pytest.fixture
def gated_wizard(live_server):
    """Three steps. Only the middle step requires interaction."""
    yield from _install_steps(
        live_server,
        SERVER_TYPE,
        [
            ("# First step", False),
            ("# Gated step\n\n[Open the guide](#guide)", True),
            ("# Last step", False),
        ],
    )


@pytest.fixture
def two_gated_wizard(live_server):
    """Four steps. The two middle steps require interaction."""
    yield from _install_steps(
        live_server,
        TWO_GATES,
        [
            ("# First step", False),
            ("# Gate one\n\n[Open the guide](#guide)", True),
            ("# Gate two\n\n[Open the guide](#guide)", True),
            ("# Last step", False),
        ],
    )


@pytest.fixture
def no_link_wizard(live_server):
    """Three steps. The middle step requires interaction but has no link.

    The anchor is not a link: nobody can click it.
    """
    yield from _install_steps(
        live_server,
        NO_LINK,
        [
            ("# First step", False),
            ('# Read this\n\n<a id="rules"></a>Be nice.', True),
            ("# Last step", False),
        ],
    )


def _requests_for_last_step(
    page: Page, server_type: str = SERVER_TYPE, index: int = 2
) -> list[str]:
    """Record the URL of each request that loads the last step."""
    urls: list[str] = []

    def record(request):
        if f"/wizard/{server_type}/{index}" in request.url:
            urls.append(request.url)

    page.on("request", record)
    return urls


def test_next_opens_next_step_after_interaction_on_full_page_load(
    page: Page, gated_wizard, live_server
):
    page.goto(f"{live_server.url()}/wizard/{SERVER_TYPE}/1")
    expect(page.locator("#wizard-content")).to_contain_text("Gated step")
    last_step_requests = _requests_for_last_step(page)

    # Before the interaction, the Next button must not open the next step.
    # Playwright does not click a link with aria-disabled="true"; force sends
    # the click anyway, and the page must block it.
    page.click(NEXT_BUTTON, force=True)
    page.wait_for_load_state("networkidle")
    assert last_step_requests == []
    expect(page.locator("#wizard-content")).to_contain_text("Gated step")

    page.click(STEP_LINK)
    page.click(NEXT_BUTTON)

    expect(page.locator("#wizard-content")).to_contain_text("Last step")
    assert len(last_step_requests) == 1


def test_next_opens_next_step_after_interaction_on_htmx_swap(
    page: Page, gated_wizard, live_server
):
    page.goto(f"{live_server.url()}/wizard/{SERVER_TYPE}/0")
    expect(page.locator("#wizard-content")).to_contain_text("First step")

    page.click(NEXT_BUTTON)
    expect(page.locator("#wizard-content")).to_contain_text("Gated step")
    last_step_requests = _requests_for_last_step(page)

    page.click(STEP_LINK)
    page.click(NEXT_BUTTON)

    expect(page.locator("#wizard-content")).to_contain_text("Last step")
    assert len(last_step_requests) == 1


def test_second_gated_step_blocks_next_until_its_own_interaction(
    page: Page, two_gated_wizard, live_server
):
    # The Next buttons stay on the page from step to step. The gating of the
    # first step must not leave the button of the second step open.
    page.goto(f"{live_server.url()}/wizard/{TWO_GATES}/1")
    expect(page.locator("#wizard-content")).to_contain_text("Gate one")
    page.click(STEP_LINK)
    page.click(NEXT_BUTTON)
    expect(page.locator("#wizard-content")).to_contain_text("Gate two")
    last_step_requests = _requests_for_last_step(page, TWO_GATES, 3)

    page.click(NEXT_BUTTON, force=True)
    page.wait_for_load_state("networkidle")
    assert last_step_requests == []
    expect(page.locator("#wizard-content")).to_contain_text("Gate two")

    page.click(STEP_LINK)
    page.click(NEXT_BUTTON)

    expect(page.locator("#wizard-content")).to_contain_text("Last step")
    assert len(last_step_requests) == 1


@pytest.mark.parametrize("full_page_load", [True, False])
def test_step_without_a_link_does_not_block_next(
    page: Page, no_link_wizard, live_server, full_page_load
):
    page.goto(f"{live_server.url()}/wizard/{NO_LINK}/{1 if full_page_load else 0}")
    if not full_page_load:
        page.click(NEXT_BUTTON)
    expect(page.locator("#wizard-content")).to_contain_text("Read this")

    next_button = page.locator(NEXT_BUTTON)
    expect(next_button).not_to_have_attribute("aria-disabled", "true")
    # "Click the link in this step to be able to continue": there is no link.
    expect(next_button).not_to_have_attribute("title", re.compile("."))
    next_button.click()

    expect(page.locator("#wizard-content")).to_contain_text("Last step")
