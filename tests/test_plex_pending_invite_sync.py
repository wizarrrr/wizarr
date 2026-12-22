"""A Plex guest with a pending invite keeps the stored row.

The Plex join stores the row, sends the invite, and accepts the invite in a
second thread. That thread only logs an error. Until the accept, plex.tv does
not have the guest on its user list. Before, a user sync deleted the row
then. When the guest accepted the invite later (from the e-mail), the sync
added a row with no expiry, and the access never ended.
"""

import logging

import pytest
import requests
from plexapi.exceptions import BadRequest, NotFound

from app.extensions import db
from app.models import User
from app.services.media import plex as plex_service
from tests.test_user_sync_join_race import (
    CODE,
    GUEST_EMAIL,
    _assert_row_of_the_join,
    _PlexWorld,
)


@pytest.fixture
def world(app, client, session, monkeypatch, clear_media_caches):
    """A Plex server with one guest whose invite is not accepted."""
    world = _PlexWorld(app, client, monkeypatch)
    world.sync()  # the user from before has a row
    world.accept_works = False
    world.join()
    assert [invite.email for invite in world.pending] == [GUEST_EMAIL]
    assert all(user.email != GUEST_EMAIL for user in world.remote)
    # The sync does not prune a Plex row of the last 10 minutes.
    world.make_guest_row_old()
    world.pending_calls = world.user_calls = 0
    return world


def _guest(world):
    (row,) = world.guest_rows()
    return row


def _add_notes(world):
    row = _guest(world)
    row.notes = "pays in March"
    db.session.commit()
    return row.id, row.expires


def test_pending_invite_keeps_the_row(world):
    row_id, expires = _add_notes(world)

    world.sync()

    row = _guest(world)
    _assert_row_of_the_join(row)
    assert (row.id, row.expires, row.notes) == (row_id, expires, "pays in March")
    # One call for the invites. No second read of the user list.
    assert (world.pending_calls, world.user_calls) == (1, 1)


def test_invite_accepted_later_keeps_the_row_and_its_expiry(world):
    row_id, expires = _add_notes(world)
    world.sync()

    world.accept()  # the guest uses the link in the e-mail
    world.sync()

    row = _guest(world)
    assert (row.id, row.code, row.expires, row.notes) == (
        row_id,
        CODE,
        expires,
        "pays in March",
    )


def test_cancelled_invite_is_pruned(world):
    world.sync()
    assert len(world.guest_rows()) == 1

    world.pending.clear()  # the admin cancelled the invite in Plex
    world.user_calls = 0
    world.sync()

    assert world.guest_rows() == []
    # The sync read the user list a second time before it pruned.
    assert world.user_calls == 2
    assert len(world.all_rows()) == 1  # the user from before


def test_invite_for_another_server_does_not_keep_the_row(world):
    world.pending[:] = [world.invite(GUEST_EMAIL, machines=["machine-2"])]

    world.sync()

    assert world.guest_rows() == []


def test_invite_for_this_server_and_another_keeps_the_row(world):
    world.pending[:] = [
        world.invite(GUEST_EMAIL, machines=["machine-2", world.machine])
    ]

    world.sync()

    assert len(world.guest_rows()) == 1


def test_home_invite_without_servers_keeps_the_row(world):
    world.pending[:] = [world.invite(GUEST_EMAIL, machines=[], home=True)]

    world.sync()

    assert len(world.guest_rows()) == 1


def test_email_of_the_invite_is_compared_without_case(world):
    world.pending[:] = [world.invite("Sam@Example.COM")]

    world.sync()

    assert len(world.guest_rows()) == 1


def test_invite_adds_no_row_for_a_person_wizarr_does_not_know(world):
    world.pending.append(world.invite("stranger@example.com"))

    world.sync()

    emails = {row.email for row in world.all_rows()}
    assert emails == {"friend@example.com", GUEST_EMAIL}


def _add_row_without_account(world):
    """A row with no account and no invite: a sync that works prunes it."""
    db.session.add(
        User(
            token="None",
            username="gone",
            email="gone@example.com",
            code="None",
            server_id=world.server_id,
        )
    )
    db.session.flush()
    # A row from before the column has no creation time.
    User.query.filter_by(email="gone@example.com").update({"created_at": None})
    db.session.commit()


def _emails(world):
    return {row.email for row in world.all_rows()}


@pytest.mark.parametrize(
    "error",
    [
        requests.ConnectionError("plex.tv is down"),
        BadRequest(
            "(500) internal_server_error; https://plex.tv/api/invites/requested"
        ),
    ],
)
def test_pending_list_that_cannot_be_read_prunes_nothing(world, caplog, error):
    _add_row_without_account(world)
    world.remote.append(world._plex_user("new@example.com", "new"))
    world.pending_error = error

    # The user list was read: this is not a remote error. If it was one, each
    # view of the Users page would run a full sync.
    with caplog.at_level(logging.WARNING):
        world.sync(remote_errors=0)

    assert _emails(world) == {
        "friend@example.com",
        GUEST_EMAIL,
        "gone@example.com",
        "new@example.com",  # the rest of the sync ran
    }
    assert "pending invites" in caplog.text
    assert "deletes no user" in caplog.text

    world.pending_error = None
    world.sync()
    assert _emails(world) == {"friend@example.com", GUEST_EMAIL, "new@example.com"}


@pytest.mark.parametrize(
    "error",
    [
        NotFound("(404) not_found; https://plex.tv/api/invites/requested"),
        BadRequest("(410) gone; https://plex.tv/api/invites/requested"),
    ],
)
def test_retired_invite_endpoint_prunes_as_before(world, caplog, monkeypatch, error):
    """plex.tv does not have the endpoint any more: no invite can be read."""
    monkeypatch.setattr(plex_service, "_invites_endpoint_gone_logged", False)
    _add_row_without_account(world)
    world.pending_error = error

    with caplog.at_level(logging.WARNING):
        world.sync(remote_errors=0)
        assert _emails(world) == {"friend@example.com"}
        # The next sync has a row to prune again.
        _add_row_without_account(world)
        world.sync(remote_errors=0)

    assert _emails(world) == {"friend@example.com"}
    warnings = [r for r in caplog.records if "pending invites" in r.getMessage()]
    assert len(warnings) == 1  # one warning, not one for each sync


def test_retired_invite_endpoint_keeps_a_guest_on_the_second_user_list(
    world, monkeypatch
):
    monkeypatch.setattr(plex_service, "_invites_endpoint_gone_logged", False)
    world.pending_error = NotFound("(404) not_found")
    world.before_pending = world.accept

    world.sync()

    assert len(world.guest_rows()) == 1


def test_new_row_is_not_pruned_and_costs_no_call(world):
    """Less than 10 minutes old: the join can be between row and invite."""
    world.pending.clear()
    db.session.execute(
        db.text(
            "UPDATE user SET created_at = datetime('now', '-9 minutes') WHERE email = :e"
        ),
        {"e": GUEST_EMAIL},
    )
    db.session.commit()

    world.sync()

    assert len(world.guest_rows()) == 1
    assert (world.pending_calls, world.user_calls) == (0, 1)

    # The guest really left: the first sync after the 10 minutes prunes.
    world.make_guest_row_old()
    world.sync()
    assert world.guest_rows() == []


def test_row_that_gets_10_minutes_old_during_the_sync_has_its_invite_checked(
    world, monkeypatch
):
    """9:59 old before the invite check and 10:01 old after it."""
    from app.services.media import client_base
    from tests.test_user_sync_template import _Clock

    clock = _Clock()
    monkeypatch.setattr(client_base, "datetime", clock)
    _add_row_without_account(world)  # so that the sync reads the invites
    db.session.execute(
        db.text(
            "UPDATE user SET created_at = datetime('now', '-599 seconds')"
            " WHERE email = :e"
        ),
        {"e": GUEST_EMAIL},
    )
    db.session.commit()
    world.before_pending = lambda: clock.forward(seconds=5)

    world.sync()

    # The invite of the guest is pending: the row stays.
    assert _emails(world) == {"friend@example.com", GUEST_EMAIL}
    world.sync()
    assert _emails(world) == {"friend@example.com", GUEST_EMAIL}

    world.pending.clear()
    world.sync()
    assert _emails(world) == {"friend@example.com"}


def test_row_without_a_creation_time_is_old(world):
    world.pending.clear()
    User.query.filter_by(email=GUEST_EMAIL).update({"created_at": None})
    db.session.commit()

    world.sync()

    assert world.guest_rows() == []


def test_no_call_for_the_invites_when_no_row_would_be_pruned(world):
    world.accept()
    world.remote.append(world._plex_user("new@example.com", "new"))

    world.sync()

    assert (world.pending_calls, world.user_calls) == (0, 1)
    assert len(world.all_rows()) == 3
