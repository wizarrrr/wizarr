"""An invited LDAP user signs in to Jellyfin through its LDAP plugin (#1539).

The tests run a small HTTP server that answers like Jellyfin. It checks a
sign-in with the authentication provider of the account, as Jellyfin does.
"""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from app.extensions import db
from app.models import Invitation, LDAPConfiguration, MediaServer, User
from app.services.media.jellyfin import LDAP_PROVIDER_ID

DEFAULT_PROVIDER = "Jellyfin.Server.Implementations.Users.DefaultAuthenticationProvider"
DEFAULT_RESET = "Jellyfin.Server.Implementations.Users.DefaultPasswordResetProvider"
PASSWORD = "Invitee-Pass1"


class FakeJellyfin:
    def __init__(self, *, plugin: bool = True, plugin_accepts: bool = True):
        self.plugin = plugin
        self.plugin_accepts = plugin_accepts
        self.fail_paths: set[str] = set()
        self.lose_policy_answer = False
        self.signs_in_as: str | None = None
        self.policies: dict[str, dict] = {}
        self.names: dict[str, str] = {}
        self.sessions: set[str] = set()
        self.sign_ins: list[dict] = []
        handler = type("Handler", (_Handler,), {"jellyfin": self})
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def answer(self, method, path, body, headers):
        if path in self.fail_paths:
            return 500, None
        if (method, path) == ("POST", "/Users/AuthenticateByName"):
            return self.sign_in(body, headers)
        if (method, path) == ("POST", "/Sessions/Logout"):
            token = re.search('Token="([^"]*)"', headers["Authorization"])[1]
            self.sessions.remove(token)
            return 204, None
        if headers.get("X-Emby-Token") != "api-key":
            return 401, None
        if (method, path) == ("GET", "/Auth/Providers"):
            providers = [{"Name": "Default", "Id": DEFAULT_PROVIDER}]
            if self.plugin:
                providers.append(
                    {"Name": "LDAP-Authentication", "Id": LDAP_PROVIDER_ID}
                )
            return 200, providers
        if (method, path) == ("GET", "/Library/MediaFolders"):
            return 200, {"Items": []}
        if (method, path) == ("POST", "/Users/New"):
            user_id = f"user-{len(self.names) + 1}"
            self.names[user_id] = body["Name"]
            self.policies[user_id] = {
                "IsHidden": True,
                "AuthenticationProviderId": DEFAULT_PROVIDER,
                "PasswordResetProviderId": DEFAULT_RESET,
            }
            return 200, {"Id": user_id}
        user_id = path.split("/")[2]
        if method == "GET":
            return 200, {"Id": user_id, "Policy": self.policies[user_id]}
        self.policies[user_id] = body
        if self.lose_policy_answer and body["AuthenticationProviderId"] != (
            DEFAULT_PROVIDER
        ):
            return 504, None  # a proxy gave up, but Jellyfin did the change
        return 204, None

    def sign_in(self, body, headers):
        self.sign_ins.append(dict(headers))
        if "X-Emby-Token" in headers or "DeviceId=" not in headers["Authorization"]:
            return 400, None
        user_id = next(i for i, name in self.names.items() if name == body["Username"])
        ldap = self.policies[user_id]["AuthenticationProviderId"] == LDAP_PROVIDER_ID
        if body["Pw"] != PASSWORD or (ldap and not self.plugin_accepts):
            return 401, None
        self.sessions.add("session-token")
        # An id can have another form in this answer: no dashes, other case.
        account = self.signs_in_as or user_id.replace("-", "").upper()
        return 200, {"AccessToken": "session-token", "User": {"Id": account}}


class _Handler(BaseHTTPRequestHandler):
    jellyfin: FakeJellyfin

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        status, payload = self.jellyfin.answer(
            self.command, self.path, body, self.headers
        )
        data = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _answer

    def log_message(self, *_args):
        pass


@pytest.fixture
def jellyfin():
    servers = []

    def start(**kwargs):
        servers.append(FakeJellyfin(**kwargs))
        return servers[-1]

    yield start
    for server in servers:
        server.http.shutdown()
        server.http.server_close()


@pytest.fixture
def directory(session):
    db.session.add(
        LDAPConfiguration(
            enabled=True,
            server_url="ldap://ldap.example.com",
            service_account_dn="uid=wizarr,dc=example,dc=com",
            service_account_password_encrypted="x",
            user_base_dn="ou=people,dc=example,dc=com",
        )
    )
    db.session.commit()
    with patch("app.services.ldap.invitation_ldap.LDAPClient") as client_class:
        client = client_class.return_value
        client.existing_user_dn.return_value = None
        client.create_user.return_value = (True, "uid=viewer,dc=example,dc=com")
        yield client
    # The session fixture does not delete the LDAP configuration.
    LDAPConfiguration.query.delete()
    db.session.commit()


def _join(client, fake, *, create_ldap_user=True):
    server = MediaServer(
        name="Jellyfin", server_type="jellyfin", url=fake.url, api_key="api-key"
    )
    invitation = Invitation(
        code="LDAPJOIN", used=False, unlimited=True, create_ldap_user=create_ldap_user
    )
    invitation.servers.append(server)
    db.session.add_all([server, invitation])
    db.session.commit()
    response = client.post(
        "/invitation/process",
        data={
            "code": "LDAPJOIN",
            "username": "viewer",
            "email": "viewer@example.com",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )
    assert response.status_code == 302, response.data
    user = User.query.filter_by(username="viewer").one()
    assert user.is_ldap_user is create_ldap_user
    policy = fake.policies[user.token]
    assert policy["IsHidden"] is True
    return policy["AuthenticationProviderId"], policy["PasswordResetProviderId"]


def test_join_uses_the_ldap_plugin(client, directory, jellyfin):
    fake = jellyfin()

    assert _join(client, fake) == (LDAP_PROVIDER_ID, LDAP_PROVIDER_ID)
    # The sign-in test leaves no session behind.
    assert len(fake.sign_ins) == 1
    assert fake.sessions == set()


@pytest.mark.parametrize(
    ("server", "create_ldap_user"),
    [({"plugin": False}, True), ({}, False)],
    ids=["no plugin", "no LDAP user"],
)
def test_join_keeps_the_jellyfin_login(
    client, directory, jellyfin, server, create_ldap_user
):
    fake = jellyfin(**server)

    providers = _join(client, fake, create_ldap_user=create_ldap_user)

    assert providers == (DEFAULT_PROVIDER, DEFAULT_RESET)
    assert fake.sign_ins == []


def test_refused_user_keeps_the_jellyfin_login(client, directory, jellyfin):
    fake = jellyfin(plugin_accepts=False)

    assert _join(client, fake) == (DEFAULT_PROVIDER, DEFAULT_RESET)
    assert len(fake.sign_ins) == 1


def test_error_does_not_fail_the_join(client, directory, jellyfin):
    fake = jellyfin()
    fake.fail_paths = {"/Auth/Providers"}

    assert _join(client, fake) == (DEFAULT_PROVIDER, DEFAULT_RESET)


def test_lost_answer_does_not_leave_a_refused_user_on_ldap(client, directory, jellyfin):
    """Jellyfin can do the change when Wizarr only gets an error for it."""
    fake = jellyfin(plugin_accepts=False)
    fake.lose_policy_answer = True

    assert _join(client, fake) == (DEFAULT_PROVIDER, DEFAULT_RESET)


def test_sign_in_to_another_account_is_no_success(client, directory, jellyfin, caplog):
    fake = jellyfin()
    fake.signs_in_as = "USER2"

    assert _join(client, fake) == (DEFAULT_PROVIDER, DEFAULT_RESET)
    assert fake.sessions == set()
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any(
        "USER2" in text and "LDAP Username Attribute" in text for text in warnings
    )
