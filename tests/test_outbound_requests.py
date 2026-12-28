"""Outbound requests to URLs that an admin types.

Wizarr calls media servers, companion apps and notification services at URLs
that an admin types. These tests check that:

* only a logged-in admin can make Wizarr send such a request;
* a LAN or loopback address still works;
* a scheme other than http/https, and a link-local or cloud metadata address,
  are refused before Wizarr connects;
* a connection check does not follow a redirect to a different host;
* Wizarr does not show the body of an upstream reply to the admin.

The tests use a local HTTP listener on 127.0.0.1. They make no other network
connections.
"""

import base64
import ipaddress
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import requests
import urllib3.util.connection

from app.extensions import db
from app.forms.connections import ConnectionForm
from app.models import Connection, MediaServer, Notification, User
from app.services import outbound

UPSTREAM_SECRET = "UPSTREAM-BODY-7f3a91"


class _Listener:
    """A local HTTP server that records each request it gets."""

    def __init__(self):
        self.requests: list[dict] = []
        self.replies: dict[str, tuple[int, dict, bytes, str | None]] = {}
        self.default = (200, {"Content-Type": "application/json"}, b"[]", None)
        listener = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                listener.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": dict(self.headers),
                        "body": self.rfile.read(length) if length else b"",
                    }
                )
                path = self.path.split("?", 1)[0]
                status, headers, body, reason = listener.replies.get(
                    path, listener.default
                )
                self.send_response(status, reason)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_DELETE = _handle

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def reply(self, path, status=200, body=b"[]", headers=None, reason=None):
        """Set the reply for *path*. The path "*" sets the reply for all others."""
        reply = (
            status,
            {"Content-Type": "application/json"} if headers is None else headers,
            body if isinstance(body, bytes) else body.encode(),
            reason,
        )
        if path == "*":
            self.default = reply
        else:
            self.replies[path] = reply

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def listener():
    server = _Listener()
    yield server
    server.close()


@pytest.fixture
def other_listener():
    server = _Listener()
    yield server
    server.close()


@pytest.fixture
def connections(monkeypatch):
    """Record each TCP connection that urllib3 opens.

    Connections to loopback go through. Other connections are refused, so a
    test never reaches the network, and the test can see the attempt.
    """
    attempts: list[str] = []
    real = urllib3.util.connection.create_connection

    def fake_create_connection(address, *args, **kwargs):
        host = address[0]
        attempts.append(host)
        if host in ("127.0.0.1", "localhost", "::1"):
            return real(address, *args, **kwargs)
        raise ConnectionRefusedError(f"test refused a connection to {host}")

    monkeypatch.setattr(
        urllib3.util.connection, "create_connection", fake_create_connection
    )
    return attempts


@pytest.fixture
def tidy_rows(session):
    yield session
    db.session.rollback()
    db.session.query(Notification).delete()
    db.session.query(Connection).delete()
    db.session.commit()


@pytest.fixture
def media_server(session):
    server = MediaServer(
        name="Jellyfin", server_type="jellyfin", url="http://192.168.1.5:8096"
    )
    session.add(server)
    session.commit()
    return server


REFUSED_URLS = [
    pytest.param("ftp://127.0.0.1/", "http:// or https://", id="ftp-scheme"),
    pytest.param("file:///etc/passwd", "http:// or https://", id="file-scheme"),
    pytest.param("gopher://127.0.0.1:70/", "http:// or https://", id="gopher-scheme"),
    pytest.param(
        "http://169.254.169.254/latest/meta-data", "link-local", id="aws-imds"
    ),
    pytest.param("http://[fd00:ec2::254]/", "link-local", id="aws-imds-ipv6"),
    pytest.param("http://[::ffff:169.254.169.254]/", "link-local", id="mapped"),
    pytest.param("http://2852039166/", "link-local", id="imds-as-integer"),
    pytest.param("http://0xa9.0xfe.0xa9.0xfe/", "link-local", id="imds-as-hex"),
    pytest.param("http://[fe80::1]/", "link-local", id="ipv6-link-local"),
    pytest.param("http://[64:ff9b::a9fe:a9fe]/", "link-local", id="nat64"),
    pytest.param("http://[2002:a9fe:a9fe::1]/", "link-local", id="6to4"),
    pytest.param("http://[::169.254.169.254]/", "link-local", id="ipv4-compatible"),
    pytest.param("http://100.100.100.200/", "link-local", id="alibaba-metadata"),
    pytest.param("http://169.254.169.254./", "link-local", id="trailing-dot"),
    pytest.param("http://①⑥⑨.②⑤④.①⑥⑨.②⑤④/", "link-local", id="unicode-digits"),
    pytest.param("http://127.0.0.1:80\\@example.com/", "not valid", id="backslash"),
    pytest.param("http://169.254.169.254\t/", "not valid", id="control-char"),
]

LAN_URLS = [
    "http://192.168.1.10:8096",
    "http://10.0.0.5:32400",
    "http://172.17.0.3:5055",
    "http://127.0.0.1:8096",
    "http://localhost:8096",
    "http://jellyfin:8096",
    "https://media.example.com/jellyfin",
    "http://100.101.102.103:8096",  # Tailscale (CGNAT) addresses stay allowed
    "http://100.64.0.1:8096",
    "http://[::1]:8096",
    "http://[fd12:3456::5]:8096",  # IPv6 unique local address
    "http://[64:ff9b::c0a8:105]:8096",  # NAT64 form of 192.168.1.5
    "http://plex.local.:32400",  # trailing dot of a full name
]


# ─── Who can trigger an outbound request ────────────────────────────────────


def test_an_invited_user_never_gets_a_login_session(session):
    """Only admin rows load as the Flask-Login user; invitees do not."""
    from app.extensions import load_user

    invitee = User(token="t", username="invitee", email="i@example.com", code="ABC123")
    session.add(invitee)
    session.commit()

    loaded = load_user(str(invitee.id))
    assert not isinstance(loaded, User)
    assert load_user(f"user:{invitee.id}") is None


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/settings/servers/create", {"server_type": "jellyfin"}),
        ("/settings/servers/1/edit", {"server_type": "jellyfin"}),
        ("/settings/scan-libraries", {"server_type": "jellyfin", "api_key": "k"}),
        ("/settings/notifications/create", {"notification_service": "discord"}),
        ("/settings/notifications/edit/1", {"notification_service": "discord"}),
        ("/settings/connections/test", {"connection_type": "ombi", "api_key": "k"}),
        ("/settings/connections/create", {"connection_type": "ombi"}),
    ],
)
def test_outbound_routes_need_an_admin_login(client, session, listener, path, data):
    form = {**data, "server_url": listener.url, "url": listener.url}
    resp = client.post(path, data=form)

    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]
    assert listener.requests == []


@pytest.mark.parametrize("path", ["/plex/scan", "/jf/scan", "/emby/scan"])
def test_scan_routes_need_an_admin_login(client, session, listener, path):
    query = {"plex_url": listener.url, "plex_token": "t"}
    query |= {"url": listener.url, "api_key": "k"}
    resp = client.post(path, query_string=query)

    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]
    assert listener.requests == []


def test_image_proxy_does_not_fetch_a_url_the_caller_chose(client, session, listener):
    """The only public route that fetches a URL takes an encrypted token."""
    payload = json.dumps({"url": f"{listener.url}/x", "server_id": None}).encode()
    unsigned = base64.urlsafe_b64encode(payload).decode().rstrip("=")

    for token in (unsigned, f"sig.{unsigned}", listener.url):
        resp = client.get("/image-proxy", query_string={"token": token})
        assert resp.status_code == 403

    assert listener.requests == []


# ─── Media server connection check (create / edit / legacy settings) ────────


def _create_server(admin_client, server_type, url, **extra):
    return admin_client.post(
        "/settings/servers/create",
        data={
            "server_name": "Test",
            "server_type": server_type,
            "server_url": url,
            "api_key": "ADMIN-KEY",
            **extra,
        },
    )


def test_server_check_reaches_a_lan_server(admin_client, listener):
    resp = _create_server(admin_client, "jellyfin", listener.url)

    assert resp.status_code == 302
    assert listener.requests[0]["path"] == "/System/Info"
    assert MediaServer.query.filter_by(url=listener.url).count() == 1


@pytest.mark.parametrize(("url", "message"), REFUSED_URLS)
def test_server_check_refuses_url(admin_client, connections, url, message):
    resp = _create_server(admin_client, "jellyfin", url)

    assert message in resp.get_data(as_text=True)
    assert connections == []
    assert MediaServer.query.count() == 0


@pytest.mark.parametrize(("url", "message"), REFUSED_URLS[:4])
def test_server_edit_refuses_url(admin_client, media_server, connections, url, message):
    resp = admin_client.post(
        f"/settings/servers/{media_server.id}/edit",
        data={
            "server_name": "Renamed",
            "server_type": "jellyfin",
            "server_url": url,
            "api_key": "k",
        },
    )

    assert message in resp.get_data(as_text=True)
    assert connections == []
    db.session.refresh(media_server)
    assert media_server.url == "http://192.168.1.5:8096"


@pytest.mark.parametrize(("url", "message"), REFUSED_URLS)
def test_shared_server_check_refuses_url(app, connections, url, message):
    """The setup wizard and the server modals use this shared check."""
    from app.services.media.service import check_server_connection

    with app.app_context():
        ok, error = check_server_connection("plex", url, "token")

    assert ok is False
    assert message in error
    assert connections == []


def test_host_name_that_resolves_to_a_refused_address_is_refused(
    admin_client, listener, monkeypatch
):
    """The check at connection time sees the resolved address, not the name.

    No test machine has a link-local server, so this test refuses loopback for
    a moment and uses the name "localhost".
    """
    monkeypatch.setattr(
        outbound,
        "BLOCKED_NETWORKS",
        (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")),
    )
    url = f"http://localhost:{listener.port}"

    resp = _create_server(admin_client, "jellyfin", url)

    assert "link-local" in resp.get_data(as_text=True)
    assert listener.requests == []
    assert MediaServer.query.count() == 0


def test_server_check_does_not_follow_redirect_to_another_host(
    admin_client, listener, other_listener
):
    other_host = f"http://localhost:{other_listener.port}/System/Info"
    listener.reply("/System/Info", 302, b"", {"Location": other_host})

    resp = _create_server(admin_client, "jellyfin", listener.url)

    assert "redirected to a different host" in resp.get_data(as_text=True)
    assert other_listener.requests == []
    assert MediaServer.query.count() == 0


def test_server_check_follows_redirect_on_the_same_host(admin_client, listener):
    listener.reply("/System/Info", 301, b"", {"Location": "/jf/System/Info"})

    resp = _create_server(admin_client, "jellyfin", listener.url)

    assert resp.status_code == 302
    assert [r["path"] for r in listener.requests[:2]] == [
        "/System/Info",
        "/jf/System/Info",
    ]


def test_plex_check_does_not_show_the_upstream_body(admin_client, listener):
    listener.reply("/", 500, f"<html>{UPSTREAM_SECRET}</html>", {})

    resp = _create_server(admin_client, "plex", listener.url)
    html = resp.get_data(as_text=True)

    assert listener.requests, "the Plex check did not run"
    assert UPSTREAM_SECRET not in html
    assert "HTTP 500" in html


def test_plex_check_does_not_follow_redirect_to_another_host(
    admin_client, listener, other_listener
):
    other_host = f"http://localhost:{other_listener.port}/"
    listener.reply("/", 302, b"", {"Location": other_host})

    resp = _create_server(admin_client, "plex", listener.url)

    assert "redirected to a different host" in resp.get_data(as_text=True)
    assert other_listener.requests == []


def test_navidrome_check_does_not_show_the_upstream_message(admin_client, listener):
    reply = {
        "subsonic-response": {
            "status": "failed",
            "error": {"code": 0, "message": UPSTREAM_SECRET},
        }
    }
    listener.reply("/rest/ping", 200, json.dumps(reply))

    resp = _create_server(admin_client, "navidrome", listener.url)
    html = resp.get_data(as_text=True)

    assert listener.requests, "the Navidrome check did not run"
    assert UPSTREAM_SECRET not in html


# ─── Library scans with typed credentials ───────────────────────────────────


def _raise_upstream_text(*args, **kwargs):
    # A client error can carry upstream text, for example an HTTP reason phrase.
    raise RuntimeError(f"<script>{UPSTREAM_SECRET}</script>")


def test_legacy_library_scan_does_not_show_upstream_text(admin_client, monkeypatch):
    monkeypatch.setattr(
        "app.blueprints.settings.routes.scan_media", _raise_upstream_text
    )

    resp = admin_client.post(
        "/settings/scan-libraries",
        data={"server_type": "plex", "server_url": "http://10.0.0.5", "api_key": "k"},
    )
    html = resp.get_data(as_text=True)

    assert UPSTREAM_SECRET not in html
    assert "<script>" not in html
    assert "Library scan failed" in html


@pytest.mark.parametrize(("url", "message"), REFUSED_URLS[:4])
def test_legacy_library_scan_refuses_url(admin_client, connections, url, message):
    resp = admin_client.post(
        "/settings/scan-libraries",
        data={"server_type": "jellyfin", "server_url": url, "api_key": "k"},
    )

    assert message in resp.get_data(as_text=True)
    assert connections == []


def test_stored_server_library_scan_does_not_show_upstream_text(
    admin_client, media_server, monkeypatch
):
    monkeypatch.setattr(
        "app.blueprints.media_servers.routes.scan_libraries_for_server",
        _raise_upstream_text,
    )

    resp = admin_client.post(f"/settings/servers/{media_server.id}/scan-libraries")
    html = resp.get_data(as_text=True)

    assert resp.status_code == 500
    assert UPSTREAM_SECRET not in html
    assert "<script>" not in html
    with admin_client.session_transaction() as flask_session:
        flashed = " ".join(m for _c, m in flask_session.get("_flashes", []))
    assert UPSTREAM_SECRET not in flashed


@pytest.mark.parametrize("url", ["ftp://127.0.0.1/", "http://169.254.169.254/"])
def test_plex_scan_refuses_url(admin_client, connections, url):
    resp = admin_client.post(
        "/plex/scan", query_string={"plex_url": url, "plex_token": "t"}
    )

    assert resp.status_code == 400
    assert connections == []


@pytest.mark.parametrize("url", ["ftp://127.0.0.1/", "http://169.254.169.254/"])
def test_media_scan_refuses_url(admin_client, connections, url):
    resp = admin_client.post("/jf/scan", query_string={"url": url, "api_key": "k"})

    assert resp.status_code == 400
    assert connections == []


# ─── Notification agents ────────────────────────────────────────────────────


def _create_agent(admin_client, service, url, **extra):
    return admin_client.post(
        "/settings/notifications/create",
        data={"name": "Agent", "notification_service": service, "url": url, **extra},
    )


@pytest.mark.parametrize("service", ["discord", "ntfy", "notifiarr", "telegram"])
def test_notification_test_reaches_a_lan_service(
    admin_client, tidy_rows, listener, service
):
    extra = {"channel_id": "1", "telegram_bot_token": "b", "telegram_chat_id": "c"}

    resp = _create_agent(admin_client, service, f"{listener.url}/hook", **extra)

    assert resp.status_code == 302
    assert listener.requests[0]["method"] == "POST"
    assert listener.requests[0]["path"].startswith("/hook")
    assert Notification.query.count() == 1


@pytest.mark.parametrize("service", ["discord", "ntfy", "notifiarr", "telegram"])
@pytest.mark.parametrize(("url", "message"), REFUSED_URLS[:5])
def test_notification_refuses_url(
    admin_client, tidy_rows, connections, service, url, message
):
    extra = {"channel_id": "1", "telegram_bot_token": "b", "telegram_chat_id": "c"}

    resp = _create_agent(admin_client, service, url, **extra)

    assert message in resp.get_data(as_text=True)
    assert connections == []
    assert Notification.query.count() == 0


def test_notification_edit_refuses_url(admin_client, tidy_rows, connections):
    agent = Notification(name="A", type="discord", url="http://192.168.1.2/hook")
    db.session.add(agent)
    db.session.commit()

    resp = admin_client.post(
        f"/settings/notifications/edit/{agent.id}",
        data={
            "name": "A",
            "notification_service": "discord",
            "url": "http://169.254.169.254/latest/meta-data",
        },
    )

    assert "link-local" in resp.get_data(as_text=True)
    assert connections == []
    db.session.refresh(agent)
    assert agent.url == "http://192.168.1.2/hook"


def test_apprise_url_with_a_link_local_host_is_refused(admin_client, tidy_rows):
    resp = _create_agent(
        admin_client, "apprise", "discord://id/token, json://169.254.169.254/x"
    )

    assert "link-local" in resp.get_data(as_text=True)
    assert Notification.query.count() == 0


def test_notification_does_not_follow_redirect_to_another_host(
    listener, other_listener
):
    from app.services.notifications import _discord

    other_host = f"http://localhost:{other_listener.port}/hook"
    listener.reply("/hook", 307, b"", {"Location": other_host})

    assert _discord("msg", f"{listener.url}/hook") is False
    assert other_listener.requests == []


# ─── Companion connections ──────────────────────────────────────────────────


def _connection_form(media_server, url, connection_type="ombi"):
    return {
        "connection_type": connection_type,
        "name": "Companion",
        "url": url,
        "api_key": "COMPANION-KEY",
        "media_server_id": str(media_server.id),
    }


def test_connection_test_reaches_a_lan_service(admin_client, media_server, listener):
    listener.reply("/api/v1/Settings/about", 200, b"{}")

    resp = admin_client.post(
        "/settings/connections/test", data=_connection_form(media_server, listener.url)
    )

    assert "Connection successful" in resp.get_data(as_text=True)
    assert listener.requests[0]["path"] == "/api/v1/Settings/about"


@pytest.mark.parametrize(("url", "message"), REFUSED_URLS[:5])
def test_connection_test_refuses_url(
    admin_client, media_server, connections, url, message
):
    resp = admin_client.post(
        "/settings/connections/test", data=_connection_form(media_server, url)
    )

    assert message in resp.get_data(as_text=True)
    assert connections == []


def test_connection_edit_refuses_url(admin_client, media_server, tidy_rows):
    connection = Connection(
        connection_type="ombi",
        name="Ombi",
        url="http://192.168.1.6:5000",
        api_key="k",
        media_server_id=media_server.id,
    )
    db.session.add(connection)
    db.session.commit()

    resp = admin_client.post(
        f"/settings/connections/{connection.id}/edit",
        data=_connection_form(media_server, "http://169.254.169.254/"),
    )

    assert "link-local" in resp.get_data(as_text=True)
    db.session.refresh(connection)
    assert connection.url == "http://192.168.1.6:5000"


@pytest.mark.parametrize("url", LAN_URLS)
def test_connection_form_accepts_lan_urls(app, media_server, url):
    with app.test_request_context(
        method="POST", data=_connection_form(media_server, url)
    ):
        form = ConnectionForm()
        assert form.validate(), form.errors


def test_connection_test_does_not_follow_redirect_to_another_host(
    admin_client, media_server, listener, other_listener
):
    other_host = f"http://localhost:{other_listener.port}/api/v1/Settings/about"
    listener.reply("/api/v1/Settings/about", 302, b"", {"Location": other_host})

    resp = admin_client.post(
        "/settings/connections/test", data=_connection_form(media_server, listener.url)
    )

    assert "redirected to a different host" in resp.get_data(as_text=True)
    assert other_listener.requests == []


def test_audiobookrequest_test_does_not_show_upstream_fields(
    admin_client, media_server, listener
):
    listener.reply(
        "/api/users/me", 200, json.dumps({"username": UPSTREAM_SECRET + " <b>"})
    )

    resp = admin_client.post(
        "/settings/connections/test",
        data=_connection_form(media_server, listener.url, "audiobookrequest"),
    )

    assert listener.requests, "the test did not run"
    assert UPSTREAM_SECRET not in resp.get_data(as_text=True)


# ─── The helper itself ──────────────────────────────────────────────────────


@pytest.mark.parametrize("url", LAN_URLS)
def test_url_error_accepts_lan_urls(app, url):
    with app.app_context():
        assert outbound.url_error(url) is None


@pytest.mark.parametrize(("url", "message"), REFUSED_URLS)
def test_url_error_refuses(app, url, message):
    with app.app_context():
        assert message in (outbound.url_error(url) or "")


def test_guarded_get_reaches_loopback(listener):
    assert outbound.get(f"{listener.url}/ok", timeout=5).status_code == 200


# ─── The host machine under rootless Podman (169.254.1.2) ───────────────────

PODMAN_HOST = "169.254.1.2"

# The addresses next to it, and the metadata and credential services of AWS.
STILL_REFUSED = [
    "169.254.1.1",
    "169.254.1.3",
    "169.254.169.254",
    "169.254.170.2",
    "169.254.170.23",
]


class _PeerSocket(socket.socket):
    """A loopback socket that reports the peer address in ``peer``."""

    peer: str

    def getpeername(self):
        return (self.peer, 80)


@pytest.fixture
def fake_network(listener, monkeypatch):
    """Connect each address to *listener*, but keep the address as the peer.

    The returned dict gives the address that a host name resolves to.
    """
    names: dict[str, str] = {}

    def fake_create_connection(address, *args, **kwargs):
        loopback = socket.create_connection(("127.0.0.1", listener.port))
        sock = _PeerSocket(fileno=loopback.detach())
        sock.peer = names.get(address[0], address[0])
        return sock

    monkeypatch.setattr(
        urllib3.util.connection, "create_connection", fake_create_connection
    )
    return names


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.1.2:8096",
        "http://169.254.1.2.:8096",
        "http://2851995906:8096",
        "http://0xa9fe0102:8096",
        "http://0xa9.0xfe.0x1.0x2:8096",
        "http://169.254.258:8096",
    ],
)
def test_url_error_accepts_the_podman_host_address(app, url):
    with app.app_context():
        assert outbound.url_error(url) is None


def test_url_error_accepts_an_apprise_url_with_the_podman_host_address(app):
    with app.app_context():
        assert outbound.url_error("json://169.254.1.2/x", check_scheme=False) is None


@pytest.mark.parametrize(
    "host",
    [
        *STILL_REFUSED,
        "2851995905",  # 169.254.1.1
        "0xa9fe0103",  # 169.254.1.3
        # Podman does not use an IPv6 address that carries 169.254.1.2.
        "[::ffff:169.254.1.2]",
        "[::169.254.1.2]",
        "[64:ff9b::a9fe:102]",
        "[2002:a9fe:102::1]",
    ],
)
def test_url_error_refuses_the_other_link_local_addresses(app, host):
    with app.app_context():
        assert "link-local" in (outbound.url_error(f"http://{host}/") or "")
        apprise_problem = outbound.url_error(f"json://{host}/", check_scheme=False)
        assert "link-local" in (apprise_problem or "")


@pytest.mark.parametrize("host", [PODMAN_HOST, "host.containers.internal"])
def test_server_check_reaches_the_podman_host(
    admin_client, listener, fake_network, host
):
    fake_network["host.containers.internal"] = PODMAN_HOST
    url = f"http://{host}:8096"

    resp = _create_server(admin_client, "jellyfin", url)

    assert resp.status_code == 302
    assert listener.requests[0]["path"] == "/System/Info"
    assert MediaServer.query.filter_by(url=url).count() == 1


@pytest.mark.parametrize("peer", [*STILL_REFUSED, "::ffff:169.254.1.2"])
def test_host_name_that_resolves_to_another_link_local_address_is_refused(
    app, listener, fake_network, peer
):
    fake_network["host.containers.internal"] = peer

    with app.app_context(), pytest.raises(outbound.BlockedURLError, match="link-local"):
        outbound.get("http://host.containers.internal:8096/x", timeout=5)

    assert listener.requests == []


def test_redirect_from_the_podman_host_to_a_metadata_address_is_refused(
    app, listener, fake_network
):
    location = "http://169.254.169.254/latest/meta-data/"
    listener.reply("/r", 302, b"", {"Location": location})

    with app.app_context(), pytest.raises(outbound.BlockedURLError, match="redirected"):
        outbound.get(f"http://{PODMAN_HOST}:8096/r", timeout=5)

    assert [r["path"] for r in listener.requests] == ["/r"]


# ─── Second review: text forms, scans, saved servers, redirects ─────────────

# The reviewer's list of ways to write a metadata address.
METADATA_FORMS = [
    "http://169.254.169.254/latest/meta-data/",
    "http://[::ffff:169.254.169.254]/",
    "http://[::ffff:a9fe:a9fe]/",
    "http://[0:0:0:0:0:ffff:a9fe:a9fe]/",
    "http://2852039166/",
    "http://0xa9fea9fe/",
    "http://0251.0376.0251.0376/",
    "http://0xa9.0xfe.0xa9.0xfe/",
    "http://169.254.43518/",
    "http://169.16689662/",
    "http://user:pw@169.254.169.254/",
    "http://169.254.169.254:80@169.254.169.254/",
    "http://[fe80::1%25eth0]/",
    "http://[fd00:ec2::254]/",
    "HTTP://169.254.169.254/",
    " http://169.254.169.254/",
    "http://169.254.169.254./",
    "http://[64:ff9b::a9fe:a9fe]/",
    "http://[2002:a9fe:a9fe::1]/",
    "http://[::169.254.169.254]/",
    "http://169.254.169.254\\@example.com/",
    "http://100.100.100.200/",
]


@pytest.mark.parametrize("url", METADATA_FORMS)
def test_url_error_refuses_every_form_of_a_metadata_address(app, url):
    with app.app_context():
        assert outbound.url_error(url) is not None


def _refuse_loopback(monkeypatch):
    """Refuse loopback for one test: "localhost" then stands for a host name
    that resolves to a refused address. No test machine has a link-local
    server."""
    monkeypatch.setattr(
        outbound,
        "BLOCKED_NETWORKS",
        (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")),
    )


@pytest.mark.parametrize(
    "template",
    [
        "http://localhost:{port}/x",
        "http://127.0.0.1:{port}\\@example.com/x",
        "http://①②⑦.⓪.⓪.①:{port}/x",
    ],
)
def test_guarded_get_sends_nothing_to_a_refused_address(
    app, listener, monkeypatch, template
):
    _refuse_loopback(monkeypatch)

    with app.app_context(), pytest.raises(requests.RequestException):
        outbound.get(template.format(port=listener.port), timeout=3)

    assert listener.requests == []


@pytest.mark.parametrize(
    "path", ["/jf/scan", "/emby/scan", "/abs/scan", "/kavita/scan", "/komga/scan"]
)
def test_media_scan_checks_the_resolved_address(
    admin_client, listener, monkeypatch, path
):
    _refuse_loopback(monkeypatch)
    url = f"http://localhost:{listener.port}"

    admin_client.post(path, query_string={"url": url, "api_key": "KEY"})

    assert listener.requests == []


@pytest.mark.parametrize(
    "server_type",
    ["jellyfin", "emby", "audiobookshelf", "kavita", "komga", "romm", "plex"],
)
def test_scan_with_typed_credentials_checks_the_resolved_address(
    app, session, listener, monkeypatch, server_type
):
    from app.services.invitation_manager import LibraryScanner

    _refuse_loopback(monkeypatch)
    url = f"http://localhost:{listener.port}"

    _ok, libraries = LibraryScanner.scan_with_credentials(server_type, url, "KEY")

    assert not libraries
    assert listener.requests == []


@pytest.mark.parametrize("server_type", ["jellyfin", "emby", "komga", "romm"])
def test_legacy_library_scan_checks_the_resolved_address(
    admin_client, listener, monkeypatch, server_type
):
    _refuse_loopback(monkeypatch)

    admin_client.post(
        "/settings/scan-libraries",
        data={
            "server_type": server_type,
            "server_url": f"http://localhost:{listener.port}",
            "api_key": "KEY",
        },
    )

    assert listener.requests == []


def test_media_scan_refuses_a_backslash_url(admin_client, listener):
    url = f"http://127.0.0.1:{listener.port}\\@example.com"

    resp = admin_client.post("/jf/scan", query_string={"url": url, "api_key": "k"})

    assert resp.status_code == 400
    assert listener.requests == []


@pytest.mark.parametrize("path", ["/jf/scan", "/emby/scan", "/komga/scan"])
def test_media_scan_does_not_follow_redirect_to_another_host(
    admin_client, listener, other_listener, path
):
    other_host = f"http://localhost:{other_listener.port}/elsewhere"
    listener.reply("*", 302, b"", {"Location": other_host})

    admin_client.post(path, query_string={"url": listener.url, "api_key": "KEY"})

    assert listener.requests, "the scan did not run"
    assert other_listener.requests == []


def test_saved_server_scan_checks_the_resolved_address(
    admin_client, session, listener, monkeypatch
):
    """A saved server whose host name later resolves to a refused address."""
    server = MediaServer(
        name="J", server_type="jellyfin", url=f"http://localhost:{listener.port}"
    )
    server.api_key = "SAVED-KEY"
    session.add(server)
    session.commit()
    _refuse_loopback(monkeypatch)

    admin_client.post(f"/settings/servers/{server.id}/scan-libraries")

    assert listener.requests == []


def test_saved_server_calls_do_not_follow_redirect_to_another_port(
    listener, other_listener
):
    from app.services.media.client_base import get_http_session

    other_port = f"http://127.0.0.1:{other_listener.port}/Users"
    listener.reply("/Users", 302, b"", {"Location": other_port})

    with pytest.raises(outbound.BlockedURLError):
        get_http_session().get(
            f"{listener.url}/Users", headers={"X-Emby-Token": "SAVED"}, timeout=5
        )

    assert other_listener.requests == []


def test_plex_library_scan_uses_the_guarded_shared_session(app, monkeypatch):
    from app.services.media.client_base import get_http_session
    from app.services.media.plex import PlexClient

    calls = []

    def fake_plex_server(*args, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(library=SimpleNamespace(sections=list))

    monkeypatch.setattr("plexapi.server.PlexServer", fake_plex_server)
    client = PlexClient.__new__(PlexClient)

    assert client.scan_libraries("http://plex.lan:32400", "tok") == {}
    assert calls[0]["session"] is get_http_session()


def test_server_check_does_not_follow_redirect_to_another_port(
    admin_client, listener, other_listener
):
    other_port = f"http://127.0.0.1:{other_listener.port}/System/Info"
    listener.reply("/System/Info", 302, b"", {"Location": other_port})

    resp = _create_server(admin_client, "jellyfin", listener.url)

    assert "redirected to a different host or port" in resp.get_data(as_text=True)
    assert other_listener.requests == []
    assert MediaServer.query.count() == 0


def _redirect(url: str, location: str) -> requests.Response:
    response = requests.Response()
    response.status_code = 302
    response.url = url
    response.headers["Location"] = location
    return response


@pytest.mark.parametrize(
    ("url", "location"),
    [
        ("http://media.lan/a", "/b"),
        ("http://media.lan:8096/a", "http://media.lan:8096/b"),
        ("http://media.lan/a", "https://media.lan/a"),  # proxy sends to https
        ("http://media.lan:80/a", "https://media.lan:443/a"),
        ("https://plex.tv/api/v2/user", "https://clients.plex.tv/api/v2/user"),
    ],
)
def test_redirect_hook_allows(app, url, location):
    with app.app_context():
        outbound._refuse_redirect_to_other_origin(_redirect(url, location))


@pytest.mark.parametrize(
    ("url", "location"),
    [
        ("http://media.lan:8096/a", "http://media.lan:8097/a"),  # another port
        ("http://media.lan:8096/a", "https://media.lan:8920/a"),  # not default
        ("https://media.lan/a", "http://media.lan/a"),  # https to http
        ("http://media.lan/a", "http://other.lan/a"),
        ("http://media.lan/a", "//other.lan/a"),
        ("http://media.lan/a", "http://media.lan@other.lan/a"),
        ("http://media.lan/a", "http:\\\\other.lan/a"),
        ("http://media.lan/a", "/\\other.lan/a"),
        ("http://media.lan/a", "ftp://media.lan/a"),
        ("https://plex.tv/a", "http://clients.plex.tv/a"),  # Plex, but not https
        ("https://plex.tv/a", "https://plex.tv.example.com/a"),
    ],
)
def test_redirect_hook_refuses(app, url, location):
    with app.app_context(), pytest.raises(outbound.BlockedURLError):
        outbound._refuse_redirect_to_other_origin(_redirect(url, location))


def test_relative_and_scheme_relative_redirects(app, listener, other_listener):
    listener.reply("/a", 302, b"", {"Location": "/b"})
    with app.app_context():
        assert outbound.get(f"{listener.url}/a", timeout=5).status_code == 200

        for location in (
            f"//localhost:{other_listener.port}/x",
            f"http://127.0.0.1:{listener.port}@localhost:{other_listener.port}/x",
            f"http:\\\\localhost:{other_listener.port}/x",
            f"/\\localhost:{other_listener.port}/x",
            f"http://127.0.0.1:{other_listener.port}/x",
        ):
            listener.reply("/r", 302, b"", {"Location": location})
            with pytest.raises(outbound.BlockedURLError):
                outbound.get(f"{listener.url}/r", headers={"X-Api-Key": "K"}, timeout=5)

    assert other_listener.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "json://[::ffff:169.254.169.254]/x",
        "json://2852039166/x",
        "jsons://user:pass@169.254.169.254/x",
        "form://169.254.169.254:80/x",
        "json://169.254.169.254./x",
        "json://100.100.100.200/x",
    ],
)
def test_apprise_url_forms_with_a_refused_host(admin_client, tidy_rows, url):
    resp = _create_agent(admin_client, "apprise", url)

    assert "link-local" in resp.get_data(as_text=True)
    assert Notification.query.count() == 0
