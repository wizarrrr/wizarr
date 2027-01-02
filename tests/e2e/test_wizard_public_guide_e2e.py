"""End-to-end test of a bundle that is a public guide (#1579).

A visitor who is not signed in opens the old link of the bundle, comes to
/wizard/guide and goes through the steps with Next and Previous. The step
that requires interaction blocks Next until the visitor clicks its link.
The requests for the steps stay on /wizard/guide.
"""

import contextlib
import multiprocessing
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

# The live_server fixture cannot pickle its server function with "spawn".
with contextlib.suppress(RuntimeError):
    multiprocessing.set_start_method("fork", force=True)

from app.extensions import db
from app.models import Settings, WizardBundle, WizardBundleStep, WizardStep

HTMX_ASSET = Path(__file__).resolve().parents[2] / "app/static/js/vendor/htmx.min.js"

# Without the vendor assets, the browser does not load htmx and no step loads.
pytestmark = pytest.mark.skipif(
    not HTMX_ASSET.exists(),
    reason="htmx is not built. Run 'npm ci && npm run build' in app/static.",
)

STEPS = [
    ("# Welcome to the music guide", False),
    ("# Get the app\n\n[Open the app page](#app)", True),
    ("# Enjoy the music", False),
]
# Larger screens have the buttons in the card, phones in the bottom bar.
SCREENS = {
    "desktop": (
        {"width": 1440, "height": 900},
        "#wizard-next-btn-desktop",
        "#wizard-prev-btn-desktop",
    ),
    "phone": ({"width": 390, "height": 844}, "#wizard-next-btn", "#wizard-prev-btn"),
}


@pytest.fixture
def public_guide(live_server):
    """A public bundle with three steps and a private bundle, in a public wizard.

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
        public = WizardBundle(name="Music guide e2e", is_public=True)
        private = WizardBundle(name="Private e2e")
        db.session.add_all([public, private])
        db.session.flush()
        step_ids = []
        for position, (markdown, require_interaction) in enumerate(STEPS):
            step = WizardStep(
                server_type="custom",
                category="post_invite",
                position=7100 + position,
                markdown=markdown,
                require_interaction=require_interaction,
            )
            db.session.add(step)
            db.session.flush()
            step_ids.append(step.id)
            db.session.add(
                WizardBundleStep(
                    bundle_id=public.id, step_id=step.id, position=position
                )
            )
        db.session.add(
            WizardBundleStep(bundle_id=private.id, step_id=step_ids[0], position=0)
        )
        db.session.commit()
        ids = {"public": public.id, "private": private.id}

    yield ids

    with live_server.app.app_context():
        for bundle_id in ids.values():
            db.session.delete(db.session.get(WizardBundle, bundle_id))
        WizardStep.query.filter(WizardStep.id.in_(step_ids)).delete()
        acl = Settings.query.filter_by(key="wizard_acl_enabled").one()
        if acl_created:
            db.session.delete(acl)
        else:
            acl.value = old_acl_value
        db.session.commit()


@pytest.mark.parametrize("screen", SCREENS)
def test_visitor_walks_a_public_guide(page: Page, public_guide, live_server, screen):
    viewport, next_button, prev_button = SCREENS[screen]
    page.set_viewport_size(viewport)
    base = live_server.url()
    guide = f"/wizard/guide/{public_guide['public']}"
    step_requests: list[str] = []
    page.on(
        "request",
        lambda request: (
            step_requests.append(request.url.removeprefix(base).split("?")[0])
            if "/wizard/" in request.url
            else None
        ),
    )

    # The link that the admin shared before v2026.12.1.
    page.goto(f"{base}/wizard/bundle-preview/{public_guide['public']}/0")

    expect(page).to_have_url(f"{base}{guide}/0")
    content = page.locator("#wizard-content")
    expect(content).to_contain_text("Welcome to the music guide")
    expect(content).to_contain_text("Step 1 of 3")
    expect(page.locator(prev_button)).to_be_hidden()

    page.click(next_button)
    expect(content).to_contain_text("Get the app")
    expect(content).to_contain_text("Step 2 of 3")

    # Next stays blocked until the visitor clicks the link of the step.
    page.click(next_button, force=True)
    page.wait_for_load_state("networkidle")
    expect(content).to_contain_text("Get the app")
    assert f"{guide}/2" not in step_requests

    page.click("#wizard-content .prose a")
    page.click(next_button)
    expect(content).to_contain_text("Enjoy the music")
    expect(content).to_contain_text("Step 3 of 3")
    # The guide has no "Finish": the last step has no Next.
    expect(page.locator(next_button)).to_be_hidden()

    page.click(prev_button)
    expect(content).to_contain_text("Get the app")
    page.click(prev_button)
    expect(content).to_contain_text("Welcome to the music guide")
    expect(page.locator(prev_button)).to_be_hidden()

    assert step_requests == [
        f"/wizard/bundle-preview/{public_guide['public']}/0",
        f"{guide}/0",
        f"{guide}/1",
        f"{guide}/2",
        f"{guide}/1",
        f"{guide}/0",
    ]

    # The private bundle with the same first step stays closed.
    closed = page.goto(f"{base}/wizard/guide/{public_guide['private']}/0")
    assert closed is not None
    assert closed.status == 404
    expect(page.locator("body")).not_to_contain_text("Welcome to the music guide")
