"""Disable a Komga guest: Komga takes away all libraries, and confirms it.

Komga cannot disable an account. An account without libraries can sign in,
but it sees no library, no series and no book. Komga is the same in all
versions that Wizarr can use, 1.20.0 (the first with ``X-API-Key``) to 1.30.3:

- ``PATCH /api/v2/users/{id}`` changes the fields that it gets, and keeps the
  others (UserController.kt). It answers 204 without a body.
- The libraries are in ``sharedLibraries`` (UserUpdateDto.kt). The answer has
  other names for them: ``sharedAllLibraries`` and ``sharedLibrariesIds``.
- Komga ignores a field that it does not know, and answers 204. Before, Wizarr
  sent ``sharedLibrariesIds``: nothing changed, and the guest was "disabled".
- There is no ``GET /api/v2/users/{id}``. Only the list has the accounts.
- An account with the role ADMIN sees all libraries, also with an empty list.

The fake is a server on this computer, so the real requests are sent.
"""

import json
from contextlib import ExitStack
from copy import deepcopy

import pytest

from app.extensions import db
from app.models import ExpiredUser, MediaServer, User
from app.services import expiry
from app.services.media import service
from tests.expiry_helpers import add_expired_users
from tests.local_server import local_server

KEY = "komga-key"
GUEST = {
    "id": "0GUEST",
    "email": "sam@example.com",
    "roles": ["USER", "PAGE_STREAMING", "FILE_DOWNLOAD"],
    "sharedAllLibraries": True,
    "sharedLibrariesIds": [],
    "labelsAllow": ["kids"],
    "labelsExclude": ["horror"],
    "ageRestriction": {"age": 12, "restriction": "ALLOW_ONLY"},
}
WIZARR = {**GUEST, "id": "0WIZARR", "email": "boss@example.com", "roles": ["ADMIN"]}
OTHER_GUEST = {**GUEST, "id": "0OTHER", "email": "alex@example.com"}
NO_LIBRARY = {"sharedAllLibraries": False, "sharedLibrariesIds": []}

JSON = {"Content-Type": "application/json"}
SIGN_IN_PAGE = 200, {"Content-Type": "text/html"}, "<title>Sign in</title>"


class FakeKomga:
    """The user API of Komga.

    ``answers`` replaces the answer to a method. ``PATCH`` changes nothing then.
    """

    libraries = ("comics", "manga")

    def __init__(self):
        self.users = {u["id"]: deepcopy(u) for u in (WIZARR, GUEST, OTHER_GUEST)}
        self.answers = {}
        self.requests = []

    def __call__(self, method, path, headers, body):
        self.requests.append((method, path))
        if method in self.answers:
            return self.answers[method]
        if headers["X-API-Key"] != KEY:
            return 401, JSON, "{}"
        if path == "/api/v2/users" and method == "GET":
            return 200, JSON, json.dumps(list(self.users.values()))
        if method != "PATCH":
            return 405, JSON, "{}"
        user_id = path.removeprefix("/api/v2/users/")
        if user_id == WIZARR["id"]:
            return 403, JSON, "{}"
        if user_id not in self.users:
            return 404, JSON, "{}"
        self._update(self.users[user_id], json.loads(body))
        return 204, {}, ""

    def _update(self, user, patch):
        for field in ("ageRestriction", "labelsAllow", "labelsExclude", "roles"):
            if field in patch:
                user[field] = patch[field]
        if "sharedLibraries" in patch:
            all_libraries = patch["sharedLibraries"]["all"]
            ids = [] if all_libraries else patch["sharedLibraries"]["libraryIds"]
            user["sharedAllLibraries"] = all_libraries
            user["sharedLibrariesIds"] = [i for i in ids if i in self.libraries]


@pytest.fixture
def komga(session, monkeypatch):
    """Start a fake Komga, with one expired guest in Wizarr."""
    monkeypatch.setattr(expiry.time, "sleep", lambda _seconds: None)
    fake = FakeKomga()
    [user_id] = add_expired_users(session, action="disable", server_type="komga")
    with ExitStack() as servers:
        server = MediaServer.query.one()
        server.url = servers.enter_context(local_server(fake))
        server.api_key = KEY
        _set_token(user_id, GUEST["id"])
        yield fake, user_id


def _set_token(user_id, token):
    db.session.get(User, user_id).token = token
    db.session.commit()


def _is_disabled(user_id):
    db.session.expire_all()
    return db.session.get(User, user_id).is_disabled


def _assert_no_success(user_id):
    """Not for the admin, and not for the expiry job."""
    assert service.disable_user(user_id) is False
    assert expiry.disable_or_delete_user_if_expired() == []
    assert _is_disabled(user_id) is False
    assert ExpiredUser.query.count() == 0


@pytest.mark.parametrize(
    "access",
    [
        {"sharedAllLibraries": True, "sharedLibrariesIds": []},
        {"sharedAllLibraries": False, "sharedLibrariesIds": ["comics", "manga"]},
        NO_LIBRARY,
    ],
    ids=["all", "some", "none"],
)
def test_disable_takes_away_all_libraries(komga, access):
    """And only these: not the roles, the labels or the age restriction."""
    fake, user_id = komga
    fake.users[GUEST["id"]].update(access)

    assert service.disable_user(user_id) is True

    assert fake.users == {
        WIZARR["id"]: WIZARR,
        GUEST["id"]: {**GUEST, **NO_LIBRARY},
        OTHER_GUEST["id"]: OTHER_GUEST,
    }
    assert _is_disabled(user_id) is True


def test_the_expiry_job_disables_the_guest(komga):
    fake, user_id = komga

    assert expiry.disable_or_delete_user_if_expired() == [user_id]

    assert fake.users[GUEST["id"]] == {**GUEST, **NO_LIBRARY}
    assert _is_disabled(user_id) is True
    assert ExpiredUser.query.count() == 1


@pytest.mark.parametrize("status", [400, 401, 403, 500, 502])
def test_a_refused_change_is_not_a_success(komga, status):
    fake, user_id = komga
    fake.answers["PATCH"] = status, JSON, "{}"

    _assert_no_success(user_id)

    # The next run tries again.
    fake.answers.clear()
    assert expiry.disable_or_delete_user_if_expired() == [user_id]
    assert fake.users[GUEST["id"]] == {**GUEST, **NO_LIBRARY}


@pytest.mark.parametrize(
    "answer",
    [(500, JSON, "{}"), (401, JSON, "{}"), SIGN_IN_PAGE, (200, JSON, "[]")],
    ids=["500", "401", "sign-in page", "no accounts"],
)
def test_a_change_that_komga_does_not_confirm_is_not_a_success(komga, answer):
    """The change arrives, but the second request does not give the account."""
    fake, user_id = komga
    fake.answers["GET"] = answer

    _assert_no_success(user_id)
    assert fake.requests[:2] == [
        ("PATCH", f"/api/v2/users/{GUEST['id']}"),
        ("GET", "/api/v2/users"),
    ]

    # The next run tries again. The same change a second time is not an error.
    fake.answers.clear()
    assert expiry.disable_or_delete_user_if_expired() == [user_id]
    assert _is_disabled(user_id) is True


@pytest.mark.parametrize("answer", [SIGN_IN_PAGE, (204, {}, ""), (200, JSON, "{}")])
@pytest.mark.parametrize(
    "access",
    [
        {"sharedAllLibraries": True, "sharedLibrariesIds": []},
        {"sharedAllLibraries": False, "sharedLibrariesIds": ["comics"]},
    ],
    ids=["all", "some"],
)
def test_a_guest_that_still_has_libraries_is_not_disabled(komga, access, answer):
    """The status of the first request does not count, only the account does."""
    fake, user_id = komga
    fake.users[GUEST["id"]].update(access)
    fake.users[OTHER_GUEST["id"]].update(NO_LIBRARY)
    fake.answers["PATCH"] = answer

    _assert_no_success(user_id)


def test_an_administrator_of_komga_is_not_disabled(komga):
    """This account keeps all libraries, whatever its list says."""
    fake, user_id = komga
    fake.users[GUEST["id"]]["roles"] = ["USER", "ADMIN"]

    _assert_no_success(user_id)


@pytest.mark.parametrize("token", [WIZARR["id"], "0GONE"], ids=["own", "gone"])
def test_an_account_that_komga_does_not_change_is_not_a_success(komga, token):
    fake, user_id = komga
    _set_token(user_id, token)

    _assert_no_success(user_id)

    assert fake.users[WIZARR["id"]] == WIZARR


def test_a_server_that_is_offline_is_not_a_success(komga):
    fake, user_id = komga
    MediaServer.query.one().url = "http://127.0.0.1:1"
    db.session.commit()

    _assert_no_success(user_id)

    assert fake.requests == []
