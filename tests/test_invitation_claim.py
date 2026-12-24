"""A limited invitation makes accounts for one redemption only.

A second redemption that starts while the first one still makes accounts on
the media servers must not make accounts too. The race tests run the second
redemption in another thread (as gunicorn does) while the first one waits in
the media server's join().
"""

import datetime
import threading
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.extensions import db
from app.models import Invitation, MediaServer, User, invitation_servers
from app.services.invitation_manager import InvitationManager
from app.services.invites import (
    claim_invitation,
    is_invite_valid,
    mark_server_used,
    release_invitation,
    unused_servers,
)

PASSWORD = "Invitee-Password1"


def _invitation(session, code, server_types=("jellyfin",), unlimited=False):
    invitation = Invitation(code=code, used=False, unlimited=unlimited)
    for index, server_type in enumerate(server_types):
        server = MediaServer(
            name=f"{server_type} {index}",
            server_type=server_type,
            url=f"http://{server_type}{index}.local",
        )
        session.add(server)
        invitation.servers.append(server)
    session.add(invitation)
    session.commit()
    return invitation


def _form(code: str, username: str) -> dict:
    return {
        "code": code,
        "username": username,
        "email": f"{username}@example.com",
        "password": PASSWORD,
        "confirm_password": PASSWORD,
    }


class FakeMediaServers:
    """Stands in for the media server clients.

    join() checks the code as the real clients do, then adds the local user
    row. ``during_first_join`` runs one time, inside the first join().
    """

    def __init__(self, during_first_join=None, fail=False):
        self.joins: list[tuple[int, str]] = []
        self.during_first_join = during_first_join
        self.fail = fail

    def client_for(self, server):
        fake = self

        class Client:
            def join(self, username, password, confirm, email, code):
                ok, message = is_invite_valid(code)
                if not ok:
                    return False, message
                hook, fake.during_first_join = fake.during_first_join, None
                if hook:
                    hook()
                if fake.fail:
                    return False, "Media server error"
                fake.joins.append((server.id, username))
                db.session.add(
                    User(
                        username=username,
                        email=email,
                        token=f"{username}-{server.id}",
                        code=code,
                        server_id=server.id,
                    )
                )
                db.session.commit()
                return True, ""

        return Client()

    def patch(self):
        return patch(
            "app.services.invitation_flow.workflows.get_client_for_media_server",
            side_effect=self.client_for,
        )


def _redeem_in_other_thread(app, code: str, username: str, responses: list):
    """Run a full redemption in another thread and wait for it to end."""

    def run():
        responses.append(
            app.test_client().post("/invitation/process", data=_form(code, username))
        )

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(timeout=60)
    assert not thread.is_alive()


def _pair_rows(invitation_id: int):
    return db.session.execute(
        select(invitation_servers).where(
            invitation_servers.c.invite_id == invitation_id
        )
    ).all()


@pytest.mark.parametrize(
    "server_types",
    [("jellyfin",), ("jellyfin", "emby")],
    ids=["one-server", "two-servers"],
)
def test_concurrent_redemption_of_limited_invite_makes_one_account(
    app, client, session, server_types
):
    invitation = _invitation(session, "RACE0001", server_types)
    second: list = []
    servers = FakeMediaServers(
        during_first_join=lambda: _redeem_in_other_thread(
            app, "RACE0001", "bob", second
        )
    )

    with servers.patch():
        first = client.post("/invitation/process", data=_form("RACE0001", "alice"))

    assert first.status_code == 302
    assert second[0].status_code == 200
    assert b"This invitation is being used right now" in second[0].data
    assert {username for _server, username in servers.joins} == {"alice"}
    assert len(servers.joins) == len(server_types)
    assert {user.username for user in User.query.all()} == {"alice"}
    assert db.session.get(Invitation, invitation.id).used is True


def test_concurrent_redemption_of_unlimited_invite_makes_both_accounts(
    app, client, session
):
    _invitation(session, "OPEN0001", unlimited=True)
    second: list = []
    servers = FakeMediaServers(
        during_first_join=lambda: _redeem_in_other_thread(
            app, "OPEN0001", "bob", second
        )
    )

    with servers.patch():
        first = client.post("/invitation/process", data=_form("OPEN0001", "alice"))

    assert first.status_code == 302
    assert second[0].status_code == 302
    assert sorted(username for _server, username in servers.joins) == ["alice", "bob"]


def test_failed_redemption_releases_the_claim(client, session):
    invitation = _invitation(session, "RETRY001")

    with FakeMediaServers(fail=True).patch():
        failed = client.post("/invitation/process", data=_form("RETRY001", "alice"))
    assert failed.status_code == 200
    assert b"Media server error" in failed.data
    assert [(row.used, row.used_at) for row in _pair_rows(invitation.id)] == [
        (False, None)
    ]

    servers = FakeMediaServers()
    with servers.patch():
        retry = client.post("/invitation/process", data=_form("RETRY001", "alice"))

    assert retry.status_code == 302
    assert servers.joins
    assert db.session.get(Invitation, invitation.id).used is True


def test_multi_server_invite_makes_accounts_on_all_servers(client, session):
    invitation = _invitation(session, "MULTI001", ("jellyfin", "emby"))
    servers = FakeMediaServers()

    with servers.patch():
        response = client.post("/invitation/process", data=_form("MULTI001", "alice"))

    assert response.status_code == 302
    assert len(servers.joins) == 2
    assert all(row.used for row in _pair_rows(invitation.id))
    assert db.session.get(Invitation, invitation.id).used is True


def test_claim_is_exclusive_until_released(session):
    invitation = _invitation(session, "CLAIM001", ("jellyfin", "emby"))
    server_ids = [server.id for server in invitation.servers]

    claim = claim_invitation(invitation, server_ids)
    assert claim is not None
    assert claim_invitation(invitation, server_ids) is None

    release_invitation(invitation, server_ids, claim)

    assert claim_invitation(invitation, server_ids) is not None


def test_claim_does_not_stop_the_winner_from_joining(session):
    invitation = _invitation(session, "CLAIM002")

    assert claim_invitation(invitation, [invitation.servers[0].id]) is not None

    assert is_invite_valid("CLAIM002") == (True, "okay")


def test_claim_of_a_crashed_redemption_expires(session):
    invitation = _invitation(session, "CLAIM003")
    server_id = invitation.servers[0].id
    assert claim_invitation(invitation, [server_id]) is not None
    long_ago = datetime.datetime.now(datetime.UTC).replace(
        tzinfo=None
    ) - datetime.timedelta(hours=1)
    db.session.execute(invitation_servers.update().values(used_at=long_ago))
    db.session.commit()

    assert claim_invitation(invitation, [server_id]) is not None


def test_unlimited_invite_is_never_claimed(session):
    invitation = _invitation(session, "CLAIM004", unlimited=True)
    server_ids = [invitation.servers[0].id]

    assert claim_invitation(invitation, server_ids) is not None
    assert claim_invitation(invitation, server_ids) is not None
    assert [row.used_at for row in _pair_rows(invitation.id)] == [None]


def test_claim_of_invite_without_server_rows_records_the_server(session):
    server = MediaServer(name="Old", server_type="jellyfin", url="http://old.local")
    invitation = Invitation(code="LEGACY01", used=False)
    session.add_all([server, invitation])
    session.commit()

    assert claim_invitation(invitation, [server.id]) is not None
    assert claim_invitation(invitation, [server.id]) is None

    mark_server_used(invitation, server.id)

    assert db.session.get(Invitation, invitation.id).used is True


def test_media_join_route_refuses_a_claimed_invitation(session):
    invitation = _invitation(session, "CLAIM005")
    assert claim_invitation(invitation, [invitation.servers[0].id]) is not None
    servers = FakeMediaServers()

    with patch(
        "app.services.invitation_manager.get_client_for_media_server",
        side_effect=servers.client_for,
    ):
        success, _code, errors = InvitationManager.process_invitation(
            "CLAIM005", "alice", PASSWORD, PASSWORD, "alice@example.com"
        )

    assert success is False
    assert errors == ["This invitation is being used right now. Try again later."]
    assert servers.joins == []


class PartlyDownServers:
    """Media server clients where the servers in ``down`` always fail."""

    def __init__(self, down):
        self.down = set(down)
        self.joins: list[tuple[str, str]] = []

    def client_for(self, server):
        fake = self

        class Client:
            def join(self, username, password, confirm, email, code):
                ok, message = is_invite_valid(code)
                if not ok:
                    return False, message
                if server.server_type in fake.down:
                    return False, "Media server error"
                fake.joins.append((server.server_type, username))
                db.session.add(
                    User(
                        username=username,
                        email=email,
                        token=f"{username}-{server.id}",
                        code=code,
                        server_id=server.id,
                    )
                )
                db.session.commit()
                return True, ""

        return Client()


def test_used_server_of_a_limited_invite_gets_no_second_account(app, session):
    _invitation(session, "PARTLY01", ("jellyfin", "emby"))
    servers = PartlyDownServers(down={"emby"})

    with patch(
        "app.services.invitation_flow.workflows.get_client_for_media_server",
        side_effect=servers.client_for,
    ):
        for username in ("alice", "bob", "carol"):
            app.test_client().post(
                "/invitation/process", data=_form("PARTLY01", username)
            )

    assert [name for server, name in servers.joins if server == "jellyfin"] == ["alice"]


def test_media_join_route_skips_a_used_server(session):
    _invitation(session, "PARTLY02", ("jellyfin", "emby"))
    servers = PartlyDownServers(down={"emby"})

    with patch(
        "app.services.invitation_manager.get_client_for_media_server",
        side_effect=servers.client_for,
    ):
        for username in ("alice", "bob"):
            InvitationManager.process_invitation(
                "PARTLY02", username, PASSWORD, PASSWORD, f"{username}@example.com"
            )

    assert [name for server, name in servers.joins if server == "jellyfin"] == ["alice"]


def test_unused_servers_of_a_limited_invite(session):
    invitation = _invitation(session, "PARTLY03", ("jellyfin", "emby"))
    jellyfin, emby = invitation.servers
    mark_server_used(invitation, jellyfin.id)

    assert unused_servers(invitation, [jellyfin, emby]) == [emby]
    invitation.unlimited = True
    assert unused_servers(invitation, [jellyfin, emby]) == [jellyfin, emby]


def test_release_after_the_timeout_keeps_the_claim_of_the_next_redemption(session):
    invitation = _invitation(session, "STALE001")
    server_ids = [server.id for server in invitation.servers]
    first = claim_invitation(invitation, server_ids)
    assert first is not None
    long_ago = datetime.datetime.now(datetime.UTC).replace(
        tzinfo=None
    ) - datetime.timedelta(minutes=11)
    db.session.execute(invitation_servers.update().values(used_at=long_ago))
    db.session.commit()
    second = claim_invitation(invitation, server_ids)  # takes the old claim
    assert second is not None

    release_invitation(invitation, server_ids, first)  # the first one ends late

    assert claim_invitation(invitation, server_ids) is None
    release_invitation(invitation, server_ids, second)
    assert claim_invitation(invitation, server_ids) is not None
