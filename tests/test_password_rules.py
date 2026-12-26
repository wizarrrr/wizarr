"""A server that needs a special character in the password (CWNG).

A new Calibre-Web NextGen refuses a password without one. Wizarr checks it
before it makes the first account, and only for such a server.
"""

import pytest

from app.models import User
from app.services.media.client_base import CLIENTS
from app.services.password_rules import generate_password, has_special_character
from tests.cwng_fake import password_ok
from tests.test_cwng_join import (
    CODE,
    OFFLINE,
    _creates,
    _invite,
    _join,
    _password_step,
    _rows,
)
from tests.test_cwng_join import cwng as cwng  # a fixture
from tests.test_cwng_join import jellyfin as jellyfin  # a fixture
from tests.test_invite_password_step import _plex_step
from tests.test_invite_password_step import fake_plex as fake_plex  # a fixture

RULE = (
    "Password must contain at least one uppercase letter, one lowercase letter, "
    "one number, and one special character."
)
WEAK = "InviteePassword1"
# The accent and the space are not special characters for CWNG.
NOT_SPECIAL = [WEAK, "InvitéePassword1", "Invitee Password1", "Invitee\u00a0Password1"]
MAIL = "sam@example.com"


# ─── The rule ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("character", [*"!-_.@#€²", "\N{GRINNING FACE}"])
def test_special_characters(character):
    assert has_special_character(f"Password1{character}")
    assert password_ok(f"Password1{character}")


@pytest.mark.parametrize("character", [*"aZ5 \téßжñª", "\u00a0", "字"])
def test_other_characters(character):
    assert not has_special_character(f"Password1{character}")
    assert not password_ok(f"Password1{character}")


def test_only_cwng_needs_a_special_character(app):
    needs = [name for name, client in CLIENTS.items() if client.password_needs_special]
    assert needs == ["cwng"]


def test_each_generated_password_follows_the_rules():
    passwords = {generate_password(special=True) for _ in range(5000)}

    assert len(passwords) == 5000
    assert [p for p in passwords if not password_ok(p)] == []


# ─── The join form ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("password", NOT_SPECIAL)
@pytest.mark.parametrize("servers", [("cwng",), ("jellyfin", "cwng")])
def test_the_join_form_asks_before_the_first_account(
    app, session, cwng, jellyfin, servers, password
):
    _invite(*servers)
    browser = app.test_client()

    refused = _join(browser, email=MAIL, password=password)

    assert refused.status_code == 200
    # The formatter can change the white space between the attributes.
    page = " ".join(refused.get_data(as_text=True).split())
    assert (
        f'id="password-error" class="mt-1.5 text-meta font-medium text-danger">{RULE}'
        in page
    )
    assert (jellyfin, _creates(cwng), User.query.count()) == ([], [], 0)
    assert _join(browser, email=MAIL).status_code == 302
    assert len(_rows()) == 1


def test_the_older_join_route_has_the_same_rule(app, session, cwng, jellyfin):
    _invite("jellyfin", "cwng")
    form = {
        "code": CODE,
        "username": "sam",
        "email": MAIL,
        "password": WEAK,
        "confirm_password": WEAK,
    }

    refused = app.test_client().post("/jf/join", data=form)

    assert RULE in refused.get_data(as_text=True)
    assert (jellyfin, _creates(cwng)) == ([], [])


def test_an_invitation_without_cwng_does_not_change(app, session, jellyfin):
    _invite("jellyfin")
    browser = app.test_client()

    refused = _join(browser, email=MAIL, password="inviteepassword")

    page = refused.get_data(as_text=True)
    assert "one lowercase letter, and one number." in page
    assert "special character" not in page
    assert _join(browser, email=MAIL, password=WEAK).status_code == 302
    assert jellyfin == ["sam"]


@pytest.mark.parametrize("people", [None, 2])
def test_a_retry_that_needs_no_cwng_account_has_no_rule(
    app, session, cwng, jellyfin, monkeypatch, people
):
    _invite("jellyfin", "cwng", max_people=people)
    browser = app.test_client()

    with monkeypatch.context() as patch:

        def fail(*_args):
            raise OFFLINE

        patch.setattr(CLIENTS["jellyfin"], "create_user", fail)
        assert _join(browser, email=MAIL).status_code == 302
    assert (len(_rows("cwng")), len(_rows("jellyfin"))) == (1, 0)

    assert _join(browser, email=MAIL, password=WEAK).status_code == 302
    assert (len(_rows("cwng")), len(_rows("jellyfin"))) == (1, 1)


# ─── The password step after a Plex sign-in ──────────────────────────────────


@pytest.mark.parametrize("password", NOT_SPECIAL)
def test_the_password_step_asks_before_the_first_account(
    app, session, cwng, jellyfin, fake_plex, password
):
    _invite("plex", "jellyfin", "cwng")
    browser = app.test_client()
    _plex_step(browser, CODE, plex_user="sam")

    refused = _password_step(browser, password)

    assert refused.status_code == 200
    assert RULE in refused.get_data(as_text=True)
    assert (jellyfin, _creates(cwng)) == ([], [])
    assert _password_step(browser).status_code == 302
    assert (jellyfin, len(_rows())) == (["sam"], 1)


def test_the_password_step_without_cwng_does_not_change(
    app, session, jellyfin, fake_plex
):
    _invite("plex", "jellyfin")
    browser = app.test_client()
    _plex_step(browser, CODE, plex_user="sam")

    assert _password_step(browser, WEAK).status_code == 302
    assert jellyfin == ["sam"]


def test_the_password_step_makes_a_password_that_cwng_accepts(
    app, session, cwng, fake_plex
):
    """The typed password does not count then."""
    _invite("plex", "cwng")
    browser = app.test_client()
    _plex_step(browser, CODE, plex_user="sam")

    response = browser.post(
        f"/j/{CODE}/password",
        data={"password": WEAK, "confirm": WEAK, "generate": "true"},
    )

    assert response.status_code == 302
    [payload] = _creates(cwng)
    assert payload["password"] != WEAK
    assert password_ok(payload["password"])
