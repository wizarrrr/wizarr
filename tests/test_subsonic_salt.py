"""Subsonic auth salts come from the secrets module.

The Subsonic token is md5(password + salt). The salt is sent in clear next to
the token, so it does not have to be secret, but it must not repeat. Python's
``random`` module is a seeded, predictable generator that the whole process
shares, so a salt from it can repeat.
"""

import random

import pytest

from app.models import MediaServer
from app.services import outbound
from app.services.media.navidrome import NavidromeClient
from app.services.servers import check_navidrome


def _two_salts_after_the_same_seed(make_salt):
    random.seed(1234)
    first = make_salt()
    random.seed(1234)
    second = make_salt()
    return first, second


def test_navidrome_client_salt_does_not_come_from_random(app):
    client = NavidromeClient(
        media_server=MediaServer(
            name="nd", server_type="navidrome", url="http://nd.lan", api_key="pw"
        )
    )

    def make_salt():
        return client._generate_auth_params()["s"]

    first, second = _two_salts_after_the_same_seed(make_salt)

    assert first != second
    assert len(first) >= 16


class _Ok:
    status_code = 200
    url = "http://nd.lan/rest/ping"

    def json(self):
        return {"subsonic-response": {"status": "ok"}}


class _LoginOk:
    """The answer to the sign-in that the check makes after the ping."""

    status_code = 200
    url = "http://nd.lan/auth/login"

    def json(self):
        return {"id": "u-1", "isAdmin": True, "token": "a.b.c"}


@pytest.fixture
def ping_params(monkeypatch):
    sent = []

    def fake_get(url, params=None, **kwargs):
        sent.append(params)
        return _Ok()

    monkeypatch.setattr(outbound, "get", fake_get)
    monkeypatch.setattr(outbound, "post", lambda url, **kwargs: _LoginOk())
    return sent


def test_connection_check_salt_does_not_come_from_random(ping_params):
    def make_salt():
        assert check_navidrome("http://nd.lan", "pw") == (True, "")
        return ping_params[-1]["s"]

    first, second = _two_salts_after_the_same_seed(make_salt)

    assert first != second
    assert len(first) >= 16
