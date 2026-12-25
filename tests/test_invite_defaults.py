"""The defaults for new invitations in Settings > General (#1260)."""

import datetime
import re

import pytest

from app.models import Invitation, MediaServer, Settings
from app.services.invites import create_invite

HTMX = {"HX-Request": "true"}
PREFIX = "invite_default_"


@pytest.fixture
def server(session):
    server = MediaServer(name="Films", server_type="jellyfin", url="http://films.lan")
    session.add(server)
    session.commit()
    return server


def _store(session, **values):
    session.add_all(
        Settings(key=f"{PREFIX}{name}", value=value) for name, value in values.items()
    )
    session.commit()


def _stored() -> dict[str, str]:
    rows = Settings.query.filter(Settings.key.startswith(PREFIX))
    return {row.key.removeprefix(PREFIX): row.value for row in rows}


def _save(client, **values):
    form = {f"{PREFIX}{name}": value for name, value in values.items()}
    return client.post(
        "/settings/general",
        data={
            "server_name": "Home",
            "expiry_action": "delete",
            "join_email": "required",
            **form,
        },
        headers=HTMX,
    ).get_data(as_text=True)


def _sheet(html: str) -> dict:
    """What the sheet shows: the chosen values and the open parts."""

    def tags(name):
        return re.findall(rf'<input type="\w+"[^>]*\bname="{name}"[^>]*>', html)

    def value(tag):
        return re.search(r'\bvalue="([^"]*)"', tag).group(1)

    people = ["checked" in tag for tag in tags("unlimited")]
    return {
        "expires": [value(tag) for tag in tags("expires") if "checked" in tag],
        "duration": value(tags("duration")[0]),
        "people": ["one", "number", "unlimited"][people.index(True)],
        "max_people": value(tags("max_people")[0]),
        "advanced": bool(
            re.search(r'border-t border-line pt-2"\s+x-data="disclosure\(true\)"', html)
        ),
        "number_open": bool(
            re.search(r'class="relative"\s+x-data="disclosure\(true\)"', html)
        ),
    }


def _new_sheet(client) -> dict:
    return _sheet(client.get("/invite", headers=HTMX).get_data(as_text=True))


USUAL = {
    "expires": ["day"],
    "duration": "",
    "people": "one",
    "max_people": "5",
    "advanced": False,
    "number_open": False,
}


# ─── The settings page ──────────────────────────────────────────────────────


def test_the_settings_page_shows_the_usual_values(admin_client):
    html = admin_client.get("/settings/general", headers=HTMX).get_data(as_text=True)

    assert "Invitation defaults" in html
    for name in ("expires", "duration", "people", "max_people"):
        assert f'name="{PREFIX}{name}"' in html
    assert re.search(r'<option value="day"\s+selected>', html)
    assert re.search(r'<option value="one"\s+selected>', html)


def test_an_admin_saves_the_defaults(admin_client, server):
    html = _save(
        admin_client, expires="month", duration=" 030 ", people="number", max_people="8"
    )

    assert _stored() == {
        "expires": "month",
        "duration": "30",
        "people": "number",
        "max_people": "8",
    }
    assert re.search(r'<option value="month"\s+selected>', html)
    assert _new_sheet(admin_client) == {
        "expires": ["month"],
        "duration": "30",
        "people": "number",
        "max_people": "8",
        "advanced": True,
        "number_open": True,
    }


def test_a_save_without_the_fields_keeps_the_defaults(admin_client, session, server):
    """The browser does not send the number when it is not chosen."""
    _store(session, expires="week", duration="7", people="unlimited", max_people="9")

    _save(admin_client)

    assert _stored() == {
        "expires": "week",
        "duration": "7",
        "people": "unlimited",
        "max_people": "9",
    }


def test_an_empty_duration_is_no_limit(admin_client, session, server):
    _store(session, duration="7")

    _save(admin_client, duration="")

    assert _stored()["duration"] == ""
    assert _new_sheet(admin_client) == USUAL


@pytest.mark.parametrize("duration", ["0", "1000", "-1", "1.5", "many"])
def test_a_wrong_duration_is_refused(admin_client, server, duration):
    html = _save(admin_client, duration=duration)

    assert "Enter a number of days from 1 to 999, or leave the field empty." in html
    assert _stored() == {}


@pytest.mark.parametrize("number", ["", "1", "1001", "many"])
def test_a_wrong_number_of_people_is_refused(admin_client, server, number):
    html = _save(admin_client, people="number", max_people=number)

    assert "Enter a number of people from 2 to 1000." in html
    assert _stored() == {}


@pytest.mark.parametrize("values", [{"expires": "year"}, {"people": "nobody"}])
def test_a_wrong_choice_is_refused(admin_client, server, values):
    _save(admin_client, **values)

    assert _stored() == {}


# ─── The sheet ──────────────────────────────────────────────────────────────


def test_the_sheet_without_defaults(admin_client, server):
    assert _new_sheet(admin_client) == USUAL


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        # The link time is not under Advanced Options.
        ({"expires": "never"}, {"expires": ["never"]}),
        ({"duration": "30"}, {"duration": "30", "advanced": True}),
        ({"people": "unlimited"}, {"people": "unlimited", "advanced": True}),
        ({"people": "one", "max_people": "8"}, {"max_people": "8"}),
        # Wrong rows in the database.
        ({"expires": "x", "people": "x", "duration": "x", "max_people": "x"}, {}),
        ({"expires": None, "people": None, "duration": None, "max_people": None}, {}),
    ],
)
def test_the_sheet_starts_with_the_defaults(
    admin_client, session, server, stored, shown
):
    _store(session, **stored)

    assert _new_sheet(admin_client) == USUAL | shown


def test_the_sheet_after_an_error(admin_client, session, server):
    _store(session, expires="month", duration="30", people="unlimited")

    response = admin_client.post(
        "/invite",
        data={"server_ids": str(server.id), "code": "bad", "expires": "week"},
        headers=HTMX,
    )

    assert response.status_code == 400
    html = response.get_data(as_text=True)
    assert "Invalid or duplicate code" in html
    assert _sheet(html) == USUAL | {
        "expires": ["month"],
        "duration": "30",
        "people": "unlimited",
        "advanced": True,
    }


def test_create_invite_does_not_use_the_defaults(session, server):
    _store(session, expires="week", duration="30", people="unlimited")

    invitation = create_invite({"server_ids": [str(server.id)]})

    assert invitation.expires is None
    assert invitation.duration is None
    assert invitation.unlimited is False
    assert invitation.max_people is None


def test_a_link_of_the_sheet_works_for_the_chosen_time(admin_client, server):
    response = admin_client.post(
        "/invite",
        data={"server_ids": str(server.id), "expires": "week", "unlimited": ""},
        headers=HTMX,
    )

    assert response.status_code == 200
    expires = Invitation.query.one().expires
    left = expires - datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    assert datetime.timedelta(days=6) < left <= datetime.timedelta(days=7)
