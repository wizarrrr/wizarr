"""The pages of a Plex + Jellyfin invite, from the invite page to the done page.

The e2e harness cannot sign in to Plex, so this test uses the Flask client
with the fake Plex sign-in of test_invite_password_step.py.
"""

import pytest

from app.models import MediaServer
from tests.test_invite_password_step import (  # noqa: F401 - fixtures
    PASSWORD,
    _mixed_invite,
    _plex_step,
    fake_plex,
    media_client,
)


@pytest.mark.usefixtures("fake_plex")
def test_mixed_invite_pages_lead_to_the_done_page(
    client,
    session,
    media_client,  # noqa: F811 - the imported fixture
):
    invitation = _mixed_invite(session, "MIXUI1", unlimited=True)
    jellyfin = next(s for s in invitation.servers if s.server_type == "jellyfin")
    jellyfin.external_url = "https://watch.example.com"
    session.commit()

    # The invite page: one card with both servers and the Plex button.
    page = client.get("/j/MIXUI1").get_data(as_text=True)
    assert "You've been invited!" in page
    assert 'id="plex-join-form"' in page
    assert "js/pages/plex-join.js" in page
    assert 'id="accept-invite-btn"' not in page
    for server in invitation.servers:
        assert server.name in page

    # After the Plex sign-in: "Complete your access" with the Plex row done
    # and the password form for the other server.
    _plex_step(client, "MIXUI1")
    page = client.get("/j/MIXUI1/password").get_data(as_text=True)
    assert "Complete your access" in page
    assert "This invitation gives you 2 servers." in page
    assert "Signed in with Plex as alice" in page
    assert 'name="password"' in page
    assert 'name="confirm"' in page
    assert 'name="csrf_token"' in page

    response = client.post("/j/MIXUI1/password", data=PASSWORD)
    assert response.status_code == 302
    assert response.headers["Location"] == "/wizard/"
    assert media_client.created == ["alice"]

    # The wizard shows the steps of both servers in the Cinema frame.
    response = client.get("/wizard/", follow_redirects=True)
    assert response.request.path == "/wizard/combo/post_invite"
    page = response.get_data(as_text=True)
    assert 'id="wizard-content"' in page
    assert "Step 1 of" in page
    assert 'id="wizard-next-btn-desktop"' in page

    # The done page has a tile for each server. Only the server with an
    # external URL gets "Open"; no internal URL shows.
    page = client.get("/wizard/complete").get_data(as_text=True)
    assert "You're all set" in page
    assert 'href="https://watch.example.com"' in page
    assert "Open Jellyfin" in page
    assert "Open Plex" not in page
    for server in MediaServer.query.all():
        assert server.name in page
        assert server.url not in page
