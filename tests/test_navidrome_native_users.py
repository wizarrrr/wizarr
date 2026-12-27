"""Navidrome user management uses the native REST API.

Navidrome answers 501 to the Subsonic ``createUser``, ``updateUser`` and
``deleteUser`` (server/subsonic/api.go), so Wizarr could not create, change
or delete a Navidrome user. The client now signs in with ``POST /auth/login``
and manages users through ``/api/user`` with the ``x-nd-authorization``
header.

Wizarr stores the native id of a Navidrome user (``User.token``). The tests
for the key and for the rows of before are in ``test_navidrome_user_key.py``.

The first version of these tests comes from #1491.
"""

import logging

import pytest
import requests

from app.models import Library, MediaServer, User
from app.services.media import client_base
from app.services.media.navidrome import NavidromeClient, NavidromeUsernameTaken
from app.services.password_reset import create_reset_token
from tests.navidrome_fake import CREATED_AT, PASSWORD, URL, FakeNavidrome, library_puts


@pytest.fixture
def server(session, clear_media_caches):
    row = MediaServer(name="nd", server_type="navidrome", url=URL, api_key=PASSWORD)
    session.add(row)
    session.commit()
    for external_id, name in (("1", "Music Library"), ("2", "Second")):
        session.add(Library(external_id=external_id, name=name, server_id=row.id))
    session.commit()
    return row


@pytest.fixture
def navidrome(monkeypatch):
    def install(**kwargs):
        fake = FakeNavidrome(**kwargs)
        monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
        return fake

    return install


def _client(server):
    return NavidromeClient(media_server=server)


def _id(fake, username):
    """The native id of a user, which is the key that Wizarr stores."""
    return fake.user(username)["id"]


# ─── login and token ─────────────────────────────────────────────────────────


def test_requests_send_the_token_of_the_admin_login(server, navidrome):
    fake = navidrome()

    _client(server).create_user("sam", "Password-1", "sam@example.com")

    _method, _path, login = fake.calls[0]
    assert fake.paths[0] == "POST /auth/login"
    assert login["json"] == {"username": "admin", "password": PASSWORD}
    token = next(iter(fake.tokens))
    for _method, path, kwargs in fake.calls[1:]:
        assert path.startswith("/api/")
        assert kwargs["headers"]["x-nd-authorization"] == f"Bearer {token}"


def test_the_clients_of_a_server_log_in_one_time(server, navidrome):
    """Navidrome allows 5 logins in 20 seconds from one address by default."""
    fake = navidrome()

    for name in ("sam", "kim", "lee", "ann", "joe", "max"):
        _client(server).create_user(name, "Password-1", f"{name}@example.com")
    _client(server).delete_user(_id(fake, "sam"))

    assert fake.logins == 1
    assert len(fake.users) == 6


def test_a_new_password_in_wizarr_logs_in_again(session, server, navidrome):
    fake = navidrome()
    _client(server).create_user("sam", "Password-1", "sam@example.com")
    fake.password = server.api_key = "new-admin-password"
    session.commit()

    _client(server).delete_user(_id(fake, "sam"))

    assert fake.logins == 2
    assert fake.user("sam") is None


def test_an_expired_token_is_renewed_one_time(server, navidrome):
    fake = navidrome()
    client = _client(server)
    client.create_user("sam", "Password-1", "sam@example.com")
    fake.expire_tokens()

    client.update_user(_id(fake, "sam"), {"email": "new@example.com"})

    assert fake.logins == 2
    assert fake.user("sam")["email"] == "new@example.com"


def test_a_second_401_is_raised(server, navidrome):
    fake = navidrome()
    fake.fail["GET", "/api/user"] = (401, {"error": "Not authenticated"})

    with pytest.raises(requests.HTTPError) as error:
        _client(server)._native_users()

    assert error.value.response.status_code == 401
    # The first login, and one more after the first 401. Not a third.
    assert fake.logins == 2
    assert len(fake.requests_to("GET", "/api/user")) == 2


def test_a_wrong_admin_password_gives_a_clear_error(server, navidrome):
    fake = navidrome()
    fake.password = "changed-on-navidrome"

    with pytest.raises(ValueError, match="refused the password") as error:
        _client(server).create_user("sam", "Password-1", "sam@example.com")

    assert "admin" in str(error.value)
    assert fake.logins == 1
    assert fake.user("sam") is None


def test_a_proxy_that_has_only_rest_gives_a_clear_error(server, navidrome):
    fake = navidrome()
    fake.fail["POST", "/auth/login"] = (404, "<html>not found</html>")

    with pytest.raises(ValueError, match=r"/auth/login.*/api") as error:
        _client(server).create_user("sam", "Password-1", "sam@example.com")

    assert "404" in str(error.value)


def test_the_login_limit_of_navidrome_gives_a_clear_error(server, navidrome):
    fake = navidrome()
    fake.fail["POST", "/auth/login"] = (429, "Too Many Requests\n")

    with pytest.raises(ValueError, match="too many logins"):
        _client(server).create_user("sam", "Password-1", "sam@example.com")

    assert fake.logins == 0
    assert len(fake.requests_to("POST", "/auth/login")) == 1


def test_user_management_never_calls_subsonic(server, navidrome):
    fake = navidrome()
    fake.fail["POST", "/auth/login"] = (404, "<html>not found</html>")
    client = _client(server)

    for call in (
        lambda: client.create_user("sam", "Password-1", "sam@example.com"),
        lambda: client.update_user("nd-2", {"email": "new@example.com"}),
        lambda: client.delete_user("nd-2"),
    ):
        with pytest.raises(ValueError, match="/auth/login"):
            call()

    assert not [path for path in fake.paths if "/rest/" in path]


# ─── create ──────────────────────────────────────────────────────────────────


def test_create_user_posts_the_native_payload(server, navidrome):
    fake = navidrome()

    key = _client(server).create_user("sam", "Password-1", "sam@example.com")

    # Wizarr keeps the native id as the key of a Navidrome user.
    assert key == _id(fake, "sam")
    (_method, _path, kwargs) = fake.requests_to("POST", "/api/user")[0]
    sent = dict(kwargs["json"])
    # Not the password of the invitee: see the tests of the last step below.
    assert sent.pop("password") != "Password-1"
    assert sent == {
        "userName": "sam",
        "name": "sam",
        "email": "sam@example.com",
        "isAdmin": False,
    }
    assert fake.passwords[fake.user("sam")["id"]] == "Password-1"


def test_a_new_user_is_never_an_admin(server, navidrome):
    fake = navidrome()

    with pytest.raises(ValueError, match="administrator"):
        _client(server).create_user(
            "sam", "Password-1", "sam@example.com", is_admin=True
        )

    assert fake.user("sam") is None
    assert not fake.requests_to("POST", "/api/user")


@pytest.mark.parametrize("allow_downloads", [True, False])
def test_create_user_accepts_the_download_flag(server, navidrome, allow_downloads):
    """Navidrome has no download setting for each user. False is not an error."""
    fake = navidrome()

    _client(server).create_user(
        "sam", "Password-1", "sam@example.com", allow_downloads=allow_downloads
    )

    assert fake.user("sam") is not None
    (_method, _path, kwargs) = fake.requests_to("POST", "/api/user")[0]
    assert "download" not in str(kwargs["json"]).lower()


def test_the_download_flag_is_logged_one_time_at_debug_level(
    server, navidrome, caplog, monkeypatch
):
    navidrome()
    monkeypatch.setattr(NavidromeClient, "_download_flag_logged", False)

    with caplog.at_level(logging.DEBUG):
        for name in ("sam", "kim"):
            _client(server).create_user(
                name, "Password-1", f"{name}@example.com", allow_downloads=False
            )

    records = [r for r in caplog.records if "download setting" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.DEBUG]


@pytest.mark.parametrize("taken", ["sam", "SAM"])
def test_a_username_that_exists_is_refused(server, navidrome, taken):
    """Navidrome compares usernames without case (user_repository.go)."""
    fake = navidrome()
    fake.add_user("sam", password="Password-0", email="first@example.com")
    before = dict(fake.user("sam"))

    with pytest.raises(NavidromeUsernameTaken):
        _client(server).create_user(taken, "Password-1", "second@example.com")

    assert fake.user("sam") == before
    assert fake.passwords[before["id"]] == "Password-0"
    assert len(fake.users) == 2
    assert not library_puts(fake)
    assert not fake.requests_to("DELETE")


def test_a_username_taken_during_the_create_is_refused(server, navidrome):
    """Navidrome answers 400 ``ra.validation.unique`` (user_repository.go)."""
    fake = navidrome()
    fake.fail["POST", "/api/user"] = (
        400,
        {"errors": {"userName": "ra.validation.unique"}},
    )

    with pytest.raises(NavidromeUsernameTaken):
        _client(server).create_user("sam", "Password-1", "sam@example.com")

    assert not fake.requests_to("DELETE")


def test_create_without_an_id_in_the_answer_fails(server, navidrome, caplog):
    fake = navidrome()
    fake.fail["POST", "/api/user"] = (200, {})

    with (
        caplog.at_level(logging.ERROR),
        pytest.raises(ValueError, match="did not return the id"),
    ):
        _client(server).create_user("sam", "Password-1", "sam@example.com")

    # Without the id, Wizarr cannot know which account it made: no delete.
    assert not fake.requests_to("DELETE")
    assert "Check in Navidrome" in caplog.text


# ─── the password comes last ─────────────────────────────────────────────────


def test_the_account_gets_the_password_of_the_invitee_as_the_last_step(
    server, navidrome
):
    """Until the libraries are set, nobody knows the password of the account."""
    fake = navidrome()

    sam = _client(server).create_user(
        "sam", "Password-1", "sam@example.com", library_ids=["2"]
    )

    first = fake.requests_to("POST", "/api/user")[0][2]["json"]["password"]
    assert len(first) >= 32
    assert fake.paths[-4:] == [
        "POST /api/user",
        f"PUT /api/user/{sam}/library",
        f"GET /api/user/{sam}",
        f"PUT /api/user/{sam}",
    ]
    assert fake.passwords[sam] == "Password-1"
    assert fake.user("sam")["email"] == "sam@example.com"
    assert fake.libraries_of("sam") == [2]


def test_each_account_starts_with_a_different_password(server, navidrome):
    fake = navidrome()
    client = _client(server)

    client.create_user("sam", "Password-1", "sam@example.com")
    client.create_user("kim", "Password-1", "kim@example.com")

    first, second = (
        kwargs["json"]["password"]
        for _method, _path, kwargs in fake.requests_to("POST", "/api/user")
    )
    assert first != second


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_a_failure_of_the_last_step_deletes_the_new_account(server, navidrome, method):
    fake = navidrome()
    fake.add_user("kim")
    original = fake._answer

    def answer(verb, path, kwargs):
        if verb == method and path == "/api/user/nd-3":
            return 500, {"error": "database is locked"}
        return original(verb, path, kwargs)

    fake._answer = answer

    with pytest.raises(requests.HTTPError):
        _client(server).create_user("sam", "Password-1", "sam@example.com")

    assert fake.user("sam") is None
    assert fake.user("kim") is not None


def test_a_lost_answer_to_the_last_step_deletes_the_new_account(server, navidrome):
    """The password can be set or not: Wizarr does not know, so no account."""
    fake = navidrome()
    fake.lose_answer.add(("PUT", "/api/user/nd-2"))

    with pytest.raises(requests.ReadTimeout):
        _client(server).create_user("sam", "Password-1", "sam@example.com")

    assert fake.user("sam") is None


def test_a_lost_answer_to_the_create_leaves_an_account_that_nobody_can_use(
    server, navidrome, caplog
):
    """Without the id, Wizarr deletes nothing. The admin gets the name to check."""
    fake = navidrome()
    fake.lose_answer.add(("POST", "/api/user"))

    with caplog.at_level(logging.ERROR), pytest.raises(requests.ReadTimeout):
        _client(server).create_user(
            "sam", "Password-1", "sam@example.com", library_ids=["2"]
        )

    # Navidrome made the account. It does not have the password of the invitee.
    account = fake.user("sam")
    assert account is not None
    assert fake.passwords[account["id"]] != "Password-1"
    assert not fake.requests_to("DELETE")
    assert not library_puts(fake)
    assert "'sam'" in caplog.text
    assert "Check in Navidrome" in caplog.text
    assert fake.passwords[account["id"]] not in caplog.text


def test_a_refused_create_does_not_tell_the_admin_to_check(server, navidrome, caplog):
    fake = navidrome()
    fake.fail["POST", "/api/user"] = (403, {"error": "Permission denied"})

    with caplog.at_level(logging.ERROR), pytest.raises(requests.HTTPError):
        _client(server).create_user("sam", "Password-1", "sam@example.com")

    assert "Check in Navidrome" not in caplog.text


# ─── libraries ───────────────────────────────────────────────────────────────


def test_create_user_sets_the_libraries(server, navidrome):
    fake = navidrome()

    _client(server).create_user(
        "sam", "Password-1", "sam@example.com", library_ids=["2"]
    )

    assert fake.libraries_of("sam") == [2]
    user_id = fake.user("sam")["id"]
    (_method, _path, kwargs) = fake.requests_to("PUT", f"/api/user/{user_id}/library")[
        0
    ]
    assert kwargs["json"] == {"libraryIds": [2]}


def test_create_user_without_libraries_keeps_the_navidrome_default(server, navidrome):
    fake = navidrome()

    _client(server).create_user("sam", "Password-1", "sam@example.com")

    assert fake.libraries_of("sam") == [1]
    assert not library_puts(fake)


def test_a_library_that_navidrome_no_longer_has_is_left_out(server, navidrome):
    fake = navidrome()

    _client(server).create_user(
        "sam", "Password-1", "sam@example.com", library_ids=["2", "9"]
    )

    assert fake.libraries_of("sam") == [2]


def test_no_account_when_no_invited_library_exists(server, navidrome):
    fake = navidrome()

    with pytest.raises(ValueError, match="librar"):
        _client(server).create_user(
            "sam", "Password-1", "sam@example.com", library_ids=["9"]
        )

    assert fake.user("sam") is None
    assert not fake.requests_to("POST", "/api/user")


@pytest.mark.parametrize(
    "failure",
    [
        (500, "Failed to set user libraries\n"),
        (200, []),
        (200, [{"id": 1, "name": "Music Library"}, {"id": 2, "name": "Second"}]),
        requests.ConnectionError("connection reset"),
    ],
    ids=["status-500", "no-library", "more-libraries", "connection-error"],
)
def test_a_library_failure_deletes_the_new_account(server, navidrome, failure):
    fake = navidrome()
    fake.add_user("kim")
    client = _client(server)
    original = fake._answer

    def answer(method, path, kwargs):
        if method == "PUT" and path.endswith("/library"):
            if isinstance(failure, Exception):
                raise failure
            return failure
        return original(method, path, kwargs)

    fake._answer = answer

    with pytest.raises((ValueError, requests.RequestException)):
        client.create_user("sam", "Password-1", "sam@example.com", library_ids=["2"])

    # The new account had the default library, not the invited one. It is gone.
    assert fake.user("sam") is None
    assert fake.user("kim") is not None
    assert fake.user("admin") is not None


def test_a_failed_rollback_is_logged_for_the_admin(server, navidrome, caplog):
    fake = navidrome()
    original = fake._answer

    def answer(method, path, kwargs):
        if method == "PUT" and path.endswith("/library"):
            return 500, "Failed to set user libraries\n"
        if method == "DELETE":
            return 500, {"error": "database is locked"}
        return original(method, path, kwargs)

    fake._answer = answer

    with caplog.at_level(logging.ERROR), pytest.raises(requests.HTTPError):
        _client(server).create_user(
            "sam", "Password-1", "sam@example.com", library_ids=["2"]
        )

    assert "sam" in caplog.text
    assert "Delete it in Navidrome" in caplog.text


def test_a_server_before_multi_library_skips_the_libraries(server, navidrome):
    """Before v0.58.0 Navidrome has one library and no library routes."""
    fake = navidrome(multi_library=False)

    key = _client(server).create_user(
        "sam", "Password-1", "sam@example.com", library_ids=["1"]
    )

    assert key == _id(fake, "sam")
    assert not library_puts(fake)


def test_update_user_libraries_sets_the_named_libraries(server, navidrome):
    fake = navidrome()
    client = _client(server)
    client.create_user("sam", "Password-1", "sam@example.com")

    assert client.update_user_libraries(_id(fake, "sam"), ["Second"]) is True
    assert fake.libraries_of("sam") == [2]

    # None is "all libraries" in Wizarr.
    assert client.update_user_libraries(_id(fake, "sam"), None) is True
    assert fake.libraries_of("sam") == [1, 2]


def test_all_libraries_is_refused_when_all_are_off_in_wizarr(
    session, server, navidrome
):
    fake = navidrome()
    client = _client(server)
    sam = client.create_user("sam", "Password-1", "sam@example.com", library_ids=["2"])
    for library in Library.query.filter_by(server_id=server.id):
        library.enabled = False
    session.commit()

    assert client.update_user_libraries(sam, None) is False
    assert fake.libraries_of("sam") == [2]


def test_update_user_libraries_reports_a_failure(server, navidrome):
    fake = navidrome(multi_library=False)
    client = _client(server)
    client.create_user("sam", "Password-1", "sam@example.com")

    assert client.update_user_libraries(_id(fake, "sam"), ["Second"]) is False
    assert client.update_user_libraries("ghost", ["Second"]) is False
    assert not library_puts(fake)


# ─── update ──────────────────────────────────────────────────────────────────


def test_a_password_change_keeps_the_other_fields(server, navidrome):
    """``PUT /api/user/{id}`` replaces the record (user_repository.go, Put)."""
    fake = navidrome()
    client = _client(server)
    client.create_user("sam", "Password-1", "sam@example.com", library_ids=["2"])
    user_id = fake.user("sam")["id"]
    fake.users[user_id].update(name="Sam Doe", scrobbleFilter='{"all":[]}')
    before = dict(fake.users[user_id])

    client.update_user(_id(fake, "sam"), {"password": "Password-2"})

    assert fake.passwords[user_id] == "Password-2"
    assert fake.users[user_id] == before
    assert before["createdAt"] == CREATED_AT
    assert fake.libraries_of("sam") == [2]


def test_update_user_changes_only_the_given_fields(server, navidrome):
    fake = navidrome()
    client = _client(server)
    client.create_user("sam", "Password-1", "sam@example.com")
    user_id = fake.user("sam")["id"]

    client.update_user(_id(fake, "sam"), {"email": "new@example.com"})

    assert fake.user("sam")["email"] == "new@example.com"
    assert fake.user("sam")["name"] == "sam"
    assert fake.user("sam")["isAdmin"] is False
    assert fake.passwords[user_id] == "Password-1"
    # The first PUT is the last step of the create. The second is the change.
    (_method, _path, kwargs) = fake.requests_to("PUT", f"/api/user/{user_id}")[1]
    assert "password" not in kwargs["json"]
    assert "currentPassword" not in kwargs["json"]


def test_update_user_never_changes_the_admin_flag(server, navidrome):
    fake = navidrome()
    client = _client(server)
    client.create_user("sam", "Password-1", "sam@example.com")

    with pytest.raises(ValueError, match="admin"):
        client.update_user(_id(fake, "sam"), {"is_admin": True})

    assert fake.user("sam")["isAdmin"] is False
    assert not library_puts(fake)


def test_update_user_accepts_the_download_flag(server, navidrome):
    fake = navidrome()
    client = _client(server)
    client.create_user("sam", "Password-1", "sam@example.com")

    client.update_user(
        _id(fake, "sam"), {"allow_downloads": False, "email": "new@example.com"}
    )

    assert fake.user("sam")["email"] == "new@example.com"


def test_update_of_an_unknown_user_fails(server, navidrome):
    fake = navidrome()

    with pytest.raises(LookupError):
        _client(server).update_user("ghost", {"email": "new@example.com"})

    assert not library_puts(fake)


# ─── password reset ──────────────────────────────────────────────────────────


def test_reset_password_changes_only_the_password(server, navidrome):
    fake = navidrome()
    user_id = fake.add_user("sam", password="Old-pw-123", email="sam@example.com")
    before = dict(fake.users[user_id])

    assert _client(server).reset_password(user_id, "New-pw-123") is True

    assert fake.passwords[user_id] == "New-pw-123"
    assert fake.users[user_id] == before


def test_reset_password_refuses_an_administrator(server, navidrome):
    fake = navidrome()
    boss = fake.add_user("boss", password="Old-pw-123", is_admin=True)

    for user_id in (_id(fake, "admin"), boss):
        assert _client(server).reset_password(user_id, "New-pw-123") is False

    assert fake.passwords[boss] == "Old-pw-123"
    assert not fake.requests_to("PUT")


def test_reset_password_without_a_password_is_not_a_success(server, navidrome):
    fake = navidrome()
    user_id = fake.add_user("sam")

    assert _client(server).reset_password(user_id, "") is False


def test_a_failed_reset_returns_false_and_hides_the_password(server, navidrome, caplog):
    fake = navidrome()
    user_id = fake.add_user("sam")
    fake.fail["PUT", f"/api/user/{user_id}"] = (500, "no New-pw-123")

    with caplog.at_level(logging.DEBUG):
        assert _client(server).reset_password(user_id, "New-pw-123") is False

    assert "failed to update user" in caplog.text
    assert "New-pw-123" not in caplog.text


def test_a_reset_link_changes_the_password(session, client, server, navidrome):
    fake = navidrome()
    user_id = fake.add_user("sam", password="Old-pw-123")
    row = User(username="sam", token=user_id, code="None", server_id=server.id)
    session.add(row)
    session.commit()
    code = create_reset_token(row.id).code
    form = {"new_password": "New-pw-123", "confirm_password": "New-pw-123"}

    response = client.post(f"/reset/{code}", data=form)

    assert b"Password Reset Successful!" in response.data
    assert fake.passwords[user_id] == "New-pw-123"


# ─── delete ──────────────────────────────────────────────────────────────────


def test_delete_user_deletes_the_account_with_the_id(server, navidrome):
    fake = navidrome()
    user_id = fake.add_user("sam")
    fake.add_user("samuel")

    _client(server).delete_user(user_id)

    assert fake.user("sam") is None
    assert fake.user("samuel") is not None
    assert fake.requests_to("DELETE")[0][1] == f"/api/user/{user_id}"


def test_delete_user_does_not_take_a_username(server, navidrome):
    """Only a stored row from before the id rule has a username as its key."""
    fake = navidrome()
    fake.add_user("sam")

    _client(server).delete_user("sam")

    assert fake.user("sam") is not None
    assert not fake.requests_to("DELETE")


def test_delete_of_a_user_that_navidrome_no_longer_has_is_not_an_error(
    server, navidrome
):
    fake = navidrome()

    _client(server).delete_user("ghost")

    assert not fake.requests_to("DELETE")


def test_a_failed_delete_is_raised(server, navidrome):
    fake = navidrome()
    user_id = fake.add_user("sam")
    fake.fail["DELETE", f"/api/user/{user_id}"] = (500, {"error": "locked"})

    with pytest.raises(requests.HTTPError):
        _client(server).delete_user(_id(fake, "sam"))


def test_a_native_id_is_one_path_segment():
    """An id with reserved characters cannot change the path of the request."""
    path = NavidromeClient._user_path({"id": "nd 9/é?#", "userName": "sam"})

    assert path == "/api/user/nd%209%2F%C3%A9%3F%23"


# ─── the account that Wizarr signs in with ───────────────────────────────────


def test_the_wizarr_account_is_never_deleted(server, navidrome):
    fake = navidrome()

    with pytest.raises(ValueError, match="signs in with"):
        _client(server).delete_user("nd-1")

    assert fake.user("admin") is not None
    assert not fake.requests_to("DELETE")


def test_the_wizarr_account_is_never_changed(server, navidrome):
    fake = navidrome()
    client = _client(server)

    with pytest.raises(ValueError, match="signs in with"):
        client.update_user("nd-1", {"password": "Password-2"})
    assert client.update_user_libraries("nd-1", ["Second"]) is False

    assert fake.passwords["nd-1"] == PASSWORD
    assert not library_puts(fake)


def test_the_wizarr_account_is_protected_with_a_different_case(server, navidrome):
    """Navidrome signs in "admin" as the account "Admin" (FindByUsername)."""
    fake = navidrome()
    fake.users["nd-1"]["userName"] = "Admin"

    with pytest.raises(ValueError, match="signs in with"):
        _client(server).delete_user("nd-1")

    assert not fake.requests_to("DELETE")


# ─── administrators ──────────────────────────────────────────────────────────


def test_an_administrator_is_never_deleted(server, navidrome):
    """Also not an administrator that an invitation of Wizarr did not make."""
    fake = navidrome()
    boss = fake.add_user("boss", is_admin=True)

    with pytest.raises(ValueError, match="administrator"):
        _client(server).delete_user(boss)

    assert fake.user("boss") is not None
    assert not fake.requests_to("DELETE")


def test_an_administrator_is_never_changed(server, navidrome):
    fake = navidrome()
    boss = fake.add_user("boss", is_admin=True)
    client = _client(server)

    with pytest.raises(ValueError, match="administrator"):
        client.update_user(boss, {"password": "Password-2"})
    assert client.update_user_libraries(boss, ["Second"]) is False

    assert fake.passwords[boss] == "Password-0"
    assert not library_puts(fake)


def test_a_record_without_the_admin_flag_is_not_deleted(server, navidrome):
    """Without the flag, Wizarr does not know that the account is a guest."""
    fake = navidrome()
    sam = fake.add_user("sam")
    del fake.users[sam]["isAdmin"]

    with pytest.raises(ValueError, match="administrator"):
        _client(server).delete_user(sam)

    assert fake.user("sam") is not None


def test_a_guest_who_became_an_administrator_is_not_deleted(server, navidrome):
    fake = navidrome()
    client = _client(server)
    sam = client.create_user("sam", "Password-1", "sam@example.com")
    fake.users[sam]["isAdmin"] = True

    with pytest.raises(ValueError, match="administrator"):
        client.delete_user(sam)

    assert fake.user("sam") is not None


# ─── details and statistics ──────────────────────────────────────────────────


def test_get_user_details_reads_the_native_record(server, navidrome):
    fake = navidrome()
    client = _client(server)
    client.create_user("sam", "Password-1", "sam@example.com", library_ids=["2"])

    details = client.get_user_details(_id(fake, "sam"))

    assert details.username == "sam"
    assert details.email == "sam@example.com"
    assert details.is_admin is False
    assert details.created_at is not None and details.created_at.year == 2026
    assert [lib.library_name for lib in details.library_access] == ["Second"]
    assert not [path for path in fake.paths if "/rest/" in path]


def test_statistics_count_the_users_of_the_native_api(server, navidrome):
    fake = navidrome()
    fake.add_user("sam")

    stats = _client(server).statistics()

    assert stats["user_stats"]["total_users"] == 2
    assert "GET /rest/getUsers" not in fake.paths


# ─── the sync keeps the username as the key ──────────────────────────────────


def test_a_sync_stores_the_libraries_of_each_user(session, server, navidrome):
    fake = navidrome()
    client = _client(server)
    client.create_user("sam", "Password-1", "sam@example.com", library_ids=["2"])

    client.list_users()

    rows = {row.username: row for row in User.query.filter_by(server_id=server.id)}
    assert rows["sam"].get_accessible_libraries() == ["Second"]
    # An administrator of Navidrome has all libraries.
    assert rows["admin"].accessible_libraries is None
    assert fake.user("sam") is not None


# ─── secrets ─────────────────────────────────────────────────────────────────


def test_no_password_and_no_token_in_the_logs(server, navidrome, caplog):
    fake = navidrome()
    client = _client(server)

    with caplog.at_level(logging.DEBUG):
        client.create_user(
            "sam", "Invitee-Password-1", "sam@example.com", library_ids=["2"]
        )
        client.update_user(_id(fake, "sam"), {"password": "Invitee-Password-2"})
        fake.expire_tokens()
        client.delete_user(_id(fake, "sam"))

    assert f"POST {URL}/auth/login" in caplog.text  # the request log did run
    for secret in (PASSWORD, "Invitee-Password-1", "Invitee-Password-2"):
        assert secret not in caplog.text
    assert "eyJhbGci" not in caplog.text


def test_error_text_has_no_password_and_no_token(server, navidrome, caplog):
    fake = navidrome()
    client = _client(server)
    client.create_user("sam", "Invitee-Password-1", "sam@example.com")
    token = next(iter(fake.tokens))
    user_id = fake.user("sam")["id"]
    fake.fail["PUT", f"/api/user/{user_id}"] = requests.ConnectionError(
        f"refused: {PASSWORD} Invitee-Password-2 {token}"
    )

    with caplog.at_level(logging.DEBUG), pytest.raises(requests.ConnectionError) as e:
        client.update_user(_id(fake, "sam"), {"password": "Invitee-Password-2"})

    for text in (str(e.value), caplog.text):
        assert PASSWORD not in text
        assert "Invitee-Password-2" not in text
        assert token not in text
