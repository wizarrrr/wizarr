"""The reset link of a guest on Calibre-Web NextGen.

The page has the same password rule as the join form, and it shows the reason
when CWNG refuses the password.
"""

import datetime

import pytest

from app.extensions import db
from app.models import LDAPConfiguration, MediaServer, PasswordResetToken, User
from app.services.ldap.client import LDAPClient
from app.services.media.client_base import CLIENTS
from tests.cwng_fake import PASSWORD_REFUSED
from tests.test_cwng_join import CODE, PASSWORD, _invite
from tests.test_cwng_join import cwng as cwng  # a fixture
from tests.test_password_rules import NOT_SPECIAL, RULE, WEAK


def _guest(cwng, server_type="cwng"):
    """A guest with an account and an open reset link."""
    remote_id = cwng.add_user("sam", password=PASSWORD, roles={"viewer": True})
    _invite(server_type)
    user = User(
        token=str(remote_id),
        username="sam",
        code=CODE,
        server_id=MediaServer.query.one().id,
    )
    db.session.add(user)
    db.session.flush()
    now = datetime.datetime.now(datetime.UTC)
    db.session.add(
        PasswordResetToken(
            code="RESETLINK1",
            user_id=user.id,
            created_at=now,
            expires_at=now + datetime.timedelta(hours=1),
        )
    )
    db.session.commit()
    return remote_id


def _reset(browser, password):
    return browser.post(
        "/reset/RESETLINK1",
        data={"new_password": password, "confirm_password": password},
    ).get_data(as_text=True)


@pytest.mark.parametrize("password", NOT_SPECIAL)
def test_the_reset_page_has_the_same_rule(app, session, cwng, password):
    remote_id = _guest(cwng)
    browser = app.test_client()

    assert RULE in browser.get("/reset/RESETLINK1").get_data(as_text=True)
    refused = _reset(browser, password)

    # In the help text and in the error.
    assert refused.count(RULE) == 2
    assert cwng.calls == []
    assert "Password Reset Successful!" in _reset(browser, "New-Password-2")
    assert cwng.passwords[remote_id] == "New-Password-2"


def test_the_reset_page_of_another_server_does_not_change(
    app, session, cwng, monkeypatch
):
    _guest(cwng, "jellyfin")
    monkeypatch.setattr(CLIENTS["jellyfin"], "reset_password", lambda *_args: True)
    browser = app.test_client()

    assert "special character" not in browser.get("/reset/RESETLINK1").get_data(
        as_text=True
    )
    assert "Password Reset Successful!" in _reset(browser, WEAK)


def test_the_reset_page_says_why_cwng_refused(app, session, cwng):
    remote_id = _guest(cwng)
    browser = app.test_client()
    cwng.min_length = 30

    refused = _reset(browser, "New-Password-2")

    assert PASSWORD_REFUSED.replace("'", "&#39;") in refused
    assert "Failed to reset password" not in refused
    assert cwng.passwords[remote_id] == PASSWORD
    cwng.min_length = 8

    # The refusal did not use the link. The success does.
    assert "Password Reset Successful!" in _reset(browser, "New-Password-2")
    assert cwng.passwords[remote_id] == "New-Password-2"
    assert "already been used" in _reset(browser, "New-Password-3")


@pytest.mark.parametrize(
    "answer",
    [
        RuntimeError("secret detail"),
        (401, {"error": {"code": "unauthorized", "message": "secret detail"}}),
        (404, {"error": {"code": "not_found", "message": "secret detail"}}),
        (500, {"error": {"code": "internal", "message": "secret detail"}}),
        (200, "<html>secret detail</html>"),
    ],
    ids=["exception", "token", "hidden", "error", "sign-in page"],
)
def test_the_reset_page_shows_no_other_error(app, session, cwng, answer):
    _guest(cwng)
    browser = app.test_client()
    cwng.down = answer

    refused = _reset(browser, "New-Password-2")

    assert "Failed to reset password on media server" in refused
    assert "secret detail" not in refused
    cwng.down = None
    assert "Password Reset Successful!" in _reset(browser, "New-Password-2")


def test_a_refusal_without_a_reason_shows_the_status(app, session, cwng):
    _guest(cwng)
    cwng.down = (400, "<html>secret detail</html>")

    refused = _reset(app.test_client(), "New-Password-2")

    assert "Calibre-Web NextGen returned HTTP 400" in refused
    assert "secret detail" not in refused


@pytest.mark.parametrize("ldap_ok", [True, False])
def test_a_directory_user_sees_the_reason_when_nothing_changed(
    app, session, cwng, monkeypatch, ldap_ok
):
    """One changed password is a success, as for the other servers."""
    _guest(cwng)
    User.query.one().is_ldap_user = True
    session.add(
        LDAPConfiguration(
            enabled=True, server_url="ldap://ldap.lan", user_base_dn="ou=people"
        )
    )
    session.commit()
    monkeypatch.setattr(LDAPClient, "find_user_dn", lambda *_args: "uid=sam")
    monkeypatch.setattr(LDAPClient, "change_password", lambda *_args: (ldap_ok, ""))
    cwng.min_length = 30

    page = _reset(app.test_client(), "New-Password-2")

    assert ("Password Reset Successful!" in page) is ldap_ok
    assert (PASSWORD_REFUSED.replace("'", "&#39;") in page) is not ldap_ok
