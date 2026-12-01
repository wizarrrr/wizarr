"""With "Protect Wizard Access" on, only server-side state opens the wizard.

An admin session, a finished signup, or a valid invitation code that the
invitation page stored in the session give access. A request header such as
Referer does not, because the client sets it.
"""

from unittest.mock import Mock, patch

import pytest

from app.models import (
    Invitation,
    MediaServer,
    WizardBundle,
    WizardBundleStep,
    WizardStep,
)

STEP_TEXT = "Private setup instructions"
JOIN_REFERER = "https://example.invalid/j/anything"


@pytest.fixture
def wizard(session):
    """A Jellyfin server, a wizard step, a bundle with that step, an invite."""
    server = MediaServer(
        name="Jellyfin", server_type="jellyfin", url="http://jellyfin.local"
    )
    step = WizardStep(
        server_type="jellyfin",
        category="post_invite",
        position=0,
        markdown=f"# Step\n\n{STEP_TEXT}",
    )
    bundle = WizardBundle(name="Bundle")
    invitation = Invitation(code="WIZARD01", used=False)
    invitation.servers.append(server)
    session.add_all([server, step, bundle, invitation])
    session.flush()
    session.add(WizardBundleStep(bundle_id=bundle.id, step_id=step.id, position=0))
    session.commit()
    return {
        "step": "/wizard/jellyfin/0",
        "bundle_preview": f"/wizard/bundle-preview/{bundle.id}/0",
    }


@pytest.mark.parametrize("target", ["step", "bundle_preview"])
def test_referer_does_not_open_protected_page(client, wizard, target):
    response = client.get(wizard[target], headers={"Referer": JOIN_REFERER})

    assert response.status_code == 302
    assert response.location == "/wizard/help"


def test_submitting_an_invalid_code_does_not_open_the_wizard(client, wizard):
    client.post("/invitation/process", data={"code": "NOPE1234"})

    response = client.get(wizard["step"])

    assert response.status_code == 302
    assert response.location == "/wizard/help"


def test_stored_code_of_a_used_invitation_does_not_open_the_wizard(
    client, session, wizard
):
    client.get("/j/WIZARD01")
    invitation = Invitation.query.filter_by(code="WIZARD01").one()
    invitation.used = True
    session.commit()

    response = client.get(wizard["step"])

    assert response.status_code == 302
    assert response.location == "/wizard/help"


def test_invitee_who_opened_the_invitation_sees_the_wizard(client, wizard):
    client.get("/j/WIZARD01")

    response = client.get(wizard["step"])

    assert response.status_code == 200
    assert STEP_TEXT.encode() in response.data


def test_invitee_sees_the_wizard_after_signup(client, wizard):
    media_client = Mock()
    media_client.join.return_value = (True, "")
    client.get("/j/WIZARD01")
    with patch(
        "app.services.invitation_flow.workflows.get_client_for_media_server",
        return_value=media_client,
    ):
        signup = client.post(
            "/invitation/process",
            data={
                "code": "WIZARD01",
                "username": "invitee",
                "email": "invitee@example.com",
                "password": "Invitee-Pass1",
                "confirm_password": "Invitee-Pass1",
            },
        )
    assert signup.status_code == 302

    response = client.get("/wizard/", follow_redirects=True)

    assert response.status_code == 200
    assert STEP_TEXT.encode() in response.data


@pytest.mark.parametrize("target", ["step", "bundle_preview"])
def test_admin_sees_the_previews(admin_client, wizard, target):
    response = admin_client.get(wizard[target])

    assert response.status_code == 200
    assert STEP_TEXT.encode() in response.data
