"""A wizard step shows the server of the invitation, also before the join."""

import datetime

import pytest

from app.models import (
    Invitation,
    MediaServer,
    Settings,
    WizardBundle,
    WizardBundleStep,
    WizardStep,
)

STEP = "S[{{ server_name }}] U[{{ server_url }}] N[{{ settings.server_name }}]"


@pytest.fixture
def invite(session):
    """Three servers with steps, and a function that makes an invitation."""
    servers = {
        name: MediaServer(
            name=name, server_type=server_type, url=f"http://{name.lower()}.lan"
        )
        for name, server_type in [
            ("First", "jellyfin"),
            ("Second", "jellyfin"),
            ("Comics", "komga"),
        ]
    }
    session.add_all(servers.values())
    for server_type in ("jellyfin", "komga"):
        for category in ("pre_invite", "post_invite"):
            step = WizardStep(
                server_type=server_type, category=category, position=0, markdown=STEP
            )
            session.add(step)
    session.commit()

    def invite(code, *names, legacy=False, **fields):
        invitation = Invitation(code=code, used=False, unlimited=True, **fields)
        session.add(invitation)
        if legacy:
            invitation.server = servers[names[0]]
        else:
            invitation.servers.extend(servers[name] for name in names)
        session.commit()

    return invite


def _joined(client, code):
    with client.session_transaction() as guest:
        guest["wizard_access"] = code


def _assert_server(response, name):
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f"S[{name}] U[http://{name.lower()}.lan] N[{name}]" in html
    return html


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("code", ["GUEST001", "guest001"])
def test_a_step_before_and_after_the_join(client, invite, code, legacy):
    invite("GUEST001", "Second", legacy=legacy)

    html = _assert_server(client.get(f"/j/{code}", follow_redirects=True), "Second")
    assert "First" not in html

    _joined(client, code)
    _assert_server(client.get("/wizard/post-wizard"), "Second")


def test_the_steps_of_more_than_one_server(client, invite):
    invite("BOTH0001", "Second", "Comics")

    client.get("/j/BOTH0001")

    first = client.get("/wizard/pre-wizard", follow_redirects=True)
    _assert_server(first, "Second")
    _assert_server(client.get("/wizard/combo/pre_invite/1"), "Comics")


def test_a_bundle_step_has_no_server_type(client, session, invite):
    bundle = WizardBundle(name="Family")
    steps = [
        WizardStep(server_type="custom", category=category, position=0, markdown=STEP)
        for category in ("pre_invite", "post_invite")
    ]
    session.add_all([bundle, *steps])
    session.flush()
    session.add_all(
        WizardBundleStep(bundle_id=bundle.id, step_id=step.id, position=position)
        for position, step in enumerate(steps)
    )
    invite("BUNDLE01", "Second", wizard_bundle_id=bundle.id)

    _assert_server(client.get("/j/BUNDLE01", follow_redirects=True), "Second")
    _joined(client, "BUNDLE01")
    _assert_server(client.get("/wizard/bundle/0"), "Second")


def test_the_open_link_counts_before_the_join(client, invite):
    """A guest of one invitation opens the link of another person."""
    invite("ANNA0001", "First")
    invite("BENN0001", "Second")
    _joined(client, "ANNA0001")

    _assert_server(client.get("/j/BENN0001", follow_redirects=True), "Second")
    # The steps after the join are for the invitation that the guest used.
    _assert_server(client.get("/wizard/post-wizard"), "First")


def test_a_link_that_does_not_work_shows_no_server(client, session, invite):
    session.add(Settings(key="wizard_acl_enabled", value="false"))
    past = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
    invite("EXPIRED1", "Second", expires=past)

    client.get("/j/EXPIRED1")

    _assert_server(client.get("/wizard/jellyfin/0"), "First")


def test_the_preview_of_an_admin(admin_client, invite):
    invite("GUEST001", "Second")

    _assert_server(admin_client.get("/wizard/jellyfin/0"), "First")
