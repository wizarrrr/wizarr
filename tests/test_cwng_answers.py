"""Calibre-Web NextGen that is down, slow, or answers something unexpected."""

import datetime
import logging

import pytest
import requests

from app.models import MediaServer, User
from app.services import expiry, outbound
from app.services.cwng_unseen import listed
from app.services.media import client_base, service
from app.services.media.cwng import CwngClient
from app.services.servers import check_cwng
from tests.cwng_fake import TOKEN, URL, FakeCwng

ANSWERS = {
    "offline": requests.ConnectionError("offline"),
    "slow": requests.ReadTimeout("slow"),
    "revoked token": (401, {"error": {"code": "unauthorized", "message": "Invalid"}}),
    "forbidden": (403, {"error": {"code": "forbidden", "message": "Not allowed"}}),
    "error": (500, "Internal Server Error"),
    "proxy": (502, "<html>Bad gateway</html>"),
    # A sign-in page before CWNG: requests follows its redirect with a GET.
    "sign-in page": (200, "<html>Sign in</html>"),
    "other JSON": (200, {"status": "ok"}),
}
every_answer = pytest.mark.parametrize("answer", ANSWERS.values(), ids=ANSWERS.keys())


@pytest.fixture
def cwng(monkeypatch):
    fake = FakeCwng()
    monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
    monkeypatch.setattr(
        outbound, "get", lambda url, **kwargs: fake.request("GET", url, **kwargs)
    )
    return fake


@pytest.fixture
def server(session):
    row = MediaServer(name="Books", server_type="cwng", url=URL, api_key=TOKEN)
    session.add(row)
    session.commit()
    return row


@pytest.fixture
def guest(session, server, cwng):
    remote_id = cwng.add_user(
        "sam",
        password="Password-1",
        email="sam@example.com",
        roles={"viewer": True, "download": True},
    )
    yesterday = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
    row = User(
        token=str(remote_id),
        username="sam",
        email="sam@example.com",
        code="CWNGANSW",
        server_id=server.id,
        expires=yesterday,
        allow_downloads=True,
    )
    session.add(row)
    session.commit()
    return row


# ─── Deletes ─────────────────────────────────────────────────────────────────


@every_answer
def test_a_delete_that_cwng_does_not_confirm_keeps_the_guest(
    session, server, cwng, guest, answer
):
    cwng.down = answer

    with pytest.raises((requests.RequestException, client_base.NotConfirmedError)):
        service.delete_user(guest.id, require_remote=True)
    with pytest.raises((requests.RequestException, client_base.NotConfirmedError)):
        service.remove_user_from_server(guest.id, server.id, require_remote=True)

    session.expire_all()
    assert session.get(User, guest.id) is not None
    # Only a 404 says that the token cannot see the account.
    assert listed() == []


@every_answer
def test_expiry_tries_again_when_cwng_did_not_confirm(
    session, cwng, guest, monkeypatch, answer
):
    monkeypatch.setattr(expiry.time, "sleep", lambda _seconds: None)
    guest_id = guest.id
    cwng.down = answer
    assert expiry.disable_or_delete_user_if_expired() == []
    cwng.down = None

    assert expiry.disable_or_delete_user_if_expired() == [guest_id]
    assert cwng.user("sam") is None


# ─── Changes ─────────────────────────────────────────────────────────────────


@every_answer
def test_a_change_that_cwng_does_not_confirm_is_a_failure(server, cwng, guest, answer):
    cwng.down = answer
    client = CwngClient(media_server=server)

    assert client.reset_password(guest.token, "New-Password-2") is False
    assert client.update_user_permissions(guest.token, {}) is False


# ─── The user sync ───────────────────────────────────────────────────────────


@every_answer
def test_a_failed_sync_changes_nothing(session, server, cwng, guest, answer):
    before = (guest.username, guest.expires, guest.allow_downloads)
    cwng.down = answer
    client = CwngClient(media_server=server)

    client.list_users()

    session.expire_all()
    [row] = User.query.all()
    assert (row.username, row.expires, row.allow_downloads) == before
    assert client.remote_errors > 0
    assert listed() == []


# ─── Server health ───────────────────────────────────────────────────────────


@every_answer
def test_the_health_check_sees_a_server_with_a_problem(
    admin_client, server, cwng, answer
):
    assert "error" not in service.get_all_server_health(use_cache=False)[server.id]
    cwng.down = answer

    health = service.get_all_server_health(use_cache=False)[server.id]

    assert health["error"]
    card = admin_client.get("/needs-you-card").get_data(as_text=True)
    assert "Books" in card
    assert TOKEN not in card


# ─── The connection check ────────────────────────────────────────────────────


@every_answer
def test_the_connection_check_refuses_it(app, cwng, caplog, answer):
    caplog.set_level(logging.DEBUG)
    cwng.down = answer

    with app.test_request_context():
        ok, message = check_cwng(URL, TOKEN)

    assert ok is False
    assert message
    assert TOKEN not in message
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("answer", [ANSWERS["sign-in page"], (204, "")])
def test_the_connection_check_names_a_wrong_address(app, cwng, answer):
    cwng.down = answer

    with app.test_request_context():
        ok, message = check_cwng(URL, TOKEN)

    assert ok is False
    assert "did not answer as Calibre-Web NextGen" in message


@pytest.mark.parametrize("token", ["", "wrong", f"{TOKEN}\n", f"{TOKEN}\nx"])
def test_the_connection_check_asks_for_a_service_token(app, cwng, token):
    with app.test_request_context():
        ok, message = check_cwng(URL, token)

    assert ok is False
    assert message.startswith("Enter a Calibre-Web NextGen service token")
    assert TOKEN not in message
    assert cwng.calls == []


# ─── The API ─────────────────────────────────────────────────────────────────


@pytest.fixture
def api(client, session):
    import hashlib

    from app.models import AdminAccount, ApiKey

    raw_key = "test_answers_key"
    admin = AdminAccount(username="apiadmin")
    admin.set_password("TestPass123")
    session.add(admin)
    session.flush()
    session.add(
        ApiKey(
            name="Answers",
            key_hash=hashlib.sha256(raw_key.encode()).hexdigest(),
            created_by_id=admin.id,
            is_active=True,
        )
    )
    session.commit()
    headers = {"X-API-Key": raw_key}
    return lambda method, path: client.open(path, method=method, headers=headers)


@pytest.mark.parametrize(
    ("method", "path"), [("DELETE", "/api/users/{}"), ("POST", "/api/users/{}/disable")]
)
def test_the_api_keeps_a_guest_that_the_token_cannot_see(
    session, cwng, guest, api, method, path
):
    cwng.users[int(guest.token)]["roles"]["edit"] = True

    response = api(method, path.format(guest.id))

    assert response.status_code == 502
    session.expire_all()
    assert session.get(User, guest.id) is not None
    assert [entry["username"] for entry in listed()] == ["sam"]


@pytest.mark.parametrize("path", ["/api/servers", "/api/users", "/api/status"])
def test_the_api_does_not_give_the_token(cwng, guest, api, path):
    response = api("GET", path)

    assert response.status_code == 200
    assert TOKEN not in response.get_data(as_text=True)
