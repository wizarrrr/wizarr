"""The status badge of each invitation card on /invite/table.

A used single-use invitation showed "Active", because the badge knew only
Expired, Unlimited and Active.
"""

import datetime
import re

import pytest

from app.models import Invitation, MediaServer, invitation_servers

NOW = datetime.datetime.now(datetime.UTC)


def _server(session, name):
    server = MediaServer(
        name=name, server_type="jellyfin", url="http://jf", api_key="k"
    )
    session.add(server)
    session.commit()
    return server


def _mark_used(session, invitation, server):
    session.execute(
        invitation_servers.update()
        .where(
            invitation_servers.c.invite_id == invitation.id,
            invitation_servers.c.server_id == server.id,
        )
        .values(used=True, used_at=NOW)
    )
    session.commit()


def _badges(client):
    response = client.post("/invite/table")
    assert response.status_code == 200
    return re.findall(r'data-invite-status="(\w+)"', response.get_data(as_text=True))


@pytest.mark.parametrize(
    ("fields", "used_servers", "status"),
    [
        pytest.param({}, 0, "active", id="not-used"),
        pytest.param({"used": True}, 1, "used", id="single-use-used"),
        pytest.param({"used": False}, 1, "active", id="one-of-two-servers-used"),
        pytest.param({"used": False}, 2, "used", id="each-server-used"),
        pytest.param({"unlimited": True}, 0, "unlimited", id="unlimited"),
        pytest.param({"unlimited": True, "used": True}, 1, "unlimited", id="unl-used"),
        pytest.param(
            {"expires": NOW - datetime.timedelta(days=1)}, 0, "expired", id="expired"
        ),
        pytest.param(
            {"expires": NOW - datetime.timedelta(days=1), "used": True},
            1,
            "expired",
            id="expired-and-used",
        ),
    ],
)
def test_badge_shows_the_invitation_status(
    admin_client, session, fields, used_servers, status
):
    servers = [_server(session, "One"), _server(session, "Two")]
    invitation = Invitation(code="STATUS01", **{"unlimited": False, **fields})
    invitation.servers.extend(servers)
    session.add(invitation)
    session.commit()
    for server in servers[:used_servers]:
        _mark_used(session, invitation, server)

    assert _badges(admin_client) == [status]


def test_used_invitation_without_server_rows_shows_used(admin_client, session):
    # Old invitations keep their server in Invitation.server_id only.
    server = _server(session, "Legacy")
    session.add(Invitation(code="LEGACY01", used=True, server_id=server.id))
    session.commit()

    assert _badges(admin_client) == ["used"]
