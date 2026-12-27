"""The expiry job reads each guest again, just before it acts on the guest.

The job lists the expired guests one time. Then each guest takes a remote call
and a pause of one second, so a run can take minutes. An admin can change a
guest during that time. Before, the job ignored the change and disabled or
deleted a guest whose access was extended.

In these tests the run has two guests. The change comes while the media server
works on the first one, from another database connection, as from another
worker.
"""

import datetime
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest
from sqlalchemy import event

from app.extensions import db
from app.models import ExpiredUser, Settings, User
from app.services import expiry
from app.services.media import service
from tests.expiry_helpers import add_expired_users

# The scheduled job with each Expiry Action, and the job that only deletes.
JOBS = {
    "delete": ("delete", expiry.disable_or_delete_user_if_expired),
    "disable": ("disable", expiry.disable_or_delete_user_if_expired),
    "legacy_delete": ("disable", expiry.delete_user_if_expired),
}


def _stored(**delta):
    moment = datetime.datetime.now(datetime.UTC) + datetime.timedelta(**delta)
    return moment.replace(tzinfo=None).isoformat(" ")


def _admin(sql, *values):
    """Change the database from another connection."""
    with closing(sqlite3.connect(db.engine.url.database, timeout=0)) as conn, conn:
        assert conn.execute(sql, values).rowcount == 1


def _extend(guest=1):
    _admin(
        "UPDATE user SET expires = ? WHERE token = ?",
        _stored(days=30),
        f"remote-{guest}",
    )


def _remove_the_end_date():
    _admin("UPDATE user SET expires = NULL WHERE token = 'remote-1'")


def _disable():
    _admin("UPDATE user SET is_disabled = 1 WHERE token = 'remote-1'")


def _delete():
    _admin("DELETE FROM user WHERE token = 'remote-1'")


def _choose(action):
    _admin("UPDATE settings SET value = ? WHERE key = 'expiry_action'", action)


class FakeClient:
    """The client of the media server. ``during`` runs in the first call."""

    def __init__(self):
        self.calls = []
        self.during = None

    def _call(self, name, token):
        self.calls.append((name, token))
        during, self.during = self.during, None
        if during:
            during()
        return True

    def disable_user(self, token):
        return self._call("disable", token)

    def delete_user(self, token):
        return self._call("delete", token)


@pytest.fixture
def client(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(service, "get_client_for_media_server", lambda _s: client)
    monkeypatch.setattr(expiry.time, "sleep", lambda _seconds: None)
    return client


@pytest.fixture(params=JOBS)
def job(request, session, client):
    """(the job, its remote call, the ids of the two guests)"""
    action, run = JOBS[request.param]
    call = "disable" if request.param == "disable" else "delete"
    return run, call, add_expired_users(session, count=2, action=action)


def _history():
    return [event.original_user_id for event in ExpiredUser.query.all()]


def _guest(user_id):
    db.session.expire_all()
    return db.session.get(User, user_id)


# ─── the guest is skipped ────────────────────────────────────────────────────


@pytest.mark.parametrize("change", [_extend, _remove_the_end_date])
def test_a_guest_with_a_new_end_date_is_skipped(client, job, change):
    run, call, [first, second] = job
    client.during = change

    assert run() == [first]

    assert client.calls == [(call, "remote-0")]
    assert _guest(second).is_disabled is False
    assert _history() == [first]

    # The next run leaves the guest alone too.
    assert run() == []
    assert client.calls == [(call, "remote-0")]


def test_a_guest_that_the_admin_deleted_is_skipped(client, job):
    run, call, [first, _second] = job
    client.during = _delete

    assert run() == [first]

    assert client.calls == [(call, "remote-0")]
    assert _history() == [first]


@pytest.mark.parametrize("action", ["delete", "disable"])
def test_a_guest_that_the_admin_disabled_is_skipped(session, client, action):
    first, second = add_expired_users(session, count=2, action=action)
    client.during = _disable

    assert expiry.disable_or_delete_user_if_expired() == [first]

    assert client.calls == [(action, "remote-0")]
    assert _guest(second).is_disabled is True
    assert _history() == [first]


def test_the_job_that_only_deletes_still_takes_a_disabled_guest(session, client):
    """It never skipped a disabled account."""
    ids = add_expired_users(session, count=2)
    client.during = _disable

    assert expiry.delete_user_if_expired() == ids

    assert client.calls == [("delete", "remote-0"), ("delete", "remote-1")]


def test_a_skipped_guest_is_processed_when_the_new_date_is_over(client, job):
    run, call, [first, second] = job
    client.during = _extend
    assert run() == [first]
    _admin("UPDATE user SET expires = ? WHERE token = 'remote-1'", _stored(minutes=-1))

    assert run() == [second]

    assert client.calls == [(call, "remote-0"), (call, "remote-1")]
    assert _history() == [first, second]


# ─── the check and the claim are one transaction ─────────────────────────────


@pytest.fixture
def before_statement():
    """Run a function one time, before the first SQL statement with a text."""
    hooks = []

    def listen(_conn, _cursor, statement, *_args):
        for hook in [h for h in hooks if h[0] in statement]:
            hooks.remove(hook)
            hook[1]()

    event.listen(db.engine, "before_cursor_execute", listen)
    yield lambda text, function: hooks.append((text, function))
    event.remove(db.engine, "before_cursor_execute", listen)
    assert hooks == [], "a statement did not run"


@pytest.mark.parametrize("change", [_extend, _remove_the_end_date, _delete])
def test_a_change_just_before_the_claim_counts(client, job, before_statement, change):
    """The job has read the row of the guest already."""
    run, call, [first, _second] = job
    client.during = lambda: before_statement("UPDATE user SET expires", change)

    assert run() == [first]

    assert client.calls == [(call, "remote-0")]
    assert _history() == [first]


def test_the_history_has_the_date_that_was_checked(session, client, before_statement):
    """The admin changes the end date to another date in the past."""
    [user_id] = add_expired_users(session, action="disable")
    before_statement(
        "UPDATE user SET expires",
        lambda: _admin(
            "UPDATE user SET expires = '2024-05-06 07:08:09' WHERE id = ?", user_id
        ),
    )

    assert expiry.disable_or_delete_user_if_expired() == [user_id]

    assert str(ExpiredUser.query.one().expired_at) == "2024-05-06 07:08:09"


def test_no_change_can_come_between_the_check_and_the_claim(
    client, job, before_statement
):
    run, _call, ids = job
    refused = []

    def admin_tries():
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            _extend(guest=0)
        refused.append(True)

    before_statement("INSERT INTO expired_user", admin_tries)

    assert run() == ids
    assert refused == [True]


# ─── too late, and the Expiry Action ─────────────────────────────────────────


def test_a_change_during_the_remote_call_of_the_guest_is_too_late(session, client):
    """Disable: the guest is disabled, and keeps the new end date."""
    [user_id] = add_expired_users(session, action="disable")
    client.during = lambda: _extend(guest=0)

    assert expiry.disable_or_delete_user_if_expired() == [user_id]

    guest = _guest(user_id)
    assert guest.is_disabled is True
    assert guest.expires > datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    assert _history() == [user_id]


def test_a_change_during_the_remote_delete_of_the_guest_is_too_late(session, client):
    [user_id] = add_expired_users(session, action="delete")
    client.during = lambda: _extend(guest=0)

    assert expiry.disable_or_delete_user_if_expired() == [user_id]

    assert _guest(user_id) is None
    assert _history() == [user_id]


@pytest.mark.parametrize(
    ("before", "after"), [("delete", "disable"), ("disable", "delete")]
)
def test_a_new_expiry_action_counts_for_the_next_guest(session, client, before, after):
    ids = add_expired_users(session, count=2, action=before)
    client.during = lambda: _choose(after)

    assert expiry.disable_or_delete_user_if_expired() == ids

    assert client.calls == [(before, "remote-0"), (after, "remote-1")]
    assert Settings.query.filter_by(key="expiry_action").one().value == after


def test_a_guest_that_is_skipped_costs_no_pause(session, client, monkeypatch):
    add_expired_users(session, count=2)
    client.during = _extend
    pause = Mock()
    monkeypatch.setattr(expiry.time, "sleep", pause)

    expiry.disable_or_delete_user_if_expired()

    pause.assert_called_once_with(1)
