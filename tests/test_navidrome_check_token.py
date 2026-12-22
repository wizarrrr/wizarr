"""The Navidrome connection check signs its request the way Navidrome accepts.

Navidrome checks the Subsonic token as md5(password + salt) and nothing else
(server/subsonic/middlewares.go, validateCredentials). A token made with any
other hash is refused with error 40, "Wrong username or password", whatever
the password is.
"""

import hashlib
import threading
import time
from unittest.mock import Mock, patch

import pytest
import requests

from app.services.media import client_base
from app.services.media.navidrome import NavidromeClient
from app.services.servers import check_navidrome
from tests.navidrome_fake import PASSWORD, URL, FakeNavidrome


def _answer(status, body):
    answer = Mock(status_code=status, url=URL)
    answer.json.return_value = body
    return answer


PING_OK = _answer(200, {"subsonic-response": {"status": "ok"}})


@pytest.fixture
def navidrome(monkeypatch):
    """The native API of a fake Navidrome. The ping of each check is good."""
    fake = FakeNavidrome()
    monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
    with patch("app.services.outbound.get", return_value=PING_OK):
        yield fake


def _ping_with(password):
    """Run the check against a fake server and return the query it sent."""
    fake = FakeNavidrome()
    fake.password = password
    with (
        patch("app.services.outbound.get", return_value=PING_OK) as get,
        patch.object(client_base, "get_http_session", lambda: fake),
    ):
        result, message = check_navidrome(URL, password)
    assert result is True, message
    return get.call_args.kwargs["params"]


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


def test_the_check_signs_in_to_the_native_api(app, navidrome):
    """Wizarr manages the users through /auth/login and /api, not /rest."""
    assert check_navidrome(URL, PASSWORD) == (True, "")

    assert navidrome.paths[0] == "POST /auth/login"
    assert navidrome.calls[0][2]["json"] == {"username": "admin", "password": PASSWORD}
    # One small request shows that the token works for the user list.
    assert navidrome.paths[1] == "GET /api/user"
    assert navidrome.calls[1][2]["params"] == {"_start": 0, "_end": 1}


def test_the_checks_and_the_clients_share_one_login(app, navidrome):
    """Navidrome allows 5 logins in 20 seconds from one address.

    The Servers page checks each server when it opens. With a login for each
    check, five pages used up the limit, and the next invitation failed with
    HTTP 429.
    """
    for _ in range(6):
        assert check_navidrome(URL, PASSWORD) == (True, "")
    client = NavidromeClient.for_credentials(URL, PASSWORD)
    client.create_user("sam", "Password-1", "sam@example.com")

    assert navidrome.logins == 1
    assert navidrome.user("sam") is not None


def test_the_check_of_a_saved_server_uses_the_token_that_wizarr_has(app, navidrome):
    NavidromeClient.for_credentials(URL, PASSWORD)._native_users()
    assert navidrome.logins == 1

    assert check_navidrome(f"{URL}/", PASSWORD) == (True, "")

    assert navidrome.logins == 1


def test_the_check_renews_a_token_that_is_no_longer_valid(app, navidrome):
    assert check_navidrome(URL, PASSWORD) == (True, "")
    navidrome.expire_tokens()

    assert check_navidrome(URL, PASSWORD) == (True, "")

    assert navidrome.logins == 2


def test_callers_at_the_same_time_log_in_one_time(app, navidrome):
    """Five threads without a token: the first logs in, the others wait for it."""
    original = navidrome._login

    def slow_login(body):
        time.sleep(0.05)
        return original(body)

    navidrome._login = slow_login
    barrier = threading.Barrier(5)
    results = []

    def call():
        client = NavidromeClient.for_credentials(URL, PASSWORD)
        barrier.wait()
        results.append(len(client._native_users()))

    threads = [threading.Thread(target=call) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert results == [1] * 5
    assert navidrome.logins == 1


class _CountingLock:
    """A lock that counts the callers that came to it, also the waiting ones."""

    def __init__(self):
        self._lock = threading.Lock()
        self._count = threading.Lock()
        self.arrived = 0

    def __enter__(self):
        with self._count:
            self.arrived += 1
        self._lock.acquire()
        return self

    def __exit__(self, *_exc):
        self._lock.release()


def _wait_until(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


def test_a_failed_login_is_given_to_the_callers_that_wait(app, navidrome):
    """Eight callers and a wrong password make one login, not eight.

    The first caller logs in while the seven others wait on the lock. Each
    of them gets the failure of that login. A call that comes later logs in
    again: the failure is not kept for it.
    """
    from app.services.media.navidrome import NavidromeLoginError

    wrong = "wrong-password"
    lock = _CountingLock()
    NavidromeClient._native_login_locks[(URL, wrong)] = lock
    original = navidrome._login

    def login_when_all_wait(body):
        _wait_until(lambda: lock.arrived >= 8)
        return original(body)

    navidrome._login = login_when_all_wait
    errors = []

    def call():
        try:
            NavidromeClient.for_credentials(URL, wrong)._native_users()
        except Exception as exc:  # the test checks each error
            errors.append(exc)

    threads = [threading.Thread(target=call) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert navidrome.logins == 1
    assert len(errors) == 8
    for error in errors:
        assert isinstance(error, NavidromeLoginError)
        assert error.reason == "password"
        assert "refused the password" in str(error)
        assert wrong not in str(error)

    # A retry logs in again.
    client = NavidromeClient.for_credentials(URL, wrong)
    with pytest.raises(NavidromeLoginError, match="refused the password"):
        client._native_users()
    assert navidrome.logins == 2

    # The admin sets this password on Navidrome: the next call works.
    navidrome.password = wrong
    assert len(client._native_users()) == 1
    assert navidrome.logins == 3


def test_a_corrected_password_in_wizarr_logs_in_again(app, navidrome):
    from app.services.media.navidrome import NavidromeLoginError

    with pytest.raises(NavidromeLoginError):
        NavidromeClient.for_credentials(URL, "wrong-password")._native_users()

    assert len(NavidromeClient.for_credentials(URL, PASSWORD)._native_users()) == 1
    assert navidrome.logins == 2


@pytest.mark.parametrize(
    "login",
    [
        (404, "<html>not found</html>"),
        (500, {"error": "Unknown error"}),
        (200, "<html>Sign in</html>"),
        (200, ["a.b.c"]),
        (200, {"id": "nd-1", "isAdmin": True}),
    ],
    ids=[
        "proxy-with-rest-only",
        "server-error",
        "not-json",
        "not-an-object",
        "no-token",
    ],
)
def test_a_server_without_the_native_login_fails_the_check(app, navidrome, login):
    navidrome.fail["POST", "/auth/login"] = login
    with app.test_request_context():
        ok, message = check_navidrome(URL, PASSWORD)

    assert ok is False
    assert "/auth/login" in message
    assert PASSWORD not in message


def test_a_user_list_that_is_not_there_fails_the_check(app, navidrome):
    """A proxy that passes /auth and not /api."""
    navidrome.fail["GET", "/api/user"] = (404, "<html>not found</html>")
    with app.test_request_context():
        ok, message = check_navidrome(URL, PASSWORD)

    assert ok is False
    assert "/api" in message


@pytest.mark.parametrize("where", ["login", "list"])
def test_an_account_that_is_not_an_administrator_fails_the_check(app, navidrome, where):
    if where == "login":
        navidrome.users["nd-1"]["isAdmin"] = False
    else:
        navidrome.fail["GET", "/api/user"] = (403, {"error": "Permission denied"})
    with app.test_request_context():
        ok, message = check_navidrome(URL, PASSWORD)

    assert ok is False
    assert "not an administrator" in message


def test_a_native_api_that_is_not_reachable_fails_the_check(app, navidrome):
    navidrome.fail["POST", "/auth/login"] = requests.ConnectionError(
        f"refused {PASSWORD}"
    )
    with app.test_request_context():
        ok, message = check_navidrome(URL, PASSWORD)

    assert ok is False
    assert "Could not connect" in message
    assert PASSWORD not in message


def test_a_wrong_password_gives_a_clear_message(app):
    """Subsonic error 40 is "Wrong username or password"."""
    refused = _answer(
        200, {"subsonic-response": {"status": "failed", "error": {"code": 40}}}
    )
    fake = FakeNavidrome()
    with (
        app.test_request_context(),
        patch("app.services.outbound.get", return_value=refused),
        patch.object(client_base, "get_http_session", lambda: fake),
    ):
        ok, message = check_navidrome(URL, "s3cret")

    assert ok is False
    assert "refused the password" in message
    assert "'admin'" in message
    assert fake.calls == []


def test_the_login_limit_of_navidrome_does_not_fail_the_check(app, navidrome):
    """A 429 comes from the login route of Navidrome, so the route is there."""
    navidrome.fail["POST", "/auth/login"] = (429, "Too Many Requests")

    assert check_navidrome(URL, PASSWORD) == (True, "")


def test_a_good_check_needs_no_request(navidrome):
    """A translated message is made only for a failure."""
    from flask import has_request_context

    results = []

    def check_in_a_thread():
        # A new thread has no request and no app context of the test.
        results.append(has_request_context())
        results.append(check_navidrome(URL, PASSWORD))

    thread = threading.Thread(target=check_in_a_thread)
    thread.start()
    thread.join(timeout=60)

    assert results == [False, (True, "")]
