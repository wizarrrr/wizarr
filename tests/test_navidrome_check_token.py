"""The Navidrome connection check signs its request the way Navidrome accepts.

Navidrome checks the Subsonic token as md5(password + salt) and nothing else
(server/subsonic/middlewares.go, validateCredentials). A token made with any
other hash is refused with error 40, "Wrong username or password", whatever
the password is.
"""

import hashlib
from unittest.mock import Mock, patch

import pytest
import requests

from app.services.servers import check_navidrome

URL = "http://navidrome.local:4533"


def _answer(status, body):
    answer = Mock(status_code=status, url=URL)
    if isinstance(body, Exception):
        answer.json.side_effect = body
    else:
        answer.json.return_value = body
    return answer


PING_OK = _answer(200, {"subsonic-response": {"status": "ok"}})
LOGIN_OK = _answer(200, {"id": "u-1", "isAdmin": True, "token": "a.b.c"})


def _ping_with(password):
    """Run the check against a fake server and return the query it sent."""
    with (
        patch("app.services.outbound.get", return_value=PING_OK) as get,
        patch("app.services.outbound.post", return_value=LOGIN_OK),
    ):
        result, message = check_navidrome(URL, password)
    assert result is True, message
    return get.call_args.kwargs["params"]


def _check_with_login(login):
    """Run the check on a server whose ping is good, with this login answer."""
    with (
        patch("app.services.outbound.get", return_value=PING_OK),
        patch("app.services.outbound.post", return_value=login) as post,
    ):
        return (*check_navidrome(URL, "s3cret"), post)


def test_token_is_the_md5_of_the_password_and_the_salt():
    """The `t` parameter is md5(password + salt), the only form Navidrome accepts."""
    params = _ping_with("s3cret")

    expected = hashlib.md5(  # noqa: S324 - the Subsonic API specifies md5
        f"s3cret{params['s']}".encode()
    ).hexdigest()
    assert params["t"] == expected


def test_password_is_not_sent_in_the_query():
    """Only the salted token goes over the wire, never the password itself."""
    params = _ping_with("s3cret")

    assert "p" not in params
    assert "s3cret" not in params.values()


def test_the_check_signs_in_to_the_native_api(app):
    """Wizarr manages the users through /auth/login and /api, not /rest."""
    ok, message, post = _check_with_login(LOGIN_OK)

    assert (ok, message) == (True, "")
    assert post.call_args.args == (f"{URL}/auth/login",)
    assert post.call_args.kwargs["json"] == {"username": "admin", "password": "s3cret"}


@pytest.mark.parametrize(
    "login",
    [
        _answer(404, "<html>not found</html>"),
        _answer(401, {"error": "Invalid username or password"}),
        _answer(200, requests.JSONDecodeError("Expecting value", "<html>", 0)),
        _answer(200, ["a.b.c"]),
    ],
    ids=["proxy-with-rest-only", "refused", "not-json", "not-an-object"],
)
def test_a_server_without_the_native_login_fails_the_check(app, login):
    with app.test_request_context():
        ok, message, _post = _check_with_login(login)

    assert ok is False
    assert "/auth/login" in message
    assert "s3cret" not in message


def test_an_account_that_is_not_an_administrator_fails_the_check(app):
    login = _answer(200, {"id": "u-1", "isAdmin": False, "token": "a.b.c"})
    with app.test_request_context():
        ok, message, _post = _check_with_login(login)

    assert ok is False
    assert "not an administrator" in message


def test_a_native_login_that_is_not_reachable_fails_the_check(app):
    with (
        app.test_request_context(),
        patch("app.services.outbound.get", return_value=PING_OK),
        patch(
            "app.services.outbound.post",
            side_effect=requests.ConnectionError("refused s3cret"),
        ),
    ):
        ok, message = check_navidrome(URL, "s3cret")

    assert ok is False
    assert "Could not connect" in message


def test_a_wrong_password_gives_a_clear_message(app):
    """Subsonic error 40 is "Wrong username or password"."""
    refused = _answer(
        200, {"subsonic-response": {"status": "failed", "error": {"code": 40}}}
    )
    with (
        app.test_request_context(),
        patch("app.services.outbound.get", return_value=refused),
        patch("app.services.outbound.post") as post,
    ):
        ok, message = check_navidrome(URL, "s3cret")

    assert ok is False
    assert "refused the password" in message
    assert "'admin'" in message
    post.assert_not_called()


def test_the_login_limit_of_navidrome_does_not_fail_the_check(app):
    """A 429 comes from the login route of Navidrome, so the route is there."""
    ok, message, _post = _check_with_login(_answer(429, "Too Many Requests"))

    assert (ok, message) == (True, "")
