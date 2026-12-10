"""Unit tests for AurralClient.

All HTTP calls go to fakes. No test uses the network.
"""

import logging
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
import requests

from app.models import Invitation, MediaServer, User
from app.services.media.aurral import AurralClient
from app.services.media.client_base import CLIENTS, DEFAULT_TIMEOUT


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        if text is not None:
            self.text = text
        elif payload is None:
            self.text = ""
        else:
            self.text = "json"

    def json(self):
        if isinstance(self._payload, ValueError):
            raise self._payload
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            err = requests.HTTPError(f"HTTP {self.status_code}")
            err.response = self  # type: ignore[assignment]
            raise err


class _FakeSession:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict] = []

    def request(self, method, url, headers=None, json=None, timeout=None, **kwargs):
        call = {
            "method": method,
            "url": url,
            "headers": dict(headers or {}),
            "json": json,
            "timeout": timeout,
            "kwargs": kwargs,
        }
        self.calls.append(call)
        return self._handler(call)


def _client(server_id=None, url="http://aurral.local/", token="admin-secret-key"):  # noqa: S107
    client = AurralClient.__new__(AurralClient)
    client.url = url.rstrip("/")
    client.token = token
    client.remote_errors = 0
    if server_id is not None:
        client.server_id = server_id
    return client


def _make_server(session, *, url="http://aurral.local/", api_key="admin-secret-key"):
    server = MediaServer(
        name="Aurral",
        server_type="aurral",
        url=url,
        api_key=api_key,
    )
    session.add(server)
    session.commit()
    return server


def test_registered_and_url_normalized(session):
    server = _make_server(session, url="http://aurral.local///")
    assert CLIENTS["aurral"] is AurralClient

    client = AurralClient(media_server=server)
    assert client.url == "http://aurral.local"
    assert client.token == "admin-secret-key"
    assert client.timeout == DEFAULT_TIMEOUT
    assert client.libraries() == {"music": "Music"}
    assert client.scan_libraries() == {"music": "Music"}
    assert client.now_playing() == []


def test_create_user_ok_payload_and_header():
    def handler(call):
        assert call["method"] == "POST"
        assert call["url"] == "http://aurral.local/api/users"
        assert call["headers"]["x-api-key"] == "admin-secret-key"
        assert call["timeout"] == DEFAULT_TIMEOUT
        return _FakeResponse(
            201,
            {
                "id": 42,
                "username": "alice",
                "role": "user",
                "permissions": call["json"]["permissions"],
            },
        )

    fake_session = _FakeSession(handler)
    client = _client()

    with patch(
        "app.services.media.client_base.get_http_session", return_value=fake_session
    ):
        user_id = client.create_user("alice", "SecretPass1!", "alice@example.com")

    assert user_id == "42"
    assert fake_session.calls[0]["json"] == {
        "username": "alice",
        "password": "SecretPass1!",
        "role": "user",
        "permissions": {
            "accessPlaylists": True,
            "addArtist": True,
            "addAlbum": True,
            "changeMonitoring": False,
            "deleteArtist": False,
            "deleteAlbum": False,
            "deleteTrack": False,
        },
    }


def test_create_user_409_raises_value_error_and_friendly_join_error(session):
    server = _make_server(session)
    session.add(Invitation(code="AURRAL1"))
    session.commit()

    def handler(_call):
        return _FakeResponse(409, {"error": "Username already exists"})

    fake_session = _FakeSession(handler)
    client = AurralClient(media_server=server)

    with patch(
        "app.services.media.client_base.get_http_session", return_value=fake_session
    ):
        with pytest.raises(ValueError, match="Username already exists"):
            client.create_user("alice", "SecretPass1!", "alice@example.com")

        ok, message = client._do_join(
            "alice", "SecretPass1!", "SecretPass1!", "alice@example.com", "AURRAL1"
        )

    assert not ok
    assert message == "That music username is taken. Pick another username."
    assert User.query.filter_by(server_id=server.id).count() == 0


def test_create_user_400_weak_password(session):
    server = _make_server(session)
    session.add(Invitation(code="AURRAL2"))
    session.commit()

    def handler(_call):
        return _FakeResponse(400, {"error": "Password is too weak"})

    fake_session = _FakeSession(handler)
    client = AurralClient(media_server=server)

    with patch(
        "app.services.media.client_base.get_http_session", return_value=fake_session
    ):
        with pytest.raises(ValueError, match="Password is too weak"):
            client.create_user("alice", "weakpass", "alice@example.com")

        ok, message = client._do_join(
            "alice", "weakpass", "weakpass", "alice@example.com", "AURRAL2"
        )

    assert not ok
    assert "weak" in message.lower()
    assert User.query.filter_by(server_id=server.id).count() == 0


def test_join_creates_local_user_and_runs_starter_flows_and_logout(session):
    server = _make_server(session)
    inv = Invitation(code="AURRAL3", duration="7", allow_downloads=True)
    session.add(inv)
    session.commit()

    def handler(call):
        if call["url"].endswith("/api/users") and call["method"] == "POST":
            return _FakeResponse(201, {"id": 99, "username": "bob", "role": "user"})
        if call["url"].endswith("/api/auth/login"):
            return _FakeResponse(200, {"token": "user-jwt-token"})
        if call["url"].endswith("/api/playlists/flows"):
            return _FakeResponse(200, {"ok": True})
        if call["url"].endswith("/api/auth/logout"):
            return _FakeResponse(200, {"ok": True})
        raise AssertionError(f"Unexpected call: {call}")

    fake_session = _FakeSession(handler)
    client = AurralClient(media_server=server)

    with (
        patch(
            "app.services.media.client_base.get_http_session", return_value=fake_session
        ),
        patch("app.services.media.aurral.get_http_session", return_value=fake_session),
    ):
        ok, message = client._do_join(
            "bob", "SuperSecret1!", "SuperSecret1!", "bob@example.com", "AURRAL3"
        )

    assert ok
    assert message == ""

    user = User.query.filter_by(server_id=server.id, username="bob").first()
    assert user is not None
    assert user.token == "99"
    assert user.email == "bob@example.com"
    assert user.code == "AURRAL3"
    assert user.allow_downloads is True
    assert user.expires is not None
    expected_expiry = datetime.now(UTC) + timedelta(days=7)
    expires_aware = user.expires.replace(tzinfo=UTC)
    assert abs((expires_aware - expected_expiry).total_seconds()) < 60

    assert [c["url"] for c in fake_session.calls] == [
        "http://aurral.local/api/users",
        "http://aurral.local/api/auth/login",
        "http://aurral.local/api/playlists/flows",
        "http://aurral.local/api/playlists/flows",
        "http://aurral.local/api/auth/logout",
    ]

    login_call = fake_session.calls[1]
    assert login_call["json"] == {"username": "bob", "password": "SuperSecret1!"}
    assert "x-api-key" not in login_call["headers"]

    flow_1, flow_2, logout_call = (
        fake_session.calls[2],
        fake_session.calls[3],
        fake_session.calls[4],
    )
    assert flow_1["json"] == {"templateId": "discover-weekly"}
    assert flow_2["json"] == {"templateId": "release-radar"}
    for call in (flow_1, flow_2, logout_call):
        assert call["headers"]["Authorization"] == "Bearer user-jwt-token"
        assert "x-api-key" not in call["headers"]


def test_starter_flow_failure_does_not_fail_join_and_logs_no_secrets(session, caplog):
    server = _make_server(session)
    session.add(Invitation(code="AURRAL4"))
    session.commit()

    def handler(call):
        if call["url"].endswith("/api/users") and call["method"] == "POST":
            return _FakeResponse(201, {"id": 101, "username": "carol", "role": "user"})
        if call["url"].endswith("/api/auth/login"):
            return _FakeResponse(200, {"token": "ephemeral-user-jwt"})
        if call["url"].endswith("/api/playlists/flows"):
            return _FakeResponse(500, {"error": "flow engine down"})
        if call["url"].endswith("/api/auth/logout"):
            return _FakeResponse(200, {"ok": True})
        raise AssertionError(f"Unexpected call: {call}")

    fake_session = _FakeSession(handler)
    client = AurralClient(media_server=server)

    with (
        caplog.at_level(logging.WARNING),
        patch(
            "app.services.media.client_base.get_http_session", return_value=fake_session
        ),
        patch("app.services.media.aurral.get_http_session", return_value=fake_session),
    ):
        ok, message = client._do_join(
            "carol", "CarolPass99!", "CarolPass99!", "carol@example.com", "AURRAL4"
        )

    assert ok
    assert message == ""
    assert User.query.filter_by(server_id=server.id, token="101").first() is not None
    # Logout still ran despite flow failure
    assert fake_session.calls[-1]["url"] == "http://aurral.local/api/auth/logout"
    assert "CarolPass99!" not in caplog.text
    assert "ephemeral-user-jwt" not in caplog.text
    assert "admin-secret-key" not in caplog.text


def test_list_users_skips_admin_and_service_users_and_syncs_local_rows(session):
    server = _make_server(session)
    stale = User(
        token="999",
        username="removed_user",
        email="removed@example.com",
        code="empty",
        server_id=server.id,
    )
    existing = User(
        token="11",
        username="oldname",
        email="alice@example.com",
        code="INV1",
        server_id=server.id,
    )
    session.add_all([stale, existing])
    session.commit()

    aurral_users = [
        {"id": 1, "username": "sysadmin", "role": "admin", "status": "active"},
        {"id": 2, "username": "homeassistant", "role": "user", "status": "active"},
        {"id": 3, "username": "seerrng", "role": "user", "status": "active"},
        {"id": 4, "username": "shelftest", "role": "user", "status": "active"},
        {"id": 5, "username": "api", "role": "user", "status": "active"},
        {"id": 11, "username": "alice", "role": "user", "status": "active"},
        {
            "id": 12,
            "username": "dave",
            "role": "user",
            "status": "disabled",
            "permissions": {"addAlbum": False, "addArtist": False},
        },
    ]

    fake_session = _FakeSession(lambda _call: _FakeResponse(200, aurral_users))
    client = AurralClient(media_server=server)

    with patch(
        "app.services.media.client_base.get_http_session", return_value=fake_session
    ):
        synced = client.list_users()

    usernames = sorted(u.username for u in synced)
    assert usernames == ["alice", "dave"]

    db_users = {u.token: u for u in User.query.filter_by(server_id=server.id).all()}
    assert set(db_users.keys()) == {"11", "12"}
    assert db_users["11"].username == "alice"
    assert db_users["11"].email == "alice@example.com"
    assert db_users["11"].is_disabled is False
    assert db_users["12"].username == "dave"
    assert db_users["12"].is_disabled is True
    # downloads follow the user's Aurral permission (on when Aurral sends none)
    assert db_users["11"].allow_downloads is True
    assert db_users["12"].allow_downloads is False


def test_delete_user_resolves_username_to_id():
    def handler(call):
        if call["method"] == "GET" and call["url"] == "http://aurral.local/api/users":
            return _FakeResponse(
                200,
                [
                    {"id": 1, "username": "admin", "role": "admin", "status": "active"},
                    {"id": 15, "username": "alice", "role": "user", "status": "active"},
                ],
            )
        if (
            call["method"] == "DELETE"
            and call["url"] == "http://aurral.local/api/users/15"
        ):
            return _FakeResponse(204, None)
        raise AssertionError(f"Unexpected call: {call}")

    fake_session = _FakeSession(handler)
    client = _client()

    with patch(
        "app.services.media.client_base.get_http_session", return_value=fake_session
    ):
        client.delete_user("alice")
        client.delete_user("15")

    assert [(c["method"], c["url"]) for c in fake_session.calls] == [
        ("GET", "http://aurral.local/api/users"),
        ("DELETE", "http://aurral.local/api/users/15"),
        ("DELETE", "http://aurral.local/api/users/15"),
    ]


def test_disable_enable_update_and_reset_password():
    fake_session = _FakeSession(lambda _call: _FakeResponse(200, {"status": "ok"}))
    client = _client()

    with patch(
        "app.services.media.client_base.get_http_session", return_value=fake_session
    ):
        assert client.disable_user("15") is True
        assert client.enable_user("15") is True
        assert client.reset_password("15", "NewSecret1!") is True
        updated = client.update_user("15", {"status": "active"})

    assert updated == {"status": "ok"}
    assert [(c["method"], c["url"], c["json"]) for c in fake_session.calls] == [
        ("PATCH", "http://aurral.local/api/users/15", {"status": "disabled"}),
        ("PATCH", "http://aurral.local/api/users/15", {"status": "active"}),
        ("PATCH", "http://aurral.local/api/users/15", {"password": "NewSecret1!"}),
        ("PATCH", "http://aurral.local/api/users/15", {"status": "active"}),
    ]


def test_check_connection_true_and_false_on_401():
    def ok_handler(call):
        if call["url"].endswith("/api/health/live"):
            return _FakeResponse(200, {"status": "ok"})
        if call["url"].endswith("/api/users"):
            assert call["headers"]["x-api-key"] == "good-key"
            return _FakeResponse(200, [])
        raise AssertionError(f"Unexpected call: {call}")

    def unauthorized_handler(call):
        if call["url"].endswith("/api/health/live"):
            return _FakeResponse(200, {"status": "ok"})
        if call["url"].endswith("/api/users"):
            return _FakeResponse(401, {"error": "Unauthorized"})
        raise AssertionError(f"Unexpected call: {call}")

    with patch(
        "app.services.media.client_base.get_http_session",
        return_value=_FakeSession(ok_handler),
    ):
        ok, _ = AurralClient.check_connection("http://aurral.local/", "good-key")
        assert ok is True

    with patch(
        "app.services.media.client_base.get_http_session",
        return_value=_FakeSession(unauthorized_handler),
    ):
        ok, msg = AurralClient.check_connection("http://aurral.local/", "bad-key")
        assert ok is False
        assert msg


def test_get_user_details_and_statistics_safe_defaults():
    users_payload = [
        {"id": 1, "username": "admin", "role": "admin", "status": "active"},
        {"id": 2, "username": "api", "role": "user", "status": "active"},
        {
            "id": 22,
            "username": "erin",
            "role": "user",
            "status": "active",
            "createdAt": "2026-01-01T12:00:00Z",
            "lastLoginAt": "2026-02-01T12:00:00Z",
        },
    ]
    client = _client()

    with patch(
        "app.services.media.client_base.get_http_session",
        return_value=_FakeSession(lambda _call: _FakeResponse(200, users_payload)),
    ):
        details = client.get_user_details("22")
        assert details.user_id == "22"
        assert details.username == "erin"
        assert details.is_enabled is True
        assert details.is_admin is False

        legacy = client.get_user("erin")
        assert legacy["id"] == "22"
        assert legacy["username"] == "erin"

        assert client.get_user_count() == 1
        stats = client.statistics()
        assert stats["user_stats"]["total_users"] == 1
        assert stats["server_stats"]["name"] == "Aurral"
        ro = client.get_readonly_statistics()
        assert ro["user_stats"]["total_users"] == 1
        assert ro["server_stats"]["name"] == "Aurral"

    # Safe defaults when server is unreachable
    def fail_handler(_call):
        raise requests.ConnectionError("connection refused")

    with patch(
        "app.services.media.client_base.get_http_session",
        return_value=_FakeSession(fail_handler),
    ):
        assert client.get_user_count() == 0
        assert client.get_server_info()["name"] == "Aurral"
        assert client.statistics()["user_stats"]["total_users"] == 0
        assert client.get_readonly_statistics()["user_stats"]["total_users"] == 0


def test_create_user_without_downloads_cannot_add_music():
    fake_session = _FakeSession(
        lambda call: _FakeResponse(201, {"id": 43, "username": "erin", "role": "user"})
    )
    client = _client()

    with patch(
        "app.services.media.client_base.get_http_session", return_value=fake_session
    ):
        client.create_user("erin", "SecretPass1!", allow_downloads=False)

    permissions = fake_session.calls[0]["json"]["permissions"]
    assert permissions["addArtist"] is False
    assert permissions["addAlbum"] is False
    assert permissions["accessPlaylists"] is True
