"""Wizarr stores the native id of a Navidrome user, not its username.

An administrator of Navidrome can rename a user and give the old name to a
new account. With the username as the key, the Wizarr row of the first user
then pointed to the new account: the expiry job deleted the new account, and
the renamed user kept access with no expiry.

The id of a Navidrome user does not change (persistence/user_repository.go,
Update keeps ``u.ID``), so ``User.token`` is now the native id. The rows of
before have ``token == username``. The user sync changes them to the id one
time, by the exact username. No test uses the network.
"""

import datetime as dt

import pytest

from app.extensions import db
from app.models import Invitation, Library, MediaServer, User
from app.services.media import client_base, service
from app.services.media.navidrome import NavidromeClient
from tests.navidrome_fake import PASSWORD, URL, FakeNavidrome

EXPIRES = dt.datetime.fromisoformat("2027-03-01T12:00:00")
PAST = dt.datetime.fromisoformat("2020-01-01T00:00:00")


@pytest.fixture
def server(session, clear_media_caches):
    row = MediaServer(name="nd", server_type="navidrome", url=URL, api_key=PASSWORD)
    session.add(row)
    session.commit()
    session.add(Library(external_id="1", name="Music Library", server_id=row.id))
    session.commit()
    return row


@pytest.fixture
def navidrome(monkeypatch):
    fake = FakeNavidrome()
    monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
    return fake


def _client(server):
    return NavidromeClient(media_server=server)


def _legacy_row(session, server, name, **fields):
    """A row as Wizarr made it before: the username is the key."""
    row = User(
        token=name,
        username=name,
        email=fields.pop("email", f"{name}@stored.example"),
        code=fields.pop("code", "empty"),
        server_id=server.id,
        **fields,
    )
    session.add(row)
    session.commit()
    return row


def _rows(server):
    return {row.username: row for row in User.query.filter_by(server_id=server.id)}


def _rename(fake, old, new):
    fake.user(old)["userName"] = new


# ─── new rows ────────────────────────────────────────────────────────────────


def test_create_user_returns_the_native_id(server, navidrome):
    key = _client(server).create_user("sam", "Password-1", "sam@example.com")

    assert key == navidrome.user("sam")["id"]
    assert key != "sam"


def test_a_sync_stores_the_native_id_of_a_new_user(session, server, navidrome):
    sam_id = navidrome.add_user("sam")

    _client(server).list_users()

    assert _rows(server)["sam"].token == sam_id


# ─── a rename in Navidrome ───────────────────────────────────────────────────


def test_a_sync_follows_a_rename_and_keeps_the_wizarr_fields(
    session, server, navidrome
):
    client = _client(server)
    sam_id = client.create_user("sam", "Password-1", "sam@example.com")
    row = User(
        token=sam_id,
        username="sam",
        email="sam@example.com",
        code="INVITE1",
        server_id=server.id,
        expires=EXPIRES,
        notes="Pays each year",
    )
    session.add(row)
    session.commit()
    row_id = row.id
    _rename(navidrome, "sam", "samuel")

    client.list_users()

    rows = _rows(server)
    assert "sam" not in rows
    samuel = rows["samuel"]
    assert (samuel.id, samuel.token) == (row_id, sam_id)
    assert (samuel.expires, samuel.notes, samuel.code) == (
        EXPIRES,
        "Pays each year",
        "INVITE1",
    )


def test_the_expiry_deletes_the_renamed_user_and_not_the_new_owner_of_the_name(
    session, server, navidrome
):
    """The probe of the review: rename the guest, then a new account takes the name."""
    client = _client(server)
    guest_id = client.create_user("renme", "Password-1", "renme@example.com")
    row = User(
        token=guest_id, username="renme", email="", code="X", server_id=server.id
    )
    session.add(row)
    session.commit()
    _rename(navidrome, "renme", "renamed")
    second_id = navidrome.add_user("renme", password="Other-Password-1")
    client.list_users()
    row = User.query.filter_by(server_id=server.id, token=guest_id).one()
    assert row.username == "renamed"
    row.expires = PAST
    session.commit()

    service.delete_user(row.id, require_remote=True)

    assert navidrome.user("renamed") is None
    assert navidrome.user("renme")["id"] == second_id
    assert set(_rows(server)) == {"admin", "renme"}


def test_a_row_of_before_that_now_names_an_administrator_deletes_nothing(
    session, server, navidrome
):
    """The rename and the new administrator came before the first sync.

    The row has only the name, so the sync gives it the id of the new
    account. The expiry then finds an administrator and deletes nothing.
    """
    guest_id = navidrome.add_user("renme")
    row = _legacy_row(session, server, "renme", expires=PAST)
    _rename(navidrome, "renme", "renamed")
    admin_id = navidrome.add_user("renme", is_admin=True)
    _client(server).list_users()
    assert db.session.get(User, row.id).token == admin_id

    with pytest.raises(ValueError, match="administrator"):
        service.delete_user(row.id, commit=False, require_remote=True)
    db.session.rollback()

    assert navidrome.user("renme")["id"] == admin_id
    assert navidrome.user("renamed")["id"] == guest_id
    assert not navidrome.requests_to("DELETE")


def test_a_user_recreated_under_the_same_name_is_a_new_row(session, server, navidrome):
    """The old row does not get the new account, so its expiry does not apply."""
    client = _client(server)
    old_id = client.create_user("sam", "Password-1", "sam@example.com")
    row = User(
        token=old_id,
        username="sam",
        email="",
        code="X",
        server_id=server.id,
        expires=PAST,
    )
    session.add(row)
    session.commit()
    del navidrome.users[old_id]
    new_id = navidrome.add_user("sam")

    # Before a sync: the old row has the old id, which Navidrome no longer has.
    service.delete_user(row.id, require_remote=True)
    assert navidrome.user("sam")["id"] == new_id

    client.list_users()
    sam = _rows(server)["sam"]
    assert sam.token == new_id
    assert sam.expires is None


# ─── the rows of before ──────────────────────────────────────────────────────


def test_a_sync_changes_a_username_key_to_the_native_id_one_time(
    session, server, navidrome
):
    sam_id = navidrome.add_user("sam", email="sam@example.com")
    invitation = Invitation(code="INVITE1", used=True)
    session.add(invitation)
    row = _legacy_row(
        session, server, "sam", code="INVITE1", expires=EXPIRES, notes="Pays each year"
    )
    invitation.users.append(row)
    invitation.used_by = row
    session.commit()
    row_id = row.id
    client = _client(server)

    client.list_users()
    client.list_users()

    sam = _rows(server)["sam"]
    assert (sam.id, sam.token, sam.username) == (row_id, sam_id, "sam")
    assert (sam.expires, sam.notes, sam.code) == (EXPIRES, "Pays each year", "INVITE1")
    assert [inv.code for inv in sam.used_invitations] == ["INVITE1"]
    assert Invitation.query.filter_by(code="INVITE1").one().used_by_id == row_id
    assert User.query.filter_by(server_id=server.id, username="sam").count() == 1


def test_a_username_key_matches_the_exact_username_only(session, server, navidrome):
    navidrome.add_user("Sam")
    _legacy_row(session, server, "sam", expires=EXPIRES)

    _client(server).list_users()

    rows = _rows(server)
    assert "sam" not in rows
    assert rows["Sam"].expires is None


def test_a_username_key_is_not_changed_when_a_row_has_the_id(
    session, server, navidrome
):
    """Two rows never get the same account."""
    sam_id = navidrome.add_user("sam")
    session.add(
        User(token=sam_id, username="sam", email="", code="A", server_id=server.id)
    )
    session.commit()
    _legacy_row(session, server, "sam", code="B")

    _client(server).list_users()

    rows = User.query.filter_by(server_id=server.id, username="sam").all()
    assert [(row.token, row.code) for row in rows] == [(sam_id, "A")]


def test_a_row_of_another_server_is_not_changed(session, server, navidrome):
    navidrome.add_user("sam")
    other = MediaServer(name="jf", server_type="jellyfin", url="http://jf", api_key="k")
    session.add(other)
    session.commit()
    session.add(
        User(token="sam", username="sam", email="", code="X", server_id=other.id)
    )
    session.commit()

    _client(server).list_users()

    assert User.query.filter_by(server_id=other.id).one().token == "sam"


def test_an_older_wizarr_still_matches_the_changed_rows(session, server, navidrome):
    """After a downgrade, v2026.12.2 matches a stored row on ``User.username``.

    Its sync keeps a row whose username Navidrome has, deletes the others and
    adds a row for each name without one (navidrome.py, list_users, at tag
    v2026.12.2). The rows with a native id keep their username, so that rule
    keeps each of them and adds none.
    """
    navidrome.add_user("sam")
    navidrome.add_user("kim")
    _legacy_row(session, server, "sam", expires=EXPIRES, notes="Pays each year")
    _client(server).list_users()
    before = {
        row.username: (row.id, row.expires, row.notes) for row in _rows(server).values()
    }

    remote_names = {user["userName"] for user in navidrome.users.values()}
    known = User.query.filter(User.server_id == server.id).all()
    kept = [row for row in known if row.username in remote_names]
    deleted = [row for row in known if row.username not in remote_names]
    added = remote_names - {row.username for row in kept}

    assert (deleted, added) == ([], set())
    assert {row.username: (row.id, row.expires, row.notes) for row in kept} == before
    assert before["sam"][1:] == (EXPIRES, "Pays each year")


def _give_id(fake, username, new_id):
    """Give the account *username* the native id *new_id*."""
    old_id = fake.user(username)["id"]
    fake.users[new_id] = {**fake.users.pop(old_id), "id": new_id}
    fake.passwords[new_id] = fake.passwords.pop(old_id)
    fake.user_libraries[new_id] = fake.user_libraries.pop(old_id)


def test_a_row_of_before_matches_its_name_and_not_an_id_equal_to_its_name(
    session, server, navidrome
):
    """Another account has the id "bob". The row "bob" is the account named bob."""
    bob_id = navidrome.add_user("bob")
    navidrome.add_user("other")
    _give_id(navidrome, "other", "bob")
    row = _legacy_row(session, server, "bob", expires=EXPIRES, notes="Pays each year")
    row_id = row.id

    _client(server).list_users()

    rows = _rows(server)
    assert (rows["bob"].id, rows["bob"].token) == (row_id, bob_id)
    assert (rows["bob"].expires, rows["bob"].notes) == (EXPIRES, "Pays each year")
    assert (rows["other"].token, rows["other"].expires) == ("bob", None)


def test_a_row_of_before_whose_name_is_gone_never_takes_an_id(
    session, server, navidrome
):
    """No account is named "bob", and another account has the id "bob".

    The row is of an account that Navidrome no longer has. It must not go to
    the other account, or the expiry job deletes that account.
    """
    from app.services.expiry import disable_or_delete_user_if_expired

    navidrome.add_user("other")
    _give_id(navidrome, "other", "bob")
    row = _legacy_row(session, server, "bob", expires=PAST)
    row_id = row.id

    _client(server).list_users()
    disable_or_delete_user_if_expired()

    assert db.session.get(User, row_id) is None
    assert navidrome.user("other") is not None
    assert not navidrome.requests_to("DELETE")
    other = _rows(server)["other"]
    assert (other.token, other.expires) == ("bob", None)


def test_a_new_row_matches_its_id_when_another_account_has_that_name(
    session, server, navidrome
):
    sam_id = navidrome.add_user("sam")
    navidrome.add_user(sam_id)  # an account whose username is the id of sam
    row = User(
        token=sam_id,
        username="sam",
        email="",
        code="INVITE1",
        server_id=server.id,
        expires=EXPIRES,
    )
    session.add(row)
    session.commit()
    row_id = row.id

    _client(server).list_users()

    rows = _rows(server)
    assert (rows["sam"].id, rows["sam"].token, rows["sam"].expires) == (
        row_id,
        sam_id,
        EXPIRES,
    )
    assert rows[sam_id].token != sam_id
    assert rows[sam_id].expires is None


def test_a_user_whose_name_is_his_own_id_keeps_his_row(session, server, navidrome):
    """``token == username`` here is also the native id: the row stays."""
    sam_id = navidrome.add_user("sam")
    _rename(navidrome, "sam", sam_id)
    row = User(
        token=sam_id,
        username=sam_id,
        email="",
        code="X",
        server_id=server.id,
        expires=EXPIRES,
    )
    session.add(row)
    session.commit()
    row_id = row.id
    client = _client(server)

    client.list_users()
    client.list_users()

    kept = db.session.get(User, row_id)
    assert (kept.token, kept.username, kept.expires) == (sam_id, sam_id, EXPIRES)
    assert User.query.filter_by(server_id=server.id, token=sam_id).count() == 1


def test_a_user_named_by_his_own_id_then_renamed_gets_a_new_row(
    session, server, navidrome
):
    """The accepted limit of the rule.

    Wizarr cannot tell this row from a row of before (``token == username``),
    so it matches the row on the exact name only. After a rename the name is
    gone: the row goes, and the account gets a new row without the expiry. A
    match on the id would be the other choice, and with a row of before it
    can give the expiry to a different account, which the expiry job then
    deletes.
    """
    sam_id = navidrome.add_user("sam")
    _rename(navidrome, "sam", sam_id)
    row = User(
        token=sam_id,
        username=sam_id,
        email="",
        code="X",
        server_id=server.id,
        expires=EXPIRES,
    )
    session.add(row)
    session.commit()
    row_id = row.id
    _rename(navidrome, sam_id, "sam")

    _client(server).list_users()

    assert db.session.get(User, row_id) is None
    sam = _rows(server)["sam"]
    assert (sam.token, sam.expires) == (sam_id, None)
    assert navidrome.user("sam") is not None


EARLY = dt.datetime.fromisoformat("2026-01-01T00:00:00")
LATE = dt.datetime.fromisoformat("2026-06-01T00:00:00")


@pytest.mark.parametrize(
    ("older", "newer", "winner"),
    [
        ({}, {"expires": EXPIRES}, "newer"),
        ({"code": "INVITE1", "notes": "Pays"}, {"expires": EXPIRES}, "newer"),
        ({"expires": EXPIRES}, {"code": "INVITE1", "notes": "Pays"}, "older"),
        ({}, {"code": "INVITE1"}, "newer"),
        ({}, {"notes": "Pays each year"}, "newer"),
        ({"code": "empty", "notes": ""}, {}, "older"),
        ({}, {}, "older"),
        ({"expires": EXPIRES}, {"expires": PAST, "code": "INVITE1"}, "newer"),
        ({"expires": EXPIRES}, {"expires": PAST}, "older"),
    ],
    ids=[
        "expiry",
        "expiry-beats-code-and-notes",
        "expiry-beats-age",
        "code",
        "notes",
        "placeholder-code",
        "oldest",
        "both-expiry-then-code",
        "both-expiry-then-oldest",
    ],
)
def test_two_rows_of_before_with_one_name(
    session, server, navidrome, older, newer, winner
):
    """Only one row gets the id, and a row with an expiry is never dropped for one without."""
    sam_id = navidrome.add_user("sam")
    rows = {
        "older": _legacy_row(session, server, "sam", created_at=EARLY, **older),
        "newer": _legacy_row(session, server, "sam", created_at=LATE, **newer),
    }
    ids = {name: row.id for name, row in rows.items()}

    _client(server).list_users()

    left = User.query.filter_by(server_id=server.id, username="sam").all()
    assert [(row.id, row.token) for row in left] == [(ids[winner], sam_id)]
    if older.get("expires") or newer.get("expires"):
        assert left[0].expires is not None


# ─── change and delete find one account ──────────────────────────────────────


def test_a_row_with_a_username_key_is_deleted_by_its_exact_username(
    session, server, navidrome
):
    navidrome.add_user("sam")
    navidrome.add_user("Sam")
    row = _legacy_row(session, server, "sam")

    service.delete_user(row.id, require_remote=True)

    assert navidrome.user("sam") is None
    assert navidrome.user("Sam") is not None


def test_a_username_key_never_matches_an_id(session, server, navidrome):
    """The value of a row is a username or an id, never both."""
    other_id = navidrome.add_user("other")
    navidrome.users["bob"] = {**navidrome.users.pop(other_id), "id": "bob"}
    navidrome.user_libraries["bob"] = {1}
    row = _legacy_row(session, server, "bob")

    service.delete_user(row.id, require_remote=True)

    # No account has the username "bob": nothing is deleted on Navidrome.
    assert navidrome.user("other") is not None
    assert not navidrome.requests_to("DELETE")


def test_an_id_key_never_matches_a_username(session, server, navidrome):
    sam_id = navidrome.add_user("sam")
    # Another account has a username that is the id of sam.
    navidrome.add_user(sam_id)
    row = User(token=sam_id, username="sam", email="", code="X", server_id=server.id)
    session.add(row)
    session.commit()

    service.delete_user(row.id, require_remote=True)

    assert navidrome.user("sam") is None
    assert navidrome.user(sam_id) is not None


def test_an_id_that_navidrome_no_longer_has_matches_nothing(session, server, navidrome):
    navidrome.add_user("gone-id")
    row = User(token="gone-id", username="sam", email="", code="X", server_id=server.id)
    session.add(row)
    session.commit()

    service.delete_user(row.id, require_remote=True)

    assert navidrome.user("gone-id") is not None
    assert not navidrome.requests_to("DELETE")
    assert db.session.get(User, row.id) is None
