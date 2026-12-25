"""The reset link of a guest on Calibre-Web NextGen.

The page has the same password rule as the join form.
"""

import datetime

import pytest

from app.extensions import db
from app.models import MediaServer, PasswordResetToken, User
from app.services.media.client_base import CLIENTS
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
