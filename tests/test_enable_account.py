"""An admin enables a disabled account on the person page.

The expiry job takes each account that is enabled and has an expiry date in the
past. So the enable and the new expiry date go together: the media server first,
then one commit. An account that is enabled with its old expiry date would be
disabled again, or deleted when the Expiry Action is now "Delete".

All HTTP calls go to a fake. The real clients of the media servers run.
"""

import datetime
import json
import re
import threading
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest
import requests
from sqlalchemy import event

from app import create_app, jinja_filters
from app.extensions import db
from app.models import ExpiredUser, Identity, MediaServer, Settings, User
from app.services import expiry
from app.services.media import client_base, kavita, service
from tests.conftest import TestConfig
from tests.expiry_helpers import add_expired_users

HX = {"HX-Request": "true"}
ENABLE_TYPES = ["audiobookshelf", "emby", "jellyfin", "romm"]
OTHER_TYPES = ["cwng", "drop", "kavita", "komga", "navidrome", "plex"]


def _response(status, body=None):
    response = requests.Response()
    response.status_code = status
    response.url = "http://server"
    response._content = json.dumps({} if body is None else body).encode()
    return response


class FakeServer:
    """The user API of Jellyfin, Emby, Audiobookshelf and RomM.

    RomM gets the state as JSON (PATCH) or as a form (PUT). The answer to a
    change has the account and its state: RomM gives the account itself, and
    Audiobookshelf gives it in "user".

    ``down`` is the answer to each request while the server is down: an error
    or a status. ``during`` runs in the middle of each change.
    """

    def __init__(self):
        self.enabled = True
        self.down = None
        self.during = None
        self.calls = []

    def request(self, method, url, json=None, data=None, **_kwargs):
        self.calls.append((method, urlsplit(url).path))
        if isinstance(self.down, Exception):
            raise self.down
        if self.down:
            return _response(self.down)
        if method == "GET":
            account = {"Id": "remote-0", "Policy": {"IsDisabled": not self.enabled}}
            is_list = self.calls[-1][1] == "/Users"
            return _response(200, [account] if is_list else account)
        if self.during:
            self.during()
        if method == "PUT":
            self.enabled = data["enabled"] == "true"
        elif method != "DELETE":
            self.enabled = json.get(
                "isActive", json.get("enabled", not json.get("IsDisabled"))
            )
        account = {
            "id": self.calls[-1][1].rsplit("/", 1)[-1],
            "enabled": self.enabled,
            "isActive": self.enabled,
        }
        return _response(200, {**account, "user": account})


@pytest.fixture
def fake(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
    monkeypatch.setattr(kavita, "get_http_session", lambda: fake)
    monkeypatch.setattr(service, "_delete_from_companion_apps", lambda _user: None)
    monkeypatch.setattr(expiry.time, "sleep", lambda _seconds: None)
    return fake


@pytest.fixture
def disabled(session, fake):
    """The id of a Jellyfin guest that the expiry job disabled."""
    return _disabled(session, fake)


def _disabled(session, fake, server_type="jellyfin"):
    [user_id] = add_expired_users(session, action="disable", server_type=server_type)
    assert expiry.disable_or_delete_user_if_expired() == [user_id]
    assert not fake.enabled
    assert _state(user_id).is_disabled
    fake.calls.clear()
    return user_id


def _state(user_id):
    db.session.rollback()
    db.session.expire_all()
    return db.session.get(User, user_id)


def _utc_now():
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


def _typed(**delta):
    """What the date field sends for now plus *delta*, and the stored value."""
    stored = (_utc_now() + datetime.timedelta(**delta)).replace(second=0, microsecond=0)
    return jinja_filters.local_date(stored, "%Y-%m-%dT%H:%M"), stored


def _enable(client, user_id, **data):
    return client.post(f"/users/{user_id}/enable", data=data, headers=HX)


def _assert_enabled(response):
    assert response.status_code == 200
    assert "closeModal" in response.headers["HX-Trigger"]
    assert response.text == ""


def _assert_message(response, text):
    """The answer shows *text* in the dialog, and the dialog stays open."""
    assert response.status_code == 200
    assert response.headers["HX-Retarget"] == "#enable-error"
    assert response.headers["HX-Reswap"] == "innerHTML"
    assert "HX-Trigger" not in response.headers
    assert 'role="alert"' in response.text
    assert text in response.text


def _assert_job_does_nothing(fake, user_id):
    """The expiry job leaves the account alone, with each Expiry Action."""
    before = _state(user_id)
    expected = (before.is_disabled, before.expires, fake.enabled)
    fake.calls.clear()
    for action in ("disable", "delete"):
        Settings.query.filter_by(key="expiry_action").one().value = action
        db.session.commit()
        assert expiry.disable_or_delete_user_if_expired() == []
        after = _state(user_id)
        assert after is not None
        assert (after.is_disabled, after.expires, fake.enabled) == expected
    assert fake.calls == []


# ─── the server types ────────────────────────────────────────────────────────


def test_the_list_of_types_is_what_the_clients_can_do(session, fake):
    """enable_user() of the other clients gives False and sends no request."""
    can_enable = set()
    for server_type in client_base.CLIENTS:
        server = MediaServer(
            name=server_type, server_type=server_type, url="http://x", api_key="k"
        )
        session.add(server)
        session.flush()
        if service.get_client_for_media_server(server).enable_user("7"):
            can_enable.add(server_type)

    assert can_enable == expiry.ENABLE_SERVER_TYPES == set(ENABLE_TYPES)
    assert set(client_base.CLIENTS) == {*ENABLE_TYPES, *OTHER_TYPES}
    # An account that Wizarr can enable is one that it can disable.
    can_disable = expiry.get_server_disable_capabilities()
    assert all(can_disable[server_type] for server_type in can_enable)


# ─── the admin enables the account ───────────────────────────────────────────


@pytest.mark.parametrize("server_type", ENABLE_TYPES)
def test_enable_with_a_new_expiry_date(admin_client, session, fake, server_type):
    user_id = _disabled(session, fake, server_type)
    typed, stored = _typed(days=30)

    _assert_enabled(_enable(admin_client, user_id, expires=typed))

    user = _state(user_id)
    assert fake.enabled
    assert (user.is_disabled, user.expires) == (False, stored)
    _assert_job_does_nothing(fake, user_id)


def test_enable_without_an_expiry_date(admin_client, fake, disabled):
    _assert_enabled(_enable(admin_client, disabled, no_expiry="1"))

    user = _state(disabled)
    assert fake.enabled
    assert (user.is_disabled, user.expires) == (False, None)
    _assert_job_does_nothing(fake, disabled)


def test_no_expiry_is_stronger_than_the_date_field(admin_client, fake, disabled):
    """The browser also sends the hidden date field."""
    old_date, _ = _typed(days=-1)

    _assert_enabled(_enable(admin_client, disabled, no_expiry="1", expires=old_date))

    assert _state(disabled).expires is None


# ─── the expiry date must be in the future ──────────────────────────────────────


@pytest.mark.parametrize("delta", [{"days": -1}, {"minutes": -1}, {"minutes": 0}])
def test_a_date_in_the_past_is_refused(admin_client, fake, disabled, delta):
    before = _state(disabled).expires
    typed, _ = _typed(**delta)

    _assert_message(
        _enable(admin_client, disabled, expires=typed), "This date is in the past."
    )

    user = _state(disabled)
    assert fake.calls == []  # the server got no request
    assert (user.is_disabled, user.expires) == (True, before)
    _assert_job_does_nothing(fake, disabled)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"expires": ""},
        {"expires": "tomorrow"},
        {"expires": "0001-01-01T00:00"},
        {"expires": "9999-12-31T23:59"},
    ],
)
def test_a_missing_choice_is_an_error(admin_client, fake, disabled, data, monkeypatch):
    # West of UTC, the last date of the calendar does not fit in UTC.
    monkeypatch.setattr(jinja_filters, "_LOCAL_TIMEZONE", ZoneInfo("America/New_York"))
    before = _state(disabled).expires

    response = _enable(admin_client, disabled, **data)

    past = data.get("expires", "").startswith("0001")
    _assert_message(
        response, "This date is in the past." if past else "Choose an expiry date"
    )
    user = _state(disabled)
    assert fake.calls == []
    assert (user.is_disabled, user.expires) == (True, before)


def test_the_date_is_in_the_time_zone_of_wizarr(
    admin_client, fake, disabled, monkeypatch
):
    """One hour ago in Tokyo is in the future when it is read as UTC."""
    monkeypatch.setattr(jinja_filters, "_LOCAL_TIMEZONE", ZoneInfo("Asia/Tokyo"))
    hour_ago, _ = _typed(hours=-1)
    _assert_message(
        _enable(admin_client, disabled, expires=hour_ago), "This date is in the past."
    )

    in_an_hour, stored = _typed(hours=1)
    _assert_enabled(_enable(admin_client, disabled, expires=in_an_hour))
    assert _state(disabled).expires == stored


# ─── the media server first ──────────────────────────────────────────────────


@pytest.mark.parametrize("server_type", ENABLE_TYPES)
@pytest.mark.parametrize(
    "answer",
    [
        403,
        500,
        requests.ConnectionError("refused"),
        requests.ReadTimeout("slow"),
    ],
    ids=["403", "500", "offline", "timeout"],
)
def test_nothing_changes_when_the_server_does_not_confirm(
    admin_client, session, fake, server_type, answer
):
    user_id = _disabled(session, fake, server_type)
    before = _state(user_id).expires
    fake.down = answer
    typed, _ = _typed(days=30)

    response = _enable(admin_client, user_id, expires=typed)

    _assert_message(response, "Server refused the request or did not answer.")
    user = _state(user_id)
    assert fake.calls  # the server was asked
    assert (user.is_disabled, user.expires) == (True, before)
    assert ExpiredUser.query.count() == 1
    _assert_job_does_nothing(fake, user_id)

    fake.down = None
    _assert_enabled(_enable(admin_client, user_id, expires=typed))


def _job_in_another_worker(app):
    """Run the expiry job in a thread, with its own database connection."""
    result = []

    def run():
        with app.app_context():
            result.extend(expiry.disable_or_delete_user_if_expired())

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    return result


@pytest.mark.parametrize("action", ["disable", "delete"])
@pytest.mark.parametrize("no_expiry", [False, True])
def test_the_expiry_job_cannot_act_in_between(
    app, admin_client, session, fake, disabled, action, no_expiry
):
    """The job runs during the remote call and after each commit."""
    Settings.query.filter_by(key="expiry_action").one().value = action
    session.commit()
    typed, _ = _typed(days=30)
    admin = threading.get_ident()
    runs = []

    def run_job(*_args):
        if threading.get_ident() == admin:
            runs.append(_job_in_another_worker(app))

    fake.during = run_job
    event.listen(db.session, "after_commit", run_job)
    try:
        response = _enable(
            admin_client,
            disabled,
            **({"no_expiry": "1"} if no_expiry else {"expires": typed}),
        )
    finally:
        event.remove(db.session, "after_commit", run_job)
        fake.during = None

    _assert_enabled(response)
    assert len(runs) >= 2
    assert not any(runs), "the expiry job took the account"
    assert fake.enabled
    assert _state(disabled).is_disabled is False


# ─── accounts that this action does not touch ────────────────────────────────


@pytest.mark.parametrize("server_type", [*OTHER_TYPES, None])
def test_a_type_that_cannot_enable_has_no_action(
    admin_client, session, fake, server_type
):
    [user_id] = add_expired_users(session, action="disable", server_type=server_type)
    _state(user_id).is_disabled = True
    session.commit()
    before = _state(user_id).expires

    page = admin_client.get(f"/user/{user_id}", headers=HX).text
    assert "Disabled" in page
    assert "/enable-modal" not in page
    assert admin_client.get(f"/users/{user_id}/enable-modal").status_code == 404
    _assert_message(
        _enable(admin_client, user_id, no_expiry="1"),
        "Wizarr cannot enable this account",
    )

    user = _state(user_id)
    assert fake.calls == []
    assert (user.is_disabled, user.expires) == (True, before)
    _assert_job_does_nothing(fake, user_id)


def test_an_account_that_is_enabled_keeps_its_date(admin_client, fake, disabled):
    """The page of another admin is old: the account is enabled already."""
    typed, stored = _typed(days=30)
    _assert_enabled(_enable(admin_client, disabled, expires=typed))
    fake.calls.clear()

    _assert_message(
        _enable(admin_client, disabled, no_expiry="1"),
        "Wizarr cannot enable this account",
    )

    assert fake.calls == []
    assert _state(disabled).expires == stored


def test_an_unknown_user_is_not_found(admin_client, fake):
    assert _enable(admin_client, 999999, no_expiry="1").status_code == 404
    assert admin_client.get("/users/999999/enable-modal").status_code == 404


# ─── People > Expired and the second expiry ──────────────────────────────────


def _expired_names(client):
    table = client.get("/expired-users/table").text
    return re.findall(r'<p class="truncate font-semibold text-fg">([^<]+)</p>', table)


@pytest.mark.parametrize("action", ["disable", "delete"])
def test_the_second_expiry_works_as_the_first(admin_client, fake, disabled, action):
    # The list shows each event with the status "Deleted".
    assert _expired_names(admin_client) == ["user0"]
    typed, _ = _typed(days=30)
    _assert_enabled(_enable(admin_client, disabled, expires=typed))
    assert _expired_names(admin_client) == []

    # The 30 days are over.
    second_end = _utc_now() - datetime.timedelta(minutes=5)
    _state(disabled).expires = second_end
    Settings.query.filter_by(key="expiry_action").one().value = action
    db.session.commit()

    assert expiry.disable_or_delete_user_if_expired() == [disabled]
    assert expiry.disable_or_delete_user_if_expired() == []

    assert [e.expired_at for e in ExpiredUser.query.all()] == [second_end]
    assert _expired_names(admin_client) == ["user0"]
    user = _state(disabled)
    if action == "disable":
        assert user.is_disabled
        assert not fake.enabled
        _assert_enabled(_enable(admin_client, disabled, no_expiry="1"))
        assert _expired_names(admin_client) == []
    else:
        assert user is None


def test_the_history_goes_also_after_a_change_of_name_and_date(
    admin_client, fake, disabled
):
    """The admin can change the date first, and the sync can change the name."""
    user = _state(disabled)
    user.expires = _utc_now() + datetime.timedelta(days=3)
    user.username = "new-name"
    db.session.commit()

    _assert_enabled(_enable(admin_client, disabled, no_expiry="1"))

    assert ExpiredUser.query.count() == 0


@pytest.mark.parametrize("old_account", [False, True])
def test_the_history_of_other_people_stays(admin_client, fake, disabled, old_account):
    """SQLite gives the id of a deleted user to a new user."""
    long_ago = _utc_now() - datetime.timedelta(days=90)
    db.session.add_all(
        [
            ExpiredUser(
                original_user_id=disabled + 1,
                username="other-id",
                expired_at=long_ago,
                deleted_at=_utc_now(),
            ),
            ExpiredUser(
                original_user_id=disabled,
                username="same-id",
                expired_at=long_ago,
                deleted_at=long_ago,
            ),
        ]
    )
    if old_account:  # from before the column created_at
        db.session.get(User, disabled).created_at = None
    db.session.commit()

    _assert_enabled(_enable(admin_client, disabled, no_expiry="1"))

    # Without created_at, Wizarr cannot tell the two people apart.
    kept = {"other-id"} if old_account else {"other-id", "same-id"}
    assert {e.username for e in ExpiredUser.query.all()} == kept


# ─── the person page ─────────────────────────────────────────────────────────


def _cards(client, user_id):
    page = client.get(f"/user/{user_id}", headers=HX).text
    parts = re.split(r'data-account-id="(\d+)"', page)
    return page, dict(zip(map(int, parts[1::2]), parts[2::2], strict=True))


def _header_status(page):
    header = page.split("</h1>")[1].split("</section>")[0]
    return re.findall(r"</span>\s*([A-Z][a-z ]+?)\s*</span>", header)


def test_each_disabled_account_has_its_own_action(admin_client, session, fake):
    first = _disabled(session, fake)
    server = MediaServer(
        name="Books", server_type="audiobookshelf", url="http://b", api_key="k"
    )
    identity = Identity(primary_username="user0")
    second = User(
        token="remote-9",
        username="user0",
        code="EXPIRED",
        server=server,
        identity=identity,
        is_disabled=True,
        expires=_utc_now() - datetime.timedelta(days=2),
    )
    session.add(second)
    db.session.get(User, first).identity = identity
    session.commit()
    second = second.id

    page, cards = _cards(admin_client, first)
    assert _header_status(page) == ["Disabled"]
    for user_id in (first, second):
        assert f'hx-get="/users/{user_id}/enable-modal"' in cards[user_id]

    typed, _ = _typed(days=30)
    _assert_enabled(_enable(admin_client, second, expires=typed))

    assert _state(second).is_disabled is False
    assert _state(first).is_disabled is True
    page, cards = _cards(admin_client, first)
    assert "enable-modal" in cards[first]
    assert "enable-modal" not in cards[second]
    # The old date of the account that is still disabled does not count.
    assert _header_status(page) == ["Active"]


def _dialog(client, user_id):
    html = client.get(f"/users/{user_id}/enable-modal", headers=HX).text
    date = re.search(r'<input type="datetime-local"[^>]*value="([^"]*)"', html)
    box = re.search(r'<input type="checkbox"[^>]*name="no_expiry"[^>]*>', html, re.S)
    assert date and box, html
    return html, date.group(1), " checked" in " ".join(box.group(0).split())


def test_the_dialog_starts_with_one_month(admin_client, fake, disabled):
    html, date, no_expiry = _dialog(admin_client, disabled)

    assert "user0" in html
    assert "Server" in html
    assert f'hx-post="/users/{disabled}/enable"' in html
    assert date in {_typed(days=30)[0], _typed(days=30, minutes=-1)[0]}
    assert not no_expiry


def test_the_dialog_starts_with_a_date_that_is_still_valid(
    admin_client, fake, disabled
):
    typed, stored = _typed(days=3)
    _state(disabled).expires = stored
    db.session.commit()
    assert _dialog(admin_client, disabled)[1:] == (typed, False)

    _state(disabled).expires = None
    db.session.commit()
    assert _dialog(admin_client, disabled)[2] is True


# ─── who can do it ───────────────────────────────────────────────────────────


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture(scope="module")
def csrf_app(app):
    return create_app(CsrfConfig)  # type: ignore[arg-type]


def _assert_untouched(fake, user_id):
    assert fake.calls == []
    assert _state(user_id).is_disabled is True


def test_only_a_signed_in_admin_can_enable(client, fake, disabled):
    for response in (
        _enable(client, disabled, no_expiry="1"),
        client.get(f"/users/{disabled}/enable-modal", headers=HX),
    ):
        assert response.status_code == 302
        assert "/login" in response.headers["Location"]
    _assert_untouched(fake, disabled)


def test_a_get_request_enables_nothing(admin_client, fake, disabled):
    response = admin_client.get(f"/users/{disabled}/enable?no_expiry=1")

    assert response.status_code == 405
    _dialog(admin_client, disabled)
    _assert_untouched(fake, disabled)


def test_a_post_needs_the_csrf_token(csrf_app, admin_user, fake, disabled):
    client = csrf_app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = admin_user.get_id()
        sess["_fresh"] = True

    assert _enable(client, disabled, no_expiry="1").status_code == 400
    _assert_untouched(fake, disabled)

    page = client.get("/login").text
    token = re.search(r'<meta name="csrf-token" content="([^"]+)"', page)
    assert token
    response = client.post(
        f"/users/{disabled}/enable",
        data={"no_expiry": "1"},
        headers={**HX, "X-CSRFToken": token.group(1)},
    )
    _assert_enabled(response)
