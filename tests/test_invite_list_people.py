"""The invitation list shows who used each invitation, also on phones (#1493)."""

import re

import pytest

from app.models import (
    Identity,
    Invitation,
    MediaServer,
    User,
    invitation_users,
)

HTMX = {"HX-Request": "true"}


@pytest.fixture
def servers(session):
    servers = [
        MediaServer(name=f"S{n}", server_type="jellyfin", url=f"http://s{n}.lan")
        for n in range(2)
    ]
    session.add_all(servers)
    session.commit()
    return servers


@pytest.fixture
def invitation(session, servers):
    invitation = Invitation(code="PEOPLE01", unlimited=True, used=True)
    invitation.servers.extend(servers)
    session.add(invitation)
    session.commit()
    return invitation


@pytest.fixture
def join(session, servers, invitation):
    def join(username, email=None, server=0, **fields):
        user = User(
            token=f"{username}-{server}",
            username=username,
            email=email,
            code=invitation.code,
            server_id=servers[server].id,
            **fields,
        )
        session.add(user)
        session.flush()
        session.execute(
            invitation_users.insert().values(
                invite_id=invitation.id, user_id=user.id, server_id=user.server_id
            )
        )
        session.commit()
        return user

    return join


def _parts(client) -> tuple[str, str]:
    """The line for phones and the "Used by" cell for larger screens."""
    response = client.post("/invite/table", headers=HTMX)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    phone = re.search(r"<p[^>]*md:hidden[^>]*data-invite-people>.*?</p>", html, re.S)
    cell = re.search(r'<td[^>]*data-label="Used by".*?</td>', html, re.S)
    assert cell
    return phone.group(0) if phone else "", cell.group(0)


def _links(html: str) -> list[tuple[str, str]]:
    """(id of the person, name) of each link."""
    return re.findall(r'<a href="#user/(\d+)"[^>]*>([^<]*)</a>', html)


def test_the_names_link_to_the_pages_of_the_people(admin_client, join):
    anna = join("anna", "anna@example.com")
    ben = join("ben", "ben@example.com")

    for part in _parts(admin_client):
        assert _links(part) == [(str(anna.id), "anna"), (str(ben.id), "ben")]
        assert f'hx-get="/user/{anna.id}"' in part
        assert f'hx-push-url="#user/{anna.id}"' in part
        assert 'hx-target="#content"' in part
        assert "<button" not in part
    assert admin_client.get(f"/user/{anna.id}", headers=HTMX).status_code == 200


def test_one_person_on_more_than_one_server_is_one_name(admin_client, session, join):
    # Linked accounts with a nickname, and different usernames.
    identity = Identity(nickname="Grandma")
    session.add(identity)
    session.flush()
    join("rose", "rose@example.com", identity_id=identity.id)
    join("rose.plex", "other@example.com", server=1, identity_id=identity.id)
    # The same e-mail address, without a link.
    join("anna", "Anna@example.com")
    join("anna2", "anna@example.com", server=1)
    # No e-mail address on one server, or on each server.
    join("ben", "ben@example.com")
    join("Ben", server=1)
    join("carl")
    join("carl", server=1)

    for part in _parts(admin_client):
        assert [name for _id, name in _links(part)] == [
            "Grandma",
            "anna",
            "ben",
            "carl",
        ]


def test_two_people_with_the_same_username_are_two_names(admin_client, join):
    join("sam", "sam@example.com")
    join("sam", "samantha@example.com", server=1)

    for part in _parts(admin_client):
        assert [name for _id, name in _links(part)] == ["sam", "sam"]


@pytest.mark.parametrize("count", [5, 6, 12])
def test_more_than_five_names_are_behind_a_button(admin_client, join, count):
    names = [f"guest{n:02}" for n in range(count)]
    for name in names:
        join(name, f"{name}@example.com")

    for part in _parts(admin_client):
        assert [name for _id, name in _links(part)] == names
        if count == 5:
            assert "disclosure" not in part
            continue
        hidden = re.search(r'<span x-bind="panel" x-cloak>(.*?)</span>', part, re.S)
        assert hidden
        assert [name for _id, name in _links(hidden.group(1))] == names[5:]
        assert f">+{count - 5}</span>" in part
        assert f"Show all {count} names" in part


def test_a_name_is_text(admin_client, join):
    join("<b>x</b>", "x@example.com")

    for part in _parts(admin_client):
        assert "&lt;b&gt;x&lt;/b&gt;" in part


def test_an_invitation_that_nobody_used(admin_client, session, invitation):
    invitation.used = False
    session.commit()

    phone, cell = _parts(admin_client)

    assert phone == ""
    assert "Not used yet" in cell


def test_the_places_stay_before_the_names(admin_client, session, invitation, join):
    invitation.unlimited = False
    invitation.max_people = 5
    session.commit()
    phone, cell = _parts(admin_client)
    assert "0 of 5 used" in phone
    assert "0 of 5 used" in cell
    assert "Not used yet" not in cell

    join("anna", "anna@example.com")
    for part in _parts(admin_client):
        assert re.search(r"\d of 5 used", part)
        assert [name for _id, name in _links(part)] == ["anna"]
