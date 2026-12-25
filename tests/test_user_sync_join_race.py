"""A user sync and a join that run at the same time.

A join makes the account on the media server and stores the ``User`` row in
a different step. A sync that runs between the two steps had two faults:

(a) The sync finds the account and no row. It adds a row with no invitation
    code and no expiry. Then the join adds a second row for the same account.
(b) The sync got the user list before the account was there, and reads the
    stored rows after the join stored its row. It deletes the row of the
    join. The next sync adds a row with no expiry: the access never ends.

Each test puts the steps in a fixed order with hooks in the fake servers. The
join goes through the real path of the server type. The sync runs in an app
context of its own, so it has its own session and database connection, as a
second worker has.
"""

import datetime
import sqlite3
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from app.extensions import db
from app.models import Identity, Invitation, MediaServer, User, invitation_users
from app.services.media import client_base
from app.services.media import plex as plex_service
from app.services.media.jellyfin import JellyfinClient
from app.services.media.plex import PlexClient
from app.services.media.service import get_client_for_media_server
from tests.navidrome_fake import PASSWORD, URL, FakeNavidrome
from tests.test_user_sync_template import FakeClient

CODE = "RACECODE"
GUEST = "sam"
GUEST_EMAIL = "sam@example.com"
GUEST_PASSWORD = "Guest-Password-1"  # test fixture, not a real credential


class _World:
    """One media server, its stored rows, and one guest who joins.

    ``during_fetch`` runs one time in the user sync, after the server gave
    its user list and before the sync continues. ``before_row`` runs one
    time in the join, when the server has the account and Wizarr has no row
    for it yet.
    """

    server_type = ""
    key_column = "token"

    def __init__(self, app, client, monkeypatch):
        self.app = app
        self.http = client
        self.monkeypatch = monkeypatch
        self.during_fetch = None
        self.before_row = None
        server = self.make_server()
        db.session.add(server)
        invitation = Invitation(code=CODE, unlimited=False, duration="30")
        invitation.servers.append(server)
        db.session.add(invitation)
        db.session.commit()
        self.server_id = server.id
        self.invitation_id = invitation.id

    def _run(self, name):
        hook, _ = getattr(self, name), setattr(self, name, None)
        if hook is not None:
            hook()

    def sync(self, remote_errors=0):
        """Run the user sync as a second worker does."""
        with self.app.app_context():
            server = db.session.get(MediaServer, self.server_id)
            client = self.make_sync_client(server)
            client.list_users()
            assert client.remote_errors == remote_errors

    def join(self):
        response = self.http.post(
            "/invitation/process",
            data={
                "code": CODE,
                "username": GUEST,
                "email": GUEST_EMAIL,
                "password": GUEST_PASSWORD,
                "confirm_password": GUEST_PASSWORD,
            },
        )
        assert response.status_code == 302, response.get_data(as_text=True)

    def make_sync_client(self, server):
        return get_client_for_media_server(server)

    def make_guest_row_old(self):
        """Only Plex has a minimum age for a row that the sync prunes."""

    def guest_rows(self):
        db.session.expire_all()
        column = getattr(User, self.key_column)
        return (
            User.query.filter(User.server_id == self.server_id, column == self.key())
            .order_by(User.id)
            .all()
        )

    def all_rows(self):
        db.session.expire_all()
        return User.query.filter_by(server_id=self.server_id).all()


class _JellyfinWorld(_World):
    server_type = "jellyfin"

    def make_server(self):
        self.remote = {"jf-admin": {"Id": "jf-admin", "Name": "admin", "Policy": {}}}
        world = self

        def create_user(_client, username, _password):
            user_id = f"jf-{len(world.remote) + 1}"
            world.remote[user_id] = {"Id": user_id, "Name": username, "Policy": {}}
            return user_id

        def get(_client, path, **_kwargs):
            if path == "/Users":
                answer = [dict(user) for user in world.remote.values()]
                world._run("during_fetch")
                return SimpleNamespace(json=lambda: answer)
            return SimpleNamespace(json=lambda: world.remote[path.rsplit("/", 1)[1]])

        def set_policy(_client, user_id, policy):
            # The last remote call of the join. The row comes after it.
            world.remote[user_id]["Policy"] = policy
            world._run("before_row")

        patch = self.monkeypatch.setattr
        patch(JellyfinClient, "create_user", create_user)
        patch(JellyfinClient, "get", get)
        patch(JellyfinClient, "set_policy", set_policy)
        patch(JellyfinClient, "_set_specific_folders", lambda *_a: None)
        return MediaServer(
            name="jf", server_type="jellyfin", url="http://jf.local", api_key="k"
        )

    def key(self):
        return next(u["Id"] for u in self.remote.values() if u["Name"] == GUEST)

    def delete_remote_account(self):
        del self.remote[self.key()]


class _NavidromeWorld(_World):
    server_type = "navidrome"

    def make_server(self):
        self.fake = fake = FakeNavidrome()
        answer_of = fake._answer
        world = self

        def answer(method, path, kwargs):
            result = answer_of(method, path, kwargs)
            if (method, path) == ("GET", "/api/user") and result[0] == 200:
                world._run("during_fetch")
            elif (method, path) == ("POST", "/api/user") and result[0] == 200:
                # Navidrome has the account. The row comes after the last
                # remote call of the join.
                world._run("before_row")
            return result

        fake._answer = answer
        self.monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
        return MediaServer(
            name="nd", server_type="navidrome", url=URL, api_key=PASSWORD
        )

    def key(self):
        return self.fake.user(GUEST)["id"]

    def delete_remote_account(self):
        del self.fake.users[self.key()]


class _PlexWorld(_World):
    """Plex stores the row first and sends the invite after it.

    So for case (a) the guest has access to the server before the join (a
    share that the admin made in Plex), and the hook runs between the delete
    of the old rows and the new row.

    The invite is pending until the guest accepts it: plex.tv does not have
    the guest on its user list before. The join accepts the invite in a
    second thread. ``before_accept`` runs one time in that thread, before
    the accept. With ``accept_works = False`` the invite stays pending.
    """

    server_type = "plex"
    key_column = "email"
    machine = "machine-1"

    def make_server(self):
        self.remote = [self._plex_user("friend@example.com", "friend")]
        self.pending = []
        self.pending_calls = 0
        self.user_calls = 0
        self.before_invite = None
        self.before_pending = None
        self.pending_error = None
        self.before_accept = None
        self.accept_works = True
        world = self

        class Account:
            email = GUEST_EMAIL
            username = GUEST

            def __init__(self, token):
                self.token = token

        class ThreadThatRunsNow:
            def __init__(self, target, args=(), **_kwargs):
                self.run = lambda: target(*args)

            def start(self):
                self.run()

        def invite_user(email, _code, _user_id, _server):
            world._run("before_invite")
            if all(user.email != email for user in world.remote):
                world.pending.append(world.invite(email))

        def post_join_setup(*_args):
            world._run("before_accept")
            if world.accept_works:
                world.accept()

        def expiry(invitation, server_id=None):
            world._run("before_row")
            return calculate_user_expiry(invitation, server_id)

        from app.services import expiry as expiry_service

        calculate_user_expiry = expiry_service.calculate_user_expiry
        patch = self.monkeypatch.setattr
        patch(expiry_service, "calculate_user_expiry", expiry)
        patch(plex_service, "MyPlexAccount", Account)
        patch(plex_service, "_invite_user", invite_user)
        patch(plex_service, "_post_join_setup", post_join_setup)
        patch(plex_service.threading, "Thread", ThreadThatRunsNow)
        patch(plex_service, "notify", lambda *_a, **_kw: None)
        patch(PlexClient, "_get_library_access_by_user", lambda *_a: {})
        return MediaServer(
            name="plex", server_type="plex", url="http://plex.local", api_key="k"
        )

    def _plex_user(self, email, title):
        share = SimpleNamespace(machineIdentifier=self.machine, allLibraries=True)
        return SimpleNamespace(email=email, title=title, thumb=None, servers=[share])

    def invite(self, email, *, machines=None, home=False):
        """A pending invite that the admin sent, as plexapi gives it."""
        machines = [self.machine] if machines is None else machines
        shares = [SimpleNamespace(machineIdentifier=machine) for machine in machines]
        return SimpleNamespace(email=email, username="", home=home, servers=shares)

    def accept(self):
        self.pending[:] = [i for i in self.pending if i.email != GUEST_EMAIL]
        self.share_with_guest()

    def share_with_guest(self):
        if all(user.email != GUEST_EMAIL for user in self.remote):
            self.remote.append(self._plex_user(GUEST_EMAIL, GUEST))

    def make_sync_client(self, server):
        world = self

        def users():
            world.user_calls += 1
            answer = list(world.remote)
            world._run("during_fetch")
            return answer

        def pending_invites(includeSent=True, includeReceived=True):
            # Only the invites that the admin sent are of interest.
            assert (includeSent, includeReceived) == (True, False)
            world.pending_calls += 1
            world._run("before_pending")
            if world.pending_error:
                raise world.pending_error
            return list(world.pending)

        client = PlexClient(media_server=server)
        client._admin = SimpleNamespace(users=users, pendingInvites=pending_invites)
        client._server = SimpleNamespace(machineIdentifier=self.machine)
        return client

    def join(self):
        plex_service.handle_oauth_token(self.app, "guest-oauth-token", CODE)

    def make_guest_row_old(self):
        """Give the row of the guest an age of 11 minutes.

        The sync does not prune a Plex row of the last 10 minutes.
        """
        old = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=11)
        User.query.filter_by(server_id=self.server_id, email=GUEST_EMAIL).update(
            {"created_at": old.replace(tzinfo=None)}
        )
        db.session.commit()

    def key(self):
        return GUEST_EMAIL

    def delete_remote_account(self):
        self.remote[:] = [user for user in self.remote if user.email != GUEST_EMAIL]
        self.pending[:] = [i for i in self.pending if i.email != GUEST_EMAIL]


_WORLDS = {
    world.server_type: world for world in (_JellyfinWorld, _PlexWorld, _NavidromeWorld)
}


@pytest.fixture(params=sorted(_WORLDS))
def world(request, app, client, session, monkeypatch, clear_media_caches):
    return _WORLDS[request.param](app, client, monkeypatch)


def _usage_user_ids(world):
    rows = db.session.execute(
        invitation_users.select().where(
            invitation_users.c.invite_id == world.invitation_id
        )
    ).all()
    return [row.user_id for row in rows]


def _assert_row_of_the_join(row):
    assert row.code == CODE
    assert row.username == GUEST
    assert row.email == GUEST_EMAIL
    # The invitation gives 30 days.
    days = (row.expires - datetime.datetime.now()).days
    assert 27 <= days <= 30


# ─── (a) the sync finds the account before the join stores its row ──────────


def test_sync_between_account_and_row_gives_one_row(world):
    if world.server_type == "plex":
        world.share_with_guest()
    # A limited invitation links the accounts of its guest. This account on
    # another server has the identity that the new row must get.
    identity = Identity(primary_email=GUEST_EMAIL, primary_username=GUEST)
    other = MediaServer(name="o", server_type="emby", url="http://o", api_key="k")
    db.session.add_all([identity, other])
    db.session.flush()
    db.session.add(
        User(
            token="other-1",
            username=GUEST + "-other",
            email="other@example.com",
            code=CODE,
            server_id=other.id,
            identity_id=identity.id,
        )
    )
    db.session.commit()
    identity_id = identity.id
    synced = []
    world.before_row = lambda: synced.append(world.sync())

    world.join()

    assert synced, "the sync did not run between the account and the row"
    rows = world.guest_rows()
    assert len(rows) == 1, [(r.id, r.code, r.expires) for r in rows]
    _assert_row_of_the_join(rows[0])
    assert _usage_user_ids(world) == [rows[0].id]
    if world.server_type != "navidrome":  # its join does not link identities
        assert rows[0].identity_id == identity_id

    # The next sync finds the same row and changes nothing of the join.
    row_id, expires = rows[0].id, rows[0].expires
    world.sync()
    rows = world.guest_rows()
    assert [(r.id, r.code, r.expires) for r in rows] == [(row_id, CODE, expires)]
    assert len(world.all_rows()) == 2  # the guest and the user from before


# ─── (b) the sync has an old user list and finds the row of the join ────────


def test_sync_with_an_old_user_list_keeps_the_row_of_the_join(world):
    world.sync()  # the user from before has a row
    joined = {}

    def join_and_edit():
        world.join()
        # The admin adds notes, and the accounts of the guest are linked.
        with world.app.app_context():
            (row,) = world.guest_rows()
            identity = Identity(primary_email=GUEST_EMAIL, primary_username=GUEST)
            db.session.add(identity)
            db.session.flush()
            row.notes = "pays in March"
            row.identity_id = identity.id
            db.session.commit()
            joined.update(id=row.id, expires=row.expires, identity=identity.id)

    world.during_fetch = join_and_edit

    world.sync()

    assert joined, "the join did not run during the fetch"
    rows = world.guest_rows()
    assert [r.id for r in rows] == [joined["id"]]
    _assert_row_of_the_join(rows[0])
    assert rows[0].expires == joined["expires"]
    assert rows[0].notes == "pays in March"
    assert rows[0].identity_id == joined["identity"]
    assert _usage_user_ids(world) == [joined["id"]]

    # The next sync has a new list with the guest: the row stays as it is.
    world.sync()
    rows = world.guest_rows()
    assert [(r.id, r.code, r.expires) for r in rows] == [
        (joined["id"], CODE, joined["expires"])
    ]


def test_user_deleted_on_the_server_is_pruned(world):
    world.join()
    world.sync()
    assert len(world.guest_rows()) == 1
    key = world.key()
    column = getattr(User, world.key_column)

    world.delete_remote_account()
    world.make_guest_row_old()
    world.sync()

    assert (
        User.query.filter(User.server_id == world.server_id, column == key).all() == []
    )
    assert len(world.all_rows()) == 1  # the user from before


def test_row_stored_during_the_fetch_is_pruned_by_the_next_sync(world):
    """The row is new to the sync that runs. The next sync decides."""
    world.sync()
    key = []

    def join_then_delete_the_account():
        world.join()
        key.append(world.key())
        world.delete_remote_account()

    world.during_fetch = join_then_delete_the_account
    world.sync()
    column = getattr(User, world.key_column)
    stored = User.query.filter(User.server_id == world.server_id, column == key[0])
    assert stored.count() == 1

    world.make_guest_row_old()
    world.sync()

    db.session.expire_all()
    assert stored.count() == 0


# ─── Plex: a sync between the row and the accept of the invite ──────────────


def test_plex_sync_before_the_invite_is_accepted_keeps_the_row(
    app, client, session, monkeypatch, clear_media_caches
):
    """The join stored the row and sent the invite. plex.tv lists the guest
    only after the accept, which a second thread does."""
    world = _PlexWorld(app, client, monkeypatch)
    world.sync()  # the user from before has a row
    synced = []
    world.before_accept = lambda: synced.append(world.sync())

    world.join()

    assert synced, "the sync did not run between the row and the accept"
    rows = world.guest_rows()
    assert len(rows) == 1
    _assert_row_of_the_join(rows[0])
    assert _usage_user_ids(world) == [rows[0].id]

    # The invite is accepted now. The next sync finds the same row.
    row_id, expires = rows[0].id, rows[0].expires
    world.sync()
    rows = world.guest_rows()
    assert [(r.id, r.code, r.expires) for r in rows] == [(row_id, CODE, expires)]


def test_plex_sync_between_the_row_and_the_invite_keeps_the_row(
    app, client, session, monkeypatch, clear_media_caches
):
    """The row is stored. plex.tv has no invite and no user for it yet."""
    world = _PlexWorld(app, client, monkeypatch)
    world.sync()
    synced = []
    world.before_invite = lambda: synced.append(world.sync())

    world.join()

    assert synced, "the sync did not run between the row and the invite"
    rows = world.guest_rows()
    assert len(rows) == 1
    _assert_row_of_the_join(rows[0])
    assert _usage_user_ids(world) == [rows[0].id]
    # The row is new: the sync did not ask plex.tv about it.
    assert world.pending_calls == 0


def test_plex_guest_who_accepts_during_the_sync_keeps_the_row(
    app, client, session, monkeypatch, clear_media_caches
):
    """The guest accepts after the sync read the users and before it reads
    the invites: the guest is on neither list."""
    world = _PlexWorld(app, client, monkeypatch)
    world.sync()
    world.accept_works = False  # the accept of the join did not arrive
    world.join()
    world.make_guest_row_old()
    (row,) = world.guest_rows()
    row_id, expires = row.id, row.expires
    world.user_calls = 0
    world.before_pending = world.accept  # the guest uses the link in the e-mail

    world.sync()

    rows = world.guest_rows()
    assert [(r.id, r.code, r.expires) for r in rows] == [(row_id, CODE, expires)]
    # The user list is read a second time, from plex.tv.
    assert world.user_calls == 2
    world.sync()
    rows = world.guest_rows()
    assert [(r.id, r.code, r.expires) for r in rows] == [(row_id, CODE, expires)]


# ─── The shared steps, with two real connections to the SQLite file ─────────


@pytest.fixture
def server(session):
    row = MediaServer(
        name="fake", server_type="jellyfin", url="http://fake.local", api_key="k"
    )
    session.add(row)
    session.commit()
    return row


def _write_lock_is_free() -> bool:
    """Try to take the write lock from a second connection, without waiting."""
    conn = sqlite3.connect(db.engine.url.database, timeout=0)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


def _second_connection_adds_user(server_id, token):
    conn = sqlite3.connect(db.engine.url.database, timeout=0)
    try:
        conn.execute(
            "INSERT INTO user (token, username, email, code, server_id, is_disabled,"
            " is_ldap_user) VALUES (?, 'guest', 'g@example.com', ?, ?, 0, 0)",
            (token, CODE, server_id),
        )
        conn.commit()
    finally:
        conn.close()


class _LockProbeClient(FakeClient):
    """Records if a second connection can write at each step of the sync."""

    def __init__(self, server, remote):
        super().__init__(server, remote)
        self.lock_free = []
        self.on_fetch = None

    def _fetch_remote_users(self):
        self.lock_free.append(("fetch", _write_lock_is_free()))
        if self.on_fetch:
            self.on_fetch()
        return super()._fetch_remote_users()

    def _user_sync_context(self, remote_users):
        self.lock_free.append(("context", _write_lock_is_free()))
        return super()._user_sync_context(remote_users)

    def _prepare_user_match(self, known_users, remote_users):
        # The stored rows are loaded. No other writer may change them now.
        self.lock_free.append(("match", _write_lock_is_free()))
        self.matched = {row.token for row in known_users}
        return known_users


def test_sync_reads_the_stored_rows_with_the_write_lock(session, server):
    """A join in another process cannot add its row between read and write."""
    server_id = server.id
    client = _LockProbeClient(server, {"a": {"name": "A"}, "new": {"name": "New"}})
    # A second connection stores a row after the fetch started.
    client.on_fetch = lambda: _second_connection_adds_user(server_id, "new")

    client.list_users()

    # The remote calls run with no write open. The rows are read with it.
    assert client.lock_free == [("fetch", True), ("context", True), ("match", False)]
    assert client.matched == {"new"}
    db.session.expire_all()
    rows = User.query.filter_by(server_id=server_id, token="new").all()
    assert [row.code for row in rows] == [CODE]
    assert _write_lock_is_free()


def test_join_looks_for_a_row_of_the_sync_with_the_write_lock(session, server):
    client = FakeClient(server)

    row = client.store_joined_user(
        {
            "token": "t1",
            "username": "u",
            "email": "",
            "code": CODE,
            "server_id": server.id,
        }
    )

    # No sync in another process can add a row for "t1" before the commit.
    assert not _write_lock_is_free()
    db.session.commit()
    assert _write_lock_is_free()
    assert row.id is not None


def test_join_in_a_second_thread_waits_for_the_sync_and_takes_its_row(
    app, session, server
):
    """The sync holds the write lock. The join stores its row after it."""
    server_id = server.id
    sync_has_the_lock = threading.Event()
    join_started = threading.Event()
    errors = []

    class Client(FakeClient):
        def _apply_remote_user(self, user, remote_user, context):
            # The sync added its row for "t1" and did not commit yet.
            sync_has_the_lock.set()
            assert join_started.wait(30)
            super()._apply_remote_user(user, remote_user, context)

    def sync():
        try:
            with app.app_context():
                row = db.session.get(MediaServer, server_id)
                Client(row, {"t1": {"name": "guest"}}).list_users()
        except Exception as exc:  # pragma: no cover - the assert below reports it
            errors.append(exc)

    thread = threading.Thread(target=sync)
    thread.start()
    try:
        assert sync_has_the_lock.wait(30)
        expires = datetime.datetime(2030, 1, 2, 3, 4, 5)  # noqa: DTZ001
        join_started.set()
        # This call waits in SQLite until the sync commits.
        row = FakeClient(server).store_joined_user(
            {
                "token": "t1",
                "username": "guest",
                "email": "g@example.com",
                "code": CODE,
                "expires": expires,
                "server_id": server_id,
            }
        )
        db.session.commit()
    finally:
        join_started.set()
        thread.join(60)

    assert errors == []
    db.session.expire_all()
    rows = User.query.filter_by(server_id=server_id, token="t1").all()
    assert [(r.id, r.code, r.expires) for r in rows] == [(row.id, CODE, expires)]


def test_sync_in_a_second_thread_keeps_a_row_stored_during_its_fetch(
    app, session, server
):
    server_id = server.id
    session.add(
        User(token="a", username="a", email="", code="empty", server_id=server_id)
    )
    session.commit()
    fetched = threading.Event()
    row_stored = threading.Event()
    errors = []

    class Client(FakeClient):
        def _fetch_remote_users(self):
            answer = super()._fetch_remote_users()
            fetched.set()
            assert row_stored.wait(30)
            return answer

    def sync():
        try:
            with app.app_context():
                row = db.session.get(MediaServer, server_id)
                Client(row, {"a": {"name": "a"}}).list_users()
        except Exception as exc:  # pragma: no cover - the assert below reports it
            errors.append(exc)

    thread = threading.Thread(target=sync)
    thread.start()
    try:
        assert fetched.wait(30)
        expires = datetime.datetime(2030, 1, 2, 3, 4, 5)  # noqa: DTZ001
        row = FakeClient(server).store_joined_user(
            {
                "token": "t1",
                "username": "guest",
                "email": "g@example.com",
                "code": CODE,
                "expires": expires,
                "server_id": server_id,
            }
        )
        db.session.commit()
        row_id = row.id
    finally:
        row_stored.set()
        thread.join(60)

    assert errors == []
    db.session.expire_all()
    rows = User.query.filter_by(server_id=server_id, token="t1").all()
    assert [(r.id, r.code, r.expires) for r in rows] == [(row_id, CODE, expires)]


# ─── The cost of the sync and of the join ───────────────────────────────────


def _statements(run):
    seen = []

    def record(_conn, _cursor, statement, *_args):
        seen.append(statement)

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        run()
    finally:
        event.remove(db.engine, "before_cursor_execute", record)
    return seen


@pytest.mark.parametrize("users", [3, 60])
def test_number_of_queries_does_not_grow_with_the_users(session, server, users):
    server_id = server.id
    tokens = [f"u{n}" for n in range(users)]
    for token in tokens:
        session.add(
            User(
                token=token, username=token, email="", code="empty", server_id=server_id
            )
        )
    session.commit()
    remote = {token: {"name": token} for token in tokens}
    FakeClient(server, remote).list_users()  # stores the notes of the fake
    db.session.commit()
    client = FakeClient(server, remote)
    joining = FakeClient(server)

    sync = _statements(client.list_users)
    join = _statements(
        lambda: joining.store_joined_user(
            {
                "token": "t",
                "username": "g",
                "email": "",
                "code": CODE,
                "server_id": server_id,
            }
        )
    )
    db.session.rollback()

    # The ids before the fetch, the left out accounts before and after the
    # lock, the lock, the rows, and the rows to return.
    assert len(sync) == 6, sync
    # The lock, the left out accounts and the lookup of a row of the sync.
    assert len(join) == 3, join
