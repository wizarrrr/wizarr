"""CWNG client: connection check, users, password reset and deletion."""

from unittest.mock import patch

import pytest
import requests

from app.models import MediaServer, User
from app.services.media import client_base
from app.services.media.cwng import CwngClient, CwngError
from app.services.servers import check_cwng
from tests.cwng_fake import TOKEN, URL, FakeCwng
from tests.cwng_http_server import CwngHttpServer


@pytest.fixture
def cwng(monkeypatch):
    fake = FakeCwng()
    monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
    return fake


@pytest.fixture
def server(session):
    row = MediaServer(name="Books", server_type="cwng", url=URL, api_key=TOKEN)
    session.add(row)
    session.commit()
    return row


def _client(server):
    return CwngClient(media_server=server)


def test_connection_check_needs_a_service_token(app):
    with app.app_context():
        ok, message = check_cwng(URL, "not-a-cwng-token")
    assert ok is False
    assert "cwng_st_" in message


def test_connection_check_lists_users(app, cwng):
    with (
        app.app_context(),
        patch(
            "app.services.outbound.get",
            side_effect=lambda url, **kwargs: cwng.request(
                "GET", url, headers=kwargs.get("headers")
            ),
        ),
    ):
        ok, message = check_cwng(URL, TOKEN)
    assert ok is True
    assert message == ""


def test_connection_check_refuses_a_wrong_token(app, cwng):
    with (
        app.app_context(),
        patch(
            "app.services.outbound.get",
            side_effect=lambda url, **kwargs: cwng.request(
                "GET", url, headers=kwargs.get("headers")
            ),
        ),
    ):
        ok, message = check_cwng(URL, "cwng_st_wrong")
    assert ok is False
    assert "token" in message.lower()


def test_create_user_sends_reader_roles(app, server, cwng):
    with app.app_context():
        user_id = _client(server).create_user(
            "sam", "Their-own-pw-1!", "sam@example.com", allow_downloads=True
        )
    account = cwng.user("sam")
    assert str(account["id"]) == user_id
    assert account["roles"]["viewer"] is True
    assert account["roles"]["download"] is True
    assert account["roles"]["passwd"] is True
    assert account["roles"]["admin"] is False
    assert cwng.passwords[account["id"]] == "Their-own-pw-1!"
    create_payloads = [
        kwargs.get("json")
        for method, path, kwargs in cwng.calls
        if method == "POST" and path == "/api/v1/admin/users"
    ]
    assert create_payloads[-1]["roles"]["passwd"] is True


def test_create_user_without_downloads(app, server, cwng):
    with app.app_context():
        _client(server).create_user(
            "sam", "Their-own-pw-1!", "sam@example.com", allow_downloads=False
        )
    assert cwng.user("sam")["roles"]["download"] is False
    assert cwng.user("sam")["roles"]["viewer"] is True
    assert cwng.user("sam")["roles"]["passwd"] is True


def test_create_user_surfaces_cwng_reason(app, server, cwng):
    cwng.add_user("sam", password="Password-1", email="sam@example.com")
    with app.app_context(), pytest.raises(CwngError, match="already taken"):
        _client(server).create_user("sam", "Their-own-pw-1!", "other@example.com")


def test_list_users_skips_hidden_accounts(app, server, cwng, session):
    reader_id = cwng.add_user(
        "reader",
        password="Password-1",
        email="reader@example.com",
        roles={"viewer": True, "download": True},
    )
    with app.app_context():
        users = _client(server).list_users()
    names = {user.username for user in users}
    assert names == {"reader"}
    assert users[0].token == str(reader_id)
    assert users[0].allow_downloads is True
    assert User.query.filter_by(server_id=server.id, username="admin").first() is None
    assert User.query.filter_by(server_id=server.id, username="Guest").first() is None


def test_sync_does_not_delete_hidden_accounts(app, server, cwng):
    cwng.add_user(
        "reader",
        password="Password-1",
        email="reader@example.com",
        roles={"viewer": True},
    )
    with app.app_context():
        _client(server).list_users()
    assert cwng.user("admin") is not None
    assert cwng.user("Guest") is not None
    delete_calls = [
        path for method, path, _kwargs in cwng.calls if path.endswith("/delete")
    ]
    assert delete_calls == []


def test_reset_password_sets_the_chosen_password(app, server, cwng):
    user_id = cwng.add_user(
        "sam",
        password="Old-Password-1",
        email="sam@example.com",
        roles={"viewer": True},
    )
    with app.app_context():
        assert _client(server).reset_password(str(user_id), "New-Password-2") is True
    assert cwng.passwords[user_id] == "New-Password-2"


def test_delete_user(app, server, cwng):
    user_id = cwng.add_user(
        "sam",
        password="Password-1",
        email="sam@example.com",
        roles={"viewer": True},
    )
    with app.app_context():
        _client(server).delete_user(str(user_id))
    assert cwng.user("sam") is None
    assert cwng.user("admin") is not None


def test_delete_hidden_account_is_not_found(app, server, cwng):
    admin = cwng.user("admin")
    with app.app_context(), pytest.raises(requests.HTTPError):
        _client(server).delete_user(str(admin["id"]))
    assert cwng.user("admin") is not None


def test_disable_is_not_supported(app, server):
    with app.app_context():
        assert _client(server).disable_user("2") is False
        assert _client(server).enable_user("2") is False


def test_live_http_contract_round_trip(app, session):
    """Talk to a real local HTTP server that implements the CWNG contract."""
    http = CwngHttpServer().start()
    try:
        row = MediaServer(name="Books", server_type="cwng", url=http.url, api_key=TOKEN)
        session.add(row)
        session.commit()
        with app.app_context():
            ok, message = check_cwng(http.url, TOKEN)
            assert ok is True, message
            client = CwngClient(media_server=row)
            user_id = client.create_user(
                "sam", "Their-own-pw-1!", "sam@example.com", allow_downloads=True
            )
            users = client.list_users()
            assert {user.username for user in users} == {"sam"}
            assert client.reset_password(user_id, "Their-new-pw-2!") is True
            client.delete_user(user_id)
            assert http.fake.user("sam") is None
            assert http.fake.user("admin") is not None
    finally:
        http.stop()
