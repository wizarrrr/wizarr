"""``server_url`` in a wizard step is the address for guests.

A server can have an internal URL (for Wizarr) and an external URL (for the
users). A step shows the external URL when the server has one, for
``server_url``, ``settings.server_url`` and ``external_url``. The default
Komga step uses ``server_url``.
"""

import pytest

from app.models import (
    Invitation,
    MediaServer,
    Settings,
    WizardBundle,
    WizardBundleStep,
    WizardStep,
)

INTERNAL = "http://komga.lan:25600"
EXTERNAL = "https://comics.example.org"
MARKDOWN = (
    "# Address\n\n"
    "A[{{ server_url }}] B[{{ settings.server_url }}] C[{{ external_url }}]"
)
# The default step: wizard_steps/komga/02_access.md.
KOMGA_LINE = "{{ _('Read instantly in your browser at') }} {{ server_url }}"


@pytest.fixture(params=["both addresses", "internal address only"])
def wizard(request, session):
    """A Komga server, its steps, a bundle and two invitations."""
    has_external = request.param == "both addresses"
    server = MediaServer(
        name="Komga",
        server_type="komga",
        url=INTERNAL,
        external_url=EXTERNAL if has_external else None,
    )
    steps = [
        WizardStep(
            server_type="komga", category=category, position=0, markdown=MARKDOWN
        )
        for category in ("pre_invite", "post_invite")
    ]
    komga_step = WizardStep(
        server_type="komga", category="post_invite", position=1, markdown=KOMGA_LINE
    )
    bundle_step = WizardStep(
        server_type="custom", category="post_invite", position=0, markdown=MARKDOWN
    )
    bundle = WizardBundle(name="Guide", is_public=True)
    plain = Invitation(code="PLAIN001", used=False)
    plain.servers.append(server)
    bundled = Invitation(code="BUNDLE01", used=False)
    bundled.servers.append(server)
    session.add_all([server, *steps, komga_step, bundle_step, bundle, plain, bundled])
    session.add(Settings(key="wizard_acl_enabled", value="false"))
    session.flush()
    session.add(
        WizardBundleStep(bundle_id=bundle.id, step_id=bundle_step.id, position=0)
    )
    bundled.wizard_bundle_id = bundle.id
    session.commit()
    return {"bundle": bundle.id, "address": EXTERNAL if has_external else INTERNAL}


def _assert_address(response, wizard) -> None:
    html = response.get_data(as_text=True)
    address = wizard["address"]
    assert response.status_code == 200
    assert f"A[{address}] B[{address}] C[{address}]" in html
    if address == EXTERNAL:
        assert "komga.lan" not in html


def test_server_type_guide_of_a_visitor(client, wizard):
    _assert_address(client.get("/wizard/komga/0"), wizard)
    _assert_address(client.get("/wizard/komga/1"), wizard)


def test_default_komga_step(client, wizard):
    html = client.get("/wizard/komga/2").get_data(as_text=True)

    assert f"Read instantly in your browser at {wizard['address']}" in html
    if wizard["address"] == EXTERNAL:
        assert "komga.lan" not in html


def test_admin_preview_of_a_server_type(admin_client, wizard):
    _assert_address(admin_client.get("/wizard/komga/0"), wizard)


def test_invitee_before_the_invitation(client, wizard):
    client.get("/j/PLAIN001")

    _assert_address(client.get("/wizard/pre-wizard/0"), wizard)


def test_invitee_after_the_invitation(client, wizard):
    with client.session_transaction() as sess:
        sess["wizard_access"] = "PLAIN001"

    _assert_address(client.get("/wizard/post-wizard/0"), wizard)


def test_invitee_in_the_combined_wizard(client, session, wizard):
    """An invitation for two servers shows the steps of each server."""
    other = MediaServer(name="Second", server_type="jellyfin", url="http://jf.lan")
    session.add(other)
    invitation = Invitation.query.filter_by(code="PLAIN001").one()
    invitation.servers.append(other)
    session.commit()
    with client.session_transaction() as sess:
        sess["wizard_access"] = "PLAIN001"
        sess["wizard_server_order"] = ["komga", "jellyfin"]

    _assert_address(client.get("/wizard/combo/post_invite/0"), wizard)


def test_invitee_with_a_bundle(client, wizard):
    with client.session_transaction() as sess:
        sess["wizard_access"] = "BUNDLE01"
        sess["wizard_bundle_id"] = wizard["bundle"]

    _assert_address(client.get("/wizard/bundle/0"), wizard)


def test_public_guide_of_a_bundle(client, wizard):
    _assert_address(client.get(f"/wizard/guide/{wizard['bundle']}/0"), wizard)


def test_admin_preview_of_a_bundle(admin_client, wizard):
    _assert_address(
        admin_client.get(f"/wizard/bundle-preview/{wizard['bundle']}/0"), wizard
    )
