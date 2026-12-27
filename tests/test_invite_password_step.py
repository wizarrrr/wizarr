"""The password step /j/<code>/password of a mixed Plex + other invite.

The step creates accounts on the non-Plex servers only for a browser that did
the Plex step for that invite, only while the invite is valid, and only once
for each server. One redemption at a time holds the claim on a limited invite,
in the Plex step and in the password step.
"""

import datetime
import threading
from contextlib import contextmanager, nullcontext
from unittest.mock import call, patch

import pytest

from app.extensions import db
from app.models import Invitation, Library, MediaServer, User, invitation_servers
from app.services.media import plex as plex_service
from app.services.media.audiobookshelf import AudiobookshelfClient
from app.services.media.kavita import KavitaClient

PASSWORD = {"password": "password123", "confirm": "password123"}
BUSY_MESSAGE = b"This invitation is being used right now"
# The fake_plex fixture replaces threading.Thread. The race tests need a real one.
RealThread = threading.Thread


class FakePlexAccount:
    """A Plex account whose name comes from the token: "token-alice" is alice."""

    # Runs one time, inside the next Plex sign-in, before anything is created.
    during_next_sign_in = None

    def __init__(self, token):
        hook = FakePlexAccount.during_next_sign_in
        FakePlexAccount.during_next_sign_in = None
        if hook:
            hook()
        self.username = token.removeprefix("token-")
        self.email = f"{self.username}@example.com"


class FakePlexClient:
    def __init__(self, media_server):
        self.url = media_server.url
        self.token = media_server.api_key

    def _create_user_with_identity_linking(self, user_data):
        user = User(
            token=user_data["token"],
            username=user_data["username"],
            email=user_data["email"],
            code=user_data["code"],
            server_id=user_data["server_id"],
            expires=user_data["expires"],
        )
        db.session.add(user)
        db.session.flush()
        return user


class NoThread:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        pass


class _Response:
    def json(self):
        return {"Policy": {}}


class FakeMediaClient:
    """Jellyfin/Emby client that records the accounts it creates."""

    def __init__(self):
        self.created = []
        # Runs one time, inside the next create_user().
        self.during_next_create = None

    def create_user(self, username, password, **_kwargs):
        hook, self.during_next_create = self.during_next_create, None
        if hook:
            hook()
        self.created.append(username)
        return f"uid-{username}"

    def get(self, _endpoint):
        return _Response()

    def set_policy(self, _user_id, _policy):
        pass


@pytest.fixture
def fake_plex(monkeypatch):
    monkeypatch.setattr(plex_service, "MyPlexAccount", FakePlexAccount)
    monkeypatch.setattr(plex_service, "PlexClient", FakePlexClient)
    monkeypatch.setattr(plex_service, "_invite_user", lambda *args: None)
    monkeypatch.setattr(plex_service, "_post_join_setup", lambda *args: None)
    monkeypatch.setattr(plex_service.threading, "Thread", NoThread)
    monkeypatch.setattr(plex_service, "notify", lambda *args, **kwargs: None)
    monkeypatch.setattr(FakePlexAccount, "during_next_sign_in", None)


@pytest.fixture
def media_client():
    client = FakeMediaClient()
    with patch(
        "app.services.media.service.get_client_for_media_server",
        return_value=client,
    ):
        yield client


def _mixed_invite(session, code, *, unlimited=False, extra=("jellyfin",), **fields):
    plex = MediaServer(
        name="Plex", server_type="plex", url="http://plex:32400", api_key="plex"
    )
    others = [
        MediaServer(
            name=server_type.title(),
            server_type=server_type,
            url=f"http://{server_type}:8096",
            api_key=server_type,
        )
        for server_type in extra
    ]
    invitation = Invitation(code=code, used=False, unlimited=unlimited, **fields)
    invitation.servers.extend([plex, *others])
    session.add(invitation)
    session.commit()
    return invitation


def _plex_step(client, code, plex_user="alice"):
    """POST /join as the Plex step does, with the OAuth token of *plex_user*."""
    response = client.post("/join", data={"code": code, "token": f"token-{plex_user}"})
    assert response.status_code == 302
    assert response.headers["Location"] == f"/j/{code}/password"


def _accounts(server_type):
    return sorted(
        user.username
        for user in User.query.join(MediaServer)
        .filter(MediaServer.server_type == server_type)
        .all()
    )


def _server_used(invitation, server_type):
    server = next(s for s in invitation.servers if s.server_type == server_type)
    return (
        db.session.execute(
            invitation_servers.select().where(
                invitation_servers.c.invite_id == invitation.id,
                invitation_servers.c.server_id == server.id,
            )
        )
        .one()
        .used
    )


def test_mixed_invite_flow_creates_the_remaining_account(
    client, session, fake_plex, media_client
):
    invitation = _mixed_invite(session, "MIXED1")

    _plex_step(client, "MIXED1")
    assert client.get("/j/MIXED1/password").status_code == 200
    response = client.post("/j/MIXED1/password", data=PASSWORD)

    assert response.status_code == 302
    assert response.headers["Location"] == "/wizard/"
    assert media_client.created == ["alice"]
    assert _accounts("jellyfin") == ["alice"]
    jellyfin_user = User.query.join(MediaServer).filter_by(server_type="jellyfin").one()
    assert jellyfin_user.email == "alice@example.com"
    session.refresh(invitation)
    assert invitation.used is True
    assert _server_used(invitation, "jellyfin") is True


@pytest.mark.parametrize("select_all", [False, True])
def test_mixed_invite_applies_audiobookshelf_libraries(
    client, session, fake_plex, select_all
):
    invitation = _mixed_invite(session, "MIXEDABS", extra=("audiobookshelf",))
    server = next(s for s in invitation.servers if s.server_type == "audiobookshelf")
    books = Library(server_id=server.id, external_id="books", name="Books")
    podcasts = Library(server_id=server.id, external_id="podcasts", name="Podcasts")
    session.add_all([books, podcasts])
    invitation.libraries.extend([books, podcasts] if select_all else [books])
    session.commit()

    _plex_step(client, "MIXEDABS")
    with (
        patch.object(AudiobookshelfClient, "post") as create_user,
        patch.object(AudiobookshelfClient, "get") as get_user,
        patch.object(AudiobookshelfClient, "patch") as update_user,
    ):
        create_user.return_value.status_code = 200
        create_user.return_value.json.return_value = {"id": "abs-alice"}
        get_user.return_value.json.return_value = {"permissions": {}}
        update_user.return_value.status_code = 200
        response = client.post("/j/MIXEDABS/password", data=PASSWORD)

    assert response.status_code == 302
    assert _accounts("audiobookshelf") == ["alice"]
    update_user.assert_called_once()
    assert update_user.call_args.args == ("/api/users/abs-alice",)
    payload = update_user.call_args.kwargs["json"]
    assert payload["permissions"]["accessAllLibraries"] is select_all
    assert payload["librariesAccessible"] == ([] if select_all else ["books"])
    assert payload["permissions"]["download"] is False


def test_post_without_plex_step_is_refused(client, session, media_client):
    _mixed_invite(session, "MIXED2")

    assert client.get("/j/MIXED2/password").status_code == 404
    response = client.post(
        "/j/MIXED2/password",
        data={**PASSWORD, "username": "newcomer", "email": "x@example.com"},
    )

    assert response.status_code == 404
    assert media_client.created == []
    assert User.query.count() == 0


def test_join_without_plex_token_does_not_open_the_password_step(
    client, session, media_client
):
    _mixed_invite(session, "MIXED3")

    joined = client.post("/join", data={"code": "MIXED3", "token": ""})
    response = client.post("/j/MIXED3/password", data=PASSWORD)

    assert joined.headers["Location"] == "/j/MIXED3"
    assert response.status_code == 404
    assert media_client.created == []


def test_join_without_plex_token_does_not_open_the_wizard(client, session):
    plex = MediaServer(
        name="Plex", server_type="plex", url="http://plex:32400", api_key="plex"
    )
    invitation = Invitation(code="PLEXONLY1", used=False)
    invitation.servers.append(plex)
    session.add(invitation)
    session.commit()

    response = client.post("/join", data={"code": "PLEXONLY1"})

    assert response.headers["Location"] == "/j/PLEXONLY1"
    with client.session_transaction() as sess:
        assert "wizard_access" not in sess


def test_password_step_of_another_invite_is_refused(
    client, session, fake_plex, media_client
):
    _mixed_invite(session, "MIXED4")
    _mixed_invite(session, "OTHER4")

    _plex_step(client, "MIXED4")
    response = client.post("/j/OTHER4/password", data=PASSWORD)

    assert response.status_code == 404
    assert media_client.created == []


def test_completed_single_use_invite_makes_no_more_accounts(
    app, client, session, fake_plex, media_client
):
    _mixed_invite(session, "MIXED5")
    _plex_step(client, "MIXED5")
    with client.session_transaction() as sess:
        saved_session = dict(sess)
    assert client.post("/j/MIXED5/password", data=PASSWORD).status_code == 302

    # The same browser again
    assert client.post("/j/MIXED5/password", data=PASSWORD).status_code == 404
    # A second browser with a copy of the session from before the password step
    other = app.test_client()
    with other.session_transaction() as sess:
        sess.update(saved_session)
    assert other.post("/j/MIXED5/password", data=PASSWORD).status_code == 404

    assert media_client.created == ["alice"]


def test_expired_invite_is_refused(client, session, fake_plex, media_client):
    invitation = _mixed_invite(session, "MIXED6")
    _plex_step(client, "MIXED6")
    invitation.expires = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
        minutes=1
    )
    session.commit()

    assert client.get("/j/MIXED6/password").status_code == 404
    assert client.post("/j/MIXED6/password", data=PASSWORD).status_code == 404
    assert media_client.created == []


def test_second_invitee_on_unlimited_invite_gets_their_own_username(
    app, session, fake_plex, media_client
):
    _mixed_invite(session, "SHARED", unlimited=True)
    alice = app.test_client()
    bob = app.test_client()

    _plex_step(alice, "SHARED", plex_user="alice")
    assert alice.post("/j/SHARED/password", data=PASSWORD).status_code == 302
    _plex_step(bob, "SHARED", plex_user="bob")
    assert bob.post("/j/SHARED/password", data=PASSWORD).status_code == 302

    assert media_client.created == ["alice", "bob"]
    assert _accounts("jellyfin") == ["alice", "bob"]
    bob_user = User.query.join(MediaServer).filter(
        MediaServer.server_type == "jellyfin", User.username == "bob"
    )
    assert bob_user.one().email == "bob@example.com"


def test_same_plex_user_gets_one_account_per_server_on_unlimited_invite(
    client, session, fake_plex, media_client
):
    _mixed_invite(session, "SHARED2", unlimited=True)
    _plex_step(client, "SHARED2")
    assert client.post("/j/SHARED2/password", data=PASSWORD).status_code == 302

    _plex_step(client, "SHARED2")

    assert client.get("/j/SHARED2/password").status_code == 404
    assert client.post("/j/SHARED2/password", data=PASSWORD).status_code == 404
    assert media_client.created == ["alice"]


def test_server_already_used_on_limited_invite_is_skipped(
    client, session, fake_plex, media_client
):
    invitation = _mixed_invite(session, "MIXED7", extra=("jellyfin", "emby"))
    jellyfin = next(s for s in invitation.servers if s.server_type == "jellyfin")
    session.execute(
        invitation_servers.update()
        .where(
            invitation_servers.c.invite_id == invitation.id,
            invitation_servers.c.server_id == jellyfin.id,
        )
        .values(used=True)
    )
    session.commit()

    _plex_step(client, "MIXED7")
    assert client.post("/j/MIXED7/password", data=PASSWORD).status_code == 302

    assert _accounts("jellyfin") == []
    assert _accounts("emby") == ["alice"]


def _pair(invitation, server_type):
    """The (used, used_at) values of the invitation_server row."""
    server = next(s for s in invitation.servers if s.server_type == server_type)
    row = db.session.execute(
        invitation_servers.select().where(
            invitation_servers.c.invite_id == invitation.id,
            invitation_servers.c.server_id == server.id,
        )
    ).one()
    return row.used, row.used_at


def _in_other_thread(request):
    """Run a request in another thread, as gunicorn does, and wait for it."""
    responses = []
    thread = RealThread(target=lambda: responses.append(request()))
    thread.start()
    thread.join(timeout=60)
    assert not thread.is_alive()
    return responses


def _copy(app, browser):
    """A second browser with a copy of the session of the first."""
    with browser.session_transaction() as sess:
        saved = dict(sess)
    other = app.test_client()
    with other.session_transaction() as sess:
        sess.update(saved)
    return other


@contextmanager
def _ldap(user_exists=False, created=(True, "uid=alice,ou=people,dc=example")):
    """Patch the LDAP handler. Yields the user_exists, create and remove mocks."""
    handler = "app.services.ldap.invitation_ldap.InvitationLDAPHandler"
    with (
        patch(f"{handler}.should_create_ldap_user", return_value=True),
        patch(f"{handler}.user_exists", return_value=user_exists) as exists,
        patch(f"{handler}.create_ldap_user", return_value=created) as create,
        patch(f"{handler}.remove_created_user", return_value=True) as remove,
    ):
        yield exists, create, remove


def test_concurrent_password_steps_make_one_account(
    app, client, session, fake_plex, media_client
):
    invitation = _mixed_invite(session, "RACE01")
    _plex_step(client, "RACE01")
    other = _copy(app, client)
    second = []
    media_client.during_next_create = lambda: second.extend(
        _in_other_thread(lambda: other.post("/j/RACE01/password", data=PASSWORD))
    )

    first = client.post("/j/RACE01/password", data=PASSWORD)

    assert first.status_code == 302
    assert second[0].status_code == 409
    assert BUSY_MESSAGE in second[0].data
    assert media_client.created == ["alice"]
    assert _accounts("jellyfin") == ["alice"]
    session.refresh(invitation)
    assert invitation.used is True


def test_concurrent_plex_steps_share_plex_once(app, client, session, fake_plex):
    invitation = _mixed_invite(session, "RACE02")
    bob = app.test_client()
    second = []
    FakePlexAccount.during_next_sign_in = lambda: second.extend(
        _in_other_thread(
            lambda: bob.post("/join", data={"code": "RACE02", "token": "token-bob"})
        )
    )

    _plex_step(client, "RACE02")

    assert second[0].status_code == 409
    assert BUSY_MESSAGE in second[0].data
    assert _accounts("plex") == ["alice"]
    assert _pair(invitation, "plex")[0] is True


def test_plex_step_of_a_used_limited_invite_is_refused(app, session, fake_plex):
    _mixed_invite(session, "MIXED9")
    _plex_step(app.test_client(), "MIXED9")

    response = app.test_client().post(
        "/join", data={"code": "MIXED9", "token": "token-bob"}
    )

    assert response.status_code == 409
    assert _accounts("plex") == ["alice"]


def test_failed_plex_step_releases_the_claim(client, session, fake_plex, monkeypatch):
    invitation = _mixed_invite(session, "MIXED10")

    def refuse_share(*_args):
        raise plex_service.PlexInvitationError("Plex is down")

    monkeypatch.setattr(plex_service, "_invite_user", refuse_share)
    failed = client.post("/join", data={"code": "MIXED10", "token": "token-alice"})
    assert failed.status_code == 200
    assert _pair(invitation, "plex") == (False, None)

    monkeypatch.setattr(plex_service, "_invite_user", lambda *args: None)
    _plex_step(client, "MIXED10")

    assert _pair(invitation, "plex")[0] is True


def test_existing_ldap_user_is_refused(
    client, session, fake_plex, media_client, caplog
):
    invitation = _mixed_invite(session, "LDAP01")
    _plex_step(client, "LDAP01")

    with _ldap(user_exists=True) as (exists, create, _remove):
        response = client.post("/j/LDAP01/password", data=PASSWORD)

    assert response.status_code == 200
    # The name comes from Plex: the invitee cannot choose another one here.
    assert b"Your Plex username is already used by another account" in response.data
    assert b"Choose another username" not in response.data
    assert "LDAP user exists already" in caplog.text
    exists.assert_called_once_with("alice")
    create.assert_not_called()
    assert media_client.created == []
    assert _pair(invitation, "jellyfin") == (False, None)


def test_failed_ldap_user_makes_no_media_account(
    client, session, fake_plex, media_client, caplog
):
    invitation = _mixed_invite(session, "LDAP02")
    _plex_step(client, "LDAP02")

    with _ldap(created=(False, "uid=alice: Insufficient access")) as (_, create, _r):
        response = client.post("/j/LDAP02/password", data=PASSWORD)

    assert response.status_code == 200
    assert b"Your account could not be created. Contact the server" in response.data
    assert b"Insufficient access" not in response.data
    assert "Insufficient access" in caplog.text  # logged for the admin
    create.assert_called_once()
    assert media_client.created == []
    assert _pair(invitation, "jellyfin") == (False, None)


def test_failed_server_releases_the_claim_and_a_retry_works(
    client, session, fake_plex, media_client
):
    invitation = _mixed_invite(session, "MIXED8")
    _plex_step(client, "MIXED8")

    with patch.object(media_client, "create_user", side_effect=RuntimeError("down")):
        failed = client.post("/j/MIXED8/password", data=PASSWORD)

    assert failed.status_code == 200
    assert b"could not create your account on Jellyfin" in failed.data
    assert _accounts("jellyfin") == []
    assert _pair(invitation, "jellyfin") == (False, None)

    retry = client.post("/j/MIXED8/password", data=PASSWORD)

    assert retry.status_code == 302
    assert _accounts("jellyfin") == ["alice"]
    assert _pair(invitation, "jellyfin")[0] is True


def test_failed_attempt_removes_its_ldap_user_and_a_retry_makes_it_again(
    client, session, fake_plex, media_client
):
    _mixed_invite(session, "LDAP03")
    _plex_step(client, "LDAP03")

    with _ldap() as (exists, create, remove):
        with patch.object(
            media_client, "create_user", side_effect=RuntimeError("down")
        ):
            assert client.post("/j/LDAP03/password", data=PASSWORD).status_code == 200
        remove.assert_called_once()
        retry = client.post("/j/LDAP03/password", data=PASSWORD)

    assert retry.status_code == 302
    assert create.call_count == 2
    assert exists.call_count == 2
    assert _accounts("jellyfin") == ["alice"]
    assert (
        User.query.join(MediaServer)
        .filter_by(server_type="jellyfin")
        .one()
        .is_ldap_user
    )


def test_partly_failed_attempt_keeps_the_ldap_user(
    client, session, fake_plex, media_client
):
    _mixed_invite(session, "LDAP04", extra=("jellyfin", "emby"))
    _plex_step(client, "LDAP04")
    real_create = media_client.create_user
    calls = []

    def emby_down(username, password, **kwargs):
        calls.append(username)
        if len(calls) == 2:  # the second server of the first attempt
            raise RuntimeError("down")
        return real_create(username, password, **kwargs)

    with (
        _ldap() as (_exists, create, remove),
        patch.object(media_client, "create_user", side_effect=emby_down),
    ):
        assert client.post("/j/LDAP04/password", data=PASSWORD).status_code == 200
        retry = client.post("/j/LDAP04/password", data=PASSWORD)

    assert retry.status_code == 302
    remove.assert_not_called()
    create.assert_called_once()
    assert _accounts("jellyfin") == ["alice"]
    assert _accounts("emby") == ["alice"]


@pytest.mark.parametrize("ldap", [True, False])
def test_new_accounts_use_the_ldap_login_only_with_an_ldap_user(
    client, session, fake_plex, media_client, ldap
):
    """An error of the LDAP login does not fail the step (#1539)."""
    _mixed_invite(session, "LDAP05")
    _plex_step(client, "LDAP05")

    with (
        _ldap() if ldap else nullcontext(),
        patch.object(
            media_client, "use_ldap_login", create=True, side_effect=RuntimeError
        ) as login,
    ):
        response = client.post("/j/LDAP05/password", data=PASSWORD)

    assert response.status_code == 302
    assert _accounts("jellyfin") == ["alice"]
    expected = [call("uid-alice", "alice", PASSWORD["password"])] if ldap else []
    assert login.call_args_list == expected


def test_password_step_follows_the_person_not_a_reused_row_id(
    app, client, session, fake_plex, media_client
):
    """The password step checks the Plex user's name and email, not only the row id."""
    _mixed_invite(session, "REUSEID1", unlimited=True)
    _plex_step(client, "REUSEID1", "alice")
    alice = User.query.filter_by(username="alice").one()
    alice_id = alice.id
    session.delete(alice)  # an admin deletes alice
    session.commit()
    _plex_step(app.test_client(), "REUSEID1", "bob")
    assert User.query.filter_by(username="bob").one().id == alice_id

    response = client.post("/j/REUSEID1/password", data=PASSWORD)

    assert response.status_code == 404
    assert media_client.created == []


def test_code_in_another_case_uses_the_invitation_code(
    client, session, fake_plex, media_client
):
    invitation = _mixed_invite(session, "MIXCASE1")

    response = client.post("/join", data={"code": "mixcase1", "token": "token-alice"})

    assert response.headers["Location"] == "/j/mixcase1/password"
    assert [user.code for user in User.query.all()] == ["MIXCASE1"]
    assert _pair(invitation, "plex")[0] is True
    assert client.post("/j/mixcase1/password", data=PASSWORD).status_code == 302
    assert media_client.created == ["alice"]


def test_invitee_can_finish_a_limited_mixed_invite_in_a_new_browser(
    app, client, session, fake_plex, media_client
):
    """The Plex step is done; the same Plex account comes back in a new browser."""
    _mixed_invite(session, "RESUME01")
    _plex_step(client, "RESUME01", "alice")

    later = app.test_client()
    _plex_step(later, "RESUME01", "alice")
    response = later.post("/j/RESUME01/password", data=PASSWORD)

    assert response.status_code == 302
    assert _accounts("plex") == ["alice"]
    assert _accounts("jellyfin") == ["alice"]


def test_other_plex_account_on_a_used_limited_invite_gets_an_accurate_message(
    app, session, fake_plex
):
    _mixed_invite(session, "RESUME02")
    _plex_step(app.test_client(), "RESUME02", "alice")

    response = app.test_client().post(
        "/join", data={"code": "RESUME02", "token": "token-bob"}
    )

    assert response.status_code == 409
    assert b"This invitation has already been used." in response.data
    assert BUSY_MESSAGE not in response.data
    assert _accounts("plex") == ["alice"]


def test_mixed_invite_creates_kavita_account_with_libraries(client, session, fake_plex):
    invitation = _mixed_invite(session, "MIXEDKAV", extra=("kavita",))
    server = next(s for s in invitation.servers if s.server_type == "kavita")
    books = Library(server_id=server.id, external_id="1", name="Books")
    comics = Library(server_id=server.id, external_id="2", name="Comics")
    session.add_all([books, comics])
    invitation.libraries.append(books)
    session.commit()

    _plex_step(client, "MIXEDKAV")
    with patch.object(
        KavitaClient, "create_user", return_value="kavita-alice"
    ) as create_user:
        response = client.post("/j/MIXEDKAV/password", data=PASSWORD)

    assert response.status_code == 302
    assert _accounts("kavita") == ["alice"]
    create_user.assert_called_once()
    assert create_user.call_args.args[:2] == ("alice", PASSWORD["password"])
    assert create_user.call_args.kwargs["library_ids"] == ["1"]


# Unset (None) is an invite from before the universal download flag. A
# Kavita-only invite (KavitaClient._do_join) treats it as downloads allowed.
@pytest.mark.parametrize(
    ("invite_allows", "download_role"), [(True, True), (False, False), (None, True)]
)
def test_mixed_invite_gives_kavita_the_invite_download_role(
    client, session, fake_plex, invite_allows, download_role
):
    invitation = _mixed_invite(session, "MIXEDKAVDL", extra=("kavita",))
    server = next(s for s in invitation.servers if s.server_type == "kavita")
    books = Library(server_id=server.id, external_id="1", name="Books")
    session.add(books)
    invitation.libraries.append(books)
    invitation.allow_downloads = invite_allows
    session.commit()

    _plex_step(client, "MIXEDKAVDL")
    with (
        patch.object(KavitaClient, "post") as post,
        patch.object(KavitaClient, "get") as get,
    ):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {
            "emailLink": "http://kavita:8096/registration/confirm-email?token=tok"
        }
        get.return_value.status_code = 200
        get.return_value.text = "[...]"
        get.return_value.json.return_value = [{"id": 7, "username": "alice"}]
        response = client.post("/j/MIXEDKAVDL/password", data=PASSWORD)

    assert response.status_code == 302
    assert _accounts("kavita") == ["alice"]
    invite = next(
        call.kwargs["json"]
        for call in post.call_args_list
        if call.args == ("/api/Account/invite",)
    )
    assert ("Download" in invite["roles"]) is download_role
    kavita_user = User.query.join(MediaServer).filter_by(server_type="kavita").one()
    assert kavita_user.token == "7"
    assert kavita_user.allow_downloads is download_role


# ─── An invitation for a number of people (#487) ────────────────────────────


def _places_used(invitation):
    from app.services.invites import places_used

    db.session.expire_all()
    return places_used([invitation])[invitation.id]


def _sign_in(browser, code, plex_user):
    return browser.post("/join", data={"code": code, "token": f"token-{plex_user}"})


def test_plex_step_and_password_step_take_one_place(
    app, session, fake_plex, media_client
):
    invitation = _mixed_invite(session, "PLACES01", max_people=2)
    browsers = {name: app.test_client() for name in ("alice", "bob")}

    # Both people do the Plex step first. Then the invitation is full, but
    # each of them can still do the password step.
    for number, (name, browser) in enumerate(browsers.items(), start=1):
        _plex_step(browser, "PLACES01", name)
        assert _places_used(invitation) == number
    assert invitation.used is True
    assert _sign_in(app.test_client(), "PLACES01", "carol").status_code == 404
    for browser in browsers.values():
        assert browser.get("/j/PLACES01/password").status_code == 200
        assert browser.post("/j/PLACES01/password", data=PASSWORD).status_code == 302
        # The password step is for one time.
        assert browser.post("/j/PLACES01/password", data=PASSWORD).status_code == 404

    assert _places_used(invitation) == 2
    assert _accounts("plex") == _accounts("jellyfin") == ["alice", "bob"]
    assert media_client.created == ["alice", "bob"]


def test_plex_steps_of_two_people_at_the_same_time(app, client, session, fake_plex):
    invitation = _mixed_invite(session, "PLACES02", max_people=2)
    others = []

    def bob_and_carol_sign_in():
        for name in ("bob", "carol"):
            others.extend(
                _in_other_thread(
                    lambda name=name: _sign_in(app.test_client(), "PLACES02", name)
                )
            )

    def share(email, *_args):
        if email == "alice@example.com":
            bob_and_carol_sign_in()

    with patch.object(plex_service, "_invite_user", share):
        _plex_step(client, "PLACES02", "alice")

    bob, carol = others
    assert bob.status_code == 302
    assert carol.status_code == 409
    assert BUSY_MESSAGE in carol.data
    assert _accounts("plex") == ["alice", "bob"]
    assert _places_used(invitation) == 2


def test_failed_plex_step_gives_the_place_back(app, session, fake_plex, monkeypatch):
    invitation = _mixed_invite(session, "PLACES03", max_people=2)

    def refuse_share(*_args):
        raise plex_service.PlexInvitationError("Plex is down")

    with monkeypatch.context() as broken:
        broken.setattr(plex_service, "_invite_user", refuse_share)
        for name in ("alice", "bob", "carol"):
            assert _sign_in(app.test_client(), "PLACES03", name).status_code == 200
    assert _places_used(invitation) == 0

    for name in ("carol", "bob"):
        _plex_step(app.test_client(), "PLACES03", name)
    assert _places_used(invitation) == 2


def test_the_plex_account_opens_the_place_in_a_new_browser(
    app, client, session, fake_plex, media_client
):
    invitation = _mixed_invite(session, "PLACES04", max_people=2, duration="30")
    _plex_step(client, "PLACES04", "alice")
    alice = User.query.filter_by(username="alice").one()
    alice.expires = expires = alice.expires - datetime.timedelta(days=20)
    session.commit()

    later = app.test_client()
    _plex_step(later, "PLACES04", "alice")
    # Another person takes the last place. The place of alice stays.
    _plex_step(app.test_client(), "PLACES04", "bob")
    assert later.post("/j/PLACES04/password", data=PASSWORD).status_code == 302

    assert _places_used(invitation) == 2
    assert media_client.created == ["alice"]
    # The expiry of alice is the same.
    session.expire_all()
    rows = User.query.join(MediaServer).filter(MediaServer.server_type == "plex")
    assert rows.filter(User.username == "alice").one().expires == expires


def test_a_deleted_plex_guest_cannot_use_the_invitation_again(
    app, client, session, fake_plex
):
    invitation = _mixed_invite(session, "PLACES05", max_people=3)
    _plex_step(client, "PLACES05", "alice")
    session.delete(User.query.filter_by(username="alice").one())
    session.commit()

    for browser in (client, app.test_client()):
        response = _sign_in(browser, "PLACES05", "alice")
        assert response.status_code == 409
        assert b"This invitation has already been used." in response.data

    assert _accounts("plex") == []
    assert _places_used(invitation) == 1


def test_retry_shares_only_the_second_plex_server(
    app, client, session, fake_plex, media_client
):
    invitation = _mixed_invite(session, "PLACES06", max_people=2, extra=("plex",))
    shares = []
    down = {"Plex": False, "Second": True}
    max(invitation.servers, key=lambda server: server.id).name = "Second"
    session.commit()

    def share(email, _code, _user_id, server):
        if down[server.name]:
            raise plex_service.PlexInvitationError("Plex is down")
        shares.append((server.name, email))

    with patch.object(plex_service, "_invite_user", share):
        assert _sign_in(client, "PLACES06", "alice").status_code == 200
        assert _places_used(invitation) == 1
        down["Second"] = False
        assert _sign_in(client, "PLACES06", "alice").status_code == 302

    names = sorted(name for name, _email in shares)
    assert names == ["Plex", "Second"]
    assert _places_used(invitation) == 1


def test_password_step_of_another_person_in_the_same_browser(
    client, session, fake_plex, media_client
):
    """The password step works for the person of the last Plex sign-in."""
    invitation = _mixed_invite(session, "PLACES07", max_people=3)
    _plex_step(client, "PLACES07", "alice")
    _plex_step(client, "PLACES07", "bob")

    assert client.post("/j/PLACES07/password", data=PASSWORD).status_code == 302

    assert media_client.created == ["bob"]
    assert _accounts("jellyfin") == ["bob"]
    assert _places_used(invitation) == 2


def test_each_person_gets_a_directory_account_in_the_password_step(
    app, session, fake_plex, media_client
):
    invitation = _mixed_invite(session, "PLACES08", max_people=2)

    with _ldap() as (_exists, create, _remove):
        for name in ("alice", "bob"):
            browser = app.test_client()
            _plex_step(browser, "PLACES08", name)
            response = browser.post("/j/PLACES08/password", data=PASSWORD)
            assert response.status_code == 302

    assert [call.kwargs["username"] for call in create.call_args_list] == [
        "alice",
        "bob",
    ]
    assert _places_used(invitation) == 2
