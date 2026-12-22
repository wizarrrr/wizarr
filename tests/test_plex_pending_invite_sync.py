"""A Plex guest with a pending invite keeps the stored row.

The Plex join stores the row, sends the invite, and accepts the invite in a
second thread. That thread only logs an error. Until the accept, plex.tv does
not have the guest on its user list. Before, a user sync deleted the row
then. When the guest accepted the invite later (from the e-mail), the sync
added a row with no expiry, and the access never ended.
"""

import pytest
import requests

from app.extensions import db
from app.models import User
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
    world.pending_calls = 0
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
    assert world.pending_calls == 1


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
    world.sync()

    assert world.guest_rows() == []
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


def test_pending_list_that_cannot_be_read_prunes_nothing(world, caplog):
    # This row has no account and no invite: a sync that works prunes it.
    db.session.add(
        User(
            token="None",
            username="gone",
            email="gone@example.com",
            code="None",
            server_id=world.server_id,
        )
    )
    db.session.commit()
    world.remote.append(world._plex_user("new@example.com", "new"))
    world.pending_error = requests.ConnectionError("plex.tv is down")

    # Counted as a remote error, so that the sync throttle tries again.
    world.sync(remote_errors=1)

    emails = {row.email: row.username for row in world.all_rows()}
    assert set(emails) == {
        "friend@example.com",
        GUEST_EMAIL,
        "gone@example.com",
        "new@example.com",  # the rest of the sync ran
    }
    assert "pending invites" in caplog.text

    world.pending_error = None
    world.sync()
    emails = {row.email for row in world.all_rows()}
    assert emails == {"friend@example.com", GUEST_EMAIL, "new@example.com"}


def test_no_call_for_the_invites_when_no_row_would_be_pruned(world):
    world.accept()
    world.remote.append(world._plex_user("new@example.com", "new"))

    world.sync()

    assert world.pending_calls == 0
    assert len(world.all_rows()) == 3
