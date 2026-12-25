"""Enable and disable a RomM account.

RomM changes an account with ``PUT /api/users/{id}`` only. It has no PATCH
route, in no version from 3.0.0 to 5.5.2 (backend/endpoints/user.py). It reads
the fields in one place only:

=============== ============================== ===============================
RomM            the code of RomM               where it reads ``enabled``
=============== ============================== ===============================
3.0.0 - 3.10.3  ``UserForm, Depends()``        in the query of the URL
4.0.0 - 5.5.2   ``UserForm, Form()``           in the form
=============== ============================== ===============================

A field in another place, or in JSON, is not an error: RomM answers 200 and
changes nothing. RomM also answers 200 and changes nothing when the account is
the one that Wizarr signs in with.

RomM 3.0.0 to 3.7.2 also want a CSRF token for a request with a Basic header.
They refuse each change that Wizarr sends with 403.

The fake is a server on this computer, so the real requests are sent.
"""

import json
from contextlib import ExitStack
from urllib.parse import parse_qs, urlsplit

import pytest

from app.extensions import db
from app.models import ExpiredUser, MediaServer, User
from app.services import expiry
from app.services.media import service
from tests.expiry_helpers import add_expired_users
from tests.local_server import local_server

TOKEN = "Ym9zczpzZWNyZXQ="  # boss:secret
GUEST = {
    "id": 7,
    "username": "sam",
    "email": "sam@example.com",
    "role": "viewer",
    "enabled": True,
}
ADMIN = {**GUEST, "id": 1, "username": "boss", "email": None, "role": "admin"}


class FakeRomm:
    """The user API of RomM. ``refuse`` is the status of each change."""

    def __init__(self, version):
        self.fields_in_query = version[0] == 3
        self.wants_csrf_token = version < (3, 7, 3)
        self.users = {"1": dict(ADMIN), "7": {**GUEST, "password": "hash"}}
        self.refuse = None
        self.requests = []

    def __call__(self, method, target, headers, body):
        status, answer = self._answer(method, target, headers, body)
        return status, {"Content-Type": "application/json"}, json.dumps(answer)

    def _answer(self, method, target, headers, body):
        url = urlsplit(target)
        self.requests.append((method, url.path))
        if headers["Authorization"] != f"Basic {TOKEN}":
            return 403, {"detail": "Forbidden"}
        if method not in ("GET", "HEAD") and self.wants_csrf_token:
            return 403, "CSRF token verification failed"
        user = self.users.get(url.path.removeprefix("/api/users/"))
        if user is None:
            return 404, {"detail": "Not found"}
        if method == "PUT":
            if self.refuse:
                return self.refuse, {"detail": "refused"}
            is_form = headers["Content-Type"] == "application/x-www-form-urlencoded"
            self._update(user, url.query if self.fields_in_query else is_form and body)
        elif method != "GET":
            return 405, {"detail": "Method Not Allowed"}
        return 200, {k: v for k, v in user.items() if k != "password"}

    def _update(self, user, fields):
        form = {k: v[0] for k, v in parse_qs(fields or "").items()}
        for name in ("username", "password", "email"):
            if form.get(name):
                user[name] = form[name]
        # RomM leaves out these two for the account that sends the request.
        if user["id"] != ADMIN["id"]:
            user["role"] = form.get("role", user["role"])
            if "enabled" in form:
                user["enabled"] = {"true": True, "false": False}[form["enabled"]]


@pytest.fixture
def start(session, monkeypatch):
    """Start a fake RomM of a version, with one expired guest in Wizarr."""
    monkeypatch.setattr(expiry.time, "sleep", lambda _seconds: None)
    with ExitStack() as servers:

        def _start(version):
            fake = FakeRomm(version)
            [user_id] = add_expired_users(session, action="disable", server_type="romm")
            server = MediaServer.query.one()
            server.url = servers.enter_context(local_server(fake))
            server.api_key = TOKEN
            db.session.get(User, user_id).token = "7"
            db.session.commit()
            return fake, user_id

        yield _start


@pytest.fixture(params=[(3, 10, 0), (5, 5, 2)], ids=["query", "form"])
def romm(request, start):
    return start(request.param)


def _is_disabled(user_id):
    db.session.expire_all()
    return db.session.get(User, user_id).is_disabled


def test_disable_and_enable(romm):
    fake, user_id = romm

    assert service.disable_user(user_id) is True
    assert fake.users["7"]["enabled"] is False
    assert _is_disabled(user_id) is True

    assert service.enable_user(user_id) is True
    assert fake.users["7"]["enabled"] is True
    assert _is_disabled(user_id) is False


def test_only_the_state_changes(romm):
    """Not the name, the e-mail, the role or the password."""
    fake, user_id = romm
    before = dict(fake.users["7"])

    service.disable_user(user_id)

    assert fake.users["7"] == {**before, "enabled": False}
    assert fake.users["1"] == ADMIN


def test_the_expiry_job_disables_the_guest(romm):
    fake, user_id = romm

    assert expiry.disable_or_delete_user_if_expired() == [user_id]

    assert fake.users["7"]["enabled"] is False
    assert _is_disabled(user_id) is True
    assert ExpiredUser.query.count() == 1


@pytest.mark.parametrize("status", [401, 403, 422, 500, 502])
def test_a_refused_change_is_not_a_success(romm, status):
    fake, user_id = romm
    fake.refuse = status

    assert service.disable_user(user_id) is False
    assert expiry.disable_or_delete_user_if_expired() == []

    assert _is_disabled(user_id) is False
    assert ExpiredUser.query.count() == 0

    # The next run tries again.
    fake.refuse = None
    assert expiry.disable_or_delete_user_if_expired() == [user_id]


def test_a_server_that_is_offline_is_not_a_success(romm):
    fake, user_id = romm
    MediaServer.query.one().url = "http://127.0.0.1:1"
    db.session.commit()

    assert service.disable_user(user_id) is False
    assert service.enable_user(user_id) is False
    assert expiry.disable_or_delete_user_if_expired() == []

    assert fake.requests == []
    assert _is_disabled(user_id) is False
    assert ExpiredUser.query.count() == 0


def test_an_account_that_romm_does_not_have_is_not_a_success(romm):
    fake, user_id = romm
    del fake.users["7"]

    assert service.disable_user(user_id) is False
    assert _is_disabled(user_id) is False


def test_the_account_of_wizarr_itself_is_not_a_success(romm):
    """RomM answers 200, but nobody can disable the own account."""
    fake, user_id = romm
    db.session.get(User, user_id).token = "1"
    db.session.commit()

    assert service.disable_user(user_id) is False

    assert fake.requests == [("PUT", "/api/users/1")]
    assert fake.users["1"]["enabled"] is True
    assert _is_disabled(user_id) is False


def test_a_romm_that_wants_a_csrf_token_is_not_a_success(start):
    """RomM 3.0.0 to 3.7.2. Wizarr cannot create a guest there either."""
    fake, user_id = start((3, 5, 0))

    assert service.disable_user(user_id) is False

    assert fake.users["7"]["enabled"] is True
    assert _is_disabled(user_id) is False
