"""Rate limits on the sign-in, password and invite routes.

The normal test config turns the limits off. These tests use an app with the
limits on, behind a trusted proxy (TRUST_PROXY_HEADERS).
"""

import pytest
from flask_limiter.util import get_qualified_name

from app import create_app
from app.config import ProductionConfig
from app.extensions import db, limiter
from app.models import Invitation, MediaServer
from tests.conftest import TestConfig

CODE = "HOUSE12345"
WRONG_LOGIN = {"username": "testadmin", "password": "wrong-password"}


class LimitsConfig(TestConfig):
    RATELIMIT_ENABLED = True
    TRUST_PROXY_HEADERS = True


@pytest.fixture(scope="module")
def limited_app(app):
    """An app with the limits on. It uses the database of the session app."""
    return create_app(LimitsConfig)  # type: ignore[arg-type]


@pytest.fixture
def limited_client(limited_app, session):
    limiter.reset()
    yield limited_app.test_client()
    limiter.reset()


@pytest.fixture
def invitation(session):
    server = MediaServer(
        name="Home Jellyfin",
        server_type="jellyfin",
        url="http://jellyfin.invalid:8096",
        api_key="key",
    )
    invite = Invitation(code=CODE, used=False, unlimited=True)
    invite.servers = [server]
    db.session.add_all([server, invite])
    db.session.commit()
    return invite


def _statuses(responses) -> list[int]:
    return [resp.status_code for resp in responses]


def test_limits_are_on_by_default():
    assert ProductionConfig.RATELIMIT_ENABLED is True
    assert ProductionConfig.RATELIMIT_STORAGE_URI == "memory://"


def test_eleventh_login_in_a_minute_gets_429(limited_client, admin_user):
    first_ten = [limited_client.post("/login", data=WRONG_LOGIN) for _ in range(10)]
    assert _statuses(first_ten) == [200] * 10

    resp = limited_client.post("/login", data=WRONG_LOGIN)

    assert resp.status_code == 429
    assert 1 <= int(resp.headers["Retry-After"]) <= 60
    body = resp.get_data(as_text=True)
    assert "Too many attempts" in body
    assert "<html" in body
    assert "Traceback" not in body


def test_429_also_stops_the_right_password(limited_client, admin_user):
    for _ in range(10):
        limited_client.post("/login", data=WRONG_LOGIN)

    resp = limited_client.post(
        "/login", data={"username": "testadmin", "password": "TestPass123"}
    )
    assert resp.status_code == 429


def test_login_has_an_hourly_cap_too(limited_app):
    view = limited_app.view_functions["auth.login"]
    limits = limiter.limit_manager.decorated_limits(get_qualified_name(view))

    assert {str(lim.limit) for lim in limits} == {
        "10 per 1 minute",
        "50 per 1 hour",
        "100 per 1 hour",
    }
    assert {lim.methods for lim in limits} == {("post",)}


def test_login_page_loads_are_not_counted(limited_client):
    assert _statuses(limited_client.get("/login") for _ in range(30)) == [200] * 30


def test_limits_are_per_client_ip(limited_client, admin_user):
    for _ in range(11):
        limited_client.post("/login", data=WRONG_LOGIN)
    assert limited_client.post("/login", data=WRONG_LOGIN).status_code == 429

    other_ip = limited_client.post(
        "/login", data=WRONG_LOGIN, environ_base={"REMOTE_ADDR": "10.0.0.2"}
    )
    assert other_ip.status_code == 200

    # Behind the trusted proxy, the client IP comes from X-Forwarded-For.
    proxied = limited_client.post(
        "/login", data=WRONG_LOGIN, headers={"X-Forwarded-For": "203.0.113.9"}
    )
    assert proxied.status_code == 200


def test_htmx_429_is_a_fragment(limited_client):
    for _ in range(10):
        limited_client.post("/complete-2fa", headers={"HX-Request": "true"})

    resp = limited_client.post("/complete-2fa", headers={"HX-Request": "true"})

    assert resp.status_code == 429
    assert resp.headers["X-Wizarr-Request-Error"] == "rate-limit"
    assert "Retry-After" in resp.headers
    assert resp.get_data(as_text=True).startswith(
        '<div data-request-error="rate-limit">'
    )


def test_passkey_429_is_json(limited_client):
    for _ in range(10):
        limited_client.post("/webauthn/authenticate/complete", json={})

    resp = limited_client.post("/webauthn/authenticate/complete", json={})

    assert resp.status_code == 429
    assert resp.get_json()["reason"] == "rate-limit"


def test_password_reset_links_are_limited(limited_client):
    statuses = _statuses(limited_client.get("/reset/NOT-A-CODE") for _ in range(11))
    assert statuses == [200] * 10 + [429]


def test_media_join_limit_counts_each_server_type_once(limited_client):
    """The six join routes share one view function name; each has one limit."""
    statuses = _statuses(limited_client.post("/jf/join") for _ in range(21))
    assert statuses == [200] * 20 + [429]

    assert limited_client.post("/emby/join").status_code == 200


def test_household_invite_flow_on_one_shared_ip(limited_client, invitation):
    """Five people behind one reverse proxy without trusted headers.

    Each one opens the code page, loads the invite page three times, and
    submits the join form three times (two mistakes, then the real try).
    """
    bad_join = {
        "code": CODE,
        "username": "someone",
        "email": "someone@example.com",
        "password": "Password123",
        "confirm_password": "Different123",
    }
    statuses = []
    for _ in range(5):
        statuses.append(limited_client.get("/join", query_string={"code": CODE}))
        statuses.extend(limited_client.get(f"/j/{CODE}") for _ in range(3))
        statuses.extend(
            limited_client.post("/invitation/process", data=bad_join) for _ in range(3)
        )
        statuses.append(limited_client.get(f"/j/{CODE}/password"))

    assert 429 not in _statuses(statuses)


def test_test_config_keeps_the_limits_off(client, admin_user):
    statuses = _statuses(client.post("/login", data=WRONG_LOGIN) for _ in range(15))
    assert 429 not in statuses
