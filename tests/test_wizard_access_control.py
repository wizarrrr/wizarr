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
    Settings,
    WizardBundle,
    WizardBundleStep,
    WizardStep,
)

STEP_TEXT = "Private setup instructions"
PRE_TEXT = "Read this before you join"
OWN_BUNDLE_TEXT = "Steps of the bundle of this invitation"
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


def test_invitee_who_opened_the_invitation_sees_the_wizard(client, session, wizard):
    session.add(
        WizardStep(
            server_type="jellyfin",
            category="pre_invite",
            position=0,
            markdown=f"# Before\n\n{PRE_TEXT}",
        )
    )
    session.commit()
    client.get("/j/WIZARD01")

    response = client.get("/wizard/", follow_redirects=True)

    assert response.status_code == 200
    assert PRE_TEXT.encode() in response.data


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
                "password": "Invitee-Password1",
                "confirm_password": "Invitee-Password1",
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


# ── The previews are for admins ─────────────────────────────────────────────


def _refused_to_login(response) -> bool:
    return response.status_code == 302 and "/login" in response.location


@pytest.mark.parametrize("target", ["step", "bundle_preview"])
def test_invitee_cannot_open_the_previews(client, wizard, target):
    """The previews show each server type and each bundle, by id."""
    client.get("/j/WIZARD01")

    response = client.get(wizard[target])

    assert _refused_to_login(response)


@pytest.mark.parametrize("target", ["step", "bundle_preview"])
def test_invitee_after_signup_cannot_open_the_previews(client, wizard, target):
    with client.session_transaction() as sess:
        sess["wizard_access"] = "WIZARD01"

    response = client.get(wizard[target])

    assert _refused_to_login(response)


def test_invitee_with_a_bundle_sees_only_that_bundle(client, session, wizard):
    own_step = WizardStep(
        server_type="jellyfin",
        category="pre_invite",
        position=0,
        markdown=f"# Own\n\n{OWN_BUNDLE_TEXT}",
    )
    own_bundle = WizardBundle(name="Own bundle")
    session.add_all([own_step, own_bundle])
    session.flush()
    session.add(
        WizardBundleStep(bundle_id=own_bundle.id, step_id=own_step.id, position=0)
    )
    Invitation.query.filter_by(code="WIZARD01").one().wizard_bundle_id = own_bundle.id
    session.commit()
    client.get("/j/WIZARD01")

    own = client.get("/wizard/", follow_redirects=True)
    other = client.get(wizard["bundle_preview"])

    assert own.status_code == 200
    assert OWN_BUNDLE_TEXT.encode() in own.data
    assert STEP_TEXT.encode() not in own.data
    assert _refused_to_login(other)


def test_public_wizard_keeps_its_guides_but_not_the_bundle_preview(
    client, session, wizard
):
    """With "Protect Wizard Access" off, the server steps are public guides."""
    session.add(Settings(key="wizard_acl_enabled", value="false"))
    session.commit()

    guide = client.get(wizard["step"])
    bundle = client.get(wizard["bundle_preview"])

    assert guide.status_code == 200
    assert STEP_TEXT.encode() in guide.data
    assert _refused_to_login(bundle)


@pytest.mark.parametrize("server_type", ["custom", "plex", "JELLYFIN"])
def test_public_wizard_opens_only_the_guides_of_the_help_page(
    client, session, wizard, server_type
):
    """Bundle steps have the type "custom". There is no Plex server."""
    bundle_step = WizardStep(
        server_type=server_type.lower(),
        category="post_invite",
        position=5,
        markdown="# Bundle\n\nBundle-only step",
    )
    session.add_all([bundle_step, Settings(key="wizard_acl_enabled", value="false")])
    session.commit()

    response = client.get(f"/wizard/{server_type}/0")

    assert response.status_code == 404
    assert b"Bundle-only step" not in response.data
    assert client.get(wizard["step"]).status_code == 200  # the Jellyfin guide


def test_admin_opens_the_preview_of_each_server_type(admin_client, session, wizard):
    session.add(
        WizardStep(
            server_type="custom",
            category="post_invite",
            position=0,
            markdown="# Bundle\n\nBundle-only step",
        )
    )
    session.commit()

    response = admin_client.get("/wizard/custom/0")

    assert response.status_code == 200
    assert b"Bundle-only step" in response.data
