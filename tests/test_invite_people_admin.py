"""What an admin sees of an invitation for a number of people (#487)."""

import datetime
import re

import pytest

from app.models import (
    Invitation,
    MediaServer,
    User,
    invitation_places,
    invitation_servers,
    invitation_users,
)

NOW = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
HTMX = {"HX-Request": "true"}


def _servers(session, count=2):
    servers = [
        MediaServer(
            name=f"Server {n}",
            server_type="jellyfin",
            url=f"http://jellyfin{n}.local",
            api_key="key",
            verified=True,
        )
        for n in range(count)
    ]
    session.add_all(servers)
    session.commit()
    return servers


def _invitation(session, names=(), *, max_people=5, code="PEOPLE01", **fields):
    """An invitation that these people used, each on all servers."""
    servers = _servers(session)
    invitation = Invitation(
        code=code, unlimited=False, max_people=max_people, used=False, **fields
    )
    invitation.servers.extend(servers)
    session.add(invitation)
    session.flush()
    for name in names:
        session.execute(
            invitation_places.insert().values(
                id=name,
                invite_id=invitation.id,
                username=name,
                email=f"{name}@example.com",
                browser=name,
                used_at=NOW,
                servers_done=[server.id for server in servers],
            )
        )
        for server in servers:
            user = User(
                token=f"{name}-{server.id}",
                username=name,
                email=f"{name}@example.com",
                code=code,
                server_id=server.id,
            )
            session.add(user)
            session.flush()
            session.execute(
                invitation_users.insert().values(
                    invite_id=invitation.id,
                    user_id=user.id,
                    used_at=NOW,
                    server_id=server.id,
                )
            )
    if names:
        session.execute(invitation_servers.update().values(used=True, used_at=NOW))
    # A reservation of a running request is not a used place.
    session.execute(
        invitation_places.insert().values(
            id="reserved",
            invite_id=invitation.id,
            username="reserved",
            browser="reserved",
            claimed_at=NOW,
            servers_done=[],
        )
    )
    invitation.used = len(names) == max_people
    session.commit()
    return invitation


def _table(client):
    response = client.post("/invite/table")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    return html, text


# ─── The list of the invitations ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("names", "status", "count"),
    [
        ((), "active", "0 of 3 used"),
        (("alice", "bobby"), "active", "2 of 3 used"),
        (("alice", "bobby", "carol"), "used", "3 of 3 used"),
    ],
)
def test_the_list_shows_the_used_places(admin_client, session, names, status, count):
    _invitation(session, names, max_people=3)

    html, text = _table(admin_client)

    assert re.findall(r'data-invite-status="(\w+)"', html) == [status]
    assert count in text
    if names:
        # Each person one time, also with accounts on two servers.
        assert ", ".join(names) in text
        assert f"{names[0]}, {names[0]}" not in text


def test_the_list_of_the_other_invitations_has_no_count(admin_client, session):
    servers = _servers(session, 1)
    for code, unlimited in (("ONEPERS1", False), ("UNLIMIT1", True)):
        invitation = Invitation(code=code, unlimited=unlimited, used=False)
        invitation.servers.extend(servers)
        session.add(invitation)
    session.commit()

    _html, text = _table(admin_client)

    assert not re.search(r"\d+ of \d+ used", text)


def test_the_people_are_on_the_home_card(admin_client, session):
    _invitation(session, ("alice", "bobby"))

    html = admin_client.get("/accepted-invites-card").get_data(as_text=True)

    assert "alice" in html
    assert "bobby" in html


def test_a_used_place_is_a_use_for_the_home_page(admin_client, session):
    """The "Needs you" card lists the invitations that end without use."""
    soon = NOW + datetime.timedelta(hours=5)
    invitation = _invitation(session, ("alice",), expires=soon)
    for number, max_people in enumerate((None, 5)):
        session.add(
            Invitation(
                code=f"NOTUSED{number}",
                unlimited=False,
                used=False,
                max_people=max_people,
                expires=soon,
            )
        )
    session.commit()

    html = admin_client.get("/needs-you-card").get_data(as_text=True)

    assert "NOTUSED0" in html
    assert "NOTUSED1" in html
    assert invitation.code not in html


# ─── The create-invite sheet ────────────────────────────────────────────────


def _create(client, session, **form):
    server = _servers(session, 1)[0]
    return client.post(
        "/invite",
        data={"server_ids": str(server.id), "expires": "never", **form},
        headers={**HTMX, "HX-Current-URL": "http://wizarr.local/admin"},
    )


def test_the_sheet_offers_one_person_a_number_and_unlimited(admin_client, session):
    _servers(session, 1)
    html = admin_client.get("/invite", headers=HTMX).get_data(as_text=True)

    radios = re.findall(r'<input type="radio"\s+name="unlimited"[^>]*>', html)
    assert len(radios) == 3
    # One person is the default, as before.
    assert ["checked" in radio for radio in radios] == [True, False, False]
    assert [re.search(r'value="(\w*)"', r).group(1) for r in radios] == ["", "", "true"]
    field = re.search(r'<input type="number"\s+id="max_people"[^>]*>', html).group(0)
    assert 'min="2"' in field
    assert 'max="1000"' in field


def test_the_sheet_makes_an_invitation_for_a_number_of_people(admin_client, session):
    response = _create(admin_client, session, unlimited="", max_people="5")

    assert response.status_code == 200
    invitation = Invitation.query.one()
    assert (invitation.max_people, invitation.unlimited) == (5, False)


@pytest.mark.parametrize(
    ("form", "unlimited"),
    [
        ({}, False),
        ({"unlimited": "true"}, True),
        # The number stays in the form when the admin changes the choice.
        ({"unlimited": "true", "max_people": "5"}, True),
    ],
)
def test_the_sheet_makes_the_other_invitations(admin_client, session, form, unlimited):
    assert _create(admin_client, session, **form).status_code == 200

    invitation = Invitation.query.one()
    assert (invitation.max_people, invitation.unlimited) == (None, unlimited)


@pytest.mark.parametrize("number", ["1", "1001", "many"])
def test_the_sheet_refuses_a_wrong_number(admin_client, session, number):
    response = _create(admin_client, session, max_people=number)

    assert response.status_code == 400
    assert b"Enter a number of people from 2 to 1000." in response.data
    assert Invitation.query.count() == 0
