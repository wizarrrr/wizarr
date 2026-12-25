"""An invitation for a number of people (#487): one link, for example 5 joins.

Each person takes one place, on one server or on many. The joins go through
the real clients; only their requests to the media servers are fakes.
"""

import datetime
import hashlib
import threading

import pytest
from sqlalchemy.exc import OperationalError

from app.extensions import db
from app.models import (
    Identity,
    Invitation,
    LDAPConfiguration,
    MediaServer,
    Settings,
    User,
    invitation_places,
)
from app.services import browser_id, invites
from app.services.ldap.invitation_ldap import InvitationLDAPHandler
from app.services.media import client_base

PASSWORD = "Invitee-Pass1"
FULL = b"already been used"
BUSY = b"This invitation is being used right now"
TAKEN = "This username is already taken. Choose another username."
FORM_SERVERS = [
    "jellyfin",
    "emby",
    "audiobookshelf",
    "kavita",
    "komga",
    "romm",
    "navidrome",
    "drop",
    "cwng",
]


class _Policy:
    def json(self):
        return {"Policy": {}}


class FakeServers:
    """The media servers behind the real clients.

    The servers in ``down`` refuse each account. ``during_next`` runs one
    time, while the next account is made.
    """

    def __init__(self):
        self.accounts: list[tuple[str, str]] = []
        self.down: set[str] = set()
        self.during_next = None

    def make_account(self, server_type, username):
        hook, self.during_next = self.during_next, None
        if hook:
            hook()
        if server_type in self.down:
            raise RuntimeError("The media server is down")
        self.accounts.append((server_type, username))
        return f"{server_type}-{username}"

    def names(self, server_type):
        return [name for kind, name in self.accounts if kind == server_type]


@pytest.fixture
def servers(monkeypatch):
    fake = FakeServers()

    def nothing(self, *args, **kwargs):
        return None

    for kind in FORM_SERVERS:
        client = client_base.CLIENTS[kind]

        def create_user(self, username, *args, _kind=kind, **kwargs):
            return fake.make_account(_kind, username)

        def create_navidrome(self, username, *args, **kwargs):
            return {"id": fake.make_account("navidrome", username)}

        if kind == "navidrome":
            monkeypatch.setattr(client, "_create_invited_account", create_navidrome)
        else:
            monkeypatch.setattr(client, "create_user", create_user)
        for name in ("_set_specific_folders", "set_policy", "apply_invite_libraries"):
            if hasattr(client, name):
                monkeypatch.setattr(client, name, nothing)
        if hasattr(client, "_set_library_access"):
            monkeypatch.setattr(client, "_set_library_access", nothing)
        if kind in ("jellyfin", "emby"):
            monkeypatch.setattr(client, "get", lambda self, *a, **k: _Policy())
    monkeypatch.setattr(client_base, "notify", lambda *args, **kwargs: None)
    return fake


def _invitation(session, code, max_people, server_types=("jellyfin",), **fields):
    invitation = Invitation(
        code=code, used=False, unlimited=False, max_people=max_people, **fields
    )
    for server_type in server_types:
        invitation.servers.append(
            MediaServer(
                name=server_type.title(),
                server_type=server_type,
                url=f"http://{server_type}.local",
                api_key="key",
            )
        )
    session.add(invitation)
    session.commit()
    return invitation


def _join(browser, code, name, email=None):
    return browser.post(
        "/invitation/process",
        data={
            "code": code,
            "username": name,
            "email": f"{name}@example.com" if email is None else email,
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )


def _used(invitation):
    """The number of used places, as the admin sees it."""
    db.session.expire_all()
    return invites.places_used([invitation]).get(invitation.id, 0)


def _places(invitation):
    """The rows of the places, in the order of the usernames."""
    db.session.expire_all()
    return db.session.execute(
        db.select(invitation_places)
        .where(invitation_places.c.invite_id == invitation.id)
        .order_by(invitation_places.c.username)
    ).all()


def _hash_of(browser):
    """The form in which a place stores the id of this browser."""
    cookie = browser.get_cookie(browser_id.COOKIE)
    return hashlib.sha256(cookie.value.encode()).hexdigest()


def _reserve(session, invitation, name, *, browser="none", hours_ago=0):
    """A reservation of a request that died."""
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    session.execute(
        invitation_places.insert().values(
            id=f"dead-{name}",
            invite_id=invitation.id,
            username=name,
            browser=browser,
            claimed_at=now - datetime.timedelta(hours=hours_ago),
            servers_done=[],
        )
    )
    session.commit()


def _in_other_thread(request):
    """Run a request in another thread, as gunicorn does, and return it."""
    responses = []
    thread = threading.Thread(target=lambda: responses.append(request()))
    thread.start()
    thread.join(timeout=60)
    assert responses
    return responses[0]


def _user(server_type, name):
    return (
        User.query.join(MediaServer)
        .filter(MediaServer.server_type == server_type, User.username == name)
        .one()
    )


# ─── The number of people ───────────────────────────────────────────────────


@pytest.mark.parametrize("server_type", FORM_SERVERS)
def test_the_number_of_people_can_join_and_no_more(app, session, servers, server_type):
    invitation = _invitation(session, "PEOPLE01", 2, (server_type,))

    assert _join(app.test_client(), "PEOPLE01", "alice").status_code == 302
    assert _used(invitation) == 1
    assert invitation.used is False
    assert _join(app.test_client(), "PEOPLE01", "bobby").status_code == 302
    assert _used(invitation) == 2
    assert invitation.used is True
    refused = _join(app.test_client(), "PEOPLE01", "carol")

    assert refused.status_code == 404
    assert FULL in refused.data
    assert servers.names(server_type) == ["alice", "bobby"]
    assert sorted(user.username for user in invitation.users) == ["alice", "bobby"]
    # The first person, as for an unlimited invitation.
    assert invitation.used_by.username == "alice"


def test_one_person_on_three_servers_takes_one_place(app, session, servers):
    kinds = ("jellyfin", "audiobookshelf", "kavita")
    invitation = _invitation(session, "PEOPLE02", 2, kinds)

    assert _join(app.test_client(), "PEOPLE02", "alice").status_code == 302
    assert _used(invitation) == 1
    # The invitation is full after the first account of the last person. This
    # person gets the other servers too.
    assert _join(app.test_client(), "PEOPLE02", "bobby").status_code == 302
    assert _used(invitation) == 2

    for kind in kinds:
        assert servers.names(kind) == ["alice", "bobby"]
    assert _join(app.test_client(), "PEOPLE02", "carol").status_code == 404


def test_a_full_invitation_answers_like_a_used_one(app, session, servers):
    _invitation(session, "PEOPLE04", 2)
    session.add(Invitation(code="ONEUSED1", used=True, unlimited=False))
    session.commit()
    for name in ("alice", "bobby"):
        _join(app.test_client(), "PEOPLE04", name)

    for path in ("/j/{}", "/join?code={}"):
        full = app.test_client().get(path.format("PEOPLE04"))
        used = app.test_client().get(path.format("ONEUSED1"))
        assert full.status_code == used.status_code == 404
        assert full.data.replace(b"PEOPLE04", b"ONEUSED1") == used.data
    full = _join(app.test_client(), "PEOPLE04", "carol")
    used = _join(app.test_client(), "ONEUSED1", "carol")
    assert (full.status_code, full.data) == (used.status_code, used.data)


# ─── The same person again ──────────────────────────────────────────────────


def test_a_retry_after_a_failure_takes_no_second_place(app, session, servers):
    invitation = _invitation(session, "RETRY001", 2, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    assert _join(browser, "RETRY001", "alice").status_code == 302
    assert _used(invitation) == 1

    servers.down = set()
    assert _join(browser, "RETRY001", "alice").status_code == 302

    assert _used(invitation) == 1
    assert servers.names("jellyfin") == ["alice"]
    assert servers.names("kavita") == ["alice"]


def test_the_last_person_can_finish_when_the_invitation_is_full(app, session, servers):
    invitation = _invitation(session, "RETRY002", 2, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "RETRY002", "alice")
    servers.down = set()
    _join(app.test_client(), "RETRY002", "bobby")
    assert _used(invitation) == 2

    # Full for each other browser, but not for the browser of this person.
    assert app.test_client().get("/j/RETRY002").status_code == 404
    assert browser.get("/j/RETRY002").status_code == 200
    assert _join(browser, "RETRY002", "alice").status_code == 302

    assert _used(invitation) == 2
    assert servers.names("kavita") == ["bobby", "alice"]
    assert browser.get("/j/RETRY002").status_code == 404


def test_the_pre_wizard_stays_open_for_the_last_person(app, session, servers):
    from app.services.invite_code_manager import InviteCodeManager

    _invitation(session, "RETRY003", 2, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "RETRY003", "alice")
    _join(app.test_client(), "RETRY003", "bobby")

    with browser:
        browser.get("/health")
        assert InviteCodeManager.validate_invite_code("RETRY003")[0] is True
    with app.test_client() as stranger:
        stranger.get("/health")
        assert InviteCodeManager.validate_invite_code("RETRY003")[0] is False


def test_a_join_continues_in_the_same_browser(app, session, servers):
    """The place belongs to the browser that took it."""
    invitation = _invitation(session, "OTHER001", 3, ("jellyfin", "kavita"))
    servers.down = {"kavita"}
    _join(app.test_client(), "OTHER001", "alice")
    servers.down = set()

    for name, email in (
        ("alice", "alice@example.com"),
        ("dave", " ALICE@example.com "),
    ):
        response = _join(app.test_client(), "OTHER001", name, email)
        assert response.status_code == 200
        assert b"e-mail address has already been used" in response.data

    assert servers.names("kavita") == []
    assert servers.names("jellyfin") == ["alice"]
    assert _used(invitation) == 1


def test_another_person_in_the_same_browser_gets_a_place(app, session, servers):
    invitation = _invitation(session, "OTHER002", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "OTHER002", "alice")
    servers.down = set()

    assert _join(browser, "OTHER002", "bobby").status_code == 302

    assert _used(invitation) == 2
    assert servers.names("jellyfin") == ["alice", "bobby"]
    assert servers.names("kavita") == ["bobby"]


def test_a_person_who_joined_cannot_join_again(app, session, servers):
    """Also after the admin deleted the guest: the place stays used."""
    invitation = _invitation(session, "AGAIN001", 3)
    browser = app.test_client()
    _join(browser, "AGAIN001", "alice")
    session.delete(_user("jellyfin", "alice"))
    session.commit()

    assert _used(invitation) == 1
    for again in (browser, app.test_client()):
        assert FULL in _join(again, "AGAIN001", "alice").data
    assert servers.names("jellyfin") == ["alice"]
    assert _used(invitation) == 1

    _join(app.test_client(), "AGAIN001", "bobby")
    _join(app.test_client(), "AGAIN001", "carol")
    assert _join(app.test_client(), "AGAIN001", "david").status_code == 404
    assert servers.names("jellyfin") == ["alice", "bobby", "carol"]


def test_a_failed_join_of_another_person_keeps_the_place_of_the_browser(
    app, session, servers
):
    """Two people can share one browser, for example on a family tablet."""
    invitation = _invitation(session, "OTHER003", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "OTHER003", "alice")
    servers.down = {"jellyfin", "kavita"}
    assert _join(browser, "OTHER003", "bobby").status_code == 200
    servers.down = set()

    assert _join(browser, "OTHER003", "alice").status_code == 302

    assert servers.names("kavita") == ["alice"]
    assert _used(invitation) == 1


def test_a_place_of_a_deleted_invitation_opens_no_other_invitation(
    app, session, servers
):
    invitation = _invitation(session, "AGAIN002", 2, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "AGAIN002", "alice")
    session.delete(invitation)
    session.commit()
    assert (
        session.execute(db.text("SELECT count(*) FROM invitation_place")).scalar() == 0
    )
    servers.down = set()
    second = _invitation(session, "AGAIN003", 2, ("audiobookshelf",))
    for name in ("bobby", "carol"):
        _join(app.test_client(), "AGAIN003", name)

    assert _used(second) == 2
    assert browser.get("/j/AGAIN003").status_code == 404


# ─── People at the same time ────────────────────────────────────────────────


def test_two_people_can_join_at_the_same_time(app, session, servers):
    invitation = _invitation(session, "SAME0001", 2)
    others = []

    def bobby_and_carol_join():
        # Alice holds a place and has no account yet. One place is left.
        servers.during_next = lambda: others.append(
            _in_other_thread(lambda: _join(app.test_client(), "SAME0001", "carol"))
        )
        others.append(
            _in_other_thread(lambda: _join(app.test_client(), "SAME0001", "bobby"))
        )

    servers.during_next = bobby_and_carol_join
    alice = _join(app.test_client(), "SAME0001", "alice")

    carol, bobby = others
    assert (alice.status_code, bobby.status_code) == (302, 302)
    assert carol.status_code == 200
    assert BUSY in carol.data
    assert sorted(servers.names("jellyfin")) == ["alice", "bobby"]
    assert _used(invitation) == 2
    assert invitation.used is True


def test_two_requests_of_one_person_take_one_place(app, session, servers):
    invitation = _invitation(session, "SAME0002", 5, ("jellyfin", "kavita"))
    second = []
    servers.during_next = lambda: second.append(
        _in_other_thread(lambda: _join(app.test_client(), "SAME0002", "alice"))
    )

    assert _join(app.test_client(), "SAME0002", "alice").status_code == 302

    assert BUSY in second[0].data
    assert _used(invitation) == 1
    assert servers.names("jellyfin") == servers.names("kavita") == ["alice"]


def test_a_failed_join_gives_the_place_back(app, session, servers):
    invitation = _invitation(session, "BACK0001", 2, ("jellyfin", "kavita"))
    servers.down = {"jellyfin", "kavita"}
    for name in ("alice", "bobby", "carol"):
        assert _join(app.test_client(), "BACK0001", name).status_code == 200
    assert _used(invitation) == 0
    assert (
        session.execute(db.text("SELECT count(*) FROM invitation_place")).scalar() == 0
    )

    servers.down = set()
    for name in ("alice", "bobby"):
        assert _join(app.test_client(), "BACK0001", name).status_code == 302
    assert _used(invitation) == 2


def test_a_form_with_an_error_takes_no_place(app, session, servers):
    invitation = _invitation(session, "BACK0002", 2)

    response = app.test_client().post("/invitation/process", data={"code": "BACK0002"})

    assert response.status_code == 200
    assert _used(invitation) == 0
    assert (
        session.execute(db.text("SELECT count(*) FROM invitation_place")).scalar() == 0
    )


def _claim(app, invitation, name):
    """Claim a place in a request of its own, as one browser does."""
    with app.test_request_context():
        return invites.claim_invitation(
            invitation,
            [server.id for server in invitation.servers],
            invites.Guest.of(name, f"{name}@example.com"),
        )


def test_the_reservation_of_a_request_that_died_ends(app, session, servers):
    invitation = _invitation(session, "DEAD0001", 2)
    assert _claim(app, invitation, "alice") is not None
    assert _claim(app, invitation, "bobby") is not None
    assert BUSY in _join(app.test_client(), "DEAD0001", "carol").data

    minutes = invites.INVITATION_CLAIM_TIMEOUT + datetime.timedelta(minutes=1)
    old = datetime.datetime.now(datetime.UTC).replace(tzinfo=None) - minutes
    session.execute(
        db.text("UPDATE invitation_place SET claimed_at = :old"),
        {"old": old.strftime("%Y-%m-%d %H:%M:%S.%f")},
    )
    session.commit()

    # The person of a dead request can try again, and so can other people.
    for name in ("carol", "alice"):
        assert _join(app.test_client(), "DEAD0001", name).status_code == 302
    assert _join(app.test_client(), "DEAD0001", "david").status_code == 404
    assert _used(invitation) == 2


def test_a_late_release_keeps_the_claim_of_the_next_request(app, session):
    invitation = _invitation(session, "DEAD0002", 2)
    server_ids = [invitation.servers[0].id]
    guest = invites.Guest.of("alice", "alice@example.com")
    with app.test_request_context():
        first = invites.claim_invitation(invitation, server_ids, guest)
        long_ago = first - datetime.timedelta(minutes=11)
        session.execute(
            db.text("UPDATE invitation_place SET claimed_at = :old"),
            {"old": long_ago.strftime("%Y-%m-%d %H:%M:%S.%f")},
        )
        session.commit()
        second = invites.claim_invitation(invitation, server_ids, guest)
        assert second is not None

        invites.release_invitation(invitation, server_ids, long_ago)

        assert invites.claim_invitation(invitation, server_ids, guest) is None
        invites.release_invitation(invitation, server_ids, second)
        assert invites.claim_invitation(invitation, server_ids, guest) is not None


# ─── Two people are never one person ────────────────────────────────────────


def test_each_person_has_an_own_identity(app, session, servers):
    _invitation(session, "LINK0001", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "LINK0001", "alice")
    servers.down = set()
    identity = Identity(primary_username="alice", primary_email="alice@example.com")
    alice = _user("jellyfin", "alice")
    alice.identity = identity
    session.add(identity)
    session.commit()
    identity_id = identity.id

    _join(app.test_client(), "LINK0001", "bobby")
    _join(browser, "LINK0001", "alice")

    db.session.expire_all()
    for kind in ("jellyfin", "kavita"):
        assert _user(kind, "alice").identity_id == identity_id
        assert _user(kind, "bobby").identity_id is None


# ─── Guests without an e-mail (the "Email on the join form" setting) ────────

NO_EMAIL_SERVERS = [kind for kind in FORM_SERVERS if kind not in ("komga", "drop")]
NO_EMAIL = pytest.mark.parametrize("email", [None, ""], ids=["none", "empty"])


def _join_email(session, value):
    session.add(Settings(key="join_email", value=value))
    session.commit()


@pytest.fixture
def no_email(session):
    _join_email(session, "optional")


def _identities(name):
    """The identities of the accounts with this username."""
    db.session.expire_all()
    return {user.identity_id for user in User.query.filter_by(username=name)}


def _process(app, code, name, email):
    """A join through InvitationManager, in a browser of its own."""
    from app.services.invitation_manager import InvitationManager

    with app.test_request_context():
        return InvitationManager.process_invitation(
            code, name, PASSWORD, PASSWORD, email
        )[0]


@pytest.mark.parametrize("kind", NO_EMAIL_SERVERS)
def test_guests_without_an_email_are_different_people(
    app, session, servers, no_email, kind
):
    other = "jellyfin" if kind != "jellyfin" else "emby"
    invitation = _invitation(session, "PEOPLE60", 3, (kind, other))

    for name in ("alice", "bobby"):
        assert _join(app.test_client(), "PEOPLE60", name, "").status_code == 302
    # Only one of the two servers makes an account for carol.
    servers.down = {other}
    assert _join(app.test_client(), "PEOPLE60", "carol", "").status_code == 302

    assert _used(invitation) == 3
    alice, bobby = _identities("alice"), _identities("bobby")
    assert len(alice) == len(bobby) == 1
    assert None not in alice | bobby
    assert alice != bobby
    assert _identities("carol") == {None}
    assert _join(app.test_client(), "PEOPLE60", "david", "").status_code == 404


def test_the_hidden_email_field(app, session, servers):
    _join_email(session, "hidden")
    invitation = _invitation(session, "PEOPLE64", 2, ("jellyfin", "emby"))

    for name in ("alice", "bobby"):
        response = app.test_client().post(
            "/invitation/process",
            data={
                "code": "PEOPLE64",
                "username": name,
                "password": PASSWORD,
                "confirm_password": PASSWORD,
            },
        )
        assert response.status_code == 302

    assert _used(invitation) == 2
    assert [user.email for user in User.query] == [None] * 4
    assert len(_identities("alice")) == len(_identities("bobby")) == 1
    assert _identities("alice") != _identities("bobby")
    assert Identity.query.count() == 2
    full = _join(app.test_client(), "PEOPLE64", "carol", "")
    assert full.status_code == 404
    assert FULL in full.data
    assert len(servers.accounts) == 4


@NO_EMAIL
def test_the_invitation_manager_counts_guests_without_an_email(
    app, session, servers, email
):
    kinds = ("jellyfin", "emby", "kavita")
    invitation = _invitation(session, "MANAGER2", 2, kinds)

    joined = [
        _process(app, "MANAGER2", name, email) for name in ("alice", "bobby", "carol")
    ]

    assert joined == [True, True, False]
    assert len(servers.accounts) == 6
    assert _used(invitation) == 2
    assert None not in _identities("alice") | _identities("bobby")
    assert _identities("alice") != _identities("bobby")
    assert Identity.query.count() == 2


@NO_EMAIL
def test_a_guest_without_email_has_an_own_identity(
    app, session, servers, no_email, email
):
    invitation = _invitation(session, "PEOPLE63", 3, ("jellyfin", "emby"))
    _join(app.test_client(), "PEOPLE63", "alice", "")
    server = invitation.servers[0]
    client = client_base.CLIENTS["jellyfin"](media_server=server)

    user = client._create_user_with_identity_linking(
        {
            "username": "bobby",
            "email": email,
            "token": "bobby",
            "code": "PEOPLE63",
            "server_id": server.id,
        }
    )

    assert user.identity_id is None


@pytest.mark.parametrize(
    ("first", "second"),
    [("", ""), ("alice@example.com", ""), ("", "alice@example.com")],
    ids=["never", "only-first", "only-second"],
)
def test_a_retry_without_an_email_takes_no_second_place(
    app, session, servers, no_email, first, second
):
    invitation = _invitation(session, "PEOPLE61", 3, ("jellyfin", "emby"))
    browser = app.test_client()
    servers.down = {"emby"}
    _join(browser, "PEOPLE61", "alice", first)
    _join(app.test_client(), "PEOPLE61", "bobby", "")
    servers.down = set()

    assert _join(browser, "PEOPLE61", "alice", second).status_code == 302

    assert servers.names("jellyfin") == ["alice", "bobby"]
    assert servers.names("emby") == ["alice"]
    assert _used(invitation) == 2
    if not second:
        # The accounts of the two requests are of one person.
        assert len(_identities("alice")) == 1
        assert None not in _identities("alice")
    assert _identities("bobby") == {None}


def test_each_guest_without_an_email_has_an_own_expiry(app, session, servers, no_email):
    _invitation(session, "PEOPLE65", 2, ("jellyfin", "emby"), duration="30")
    browser = app.test_client()
    servers.down = {"emby"}
    _join(browser, "PEOPLE65", "alice", "")
    servers.down = set()
    alice = _user("jellyfin", "alice")
    alice.expires = alice.expires - datetime.timedelta(days=20)
    alices = alice.expires
    session.commit()

    _join(app.test_client(), "PEOPLE65", "bobby", "")
    _join(browser, "PEOPLE65", "alice", "")

    db.session.expire_all()
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    assert _user("jellyfin", "alice").expires == alices
    for kind in ("jellyfin", "emby"):
        assert (_user(kind, "bobby").expires - now).days in (29, 30)


def test_a_guest_without_an_email_can_choose_another_username(
    app, session, servers, no_email
):
    """The username is the only name of this guest: another person can have it."""
    invitation = _invitation(session, "PEOPLE62", 3, ("jellyfin", "emby"))
    servers.down = {"emby"}
    _join(app.test_client(), "PEOPLE62", "alice", "")
    servers.down = set()
    browser = app.test_client()

    page = _join(browser, "PEOPLE62", "Alice", "")

    text = page.get_data(as_text=True)
    assert TAKEN in text
    assert 'id="join-form"' in text
    assert servers.accounts == [("jellyfin", "alice")]
    assert _used(invitation) == 1
    assert _join(browser, "PEOPLE62", "alice2", "").status_code == 302
    assert _used(invitation) == 2


@pytest.mark.parametrize("same_browser", [True, False])
def test_two_people_cannot_have_one_username(app, session, servers, same_browser):
    """The second person gets the username message."""
    invitation = _invitation(session, "PEOPLE66", 3, ("jellyfin", "emby"))
    browser = app.test_client()
    servers.down = {"emby"}
    _join(browser, "PEOPLE66", "alice", "alice@example.com")
    servers.down = set()

    other = browser if same_browser else app.test_client()
    page = _join(other, "PEOPLE66", "alice", "alison@example.com")

    assert TAKEN in page.get_data(as_text=True)
    assert servers.accounts == [("jellyfin", "alice")]
    assert _used(invitation) == 1


def test_a_retry_cannot_use_the_username_of_another_person(app, session, servers):
    invitation = _invitation(session, "PEOPLE67", 3, ("jellyfin", "emby"))
    browser = app.test_client()
    servers.down = {"emby"}
    _join(browser, "PEOPLE67", "alice")
    _join(app.test_client(), "PEOPLE67", "bobby")
    servers.down = set()

    page = _join(browser, "PEOPLE67", "bobby", "alice@example.com")
    assert TAKEN in page.get_data(as_text=True)
    assert servers.names("emby") == []

    # With another username it is still the same person, by the address.
    assert _join(browser, "PEOPLE67", "alice2", "alice@example.com").status_code == 302
    assert servers.names("jellyfin") == ["alice", "bobby"]
    assert servers.names("emby") == ["alice2"]
    assert _used(invitation) == 2


def test_the_place_of_a_dead_request_opens_no_other_join(
    app, session, servers, no_email
):
    """After the timeout, another person with the same username takes a new place."""
    invitation = _invitation(session, "PEOPLE68", 3, ("jellyfin", "emby"))
    browser = app.test_client()
    browser.get("/j/PEOPLE68")
    _reserve(session, invitation, "alice", browser=_hash_of(browser), hours_ago=1)
    servers.down = {"emby"}
    assert _join(app.test_client(), "PEOPLE68", "alice", "").status_code == 302
    servers.down = set()

    assert TAKEN in _join(browser, "PEOPLE68", "alice", "").get_data(as_text=True)

    assert servers.accounts == [("jellyfin", "alice")]
    assert _used(invitation) == 1


def test_a_new_invitation_with_an_old_code_starts_empty(app, session, servers):
    old = _invitation(session, "LINK0002", 3, ("audiobookshelf",))
    _join(app.test_client(), "LINK0002", "alice")
    alice = _user("audiobookshelf", "alice")
    alice.identity = Identity(primary_username="alice")
    session.commit()
    session.delete(old)
    session.commit()
    new = _invitation(session, "LINK0002", 3, ("jellyfin",))

    _join(app.test_client(), "LINK0002", "bobby")

    assert _used(new) == 1
    assert [user.username for user in new.users] == ["bobby"]
    assert _user("jellyfin", "bobby").identity_id is None


def test_each_person_has_an_own_expiry(app, session, servers):
    _invitation(session, "EXPIRY01", 2, duration="30")
    _join(app.test_client(), "EXPIRY01", "alice")
    alice = _user("jellyfin", "alice")
    alice.expires = alice.expires - datetime.timedelta(days=20)
    alices = alice.expires
    session.commit()

    _join(app.test_client(), "EXPIRY01", "bobby")

    db.session.expire_all()
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    assert _user("jellyfin", "alice").expires == alices
    assert (_user("jellyfin", "bobby").expires - now).days in (29, 30)


# ─── The browser of a place ─────────────────────────────────────────────────


def _tab(app, browser, code):
    """A second tab: a client with the cookies of *browser*."""
    browser.get(f"/j/{code}")
    tab = app.test_client()
    for name in ("session", browser_id.COOKIE):
        cookie = browser.get_cookie(name)
        tab.set_cookie(name, cookie.value)
    return tab


def test_two_people_in_two_tabs_can_both_finish(app, session, servers):
    """Bobby joins in the second tab while the request of alice runs."""
    invitation = _invitation(session, "BROWSER1", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    tab = _tab(app, browser, "BROWSER1")
    servers.down = {"kavita"}
    servers.during_next = lambda: _in_other_thread(
        lambda: _join(tab, "BROWSER1", "bobby")
    )
    _join(browser, "BROWSER1", "alice")
    jellyfin, kavita = sorted(server.id for server in invitation.servers)
    done = {place.username: place.servers_done for place in _places(invitation)}
    assert done == {"alice": [jellyfin], "bobby": [jellyfin]}
    servers.down = set()

    for name in ("alice", "bobby"):
        assert _join(browser, "BROWSER1", name).status_code == 302

    assert sorted(servers.names("kavita")) == ["alice", "bobby"]
    assert servers.names("jellyfin") == ["bobby", "alice"]
    assert _used(invitation) == 2


def test_a_failed_join_gives_back_its_own_place(app, session, servers):
    """Bobby has joined in the second tab when the join of alice fails."""
    invitation = _invitation(session, "BROWSER2", 3)
    browser = app.test_client()
    tab = _tab(app, browser, "BROWSER2")

    def bobby_joins():
        _in_other_thread(lambda: _join(tab, "BROWSER2", "bobby"))
        servers.down = {"jellyfin"}

    servers.during_next = bobby_joins
    assert _join(browser, "BROWSER2", "alice").status_code == 200

    (place,) = _places(invitation)
    assert (place.username, place.claimed_at) == ("bobby", None)
    assert _used(invitation) == 1


def test_a_double_click_keeps_the_place(app, session, servers, monkeypatch):
    """The second click ends after the first one."""
    from app.services.invitation_flow import manager as flow_manager

    invitation = _invitation(session, "BROWSER3", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    tab = _tab(app, browser, "BROWSER3")
    first_ended = threading.Event()
    answers = []
    real = flow_manager.name_taken_message

    def wait_for_the_first(*args):
        assert first_ended.wait(30)
        return real(*args)

    monkeypatch.setattr(flow_manager, "name_taken_message", wait_for_the_first)
    second = threading.Thread(
        target=lambda: answers.append(_join(tab, "BROWSER3", "alice"))
    )
    servers.down = {"kavita"}
    servers.during_next = second.start
    assert _join(browser, "BROWSER3", "alice").status_code == 302
    first_ended.set()
    second.join(30)
    assert BUSY in answers[0].data
    servers.down = set()

    assert _join(browser, "BROWSER3", "alice").status_code == 302

    assert servers.names("jellyfin") == servers.names("kavita") == ["alice"]
    assert _used(invitation) == 1


def test_a_place_does_not_need_the_session(app, session, servers):
    invitation = _invitation(session, "BROWSER4", 2, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "BROWSER4", "alice")
    servers.down = set()
    _join(app.test_client(), "BROWSER4", "bobby")
    browser.delete_cookie("session")

    assert browser.get("/j/BROWSER4").status_code == 200
    assert _join(browser, "BROWSER4", "alice").status_code == 302

    assert servers.names("kavita") == ["bobby", "alice"]
    assert _used(invitation) == 2


@pytest.mark.parametrize("page_first", [True, False], ids=["page", "no-page"])
def test_a_first_join_works_with_and_without_the_cookie(
    app, session, servers, page_first
):
    invitation = _invitation(session, "BROWSER5", 2, ("jellyfin", "kavita"))
    browser = app.test_client()
    if page_first:
        browser.get("/j/BROWSER5")
        before = _hash_of(browser)
    servers.down = {"kavita"}
    assert _join(browser, "BROWSER5", "alice").status_code == 302

    (place,) = _places(invitation)
    assert place.browser == _hash_of(browser)
    if page_first:
        assert place.browser == before


def _browser_cookies(response):
    return [
        cookie
        for cookie in response.headers.getlist("Set-Cookie")
        if cookie.startswith(f"{browser_id.COOKIE}=")
    ]


@pytest.mark.parametrize(
    ("config", "url", "secure"),
    [
        ({}, "http://localhost", False),
        ({}, "https://localhost", True),
        ({"SESSION_COOKIE_SECURE_AUTO": False}, "https://localhost", False),
        (
            {"SESSION_COOKIE_SECURE_AUTO": False, "SESSION_COOKIE_SECURE": True},
            "http://localhost",
            True,
        ),
    ],
    ids=["http", "https", "never", "always"],
)
def test_the_attributes_of_the_browser_cookie(
    app, session, monkeypatch, config, url, secure
):
    _invitation(session, "BROWSER6", 2)
    for name, value in config.items():
        monkeypatch.setitem(app.config, name, value)

    response = app.test_client().get("/j/BROWSER6", base_url=url)

    (cookie,) = _browser_cookies(response)
    attributes = [part.strip() for part in cookie.split(";")[1:]]
    assert {"HttpOnly", "SameSite=Lax", "Path=/", "Max-Age=604800"} <= set(attributes)
    assert ("Secure" in attributes) is secure
    # The same rule as the session cookie.
    sessions = [c for c in response.headers.getlist("Set-Cookie") if "session=" in c]
    assert sessions
    assert all(("Secure" in c) is secure for c in sessions)


def test_only_an_open_invitation_for_a_number_sets_the_cookie(app, session, servers):
    _invitation(session, "BROWSER7", 2)
    session.add(Invitation(code="ONEOPEN1", used=False, unlimited=False))
    session.add(Invitation(code="UNLIMIT1", used=False, unlimited=True))
    session.commit()
    for name in ("alice", "bobby"):
        _join(app.test_client(), "BROWSER7", name)

    for code in ("BROWSER7", "ONEOPEN1", "UNLIMIT1", "NOTHERE1"):
        assert _browser_cookies(app.test_client().get(f"/j/{code}")) == []


def test_the_browser_keeps_its_id(app, session, servers):
    """Each page of the invitation starts the 7 days again, with the same id."""
    _invitation(session, "BROWSER8", 3)
    browser = app.test_client()
    browser.get("/j/BROWSER8")
    first = _hash_of(browser)

    assert len(_browser_cookies(browser.get("/j/BROWSER8"))) == 1
    assert len(_browser_cookies(_join(browser, "BROWSER8", "alice"))) == 1

    assert _hash_of(browser) == first


def test_one_browser_with_places_in_two_invitations(app, session, servers):
    """The same person uses two invitations at the same time."""
    kinds = {"BROWSER9": ("jellyfin", "kavita"), "BROWSERA": ("emby", "romm")}
    invitations = [
        _invitation(session, code, 2, kinds[code]) for code in ("BROWSER9", "BROWSERA")
    ]
    browser = app.test_client()
    servers.down = {"kavita", "romm"}
    for code in kinds:
        assert _join(browser, code, "alice").status_code == 302
    servers.down = {"romm"}
    # The first invitation: alice finishes it, and another person fills it.
    _join(browser, "BROWSER9", "alice")
    _join(app.test_client(), "BROWSER9", "bobby")

    # Her open place in the second invitation does not open the first one.
    assert browser.get("/j/BROWSER9").status_code == 404
    assert browser.get("/j/BROWSERA").status_code == 200
    servers.down = set()
    assert _join(browser, "BROWSERA", "alice").status_code == 302

    assert [_used(invitation) for invitation in invitations] == [2, 1]
    for kind in ("jellyfin", "kavita", "emby", "romm"):
        assert servers.names(kind).count("alice") == 1


# ─── An account that is not recorded ────────────────────────────────────────


def _fail(monkeypatch, name, calls):
    """Let these calls (1 is the first) of a function of invites.py fail."""
    real = getattr(invites, name)
    count = iter(range(1, 1000))

    def sometimes(*args, **kwargs):
        if next(count) in calls:
            raise OperationalError("UPDATE", {}, Exception("database is locked"))
        return real(*args, **kwargs)

    monkeypatch.setattr(invites, name, sometimes)


@pytest.mark.parametrize(
    ("name", "calls"),
    [("_lock_places", {2}), ("mark_server_used", {1}), ("find_joined_user", {1})],
)
def test_an_account_keeps_its_place_when_the_record_fails(
    app, session, servers, monkeypatch, name, calls
):
    invitation = _invitation(session, "RECORD01", 2, ("jellyfin", "kavita"))
    with monkeypatch.context() as broken:
        _fail(broken, name, calls)
        _join(app.test_client(), "RECORD01", "alice")

    (place,) = _places(invitation)
    assert place.used_at is not None
    assert place.claimed_at is None
    assert place.servers_done == sorted(server.id for server in invitation.servers)
    assert {user.username for user in invitation.users} == {"alice"}
    assert len(list(invitation.users)) == 2
    assert _join(app.test_client(), "RECORD01", "bobby").status_code == 302
    assert _join(app.test_client(), "RECORD01", "carol").status_code == 404
    assert servers.names("jellyfin") == ["alice", "bobby"]


def test_an_account_keeps_its_place_when_the_release_fails_too(
    app, session, servers, monkeypatch
):
    """Each write after the claim fails. The timeout does not free the place."""
    invitation = _invitation(session, "RECORD02", 2)
    browser = app.test_client()
    with monkeypatch.context() as broken:
        _fail(broken, "_lock_places", range(2, 1000))
        _join(browser, "RECORD02", "alice")
    (place,) = _places(invitation)
    assert (place.used_at, place.servers_done) == (None, [])
    past_timeout = datetime.timedelta(minutes=11)
    session.execute(
        invitation_places.update().values(claimed_at=place.claimed_at - past_timeout)
    )
    _user("jellyfin", "alice").created_at -= past_timeout
    session.commit()

    assert _join(app.test_client(), "RECORD02", "bobby").status_code == 302

    assert _used(invitation) == 2
    assert invitation.used is True
    assert sorted(user.username for user in invitation.users) == ["alice", "bobby"]
    assert _join(app.test_client(), "RECORD02", "carol").status_code == 404
    assert servers.names("jellyfin") == ["alice", "bobby"]


def test_an_account_from_before_the_claim_uses_no_place(app, session, servers):
    old = _invitation(session, "RECORD03", 2)
    _join(app.test_client(), "RECORD03", "alice")
    session.delete(old)
    session.commit()
    new = Invitation(code="RECORD03", used=False, unlimited=False, max_people=2)
    new.servers.append(MediaServer.query.one())
    session.add(new)
    session.commit()

    servers.down = {"jellyfin"}
    assert _join(app.test_client(), "RECORD03", "alice").status_code == 200

    assert _places(new) == []
    assert list(new.users) == []


def test_an_account_of_another_invitation_uses_no_place(app, session, servers):
    """Two people with one name use two invitations for one server."""
    invitation = _invitation(session, "RECORD06", 2)
    other = Invitation(code="RECORD07", used=False, unlimited=False, max_people=2)
    other.servers.append(MediaServer.query.one())
    session.add(other)
    session.commit()

    def the_other_alice_joins():
        _in_other_thread(lambda: _join(app.test_client(), "RECORD07", "alice"))
        servers.down = {"jellyfin"}

    servers.during_next = the_other_alice_joins
    assert _join(app.test_client(), "RECORD06", "alice").status_code == 200

    assert _places(invitation) == []
    assert list(invitation.users) == []
    assert _used(other) == 1


def test_a_retry_that_died_after_the_account_is_recorded(app, session, servers):
    invitation = _invitation(session, "RECORD08", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "RECORD08", "alice")
    servers.down = set()
    # The next request made the account, and stopped before the record.
    past = datetime.datetime.now(datetime.UTC).replace(
        tzinfo=None
    ) - datetime.timedelta(minutes=12)
    session.execute(invitation_places.update().values(claimed_at=past))
    kavita = next(s for s in invitation.servers if s.server_type == "kavita")
    session.add(
        User(
            token="kavita-alice",
            username="alice",
            email="alice@example.com",
            code="RECORD08",
            server_id=kavita.id,
        )
    )
    session.commit()

    assert _join(app.test_client(), "RECORD08", "bobby").status_code == 302

    alice = _places(invitation)[0]
    assert alice.claimed_at is None
    assert alice.servers_done == sorted(server.id for server in invitation.servers)
    assert _used(invitation) == 2


def test_a_record_needs_a_place(app, session):
    """An account is never recorded without the place of its person."""
    invitation = _invitation(session, "RECORD04", 2)
    server_id = invitation.servers[0].id
    with app.test_request_context():
        assert invites.unused_servers(invitation, list(invitation.servers)) == []
        with pytest.raises(RuntimeError, match="No place"):
            invites.mark_server_used(invitation, server_id)
        db.session.rollback()
        invites.claim_invitation(
            invitation, [server_id], invites.Guest.of("alice", None)
        )
        assert len(invites.unused_servers(invitation, list(invitation.servers))) == 1


def test_a_record_without_a_user_lists_nobody(app, session, servers):
    """The place is used, but the first person of the code is not listed again."""
    invitation = _invitation(session, "RECORD05", 3)
    _join(app.test_client(), "RECORD05", "alice")
    server_id = invitation.servers[0].id
    session.execute(db.text("DELETE FROM invitation_user"))
    session.commit()

    with app.test_request_context():
        guest = invites.Guest.of("bobby", None)
        claim = invites.claim_invitation(invitation, [server_id], guest)
        invites.mark_server_used(invitation, server_id, None)
        invites.release_invitation(invitation, [server_id], claim)

    assert _used(invitation) == 2
    assert list(invitation.users) == []


# ─── The names of a guest ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("alice", " ALICE "),
        ("alice", "alice\u00a0"),
        ("alice", "\uff41\uff4c\uff49\uff43\uff45"),
        ("Élodie", "élodie"),
        ("straße", "STRASSE"),
    ],
    ids=["case", "space", "wide", "accent", "sharp-s"],
)
def test_one_name_in_other_letters_is_one_person(
    app, session, servers, no_email, first, second
):
    invitation = _invitation(session, "LETTERS1", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "LETTERS1", first, "")
    servers.down = set()

    # In another browser, the name is taken.
    other = _join(app.test_client(), "LETTERS1", second, "")
    assert TAKEN in other.get_data(as_text=True)
    assert _join(browser, "LETTERS1", second, "").status_code == 302

    assert _used(invitation) == 1
    assert len(servers.names("jellyfin")) == len(servers.names("kavita")) == 1
    # The accounts of the two requests are of one person.
    identities = {user.identity_id for user in User.query}
    assert len(identities) == 1
    assert None not in identities


def test_one_email_in_other_letters_is_one_person(app, session, servers):
    invitation = _invitation(session, "LETTERS2", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "LETTERS2", "alice", "Alice@Example.com")
    alice = _user("jellyfin", "alice")
    alice.identity = Identity(primary_username="alice")
    session.commit()
    identity_id = alice.identity_id
    servers.down = set()

    assert _join(browser, "LETTERS2", "alice", "alice@example.com").status_code == 302

    assert _used(invitation) == 1
    assert _user("kavita", "alice").identity_id == identity_id


def test_the_same_username_in_two_invitations(app, session, servers, no_email):
    """Alice of the first invitation is not alice of the second one."""
    first = _invitation(session, "TWOINV01", 2, ("jellyfin", "kavita"))
    second = _invitation(session, "TWOINV02", 2, ("emby", "romm"))
    browser = app.test_client()
    servers.down = {"kavita", "romm"}
    assert _join(browser, "TWOINV01", "alice", "").status_code == 302
    assert _join(app.test_client(), "TWOINV02", "alice", "").status_code == 302
    # A person with a place in each of the two, and the same names.
    assert _join(browser, "TWOINV02", "alice2", "a2@example.com").status_code == 302
    servers.down = set()

    assert _join(browser, "TWOINV01", "alice", "").status_code == 302

    assert (_used(first), _used(second)) == (1, 2)
    accounts = {
        kind: _user(kind, "alice").identity_id for kind in ("jellyfin", "kavita")
    }
    assert accounts["jellyfin"] == accounts["kavita"] is not None
    assert _user("emby", "alice").identity_id is None


def test_a_retry_adds_the_email_to_the_place(app, session, servers, no_email):
    invitation = _invitation(session, "RETRY004", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "RETRY004", "alice", "")
    assert _join(browser, "RETRY004", "alice", "alice@example.com").status_code == 200
    servers.down = set()

    other = _join(app.test_client(), "RETRY004", "dave", "alice@example.com")

    assert b"e-mail address has already been used" in other.data
    (place,) = _places(invitation)
    assert (place.username, place.email) == ("alice", "alice@example.com")


def test_names_of_two_people_open_no_place(app, session, servers, no_email):
    """The username of one place with the e-mail address of another place."""
    invitation = _invitation(session, "RETRY005", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "RETRY005", "alice", "alice@example.com")
    _join(browser, "RETRY005", "bobby", "")
    before = _places(invitation)
    servers.down = set()

    page = _join(browser, "RETRY005", "bobby", "alice@example.com")

    assert TAKEN in page.get_data(as_text=True)
    assert servers.names("kavita") == []
    assert _places(invitation) == before


def test_two_requests_of_a_guest_who_comes_back(app, session, servers):
    invitation = _invitation(session, "RETRY006", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    tab = _tab(app, browser, "RETRY006")
    servers.down = {"kavita"}
    _join(browser, "RETRY006", "alice")
    servers.down = set()
    second = []
    servers.during_next = lambda: second.append(
        _in_other_thread(lambda: _join(tab, "RETRY006", "alice"))
    )

    assert _join(browser, "RETRY006", "alice").status_code == 302

    assert BUSY in second[0].data
    assert servers.names("kavita") == ["alice"]
    assert _used(invitation) == 1


def test_two_forms_without_a_username_at_the_same_time(app, session):
    """A form without a username makes no account. It does not block another one."""
    invitation = _invitation(session, "RETRY007", 3)
    server_ids = [server.id for server in invitation.servers]
    for _form in range(2):
        with app.test_request_context():
            guest = invites.Guest.of("", "")
            assert invites.claim_invitation(invitation, server_ids, guest)
    assert len(_places(invitation)) == 2


def test_an_account_with_another_email_is_not_linked(app, session, servers, no_email):
    """The admin gave the first account to another person."""
    invitation = _invitation(session, "LINK0003", 3, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "LINK0003", "alice", "alice@example.com")
    _user("jellyfin", "alice").email = "alison@example.com"
    session.commit()
    servers.down = set()

    assert _join(browser, "LINK0003", "alice", "").status_code == 302

    assert _used(invitation) == 1
    assert _identities("alice") == {None}


def test_the_time_of_the_first_use_stays(app, session, servers):
    invitation = _invitation(session, "USEDAT01", 2, ("jellyfin", "kavita"))
    browser = app.test_client()
    servers.down = {"kavita"}
    _join(browser, "USEDAT01", "alice")
    assert invitation.used_at is None
    _join(app.test_client(), "USEDAT01", "bobby")
    servers.down = set()
    first = {place.username: place.used_at for place in _places(invitation)}
    full_at = invitation.used_at
    assert full_at is not None
    assert None not in first.values()

    assert _join(browser, "USEDAT01", "alice").status_code == 302

    assert {p.username: p.used_at for p in _places(invitation)} == first
    assert invitation.used_at == full_at


# ─── The other ways in ──────────────────────────────────────────────────────


@pytest.fixture
def ldap(session, monkeypatch):
    session.add(
        LDAPConfiguration(
            enabled=True,
            server_url="ldap://ldap.example.com",
            user_base_dn="ou=people",
            user_search_filter="(uid={username})",
            username_attribute="uid",
            email_attribute="mail",
            user_object_class="inetOrgPerson",
        )
    )
    session.commit()
    names = []
    monkeypatch.setattr(
        InvitationLDAPHandler, "user_exists", lambda self, name: name in names
    )

    def create(self, username, email, password):
        names.append(username)
        return True, f"uid={username}"

    def remove(self):
        names.pop()
        return True

    monkeypatch.setattr(InvitationLDAPHandler, "create_ldap_user", create)
    monkeypatch.setattr(InvitationLDAPHandler, "remove_created_user", remove)
    yield names
    session.rollback()
    LDAPConfiguration.query.delete()
    session.commit()


def test_people_with_directory_accounts(app, session, servers, ldap):
    invitation = _invitation(session, "LDAP0001", 2, create_ldap_user=True)
    servers.down = {"jellyfin"}
    assert _join(app.test_client(), "LDAP0001", "alice").status_code == 200
    assert (_used(invitation), ldap) == (0, [])

    servers.down = set()
    for name in ("alice", "bobby"):
        assert _join(app.test_client(), "LDAP0001", name).status_code == 302
    assert _join(app.test_client(), "LDAP0001", "carol").status_code == 404

    assert ldap == ["alice", "bobby"]
    assert _used(invitation) == 2


def test_the_invitation_manager_counts_people(app, session, servers):
    from app.services.invitation_manager import InvitationManager

    invitation = _invitation(session, "MANAGER1", 2, ("jellyfin", "kavita"))
    results = []
    for name in ("alice", "bobby", "carol"):
        with app.test_request_context():
            results.append(
                InvitationManager.process_invitation(
                    "MANAGER1", name, PASSWORD, PASSWORD, f"{name}@example.com"
                )
            )

    assert [success for success, _code, _errors in results] == [True, True, False]
    assert results[2][2] == ["Invitation has already been used."]
    assert servers.names("kavita") == ["alice", "bobby"]
    assert _used(invitation) == 2
    assert Identity.query.count() == 0


# ─── The number that the admin chose ────────────────────────────────────────


def _create(session, **form):
    server = MediaServer(name="One", server_type="jellyfin", url="http://one.local")
    session.add(server)
    session.commit()
    return invites.create_invite(
        {"server_ids": [str(server.id)], "expires": "never", **form}
    )


@pytest.mark.parametrize("number", ["2", " 5 ", 1000])
def test_create_an_invitation_for_a_number_of_people(session, number):
    invitation = _create(session, max_people=number)

    assert invitation.max_people == int(number)
    assert invitation.unlimited is False
    assert invitation.used is False


@pytest.mark.parametrize("number", ["0", "1", "1001", "-3", "2.5", "five", "²", True])
def test_a_wrong_number_of_people_is_refused(session, number):
    with pytest.raises(ValueError, match="from 2 to 1000"):
        _create(session, max_people=number)
    assert Invitation.query.count() == 0


@pytest.mark.parametrize(
    ("form", "unlimited"),
    [({}, False), ({"max_people": ""}, False), ({"unlimited": "true"}, True)],
)
def test_the_other_invitations_have_no_number(session, form, unlimited):
    invitation = _create(session, **form)

    assert invitation.max_people is None
    assert invitation.unlimited is unlimited
