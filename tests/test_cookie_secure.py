"""The Secure attribute of the session and "remember me" cookies.

With the default "auto" value, the cookies get Secure on each request that
Flask sees as HTTPS. Plain-HTTP installs keep cookies that work. Explicit
true or false values apply to all requests.
"""

import re

import pytest

from app import create_app
from app.config import env_cookie_secure
from tests.conftest import TestConfig

SIGN_IN = {"username": "testadmin", "password": "TestPass123", "remember": "on"}
SECURE = re.compile(r";\s*Secure(;|$)", re.IGNORECASE)


class TrustedProxyConfig(TestConfig):
    TRUST_PROXY_HEADERS = True


class SecureOffConfig(TestConfig):
    SESSION_COOKIE_SECURE = False
    SESSION_COOKIE_SECURE_AUTO = False
    REMEMBER_COOKIE_SECURE = False
    REMEMBER_COOKIE_SECURE_AUTO = False


class SecureOnConfig(TestConfig):
    SESSION_COOKIE_SECURE = True
    SESSION_COOKIE_SECURE_AUTO = False
    REMEMBER_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE_AUTO = False


def _cookies(response) -> dict[str, str]:
    return {
        header.split("=", 1)[0]: header
        for header in response.headers.getlist("Set-Cookie")
    }


def _sign_in(flask_app, base_url, headers=None):
    response = flask_app.test_client().post(
        "/login", data=SIGN_IN, base_url=base_url, headers=headers or {}
    )
    assert response.status_code == 302
    cookies = _cookies(response)
    assert {"session", "remember_token"} <= cookies.keys()
    return cookies


def _all_secure(cookies) -> bool:
    return all(SECURE.search(cookies[name]) for name in ("session", "remember_token"))


def _none_secure(cookies) -> bool:
    return not any(SECURE.search(header) for header in cookies.values())


def test_cookies_are_secure_on_https(app, admin_user):
    assert _all_secure(_sign_in(app, "https://wizarr.example"))


def test_cookies_work_over_plain_http(app, admin_user):
    assert _none_secure(_sign_in(app, "http://wizarr.lan"))


def test_https_behind_a_trusted_proxy(app, admin_user):
    trusted = create_app(TrustedProxyConfig)  # type: ignore[arg-type]
    proxied = {"X-Forwarded-Proto": "https"}

    assert _all_secure(_sign_in(trusted, "http://wizarr.lan", proxied))
    # Without TRUST_PROXY_HEADERS, the header does not change the scheme.
    assert _none_secure(_sign_in(app, "http://wizarr.lan", proxied))


def test_explicit_values_apply_to_all_requests(app, admin_user):
    secure_off = create_app(SecureOffConfig)  # type: ignore[arg-type]
    secure_on = create_app(SecureOnConfig)  # type: ignore[arg-type]

    assert _none_secure(_sign_in(secure_off, "https://wizarr.example"))
    assert _all_secure(_sign_in(secure_on, "http://wizarr.lan"))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, (False, True)),
        ("auto", (False, True)),
        ("true", (True, False)),
        ("false", (False, False)),
    ],
)
def test_cookie_secure_setting(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    else:
        monkeypatch.setenv("SESSION_COOKIE_SECURE", value)

    assert env_cookie_secure("SESSION_COOKIE_SECURE") == expected


# ── Dashboard notice ────────────────────────────────────────────────────────

NOTICE = b'id="proxy-headers-notice"'
COOKIE_NOTE = b"without the Secure attribute"
HTTPS_PROXY = {"X-Forwarded-Proto": "https"}


def _dashboard(flask_app, admin_user, headers) -> bytes:
    browser = flask_app.test_client()
    with browser.session_transaction() as sess:
        sess["_user_id"] = admin_user.get_id()
        sess["_fresh"] = True
    # The notice is in the "Needs you" card of the dashboard.
    response = browser.get("/needs-you-card", headers=headers)
    assert response.status_code == 200
    return response.data


def test_notice_for_https_through_a_proxy_that_is_not_trusted(app, admin_user):
    """The proxy says HTTPS, Flask sees HTTP: the cookies have no Secure."""
    page = _dashboard(app, admin_user, HTTPS_PROXY)

    assert NOTICE in page
    assert COOKIE_NOTE in page


def test_no_cookie_note_when_the_cookies_get_secure(app, admin_user):
    trusted = create_app(TrustedProxyConfig)  # type: ignore[arg-type]
    secure_on = create_app(SecureOnConfig)  # type: ignore[arg-type]

    assert NOTICE not in _dashboard(trusted, admin_user, HTTPS_PROXY)
    assert COOKIE_NOTE not in _dashboard(secure_on, admin_user, HTTPS_PROXY)
    assert NOTICE not in _dashboard(app, admin_user, {})  # plain HTTP, no proxy
    page = _dashboard(app, admin_user, {"X-Forwarded-For": "198.51.100.7"})
    assert NOTICE in page
    assert COOKIE_NOTE not in page


class PrefixedRememberCookieConfig(TestConfig):
    REMEMBER_COOKIE_NAME = "__Secure-wz"
    REMEMBER_COOKIE_PATH = "/admin"
    REMEMBER_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE_AUTO = False


def _attributes(header: str) -> set[str]:
    return {part.strip().lower() for part in header.split(";")[1:]}


def test_logout_deletes_the_remember_cookie_with_its_attributes(app, admin_user):
    """A browser changes a __Secure- cookie only with a Secure Set-Cookie."""
    prefixed = create_app(PrefixedRememberCookieConfig)  # type: ignore[arg-type]
    browser = prefixed.test_client()
    signed_in = browser.post("/login", data=SIGN_IN)
    assert signed_in.status_code == 302

    response = browser.post("/logout")

    deleted = _cookies(response)["__Secure-wz"]
    attributes = _attributes(deleted)
    assert {"secure", "httponly", "path=/admin", "samesite=lax"} <= attributes
    assert "max-age=0" in attributes


def test_logout_over_https_deletes_the_auto_remember_cookie_with_secure(
    app, admin_user
):
    browser = app.test_client()
    browser.post("/login", data=SIGN_IN, base_url="https://wizarr.example")

    response = browser.post("/logout", base_url="https://wizarr.example")

    attributes = _attributes(_cookies(response)["remember_token"])
    assert {"secure", "httponly", "samesite=lax"} <= attributes
