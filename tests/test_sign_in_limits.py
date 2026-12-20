"""Sign-in rate limits when all visitors share one IP, and the proxy notice.

Behind a reverse proxy without TRUST_PROXY_HEADERS, Wizarr sees the IP of
the proxy for every visitor. The sign-in limits count only failed attempts,
for each client IP and username (for /complete-2fa: each pending sign-in),
with a looser ceiling for each client IP.
"""

import logging
import time
from unittest.mock import patch

import pytest

from app import create_app
from app.extensions import limiter
from app.models import WebAuthnCredential
from app.security import rate_limits
from tests.conftest import TestConfig

RIGHT = {"username": "testadmin", "password": "TestPass123"}
PROXY = {"X-Forwarded-For": "198.51.100.7"}  # REMOTE_ADDR is the proxy
NOTICE = b'id="proxy-headers-notice"'


class SharedIpConfig(TestConfig):
    RATELIMIT_ENABLED = True
    TRUST_PROXY_HEADERS = False


class TrustedProxyConfig(TestConfig):
    TRUST_PROXY_HEADERS = True
    # The limiter is global and each create_app() sets its "enabled" flag:
    # an app with limits off here would turn them off for the tests below.
    RATELIMIT_ENABLED = True


@pytest.fixture(scope="module")
def shared_ip_app(app):
    return create_app(SharedIpConfig)  # type: ignore[arg-type]


@pytest.fixture
def visitor(shared_ip_app, session):
    limiter.reset()
    yield shared_ip_app.test_client
    limiter.reset()


def _wrong(username):
    return {"username": username, "password": "wrong-password"}


def test_failures_for_other_usernames_do_not_block_the_admin(visitor, admin_user):
    for number in range(15):
        visitor().post("/login", data=_wrong(f"user{number % 3}"), headers=PROXY)

    response = visitor().post("/login", data=RIGHT, headers=PROXY)

    assert response.status_code == 302
    assert response.headers["Location"] == "/"


def test_correct_sign_ins_are_not_counted(visitor, admin_user):
    statuses = [
        visitor().post("/login", data=RIGHT, headers=PROXY).status_code
        for _ in range(15)
    ]

    assert statuses == [302] * 15


def test_failures_for_one_username_are_limited(visitor, admin_user):
    statuses = [
        visitor().post("/login", data=_wrong("testadmin"), headers=PROXY).status_code
        for _ in range(11)
    ]

    assert statuses == [200] * 10 + [429]


def test_the_ceiling_for_each_client_ip_applies_to_a_real_ip(visitor, admin_user):
    for number in range(100):
        visitor().post("/login", data=_wrong(f"user{number}"))

    response = visitor().post("/login", data=RIGHT)

    assert response.status_code == 429


def test_no_ceiling_behind_a_proxy_that_is_not_trusted(visitor, admin_user):
    """All visitors have the IP of the proxy, so only the per-username limits apply."""
    for number in range(105):
        visitor().post("/login", data=_wrong(f"user{number}"), headers=PROXY)

    response = visitor().post("/login", data=RIGHT, headers=PROXY)

    assert response.status_code == 302


def test_2fa_failures_of_another_visitor_do_not_block_the_admin(
    visitor, session, admin_user
):
    session.add(
        WebAuthnCredential(
            admin_account_id=admin_user.id,
            credential_id=b"credential-1",
            public_key=b"public-key",
            sign_count=0,
            name="Key",
        )
    )
    session.commit()
    for _ in range(11):
        visitor().post("/complete-2fa", headers=PROXY)

    admin = visitor()
    assert b'id="back-to-login"' in admin.post("/login", data=RIGHT).data
    with admin.session_transaction() as sess:
        sess["webauthn_2fa_verified"] = {"user_id": admin_user.id, "at": time.time()}

    assert admin.post("/complete-2fa", headers=PROXY).status_code == 302


def test_notice_only_behind_a_proxy_without_trusted_headers(app, admin_user):
    trusted = create_app(TrustedProxyConfig)  # type: ignore[arg-type]
    pages = {}
    for name, flask_app, headers in (
        ("proxy, not trusted", app, PROXY),
        ("no proxy", app, {}),
        ("proxy, trusted", trusted, PROXY),
    ):
        browser = flask_app.test_client()
        with browser.session_transaction() as sess:
            sess["_user_id"] = admin_user.get_id()
            sess["_fresh"] = True
        # The notice is in the "Needs you" card of the dashboard.
        pages[name] = browser.get("/needs-you-card", headers=headers).data

    assert NOTICE in pages["proxy, not trusted"]
    assert NOTICE not in pages["no proxy"]
    assert NOTICE not in pages["proxy, trusted"]


def test_untrusted_proxy_warning_is_logged_one_time(app, session, caplog):
    rate_limits._warn_untrusted_proxy.cache_clear()
    caplog.set_level(logging.WARNING, logger="wizarr.security")

    for _ in range(3):
        app.test_client().get("/login", headers=PROXY)

    warnings = [r for r in caplog.records if "TRUST_PROXY_HEADERS" in r.getMessage()]
    assert len(warnings) == 1


def test_ldap_sign_in_uses_the_same_limits(visitor, session, admin_user):
    from app.models import LDAPConfiguration

    session.add(
        LDAPConfiguration(
            enabled=True,
            server_url="ldap://ldap.example.com",
            user_base_dn="ou=people,dc=example,dc=com",
            allow_admin_bind=True,
            admin_group_dn="cn=admins,ou=groups,dc=example,dc=com",
        )
    )
    session.commit()
    try:
        with patch("app.blueprints.auth.ldap_auth.LDAPClient") as ldap:
            ldap.return_value.authenticate_user.return_value = (False, {})
            statuses = [
                visitor()
                .post("/login", data={**_wrong("dora"), "auth_method": "ldap"})
                .status_code
                for _ in range(11)
            ]
            other = visitor().post(
                "/login", data={**_wrong("erin"), "auth_method": "ldap"}
            )
    finally:
        LDAPConfiguration.query.delete()
        session.commit()

    assert statuses == [200] * 10 + [429]
    assert other.status_code == 200


def test_2fa_posts_without_a_pending_sign_in_are_counted_for_the_client_ip(visitor):
    statuses = [visitor().post("/complete-2fa").status_code for _ in range(11)]

    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429


def test_failed_sign_in_log_shows_the_username_as_one_quoted_value(
    client, session, caplog
):
    caplog.set_level(logging.WARNING)

    client.post("/login", data={"username": "x\nAUTH OK: admin", "password": "y"})

    lines = [r.getMessage() for r in caplog.records if "AUTH FAIL" in r.getMessage()]
    assert len(lines) == 1
    assert "\n" not in lines[0]
    assert "'x\\nAUTH OK: admin'" in lines[0]


def test_normalized_usernames_share_one_limit(app):
    """The limit key uses the same name comparison as the sign-in."""
    from app.blueprints.auth.routes import _sign_in_key

    keys = set()
    for typed in ("sam", "SAM", "\u017fam", "\u017fAM", " Sam\u00a0"):
        with app.test_request_context(
            "/login", method="POST", data={"username": typed}
        ):
            keys.add(_sign_in_key())

    assert len(keys) == 1
