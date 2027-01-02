"""Places of an invitation for a number of people that has a Plex server (#487).

The Plex sign-in takes the place. The password step continues it.
"""

from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError

from app.models import User
from app.services import invites
from app.services.media import plex as plex_service
from tests.test_invite_password_step import (
    PASSWORD as STEP_PASSWORD,
)
from tests.test_invite_password_step import (
    _mixed_invite,
    _sign_in,
    fake_plex,
    media_client,
)
from tests.test_invite_people import (
    PASSWORD,
    _hash_of,
    _places,
    _used,
    no_email,
    servers,
)

__all__ = ["fake_plex", "media_client", "no_email", "servers"]

FORM_ROUTES = [
    "/invitation/process",
    "/jf/join",
    "/emby/join",
    "/abs/join",
    "/kavita/join",
    "/komga/join",
]


def _post_form(browser, route, code, name, email):
    return browser.post(
        route,
        data={
            "code": code,
            "username": name,
            "email": email,
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )


def test_the_list_of_form_routes_is_complete(app):
    routes = {
        rule.rule
        for rule in app.url_map.iter_rules()
        if rule.endpoint.endswith((".public_join", ".process_invitation"))
    }
    assert routes == set(FORM_ROUTES)


@pytest.mark.parametrize("extra", [(), ("jellyfin", "kavita")], ids=["plex", "mixed"])
@pytest.mark.parametrize("route", FORM_ROUTES)
def test_a_plex_invitation_ignores_an_account_form(
    app, session, servers, fake_plex, no_email, route, extra
):
    invitation = _mixed_invite(session, "PLEXFORM", max_people=2, extra=extra)
    # The names are free, and the browser is new or has opened the page.
    for name, email in (("bobby", ""), ("bobby", "alice@example.com"), ("alice", "")):
        browser = app.test_client()
        browser.get("/j/PLEXFORM")
        for client in (app.test_client(), browser):
            response = _post_form(client, route, "PLEXFORM", name, email)
            assert response.status_code == 200

    assert servers.accounts == []
    assert User.query.count() == 0
    assert _places(invitation) == []

    # The Plex sign-in takes the place, and alice gets the other accounts.
    alice = app.test_client()
    assert _sign_in(alice, "PLEXFORM", "alice").status_code == 302
    assert [place.username for place in _places(invitation)] == ["alice"]
    if extra:
        assert alice.get("/j/PLEXFORM/password").status_code == 200


@pytest.mark.parametrize("route", FORM_ROUTES)
def test_the_account_form_of_a_plex_invitation_names_the_sign_in(
    app, session, servers, fake_plex, route
):
    _mixed_invite(session, "PLEXTEXT", max_people=2)
    _sign_in(app.test_client(), "PLEXTEXT", "alice")

    response = _post_form(
        app.test_client(), route, "PLEXTEXT", "bobby", "alice@example.com"
    )

    text = response.get_data(as_text=True)
    assert "already been used" not in text
    if route == "/invitation/process":
        assert "data-plex-join" in text  # the page with the Plex button
    else:
        assert "Open your invitation link again to sign in with Plex." in text


def test_the_password_step_continues_the_place_of_the_sign_in(
    app, session, fake_plex, media_client
):
    invitation = _mixed_invite(session, "PLEXSTEP", max_people=2)
    browser = app.test_client()
    _sign_in(browser, "PLEXSTEP", "alice")
    (before,) = _places(invitation)
    _sign_in(app.test_client(), "PLEXSTEP", "bobby")

    response = browser.post("/j/PLEXSTEP/password", data=STEP_PASSWORD)

    assert response.status_code == 302
    after = {place.username: place for place in _places(invitation)}
    assert set(after) == {"alice", "bobby"}
    assert (after["alice"].id, after["alice"].used_at) == (before.id, before.used_at)
    assert len(after["alice"].servers_done) == 2
    assert len(after["bobby"].servers_done) == 1


def test_a_new_browser_gets_the_plex_server_that_failed(app, session, fake_plex):
    invitation = _mixed_invite(session, "PLEXNEXT", max_people=3, extra=("plex",))
    first, second = sorted(invitation.servers, key=lambda server: server.id)
    first_id, second_id = first.id, second.id
    down = {second_id}

    def share(email, _code, _user_id, server):
        if server.id in down:
            raise plex_service.PlexInvitationError("Plex is down")

    with patch.object(plex_service, "_invite_user", share):
        assert _sign_in(app.test_client(), "PLEXNEXT", "alice").status_code == 200
        (place,) = _places(invitation)
        assert place.servers_done == [first_id]
        used_at = place.used_at
        down.clear()
        browser = app.test_client()
        assert _sign_in(browser, "PLEXNEXT", "alice").status_code == 302

    (place,) = _places(invitation)
    assert place.servers_done == [first_id, second_id]
    assert place.used_at == used_at
    assert place.browser == _hash_of(browser)


def test_a_plex_share_that_is_not_recorded_keeps_its_place(
    app, session, fake_plex, monkeypatch
):
    invitation = _mixed_invite(session, "PLEXMARK", max_people=2)
    real = invites._mark_place_used
    failures = [OperationalError("UPDATE", {}, Exception("database is locked"))]

    def fail_once(*args):
        if failures:
            raise failures.pop()
        return real(*args)

    monkeypatch.setattr(invites, "_mark_place_used", fail_once)
    assert _sign_in(app.test_client(), "PLEXMARK", "alice").status_code == 200

    assert failures == []
    assert _used(invitation) == 1
    assert [user.username for user in invitation.users] == ["alice"]
    _sign_in(app.test_client(), "PLEXMARK", "bobby")
    assert _sign_in(app.test_client(), "PLEXMARK", "carol").status_code == 404


def test_only_the_plex_sign_in_claims_a_place(app, session):
    invitation = _mixed_invite(session, "PLEXCLAI", max_people=2)
    server_ids = [server.id for server in invitation.servers]
    guest = invites.Guest.of("alice", "alice@example.com")
    with app.test_request_context():
        assert invites.claim_invitation(invitation, server_ids, guest) is None
        assert _places(invitation) == []
        claim = invites.claim_invitation(invitation, server_ids, guest, proven=True)
        assert claim is not None
        invites.release_invitation(invitation, server_ids, claim)
        assert _places(invitation) == []
